"""TEDx events from ted.com: the public events list, plus each event's page."""
from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime

from bs4 import BeautifulSoup

from . import config, store, web

log = logging.getLogger(__name__)
LIST_URL = "https://www.ted.com/tedx/events?page={page}"
EVENT_RE = re.compile(r"/tedx/events/(\d+)")
DATE_RE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                     r"\s+(\d{1,2}),\s+(\d{4})")
TYPES = ("Standard", "University", "Youth", "Salon", "Women", "Library", "Internal", "Business",
         "Event", "Countdown", "Live", "Studio", "Community")


def _iso(text: str) -> str:
    m = DATE_RE.search(text)
    if not m:
        return ""
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%B %d %Y").date().isoformat()
    except ValueError:
        return ""


def parse_list(html: str) -> list[dict]:
    """Parse one ted.com TEDx listing page. Works on the table layout (one <tr> per event)."""
    soup = BeautifulSoup(html, "html.parser")
    events: dict[str, dict] = {}
    for a in soup.find_all("a", href=EVENT_RE):
        ext_id = EVENT_RE.search(a["href"]).group(1)
        if ext_id in events:
            continue
        row = a.find_parent("tr") or a.find_parent("li") or a.parent
        cells = row.find_all("td") if row.name == "tr" else []
        name = " ".join(a.get_text(" ").split())
        ev_type = next((t for t in TYPES if name.endswith(t) and name != t), "")
        if ev_type:
            name = name[: -len(ev_type)].strip()
        row_text = " | ".join(row.get_text("|").split("|"))
        if not ev_type:
            ev_type = next((t for t in TYPES if re.search(rf"\b{t}\b", row_text) and t not in name), "")
        city = country = ""
        if len(cells) >= 3:
            parts = [p.strip() for p in cells[2].get_text("|").split("|") if p.strip() and p.strip() != "Location"]
            if parts:
                city, country = parts[0], (parts[-1] if len(parts) > 1 else "")
        spaces = ""
        if len(cells) >= 4:
            spaces = " ".join(cells[3].get_text(" ").split()).replace("Space avail.", "").strip()
        else:
            for s in ("Spaces available", "Sold out", "Invite only", "Happening now"):
                if s in row_text:
                    spaces = s
        events[ext_id] = {
            "ext_id": ext_id, "name": name, "date": _iso(row_text), "city": city, "country": country,
            "type": ev_type, "spaces": spaces, "url": f"https://www.ted.com/tedx/events/{ext_id}",
        }
    return list(events.values())


def refresh_events(pages: int | None = None) -> dict:
    """Walk the listing pages, cache every event. Returns counts and the new events."""
    pages = pages or config.TEDX_PAGES_TO_SCAN
    total, new, errors = 0, [], []
    for p in range(1, pages + 1):
        try:
            found = parse_list(web.get_html(LIST_URL.format(page=p)))
        except Exception as e:  # noqa: BLE001
            errors.append(f"page {p}: {e}")
            if len(errors) >= 3:
                break
            continue
        if not found:
            break  # past the last page (or the layout changed: see /selftest)
        for ev in found:
            total += 1
            if store.save_tedx_event(ev):
                new.append(ev)
        time.sleep(0.7)  # be polite to ted.com
    store.set_setting("tedx_last_refresh", store.now())
    return {"events_seen": total, "new": new, "errors": errors}


def open_to_speakers(ev: dict) -> bool:
    s = (ev.get("spaces") or "").lower()
    return not any(x in s for x in ("invite", "sold out", "no"))


def candidates_for(client: dict, limit: int = 120) -> list[dict]:
    """Code-side filter before Claude ranks: date window, open events, client's places and event types."""
    p = client["profile"]
    months = int(p.get("months_ahead") or 12)
    start = date.today().toordinal() + int(p.get("min_days_ahead") or 45)
    d_from = date.fromordinal(start).isoformat()
    d_to = date.fromordinal(date.today().toordinal() + months * 31).isoformat()
    places = [x.lower() for x in _as_list(p.get("countries")) + _as_list(p.get("cities"))]
    types_ok = [x.lower() for x in _as_list(p.get("event_types"))] or ["standard", "university", "women", "business"]
    already = {o["ext_id"] for o in store.list_opportunities(client["id"], kind="tedx")}
    out = []
    for ev in store.tedx_events(d_from, d_to):
        if ev["ext_id"] in already or not open_to_speakers(ev):
            continue
        if ev["type"] and ev["type"].lower() not in types_ok:
            continue
        if places and not any(pl in f"{ev['city']} {ev['country']}".lower() for pl in places):
            continue
        out.append(ev)
    return out[:limit]


def event_details(url_or_id: str) -> dict:
    """The event's ted.com page, plus its own website's speaker application links and contact emails."""
    url = url_or_id if str(url_or_id).startswith("http") else f"https://www.ted.com/tedx/events/{url_or_id}"
    info = web.page_info(url, max_chars=6000)
    site = next((l["url"] for l in info["external_links"]
                 if "ted.com" not in l["url"] and not any(s in l["url"] for s in
                 ("facebook.", "twitter.", "x.com", "instagram.", "linkedin.", "youtube.", "tiktok."))), "")
    out = {"ted_page": url, "summary_text": info["text"], "event_website": site,
           "apply_links": info["apply_links"], "emails": info["emails"],
           "social_links": [l["url"] for l in info["external_links"] if l["url"] != site][:10]}
    if site:
        try:
            s = web.page_info(site, max_chars=4000)
            out["website_text"] = s["text"]
            out["apply_links"] = web._dedupe(out["apply_links"] + s["apply_links"])
            out["emails"] = sorted(set(out["emails"]) | set(s["emails"]))
        except Exception as e:  # noqa: BLE001
            out["website_error"] = str(e)[:200]
    return out


def _as_list(v) -> list[str]:
    if not v:
        return []
    if isinstance(v, list):
        return [str(x) for x in v]
    return [x.strip() for x in str(v).split(",") if x.strip()]
