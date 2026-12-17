"""Telegram bot entry point: python -m tedx_agent.bot"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import time as dtime
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler,
                          filters)

from . import agent, config, jobs, store, tedx, web

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("bot")

HELP = """Leaders Brands Speaker Agent. I do the researcher's job from the sourcing SOP: TEDx stages from TED.com
and podcast spots from PodMatch for our authors, outreach, logging, and handoffs to {coord}.

Talk to me normally (in the group, mention me or reply to my message), for example:
- New client: Jane Doe, author of The Quiet Leader. Categories: Leadership, Business. Lives in Austin, will travel
  in the US. Schools: UT Austin. Here's her bio / book description / endorsement email: ...
- What TEDx events fit Jane? Any open application forms?
- Find PodMatch shows for Jane
- What's pending for Jane? What got turned down? Any invitations this week?
- Here's our General Outreach template: ... (I'll save it)
- Ally says Jane's episode with The Growth Show is out
- Close Jane's project, she's booked

Every morning at {time} I check the TEDx listing and PodMatch and post picks with Want / Skip. On Want I take the
next SOP step: open TEDx forms go to {coord} with the deadline (the author applies), no form means an outreach
email, podcasts get an endorsement. Nothing is sent until someone taps Approve. Emails go from {mailbox} and CC
{ops}.

Shortcuts:
/clients - who's on file
/status Jane - forms with author, inquiries, applied, invited, live, turned down
/pending - items waiting for approval
/scan - run the morning search now
/templates - saved email templates
/export - everything as a spreadsheet (CSV)
/close Jane - close a project and archive the client file
/selftest - check ted.com, email, PodMatch, sheets
/reset - clear chat context"""

agents: dict[int, agent.Agent] = {}
ALLOWED = filters.Chat(chat_id=[c for c in (config.OWNER_ID, config.TEAM_CHAT_ID) if c])


def agent_for(chat_id: int) -> agent.Agent:
    if chat_id not in agents:
        agents[chat_id] = agent.Agent(chat_id)
    return agents[chat_id]


def speaker_of(update: Update) -> dict:
    u = update.effective_user
    name = "Gerald" if u and u.id == config.OWNER_ID else (u.first_name if u and u.first_name else "team")
    return {"id": u.id if u else 0, "name": name}


def plain(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.S)
    text = re.sub(r"(?m)^#{1,6}\s+", "", text)
    text = re.sub(r"`([^`\n]+)`", r"\1", text)
    return text.replace("**", "").replace("\u2014", ", ")


async def send(bot, chat_id: int, text: str, markup=None) -> None:
    text = plain(text) or "(empty)"
    chunks = [text[i: i + 3900] for i in range(0, len(text), 3900)]
    for n, chunk in enumerate(chunks):
        await bot.send_message(chat_id=chat_id, text=chunk, disable_web_page_preview=True,
                               reply_markup=markup if n == len(chunks) - 1 else None)


def opp_keyboard(oid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Want", callback_data=f"op:{oid}:w"),
                                  InlineKeyboardButton("Skip", callback_data=f"op:{oid}:s")]])


def approval_keyboard(aid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Approve", callback_data=f"ap:{aid}:y"),
                                  InlineKeyboardButton("Reject", callback_data=f"ap:{aid}:n")]])


def submitted_keyboard(oid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Mark submitted", callback_data=f"sub:{oid}")]])


async def deliver(bot, chat_id: int, out: agent.Outcome) -> None:
    if out.text:
        await send(bot, chat_id, out.text)
    for oid in out.suggestions:
        o = store.get_opportunity(oid)
        if o:
            await send(bot, config.TEAM_CHAT_ID, jobs.card_text(o), opp_keyboard(oid))
    for aid in out.approvals:
        a = store.get_approval(aid)
        if a:
            await send(bot, chat_id, f"Approval #{aid} (anyone in the team chat can approve)\n{a['summary']}",
                       approval_keyboard(aid))
            if chat_id != config.TEAM_CHAT_ID:
                await send(bot, config.TEAM_CHAT_ID, f"Approval #{aid} requested in a private chat\n{a['summary']}",
                           approval_keyboard(aid))
    for t in out.team_posts:
        await send(bot, config.TEAM_CHAT_ID, t)


async def run_agent(bot, chat_id: int, text: str, speaker: dict) -> None:
    await bot.send_chat_action(chat_id=chat_id, action="typing")
    try:
        out = await asyncio.to_thread(agent_for(chat_id).run, text, speaker, chat_id == config.TEAM_CHAT_ID)
    except Exception as e:  # noqa: BLE001
        log.exception("agent failed")
        out = agent.Outcome(text=f"Something broke on my side: {str(e)[:300]}")
    await deliver(bot, chat_id, out)


async def post_jobs(bot, posts: list[jobs.Post]) -> None:
    for p in posts:
        markup = opp_keyboard(p.opp_id) if p.opp_id else (approval_keyboard(p.approval_id) if p.approval_id else None)
        await send(bot, config.TEAM_CHAT_ID, p.text, markup)
        if p.agent_prompt:
            await run_agent(bot, config.TEAM_CHAT_ID, f"{p.text}\n\n{p.agent_prompt}", {"id": 0, "name": "Inbox"})


# ---------- handlers ----------

async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not msg or not msg.text:
        return
    text = msg.text
    if update.effective_chat.id == config.TEAM_CHAT_ID:
        me = ctx.bot.username or ""
        replied_to_me = msg.reply_to_message and msg.reply_to_message.from_user and \
            msg.reply_to_message.from_user.id == ctx.bot.id
        if f"@{me}" not in text and not replied_to_me:
            return
        text = text.replace(f"@{me}", "").strip()
        if replied_to_me and msg.reply_to_message.text:
            text = f"(Replying to your message: \"{msg.reply_to_message.text[:800]}\")\n{text}"
    await run_agent(ctx.bot, update.effective_chat.id, text, speaker_of(update))


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    chat_id = q.message.chat.id
    if chat_id not in (config.TEAM_CHAT_ID, config.OWNER_ID):
        await q.answer("Not allowed here")
        return
    who = speaker_of(update)["name"]
    kind, *rest = q.data.split(":")
    if kind == "op":
        oid, choice = int(rest[0]), rest[1]
        o = store.get_opportunity(oid)
        if not o or o["status"] != "suggested":
            await q.answer("Already decided")
            return
        status = "wanted" if choice == "w" else "skipped"
        store.update_opportunity(oid, who=who, status=status)
        await q.answer("Got it")
        await q.edit_message_text(f"{q.message.text}\n\n{'Wanted' if status == 'wanted' else 'Skipped'} by {who}",
                                  disable_web_page_preview=True)
        asyncio.create_task(asyncio.to_thread(jobs.learn_from_decisions, o["client_id"]))
        if status == "wanted":
            if o["kind"] == "tedx":
                step = ("Follow Workflow A 'Act on the event': confirm the details on the event site (theme, deadline, "
                        "form, contact, organizer, mailing list) and save them. If an application form is open, hand it "
                        "to the coordinator now with the deadline (forward_to_coordinator); the author applies "
                        "personally. If there's no form, propose the General Outreach email to the event's published "
                        "address and ask the team to message the organizer on LinkedIn and join the mailing list.")
            else:
                step = ("Follow Workflow B 'Endorse': check the show in PodMatch, run endorsement_check on any contact "
                        "email, then propose the endorsement as a PodMatch message (or an email if the show lists "
                        "one), personalized from the author's endorsement email.")
            await run_agent(ctx.bot, config.TEAM_CHAT_ID, f"{who} tapped Want on #{oid}. {step} If something "
                            "you need is missing from the client file, ask for it in one short list.",
                            {"id": update.effective_user.id, "name": who})
        return
    if kind == "ap":
        aid, choice = int(rest[0]), rest[1]
        a = store.get_approval(aid)
        if not a or not store.decide_approval(aid, "approved" if choice == "y" else "rejected", who):
            await q.answer("Already handled")
            return
        await q.answer("Working on it" if choice == "y" else "Rejected")
        if choice != "y":
            await q.edit_message_text(f"{q.message.text}\n\nRejected by {who}", disable_web_page_preview=True)
            if a["kind"] == "application":
                store.update_opportunity(a["payload"]["opp_id"], who=who, status="wanted", note="Application rejected")
            return
        try:
            result = await asyncio.to_thread(agent.execute_approval, a, who)
        except Exception as e:  # noqa: BLE001
            store.mark_approval_failed(aid)
            await q.edit_message_text(f"{q.message.text}\n\nApproved by {who}, but it FAILED: {str(e)[:300]}\n"
                                      "Nothing was sent. Fix the problem and ask me to queue it again.",
                                      disable_web_page_preview=True)
            return
        if result == "FORM":
            o = store.get_opportunity(a["payload"]["opp_id"])
            await q.edit_message_text(f"{q.message.text}\n\nApproved by {who}", disable_web_page_preview=True)
            await send(ctx.bot, config.TEAM_CHAT_ID,
                       f"Form to submit for #{o['id']} {o['name']}\nOpen: {o['apply_url'] or o['url']}\n"
                       "Paste the approved answers above, submit, then tap Mark submitted.",
                       submitted_keyboard(o["id"]))
        else:
            await q.edit_message_text(f"{q.message.text}\n\nApproved by {who}. {result}", disable_web_page_preview=True)
        return
    if kind == "sub":
        oid = int(rest[0])
        o = store.update_opportunity(oid, who=who, status="applied", note="Form submitted by team")
        await q.answer("Marked")
        await q.edit_message_text(f"{q.message.text}\n\nSubmitted by {who}. #{oid} is now applied.",
                                  disable_web_page_preview=True)


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await send(ctx.bot, update.effective_chat.id,
               HELP.format(time=config.MORNING_SCAN_TIME, ops=f"{config.HEAD_OF_OPS_NAME} ({config.HEAD_OF_OPS_EMAIL})",
                           coord=config.COORDINATOR_NAME, mailbox=config.EMAIL_ADDRESS))


async def cmd_chatid(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    kind = "Team group chat id (TELEGRAM_TEAM_CHAT_ID)" if chat.type in ("group", "supergroup") else "Private chat id"
    await update.effective_message.reply_text(
        f"{kind}: {chat.id}\nYour user id (TELEGRAM_OWNER_ID if you're Gerald): {update.effective_user.id}")


async def cmd_clients(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    lines = []
    for c in store.list_clients(None):
        book = c["profile"].get("book_title", "")
        lines.append(f"- {c['name']}{' (' + book + ')' if book else ''}{'' if c['status'] == 'active' else ' [closed]'}")
    await send(ctx.bot, update.effective_chat.id, "Author clients:\n" + ("\n".join(lines) or "none yet"))


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    name = " ".join(ctx.args)
    clients = [store.get_client(name)] if name else store.list_clients("active")
    clients = [c for c in clients if c]
    if not clients:
        await send(ctx.bot, update.effective_chat.id, f"No client matching '{name}'." if name else "No active clients.")
        return
    out = []
    groups = [("Wanted, next step pending", ["wanted", "applying"]), ("TEDx form with author", ["forwarded"]),
              ("TEDx inquiry sent", ["inquired"]), ("Applied", ["applied"]), ("Pending reply", ["pending"]),
              ("Podcast endorsed", ["endorsed"]), ("Invited", ["invited"]), ("Live / accepted", ["live", "accepted"]),
              ("Turned down", ["declined"]), ("No response", ["no_response"])]
    for c in clients:
        out.append(f"{c['name']}{' [closed]' if c['status'] == 'closed' else ''}")
        for label, sts in groups:
            items = store.list_opportunities(c["id"], sts)
            if items:
                out.append(f"{label} ({len(items)}):")
                out += [f"- #{o['id']} {'TEDx' if o['kind'] == 'tedx' else 'Podcast'}: {o['name']}"
                        f"{' (' + o['event_date'] + ')' if o['event_date'] else ''}, updated {o['updated_at'][:10]}"
                        for o in items[:15]]
        out.append("")
    await send(ctx.bot, update.effective_chat.id, "\n".join(out))


async def cmd_pending(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    items = store.pending_approvals()
    if not items:
        await send(ctx.bot, update.effective_chat.id, "Nothing waiting for approval.")
    for a in items:
        await send(ctx.bot, update.effective_chat.id, f"Approval #{a['id']}\n{a['summary']}", approval_keyboard(a["id"]))


async def cmd_scan(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await send(ctx.bot, update.effective_chat.id, "Running the search now. This takes a few minutes.")
    await morning_job(ctx)


async def cmd_close(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    name = " ".join(ctx.args)
    await run_agent(ctx.bot, update.effective_chat.id, f"Close the project for {name}." if name else
                    "Which client's project should I close?", speaker_of(update))


async def cmd_reset(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    agent_for(update.effective_chat.id).reset()
    await send(ctx.bot, update.effective_chat.id, "Chat context cleared. Client files are untouched.")


async def cmd_selftest(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    def check() -> str:
        lines = []
        try:
            evs = tedx.parse_list(web.get_html(tedx.LIST_URL.format(page=2)))
            dated = sum(1 for e in evs if e["date"])
            lines.append(f"ted.com: {len(evs)} events read on one page, {dated} with dates"
                         + ("" if evs and dated else " (layout may have changed, tell Gerald)"))
            if evs:
                lines.append(f"  e.g. {evs[0]['name']}, {evs[0]['date']}, {evs[0]['city']} {evs[0]['country']}, {evs[0]['spaces']}")
        except Exception as e:  # noqa: BLE001
            lines.append(f"ted.com: FAILED {e}")
        if config.email_ready():
            try:
                import imaplib
                with imaplib.IMAP4_SSL(config.IMAP_HOST, config.IMAP_PORT) as im:
                    im.login(config.EMAIL_ADDRESS, config.EMAIL_PASSWORD)
                lines.append(f"Email: OK ({config.EMAIL_ADDRESS}), CC on every send: {config.HEAD_OF_OPS_EMAIL}")
            except Exception as e:  # noqa: BLE001
                lines.append(f"Email: FAILED {e}")
        else:
            lines.append("Email: not set up (EMAIL_ADDRESS / EMAIL_PASSWORD)")
        from . import podcasts, sheets
        if podcasts.ready():
            try:
                lines.append(f"PodMatch: {podcasts.login().get('status')}")
            except Exception as e:  # noqa: BLE001
                lines.append(f"PodMatch: FAILED {str(e)[:200]}")
        else:
            lines.append("PodMatch: no login set (PODMATCH_EMAIL / PODMATCH_PASSWORD)")
        lines.append(f"Coordinator: {config.COORDINATOR_NAME} {config.COORDINATOR_TELEGRAM or '(no Telegram @ set)'}, "
                     f"{config.COORDINATOR_EMAIL}")
        lines.append(f"Google Sheets logging: {'on' if sheets.enabled() else 'off'}")
        t = store.templates()
        lines.append(f"Templates saved: {', '.join(t) or 'none (paste General Outreach, TEDx follow-up, podcast endorsement)'}")
        return "\n".join(lines)
    await send(ctx.bot, update.effective_chat.id, await asyncio.to_thread(check))


# ---------- scheduled ----------

async def cmd_templates(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    t = store.templates()
    await send(ctx.bot, update.effective_chat.id, "\n\n".join(f"{k}:\n{v}" for k, v in t.items()) or
               "No templates yet. Paste one and tell me its name (general_outreach, tedx_followup, podcast_endorsement).")


async def cmd_export(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "client", "kind", "name", "status", "event_date", "location", "deadline", "contact_email",
                "apply_url", "url", "theme", "organizer", "organizer_linkedin", "fit", "reason", "updated"])
    names = {c["id"]: c["name"] for c in store.list_clients(None)}
    for o in store.list_opportunities():
        d = o["data"]
        w.writerow([o["id"], names.get(o["client_id"], ""), o["kind"], o["name"], o["status"], o["event_date"],
                    o["location"], o["deadline"], o["contact_email"], o["apply_url"], o["url"], d.get("theme", ""),
                    d.get("organizer", ""), d.get("organizer_linkedin", ""), o["fit_score"], o["fit_reason"],
                    o["updated_at"]])
    await ctx.bot.send_document(update.effective_chat.id, document=buf.getvalue().encode(),
                                filename=f"speaker_tracker_{store.now()[:10]}.csv")


async def weekly_job(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await post_jobs(ctx.bot, await asyncio.to_thread(jobs.weekly_digest))


async def morning_job(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        posts = await asyncio.to_thread(jobs.morning_scan)
    except Exception as e:  # noqa: BLE001
        log.exception("morning scan failed")
        posts = [jobs.Post(f"Morning search failed: {str(e)[:300]}")]
    await post_jobs(ctx.bot, posts)


async def inbox_job(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        posts = await asyncio.to_thread(jobs.check_inbox)
    except Exception as e:  # noqa: BLE001
        log.warning("inbox check failed: %s", e)
        return
    await post_jobs(ctx.bot, posts)


def main() -> None:
    config.validate()
    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("chatid", cmd_chatid))  # works anywhere, for setup
    if config.setup_mode():
        log.warning("Setup mode: set TELEGRAM_OWNER_ID and TELEGRAM_TEAM_CHAT_ID. Only /chatid works until then.")
        app.run_polling(allowed_updates=Update.ALL_TYPES)
        return
    for name, fn in (("start", cmd_help), ("help", cmd_help), ("clients", cmd_clients), ("status", cmd_status),
                     ("pending", cmd_pending), ("scan", cmd_scan), ("close", cmd_close), ("reset", cmd_reset),
                     ("selftest", cmd_selftest), ("templates", cmd_templates), ("export", cmd_export)):
        app.add_handler(CommandHandler(name, fn, filters=ALLOWED))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(ALLOWED & filters.TEXT & ~filters.COMMAND, on_text))
    hh, mm = (int(x) for x in config.MORNING_SCAN_TIME.split(":"))
    app.job_queue.run_daily(morning_job, time=dtime(hh, mm, tzinfo=ZoneInfo(config.TIMEZONE)))
    app.job_queue.run_daily(weekly_job, time=dtime(hh, mm, tzinfo=ZoneInfo(config.TIMEZONE)),
                            days=((config.WEEKLY_DIGEST_DAY + 1) % 7,))  # PTB: 0 = Sunday
    if config.email_ready():
        app.job_queue.run_repeating(inbox_job, interval=config.INBOX_POLL_MINUTES * 60, first=30)
    log.info("Speaker agent running")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
