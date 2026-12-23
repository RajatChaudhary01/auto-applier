"""LinkedIn Easy Apply.

Only Easy Apply jobs are applied to; anything that sends you to a company site
is logged as "external" for you to do by hand. Easy Apply is a multi-step
modal, driven by Platform.run_steps(); a dry run walks every step up to
"Submit application" and then discards the draft.

Resume: LinkedIn pre-selects the resume you last used. We don't upload a file
on every application (that piles up copies in your LinkedIn resume list) -
upload the resume you want used once on LinkedIn yourself.

Risk: LinkedIn is the most bot-hostile platform here. Keep the cap low
(config: platforms.linkedin.cap) and the browser headful.

STATUS: verified live 2026-10-14 on the 2026 UI (hashed class names, native <dialog>
modal): search, JD and a full 4-page dry-run Easy Apply that stopped before Submit.
"""
import re
from urllib.parse import quote

from app.browser import pause
from app.config import platform_settings
from app.models import Job, ApplyResult, MANUAL, EXTERNAL, ALREADY, FAILED, CLOSED
from app.platforms.base import Platform

BASE = "https://www.linkedin.com"
LOCATIONS = {"hyderabad": "Hyderabad, Telangana, India", "bangalore": "Bengaluru, Karnataka, India",
             "bengaluru": "Bengaluru, Karnataka, India", "pune": "Pune, Maharashtra, India",
             "chennai": "Chennai, Tamil Nadu, India", "remote": "India"}
# 2026 LinkedIn UI: hashed class names; the Easy Apply modal is a native <dialog> (no role
# attribute) whose h2 is "Apply to <company>". Older class names kept as fallbacks.
MODAL = ('dialog:has(h2:has-text("Apply to")), [role="dialog"]:has(h2:has-text("Apply to")), '
         '.jobs-easy-apply-modal, [data-test-modal][role="dialog"]')
CLOSED_TEXT = r"(no longer|not currently) accepting applications"


def _card_title(text: str) -> str:
    """Card titles carry a hidden copy for screen readers, run together:
    "Selected, XX" or "X (Verified job)X"."""
    t = re.sub(r"^Selected,\s*", "", text.split("\n")[0].strip())
    t = re.sub(r"\s+with verification$", "", t)
    if "(Verified job)" in t:
        return t.split("(Verified job)")[0].strip()
    half = len(t) // 2
    return t[:half].strip() if t[:half].strip() == t[half:].strip() else t


class DailyLimitReached(Exception):
    pass


class LinkedIn(Platform):
    name = "linkedin"
    home_url = f"{BASE}/feed/"
    login_url = f"{BASE}/login"

    def is_logged_in(self) -> bool:
        self.goto(self.home_url, wait_ms=4000)
        return not any(s in self.page.url for s in ("login", "authwall", "checkpoint", "signup"))

    # ---------------------------------------------------------------- search
    def search(self, query: str, location: str, limit: int) -> list:
        loc = LOCATIONS.get(location.lower(), location)
        extra = "&f_WT=2" if location.lower() == "remote" else ""
        levels = "%2C".join(map(str, platform_settings(self.name).get("experience_levels") or [2, 3]))
        jobs, seen = [], set()
        for start in range(0, limit, 25):
            url = (f"{BASE}/jobs/search/?keywords={quote(query)}&location={quote(loc)}"
                   f"&f_AL=true&f_TPR=r604800&f_E={levels}&sortBy=R&start={start}{extra}")
            # sortBy=R (relevance): with DD ("most recent") LinkedIn matches keywords so loosely
            # that searches return unrelated roles.
            self.goto(url, wait_ms=4000)
            self._scroll_results()
            cards = self.page.evaluate(r"""() => {
                const out = [];
                const sel = '[data-occludable-job-id], [data-job-id], [componentkey^="job-card-component-ref-"]';
                for (const c of document.querySelectorAll(sel)) {
                    const id = c.getAttribute('data-occludable-job-id') || c.getAttribute('data-job-id')
                        || (c.getAttribute('componentkey') || '').replace('job-card-component-ref-', '');
                    if (!id || !/^\d+$/.test(id)) continue;
                    const a = c.querySelector('a[href*="/jobs/view/"]');
                    const lines = (c.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
                    out.push({id, title: (a && (a.getAttribute('aria-label') || a.innerText) || lines[0] || '').trim(),
                              lines, applied: /\bApplied\b/.test(c.innerText || '')});
                }
                return out;
            }""")
            if not cards:
                if start == 0:
                    self.snap("search_empty")
                break
            cards = list({c["id"]: c for c in cards}.values())     # the 2026-12 UI nests two per job
            for c in cards:
                if c["id"] in seen:
                    continue
                seen.add(c["id"])
                title = _card_title(c["title"])
                rest = [l for l in c["lines"] if title not in l]
                jobs.append(Job(
                    platform=self.name, external_id=c["id"], url=f"{BASE}/jobs/view/{c['id']}/",
                    title=title, company=rest[0] if rest else "", location=rest[1] if len(rest) > 1 else "",
                    remote=any("remote" in l.lower() for l in rest[:3]), easy_apply=True,
                    extra={"applied_flag": c["applied"]}))
            if len(cards) < 20:
                break
        return jobs[:limit]

    def _scroll_results(self):
        """The results list lazy-renders cards as it scrolls."""
        for _ in range(8):
            self.page.evaluate("""() => {
                const card = document.querySelector('[data-occludable-job-id], [componentkey^="job-card-component-ref-"]');
                let el = card && card.parentElement;
                while (el && el.scrollHeight <= el.clientHeight + 5) el = el.parentElement;
                (el || document.scrollingElement).scrollBy(0, 900);
            }""")
            self.page.wait_for_timeout(500)

    # ---------------------------------------------------------------- JD
    def fetch_description(self, job: Job) -> Job:
        self.goto(job.url, wait_ms=4000)
        el = self.page.locator("#job-details, .jobs-description__content, .jobs-box__html-content").first
        if el.count():
            job.description = el.inner_text().strip()
        else:                     # 2026 UI: the section under the "About the job" heading
            more = self.page.locator('[data-testid="expandable-text-button"]').first
            try:
                if more.count() and more.is_visible():
                    more.click()
                    self.page.wait_for_timeout(500)
            except Exception:
                pass
            job.description = self.page.evaluate("""() => {
                const h = [...document.querySelectorAll('h1,h2,h3')].find(e => /^\\s*about the job\\s*$/i.test(e.innerText));
                if (!h) return '';
                let el = h.parentElement;
                while (el && el.innerText.length < h.innerText.length + 80) el = el.parentElement;
                return el ? el.innerText.replace(/^\\s*about the job\\s*/i, '').trim() : '';
            }""") or job.description
        if self.text_visible(CLOSED_TEXT):
            job.easy_apply = False
            job.extra["closed"] = True
        elif self.button(r"easy apply"):
            job.easy_apply = True
        elif self.button(r"^apply$|apply on company"):
            job.easy_apply = False
        return job

    # ---------------------------------------------------------------- apply
    def apply(self, job: Job, resume_path: str, submit: bool) -> ApplyResult:
        if job.extra.get("closed"):
            return ApplyResult(CLOSED, "no longer accepting applications")
        if job.easy_apply is False:
            return ApplyResult(EXTERNAL, "not Easy Apply (company site)")
        if f"/jobs/view/{job.external_id}" not in self.page.url:
            self.goto(job.url, wait_ms=4000)
        if (f"/jobs/view/{job.external_id}" not in self.page.url
                and f"currentJobId={job.external_id}" not in self.page.url):
            # a closed/removed job redirects to a search page, where any Easy Apply belongs to another job
            self.snap("redirected")
            return ApplyResult(CLOSED, f"job page redirected (probably closed): {self.page.url[:120]}")
        if self.text_visible(r"^applied \d+ \w+ ago$|application submitted"):
            return ApplyResult(ALREADY, "LinkedIn shows applied")
        # anchored: the search page's "Filter by Easy Apply" pill must not match
        btn = self.button(r"^\s*easy apply\b", timeout_ms=6000)
        if not btn and self.text_visible(CLOSED_TEXT):
            return ApplyResult(CLOSED, "no longer accepting applications")
        if not btn and self.button(r"^apply$|apply on company"):
            # e.g. a Foundit repost handed over to LinkedIn that turns out not to be Easy Apply
            return ApplyResult(EXTERNAL, "not Easy Apply (company site)")
        if not btn:
            self.snap("no_easy_apply")
            return ApplyResult(MANUAL, "no Easy Apply button found")
        btn.click()
        pause(2, 3)
        if self.text_visible(r"reached the (easy apply )?(application )?limit|limit daily submissions"):
            raise DailyLimitReached()
        modal = lambda: self.page.locator(MODAL).first
        try:                      # the dialog shell appears first, its content a second or two later
            modal().wait_for(state="visible", timeout=10000)
        except Exception:
            pass
        if not modal().count():
            self.snap("no_modal")
            return ApplyResult(FAILED, "Easy Apply modal did not open")

        result = self.run_steps(
            modal, resume_path=None, submit=submit,
            next_pattern=r"(continue to next step|^next$|review your application|^review$)",
            submit_pattern=r"submit application",
            success_fn=lambda: self.text_visible(r"(your )?application (was )?sent|application submitted"),
            upload_resume=False)

        if result.status != "applied":
            self._discard()
        else:
            # close the post-submit confirmation dialog
            done = self.button(r"^(done|dismiss)$")
            if done:
                done.click()
        return result

    def _discard(self):
        """Close the modal and discard the draft so nothing half-filled lingers."""
        try:
            x = self.button(r"^dismiss$")
            if x:
                x.click()
                pause(0.8, 1.5)
            d = self.button(r"^discard$")
            if d:
                d.click()
                pause(0.8, 1.5)
        except Exception as e:
            self.log.warning("discard failed: %s", e)
