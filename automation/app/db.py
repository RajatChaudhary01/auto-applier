"""SQLite store: every job seen, its score, and what happened when we applied.

Replaces the old CSV tracker. One row per platform job (key = "platform:id");
`dedup_key` (normalized company + title) catches the same opening posted on
several platforms so we only apply once.
"""
import json
import re
import sqlite3
from datetime import datetime, date, timedelta
from typing import Optional

from app.config import DB_PATH
from app.models import Job, APPLIED, READY, ALREADY

MATCHED = "matched"   # passed the matcher, waiting to be applied (cap/backlog)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    key TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    external_id TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT, company TEXT, location TEXT,
    exp_min REAL, exp_max REAL,
    salary_min_lpa REAL, salary_max_lpa REAL, salary_text TEXT,
    remote INTEGER, skills TEXT, description TEXT, posted TEXT,
    easy_apply INTEGER, extra TEXT,
    dedup_key TEXT,
    score INTEGER, score_reasons TEXT, resume_variant TEXT,
    status TEXT, notes TEXT,
    first_seen TEXT, updated_at TEXT, status_at TEXT
);
CREATE INDEX IF NOT EXISTS jobs_dedup ON jobs(dedup_key);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, status_at);

CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_key TEXT, platform TEXT,
    question TEXT, answer TEXT, source TEXT,
    answered INTEGER, created_at TEXT
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def _norm(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"\b(pvt|private|ltd|limited|llp|inc|technologies|technology|solutions|india|services)\b", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def dedup_key(company: str, title: str) -> str:
    return f"{_norm(company)}|{_norm(title)}"


def get(conn, key: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM jobs WHERE key = ?", (key,)).fetchone()


def upsert_job(conn, job: Job) -> Optional[str]:
    """Insert a newly seen job, or refresh listing fields of a known one.
    Returns the existing status (None if the job is new)."""
    row = get(conn, job.key)
    now = _now()
    fields = dict(
        url=job.url, title=job.title, company=job.company, location=job.location,
        exp_min=job.exp_min, exp_max=job.exp_max,
        salary_min_lpa=job.salary_min_lpa, salary_max_lpa=job.salary_max_lpa, salary_text=job.salary_text,
        remote=None if job.remote is None else int(job.remote),
        skills=json.dumps(job.skills), posted=job.posted,
        easy_apply=None if job.easy_apply is None else int(job.easy_apply),
        extra=json.dumps(job.extra), dedup_key=dedup_key(job.company, job.title), updated_at=now,
    )
    if row is None:
        fields.update(key=job.key, platform=job.platform, external_id=job.external_id,
                      description=job.description, first_seen=now)
        cols = ",".join(fields)
        conn.execute(f"INSERT INTO jobs ({cols}) VALUES ({','.join('?' * len(fields))})", list(fields.values()))
        conn.commit()
        return None
    # keep a longer description if we already fetched the full JD
    if job.description and len(job.description) > len(row["description"] or ""):
        fields["description"] = job.description
    sets = ",".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE jobs SET {sets} WHERE key = ?", [*fields.values(), job.key])
    conn.commit()
    return row["status"]


def save_description(conn, key: str, description: str) -> None:
    conn.execute("UPDATE jobs SET description = ?, updated_at = ? WHERE key = ?", (description, _now(), key))
    conn.commit()


def save_score(conn, key: str, score: int, reasons: list, variant: str) -> None:
    conn.execute("UPDATE jobs SET score = ?, score_reasons = ?, resume_variant = ?, updated_at = ? WHERE key = ?",
                 (score, json.dumps(reasons), variant, _now(), key))
    conn.commit()


def set_status(conn, key: str, status: str, notes: str = "") -> None:
    now = _now()
    conn.execute("UPDATE jobs SET status = ?, notes = ?, status_at = ?, updated_at = ? WHERE key = ?",
                 (status, notes, now, now, key))
    conn.commit()


def log_questions(conn, job_key: str, platform: str, answered: list, unanswered: list) -> None:
    now = _now()
    rows = [(job_key, platform, q["question"], str(q["answer"]), q["source"], 1, now) for q in answered]
    rows += [(job_key, platform, q, None, None, 0, now) for q in unanswered]
    conn.executemany("INSERT INTO questions (job_key, platform, question, answer, source, answered, created_at) "
                     "VALUES (?,?,?,?,?,?,?)", rows)
    conn.commit()


def count_today(conn, statuses: tuple, platform: Optional[str] = None) -> int:
    q = f"SELECT COUNT(*) FROM jobs WHERE status IN ({','.join('?' * len(statuses))}) AND status_at LIKE ?"
    args = [*statuses, f"{date.today().isoformat()}%"]
    if platform:
        q += " AND platform = ?"
        args.append(platform)
    return conn.execute(q, args).fetchone()[0]


def applied_elsewhere(conn, job_key: str, dkey: str) -> Optional[sqlite3.Row]:
    """Same company+title already applied (or dry-run ready) through another listing."""
    return conn.execute(
        "SELECT * FROM jobs WHERE dedup_key = ? AND key != ? AND status IN (?, ?, ?) LIMIT 1",
        (dkey, job_key, APPLIED, READY, ALREADY)).fetchone()


def company_count(conn, job_key: str, dkey: str, days: int) -> int:
    """Other jobs at the same company (normalized, any platform) applied or dry-run ready in the last `days`."""
    since = (date.today() - timedelta(days=days)).isoformat()
    company = dkey.split("|", 1)[0]
    return conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE dedup_key LIKE ? AND key != ? AND status IN (?, ?) AND status_at >= ?",
        (company.replace("%", "") + "|%", job_key, APPLIED, READY, since)).fetchone()[0]


def backlog(conn, platform: str, include_ready: bool) -> list:
    """Jobs that passed the matcher but haven't been applied yet, best first."""
    statuses = [MATCHED] + ([READY] if include_ready else [])
    return conn.execute(
        f"SELECT * FROM jobs WHERE platform = ? AND status IN ({','.join('?' * len(statuses))}) "
        "ORDER BY score DESC, first_seen DESC", [platform, *statuses]).fetchall()


def hand_off(conn, row: sqlite3.Row, platform: str, external_id: str, url: str) -> bool:
    """List a repost under the platform it points to (a Foundit job whose apply link is a LinkedIn
    job) so that platform's own apply flow tries it, with the score already earned.
    False if that platform already knows the job (its row keeps its own status)."""
    if get(conn, f"{platform}:{external_id}"):
        return False
    job = row_to_job(row)
    job.platform, job.external_id, job.url = platform, external_id, url
    job.easy_apply, job.extra = None, {"via": row["key"]}
    upsert_job(conn, job)
    save_score(conn, job.key, row["score"], json.loads(row["score_reasons"] or "[]"), row["resume_variant"])
    set_status(conn, job.key, MATCHED, f"via {row['key']}")
    return True


def row_to_job(row: sqlite3.Row) -> Job:
    return Job(
        platform=row["platform"], external_id=row["external_id"], url=row["url"], title=row["title"] or "",
        company=row["company"] or "", location=row["location"] or "",
        exp_min=row["exp_min"], exp_max=row["exp_max"],
        salary_min_lpa=row["salary_min_lpa"], salary_max_lpa=row["salary_max_lpa"],
        salary_text=row["salary_text"] or "",
        remote=None if row["remote"] is None else bool(row["remote"]),
        skills=json.loads(row["skills"] or "[]"), description=row["description"] or "", posted=row["posted"] or "",
        easy_apply=None if row["easy_apply"] is None else bool(row["easy_apply"]),
        extra=json.loads(row["extra"] or "{}"),
    )
