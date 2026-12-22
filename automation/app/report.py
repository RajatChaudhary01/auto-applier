"""Why jobs were NOT applied to: data/reports/not_applied_<date>.md (+ .csv).

Built from jobs.db and the day's run log, so it is safe to run at any time, also
during a run. The .md groups jobs by blocker with a possible fix; the .csv has one
row per job.
"""
import csv
import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date

from app.config import DATA_DIR, DB_PATH

# (blocker, pattern on "status: reason", what would fix it). First match wins.
RULES = [
    ("Company-site application", r"^external:", "Add form fillers for the most frequent sites (table below)."),
    ("Screening question not answered", r"^manual:.*question", "Add answers for the questions listed below."),
    ("Apply button / form step not found", r"^manual:|no .*button|no confirmation", "Check the site by hand; fix selectors."),
    ("Apply crashed or timed out", r"^failed:", "Read the error and data/debug snapshot; then ./aa retry failed."),
    ("Job closed or expired", r"^closed:", "Nothing to fix; searching more often helps."),
    ("Already applied", r"^already_applied:|same job already", "Nothing to fix."),
    ("Company cap", r"already \d+ at ", "matching.max_per_company in config/profile.yaml."),
    ("Handed to LinkedIn", r"handed to linkedin", "Nothing to fix; applied via the LinkedIn row."),
    ("Location", r"location|remote", "Check the location rules; some are real restrictions."),
    ("Experience requirement", r"yrs|experience", "Widen experience tolerance if wanted."),
    ("Salary below minimum", r"lpa|salary|ctc", "Minimum CTC in config/profile.yaml."),
    ("Title filtered out", r"title ", "Review near misses below; adjust title keywords."),
    ("Low match score", r"score \d+ <", "Review skill keywords or min_score_to_apply."),
    ("Waiting in queue", r"^(matched|ready):", "Daily caps, or the platform has not run yet."),
]
NEAR_MISS = re.compile(r"devops|sre\b|reliability|cloud|platform|infra|kubernetes|aws|azure|gcp", re.I)


def _reason(row) -> str:
    return row["notes"] or "; ".join(json.loads(row["score_reasons"] or "[]"))


def _blocker(status: str, reason: str) -> tuple:
    text = f"{status}: {reason}"
    for name, pattern, fix in RULES:
        if re.search(pattern, text, re.I):
            return name, fix
    return "Other", "Read the reason."


def _site(reason: str) -> str:
    m = re.search(r"https?://([^/\s]+)", reason)
    if not m:
        return ""
    host = m.group(1).lower()
    for ats in ("myworkdayjobs", "oraclecloud", "successfactors", "greenhouse", "lever.co", "smartrecruiters",
                "icims", "taleo", "darwinbox", "keka", "zohorecruit", "ashbyhq"):
        if ats in host:
            return ats
    return host


def _table(head: tuple, rows: list) -> list:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in r) + " |" for r in rows]
    return out + [""]


def build(day: str = "") -> str:
    """Write the report for jobs whose status was set on `day` (default today). Returns the .md path."""
    day = day or date.today().isoformat()
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM jobs WHERE status_at LIKE ? AND status != 'applied' ORDER BY score DESC",
                        (day + "%",)).fetchall()
    applied = conn.execute("SELECT COUNT(*) FROM jobs WHERE status_at LIKE ? AND status = 'applied'",
                           (day + "%",)).fetchone()[0]

    groups, fixes, records = defaultdict(list), {}, []
    for r in rows:
        reason = _reason(r)
        name, fixes[name] = _blocker(r["status"], reason)
        groups[name].append((r, reason))
        records.append((name, r["status"], r["platform"], r["score"], r["company"], r["title"], reason, r["url"]))

    md = [f"# Not applied: {day}", "", f"Applied: **{applied}**. Not applied: **{len(rows)}**.", "",
          "## Blockers", ""]
    md += _table(("Blocker", "Jobs", "Possible fix"),
                 [(n, len(g), fixes[n]) for n, g in sorted(groups.items(), key=lambda kv: -len(kv[1]))])

    log = DATA_DIR / "logs" / f"run_{day.replace('-', '')}.log"
    if log.exists():
        problems = Counter(re.sub(r"https?://\S+", "<url>", line[9:])[:160]
                           for line in log.read_text(errors="replace").splitlines()
                           if re.match(r"\d\d:\d\d:\d\d (WARNING|ERROR)", line))
        if problems:
            md += ["## Platform problems in the run log", ""]
            md += _table(("Times", "Message"), [(n, m) for m, n in problems.most_common(20)])

    sites = Counter(_site(reason) for _, reason in groups.get("Company-site application", []))
    sites.pop("", None)
    if sites:
        md += ["## Company sites", ""] + _table(("Site", "Jobs"), sites.most_common(15))

    asked = conn.execute("SELECT question, COUNT(DISTINCT job_key) n FROM questions WHERE answered = 0 "
                         "AND created_at LIKE ? GROUP BY question ORDER BY n DESC", (day + "%",)).fetchall()
    if asked:
        md += ["## Unanswered questions", ""] + _table(("Jobs", "Question"), [(q["n"], q["question"][:200]) for q in asked])

    near = [(r["title"], r["company"], reason) for r, reason in groups.get("Title filtered out", [])
            if NEAR_MISS.search(r["title"] or "")]
    if near:
        md += [f"## Near misses: relevant-looking titles filtered out ({len(near)}, first 30)", ""]
        md += _table(("Title", "Company", "Reason"), near[:30])

    out = DATA_DIR / "reports"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"not_applied_{day}.md"
    path.write_text("\n".join(md))
    with open(path.with_suffix(".csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(("blocker", "status", "platform", "score", "company", "title", "reason", "url"))
        w.writerows(records)
    return str(path)
