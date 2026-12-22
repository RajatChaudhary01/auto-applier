"""Rule-based job matcher - no LLM needed, runs in microseconds per job.

Score (0-100):
  skills      50  share of your core skills that the job mentions (title/skills/JD)
  title       25  title contains a target keyword (strongest match wins)
  experience  15  how well the job's experience range fits your years
  salary      10  listed range reaches min_ctc_lpa (unknown = half credit)

Hard skips (status "skipped" with a reason) happen before scoring: excluded
title/text keywords, experience minimum too high, salary max below target, or
a location you didn't list.
"""
import re
from dataclasses import dataclass, field
from typing import Optional

from app.config import CANDIDATE, MATCHING, PROFILE
from app.models import Job

# skill aliases -> canonical core skill
_ALIASES = {
    "k8s": "kubernetes", "aks": "kubernetes", "eks": "kubernetes", "gke": "kubernetes", "openshift": "kubernetes",
    "microsoft azure": "azure", "windows azure": "azure",
    "amazon web services": "aws", "google cloud": "gcp", "google cloud platform": "gcp",
    "cicd": "ci/cd", "ci cd": "ci/cd", "continuous integration": "ci/cd",
    "shell": "bash", "shell scripting": "bash", "unix": "linux",
    "github action": "github actions", "iac": "terraform",
    "site reliability": "sre", "reliability engineering": "sre",
}


# where a remote job may be based (a remote job "in Dubai" is skipped)
_INDIA_PLACES = ("india", "bengaluru", "bangalore", "hyderabad", "pune", "mumbai", "delhi", "new delhi", "ncr",
                 "gurgaon", "gurugram", "noida", "chennai", "kolkata", "ahmedabad", "bhubaneswar", "jaipur",
                 "kochi", "chandigarh", "mohali", "indore", "coimbatore", "trivandrum", "thiruvananthapuram",
                 "nagpur", "vadodara", "lucknow", "mysore", "mysuru", "visakhapatnam", "work from home")
# sites that only list Indian jobs, so a blank location there still means India
_INDIA_ONLY_PLATFORMS = {"naukri", "instahyre", "hirist", "foundit", "cutshort"}


@dataclass
class Match:
    score: int
    variant: str
    reasons: list = field(default_factory=list)
    skip_reason: Optional[str] = None

    @property
    def skipped(self) -> bool:
        return self.skip_reason is not None


def _has(text: str, phrase: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", text) is not None


def _found_skills(text: str) -> set:
    found = {s for s in MATCHING["core_skills"] if _has(text, s)}
    found |= {canon for alias, canon in _ALIASES.items() if _has(text, alias) and canon in MATCHING["core_skills"]}
    return found


def pick_variant(title: str) -> str:
    t = title.lower()
    best, best_hits = PROFILE["resumes"].get("default", "cloud_devops"), 0
    for variant, meta in PROFILE["resumes"].items():
        if not isinstance(meta, dict):
            continue
        hits = sum(1 for kw in meta.get("title_keywords", []) if kw in t)
        if hits > best_hits:
            best, best_hits = variant, hits
    return best


def score_job(job: Job) -> Match:
    title = (job.title or "").lower()
    body = " ".join([title, " ".join(job.skills).lower(), (job.description or "").lower()])
    variant = pick_variant(job.title)
    years = float(CANDIDATE["experience_years"])

    # ---------- hard skips ----------
    company = (job.company or "").lower()
    for kw in MATCHING.get("company_exclude") or []:
        if _has(company, kw.strip().lower()):
            return Match(0, variant, skip_reason=f"company blocklisted ('{kw.strip()}')")
    for kw in MATCHING["title_exclude"]:
        if _has(title, kw.strip()):
            return Match(0, variant, skip_reason=f"title contains '{kw.strip()}'")
    if not any(kw in title for kw in MATCHING["title_include"]):
        return Match(0, variant, skip_reason="title has no target keyword")
    for kw in MATCHING["text_exclude"]:
        if _has(body, kw):
            return Match(0, variant, skip_reason=f"mentions '{kw}'")

    tol = float(MATCHING.get("experience_tolerance_years", 1))
    if job.exp_min is not None and job.exp_min > years + tol:
        return Match(0, variant, skip_reason=f"needs {job.exp_min:g}+ yrs")

    min_ctc = float(MATCHING["min_ctc_lpa"])
    if job.salary_max_lpa and job.salary_max_lpa < min_ctc:
        return Match(0, variant, skip_reason=f"max salary {job.salary_max_lpa:g} LPA < {min_ctc:g}")
    if job.salary_max_lpa is None and MATCHING.get("skip_if_salary_unknown"):
        return Match(0, variant, skip_reason="salary not listed")

    loc = (job.location or "").lower()
    allowed = [a.lower() for a in MATCHING["allowed_locations"]]
    if loc and not any(a in loc for a in allowed):
        # remote is fine from anywhere in India, not from Dubai / the US (Wellfound marks those remote too)
        if not (job.remote and any(_has(loc, c) for c in _INDIA_PLACES)):
            return Match(0, variant, skip_reason=f"location '{job.location}'")
    if not loc and job.remote and job.platform not in _INDIA_ONLY_PLATFORMS:
        return Match(0, variant, skip_reason="remote, location not listed (often US-only)")

    # ---------- score ----------
    reasons = []
    skills = _found_skills(body)
    # A job typically names 5-8 of our skills; 7 = full marks.
    skill_pts = min(50, round(len(skills) / 7 * 50))
    reasons.append(f"skills {len(skills)}: {', '.join(sorted(skills)) or '-'}")

    strong = ("devops", "sre", "site reliability", "cloud engineer", "platform engineer", "kubernetes",
              "infrastructure engineer", "cloud devops", "azure devops")
    title_pts = 25 if any(k in title for k in strong) else 15
    reasons.append(f"title {title_pts}/25")

    if job.exp_min is None:
        exp_pts = 10
    elif job.exp_min <= years and (job.exp_max is None or job.exp_max >= years):
        exp_pts = 15
    elif job.exp_min <= years + tol:
        exp_pts = 8
    else:
        exp_pts = 0
    reasons.append(f"exp {exp_pts}/15")

    if job.salary_max_lpa is None:
        sal_pts = 5
    else:
        sal_pts = 10
    reasons.append(f"salary {sal_pts}/10")

    score = skill_pts + title_pts + exp_pts + sal_pts
    return Match(score, variant, reasons)
