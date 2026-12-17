"""Optional: append rows to the team's Google Sheets (TEDx sheet, Podcast Report).

Needs a Google service account (GOOGLE_SERVICE_ACCOUNT_JSON) shared as Editor on each sheet. The file
must be a real Google Sheet; an uploaded .xlsx can't be written through the API (File > Save as Google Sheets).
The agent's own database stays the source of truth; failures here are reported, never fatal.
"""
from __future__ import annotations

import json
import logging
from urllib.parse import quote

from . import config

log = logging.getLogger(__name__)
_session = None


def enabled() -> bool:
    return bool(config.GOOGLE_SERVICE_ACCOUNT_JSON)


def _sess():
    global _session
    if _session is None:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(
            json.loads(config.GOOGLE_SERVICE_ACCOUNT_JSON),
            scopes=["https://www.googleapis.com/auth/spreadsheets"])
        _session = AuthorizedSession(creds)
    return _session


def append(sheet_id: str, tab: str, row: list) -> None:
    if not (enabled() and sheet_id):
        return
    rng = quote(f"'{tab}'!A1", safe="")
    r = _sess().post(
        f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/{rng}:append",
        params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
        json={"values": [[("" if v is None else str(v)) for v in row]]}, timeout=30)
    if r.status_code >= 300:
        raise RuntimeError(f"Google Sheets {r.status_code}: {r.text[:200]}")


def link(url: str, label: str) -> str:
    if not url:
        return label
    return f'=HYPERLINK("{url.replace(chr(34), "")}","{label.replace(chr(34), "")}")'


def log_tedx(o: dict, client_name: str) -> None:
    """SOP columns: name linked to website, application link, location, event date, theme, deadline,
    contact email, organizer LinkedIn, date researched, plus client and coordinator tag."""
    d = o["data"]
    append(config.TEDX_SHEET_ID, config.TEDX_SHEET_TAB, [
        link(d.get("event_website") or o["url"], o["name"]), o["apply_url"], o["location"], o["event_date"],
        d.get("theme", ""), o["deadline"], o["contact_email"], d.get("organizer_linkedin", ""),
        o["created_at"][:10], client_name, f"+{config.COORDINATOR_NAME}" if config.COORDINATOR_NAME else ""])


def log_invitation(o: dict, client_name: str, details: str) -> None:
    append(config.PODCAST_REPORT_SHEET_ID, config.PODCAST_REPORT_TAB, [
        client_name, link(o["url"], o["name"]), o["contact_email"], details, o["updated_at"][:10],
        o["data"].get("episode_url", "")])
