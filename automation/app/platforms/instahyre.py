"""Instahyre (India tech / product companies, shows salary, recruiter-driven).

Two sources, both need login:
  - "opportunities" = jobs Instahyre already matched to your profile
    (the best channel here - keep your Instahyre profile current)
  - job search by skill + location
Both pages load JSON from /api/v1/...; job objects are located by shape.
Apply: generic Apply/Interested button flow.

STATUS: search verified live 2026-10-14 (location filter = API param jobLocations);
apply not yet.
"""
from urllib.parse import quote_plus

from app.config import CANDIDATE
from app.models import Job, ApplyResult
from app.platforms.base import Platform, find_dicts, dig
from app.textutil import html_to_text, rupees_to_lpa

BASE = "https://www.instahyre.com"


class Instahyre(Platform):
    name = "instahyre"
    home_url = BASE
    login_url = f"{BASE}/login/"
    _opportunities_done = False

    def is_logged_in(self) -> bool:
        self.goto(f"{BASE}/candidate/opportunities/", wait_ms=4000)
        return "login" not in self.page.url

    def search(self, query: str, location: str, limit: int) -> list:
        jobs = []
        if not self._opportunities_done:        # matched opportunities: once per run
            self._opportunities_done = True
            bodies = self.goto_capture(f"{BASE}/candidate/opportunities/?matching=true",
                                       lambda u: "/api/v1/" in u, wait_ms=8000, scroll=True)
            jobs += self._parse(bodies)
        # The search page ignores ?locations=; its API filters on jobLocations (found 2026-10-14).
        years = int(CANDIDATE["experience_years"])
        loc = "Work From Home" if location.lower() == "remote" else location
        if "search-jobs" not in self.page.url:
            self.goto(f"{BASE}/search-jobs", wait_ms=2500)
        for offset in range(0, limit, 35):
            body = self.api_get(f"{BASE}/api/v1/candidate_opportunities/job_search?company_size=0&job_type=0&offset={offset}"
                                f"&skills={quote_plus(query)}&years={years}&jobLocations={quote_plus(loc)}")
            if not isinstance(body, dict):
                break
            jobs += self._parse([body])
            if not (body.get("meta") or {}).get("next"):
                break
        if not jobs:
            self.snap("search_empty")
        uniq = {j.external_id: j for j in jobs}
        return list(uniq.values())[:limit]

    def _parse(self, bodies: list) -> list:
        out = []
        for b in bodies:
            for d in find_dicts(b, has_all=("title",), has_any=("employer", "company", "company_name")):
                jid = str(dig(d, "id", "job_id", default=""))
                if not jid:
                    continue
                url = dig(d, "public_url", "url", "job_url", default=f"{BASE}/job-{jid}/")
                if url.startswith("/"):
                    url = BASE + url
                locs = dig(d, "locations", "location", default="")
                if isinstance(locs, list):
                    locs = ", ".join(l.get("name", "") if isinstance(l, dict) else str(l) for l in locs)
                skills = dig(d, "keywords", "skills", default=[])
                skills = [s.get("name", "") if isinstance(s, dict) else str(s) for s in skills] if isinstance(skills, list) else []
                out.append(Job(
                    platform=self.name, external_id=jid, url=url, title=str(d["title"]).strip(),
                    company=str(dig(d, "employer.company_name", "company_name", "company.name", default="")),
                    location=str(locs),
                    exp_min=dig(d, "min_experience", "experience_min", "years_min"),
                    exp_max=dig(d, "max_experience", "experience_max", "years_max"),
                    salary_min_lpa=rupees_to_lpa(dig(d, "min_salary", "salary_min")),
                    salary_max_lpa=rupees_to_lpa(dig(d, "max_salary", "salary_max")),
                    remote=any(k in str(locs).lower() for k in ("remote", "work from home")) or bool(dig(d, "is_remote", "remote")),
                    skills=[s for s in skills if s],
                    description=html_to_text(str(dig(d, "description", "job_description", default=""))),
                    easy_apply=True))
        return out

    def fetch_description(self, job: Job) -> Job:
        if len(job.description) > 300:
            return job
        self.goto(job.url, wait_ms=4000)
        el = self.page.locator('[class*="job-description"], [class*="description"], #job-description').first
        if el.count():
            job.description = el.inner_text().strip()
        return job

    def apply(self, job: Job, resume_path: str, submit: bool) -> ApplyResult:
        return self.simple_apply(job, resume_path, submit, go=job.url not in self.page.url,
                                 apply_pattern=r"^\s*(apply|apply now|interested|i'?m interested)\s*$",
                                 submit_pattern=r"^(apply|submit|confirm|yes,? apply)$")
