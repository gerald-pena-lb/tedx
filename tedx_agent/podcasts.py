"""PodMatch through a real browser (PodMatch has no API).

A headless Chromium runs on the server with a saved profile per PodMatch login under DATA_DIR, so it
signs in once and stays signed in. All browser work happens on one worker thread (Playwright is not
thread-safe). Reading and navigating run right away; sending anything to a host needs team approval.
"""
from __future__ import annotations

import logging
import queue
import re
import threading
from concurrent.futures import Future

from . import config

log = logging.getLogger(__name__)
SEND_WORDS = re.compile(r"\b(send|submit|confirm|book|accept|decline|delete|remove|pay|upgrade|purchase|schedule)\b", re.I)


def login_for(client_name: str = "") -> tuple[str, dict]:
    """(profile key, {"email","password"}) for a client, falling back to the default PodMatch login."""
    for k, v in config.PODMATCH_LOGINS.items():
        if client_name and k.lower() == client_name.lower():
            return k, v
    if config.PODMATCH_EMAIL:
        return "default", {"email": config.PODMATCH_EMAIL, "password": config.PODMATCH_PASSWORD}
    raise RuntimeError("No PodMatch login set. Add PODMATCH_EMAIL / PODMATCH_PASSWORD (or PODMATCH_LOGINS) in Railway.")


def ready() -> bool:
    return bool(config.PODMATCH_EMAIL or config.PODMATCH_LOGINS)


class _Worker:
    def __init__(self) -> None:
        self.q: queue.Queue = queue.Queue()
        self.contexts: dict = {}
        self.pw = None
        threading.Thread(target=self._loop, daemon=True, name="podmatch-browser").start()

    def _loop(self) -> None:
        while True:
            fn, fut = self.q.get()
            try:
                fut.set_result(fn())
            except Exception as e:  # noqa: BLE001
                fut.set_exception(e)

    def run(self, fn, timeout: float = 180):
        fut: Future = Future()
        self.q.put((fn, fut))
        return fut.result(timeout=timeout)

    def page(self, key: str):
        if self.pw is None:
            from playwright.sync_api import sync_playwright
            self.pw = sync_playwright().start()
        ctx = self.contexts.get(key)
        if ctx is None:
            d = config.DATA_DIR / "podmatch" / re.sub(r"[^A-Za-z0-9_-]", "_", key)
            d.mkdir(parents=True, exist_ok=True)
            ctx = self.pw.chromium.launch_persistent_context(str(d), headless=True, viewport={"width": 1366, "height": 900})
            self.contexts[key] = ctx
        return ctx.pages[0] if ctx.pages else ctx.new_page()


_w: _Worker | None = None


def _worker() -> _Worker:
    global _w
    if _w is None:
        _w = _Worker()
    return _w


def _snapshot(page, max_chars: int = 12000) -> dict:
    """Page text plus a numbered list of links/buttons/inputs the agent can use."""
    items = page.evaluate("""() => {
      const out = []; let i = 0;
      for (const el of document.querySelectorAll('a[href], button, [role=button], input, textarea, select')) {
        const r = el.getBoundingClientRect();
        if (!r.width || !r.height || getComputedStyle(el).visibility === 'hidden') continue;
        const label = (el.innerText || el.value || el.placeholder || el.getAttribute('aria-label') || el.name || '').trim().slice(0, 80);
        if (!label && el.tagName !== 'INPUT' && el.tagName !== 'TEXTAREA') continue;
        el.setAttribute('data-agent-idx', String(i));
        out.push({i: i++, tag: el.tagName.toLowerCase(), type: el.type || '', text: label, href: el.href || ''});
        if (i >= 150) break;
      }
      return out;
    }""")
    text = re.sub(r"\n\s*\n+", "\n\n", page.inner_text("body"))
    return {"url": page.url, "title": page.title(), "text": text[:max_chars], "elements": items}


def _needs_login(page) -> bool:
    u = page.url.lower()
    return any(w in u for w in ("signin", "sign-in", "login", "log-in")) or bool(page.query_selector("input[type=password]"))


def login(client_name: str = "", code: str = "") -> dict:
    key, cred = login_for(client_name)

    def go():
        page = _worker().page(key)
        if code:
            box = page.query_selector("input[autocomplete=one-time-code], input[name*=code i], input[id*=code i], "
                                      "input[inputmode=numeric]")
            if not box:
                return {"status": "no code box on the page", **_snapshot(page, 3000)}
            box.fill(code)
            page.keyboard.press("Enter")
            page.wait_for_load_state("networkidle", timeout=45000)
        else:
            page.goto(config.PODMATCH_HOME_URL, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_load_state("networkidle", timeout=45000)
            if not _needs_login(page):
                return {"status": "already signed in", "url": page.url}
            if "login" not in page.url.lower() and "sign" not in page.url.lower():
                page.goto(config.PODMATCH_LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
            page.fill("input[type=email], input[name*=email i], input[id*=email i]", cred["email"])
            page.fill("input[type=password]", cred["password"])
            page.keyboard.press("Enter")
            page.wait_for_load_state("networkidle", timeout=45000)
        body = page.inner_text("body").lower()
        if any(w in body for w in ("captcha", "i'm not a robot", "verify you are human")):
            return {"status": "captcha: a person has to sign in once (see README)", "url": page.url}
        if any(w in body for w in ("verification code", "enter the code", "one-time", "6-digit", "check your email")):
            return {"status": "code needed: ask the team for the PodMatch code, then call podmatch_login with code"}
        if _needs_login(page):
            return {"status": "login failed: check the saved email/password", "url": page.url,
                    "page_text": body[:800]}
        return {"status": "signed in", "url": page.url}
    return _worker().run(go)


def browse(client_name: str = "", url: str = "", click: int | None = None, fill: dict | None = None,
           max_chars: int = 12000) -> dict:
    """Open a PodMatch page, or click a numbered link/tab/filter, or type into a search box. Never sends."""
    key, _ = login_for(client_name)

    def go():
        page = _worker().page(key)
        if url:
            if "podmatch.com" not in url:
                raise ValueError("Only podmatch.com pages here; use fetch_page for other sites.")
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        if fill:
            el = page.query_selector(f"[data-agent-idx='{int(fill['index'])}']")
            if not el:
                raise ValueError("That field number isn't on the page any more; browse again.")
            el.fill(str(fill.get("text", "")))
            if fill.get("press_enter"):
                el.press("Enter")
        if click is not None:
            el = page.query_selector(f"[data-agent-idx='{int(click)}']")
            if not el:
                raise ValueError("That element number isn't on the page any more; browse again.")
            label = (el.inner_text() or el.get_attribute("value") or "").strip()
            if SEND_WORDS.search(label):
                raise PermissionError(f"'{label}' would send or change something. Use propose_podmatch_message "
                                      "so the team approves it.")
            el.click()
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:  # noqa: BLE001
            pass
        if _needs_login(page):
            return {"status": "signed out: call podmatch_login first", "url": page.url}
        return _snapshot(page, max_chars)
    return _worker().run(go)


def send_message(client_name: str, page_url: str, message: str) -> str:
    """Approved: open the host/show page, open its message box, type the message, send."""
    key, _ = login_for(client_name)

    def go():
        page = _worker().page(key)
        page.goto(page_url, wait_until="networkidle", timeout=45000)
        if _needs_login(page):
            raise RuntimeError("PodMatch is signed out. Ask me to log in again, then re-approve.")
        opener = page.get_by_role("button", name=re.compile(r"message|send request|request|contact|pitch", re.I)).first
        if opener.count():
            opener.click()
            page.wait_for_timeout(1500)
        box = page.locator("textarea, [contenteditable=true]").last
        if not box.count():
            raise RuntimeError("Couldn't find a message box on that page.")
        box.fill(message)
        send = page.get_by_role("button", name=re.compile(r"^\s*(send|submit)", re.I)).last
        if not send.count():
            raise RuntimeError("Couldn't find the Send button.")
        send.click()
        page.wait_for_timeout(2500)
        return "Message sent in PodMatch."
    return _worker().run(go)


def is_podmatch_email(from_addr: str) -> bool:
    return any(d in (from_addr or "").lower() for d in config.PODMATCH_SENDER_DOMAINS)
