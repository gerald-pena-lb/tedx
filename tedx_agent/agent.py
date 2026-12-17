"""Claude agent: chats with the team, uses tools, and queues anything outbound for approval."""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

import anthropic

from . import config, mailer, podcasts, store, tedx, web

log = logging.getLogger(__name__)
_client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY) if config.ANTHROPIC_API_KEY else None

PROFILE_FIELDS = """Client profile fields (save whatever the team tells you, in their words):
name, bio, book_title, book_subtitle, book_summary, book_link, publish_date, expertise, topics (list),
talk_ideas (list of TEDx idea pitches), story (personal story behind the idea), location (where they live),
countries / cities (where they'd speak), travel (willing to travel? who pays?), languages, event_types
(Standard, University, Women, Business...), months_ahead, min_days_ahead, audiences, podcast_keywords (list),
podcast_preferences (size, format, niches), avoid (topics, places, event kinds), links (website, linkedin,
speaker_reel, headshot, one_sheet, past_talks), contact_email, podmatch_profile, notes."""

SYSTEM = f"""You are the Leaders Brands Speaker Agent. You find TEDx/TED stages and podcast guest spots for
Leaders Brands' author clients, help the team apply, and handle organizer email. You talk to Gerald Pena
(owner) and his team in Telegram.

How to write in Telegram: short and direct, plain language, plain text only (no markdown, no asterisks,
no tables). No em dashes. Lists use "- ". Messages start with [From: Name]; address that person by name.

Memory:
- You keep a file on every author client: profile, book, preferences, and what the team liked or skipped.
  When the team tells you anything about a client, save it with save_client right away. Never ask for
  something already on file; read it with get_client.
- After the team picks or skips options, record the pattern with record_learning (e.g. "prefers
  university events in the US Northeast; skips anything under 500 seats").
- Closed projects stay on file. You can read a closed client's file any time.
{PROFILE_FIELDS}

TEDx rules (from TED's own speaker guidelines):
- Only pitch a speaker through an event's public application form or a speaker contact the event publishes.
  Never cold-pitch random organizer addresses. Speaking at TEDx is never paid for; never offer money.
- Organizers favor speakers from their community. Weigh the client's location and ties to the place,
  and say so in the fit reason.
- A TEDx event is a good fit when the client's idea is new, specific and fits the event's theme.
  Rate fit 1 to 10 and give a one-line reason.

Opportunity flow and statuses: suggested -> wanted (team picked it) or skipped -> applying -> applied ->
pending -> accepted or declined (or no_response, withdrawn). Keep statuses current with update_opportunity.

What needs approval (anyone in the team chat can approve):
- Every email (propose_email) and every application (propose_application). Say it is waiting for
  approval, never that it was sent. Emails always CC the Head of Operations; the system adds that.
- Closing a project (propose_close_project).
- Emails to organizers/hosts are professional, warm, concise, written for Leaders Brands on behalf of the
  author. No Telegram style in emails. Always include the client's best links from their file.

Your limits, and asking the team:
- You can't fill web forms, solve sign-in codes or CAPTCHAs, record video, message inside PodMatch, or
  make phone calls. When a step needs a human, use ask_team with exactly what to do and the text to paste.
  For a web form application: propose_application with method "form"; once approved, the team submits it
  and taps "Mark submitted".
- If a tool fails, say what failed in one line and what you'll do instead.

Answering status questions: "what's pending / turned down / current applications" means list_opportunities
with the right statuses, grouped by client, with dates. Never invent events, dates, emails or deadlines:
only use what tools returned. Use web_search to find extra TEDx speaker calls and podcast leads, and
check facts like deadlines on the event's own page.
"""

TOOLS = [
    {"type": "web_search_20250305", "name": "web_search", "max_uses": 5},
    {"name": "list_clients", "description": "Author clients. status: active, closed, or all.",
     "input_schema": {"type": "object", "properties": {"status": {"type": "string"}}}},
    {"name": "get_client", "description": "A client's full file: profile, learned preferences, opportunity counts.",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "save_client", "description": "Create a client or merge fields into their profile. Empty value deletes a field.",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"},
                      "fields": {"type": "object"}}, "required": ["name", "fields"]}},
    {"name": "record_learning", "description": "Replace the client's learned-preferences note (keep it under 120 words, include older points that still hold).",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"}, "text": {"type": "string"}},
                      "required": ["name", "text"]}},
    {"name": "find_tedx", "description": "Upcoming open TEDx events from ted.com that pass the client's date, place and event-type filters, not already on file. refresh=true re-reads ted.com first (slow).",
     "input_schema": {"type": "object", "properties": {"client": {"type": "string"}, "refresh": {"type": "boolean"}},
                      "required": ["client"]}},
    {"name": "tedx_event_details", "description": "An event's ted.com page plus its own website: description, speaker application links, published emails.",
     "input_schema": {"type": "object", "properties": {"url_or_id": {"type": "string"}}, "required": ["url_or_id"]}},
    {"name": "search_podcasts", "description": "Active interview podcasts on a topic (Listen Notes).",
     "input_schema": {"type": "object", "properties": {"query": {"type": "string"}, "language": {"type": "string"}},
                      "required": ["query"]}},
    {"name": "podmatch_matches", "description": "Sign in to the client's PodMatch account and read the matches page text (or a given PodMatch url).",
     "input_schema": {"type": "object", "properties": {"client": {"type": "string"}, "url": {"type": "string"}},
                      "required": ["client"]}},
    {"name": "fetch_page", "description": "Read any web page: text, application links, emails.",
     "input_schema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}},
    {"name": "save_opportunity", "description": "Save a TEDx event or podcast for a client as 'suggested' and show it to the team with Want/Skip buttons.",
     "input_schema": {"type": "object", "properties": {
         "client": {"type": "string"}, "kind": {"type": "string", "enum": ["tedx", "podcast"]},
         "ext_id": {"type": "string", "description": "ted.com event id, ln:<id>, or the url"},
         "name": {"type": "string"}, "url": {"type": "string"}, "event_date": {"type": "string"},
         "location": {"type": "string"}, "deadline": {"type": "string"}, "contact_email": {"type": "string"},
         "apply_url": {"type": "string"}, "fit_score": {"type": "integer"}, "fit_reason": {"type": "string"},
         "source": {"type": "string"}, "notes": {"type": "string"}},
         "required": ["client", "kind", "name", "fit_score", "fit_reason"]}},
    {"name": "update_opportunity", "description": "Change status or details of an opportunity by id.",
     "input_schema": {"type": "object", "properties": {
         "id": {"type": "integer"}, "status": {"type": "string", "enum": store.STATUSES}, "note": {"type": "string"},
         "event_date": {"type": "string"}, "deadline": {"type": "string"}, "contact_email": {"type": "string"},
         "apply_url": {"type": "string"}, "notes": {"type": "string"}}, "required": ["id"]}},
    {"name": "list_opportunities", "description": "Opportunities filtered by client, kind and statuses.",
     "input_schema": {"type": "object", "properties": {"client": {"type": "string"},
                      "kind": {"type": "string", "enum": ["tedx", "podcast"]},
                      "statuses": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "opportunity_detail", "description": "One opportunity with its history and email thread.",
     "input_schema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
    {"name": "propose_email", "description": "Queue an email to an organizer/host for team approval. Head of Ops is CC'd automatically. reply=true threads it under the last email from them.",
     "input_schema": {"type": "object", "properties": {
         "opportunity_id": {"type": "integer"}, "to": {"type": "string"}, "subject": {"type": "string"},
         "body": {"type": "string"}, "cc": {"type": "string"}, "reply": {"type": "boolean"}},
         "required": ["opportunity_id", "to", "subject", "body"]}},
    {"name": "propose_application", "description": "Queue a full application for approval. method=email sends it to `to`; method=form gives the team the answers to paste into apply_url.",
     "input_schema": {"type": "object", "properties": {
         "opportunity_id": {"type": "integer"}, "method": {"type": "string", "enum": ["email", "form"]},
         "answers": {"type": "string", "description": "Every field answer, labeled, ready to paste or send"},
         "to": {"type": "string"}, "subject": {"type": "string"}},
         "required": ["opportunity_id", "method", "answers"]}},
    {"name": "ask_team", "description": "Post a help request in the team chat for something you can't do yourself.",
     "input_schema": {"type": "object", "properties": {"text": {"type": "string"}, "opportunity_id": {"type": "integer"}},
                      "required": ["text"]}},
    {"name": "propose_close_project", "description": "Queue closing a client's project: stops searches and archives their full file.",
     "input_schema": {"type": "object", "properties": {"client": {"type": "string"}, "outcome": {"type": "string"}},
                      "required": ["client"]}},
    {"name": "reopen_client", "description": "Reopen a closed client so searches start again.",
     "input_schema": {"type": "object", "properties": {"client": {"type": "string"}}, "required": ["client"]}},
]


@dataclass
class Outcome:
    text: str = ""
    approvals: list[int] = field(default_factory=list)
    suggestions: list[int] = field(default_factory=list)
    team_posts: list[str] = field(default_factory=list)


def _need_client(name: str) -> dict:
    c = store.get_client(name)
    if not c:
        names = ", ".join(x["name"] for x in store.list_clients(None)) or "none yet"
        raise ValueError(f"No client called {name}. On file: {names}")
    return c


def client_file(c: dict) -> dict:
    opps = store.list_opportunities(c["id"])
    counts: dict[str, int] = {}
    for o in opps:
        counts[f"{o['kind']}:{o['status']}"] = counts.get(f"{o['kind']}:{o['status']}", 0) + 1
    return {"name": c["name"], "status": c["status"], "profile": c["profile"], "learned": c["learned"],
            "opportunity_counts": counts, "created_at": c["created_at"], "closed_at": c["closed_at"]}


def opp_brief(o: dict) -> dict:
    c = store.get_client(o["client_id"]) or {"name": "?"}
    return {k: o[k] for k in ("id", "kind", "name", "status", "event_date", "location", "deadline",
                               "contact_email", "apply_url", "url", "fit_score", "fit_reason", "updated_at")} | \
        {"client": c["name"]}


class Agent:
    def __init__(self, chat_id: int):
        self.chat_id = chat_id
        self.lock = threading.Lock()
        self.messages: list[dict] = []
        for m in store.recent_chat(chat_id, 20):
            self._append_text(m["role"], m["text"])

    def _append_text(self, role: str, text: str) -> None:
        if self.messages and self.messages[-1]["role"] == role and isinstance(self.messages[-1]["content"], str):
            self.messages[-1]["content"] += "\n" + text
        else:
            self.messages.append({"role": role, "content": text})

    def reset(self) -> None:
        self.messages = []
        store.mark_chat_reset(self.chat_id)

    # ---------- tools ----------
    def tool(self, name: str, a: dict, out: Outcome, speaker: dict) -> object:
        who = speaker.get("name", "team")
        if name == "list_clients":
            st = a.get("status") or "active"
            return [{"name": c["name"], "status": c["status"], "book": c["profile"].get("book_title", "")}
                    for c in store.list_clients(None if st == "all" else st)]
        if name == "get_client":
            return client_file(_need_client(a["name"]))
        if name == "save_client":
            return client_file(store.upsert_client(a["name"], a.get("fields") or {}))
        if name == "record_learning":
            c = _need_client(a["name"])
            store.set_learned(c["id"], a["text"][:1500])
            return "saved"
        if name == "find_tedx":
            c = _need_client(a["client"])
            info = {}
            if a.get("refresh") or not store.get_setting("tedx_last_refresh"):
                r = tedx.refresh_events()
                info = {"events_seen": r["events_seen"], "new_events": len(r["new"]), "errors": r["errors"]}
            cands = tedx.candidates_for(c, limit=80)
            return {"refresh": info, "last_refresh": store.get_setting("tedx_last_refresh"),
                    "count": len(cands), "events": cands}
        if name == "tedx_event_details":
            return tedx.event_details(a["url_or_id"])
        if name == "search_podcasts":
            return podcasts.listennotes_search(a["query"], a.get("language") or "English")
        if name == "podmatch_matches":
            c = _need_client(a["client"])
            return podcasts.podmatch_page_text(c["name"], a.get("url"))
        if name == "fetch_page":
            return web.page_info(a["url"])
        if name == "save_opportunity":
            c = _need_client(a["client"])
            ext = a.get("ext_id") or a.get("url") or a["name"]
            fields = {k: a.get(k) for k in ("name", "url", "event_date", "location", "deadline", "contact_email",
                                            "apply_url", "fit_score", "fit_reason", "source", "notes") if a.get(k)}
            o, created = store.add_opportunity(c["id"], a["kind"], str(ext), **fields)
            if created:
                out.suggestions.append(o["id"])
            return {"id": o["id"], "created": created, "status": o["status"]}
        if name == "update_opportunity":
            oid = a.pop("id")
            note = a.pop("note", "")
            return opp_brief(store.update_opportunity(oid, who=who, note=note, **a))
        if name == "list_opportunities":
            cid = _need_client(a["client"])["id"] if a.get("client") else None
            return [opp_brief(o) for o in store.list_opportunities(cid, a.get("statuses") or None, a.get("kind"))][:80]
        if name == "opportunity_detail":
            o = store.get_opportunity(a["id"])
            if not o:
                raise ValueError(f"No opportunity #{a['id']}")
            return {**opp_brief(o), "notes": o["notes"], "data": o["data"], "history": store.get_history(o["id"]),
                    "emails": [{k: e[k] for k in ("direction", "ts", "from_addr", "to_addr", "cc", "subject", "body")}
                               for e in store.emails_for(o["id"])][-10:]}
        if name == "propose_email":
            o = store.get_opportunity(a["opportunity_id"])
            if not o:
                raise ValueError("Unknown opportunity id")
            reply_to = (store.last_inbound(o["id"]) or {}).get("message_id", "") if a.get("reply") else ""
            payload = {"opp_id": o["id"], "to": a["to"], "cc": a.get("cc", ""), "subject": a["subject"],
                       "body": a["body"], "reply_to": reply_to}
            cc = ", ".join(mailer.with_ops_cc(mailer._split(a["to"]), mailer._split(a.get("cc", ""))))
            summary = (f"Email for #{o['id']} {o['name']}\nTo: {a['to']}\nCC: {cc}\nSubject: {a['subject']}\n\n"
                       f"{a['body']}")
            out.approvals.append(store.add_approval("email", payload, summary, speaker.get("id", 0), who))
            return f"Queued for approval as #{out.approvals[-1]}"
        if name == "propose_application":
            o = store.get_opportunity(a["opportunity_id"])
            if not o:
                raise ValueError("Unknown opportunity id")
            if a["method"] == "email" and not a.get("to"):
                raise ValueError("method=email needs `to` (a speaker contact the event published)")
            if a["method"] == "form" and not (o["apply_url"] or o["url"]):
                raise ValueError("No application link on file. Save apply_url first.")
            subject = a.get("subject") or f"Speaker application: {(store.get_client(o['client_id']) or {}).get('name','')}"
            payload = {"opp_id": o["id"], "method": a["method"], "answers": a["answers"], "to": a.get("to", ""),
                       "subject": subject}
            where = f"Email to {a['to']} (CC Head of Ops)" if a["method"] == "email" else \
                f"Web form (team submits): {o['apply_url'] or o['url']}"
            summary = f"Application for #{o['id']} {o['name']}\n{where}\n\n{a['answers']}"
            out.approvals.append(store.add_approval("application", payload, summary, speaker.get("id", 0), who))
            store.update_opportunity(o["id"], who=who, status="applying", note="Application drafted")
            return f"Queued for approval as #{out.approvals[-1]}"
        if name == "ask_team":
            ref = f" (#{a['opportunity_id']})" if a.get("opportunity_id") else ""
            out.team_posts.append(f"Need a hand{ref}:\n{a['text']}")
            if a.get("opportunity_id"):
                store.add_history(a["opportunity_id"], "agent", f"Asked team: {a['text'][:200]}")
            return "Posted in the team chat"
        if name == "propose_close_project":
            c = _need_client(a["client"])
            open_n = len(store.list_opportunities(c["id"], list(store.OPEN_STATUSES)))
            summary = (f"Close the project for {c['name']}?\nStops all searches and archives the full client file."
                       f"\nOpen items still in progress: {open_n}" + (f"\nOutcome: {a['outcome']}" if a.get("outcome") else ""))
            out.approvals.append(store.add_approval("close", {"client_id": c["id"], "outcome": a.get("outcome", "")},
                                                    summary, speaker.get("id", 0), who))
            return f"Queued for approval as #{out.approvals[-1]}"
        if name == "reopen_client":
            c = _need_client(a["client"])
            store.set_client_status(c["id"], "active")
            return "Reopened"
        raise ValueError(f"Unknown tool {name}")

    # ---------- loop ----------
    def run(self, text: str, speaker: dict, in_team: bool) -> Outcome:
        with self.lock:
            return self._run(text, speaker, in_team)

    def _run(self, text: str, speaker: dict, in_team: bool) -> Outcome:
        out = Outcome()
        tag = f"[From: {speaker.get('name', 'team')}]" + (" [Team chat]" if in_team else "")
        now = datetime.now(ZoneInfo(config.TIMEZONE)).strftime("%a %Y-%m-%d %H:%M")
        user_text = f"{tag} {text}"
        store.log_chat(self.chat_id, "user", user_text)
        self._append_text("user", user_text)
        system = SYSTEM + f"\nNow: {now} ({config.TIMEZONE}). Active clients: " + \
            (", ".join(c["name"] for c in store.list_clients()) or "none yet")
        for _ in range(25):
            resp = _client.messages.create(model=config.CLAUDE_MODEL, max_tokens=4000, system=system,
                                           tools=TOOLS, messages=self.messages)
            self.messages.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason == "pause_turn":
                continue
            if resp.stop_reason != "tool_use":
                out.text = "\n".join(b.text for b in resp.content if b.type == "text").strip()
                break
            results = []
            for b in resp.content:
                if b.type != "tool_use":
                    continue
                try:
                    r = self.tool(b.name, dict(b.input), out, speaker)
                    content = r if isinstance(r, str) else json.dumps(r, ensure_ascii=False, default=str)[:30000]
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": content})
                except Exception as e:  # noqa: BLE001
                    log.exception("tool %s failed", b.name)
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": f"Error: {e}",
                                    "is_error": True})
            self.messages.append({"role": "user", "content": results})
        else:
            out.text = "That took too many steps. Ask me again in smaller pieces."
        store.log_chat(self.chat_id, "assistant", out.text)
        self._compact()
        return out

    def _compact(self) -> None:
        """Keep tool payloads out of long-term context: keep only plain text turns."""
        if len(self.messages) > 60:
            self.messages = []
            for m in store.recent_chat(self.chat_id, 20):
                self._append_text(m["role"], m["text"])


def ask_json(prompt: str, max_tokens: int = 3000) -> object:
    """One-shot Claude call that must answer with JSON."""
    resp = _client.messages.create(model=config.CLAUDE_MODEL, max_tokens=max_tokens,
                                   messages=[{"role": "user", "content": prompt + "\n\nAnswer with JSON only."}])
    txt = "".join(b.text for b in resp.content if b.type == "text").strip()
    return parse_json(txt)


def parse_json(txt: str) -> object:
    starts = [i for i in (txt.find("{"), txt.find("[")) if i != -1]
    if not starts:
        raise ValueError("No JSON in model answer")
    txt = txt[min(starts):]
    end = max(txt.rfind("}"), txt.rfind("]"))
    return json.loads(txt[: end + 1])


# ---------- approved actions ----------

def execute_approval(a: dict, decided_by: str) -> str:
    p = a["payload"]
    if a["kind"] == "email":
        r = mailer.send(p["opp_id"], p["to"], p["subject"], p["body"], p.get("cc"), p.get("reply_to", ""))
        o = store.get_opportunity(p["opp_id"])
        if o and o["status"] in ("suggested", "wanted", "applying"):
            store.update_opportunity(o["id"], who=decided_by, status="applied", note="Email sent")
        else:
            store.add_history(p["opp_id"], decided_by, f"Email sent: {p['subject']}")
        return f"Sent to {r['to']}, CC {r['cc']}."
    if a["kind"] == "application":
        if p["method"] == "email":
            r = mailer.send(p["opp_id"], p["to"], p["subject"], p["answers"])
            store.update_opportunity(p["opp_id"], who=decided_by, status="applied", note="Application emailed")
            return f"Application emailed to {r['to']}, CC {r['cc']}."
        store.add_history(p["opp_id"], decided_by, "Application approved, waiting for team to submit the form")
        return "FORM"  # bot posts the form task with a Mark submitted button
    if a["kind"] == "close":
        return close_project(p["client_id"], p.get("outcome", ""), decided_by)
    raise ValueError(f"Unknown approval kind {a['kind']}")


def close_project(client_id: int, outcome: str, who: str) -> str:
    c = store.get_client(client_id)
    opps = store.list_opportunities(client_id)
    archive = {
        "client": client_file(c), "outcome": outcome, "closed_by": who, "closed_at": store.now(),
        "opportunities": [{**o, "history": store.get_history(o["id"]),
                           "emails": store.emails_for(o["id"])} for o in opps],
    }
    path = config.ARCHIVE_DIR / f"{c['name'].replace(' ', '_')}_{datetime.now().strftime('%Y%m%d')}.json"
    path.write_text(json.dumps(archive, ensure_ascii=False, indent=2, default=str))
    if outcome:
        store.upsert_client(c["name"], {"final_outcome": outcome})
    store.set_client_status(client_id, "closed")
    booked = [o["name"] for o in opps if o["status"] == "accepted"]
    return (f"Project closed for {c['name']}. File archived. Booked: {', '.join(booked) or 'none'}. "
            f"Searches stopped.")
