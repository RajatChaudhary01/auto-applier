"""Shared platform interface + the multi-step apply loop every platform reuses.

A platform subclass implements:
    is_logged_in()                         -> bool
    search(query, location, limit)         -> list[Job]
    fetch_description(job)                 -> Job   (full JD text, easy_apply flag)
    apply(job, resume_path, submit)        -> ApplyResult

Search prefers the site's own JSON (API responses the page loads, or
__NEXT_DATA__), which survives redesigns far better than CSS class names.
Apply flows use role/text locators ("button named Apply") for the same reason.
"""
import json
import logging
import re
import time
from typing import Callable, Optional

from playwright.sync_api import Page, BrowserContext

from app import forms
from app.browser import pause, snapshot, first_visible
from app.models import Job, ApplyResult, APPLIED, READY, MANUAL, FAILED

logger = logging.getLogger("platform")


def _rx(pattern: str):
    """Case-insensitive regex for Playwright locators. Playwright serializes the regex as
    /source/flags inside its selector, so an unescaped "/" breaks the selector (and
    first_visible() would silently treat that as "not found")."""
    return re.compile(re.sub(r"(?<!\\)/", r"\\/", pattern), re.I)


class Platform:
    name = "base"
    home_url = ""
    login_url = ""

    def __init__(self, ctx: BrowserContext, page: Page):
        self.ctx = ctx
        self.page = page
        self.log = logging.getLogger(self.name)

    # ------------------------------------------------------------ interface
    def is_logged_in(self) -> bool:
        raise NotImplementedError

    def search(self, query: str, location: str, limit: int) -> list:
        raise NotImplementedError

    def fetch_description(self, job: Job) -> Job:
        return job

    def extra_search(self) -> list:
        """Jobs from a source that isn't query x location (e.g. Naukri's Neo job agent).
        Called once per run after the normal searches; results are scored like any other."""
        return []

    def search_key(self, query: str, location: str):
        """What a search actually fetches; the pipeline runs each key once per day's run.
        Category-based sites (Wellfound, Cutshort) map many queries to one page."""
        return (query.lower(), location.lower())

    def apply(self, job: Job, resume_path: str, submit: bool) -> ApplyResult:
        raise NotImplementedError

    # ------------------------------------------------------------ helpers
    def goto(self, url: str, wait_ms: int = 2500) -> None:
        self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        self.page.wait_for_timeout(wait_ms)

    def goto_capture(self, url: str, match: Callable[[str], bool], wait_ms: int = 6000,
                     scroll: bool = False) -> list:
        """Navigate and return the parsed JSON bodies of responses whose URL matches."""
        bodies = []

        def on_response(resp):
            try:
                if match(resp.url) and "json" in resp.headers.get("content-type", ""):
                    bodies.append(resp.json())
            except Exception:
                pass

        self.page.on("response", on_response)
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
            deadline = time.time() + wait_ms / 1000
            while time.time() < deadline:
                self.page.wait_for_timeout(500)
                if bodies and not scroll:
                    self.page.wait_for_timeout(800)
                    break
            if scroll:
                for _ in range(4):
                    self.page.mouse.wheel(0, 2500)
                    self.page.wait_for_timeout(1200)
        finally:
            self.page.remove_listener("response", on_response)
        return bodies

    def next_data(self) -> Optional[dict]:
        """Parsed __NEXT_DATA__ JSON of the current page (Next.js sites)."""
        raw = self.page.evaluate("() => document.getElementById('__NEXT_DATA__')?.textContent || null")
        return json.loads(raw) if raw else None

    def api_get(self, url: str, headers: Optional[dict] = None) -> dict:
        """GET JSON with the browser profile's cookies."""
        resp = self.ctx.request.get(url, headers=headers or {}, timeout=30000)
        if not resp.ok:
            raise RuntimeError(f"{self.name}: GET {url[:120]} -> {resp.status}")
        return resp.json()

    def page_fetch_json(self, url: str):
        """GET JSON with fetch() from inside the current page (same origin), for APIs that
        reject requests missing the page's own headers. Returns None on a non-2xx."""
        status, body = self.page.evaluate("""async u => {
            const r = await fetch(u, {credentials: 'include', headers: {'Accept': 'application/json'}});
            return [r.status, await r.json().catch(() => null)];
        }""", url)
        if not 200 <= status < 300:
            self.log.warning("GET %s -> %s", url[:120], status)
            return None
        return body

    def button(self, pattern: str, scope=None, timeout_ms: int = 0):
        """First visible button/link whose accessible name matches `pattern` (regex, case-insensitive)."""
        root = scope or self.page
        rx = _rx(pattern)
        return first_visible(root, [root.get_by_role("button", name=rx), root.get_by_role("link", name=rx)],
                             timeout_ms=timeout_ms)

    def login_prompt_visible(self) -> bool:
        """A visible Login / Sign in button means we're logged out."""
        return self.button(r"^\s*(candidate )?(log ?in|sign ?in)(\s*/\s*(register|sign ?up))?\s*$") is not None

    def text_visible(self, pattern: str, scope=None) -> bool:
        root = scope or self.page
        try:
            return root.get_by_text(_rx(pattern)).first.is_visible()
        except Exception:
            return False

    def is_hit_target(self, el) -> bool:
        """True if the browser's topmost element at `el`'s centre is `el` itself (or inside it)."""
        try:
            return el.evaluate("""e => { const r = e.getBoundingClientRect();
                const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                return !!top && e.contains(top); }""")
        except Exception:
            return False

    def snap(self, label: str) -> str:
        return snapshot(self.page, self.name, label)

    # ------------------------------------------------------------ one-click apply
    def simple_apply(self, job: Job, resume_path: Optional[str], submit: bool, *,
                     apply_pattern: str = r"^\s*(easy |quick |1-click |one click )?apply( now)?\s*$",
                     already_pattern: str = r"\b(already applied|applied on|application sent|you applied)\b|^\s*applied\s*$",
                     success_pattern: str = r"(successfully applied|application (has been )?(sent|submitted)|"
                                            r"you have applied|thanks for applying|applied successfully)",
                     external_pattern: str = r"apply on (company|employer)('s)? (site|website)|company site",
                     dialog_selector: str = '[role="dialog"]:visible, dialog[open]:visible, .modal:visible',
                     next_pattern: str = r"^(next|continue|save( and|&) continue|proceed)$",
                     submit_pattern: str = r"^(submit|send|apply|submit application|send application)$",
                     go: bool = True) -> ApplyResult:
        """Apply flow for sites where the first Apply click IS the application
        (Naukri, Hirist, Foundit, Instahyre, Cutshort, ...), optionally followed
        by a question dialog.

        Dry run (submit=False) can't look past that first click, so it only
        confirms the job is open, in-platform and has a working Apply button.
        """
        from app.models import ALREADY, EXTERNAL
        if go:
            self.goto(job.url, wait_ms=3000)
        if self.text_visible(already_pattern) and not self.button(apply_pattern):
            return ApplyResult(ALREADY, "platform shows already applied")
        if self.button(external_pattern):
            return ApplyResult(EXTERNAL, "applies on company site")
        btn = self.button(apply_pattern, timeout_ms=6000)
        if not btn:
            self.snap("no_apply_button")
            return ApplyResult(MANUAL, "no Apply button found (closed, external, or selector drift)")
        if not submit:
            return ApplyResult(READY, "dry run: Apply button found; questions (if any) only appear after clicking")

        pages_before = len(self.ctx.pages)
        try:
            btn.click()
        except Exception:
            # e.g. Instahyre re-renders the button as the click lands: the click can time out even
            # though the application went through, so look at the page before calling it a failure
            self.page.wait_for_timeout(2000)
            if self.text_visible(success_pattern) or self.text_visible(already_pattern):
                return ApplyResult(APPLIED, "Apply click errored but the page shows applied")
            if not self.is_hit_target(btn):
                raise
            # Instahyre nests the <button> in an <a>: Playwright reports the <a> as covering it,
            # though a real click at the button's centre lands on the button - skip that check
            btn.click(force=True)
        self.page.wait_for_timeout(3000)
        if len(self.ctx.pages) > pages_before:
            new = self.ctx.pages[-1]
            url = new.url
            new.close()
            return ApplyResult(EXTERNAL, f"Apply opened an external page: {url[:200]}")

        for _ in range(16):
            if self.text_visible(success_pattern):
                return ApplyResult(APPLIED)
            dialog = self.page.locator(dialog_selector).first
            if dialog.count() and dialog.is_visible():
                return self.run_steps(lambda: self.page.locator(dialog_selector).first, resume_path, submit,
                                      next_pattern, submit_pattern, lambda: self.text_visible(success_pattern))
            self.page.wait_for_timeout(500)
        if self.text_visible(already_pattern):
            return ApplyResult(APPLIED, "page now shows applied")
        self.snap("after_apply_click")
        return ApplyResult(MANUAL, "clicked Apply but saw no confirmation - check on the site")

    # ------------------------------------------------------------ apply loop
    def run_steps(self, scope_fn: Callable, resume_path: Optional[str], submit: bool,
                  next_pattern: str, submit_pattern: str, success_fn: Callable[[], bool],
                  max_steps: int = 12, upload_resume: bool = True) -> ApplyResult:
        """Drive a multi-step application form (modal or page).

        Each step: fill all fields -> if any required field is unanswered, stop
        (MANUAL) -> if a submit button is visible, click it only when `submit`
        is true (else READY) -> otherwise click next and repeat.
        """
        result = ApplyResult(status=FAILED)
        last_sig = None
        for step in range(max_steps):
            pause(1.0, 2.0)
            for _ in range(40):     # the step may still be loading (Indeed shows a spinner for a few s)
                scope = scope_fn()
                if success_fn():
                    result.status = APPLIED
                    return result
                if self.button(submit_pattern, scope=scope) or self.button(next_pattern, scope=scope):
                    break
                self.page.wait_for_timeout(500)
            filled = forms.fill(self.page, scope, resume_path=resume_path if upload_resume else None)
            result.questions += filled.answered
            if filled.unanswered:
                result.status = MANUAL
                result.unanswered = filled.unanswered
                result.notes = f"unanswered at step {step + 1}: " + "; ".join(filled.unanswered)[:400]
                self.snap("unanswered")
                return result

            sub = self.button(submit_pattern, scope=scope)
            nxt = None if sub else self.button(next_pattern, scope=scope)
            if sub:
                if not sub.is_enabled():
                    self.page.wait_for_timeout(1500)     # may enable once the filled fields validate
                if not sub.is_enabled():
                    # e.g. Wellfound: "not accepting applications from your current location"
                    errs = forms.visible_errors(self.page, scope)
                    result.status = MANUAL
                    result.unanswered = errs
                    result.notes = "submit button disabled" + (": " + "; ".join(errs)[:300] if errs else "")
                    self.snap("submit_disabled")
                    return result
                if not submit:
                    result.status = READY
                    result.notes = f"dry run: stopped before submit ({step + 1} steps)"
                    return result
                sub.click()
                for _ in range(20):
                    self.page.wait_for_timeout(500)
                    if success_fn():
                        result.status = APPLIED
                        return result
                result.status = MANUAL
                result.notes = "clicked submit but saw no confirmation - check on the site"
                self.snap("no_confirmation")
                return result

            if not nxt:
                result.status = MANUAL
                result.notes = f"step {step + 1}: no next/submit button found"
                self.snap("stuck")
                return result
            sig = scope.inner_text()[:2000] if scope is not None else self.page.url
            if sig == last_sig:
                errs = forms.visible_errors(self.page, scope)
                result.status = MANUAL
                result.unanswered = errs
                result.notes = "form did not advance: " + "; ".join(errs)[:400]
                self.snap("not_advancing")
                return result
            last_sig = sig
            nxt.click()
        result.status = MANUAL
        result.notes = f"gave up after {max_steps} steps"
        self.snap("too_many_steps")
        return result


def find_dicts(o, has_all=(), has_any=(), limit=500):
    """Recursively collect dicts that contain all keys in `has_all` and at least
    one in `has_any` - used to pull job objects out of API/Next.js JSON whose
    exact nesting we don't want to depend on."""
    out, stack = [], [o]
    while stack and len(out) < limit:
        cur = stack.pop()
        if isinstance(cur, dict):
            keys = cur.keys()
            if all(k in keys for k in has_all) and (not has_any or any(k in keys for k in has_any)):
                out.append(cur)
                continue
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))
    return out


def dig(d, *paths, default=None):
    """First non-empty value among dotted paths: dig(j, 'company.name', 'companyName')."""
    for path in paths:
        cur = d
        for part in path.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                cur = None
                break
        if cur not in (None, "", [], {}):
            return cur
    return default
