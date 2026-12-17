"""Background work: morning search, inbox watch, follow-up reminders, learning from team picks."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

from . import agent, config, mailer, podcasts, store, tedx

log = logging.getLogger(__name__)


class Post:
    """Something the bot should post in the team chat."""
    def __init__(self, text: str, opp_id: int | None = None, approval_id: int | None = None):
        self.text, self.opp_id, self.approval_id = text, opp_id, approval_id


def _profile_text(c: dict) -> str:
    return json.dumps({"name": c["name"], **c["profile"], "learned_from_team": c["learned"]}, ensure_ascii=False)[:6000]


def _team_history(c: dict) -> str:
    picks = [o["name"] for o in store.list_opportunities(c["id"], ["wanted", "applying", "applied", "pending", "accepted"])][:25]
    skips = [o["name"] for o in store.list_opportunities(c["id"], "skipped")][:25]
    return f"Team picked: {picks}\nTeam skipped: {skips}"


# ---------- TEDx ----------

def tedx_for_client(c: dict, n: int) -> list[Post]:
    cands = tedx.candidates_for(c, limit=100)
    if not cands:
        return []
    picks = agent.ask_json(
        f"You match author clients to TEDx events.\nClient file:\n{_profile_text(c)}\n{_team_history(c)}\n\n"
        f"Events (ted.com list, open to attendees, not yet reviewed):\n{json.dumps(cands, ensure_ascii=False)}\n\n"
        f"Pick up to {n} events worth applying to for this client. TEDx organizers favor local speakers, so weigh "
        "the client's location and ties to the place. Skip what the team's past skips suggest they don't want. "
        'Return [{"ext_id": "...", "fit_score": 1-10, "fit_reason": "one line"}] best first. Only fit_score >= 6.')
    out = []
    by_id = {e["ext_id"]: e for e in cands}
    for p in picks[:n]:
        ev = by_id.get(str(p.get("ext_id")))
        if not ev:
            continue
        details = {}
        try:
            d = tedx.event_details(ev["url"])
            details = {"event_website": d.get("event_website", ""), "apply_links": d.get("apply_links", [])[:5],
                       "emails": d.get("emails", [])[:5]}
        except Exception as e:  # noqa: BLE001
            details = {"details_error": str(e)[:150]}
        apply_url = (details.get("apply_links") or [{}])[0].get("url", "")
        o, created = store.add_opportunity(
            c["id"], "tedx", ev["ext_id"], source="ted.com", name=ev["name"], url=ev["url"],
            event_date=ev["date"], location=", ".join(x for x in (ev["city"], ev["country"]) if x),
            apply_url=apply_url, contact_email=(details.get("emails") or [""])[0],
            fit_score=int(p.get("fit_score") or 0), fit_reason=p.get("fit_reason", ""),
            data={"type": ev["type"], **details})
        if created:
            out.append(Post(card_text(o), opp_id=o["id"]))
    return out


# ---------- Podcasts ----------

def podcasts_for_client(c: dict, n: int) -> list[Post]:
    p = c["profile"]
    queries = p.get("podcast_keywords") or []
    if isinstance(queries, str):
        queries = [q.strip() for q in queries.split(",") if q.strip()]
    if not queries:
        queries = (p.get("topics") or [])[:3] if isinstance(p.get("topics"), list) else []
    found: dict[str, dict] = {}
    errors = []
    if config.LISTENNOTES_API_KEY:
        for q in queries[:4]:
            try:
                for show in podcasts.listennotes_search(q):
                    found.setdefault(show["ext_id"], {**show, "source": "Listen Notes"})
            except Exception as e:  # noqa: BLE001
                errors.append(str(e)[:120])
    if any(k.lower() == c["name"].lower() for k in config.PODMATCH_ACCOUNTS):
        try:
            txt = podcasts.podmatch_page_text(c["name"])
            shows = agent.ask_json(
                "This is the text of a PodMatch guest account's matches page. List every podcast show in it as "
                '[{"name": "...", "host": "...", "url": "podmatch link if shown", "description": "..."}].\n\n' + txt)
            for s in shows:
                key = "pm:" + (s.get("url") or s.get("name", "")).lower()
                found.setdefault(key, {"ext_id": key, "name": s.get("name", ""), "url": s.get("url", ""),
                                       "publisher": s.get("host", ""), "description": s.get("description", ""),
                                       "email": "", "source": "PodMatch"})
        except Exception as e:  # noqa: BLE001
            errors.append(f"PodMatch: {str(e)[:150]}")
    already = {o["ext_id"] for o in store.list_opportunities(c["id"], kind="podcast")}
    cands = [s for k, s in found.items() if k not in already]
    out = []
    if cands:
        picks = agent.ask_json(
            f"You book author clients as podcast guests.\nClient file:\n{_profile_text(c)}\n{_team_history(c)}\n\n"
            f"Shows:\n{json.dumps(cands, ensure_ascii=False)[:40000]}\n\nPick up to {n} shows where this author "
            'would be a strong guest. Return [{"ext_id": "...", "fit_score": 1-10, "fit_reason": "one line"}], '
            "only fit_score >= 6.")
        by_id = {s["ext_id"]: s for s in cands}
        for pk in picks[:n]:
            s = by_id.get(str(pk.get("ext_id")))
            if not s:
                continue
            o, created = store.add_opportunity(
                c["id"], "podcast", s["ext_id"], source=s["source"], name=s["name"], url=s.get("url", ""),
                contact_email=s.get("email", ""), fit_score=int(pk.get("fit_score") or 0),
                fit_reason=pk.get("fit_reason", ""),
                data={"publisher": s.get("publisher", ""), "description": s.get("description", ""),
                      "episodes": s.get("episodes")})
            if created:
                out.append(Post(card_text(o), opp_id=o["id"]))
    if errors:
        out.append(Post(f"Podcast search for {c['name']} hit a problem:\n- " + "\n- ".join(errors)))
    return out


# ---------- morning ----------

def morning_scan() -> list[Post]:
    posts: list[Post] = []
    clients = store.list_clients("active")
    if not clients:
        return [Post("Good morning. No active author clients on file yet, so no search today. "
                     "Tell me about a client and I'll start tomorrow morning.")]
    r = tedx.refresh_events()
    head = f"Good morning. Searched ted.com ({r['events_seen']} events, {len(r['new'])} new since last time)"
    if r["errors"]:
        head += f"\nted.com problems: {'; '.join(r['errors'][:2])}"
    if r["events_seen"] == 0:
        head += "\nI couldn't read any TEDx events. The ted.com page may have changed. Gerald, run /selftest."
    posts.append(Post(head + ". Here's what fits each client. Tap Want or Skip."))
    n = config.MORNING_PICKS_PER_CLIENT
    for c in clients:
        before = len(posts)
        for fn in (tedx_for_client, podcasts_for_client):
            try:
                posts += fn(c, n)
            except Exception as e:  # noqa: BLE001
                log.exception("%s failed for %s", fn.__name__, c["name"])
                posts.append(Post(f"{fn.__name__.split('_')[0].upper()} search for {c['name']} failed: {str(e)[:200]}"))
        if len(posts) == before:
            posts.append(Post(f"{c['name']}: nothing new worth flagging today."))
    posts += status_digest()
    posts += followups_due()
    return posts


def status_digest() -> list[Post]:
    lines = []
    for c in store.list_clients("active"):
        opps = store.list_opportunities(c["id"])
        by = {s: [o for o in opps if o["status"] == s] for s in ("wanted", "applying", "applied", "pending", "accepted", "declined")}
        if not any(by.values()):
            continue
        lines.append(f"{c['name']}: {len(by['applied'])} applied, {len(by['pending'])} pending, "
                     f"{len(by['accepted'])} booked, {len(by['declined'])} declined, "
                     f"{len(by['wanted']) + len(by['applying'])} to apply")
    return [Post("Where things stand:\n- " + "\n- ".join(lines))] if lines else []


def followups_due() -> list[Post]:
    """Applied/pending items with no reply for FOLLOWUP_AFTER_DAYS: draft a polite follow-up for approval."""
    posts = []
    cutoff = datetime.now(timezone.utc) - timedelta(days=config.FOLLOWUP_AFTER_DAYS)
    for o in store.list_opportunities(None, ["applied", "pending"]):
        last_out, last_in = store.last_outbound(o["id"]), store.last_inbound(o["id"])
        if not last_out or (last_in and last_in["ts"] > last_out["ts"]):
            continue
        if datetime.fromisoformat(last_out["ts"]) > cutoff or o["data"].get("followups", 0) >= 2:
            continue
        c = store.get_client(o["client_id"])
        if not c or c["status"] != "active":
            continue
        d = agent.ask_json(
            f"Write a short, polite follow-up email from Leaders Brands about {c['name']} for {o['name']}. "
            f"Our last email:\nSubject: {last_out['subject']}\n{last_out['body'][:2000]}\n"
            'Return {"subject": "...", "body": "..."}. 60-90 words, no pressure, one clear question.')
        payload = {"opp_id": o["id"], "to": last_out["to_addr"], "cc": "", "subject": d["subject"],
                   "body": d["body"], "reply_to": last_out["message_id"]}
        store.update_opportunity(o["id"], data={"followups": o["data"].get("followups", 0) + 1})
        summary = (f"Follow-up for #{o['id']} {o['name']} ({c['name']}), no reply in "
                   f"{config.FOLLOWUP_AFTER_DAYS}+ days\nTo: {last_out['to_addr']}\nCC: {config.HEAD_OF_OPS_EMAIL}\n"
                   f"Subject: {d['subject']}\n\n{d['body']}")
        aid = store.add_approval("email", payload, summary, 0, "agent")
        posts.append(Post(summary, approval_id=aid))
    return posts


# ---------- inbox ----------

def check_inbox() -> list[Post]:
    posts = []
    for m in mailer.fetch_new():
        try:
            if podcasts.is_podmatch_email(m["from"]):
                posts += handle_podmatch_email(m)
                continue
            refs = [m["in_reply_to"]] + m["references"].split()
            oid = store.opp_for_message_ids(refs)
            if not oid:
                cands = store.opps_for_address(m["from"])
                oid = cands[0]["id"] if len(cands) == 1 else None
            if not oid:
                low = (m["subject"] + " " + m["body"][:500]).lower()
                if any(w in low for w in ("tedx", "podcast", "speaker", "episode", "interview")):
                    posts.append(Post(f"Email I couldn't match to an application:\nFrom: {m['from_name']} <{m['from']}>\n"
                                      f"Subject: {m['subject']}\n\n{m['body'][:700]}\n\nTell me which client/opportunity it's for."))
                continue
            posts += handle_reply(oid, m)
        except Exception as e:  # noqa: BLE001
            log.exception("inbox item failed")
            posts.append(Post(f"Couldn't process an email from {m.get('from')}: {str(e)[:200]}"))
    return posts


def handle_reply(oid: int, m: dict) -> list[Post]:
    o = store.get_opportunity(oid)
    c = store.get_client(o["client_id"])
    store.log_email(oid, "in", m["message_id"], m["in_reply_to"], m["from"], m["to"], m["cc"], m["subject"], m["body"])
    r = agent.ask_json(
        f"An organizer/host replied about {c['name']} for {o['name']} ({o['kind']}). Current status: {o['status']}.\n"
        f"Subject: {m['subject']}\n{m['body'][:4000]}\n\n"
        'Return {"status": one of accepted|declined|pending|applied (no change), "summary": "1-2 lines", '
        '"they_need": "what they ask from us, or empty", "dates": "any dates/deadlines mentioned, or empty"}')
    st = r.get("status") if r.get("status") in store.STATUSES else "pending"
    store.update_opportunity(oid, who="email", status=st, note=r.get("summary", ""))
    text = (f"Reply on #{oid} {o['name']} ({c['name']}) from {m['from']}\nStatus: {st}\n{r.get('summary', '')}")
    if r.get("they_need"):
        text += f"\nThey need: {r['they_need']}"
    if r.get("dates"):
        text += f"\nDates: {r['dates']}"
    text += "\nReply to me here if you want me to draft the response."
    return [Post(text, opp_id=None)]


def handle_podmatch_email(m: dict) -> list[Post]:
    clients = store.list_clients("active")
    if not clients:
        return []
    r = agent.ask_json(
        "This email is from PodMatch. Which of our clients is it for, and which podcast shows does it mention?\n"
        f"Clients: {[c['name'] for c in clients]}\nTo: {m['to']}\nSubject: {m['subject']}\n{m['body'][:5000]}\n"
        'Return {"client": "exact client name or empty", "kind": "matches|message|booking|other", '
        '"summary": "one line", "shows": [{"name": "...", "host": "...", "url": "..."}]}')
    c = store.get_client(r.get("client") or "") if r.get("client") else None
    posts = []
    if not c:
        return [Post(f"PodMatch email I couldn't tie to a client: {m['subject']}\n{r.get('summary', '')}")]
    for s in r.get("shows") or []:
        key = "pm:" + (s.get("url") or s.get("name", "")).lower()
        o, created = store.add_opportunity(c["id"], "podcast", key, source="PodMatch email", name=s.get("name", ""),
                                           url=s.get("url", ""), fit_score=0,
                                           fit_reason=f"PodMatch {r.get('kind')}: {r.get('summary', '')}"[:300],
                                           data={"host": s.get("host", "")})
        if created:
            posts.append(Post(card_text(o), opp_id=o["id"]))
    if not posts:
        posts.append(Post(f"PodMatch ({c['name']}): {r.get('summary', m['subject'])}"))
    return posts


# ---------- learning ----------

def learn_from_decisions(client_id: int) -> None:
    """Every few Want/Skip taps, refresh what the agent has learned about the team's taste for this client."""
    c = store.get_client(client_id)
    n = int(store.get_setting(f"decisions:{client_id}", "0")) + 1
    store.set_setting(f"decisions:{client_id}", str(n))
    if n % 4:
        return
    wanted = store.list_opportunities(client_id, ["wanted", "applying", "applied", "pending", "accepted"])[:30]
    skipped = store.list_opportunities(client_id, "skipped")[:30]
    fmt = lambda os: [{"name": o["name"], "kind": o["kind"], "location": o["location"], "type": o["data"].get("type"),
                       "reason": o["fit_reason"]} for o in os]
    r = agent.ask_json(
        f"Current notes on what the team wants for {c['name']}: {c['learned'] or 'none'}\n"
        f"Picked: {json.dumps(fmt(wanted), ensure_ascii=False)}\nSkipped: {json.dumps(fmt(skipped), ensure_ascii=False)}\n"
        'Update the notes: patterns in what they pick and skip (places, event types, show sizes, niches). '
        'Under 100 words. Return {"learned": "..."}')
    store.set_learned(client_id, r.get("learned", c["learned"]))


def card_text(o: dict) -> str:
    c = store.get_client(o["client_id"]) or {"name": "?"}
    kind = "TEDx" if o["kind"] == "tedx" else "Podcast"
    lines = [f"{kind} #{o['id']} for {c['name']}: {o['name']}"]
    if o["event_date"]:
        lines.append(f"- Date: {o['event_date']}")
    if o["location"]:
        lines.append(f"- Where: {o['location']}")
    if o["fit_score"]:
        lines.append(f"- Fit: {o['fit_score']}/10. {o['fit_reason']}")
    elif o["fit_reason"]:
        lines.append(f"- {o['fit_reason']}")
    if o["apply_url"]:
        lines.append(f"- Apply: {o['apply_url']}")
    elif o["kind"] == "tedx":
        lines.append("- No speaker application link found yet")
    if o["url"]:
        lines.append(f"- Link: {o['url']}")
    return "\n".join(lines)
