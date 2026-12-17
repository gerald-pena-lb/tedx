"""SQLite store: author clients, opportunities (TEDx + podcasts), emails, approvals, chat memory."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone

from . import config

_lock = threading.Lock()
_db = sqlite3.connect(config.DATA_DIR / "agent.db", check_same_thread=False)
_db.row_factory = sqlite3.Row
_db.executescript(
    """
    CREATE TABLE IF NOT EXISTS clients (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE COLLATE NOCASE,
        status TEXT DEFAULT 'active',          -- active | closed
        profile TEXT DEFAULT '{}',             -- JSON: bio, book, topics, preferences...
        learned TEXT DEFAULT '',               -- what the team's picks/skips taught the agent
        created_at TEXT, closed_at TEXT
    );
    CREATE TABLE IF NOT EXISTS opportunities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        client_id INTEGER, kind TEXT,          -- tedx | podcast
        source TEXT, ext_id TEXT, name TEXT, url TEXT,
        event_date TEXT, location TEXT, deadline TEXT,
        contact_email TEXT, apply_url TEXT,
        fit_score INTEGER, fit_reason TEXT,
        status TEXT DEFAULT 'suggested',
        notes TEXT DEFAULT '', data TEXT DEFAULT '{}',
        created_at TEXT, updated_at TEXT,
        UNIQUE (client_id, kind, ext_id)
    );
    CREATE TABLE IF NOT EXISTS history (
        id INTEGER PRIMARY KEY AUTOINCREMENT, opp_id INTEGER, ts TEXT, who TEXT, note TEXT
    );
    CREATE TABLE IF NOT EXISTS emails (
        id INTEGER PRIMARY KEY AUTOINCREMENT, opp_id INTEGER, direction TEXT,
        message_id TEXT, in_reply_to TEXT, from_addr TEXT, to_addr TEXT, cc TEXT,
        subject TEXT, body TEXT, ts TEXT
    );
    CREATE TABLE IF NOT EXISTS tedx_events (
        ext_id TEXT PRIMARY KEY, name TEXT, date TEXT, city TEXT, country TEXT,
        type TEXT, spaces TEXT, url TEXT, first_seen TEXT, last_seen TEXT
    );
    CREATE TABLE IF NOT EXISTS approvals (
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, payload TEXT, summary TEXT,
        status TEXT DEFAULT 'pending', requested_by INTEGER, requester_name TEXT,
        decided_by TEXT, created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS chat_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, role TEXT, text TEXT, ts TEXT
    );
    CREATE TABLE IF NOT EXISTS seen_mail (uid TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS do_not_send (email TEXT PRIMARY KEY COLLATE NOCASE, reason TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS templates (name TEXT PRIMARY KEY, body TEXT, ts TEXT);
    """
)
_db.commit()

STATUSES = [
    "suggested",    # agent found it, team hasn't decided
    "wanted",       # team wants it for this client
    "skipped",      # team passed
    # TEDx
    "forwarded",    # open application form handed to Ally; the author applies personally
    "inquired",     # General Outreach email sent (no form), waiting on the organizer
    "applying",     # fallback: agent drafted the application for the team to submit
    "applied",      # application submitted
    "pending",      # organizer replied, decision not final
    "accepted",     # TEDx slot confirmed
    # Podcasts
    "endorsed",     # endorsement email / PodMatch request sent
    "invited",      # host invited the author (counts as delivered, per the client agreement)
    "live",         # episode published
    # Either
    "declined",     # turned down, or the organizer doesn't take endorsements
    "no_response",
    "withdrawn",
]
OPEN_STATUSES = ("wanted", "forwarded", "inquired", "applying", "applied", "pending", "endorsed", "invited")

def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _q(sql: str, args: tuple | list = ()) -> list[sqlite3.Row]:
    with _lock:
        return _db.execute(sql, args).fetchall()


def _x(sql: str, args: tuple | list = ()) -> int:
    with _lock:
        cur = _db.execute(sql, args)
        _db.commit()
        return cur.lastrowid if cur.lastrowid else cur.rowcount


# ---------- clients ----------

def _client(row) -> dict | None:
    if not row:
        return None
    d = dict(row)
    d["profile"] = json.loads(d["profile"] or "{}")
    return d


def get_client(name_or_id) -> dict | None:
    if isinstance(name_or_id, int) or str(name_or_id).isdigit():
        rows = _q("SELECT * FROM clients WHERE id=?", (int(name_or_id),))
    else:
        rows = _q("SELECT * FROM clients WHERE name=?", (str(name_or_id).strip(),))
        if not rows:
            rows = _q("SELECT * FROM clients WHERE name LIKE ?", (f"%{str(name_or_id).strip()}%",))
    return _client(rows[0]) if len(rows) >= 1 else None


def list_clients(status: str | None = "active") -> list[dict]:
    if status:
        rows = _q("SELECT * FROM clients WHERE status=? ORDER BY name", (status,))
    else:
        rows = _q("SELECT * FROM clients ORDER BY status, name")
    return [_client(r) for r in rows]


def upsert_client(name: str, fields: dict) -> dict:
    """Merge fields into the client's profile (creates the client if new). Empty values delete a field."""
    # Exact name (or id) only, so a new "Ann Lee" never overwrites an existing "Joann Leeds".
    if str(name).isdigit():
        c = get_client(int(name))
    else:
        rows = _q("SELECT * FROM clients WHERE name=?", (name.strip(),))
        c = _client(rows[0]) if rows else None
    if not c:
        _x("INSERT INTO clients (name, profile, created_at) VALUES (?,?,?)", (name.strip(), "{}", now()))
        c = get_client(name.strip())
    profile = c["profile"]
    for k, v in fields.items():
        if v in (None, "", [], {}):
            profile.pop(k, None)
        else:
            profile[k] = v
    _x("UPDATE clients SET profile=? WHERE id=?", (json.dumps(profile, ensure_ascii=False), c["id"]))
    return get_client(c["id"])


def set_learned(client_id: int, text: str) -> None:
    _x("UPDATE clients SET learned=? WHERE id=?", (text, client_id))


def set_client_status(client_id: int, status: str) -> None:
    _x("UPDATE clients SET status=?, closed_at=? WHERE id=?",
       (status, now() if status == "closed" else None, client_id))


# ---------- opportunities ----------

def _opp(row) -> dict | None:
    if not row:
        return None
    d = dict(row)
    d["data"] = json.loads(d["data"] or "{}")
    return d


def add_opportunity(client_id: int, kind: str, ext_id: str, **f) -> tuple[dict, bool]:
    """Returns (opportunity, created). Existing ones are not duplicated."""
    rows = _q("SELECT * FROM opportunities WHERE client_id=? AND kind=? AND ext_id=?", (client_id, kind, ext_id))
    if rows:
        return _opp(rows[0]), False
    data = f.pop("data", {}) or {}
    cols = ["client_id", "kind", "ext_id", "data", "created_at", "updated_at"] + list(f.keys())
    vals = [client_id, kind, ext_id, json.dumps(data, ensure_ascii=False), now(), now()] + list(f.values())
    oid = _x(f"INSERT INTO opportunities ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)
    add_history(oid, "agent", f"Found ({f.get('source', kind)})")
    return get_opportunity(oid), True


def get_opportunity(oid: int) -> dict | None:
    return _opp((_q("SELECT * FROM opportunities WHERE id=?", (oid,)) or [None])[0])


ALLOWED_OPP_FIELDS = {"name", "url", "event_date", "location", "deadline", "contact_email", "apply_url",
                      "fit_score", "fit_reason", "status", "notes", "source"}


def update_opportunity(oid: int, who: str = "agent", note: str = "", data: dict | None = None, **f) -> dict:
    f = {k: v for k, v in f.items() if k in ALLOWED_OPP_FIELDS and v is not None}
    if "status" in f and f["status"] not in STATUSES:
        raise ValueError(f"Unknown status {f['status']}. Use one of: {', '.join(STATUSES)}")
    old = get_opportunity(oid)
    if not old:
        raise ValueError(f"No opportunity #{oid}")
    if data:
        merged = {**old["data"], **data}
        f["data"] = json.dumps(merged, ensure_ascii=False)
    if f:
        f["updated_at"] = now()
        _x(f"UPDATE opportunities SET {','.join(k + '=?' for k in f)} WHERE id=?", list(f.values()) + [oid])
    if "status" in f and f["status"] != old["status"]:
        add_history(oid, who, f"Status {old['status']} -> {f['status']}" + (f": {note}" if note else ""))
    elif note:
        add_history(oid, who, note)
    return get_opportunity(oid)


def list_opportunities(client_id: int | None = None, status: str | list | None = None,
                       kind: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM opportunities WHERE 1=1", []
    if client_id:
        sql += " AND client_id=?"
        args.append(client_id)
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    if status:
        sts = [status] if isinstance(status, str) else list(status)
        sql += f" AND status IN ({','.join('?' * len(sts))})"
        args += sts
    sql += " ORDER BY updated_at DESC"
    return [_opp(r) for r in _q(sql, args)]


def add_history(oid: int, who: str, note: str) -> None:
    _x("INSERT INTO history (opp_id, ts, who, note) VALUES (?,?,?,?)", (oid, now(), who, note))


def get_history(oid: int) -> list[dict]:
    return [dict(r) for r in _q("SELECT ts, who, note FROM history WHERE opp_id=? ORDER BY id", (oid,))]


# ---------- emails ----------

def log_email(opp_id: int | None, direction: str, message_id: str, in_reply_to: str, from_addr: str,
              to_addr: str, cc: str, subject: str, body: str) -> None:
    _x("INSERT INTO emails (opp_id, direction, message_id, in_reply_to, from_addr, to_addr, cc, subject, body, ts)"
       " VALUES (?,?,?,?,?,?,?,?,?,?)",
       (opp_id, direction, message_id, in_reply_to, from_addr, to_addr, cc, subject, body, now()))


def emails_for(opp_id: int) -> list[dict]:
    return [dict(r) for r in _q("SELECT * FROM emails WHERE opp_id=? ORDER BY id", (opp_id,))]


def opp_for_message_ids(ids: list[str]) -> int | None:
    ids = [i for i in ids if i]
    if not ids:
        return None
    rows = _q(f"SELECT opp_id FROM emails WHERE message_id IN ({','.join('?' * len(ids))}) AND opp_id IS NOT NULL",
              ids)
    return rows[0][0] if rows else None


def opps_for_address(addr: str) -> list[dict]:
    addr = (addr or "").lower()
    rows = _q("SELECT DISTINCT opp_id FROM emails WHERE direction='out' AND lower(to_addr) LIKE ?", (f"%{addr}%",))
    ids = [r[0] for r in rows if r[0]]
    ids += [r[0] for r in _q("SELECT id FROM opportunities WHERE lower(contact_email)=?", (addr,))]
    return [o for o in (get_opportunity(i) for i in dict.fromkeys(ids)) if o]


def last_outbound(opp_id: int) -> dict | None:
    rows = _q("SELECT * FROM emails WHERE opp_id=? AND direction='out' ORDER BY id DESC LIMIT 1", (opp_id,))
    return dict(rows[0]) if rows else None


def last_inbound(opp_id: int) -> dict | None:
    rows = _q("SELECT * FROM emails WHERE opp_id=? AND direction='in' ORDER BY id DESC LIMIT 1", (opp_id,))
    return dict(rows[0]) if rows else None


def mail_seen(uid: str) -> bool:
    return bool(_q("SELECT 1 FROM seen_mail WHERE uid=?", (uid,)))


def mark_mail_seen(uid: str) -> None:
    _x("INSERT OR IGNORE INTO seen_mail (uid) VALUES (?)", (uid,))


# ---------- TEDx event cache ----------

def save_tedx_event(ev: dict) -> bool:
    """Returns True if the event is new."""
    exists = _q("SELECT 1 FROM tedx_events WHERE ext_id=?", (ev["ext_id"],))
    if exists:
        _x("UPDATE tedx_events SET name=?, date=?, city=?, country=?, type=?, spaces=?, url=?, last_seen=?"
           " WHERE ext_id=?", (ev["name"], ev["date"], ev["city"], ev["country"], ev["type"], ev["spaces"],
                               ev["url"], now(), ev["ext_id"]))
        return False
    _x("INSERT INTO tedx_events (ext_id, name, date, city, country, type, spaces, url, first_seen, last_seen)"
       " VALUES (?,?,?,?,?,?,?,?,?,?)", (ev["ext_id"], ev["name"], ev["date"], ev["city"], ev["country"],
                                          ev["type"], ev["spaces"], ev["url"], now(), now()))
    return True


def tedx_events(date_from: str, date_to: str) -> list[dict]:
    return [dict(r) for r in _q("SELECT * FROM tedx_events WHERE date>=? AND date<=? ORDER BY date",
                                (date_from, date_to))]


# ---------- approvals ----------

def add_approval(kind: str, payload: dict, summary: str, requested_by: int = 0, requester_name: str = "") -> int:
    return _x("INSERT INTO approvals (kind, payload, summary, requested_by, requester_name, created_at)"
              " VALUES (?,?,?,?,?,?)", (kind, json.dumps(payload, ensure_ascii=False), summary,
                                         requested_by, requester_name, now()))


def get_approval(aid: int) -> dict | None:
    row = (_q("SELECT * FROM approvals WHERE id=?", (aid,)) or [None])[0]
    if not row:
        return None
    d = dict(row)
    d["payload"] = json.loads(d["payload"])
    return d


def decide_approval(aid: int, status: str, decided_by: str) -> bool:
    """False if it was already handled (prevents double sends)."""
    with _lock:
        cur = _db.execute("UPDATE approvals SET status=?, decided_by=? WHERE id=? AND status='pending'",
                          (status, decided_by, aid))
        _db.commit()
        return cur.rowcount == 1


def mark_approval_failed(aid: int) -> None:
    _x("UPDATE approvals SET status='failed' WHERE id=?", (aid,))


def pending_approvals() -> list[dict]:
    return [get_approval(r[0]) for r in _q("SELECT id FROM approvals WHERE status='pending' ORDER BY id")]


# ---------- settings + chat memory ----------

def get_setting(key: str, default: str = "") -> str:
    row = (_q("SELECT value FROM settings WHERE key=?", (key,)) or [None])[0]
    return row[0] if row else default


def set_setting(key: str, value: str) -> None:
    _x("INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)", (key, value))


def log_chat(chat_id: int, role: str, text: str) -> None:
    _x("INSERT INTO chat_log (chat_id, role, text, ts) VALUES (?,?,?,?)", (chat_id, role, text, now()))


def recent_chat(chat_id: int, limit: int = 30) -> list[dict]:
    since = int(get_setting(f"reset_after:{chat_id}", "0") or 0)
    rows = _q("SELECT role, text FROM chat_log WHERE chat_id=? AND id>? ORDER BY id DESC LIMIT ?",
              (chat_id, since, limit))
    return [dict(r) for r in reversed(rows)]


def mark_chat_reset(chat_id: int) -> None:
    set_setting(f"reset_after:{chat_id}", str(_q("SELECT COALESCE(MAX(id),0) FROM chat_log")[0][0]))


# ---------- do-not-send list (SOP: never delete, mark bad/bounced/shared addresses) ----------

def mark_do_not_send(email_addr: str, reason: str) -> None:
    _x("INSERT OR REPLACE INTO do_not_send (email, reason, ts) VALUES (?,?,?)", (email_addr.strip(), reason, now()))


def do_not_send_reason(email_addr: str) -> str | None:
    row = (_q("SELECT reason FROM do_not_send WHERE email=?", ((email_addr or "").strip(),)) or [None])[0]
    return row[0] if row else None


def endorsement_check(client_id: int, email_addr: str, show_name: str = "") -> dict:
    """SOP duplicate check before every podcast endorsement."""
    e = (email_addr or "").strip().lower()
    out = {"email": e, "do_not_send": do_not_send_reason(e), "already_for_this_author": [],
           "for_other_authors": [], "other_show_names": []}
    if not e:
        return out
    rows = _q("SELECT o.id, o.client_id, o.name, o.status, c.name FROM opportunities o JOIN clients c ON c.id=o.client_id"
              " WHERE lower(o.contact_email)=? AND o.kind='podcast'", (e,))
    sent = {"endorsed", "invited", "live", "declined", "no_response"}
    for oid, cid, name, status, cname in rows:
        if cid == client_id and status in sent:
            out["already_for_this_author"].append({"id": oid, "show": name, "status": status})
        elif cid != client_id and status in sent:
            out["for_other_authors"].append({"author": cname, "show": name})
        if show_name and name and name.strip().lower() != show_name.strip().lower():
            out["other_show_names"].append(name)
    out["other_show_names"] = sorted(set(out["other_show_names"]))
    out["ok_to_send"] = not out["do_not_send"] and not out["already_for_this_author"] and not out["other_show_names"]
    if out["other_show_names"]:
        out["note"] = "Same email under a different show name: shared/network address. Mark do-not-send, don't use."
    return out


def endorsements_today() -> int:
    from datetime import date
    return _q("SELECT COUNT(*) FROM history WHERE note LIKE 'Status % -> endorsed%' AND ts>=?",
              (date.today().isoformat(),))[0][0]


# ---------- email templates ----------

def set_template(name: str, body: str) -> None:
    _x("INSERT OR REPLACE INTO templates (name, body, ts) VALUES (?,?,?)", (name.strip().lower(), body, now()))


def templates() -> dict:
    return {r[0]: r[1] for r in _q("SELECT name, body FROM templates ORDER BY name")}
