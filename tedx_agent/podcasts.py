"""Podcast discovery: Listen Notes API, PodMatch match emails, and PodMatch browser login (backup)."""
from __future__ import annotations

import logging
import re

import httpx

from . import config

log = logging.getLogger(__name__)
LN_BASE = "https://listen-api.listennotes.com/api/v2"


def listennotes_search(query: str, language: str = "English", min_episodes: int = 20,
                       active_days: int = 60, page: int = 0) -> list[dict]:
    """Interview-style shows on a topic that published in the last `active_days`."""
    if not config.LISTENNOTES_API_KEY:
        raise RuntimeError("LISTENNOTES_API_KEY is not set, so podcast search is off. PodMatch still works.")
    params = {"q": query, "type": "podcast", "language": language, "offset": page * 10,
              "sort_by_date": 0, "only_in": "title,description"}
    r = httpx.get(f"{LN_BASE}/search", params=params, timeout=30,
                  headers={"X-ListenAPI-Key": config.LISTENNOTES_API_KEY})
    r.raise_for_status()
    out = []
    import time
    cutoff_ms = (time.time() - active_days * 86400) * 1000
    for p in r.json().get("results", []):
        if (p.get("total_episodes") or 0) < min_episodes:
            continue
        if (p.get("latest_pub_date_ms") or 0) < cutoff_ms:
            continue
        out.append({
            "ext_id": f"ln:{p['id']}",
            "name": p.get("title_original", ""),
            "publisher": p.get("publisher_original", ""),
            "url": p.get("website") or p.get("listennotes_url", ""),
            "listennotes_url": p.get("listennotes_url", ""),
            "email": p.get("email") or "",
            "episodes": p.get("total_episodes"),
            "description": re.sub(r"<[^>]+>", "", p.get("description_original", ""))[:500],
            "audience_score": p.get("listen_score"),
        })
    return out


def is_podmatch_email(from_addr: str) -> bool:
    return any(d in (from_addr or "").lower() for d in config.PODMATCH_SENDER_DOMAINS)


# ---------- PodMatch browser (backup path) ----------

def podmatch_page_text(client_name: str, url: str | None = None, max_chars: int = 15000) -> str:
    """Sign in to the client's PodMatch account and return the text of the matches page (or `url`).

    PodMatch has no API and its pages can change, so we hand the page text to Claude to read
    instead of relying on fixed selectors. Messaging hosts inside PodMatch is left to the team.
    """
    acct = next((v for k, v in config.PODMATCH_ACCOUNTS.items() if k.lower() == client_name.lower()), None)
    if not acct:
        raise RuntimeError(f"No PodMatch login saved for {client_name}. Add it to PODMATCH_ACCOUNTS in Railway.")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise RuntimeError("Playwright is not installed in this build.") from e
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(config.PODMATCH_LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
            page.fill("input[type=email], input[name*=email i]", acct["email"])
            page.fill("input[type=password]", acct["password"])
            page.keyboard.press("Enter")
            page.wait_for_load_state("networkidle", timeout=45000)
            if "sign" in page.url.lower() and "in" in page.url.lower():
                raise RuntimeError("PodMatch login did not go through (check the saved password, or a code/CAPTCHA "
                                   "is required, which the team has to do by hand).")
            page.goto(url or config.PODMATCH_MATCHES_URL, wait_until="networkidle", timeout=45000)
            text = page.inner_text("body")
        finally:
            browser.close()
    return re.sub(r"\n\s*\n+", "\n\n", text)[:max_chars]
