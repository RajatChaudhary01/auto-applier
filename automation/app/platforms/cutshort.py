"""Cutshort.io (India startups / product companies).

Search + JD: VERIFIED 2026-10-14 - listing pages are server-rendered Next.js
with the full job objects (incl. description) in __NEXT_DATA__. Cutshort
listings are keyed by skill slug, not free-text query, so `search()` maps
the configured queries onto the slugs below.
Apply: needs login; generic Apply-button flow (unverified until first check run).
"""

import re

from app.config import platform_settings
from app.models import Job, ApplyResult
from app.platforms.base import Platform
from app.textutil import html_to_text, rupees_to_lpa

CITY_SLUGS = {"hyderabad": "hyderabad", "bangalore": "bangalore-bengaluru", "bengaluru": "bangalore-bengaluru",
              "pune": "pune", "chennai": "chennai", "mumbai": "mumbai", "delhi": "delhi-ncr-gurgaon-noida"}


def _find_jobs(o):
    """Recursively find job dicts (they have publicUrl + headline)."""
    if isinstance(o, dict):
        if "publicUrl" in o and "headline" in o:
            yield o
            return
        for v in o.values():
            yield from _find_jobs(v)
    elif isinstance(o, list):
        for v in o:
            yield from _find_jobs(v)


class Cutshort(Platform):
    name = "cutshort"
    home_url = "https://cutshort.io/"
    login_url = "https://cutshort.io/"         # Login is a modal: click "Candidate login"

    def is_logged_in(self) -> bool:
        # logged out, /profile redirects to /?redirect_url=%2Fprofile
        self.goto("https://cutshort.io/profile", wait_ms=4000)
        return "redirect_url" not in self.page.url and not self.login_prompt_visible()

    def _slug(self, query: str):
        """Cutshort lists by skill slug: platforms.cutshort.slugs maps a query to one,
        otherwise the query minus its job-title word is tried."""
        q = query.lower()
        for key, slug in (platform_settings(self.name).get("slugs") or {}).items():
            if key.lower() in q:
                return slug
        q = re.sub(r"(engineer|developer|executive|specialist|manager)", "", q)
        return re.sub(r"[^a-z0-9]+", "-", q).strip("-") or None

    def search_key(self, query: str, location: str):
        return (self._slug(query), location.lower())

    def search(self, query: str, location: str, limit: int) -> list:
        slug = self._slug(query)
        if not slug:
            return []
        loc = location.lower()
        if loc == "remote":
            url = f"https://cutshort.io/jobs/remote-{slug}-jobs"
        elif loc in CITY_SLUGS:
            url = f"https://cutshort.io/jobs/{slug}-jobs-in-{CITY_SLUGS[loc]}"
        else:
            return []
        visited = self.__dict__.setdefault("_visited", set())
        if url in visited:          # several queries map onto the same slug
            return []
        visited.add(url)
        self.goto(url, wait_ms=1500)
        data = self.next_data() or {}
        seen, jobs = set(), []
        for j in _find_jobs(data):
            if j["_id"] in seen:
                continue
            seen.add(j["_id"])
            jobs.append(self._job(j))
        return jobs[:limit]

    def _job(self, j: dict) -> Job:
        sal = j.get("salaryRange") or {}
        inr = sal.get("currency", "INR") == "INR"
        exp = j.get("expRange") or {}
        company = (j.get("companyId") or {}).get("name") or (j.get("companyDetails") or {}).get("name", "")
        remote_type = (j.get("remoteType") or "").lower()
        return Job(
            platform=self.name, external_id=j["_id"], url=j["publicUrl"], title=j.get("headline", "").strip(),
            company=company, location=j.get("locationsText") or ", ".join(j.get("locations") or []),
            exp_min=exp.get("min"), exp_max=exp.get("max"),
            salary_min_lpa=rupees_to_lpa(sal.get("min")) if inr else None,
            salary_max_lpa=rupees_to_lpa(sal.get("max")) if inr else None,
            salary_text=j.get("salaryRangeText", ""),
            remote=bool(remote_type) and "not" not in remote_type,
            skills=j.get("allSkills") or [],
            description=html_to_text(j.get("sanitizedComment") or ""),
            posted=((j.get("jobFactSummary") or {}).get("postedDate") or "")[:10],
            easy_apply=True,
            extra={"auth_apply_url": j.get("authApplyUrl", "")},
        )

    def apply(self, job: Job, resume_path: str, submit: bool) -> ApplyResult:
        return self.simple_apply(
            job, resume_path, submit,
            apply_pattern=r"^\s*(apply|apply now|apply for this job|i'?m interested)\s*$",
            success_pattern=r"(application (sent|submitted)|applied successfully|you('ve| have) applied|"
                            r"successfully applied)")
