"""Email over SMTP/IMAP. Every outgoing email CCs the Head of Operations, enforced here."""
from __future__ import annotations

import email
import imaplib
import logging
import re
import smtplib
import ssl
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, make_msgid, parseaddr

from . import config, store

log = logging.getLogger(__name__)


def _split(addrs) -> list[str]:
    if not addrs:
        return []
    if isinstance(addrs, str):
        addrs = [addrs]
    return [a for _, a in getaddresses(addrs) if a]


def with_ops_cc(to: list[str], cc: list[str]) -> list[str]:
    """CC list with the Head of Operations always present (and never duplicated in To)."""
    ops = config.HEAD_OF_OPS_EMAIL.lower()
    cc = [c for c in cc if c.lower() != ops]
    if ops and ops not in [t.lower() for t in to]:
        cc.append(formataddr((config.HEAD_OF_OPS_NAME, config.HEAD_OF_OPS_EMAIL)) if config.HEAD_OF_OPS_NAME
                  else config.HEAD_OF_OPS_EMAIL)
    return cc


def build_message(to, subject: str, body: str, cc=None, in_reply_to: str = "", references: str = "") -> EmailMessage:
    to_l = _split(to)
    cc_l = with_ops_cc(to_l, _split(cc))
    if not to_l:
        raise ValueError("No recipient email address")
    msg = EmailMessage()
    msg["From"] = formataddr((config.EMAIL_FROM_NAME, config.EMAIL_ADDRESS))
    msg["To"] = ", ".join(to_l)
    if cc_l:
        msg["Cc"] = ", ".join(cc_l)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=(config.EMAIL_ADDRESS.split("@")[-1] or "leadersbrands.ae"))
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = (references + " " + in_reply_to).strip()
    sig = config.EMAIL_SIGNATURE.strip()
    msg.set_content(body.rstrip() + ("\n\n" + sig if sig and sig not in body else ""))
    return msg


def send(opp_id: int | None, to, subject: str, body: str, cc=None, reply_to_message_id: str = "") -> dict:
    if not config.email_ready():
        raise RuntimeError("Email is not set up yet (EMAIL_ADDRESS / EMAIL_PASSWORD).")
    refs = ""
    if reply_to_message_id:
        refs = reply_to_message_id
    msg = build_message(to, subject, body, cc, in_reply_to=reply_to_message_id, references=refs)
    with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, context=ssl.create_default_context()) as s:
        s.login(config.EMAIL_ADDRESS, config.EMAIL_PASSWORD)
        s.send_message(msg)
    store.log_email(opp_id, "out", msg["Message-ID"], reply_to_message_id, config.EMAIL_ADDRESS,
                    msg["To"], msg.get("Cc", ""), subject, body)
    return {"message_id": msg["Message-ID"], "to": msg["To"], "cc": msg.get("Cc", "")}


def _decode(v) -> str:
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:  # noqa: BLE001
        return v or ""


def _body(m: email.message.Message) -> str:
    if m.is_multipart():
        for part in m.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition")):
                return part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
        for part in m.walk():
            if part.get_content_type() == "text/html":
                html = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
                return re.sub(r"<[^>]+>", " ", html)
        return ""
    return m.get_payload(decode=True).decode(m.get_content_charset() or "utf-8", "replace")


def strip_quoted(body: str) -> str:
    """Drop the quoted earlier thread so we only read the new reply."""
    out = []
    for line in body.splitlines():
        if line.startswith(">") or re.match(r"^On .+ wrote:$", line.strip()) or line.strip().startswith("-----Original"):
            break
        out.append(line)
    return "\n".join(out).strip()


def fetch_new(limit: int = 50) -> list[dict]:
    """New emails in INBOX since the last poll (first run only marks what's there as seen)."""
    if not config.email_ready():
        return []
    first_run = store.get_setting("mail_initialized") != "1"
    out = []
    with imaplib.IMAP4_SSL(config.IMAP_HOST, config.IMAP_PORT) as im:
        im.login(config.EMAIL_ADDRESS, config.EMAIL_PASSWORD)
        im.select("INBOX", readonly=True)
        typ, data = im.uid("search", None, "SINCE", _since_date())
        uids = data[0].split() if data and data[0] else []
        for uid in uids[-300:]:
            key = uid.decode()
            if store.mail_seen(key):
                continue
            store.mark_mail_seen(key)
            if first_run:
                continue
            typ, msg_data = im.uid("fetch", uid, "(BODY.PEEK[])")
            if not msg_data or not msg_data[0]:
                continue
            m = email.message_from_bytes(msg_data[0][1])
            from_addr = parseaddr(m.get("From", ""))[1]
            if from_addr.lower() == config.EMAIL_ADDRESS.lower():
                continue
            out.append({
                "uid": key, "from": from_addr, "from_name": _decode(parseaddr(m.get("From", ""))[0]),
                "to": m.get("To", ""), "cc": m.get("Cc", ""), "subject": _decode(m.get("Subject", "")),
                "message_id": m.get("Message-ID", ""), "in_reply_to": m.get("In-Reply-To", ""),
                "references": m.get("References", ""), "body": strip_quoted(_body(m))[:6000],
            })
            if len(out) >= limit:
                break
    store.set_setting("mail_initialized", "1")
    return out


def _since_date() -> str:
    from datetime import date, timedelta
    return (date.today() - timedelta(days=3)).strftime("%d-%b-%Y")
