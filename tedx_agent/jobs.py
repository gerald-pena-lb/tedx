"""Background work, following the SOP: morning TEDx + PodMatch research, inbox watch (replies, invitations,
bounces, TEDx newsletters), follow-ups only when research runs dry, weekly invitations digest for Ally."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone

from . import agent, config, mailer, podcasts, store, tedx

log = logging.getLogger(__name__)


class Post:
    """Something the bot should post in the team chat. agent_prompt = let the agent take the next step."""
    def __init__(self, text: str, opp_id: int | None = None, approval_id: int | None = None,
                 agent_prompt: str = ""):
        self.text, self.opp_id, self.approval_id, self.agent_prompt = text, opp_id, approval_id, agent_prompt


def _profile_text(c: dict) -> str:
    return json.dumps({"name": c["name"], **c["profile"], "learned_from_team": c["learned"]}, ensure_ascii=False)[:6000]


def _team_history(c: dict) -> str:
    picks = [o["name"] for o in store.list_opportunities(c["id"], list(store.OPEN_STATUSES) + ["accepted", "live"])][:25]
    skips = [o["name"] for o in store.list_opportunities(c["id"], "skipped")][:25]
    return f"Team picked: {picks}\nTeam skipped: {skips}"


def missing_inputs(c: dict) -> list[str]:
    """SOP 'client inputs needed before sourcing starts'."""
    p, need = c["profile"], []
    if not p.get("categories"):
        need.append("categories/genres (from the one sheet)")
    if not (p.get("bio") or p.get("one_sheet")):
        need.append("one sheet / bio")
    if not p.get("book_description"):
        need.append("book description")
    if not p.get("endorsement_email"):
        need.append("endorsement email")
    if not (p.get("countries") or p.get("cities")):
        need.append("preferred TEDx locations")
    if not p.get("travel"):
        need.append("willingness to travel")
    if not p.get("schools"):
        need.append("schools attended (alumni ties)")
    return need


# ---------- TEDx ----------

def tedx_for_client(c: dict, n: int) -> list[Post]:
    cands = tedx.candidates_for(c, limit=100)
    if not cands:
        return []
    picks = agent.ask_json(
        f"You match author clients to TEDx events for Leaders Brands.\nClient file:\n{_profile_text(c)}\n"
        f"{_team_history(c)}\n\nEvents (ted.com list, already filtered by date window, place and event type; "
        f"see type_note and alumni_tie):\n{json.dumps(cands, ensure_ascii=False)}\n\n"
        f"Pick up to {n} events worth pursuing for this author. Weigh local ties and alumni ties (organizers "
        "favor their community). Skip what the team's past skips suggest they don't want. "
        'Return [{"ext_id": "...", "fit_score": 1-10, "fit_reason": "one line"}] best first, only fit_score >= 6.')
    out = []
    by_id = {e["ext_id"]: e for e in cands}
    for p in picks[: n * 2]:
        if len(out) >= n:
            break
        ev = by_id.get(str(p.get("ext_id")))
        if not ev:
            continue
        try:
            d = tedx.event_details(ev["url"])
        except Exception as e:  # noqa: BLE001
            d = {"error": str(e)[:150]}
        facts = agent.ask_json(
            f"TEDx event: {ev['name']}, {ev['date']}, {ev['city']}, {ev['country']}, type {ev['type']}.\n"
            f"What we read from its ted.com page and website:\n{json.dumps(d, ensure_ascii=False)[:14000]}\n\n"
            "If no website was found, search the web for the event name and accept a site only if its location, "
            "date and theme match the ted.com listing. Then return "
            '{"website": "", "website_confirmed": true/false, "theme": "", "application_open": true/false, '
            '"apply_url": "", "deadline": "", "contact_email": "", "organizer": "", "organizer_linkedin": "", '
            '"mailing_list": "", "adult_organized": true/false/null, "notes": "one line"}. '
            "Only use facts you saw; leave unknowns empty.", web=not d.get("event_website"))
        if ev["type"].lower() == "youth" and facts.get("adult_organized") is False:
            continue  # SOP: skip youth events run entirely by young people
        if not (facts.get("website_confirmed") or facts.get("apply_url") or facts.get("contact_email")):
            continue  # SOP: no site or contact found, move to the next event
        o, created = store.add_opportunity(
            c["id"], "tedx", ev["ext_id"], source="ted.com", name=ev["name"], url=ev["url"],
            event_date=ev["date"], location=", ".join(x for x in (ev["city"], ev["country"]) if x),
            apply_url=facts.get("apply_url", "") if facts.get("application_open") else "",
            deadline=facts.get("deadline", ""), contact_email=facts.get("contact_email", ""),
            fit_score=int(p.get("fit_score") or 0), fit_reason=p.get("fit_reason", ""),
            data={"type": ev["type"], "event_website": facts.get("website", ""), "theme": facts.get("theme", ""),
                  "organizer": facts.get("organizer", ""), "organizer_linkedin": facts.get("organizer_linkedin", ""),
                  "mailing_list": facts.get("mailing_list", ""), "application_open": bool(facts.get("application_open")),
                  "notes": facts.get("notes", "")})
        if created:
            sheet = agent.log_tedx_sheet(o)
            out.append(Post(card_text(o) + (f"\n({sheet})" if "failed" in sheet else ""), opp_id=o["id"]))
    return out


# ---------- Podcasts (PodMatch in the browser) ----------

_scan_agent: agent.Agent | None = None


def podcasts_for_client(c: dict, n: int) -> list[Post]:
    if not podcasts.ready():
        return []
    global _scan_agent
    if _scan_agent is None:
        _scan_agent = agent.Agent(chat_id=-1)
    _scan_agent.reset()
    out = _scan_agent.run(
        f"Morning PodMatch research for {c['name']}. Sign in if needed (podmatch_login), open this author's "
        f"matches and search by their categories. Save up to {n} NEW shows that pass the SOP rules (active, English "
        "unless the author wants otherwise, fit to categories, judged on reach/quality/fit) with save_opportunity "
        "kind=podcast, ext_id pm:<the show's PodMatch link>, the show's PodMatch page as url, and any contact email "
        "shown. Skip shows already on file. Don't message anyone. Reply with one line: how many you saved, or what "
        "blocked you.", {"id": 0, "name": "Morning scan"}, False)
    posts = []
    for oid in out.suggestions:
        o = store.get_opportunity(oid)
        if o:
            posts.append(Post(card_text(o), opp_id=oid))
    for t in out.team_posts:
        posts.append(Post(t))
    if not out.suggestions and out.text:
        posts.append(Post(f"PodMatch ({c['name']}): {out.text}"))
    return posts


# ---------- morning ----------

def morning_scan() -> list[Post]:
    posts: list[Post] = []
    clients = store.list_clients("active")
    if not clients:
        return [Post("Good morning. No active author clients on file yet, so no search today. "
                     "Tell me about a client and I'll start.")]
    r = tedx.refresh_events()
    head = f"Good morning. Checked the TEDx listing ({r['events_seen']} events, {len(r['new'])} new since last time)"
    if r["errors"]:
        head += f"\nted.com problems: {'; '.join(r['errors'][:2])}"
    if r["events_seen"] == 0:
        head += "\nI couldn't read any TEDx events. The ted.com page may have changed. Gerald, run /selftest."
    posts.append(Post(head + ". Picks for each author below. Tap Want or Skip."))
    n = config.MORNING_PICKS_PER_CLIENT
    for c in clients:
        need = missing_inputs(c)
        if need:
            posts.append(Post(f"{agent.coord_tag()} {c['name']} is missing: {', '.join(need)}. "
                              "Please collect these; I'm working with what's on file."))
        found = {"tedx": 0, "podcast": 0}
        for kind, fn in (("tedx", tedx_for_client), ("podcast", podcasts_for_client)):
            try:
                new = fn(c, n)
                found[kind] = sum(1 for p in new if p.opp_id)
                posts += new
            except Exception as e:  # noqa: BLE001
                log.exception("%s failed for %s", kind, c["name"])
                posts.append(Post(f"{kind.upper()} search for {c['name']} failed: {str(e)[:200]}"))
        if not any(found.values()):
            posts.append(Post(f"{c['name']}: nothing new worth flagging today."))
        # SOP: follow-ups go out only when research runs dry
        for kind in ("tedx", "podcast"):
            if found[kind] == 0:
                posts += followups_due(c, kind)
    posts += status_digest()
    return posts


def status_digest() -> list[Post]:
    lines = []
    for c in store.list_clients("active"):
        opps = store.list_opportunities(c["id"])
        cnt = lambda *sts: sum(1 for o in opps if o["status"] in sts)
        if not opps:
            continue
        lines.append(f"{c['name']}: TEDx {cnt('forwarded')} forms with author, {cnt('inquired')} inquiries out, "
                     f"{cnt('applied', 'pending')} applied/pending, {cnt('accepted')} accepted | Podcasts "
                     f"{cnt('endorsed')} endorsed, {cnt('invited')} invited, {cnt('live')} live | "
                     f"{cnt('declined')} declined")
    return [Post("Where things stand:\n- " + "\n- ".join(lines))] if lines else []


def followups_due(c: dict, kind: str) -> list[Post]:
    """TEDx inquiries (and podcast endorsements) with no reply: draft the follow-up template for approval."""
    posts = []
    cutoff = datetime.now(timezone.utc) - timedelta(days=config.FOLLOWUP_AFTER_DAYS)
    statuses = ["inquired"] if kind == "tedx" else ["endorsed"]
    tmpl = store.templates().get("tedx_followup" if kind == "tedx" else "podcast_followup", "")
    for o in store.list_opportunities(c["id"], statuses, kind):
        last_out, last_in = store.last_outbound(o["id"]), store.last_inbound(o["id"])
        if not last_out or (last_in and last_in["ts"] > last_out["ts"]):
            continue
        if datetime.fromisoformat(last_out["ts"]) > cutoff or o["data"].get("followups", 0) >= 1:
            continue
        if store.do_not_send_reason(last_out["to_addr"]):
            continue
        d = agent.ask_json(
            f"Write the follow-up email from Leaders Brands about {c['name']} for {o['name']}.\n"
            + (f"Use this template, filling in names:\n{tmpl}\n" if tmpl else "No template saved; keep it 60-90 words, warm, one clear question.\n")
            + f"Our last email:\nSubject: {last_out['subject']}\n{last_out['body'][:2000]}\n"
            'Return {"subject": "...", "body": "..."}.')
        payload = {"opp_id": o["id"], "to": last_out["to_addr"], "cc": "", "subject": d["subject"],
                   "body": d["body"], "reply_to": last_out["message_id"],
                   "purpose": "tedx_followup" if kind == "tedx" else "other"}
        store.update_opportunity(o["id"], data={"followups": o["data"].get("followups", 0) + 1})
        summary = (f"Follow-up for #{o['id']} {o['name']} ({c['name']}): research ran dry and no reply in "
                   f"{config.FOLLOWUP_AFTER_DAYS}+ days\nFrom: {config.EMAIL_ADDRESS}\nTo: {last_out['to_addr']}\n"
                   f"CC: {config.HEAD_OF_OPS_EMAIL}\nSubject: {d['subject']}\n\n{d['body']}")
        posts.append(Post(summary, approval_id=store.add_approval("email", payload, summary, 0, "agent")))
    return posts


# ---------- inbox ----------

BOUNCE_FROM = ("mailer-daemon", "postmaster")
BOUNCE_SUBJ = ("undeliverable", "delivery status notification", "delivery failure", "returned mail",
               "mail delivery failed", "address not found")


def check_inbox() -> list[Post]:
    posts = []
    for m in mailer.fetch_new():
        try:
            if any(b in m["from"].lower() for b in BOUNCE_FROM) or any(b in m["subject"].lower() for b in BOUNCE_SUBJ):
                posts += handle_bounce(m)
                continue
            if podcasts.is_podmatch_email(m["from"]):
                posts += handle_podmatch_email(m)
                continue
            refs = [m["in_reply_to"]] + m["references"].split()
            oid = store.opp_for_message_ids(refs)
            if not oid:
                cands = store.opps_for_address(m["from"])
                oid = cands[0]["id"] if len(cands) == 1 else None
            if oid:
                posts += handle_reply(oid, m)
                continue
            low = (m["subject"] + " " + m["body"][:1500]).lower()
            if "tedx" in low and any(w in low for w in ("speaker", "nominat", "apply", "application", "call for")):
                posts.append(Post(f"TEDx newsletter that may announce an open speaker window:\nFrom: {m['from_name']} "
                                  f"<{m['from']}>\nSubject: {m['subject']}\n\n{m['body'][:800]}",
                                  agent_prompt="A TEDx newsletter just arrived (above). If it announces open speaker "
                                  "applications or nominations, find the event on file or on ted.com, save the form "
                                  "and deadline, and hand it to the coordinator for any author it fits."))
            elif any(w in low for w in ("tedx", "podcast", "episode", "guest", "interview")):
                posts.append(Post(f"Email I couldn't match to anything on file:\nFrom: {m['from_name']} <{m['from']}>\n"
                                  f"Subject: {m['subject']}\n\n{m['body'][:700]}\n\nTell me which author/opportunity it's for."))
        except Exception as e:  # noqa: BLE001
            log.exception("inbox item failed")
            posts.append(Post(f"Couldn't process an email from {m.get('from')}: {str(e)[:200]}"))
    return posts


def handle_bounce(m: dict) -> list[Post]:
    sent_to = set()
    for e in re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", m["body"]):
        if store.opps_for_address(e):
            sent_to.add(e.lower())
    if not sent_to:
        return []
    lines = []
    for e in sent_to:
        store.mark_do_not_send(e, "bounced")
        for o in store.opps_for_address(e):
            store.add_history(o["id"], "email", f"Bounced: {e} marked do-not-send")
            lines.append(f"- #{o['id']} {o['name']}: {e}")
    return [Post("Bounced emails, marked do-not-send (kept on file, never retried):\n" + "\n".join(lines))]


def handle_reply(oid: int, m: dict) -> list[Post]:
    o = store.get_opportunity(oid)
    c = store.get_client(o["client_id"])
    store.log_email(oid, "in", m["message_id"], m["in_reply_to"], m["from"], m["to"], m["cc"], m["subject"], m["body"])
    choices = ("open (they take speakers/endorsements: we need their link or process) | closed_or_not_fit | "
               "invitation_only | accepted | declined | needs_info | other") if o["kind"] == "tedx" else \
              "invited (host invites the author) | declined | needs_info | other"
    r = agent.ask_json(
        f"A {o['kind']} contact replied about {c['name']} for {o['name']}. Current status: {o['status']}.\n"
        f"Subject: {m['subject']}\n{m['body'][:4000]}\n\n"
        f'Return {{"outcome": one of {choices}, "summary": "1-2 lines", "they_want": "speaker profile/event type '
        'they prefer if they said, else empty", "link": "application link or process if given", '
        '"dates": "dates or deadlines mentioned, or empty"}')
    outcome = r.get("outcome", "other")
    status = {"open": "pending", "closed_or_not_fit": "declined", "invitation_only": "declined",
              "accepted": "accepted", "declined": "declined", "invited": "invited"}.get(outcome, o["status"])
    data = {k: r[k] for k in ("they_want", "link") if r.get(k)}
    store.update_opportunity(oid, who="email", status=status, note=r.get("summary", ""), data=data or None,
                             apply_url=r.get("link") or None)
    text = f"Reply on #{oid} {o['name']} ({c['name']}) from {m['from']}\nOutcome: {outcome}\n{r.get('summary', '')}"
    for k, label in (("link", "Link/process"), ("dates", "Dates"), ("they_want", "They prefer")):
        if r.get(k):
            text += f"\n{label}: {r[k]}"
    nxt = {
        "open": "They're open. If they gave a link, hand it to the coordinator today with the deadline "
                "(forward_to_coordinator). If not, propose a reply asking for the application link or process.",
        "closed_or_not_fit": "They're closed or the author isn't a fit. Propose a short reply asking which event "
                             "type or speaker profile they want, and log what they said.",
        "invited": "This is a podcast invitation. log_invitation with the details, then propose the handoff reply "
                   "to the host saying the coordinator is the point person, with cc_coordinator=true.",
        "needs_info": "They need something from us. Say exactly what, and draft a reply if we have it on file.",
    }.get(outcome, "")
    return [Post(text, agent_prompt=(f"Email reply on #{oid} (above). {nxt}" if nxt else ""))]


def handle_podmatch_email(m: dict) -> list[Post]:
    clients = store.list_clients("active")
    if not clients:
        return []
    r = agent.ask_json(
        "This email is from PodMatch. Which of our author clients is it for, and what is it?\n"
        f"Clients: {[c['name'] for c in clients]}\nTo: {m['to']}\nSubject: {m['subject']}\n{m['body'][:5000]}\n"
        'Return {"client": "exact client name or empty", "kind": "invitation|message|matches|other", '
        '"summary": "one line", "shows": [{"name": "...", "host": "...", "url": "PodMatch link if shown"}]}')
    c = store.get_client(r.get("client") or "") if r.get("client") else None
    if not c:
        return [Post(f"PodMatch email I couldn't tie to an author: {m['subject']}\n{r.get('summary', '')}")]
    posts = []
    for s in r.get("shows") or []:
        key = "pm:" + (s.get("url") or s.get("name", "")).lower()
        o, created = store.add_opportunity(c["id"], "podcast", key, source="PodMatch email", name=s.get("name", ""),
                                           url=s.get("url", ""), fit_score=0,
                                           fit_reason=f"PodMatch {r.get('kind')}: {r.get('summary', '')}"[:300],
                                           data={"host": s.get("host", "")})
        if r.get("kind") == "invitation":
            posts.append(Post(f"PodMatch invitation for {c['name']}: {s.get('name')} ({s.get('host', '')})\n"
                              f"{r.get('summary', '')}",
                              agent_prompt=f"PodMatch invitation for {c['name']} on #{o['id']} {o['name']}. Vet it on "
                              "audience reach, show quality and fit (open the show in PodMatch). If it fits, "
                              "log_invitation and propose the handoff reply in PodMatch naming the coordinator as "
                              "point person. If it doesn't, say why and recommend declining."))
        elif created:
            posts.append(Post(card_text(o), opp_id=o["id"]))
    return posts or [Post(f"PodMatch ({c['name']}): {r.get('summary', m['subject'])}")]


# ---------- weekly ----------

def weekly_digest() -> list[Post]:
    """SOP 'General notes' weekly section: this week's new invitations, tagging the coordinator."""
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    lines = []
    for c in store.list_clients(None):
        inv = [o for o in store.list_opportunities(c["id"], ["invited", "live"]) if o["updated_at"] >= since]
        if inv:
            lines.append(f"{c['name']}:")
            lines += [f"- #{o['id']} {o['name']} ({o['status']})" for o in inv]
    week = datetime.now().strftime("%b %d")
    if not lines:
        return [Post(f"Week of {week}: no new podcast invitations this week.")]
    return [Post(f"{agent.coord_tag()} Week of {week}, new invitations:\n" + "\n".join(lines))]


# ---------- learning ----------

def learn_from_decisions(client_id: int) -> None:
    """Every few Want/Skip taps, refresh what the agent has learned about the team's taste for this client."""
    c = store.get_client(client_id)
    n = int(store.get_setting(f"decisions:{client_id}", "0")) + 1
    store.set_setting(f"decisions:{client_id}", str(n))
    if n % 4:
        return
    picked = store.list_opportunities(client_id, list(store.OPEN_STATUSES) + ["accepted", "live"])[:30]
    skipped = store.list_opportunities(client_id, "skipped")[:30]
    fmt = lambda os: [{"name": o["name"], "kind": o["kind"], "location": o["location"], "type": o["data"].get("type"),
                       "reason": o["fit_reason"]} for o in os]
    r = agent.ask_json(
        f"Current notes on what the team wants for {c['name']}: {c['learned'] or 'none'}\n"
        f"Picked: {json.dumps(fmt(picked), ensure_ascii=False)}\nSkipped: {json.dumps(fmt(skipped), ensure_ascii=False)}\n"
        'Update the notes: patterns in what they pick and skip (places, event types, show sizes, niches). '
        'Under 100 words. Return {"learned": "..."}')
    store.set_learned(client_id, r.get("learned", c["learned"]))


def card_text(o: dict) -> str:
    c = store.get_client(o["client_id"]) or {"name": "?"}
    d = o["data"]
    kind = "TEDx" if o["kind"] == "tedx" else "Podcast"
    lines = [f"{kind} #{o['id']} for {c['name']}: {o['name']}"]
    if o["kind"] == "tedx" and d.get("type"):
        lines[0] += f" ({d['type']})"
    for label, val in (("Date", o["event_date"]), ("Where", o["location"]), ("Theme", d.get("theme")),
                       ("Deadline", o["deadline"]), ("Organizer", d.get("organizer")), ("Host", d.get("host"))):
        if val:
            lines.append(f"- {label}: {val}")
    if o["fit_score"]:
        lines.append(f"- Fit: {o['fit_score']}/10. {o['fit_reason']}")
    elif o["fit_reason"]:
        lines.append(f"- {o['fit_reason']}")
    if o["kind"] == "tedx":
        lines.append(f"- Application form OPEN: {o['apply_url']}" if o["apply_url"]
                     else ("- No open form; contact: " + o["contact_email"] if o["contact_email"] else "- No open form yet"))
    if o["url"]:
        lines.append(f"- Link: {o['url']}")
    return "\n".join(lines)
