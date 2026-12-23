"""Wellfound (ex AngelList Talent) - startups, salary usually listed.

Search: role/location pages are server-rendered with an Apollo cache in
__NEXT_DATA__; job listings and their startups are located by __typename.
Apply: "Apply" opens a modal asking for a note to the hiring manager (answered
from candidate.cover_note via config/answers.yaml) plus optional questions.
Many listings are US-only: the matcher's location filter drops those.

STATUS: search verified live 2026-10-14; apply not yet. Wellfound uses aggressive bot
protection - keep the browser headful and the cap low.
"""
import json
import re

from app.config import platform_settings
from app.models import Job, ApplyResult, MANUAL, SKIPPED
from app.platforms.base import Platform, find_dicts, dig
from app.textutil import html_to_text, parse_salary_lpa

BASE = "https://wellfound.com"
LOCATION_REFUSED = r"does not support the locations|not accepting applications from your current location"


def role_slug(query: str) -> str:
    """"Data Analyst" -> "data-analyst"; override with platforms.wellfound.slugs."""
    q = query.lower()
    for key, slug in (platform_settings("wellfound").get("slugs") or {}).items():
        if key.lower() in q:
            return slug
    return re.sub(r"[^a-z0-9]+", "-", q).strip("-")


class Wellfound(Platform):
    name = "wellfound"
    home_url = BASE
    login_url = f"{BASE}/login"

    def is_logged_in(self) -> bool:
        self.goto(f"{BASE}/jobs", wait_ms=5000)
        return "login" not in self.page.url and not self.login_prompt_visible()

    def search_key(self, query: str, location: str):
        slug = role_slug(query)
        return (slug, location.lower())

    def search(self, query: str, location: str, limit: int) -> list:
        slug = role_slug(query)
        if not slug:
            return []
        loc = location.lower()
        url = f"{BASE}/role/r/{slug}" if loc == "remote" else f"{BASE}/role/l/{slug}/{re.sub(r'[^a-z]+', '-', loc)}"
        self.goto(url, wait_ms=5000)
        data = self.next_data() or {}
        apollo = dig(data, "props.pageProps.apolloState.data", "props.pageProps.__APOLLO_STATE__", default={}) or {}
        listings = [v for v in apollo.values() if isinstance(v, dict) and "JobListing" in str(v.get("__typename", ""))
                    and v.get("title")] if apollo else find_dicts(data, has_all=("title", "slug"), has_any=("compensation",))
        # In the role pages' cache, each StartupResult references its JobListingSearchResults
        # (not the other way round), so build listing id -> company name.
        owner = {}
        for v in apollo.values():
            if isinstance(v, dict) and "Startup" in str(v.get("__typename", "")) and v.get("name"):
                for lid in re.findall(r"JobListing\w*:(\d+)", json.dumps(v)):
                    owner.setdefault(lid, str(v["name"]))
        jobs = []
        for v in listings:
            startup = self._startup_of(v, apollo) or owner.get(str(v.get("id", "")), "")
            jid = str(v.get("id", ""))
            if not jid:
                continue
            comp = str(v.get("compensation") or "")
            smin, smax = parse_salary_lpa(comp)
            locs = v.get("locationNames") or []
            if isinstance(locs, dict):
                locs = locs.get("json", [])
            jobs.append(Job(
                platform=self.name, external_id=jid, url=f"{BASE}/jobs/{jid}-{v.get('slug', '')}".rstrip("-"),
                title=v["title"].strip(), company=startup, location=", ".join(map(str, locs)),
                exp_min=v.get("yearsExperienceMin"), exp_max=v.get("yearsExperienceMax"),
                salary_min_lpa=smin, salary_max_lpa=smax, salary_text=comp,
                remote=bool(v.get("remote")), description=html_to_text(str(v.get("description") or "")),
                easy_apply=True))
        if not jobs:
            self.snap("search_empty")
        return jobs[:limit]

    @staticmethod
    def _startup_of(listing: dict, apollo: dict) -> str:
        for key in ("startup", "company"):
            ref = listing.get(key)
            if isinstance(ref, dict) and "__ref" in ref:
                return str((apollo.get(ref["__ref"]) or {}).get("name", ""))
            if isinstance(ref, dict):
                return str(ref.get("name", ""))
        return ""

    def fetch_description(self, job: Job) -> Job:
        if len(job.description) > 300:
            return job
        self.goto(job.url, wait_ms=4000)
        el = self.page.locator('[class*="description"], [data-test*="Description"]').first
        if el.count():
            job.description = el.inner_text().strip()
        return job

    def apply(self, job: Job, resume_path: str, submit: bool) -> ApplyResult:
        res = self.simple_apply(job, resume_path, submit, go=job.external_id not in self.page.url,
                                apply_pattern=r"^\s*apply( now)?\s*$",
                                submit_pattern=r"^(send application|submit application|apply|send)$")
        if res.status == MANUAL and re.search(LOCATION_REFUSED, res.notes + " ".join(res.unanswered), re.I):
            # the startup only hires from other countries/timezones: nothing to finish by hand
            return ApplyResult(SKIPPED, "location not accepted by the employer (Wellfound)")
        return res
