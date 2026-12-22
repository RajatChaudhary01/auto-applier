"""Indeed India (in.indeed.com) - "Easily apply" (Indeed Apply) jobs only.

Search: the job-card JSON Indeed embeds in the page
(window.mosaic.providerData["mosaic-provider-jobcards"]), DOM fallback.
Apply: Indeed Apply is a multi-page flow on smartapply.indeed.com (same tab or
a new one); driven by Platform.run_steps(). Uses the resume already saved in
your Indeed account; we don't upload one per application.

Indeed sits behind Cloudflare: keep the browser headful, solve any check by
hand during `login`, and keep the cap low.

STATUS: search + JD verified live 2026-10-14 (the old "Easily apply" URL filter
stopped working - we now read indeedApplyEnabled per card); apply not yet.
"""
import re
from urllib.parse import quote_plus

from app.models import Job, ApplyResult, MANUAL, EXTERNAL, ALREADY, CLOSED
from app.platforms.base import Platform
from app.platforms.linkedin import DailyLimitReached
from app.textutil import html_to_text, parse_salary_lpa, rupees_to_lpa

BASE = "https://in.indeed.com"
# The old "Easily apply" URL filter (sc=0kf:attr(DSQF7);) now returns unrelated jobs, so we
# search normally and use each card's indeedApplyEnabled flag (others -> "external").


class Indeed(Platform):
    name = "indeed"
    home_url = BASE
    login_url = "https://secure.indeed.com/account/login"

    def is_logged_in(self) -> bool:
        self.goto(f"{BASE}/", wait_ms=4000)
        return not self.login_prompt_visible() and not self.page.locator(
            'a[href*="account/login"]:visible, a[href*="secure.indeed.com/auth"]:visible').count()

    def search(self, query: str, location: str, limit: int) -> list:
        jobs, seen = [], set()
        for start in range(0, limit, 15):
            url = f"{BASE}/jobs?q={quote_plus(query)}&l={quote_plus(location)}&fromage=7&start={start}"
            self.goto(url, wait_ms=3500)
            results = self.page.evaluate("""() => {
                const m = window.mosaic && window.mosaic.providerData && window.mosaic.providerData['mosaic-provider-jobcards'];
                return (m && m.metaData && m.metaData.mosaicProviderJobCardsModel
                        && m.metaData.mosaicProviderJobCardsModel.results) || null;
            }""")
            batch = [self._from_json(r) for r in results] if results else self._from_dom()
            if not batch:
                if start == 0:
                    self.snap("search_empty")
                break
            for j in batch:
                if j.external_id not in seen:
                    seen.add(j.external_id)
                    jobs.append(j)
            if len(batch) < 10:
                break
        return jobs[:limit]

    def _from_json(self, r: dict) -> Job:
        sal = r.get("extractedSalary") or {}
        smin = smax = None
        if sal:
            mult = 12 if sal.get("type") == "monthly" else 1
            smin, smax = rupees_to_lpa((sal.get("min") or 0) * mult), rupees_to_lpa((sal.get("max") or 0) * mult)
        elif (r.get("salarySnippet") or {}).get("text"):
            smin, smax = parse_salary_lpa(r["salarySnippet"]["text"])
        return Job(
            platform=self.name, external_id=r["jobkey"], url=f"{BASE}/viewjob?jk={r['jobkey']}",
            title=(r.get("displayTitle") or r.get("title") or "").strip(), company=r.get("company", ""),
            location=r.get("formattedLocation", ""), salary_min_lpa=smin, salary_max_lpa=smax,
            salary_text=(r.get("salarySnippet") or {}).get("text", ""),
            remote=bool(r.get("remoteLocation")) or "remote" in (r.get("formattedLocation") or "").lower(),
            description=html_to_text(r.get("snippet") or ""), posted=r.get("formattedRelativeTime", ""),
            easy_apply=bool(r.get("indeedApplyEnabled") or r.get("indeedApplyable")),
        )

    def _from_dom(self) -> list:
        cards = self.page.evaluate("""() => [...document.querySelectorAll('a[data-jk]')].map(a => {
            const c = a.closest('li, .job_seen_beacon, td') || a;
            const q = s => c.querySelector(s)?.innerText?.trim() || '';
            return {jk: a.getAttribute('data-jk'), title: a.innerText.trim(), company: q('[data-testid="company-name"]'),
                    loc: q('[data-testid="text-location"]'), easy: /easily apply/i.test(c.innerText)};
        })""")
        return [Job(platform=self.name, external_id=c["jk"], url=f"{BASE}/viewjob?jk={c['jk']}", title=c["title"],
                    company=c["company"], location=c["loc"], easy_apply=c["easy"] or None,
                    remote="remote" in c["loc"].lower()) for c in cards if c["jk"]]

    def fetch_description(self, job: Job) -> Job:
        self.goto(job.url, wait_ms=3500)
        el = self.page.locator("#jobDescriptionText, .simple-job-description-html, "
                               "[data-testid='vj-job-description-heading'] + *").first
        if el.count():
            job.description = el.inner_text().strip()
        if self.button(r"apply on company site"):
            job.easy_apply = False
        elif self.button(r"^apply now$|easily apply"):
            job.easy_apply = True
        return job

    def apply(self, job: Job, resume_path: str, submit: bool) -> ApplyResult:
        if job.easy_apply is False:
            return ApplyResult(EXTERNAL, "applies on company site")
        if job.external_id not in self.page.url:
            self.goto(job.url, wait_ms=3500)
        if self.text_visible(r"^applied$|you applied"):
            return ApplyResult(ALREADY, "Indeed shows applied")
        btn = self.button(r"^apply now$|^apply$", timeout_ms=6000)
        if not btn and self.text_visible(r"additional verification required|verify you are human"):
            # Cloudflare challenge after heavy use: every further job would hit it too
            self.snap("cloudflare")
            raise DailyLimitReached("Cloudflare verification page")
        if not btn and self.text_visible(r"this job has expired|job (is )?no longer available"):
            return ApplyResult(CLOSED, "job expired on Indeed")
        if not btn and self.button(r"apply on company site"):
            return ApplyResult(EXTERNAL, "applies on company site")
        if not btn:
            self.snap("no_apply_button")
            return ApplyResult(MANUAL, "no Indeed Apply button")
        pages_before = len(self.ctx.pages)
        btn.click()
        self.page.wait_for_timeout(4000)
        original = self.page
        if len(self.ctx.pages) > pages_before:
            self.page = self.ctx.pages[-1]
            self.page.wait_for_load_state("domcontentloaded")
        try:
            if "smartapply.indeed.com" not in self.page.url and "indeedapply" not in self.page.url:
                self.snap("not_smartapply")
                return ApplyResult(EXTERNAL, f"Apply went to {self.page.url[:160]}")
            # Indeed geocodes the profile's "Hyderabad" on its own and once picked Sindh, Pakistan:
            # every application then shows the employer a Pakistan location. Stop before filling anything.
            m = re.search(r'\\?"userCommuteLocation\\?":\{\\?"country\\?":\\?"([A-Z]{2})', self.page.content())
            if m and m.group(1) != "IN":
                self.snap("profile_location")
                raise DailyLimitReached(f"Indeed profile location country is {m.group(1)}, not IN - "
                                        "fix the location at profile.indeed.com")
            return self.run_steps(
                lambda: self.page.locator("main, body").first, resume_path=None, submit=submit,
                next_pattern=r"^(continue|next|review your application)$",
                submit_pattern=r"^submit (your )?application$",
                success_fn=lambda: self.text_visible(r"application has been submitted|application submitted"),
                upload_resume=False, max_steps=15)
        finally:
            if self.page is not original:
                self.page.close()
                self.page = original
