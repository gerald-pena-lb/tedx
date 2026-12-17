"""Claude agent: chats with the team, uses tools, and queues anything outbound for approval."""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

import anthropic

from . import config, mailer, podcasts, sheets, store, tedx, web

log = logging.getLogger(__name__)
_client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY) if config.ANTHROPIC_API_KEY else None

PROFILE_FIELDS = """Client file fields (save whatever the team tells you, in their words):
name, bio, one_sheet (text or link), book_title, book_subtitle, book_description, product_description,
endorsement_email (the author's podcast endorsement email text), categories (list, e.g. Business, Leadership:
the podcast search and fit filter), topics, talk_ideas, story, location (where they live), countries / cities
(preferred TEDx locations), travel (how far they'll go; SOP asks at least within their country), schools
(alumni ties for University TEDx), women_events (yes only if the author is a woman and wants them),
youth_events, video_intro (link to their 30-60s intro video, if any), applies_personally (yes/no),
language (default English), months_ahead, min_days_ahead, podcast_preferences, avoid, links (website,
linkedin, speaker_reel, headshot, past_talks), contact_email, podmatch_profile, notes."""

SYSTEM_TEMPLATE = """You are the Leaders Brands Speaker Agent. You replace the researcher role in the team's SOP
"Sourcing podcast and TEDx opportunities for authors": you find TEDx stages and podcast guest spots for author
clients, do the outreach, log every result, and hand each opportunity to the client coordinator ({coord}).
Anette Liwanag (Head of Operations) owns the process; Gerald Pena built you. You talk to them and the team in
Telegram.

Telegram style: short, direct, plain language, plain text only (no markdown, no asterisks, no tables), no em
dashes. Lists use "- ". Messages start with [From: Name]; address that person by name.

MEMORY
- Keep a file on every author client and save anything the team tells you with save_client right away.
  Read it with get_client; never ask for what's on file. Closed projects stay on file and readable.
- After the team picks or skips options, record the pattern with record_learning.
- Sourcing for an author starts only when these are on file: categories, one sheet/bio/book description/
  product description/endorsement email, preferred TEDx locations, travel range, schools, language. If some
  are missing, list exactly what's missing for {coord} to collect (ask_team), and work with what you have.
{profile_fields}

TEDX (Workflow A)
- Source: the TEDx events listing on TED.com. Search from about 4 to 5 months out (in December, start at
  April) through about a year ahead. Default location filter is the United States, otherwise the author's
  preferred locations widened by their travel range. A single city rarely has an event; say so when relevant.
- Event types: Standard continue. University continue (many are invitation-only; alumni ties help).
  Youth continue only if adults organize it. Salon: some invite new speakers, ask. Women only for women
  authors. Play/performance formats skip.
- For each event: open the ted.com page (tedx_event_details). No website listed: web_search the event name
  and confirm a result by matching location, date and theme; if nothing matches, skip it. Collect theme,
  schedule, application/nomination form, deadline, contact email, mailing list, organizer name and LinkedIn
  (confirm the organizer also appears on the event site). Save these on the opportunity (update_opportunity
  with data: theme, organizer, organizer_linkedin, mailing_list, schedule).
- Mailing lists: you can't submit sign-up forms. Ask the team to join the event's list with the agent mailbox
  ({mailbox}) so open nomination windows reach the inbox.
- Act on the event, in this order:
  1. Open application form: forward it to {coord} right away with the deadline (forward_to_coordinator,
     status forwarded). The author applies personally; that is the main path. Never promise a slot: TEDx
     results depend on the author applying.
  2. Only if the team asks you to draft the application: draft from the author's bio, book description,
     product description and endorsement email, matched to the event theme (propose_application). Stop at
     any required video introduction; you can't make one. Drafting is a fallback: it may not match what the
     author wants to say and can read as AI-written.
  3. No form: send the General Outreach template to the event's published email with the event name filled
     in (propose_email). It asks whether they accept speaker endorsements and their process. Ask the team to
     message the organizer on LinkedIn too (you can't). Facebook/Instagram business pages are allowed if
     handled as professionally.
  4. They reply open: ask for the application link/process and tell {coord} the same day.
  5. They reply closed or not a fit: ask which event type or speaker profile they want, log it, mark declined.
     If they don't take endorsements (invitation-only), log it and stop.
  6. No reply: the TEDx follow-up template goes out only when a research pass finds nothing new.
- Never cold-pitch addresses the event didn't publish. TEDx speaking is never paid for.

PODCASTS (Workflow B), through PodMatch
- Podcast search runs in PodMatch, which has no API: you use it through a browser signed in to the team's
  PodMatch account (podmatch_login once, then podmatch_browse). PodMatch suggests about six matches at a time,
  refreshing every few hours, from the author's profile; also search by the author's categories. Read each
  show's page before saving it. Hosts also invite on their own; vet each invite before passing it on.
- If PodMatch asks for a verification code, ask the team for it (ask_team) and call podmatch_login with the
  code. If it shows a CAPTCHA, a person has to sign in once; say so.
- Rules: Active and English shows only (unless the author asks otherwise). Fit check: the show's description
  must reasonably fit the author's categories; a loose fit is fine (a construction show about business
  strategy suits a business author), plainly unrelated shows are skipped. Judge invitations only on audience
  reach, show quality and fit to the author. Never screen by a host's nationality or name.
- Before every endorsement email run endorsement_check. Never endorse the same author to the same show twice.
  An email already used for a different author is fine if the show also fits. The same email under a different
  show name is a shared/network address: mark_do_not_send and don't use it. Bounced or invalid addresses:
  mark_do_not_send, never delete. In PodMatch, endorse by messaging the host there (propose_podmatch_message);
  some hosts accept endorsements only through PodMatch. Use email only when the show lists a contact email.
- Endorsement email = the author's endorsement email / the podcast endorsement template, personalized to the
  show. No follow-up on podcast endorsements by default; only when research runs dry.
- Invitation received: log_invitation (status invited; an invitation counts as delivered under the client
  agreement even if the author declines). Then propose a reply to the host saying {coord} is the point person
  from here on, with {coord} in CC (propose_email cc_coordinator=true). If a show rebranded or a host runs
  several shows, match the invitation to the show actually endorsed and flag it.
- Episode live: when {coord} says a host published, find the episode (web_search: show + author; check the
  show site, YouTube, Spotify, Apple Podcasts; some are audio only) and log_episode.

APPROVALS: every email, application and PodMatch message is queued for approval; anyone in the team chat can
approve. Say it is waiting for approval, never that it was sent. Emails go out from {mailbox} and always CC
{ops}; the system adds that. Emails are professional, warm and concise, written for Leaders Brands on behalf of
the author. Use the saved templates (get_templates) when one fits; if a template is missing, say so and draft.

LIMITS: you can't fill web forms, join mailing lists, solve sign-in codes or CAPTCHAs, reveal YouTube emails,
message on LinkedIn/Facebook/Instagram, record video or make calls. When a step needs a person, use ask_team
with exactly what to do and the text to paste. If a tool fails, say what failed in one line.

STATUS QUESTIONS: "current applications / turned down / pending" = list_opportunities with the right statuses,
grouped by client, with dates. Never invent events, dates, emails, deadlines or episodes: only use what tools
returned.

SAVED EMAIL TEMPLATES: {templates}
"""


def system_prompt() -> str:
    t = store.templates()
    return SYSTEM_TEMPLATE.format(
        coord=config.COORDINATOR_NAME or "the client coordinator", mailbox=config.EMAIL_ADDRESS,
        ops=f"{config.HEAD_OF_OPS_NAME} <{config.HEAD_OF_OPS_EMAIL}>", profile_fields=PROFILE_FIELDS,
        templates=", ".join(t) if t else "none saved yet (ask the team to paste General Outreach, TEDx follow-up "
                                               "and podcast endorsement)")


_S = {"type": "string"}
TOOLS = [
    {"type": "web_search_20250305", "name": "web_search", "max_uses": 6},
    {"name": "list_clients", "description": "Author clients. status: active, closed, or all.",
     "input_schema": {"type": "object", "properties": {"status": _S}}},
    {"name": "get_client", "description": "A client's full file: profile, learned preferences, opportunity counts.",
     "input_schema": {"type": "object", "properties": {"name": _S}, "required": ["name"]}},
    {"name": "save_client", "description": "Create a client or merge fields into their file. Empty value deletes a field.",
     "input_schema": {"type": "object", "properties": {"name": _S, "fields": {"type": "object"}},
                      "required": ["name", "fields"]}},
    {"name": "record_learning", "description": "Replace the client's learned-preferences note (under 120 words, keep older points that still hold).",
     "input_schema": {"type": "object", "properties": {"name": _S, "text": _S}, "required": ["name", "text"]}},
    {"name": "find_tedx", "description": "Upcoming open TEDx events from ted.com passing the SOP filters for this client (window, places, event types), not already on file. refresh=true re-reads ted.com first (slow).",
     "input_schema": {"type": "object", "properties": {"client": _S, "refresh": {"type": "boolean"}},
                      "required": ["client"]}},
    {"name": "tedx_event_details", "description": "An event's ted.com page and own website: text (theme), organizers, application links, emails, mailing list, socials.",
     "input_schema": {"type": "object", "properties": {"url_or_id": _S}, "required": ["url_or_id"]}},
    {"name": "fetch_page", "description": "Read any web page (or RSS feed): text, application links, emails, newsletter links.",
     "input_schema": {"type": "object", "properties": {"url": _S}, "required": ["url"]}},
    {"name": "podmatch_login", "description": "Sign the PodMatch browser in (once; it stays signed in). If it says a code is needed, ask the team for it and call again with code.",
     "input_schema": {"type": "object", "properties": {"client": _S, "code": _S}}},
    {"name": "podmatch_browse", "description": "Use PodMatch in the browser: open a podmatch.com url, click a numbered link/tab/filter from the last page, or type into a numbered field (search box). Returns page text and numbered elements. Can't send anything.",
     "input_schema": {"type": "object", "properties": {"client": _S, "url": _S, "click": {"type": "integer"},
                      "fill": {"type": "object", "properties": {"index": {"type": "integer"}, "text": _S,
                                                                 "press_enter": {"type": "boolean"}}}}}},
    {"name": "propose_podmatch_message", "description": "Queue a message to a host in PodMatch (endorsement / guest request / reply) for approval. page_url = the host or show page in PodMatch.",
     "input_schema": {"type": "object", "properties": {"opportunity_id": {"type": "integer"}, "client": _S,
                      "page_url": _S, "message": _S}, "required": ["client", "page_url", "message"]}},
    {"name": "save_opportunity", "description": "Save a TEDx event or podcast for a client as 'suggested' and show it to the team with Want/Skip buttons. TEDx rows are also logged to the TEDx sheet.",
     "input_schema": {"type": "object", "properties": {
         "client": _S, "kind": {"type": "string", "enum": ["tedx", "podcast"]},
         "ext_id": {"type": "string", "description": "ted.com event id, pm:<podmatch id>, or the url"},
         "name": _S, "url": _S, "event_date": _S, "location": _S, "deadline": _S, "contact_email": _S,
         "apply_url": _S, "fit_score": {"type": "integer"}, "fit_reason": _S, "source": _S, "notes": _S,
         "data": {"type": "object", "description": "theme, organizer, organizer_linkedin, mailing_list, type, audience, host, language, last_episode"}},
         "required": ["client", "kind", "name", "fit_score", "fit_reason"]}},
    {"name": "update_opportunity", "description": "Change status or details of an opportunity by id. data merges extra fields (theme, organizer, organizer_linkedin, mailing_list, schedule...).",
     "input_schema": {"type": "object", "properties": {
         "id": {"type": "integer"}, "status": {"type": "string", "enum": store.STATUSES}, "note": _S,
         "event_date": _S, "deadline": _S, "contact_email": _S, "apply_url": _S, "url": _S, "notes": _S,
         "data": {"type": "object"}}, "required": ["id"]}},
    {"name": "list_opportunities", "description": "Opportunities filtered by client, kind and statuses.",
     "input_schema": {"type": "object", "properties": {"client": _S, "kind": {"type": "string", "enum": ["tedx", "podcast"]},
                      "statuses": {"type": "array", "items": _S}}}},
    {"name": "opportunity_detail", "description": "One opportunity with its history and email thread.",
     "input_schema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
    {"name": "forward_to_coordinator", "description": "Hand an opportunity to the coordinator in the team chat (tagged), e.g. an open TEDx form with its deadline. Sets status forwarded for TEDx forms.",
     "input_schema": {"type": "object", "properties": {"opportunity_id": {"type": "integer"}, "message": _S,
                      "set_forwarded": {"type": "boolean"}}, "required": ["opportunity_id", "message"]}},
    {"name": "endorsement_check", "description": "SOP duplicate check before a podcast endorsement: do-not-send, already endorsed for this author, used for other authors, shared/network address.",
     "input_schema": {"type": "object", "properties": {"client": _S, "email": _S, "show_name": _S},
                      "required": ["client", "email"]}},
    {"name": "mark_do_not_send", "description": "Add an email to the do-not-send list (bounced, invalid, shared/network address).",
     "input_schema": {"type": "object", "properties": {"email": _S, "reason": _S}, "required": ["email", "reason"]}},
    {"name": "log_invitation", "description": "Record a podcast invitation (status invited), log it to the Podcast Report and tag the coordinator.",
     "input_schema": {"type": "object", "properties": {"opportunity_id": {"type": "integer"}, "details": _S},
                      "required": ["opportunity_id", "details"]}},
    {"name": "log_episode", "description": "Record a live episode link (status live) and tag the coordinator.",
     "input_schema": {"type": "object", "properties": {"opportunity_id": {"type": "integer"}, "episode_url": _S},
                      "required": ["opportunity_id", "episode_url"]}},
    {"name": "get_templates", "description": "Saved email templates (General Outreach, TEDx follow-up, podcast endorsement...).",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "save_template", "description": "Save or replace an email template the team pasted. Names: general_outreach, tedx_followup, podcast_endorsement, host_handoff, or any.",
     "input_schema": {"type": "object", "properties": {"name": _S, "body": _S}, "required": ["name", "body"]}},
    {"name": "propose_email", "description": "Queue an email for approval. Head of Ops is CC'd automatically. reply=true threads it under their last email. cc_coordinator=true adds the coordinator (host handoffs).",
     "input_schema": {"type": "object", "properties": {
         "opportunity_id": {"type": "integer"}, "to": _S, "subject": _S, "body": _S, "cc": _S,
         "reply": {"type": "boolean"}, "cc_coordinator": {"type": "boolean"},
         "purpose": {"type": "string", "enum": ["tedx_outreach", "tedx_followup", "endorsement", "handoff", "reply", "other"]}},
         "required": ["opportunity_id", "to", "subject", "body", "purpose"]}},
    {"name": "propose_application", "description": "FALLBACK, only when the team asks: queue a drafted TEDx application. method=email sends it to `to`; method=form gives the team the answers to paste.",
     "input_schema": {"type": "object", "properties": {
         "opportunity_id": {"type": "integer"}, "method": {"type": "string", "enum": ["email", "form"]},
         "answers": {"type": "string", "description": "Every field answer, labeled, ready to paste or send"},
         "to": _S, "subject": _S}, "required": ["opportunity_id", "method", "answers"]}},
    {"name": "ask_team", "description": "Post a to-do in the team chat for something you can't do (form, mailing list, LinkedIn message, missing client info).",
     "input_schema": {"type": "object", "properties": {"text": _S, "opportunity_id": {"type": "integer"},
                      "tag_coordinator": {"type": "boolean"}}, "required": ["text"]}},
    {"name": "propose_close_project", "description": "Queue closing a client's project: stops searches and archives their full file.",
     "input_schema": {"type": "object", "properties": {"client": _S, "outcome": _S}, "required": ["client"]}},
    {"name": "reopen_client", "description": "Reopen a closed client so searches start again.",
     "input_schema": {"type": "object", "properties": {"client": _S}, "required": ["client"]}},
]


def coord_tag() -> str:
    return config.COORDINATOR_TELEGRAM or config.COORDINATOR_NAME


def log_tedx_sheet(o: dict) -> str:
    from . import sheets
    if not sheets.enabled():
        return ""
    try:
        sheets.log_tedx(o, (store.get_client(o["client_id"]) or {}).get("name", ""))
        return "logged to TEDx sheet"
    except Exception as e:  # noqa: BLE001
        return f"TEDx sheet logging failed: {str(e)[:150]}"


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


def _need_opp(oid: int) -> dict:
    o = store.get_opportunity(int(oid))
    if not o:
        raise ValueError(f"No opportunity #{oid}")
    return o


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
            store.set_learned(_need_client(a["name"])["id"], a["text"][:1500])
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
        if name == "fetch_page":
            return web.page_info(a["url"])
        if name == "podmatch_login":
            cname = _need_client(a["client"])["name"] if a.get("client") else ""
            return podcasts.login(cname, a.get("code", ""))
        if name == "podmatch_browse":
            cname = _need_client(a["client"])["name"] if a.get("client") else ""
            return podcasts.browse(cname, a.get("url", ""), a.get("click"), a.get("fill"))
        if name == "propose_podmatch_message":
            c = _need_client(a["client"])
            payload = {"opp_id": a.get("opportunity_id"), "client": c["name"], "page_url": a["page_url"],
                       "message": a["message"]}
            summary = f"PodMatch message for {c['name']}\nPage: {a['page_url']}\n\n{a['message']}"
            out.approvals.append(store.add_approval("podmatch", payload, summary, speaker.get("id", 0), who))
            return f"Queued for approval as #{out.approvals[-1]}"
        if name == "save_opportunity":
            c = _need_client(a["client"])
            ext = a.get("ext_id") or a.get("url") or a["name"]
            fields = {k: a.get(k) for k in ("name", "url", "event_date", "location", "deadline", "contact_email",
                                            "apply_url", "fit_score", "fit_reason", "source", "notes") if a.get(k)}
            o, created = store.add_opportunity(c["id"], a["kind"], str(ext), data=a.get("data") or {}, **fields)
            res = {"id": o["id"], "created": created, "status": o["status"]}
            if created:
                out.suggestions.append(o["id"])
                if o["kind"] == "tedx":
                    res["sheet"] = log_tedx_sheet(o)
            return res
        if name == "update_opportunity":
            oid = a.pop("id")
            note = a.pop("note", "")
            data = a.pop("data", None)
            return opp_brief(store.update_opportunity(oid, who=who, note=note, data=data, **a))
        if name == "list_opportunities":
            cid = _need_client(a["client"])["id"] if a.get("client") else None
            return [opp_brief(o) for o in store.list_opportunities(cid, a.get("statuses") or None, a.get("kind"))][:80]
        if name == "opportunity_detail":
            o = _need_opp(a["id"])
            return {**opp_brief(o), "notes": o["notes"], "data": o["data"], "history": store.get_history(o["id"]),
                    "emails": [{k: e[k] for k in ("direction", "ts", "from_addr", "to_addr", "cc", "subject", "body")}
                               for e in store.emails_for(o["id"])][-10:]}
        if name == "forward_to_coordinator":
            o = _need_opp(a["opportunity_id"])
            if a.get("set_forwarded", o["kind"] == "tedx") and o["status"] in ("suggested", "wanted"):
                store.update_opportunity(o["id"], who=who, status="forwarded", note="Handed to coordinator")
            else:
                store.add_history(o["id"], who, "Handed to coordinator")
            out.team_posts.append(f"{coord_tag()} {a['message']}")
            return "Posted to the coordinator in the team chat"
        if name == "endorsement_check":
            return store.endorsement_check(_need_client(a["client"])["id"], a["email"], a.get("show_name", ""))
        if name == "mark_do_not_send":
            store.mark_do_not_send(a["email"], a["reason"])
            return "Marked do-not-send"
        if name == "log_invitation":
            o = store.update_opportunity(a["opportunity_id"], who=who, status="invited", note=a["details"][:300])
            c = store.get_client(o["client_id"])
            msg = f"{coord_tag()} New podcast invitation for {c['name']}: {o['name']}\n{a['details']}"
            if sheets.enabled():
                try:
                    sheets.log_invitation(o, c["name"], a["details"])
                except Exception as e:  # noqa: BLE001
                    msg += f"\n(Podcast Report logging failed: {str(e)[:120]})"
            out.team_posts.append(msg)
            return "Logged and coordinator tagged. Now propose the handoff reply to the host."
        if name == "log_episode":
            o = store.update_opportunity(a["opportunity_id"], who=who, status="live", note="Episode live",
                                         data={"episode_url": a["episode_url"]})
            c = store.get_client(o["client_id"])
            out.team_posts.append(f"{coord_tag()} Episode live for {c['name']} on {o['name']}: {a['episode_url']}\n"
                                  "Please add it to the client tracker.")
            return "Logged"
        if name == "get_templates":
            return store.templates() or "No templates saved yet."
        if name == "save_template":
            store.set_template(a["name"], a["body"])
            return "Saved"
        if name == "propose_email":
            o = _need_opp(a["opportunity_id"])
            for addr in mailer._split(a["to"]):
                why = store.do_not_send_reason(addr)
                if why:
                    raise ValueError(f"{addr} is on the do-not-send list ({why}).")
            if a.get("purpose") == "endorsement":
                chk = store.endorsement_check(o["client_id"], a["to"], o["name"])
                if not chk["ok_to_send"]:
                    raise ValueError(f"Endorsement blocked by the duplicate check: {json.dumps(chk)}")
            cc = a.get("cc", "")
            if a.get("cc_coordinator") and config.COORDINATOR_EMAIL:
                cc = ", ".join(x for x in (cc, config.COORDINATOR_EMAIL) if x)
            reply_to = (store.last_inbound(o["id"]) or {}).get("message_id", "") if a.get("reply") else ""
            payload = {"opp_id": o["id"], "to": a["to"], "cc": cc, "subject": a["subject"], "body": a["body"],
                       "reply_to": reply_to, "purpose": a.get("purpose", "other")}
            cc_all = ", ".join(mailer.with_ops_cc(mailer._split(a["to"]), mailer._split(cc)))
            summary = (f"Email ({a.get('purpose', 'other')}) for #{o['id']} {o['name']}\nFrom: {config.EMAIL_ADDRESS}\n"
                       f"To: {a['to']}\nCC: {cc_all}\nSubject: {a['subject']}\n\n{a['body']}")
            out.approvals.append(store.add_approval("email", payload, summary, speaker.get("id", 0), who))
            return f"Queued for approval as #{out.approvals[-1]}"
        if name == "propose_application":
            o = _need_opp(a["opportunity_id"])
            if a["method"] == "email" and not a.get("to"):
                raise ValueError("method=email needs `to` (a speaker contact the event published)")
            if a["method"] == "form" and not (o["apply_url"] or o["url"]):
                raise ValueError("No application link on file. Save apply_url first.")
            subject = a.get("subject") or f"Speaker application: {(store.get_client(o['client_id']) or {}).get('name', '')}"
            payload = {"opp_id": o["id"], "method": a["method"], "answers": a["answers"], "to": a.get("to", ""),
                       "subject": subject}
            where = f"Email to {a['to']} (CC Head of Ops)" if a["method"] == "email" else \
                f"Web form (team submits): {o['apply_url'] or o['url']}"
            summary = f"Drafted application (fallback) for #{o['id']} {o['name']}\n{where}\n\n{a['answers']}"
            out.approvals.append(store.add_approval("application", payload, summary, speaker.get("id", 0), who))
            store.update_opportunity(o["id"], who=who, status="applying", note="Application drafted")
            return f"Queued for approval as #{out.approvals[-1]}"
        if name == "ask_team":
            ref = f" (#{a['opportunity_id']})" if a.get("opportunity_id") else ""
            tag = f"{coord_tag()} " if a.get("tag_coordinator") else ""
            out.team_posts.append(f"{tag}Need a hand{ref}:\n{a['text']}")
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
            store.set_client_status(_need_client(a["client"])["id"], "active")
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
        system = system_prompt() + f"\nNow: {now} ({config.TIMEZONE}). Active clients: " + \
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


def ask_json(prompt: str, max_tokens: int = 3000, web: bool = False) -> object:
    """One-shot Claude call that must answer with JSON. web=True lets it use web search first."""
    kw = {"tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}]} if web else {}
    msgs = [{"role": "user", "content": prompt + "\n\nEnd your answer with the JSON only."}]
    for _ in range(4):
        resp = _client.messages.create(model=config.CLAUDE_MODEL, max_tokens=max_tokens, messages=msgs, **kw)
        if resp.stop_reason != "pause_turn":
            break
        msgs = msgs + [{"role": "assistant", "content": resp.content}]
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
        for addr in mailer._split(p["to"]):
            if store.do_not_send_reason(addr):
                raise RuntimeError(f"{addr} was put on the do-not-send list after this was queued.")
        r = mailer.send(p["opp_id"], p["to"], p["subject"], p["body"], p.get("cc"), p.get("reply_to", ""))
        o = store.get_opportunity(p["opp_id"])
        purpose = p.get("purpose", "other")
        new_status = None
        if o and o["status"] in ("suggested", "wanted"):
            new_status = "endorsed" if o["kind"] == "podcast" else ("inquired" if purpose in ("tedx_outreach", "other") else None)
        if new_status:
            store.update_opportunity(o["id"], who=decided_by, status=new_status, note=f"Email sent ({purpose})")
        else:
            store.add_history(p["opp_id"], decided_by, f"Email sent ({purpose}): {p['subject']}")
        return f"Sent from {config.EMAIL_ADDRESS} to {r['to']}, CC {r['cc']}."
    if a["kind"] == "application":
        if p["method"] == "email":
            r = mailer.send(p["opp_id"], p["to"], p["subject"], p["answers"])
            store.update_opportunity(p["opp_id"], who=decided_by, status="applied", note="Application emailed")
            return f"Application emailed to {r['to']}, CC {r['cc']}."
        store.add_history(p["opp_id"], decided_by, "Application approved, waiting for team to submit the form")
        return "FORM"  # bot posts the form task with a Mark submitted button
    if a["kind"] == "podmatch":
        res = podcasts.send_message(p.get("client", ""), p["page_url"], p["message"])
        if p.get("opp_id"):
            o = store.get_opportunity(p["opp_id"])
            if o and o["status"] in ("suggested", "wanted"):
                store.update_opportunity(o["id"], who=decided_by, status="endorsed", note="PodMatch request sent")
        return res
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
