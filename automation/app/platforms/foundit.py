"""Foundit.in (formerly Monster India).

Search: the middleware search API the results page itself calls (fetched from
inside the page; a bare request gets 400). Many listings are reposts of
LinkedIn/company-site jobs (redirectUrl set) -> "external".
Apply: generic Apply-button flow.

STATUS: search + JD verified live 2026-10-14; apply not yet.
"""
from urllib.parse import quote

from app.models import Job, ApplyResult, EXTERNAL
from app.platforms.base import Platform, dig
from app.platforms.linkedin import DailyLimitReached
from app.textutil import html_to_text, parse_exp_range, parse_salary_lpa, rupees_to_lpa

BASE = "https://www.foundit.in"


def _lpa(v):
    if isinstance(v, dict):
        v = v.get("absoluteValue") or v.get("value")
    return rupees_to_lpa(v) if v else None       # 0 = not disclosed


def _years(v):
    if isinstance(v, dict):
        v = v.get("years")
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class Foundit(Platform):
    name = "foundit"
    home_url = BASE
    login_url = f"{BASE}/rio/login"

    def is_logged_in(self) -> bool:
        self.goto(f"{BASE}/seeker/dashboard", wait_ms=4000)
        # logged out, the dashboard redirects to /rio/sign-out (or /rio/login)
        return not any(k in self.page.url for k in ("login", "sign-out", "signin"))

    def search(self, query: str, location: str, limit: int) -> list:
        # Calls the same middleware API the results page uses. No experienceRanges filter:
        # Foundit's volume is low (it cut 28 Hyderabad DevOps jobs to 3) and the matcher
        # checks experience anyway. Paging is ?start=N (15 per page).
        loc = "&workMode=Remote" if location.lower() == "remote" else f"&locations={quote(location)}"
        if not self.page.url.startswith(BASE):
            self.goto(f"{BASE}/", wait_ms=2500)
        raw = []
        for start in range(0, limit, 15):
            body = self.page_fetch_json(f"/middleware/jobsearch?sort=1&limit=15&start={start}"
                                        f"&query={quote(query)}{loc}&jobFreshness=7")
            data = ((body or {}).get("jobSearchResponse") or {}).get("data") or []
            raw += [d for d in data if d.get("title")]
            if len(data) < 15:
                break
        jobs = [self._from_json(d) for d in raw]
        if not jobs:
            self.snap("search_empty")
        uniq = {j.external_id: j for j in jobs}
        return list(uniq.values())[:limit]

    def _from_json(self, d: dict) -> Job:
        jid = str(dig(d, "jobId", "id"))
        url = dig(d, "seoJdUrl", "jdUrl", "jobUrl", "url", default="")
        if url and url.startswith("/"):
            url = BASE + url
        if not url:
            url = f"{BASE}/job/{jid}"
        locs = dig(d, "locations", "location", default="")
        if isinstance(locs, list):
            locs = ", ".join(l.get("city", l.get("name", "")) if isinstance(l, dict) else str(l) for l in locs)
        skills = dig(d, "skills", "keySkills", default=[])
        if isinstance(skills, str):
            skills = [s.strip() for s in skills.split(",")]
        else:
            skills = [s.get("text", s.get("name", "")) if isinstance(s, dict) else str(s) for s in skills]
        exp_min, exp_max = _years(dig(d, "minimumExperience", "minExp")), _years(dig(d, "maximumExperience", "maxExp"))
        if not exp_min and not exp_max:              # {years: 0} on both = not given
            exp_min, exp_max = parse_exp_range(str(dig(d, "experience", "exp", default="")))
        smin, smax = _lpa(dig(d, "minimumSalary", "minSalary")), _lpa(dig(d, "maximumSalary", "maxSalary"))
        if smax is None:
            smin, smax = parse_salary_lpa(str(dig(d, "salary", "salaryText", default="")))
        redirect = dig(d, "redirectUrl", "applyUrl", "externalApplyUrl", default="")
        return Job(
            platform=self.name, external_id=jid, url=url, title=str(d.get("title", "")).strip(),
            company=str(dig(d, "companyName", "company.name", default="")), location=str(locs),
            exp_min=exp_min, exp_max=exp_max, salary_min_lpa=smin, salary_max_lpa=smax,
            remote="remote" in str(locs).lower() or "remote" in str(dig(d, "workMode", default="")).lower(),
            skills=[s for s in skills if s], description=html_to_text(str(dig(d, "description", "jobDescription", default=""))),
            posted=str(dig(d, "postedAt", "createdAt", "updatedAt", default=""))[:10],
            easy_apply=None if not redirect else False, extra={"apply_url": redirect} if redirect else {},
        )

    def fetch_description(self, job: Job) -> Job:
        if not self.page.url.startswith(BASE):
            self.goto(f"{BASE}/", wait_ms=2500)
        body = self.page_fetch_json(f"/middleware/jobdetail/{job.external_id}") or {}
        d = body.get("jobDetailResponse") or {}
        if d:
            job.description = html_to_text(str(d.get("description") or "")) or job.description
            skills = [s.get("text", "") if isinstance(s, dict) else str(s) for s in (d.get("skills") or [])]
            job.skills = list(dict.fromkeys(job.skills + [s for s in skills if s]))
            redirect = d.get("redirectUrl") or d.get("applyUrl")
            if redirect:
                job.easy_apply, job.extra["apply_url"] = False, redirect
            if d.get("isApplied"):
                job.extra["applied_flag"] = True
            if d.get("questionnaire"):
                job.extra["questionnaire"] = True
            return job
        self.goto(job.url, wait_ms=4000)                 # fallback: the page itself
        el = self.page.locator('#jobDescription, [class*="jobDescription"], [class*="job-description"]').first
        if el.count():
            job.description = el.inner_text().strip()
        if self.button(r"apply on company (site|website)"):
            job.easy_apply = False
        return job

    def apply(self, job: Job, resume_path: str, submit: bool) -> ApplyResult:
        if job.easy_apply is False:
            return ApplyResult(EXTERNAL, f"external apply {job.extra.get('apply_url', '')}".strip())
        if job.external_id not in self.page.url:
            self.goto(job.url, wait_ms=3000)
        if self.text_visible(r"^access denied$|you don't have permission to access"):
            # Akamai bot block after a burst of requests: every further job would hit it too
            self.snap("access_denied")
            raise DailyLimitReached("Akamai Access Denied page")
        return self.simple_apply(job, resume_path, submit, go=False)
