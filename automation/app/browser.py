"""Browser sessions: one persistent Chrome profile per platform.

A persistent profile (data/browser/<platform>/) keeps cookies, local storage
and device fingerprints between runs, so you log in once by hand
(`python -m app.run login <platform>`) and every later run is already signed
in. That is both more reliable and less bot-like than replaying a saved
storage_state file, which is what v1 did.
"""
import logging
import random
import time
from contextlib import contextmanager
from datetime import datetime

from playwright.sync_api import sync_playwright, BrowserContext, Page

from app.config import BROWSER, BROWSER_DIR, DEBUG_DIR

logger = logging.getLogger("browser")

_ARGS = ["--disable-blink-features=AutomationControlled", "--no-first-run", "--no-default-browser-check"]


@contextmanager
def session(platform: str, headless=None):
    """Yields (context, page) for the platform's persistent profile."""
    profile_dir = BROWSER_DIR / platform
    profile_dir.mkdir(parents=True, exist_ok=True)
    headless = BROWSER.get("headless", False) if headless is None else headless
    with sync_playwright() as p:
        kwargs = dict(
            user_data_dir=str(profile_dir),
            headless=headless,
            args=_ARGS,
            viewport={"width": 1366, "height": 860},
            locale="en-IN",
            timezone_id="Asia/Kolkata",
            slow_mo=BROWSER.get("slow_mo_ms", 0) or None,
            ignore_default_args=["--enable-automation"],
        )
        if BROWSER.get("channel"):
            kwargs["channel"] = BROWSER["channel"]
        try:
            ctx: BrowserContext = p.chromium.launch_persistent_context(**kwargs)
        except Exception as e:
            if "channel" not in kwargs:
                raise
            logger.warning("Could not launch %s (%s); falling back to bundled Chromium", kwargs["channel"], e)
            kwargs.pop("channel")
            ctx = p.chromium.launch_persistent_context(**kwargs)
        ctx.set_default_timeout(20000)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            yield ctx, page
        finally:
            try:
                ctx.close()
            except Exception:       # already closed (user closed the window)
                pass


def pause(a: float = 1.2, b: float = 3.0) -> None:
    """Short human-ish pause between UI actions."""
    time.sleep(random.uniform(a, b))


def snapshot(page: Page, platform: str, label: str) -> str:
    """Save screenshot + HTML for debugging. Returns the file stem."""
    DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    stem = DEBUG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{platform}_{label}"
    try:
        page.screenshot(path=f"{stem}.png", full_page=False)
        (stem.with_suffix(".html")).write_text(page.content())
    except Exception as e:
        logger.warning("snapshot failed: %s", e)
    return str(stem)


def first_visible(scope, selectors: list, timeout_ms: int = 0):
    """First visible element among CSS selectors / Locators, or None."""
    deadline = time.time() + timeout_ms / 1000
    while True:
        for sel in selectors:
            loc = scope.locator(sel) if isinstance(sel, str) else sel
            try:
                n = loc.count()
            except Exception:
                continue
            for i in range(min(n, 10)):
                el = loc.nth(i)
                try:
                    if el.is_visible():
                        return el
                except Exception:
                    pass
        if time.time() >= deadline:
            return None
        time.sleep(0.3)
