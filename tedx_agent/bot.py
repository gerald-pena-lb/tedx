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

HELP = """Leaders Brands Speaker Agent. I find TEDx stages and podcast guest spots for our author clients.

Talk to me normally (in the group, mention me or reply to my message), for example:
- New client: Jane Doe, author of The Quiet Leader, lives in Austin, open to US travel. Topics: introvert leadership...
- What TEDx events fit Jane in the next 6 months?
- Find podcasts on introvert leadership for Jane
- What's pending for Jane? What got turned down?
- Draft the application for #12
- Email the organizer of #12 and ask if speaker applications are still open
- Close Jane's project, she's booked

Every morning at {time} I post new matches here with Want / Skip buttons. When you tap Want I research it
and draft the application. Nothing is emailed or submitted until someone taps Approve, and every email
CCs {ops}.

Shortcuts:
/clients - who's on file
/status Jane - applications, pending, booked, turned down
/pending - items waiting for approval
/scan - run the morning search now
/close Jane - close a project and archive the client file
/selftest - check ted.com, email and keys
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
            await run_agent(ctx.bot, config.TEAM_CHAT_ID,
                            f"{who} tapped Want on #{oid}. Get the full details (deadline, application link, "
                            "speaker contact), save them on the opportunity, then draft the application with "
                            "propose_application. If something you need is missing from the client file, ask the "
                            "team for it in one short list.", {"id": update.effective_user.id, "name": who})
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
               HELP.format(time=config.MORNING_SCAN_TIME, ops=config.HEAD_OF_OPS_EMAIL))


async def cmd_chatid(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(f"Chat id: {update.effective_chat.id}\nYour user id: {update.effective_user.id}")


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
    groups = [("To apply", ["wanted", "applying"]), ("Applied", ["applied"]), ("Pending", ["pending"]),
              ("Booked", ["accepted"]), ("Turned down", ["declined"]), ("No response", ["no_response"])]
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
        lines.append(f"Listen Notes: {'key set' if config.LISTENNOTES_API_KEY else 'no key'}")
        lines.append(f"PodMatch logins: {', '.join(config.PODMATCH_ACCOUNTS) or 'none'}")
        return "\n".join(lines)
    await send(ctx.bot, update.effective_chat.id, await asyncio.to_thread(check))


# ---------- scheduled ----------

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
    for name, fn in (("start", cmd_help), ("help", cmd_help), ("clients", cmd_clients), ("status", cmd_status),
                     ("pending", cmd_pending), ("scan", cmd_scan), ("close", cmd_close), ("reset", cmd_reset),
                     ("selftest", cmd_selftest)):
        app.add_handler(CommandHandler(name, fn, filters=ALLOWED))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(ALLOWED & filters.TEXT & ~filters.COMMAND, on_text))
    hh, mm = (int(x) for x in config.MORNING_SCAN_TIME.split(":"))
    app.job_queue.run_daily(morning_job, time=dtime(hh, mm, tzinfo=ZoneInfo(config.TIMEZONE)))
    if config.email_ready():
        app.job_queue.run_repeating(inbox_job, interval=config.INBOX_POLL_MINUTES * 60, first=30)
    log.info("Speaker agent running")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
