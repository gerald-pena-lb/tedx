"""Fetch web pages as readable text, and pull out links and email addresses."""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
APPLY_WORDS = ("speaker", "speak", "apply", "application", "nominat", "call-for", "callfor", "submit",
               "proposal", "forms.gle", "docs.google.com/forms", "typeform", "jotform", "airtable")
JUNK_EMAIL = ("example.com", "sentry", "wixpress", ".png", ".jpg", ".gif", "@2x", "domain.com")


def get_html(url: str, timeout: float = 25) -> str:
    r = httpx.get(url, headers={"User-Agent": UA, "Accept-Language": "en"}, timeout=timeout,
                  follow_redirects=True)
    r.raise_for_status()
    return r.text


def page_info(url: str, max_chars: int = 12000) -> dict:
    """Readable text + links that look like speaker applications + emails on the page."""
    html = get_html(url)
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg"]):
        t.decompose()
    links, apply_links, newsletter_links = [], [], []
    for a in soup.find_all("a", href=True):
        href = urljoin(url, a["href"].strip())
        if not href.startswith("http"):
            continue
        label = " ".join(a.get_text(" ").split())[:80]
        links.append({"text": label, "url": href})
        blob = (href + " " + label).lower()
        if any(w in blob for w in APPLY_WORDS):
            apply_links.append({"text": label, "url": href})
        if any(w in blob for w in ("newsletter", "subscribe", "mailing list", "mailchimp", "eepurl", "substack")):
            newsletter_links.append({"text": label, "url": href})
    emails = sorted({e for e in EMAIL_RE.findall(html) if not any(j in e.lower() for j in JUNK_EMAIL)})
    for a in soup.find_all("a", href=True):
        if a["href"].lower().startswith("mailto:"):
            emails.append(a["href"][7:].split("?")[0])
    text = re.sub(r"\n\s*\n+", "\n\n", soup.get_text("\n"))
    return {
        "url": url,
        "title": (soup.title.get_text().strip() if soup.title else ""),
        "text": text[:max_chars],
        "apply_links": _dedupe(apply_links)[:15],
        "emails": sorted(set(emails))[:15],
        "newsletter_links": _dedupe(newsletter_links)[:5],
        "has_signup_form": bool(soup.find("input", attrs={"type": "email"})),
        "all_links": _dedupe(links)[:120],
        "external_links": _dedupe([l for l in links if urlparse(l["url"]).netloc != urlparse(url).netloc])[:40],
    }


def _dedupe(links: list[dict]) -> list[dict]:
    seen, out = set(), []
    for l in links:
        if l["url"] not in seen:
            seen.add(l["url"])
            out.append(l)
    return out
