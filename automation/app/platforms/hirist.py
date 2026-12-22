"""Hirist.tech (tech-only board, iimjobs group).

Search + JD: VERIFIED 2026-10-14 against the public JSON API the site uses
(gladiator.hirist.tech/job/search and /job/detail). No login needed for these.
Apply: needs login; uses the generic Apply-button flow (unverified until the
first logged-in check run).
"""
from datetime import datetime
from urllib.parse import quote_plus

from app.config import CANDIDATE, MATCHING
from app.models import Job, ApplyResult, EXTERNAL
from app.platforms.base import Platform
from app.textutil import html_to_text, rupees_to_lpa

API = "https://gladiator.hirist.tech"
HEADERS = {"version": "2", "accept": "application/json", "referer": "https://www.hirist.tech/"}


class Hirist(Platform):
    name = "hirist"
    home_url = "https://www.hirist.tech/"
    login_url = "https://www.hirist.tech/"     # Login is a modal: click "Login" on the page

    def is_logged_in(self) -> bool:
        self.goto(self.home_url, wait_ms=4000)
        return not self.login_prompt_visible()

    def search(self, query: str, location: str, limit: int) -> list:
        years = int(CANDIDATE["experience_years"])
        tol = int(MATCHING.get("experience_tolerance_years", 1))
        jobs, page = [], 0
        while len(jobs) < limit and page < 5:
            url = (f"{API}/job/search?query={quote_plus(query)}&page={page}&posting=7&industry=&size=20"
                   f"&minexp={years}&maxexp={years + tol}")
            data = self.api_get(url, HEADERS)
            for j in data.get("data", []):
                locs = [l["name"] for l in j.get("locations") or [] if l.get("name")]
                if location.lower() != "remote" and not any(location.lower()[:5] in l.lower() for l in locs) \
                        and not any("anywhere" in l.lower() or "remote" in l.lower() for l in locs):
                    continue
                jobs.append(self._job(j, locs))
            if not data.get("hasMore"):
                break
            page += 1
        return jobs[:limit]

    def _job(self, j: dict, locs: list) -> Job:
        hidden = j.get("hideSal")
        return Job(
            platform=self.name, external_id=str(j["id"]), url=j["jobDetailUrl"],
            title=(j.get("title") or "").strip(),
            company=(j.get("companyData") or {}).get("companyName", ""),
            location=", ".join(locs),
            exp_min=j.get("min"), exp_max=j.get("max"),
            salary_min_lpa=None if hidden else rupees_to_lpa(j.get("minSal")),
            salary_max_lpa=None if hidden else rupees_to_lpa(j.get("maxSal")),
            remote=bool(j.get("workFromHome")) or any("remote" in l.lower() for l in locs),
            skills=[t["name"] for t in j.get("tags") or [] if t.get("name")],
            posted=datetime.fromtimestamp(j["createdTime"] / 1000).date().isoformat() if j.get("createdTime") else "",
            easy_apply=not bool(j.get("applyUrl")),
            extra={"apply_url": j.get("applyUrl") or ""},
        )

    def fetch_description(self, job: Job) -> Job:
        d = self.api_get(f"{API}/job/detail?jobcode={job.external_id}", HEADERS).get("data") or {}
        job.description = html_to_text(d.get("introText") or "")
        if d.get("applyUrl"):
            job.easy_apply = False
            job.extra["apply_url"] = d["applyUrl"]
        return job

    def apply(self, job: Job, resume_path: str, submit: bool) -> ApplyResult:
        if job.easy_apply is False:
            return ApplyResult(EXTERNAL, f"external apply: {job.extra.get('apply_url', '')}")
        return self.simple_apply(job, resume_path, submit)
