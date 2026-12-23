"""The daily run: search -> score -> apply, platform by platform.

    for each enabled platform (one persistent browser profile each):
      1. search every query x location, store new jobs in data/jobs.db
      2. score new jobs (rule-based); promising ones get their full JD fetched
         and are re-scored; passing jobs become "matched"
      3. work the matched backlog best-first until the platform/total cap:
         dry run -> "ready" (stops before submit), live -> "applied"
    then print + Telegram a summary.
"""
import logging
import random
import re
import time
from collections import Counter
from datetime import datetime

from app import db, matcher, notify, report, resume_files
from app.browser import session, snapshot
from app.config import DEFAULT_RESUME, AUTOMATION, SEARCH, MATCHING, platform_settings
from app.db import MATCHED
from app.models import APPLIED, READY, MANUAL, EXTERNAL, FAILED, SKIPPED
from app.platforms import REGISTRY
from app.platforms.linkedin import DailyLimitReached
from app.textutil import infer_exp_from_text

MAX_FAILED_IN_A_ROW = 3

logger = logging.getLogger("pipeline")

# Hirist and Cutshort search works without login; the rest need a session.
PUBLIC_SEARCH = {"hirist", "cutshort"}


def within_active_hours() -> bool:
    start, end = AUTOMATION.get("active_hours", ["00:00", "23:59"])
    now = datetime.now().strftime("%H:%M")
    return start <= now <= end


def _score(conn, job, platform=None, fetch: bool = True):
    """Score a job; fetch the full JD for promising ones and re-score."""
    if job.exp_min is None and job.description:
        job.exp_min, job.exp_max = infer_exp_from_text(job.description)
    m = matcher.score_job(job)
    threshold = MATCHING["min_score_to_apply"]
    if not m.skipped and fetch and platform and len(job.description) < 400 and m.score >= threshold - 20:
        try:
            platform.fetch_description(job)
            db.save_description(conn, job.key, job.description)
            db.upsert_job(conn, job)       # easy_apply / extra may have changed
            if job.exp_min is None:
                job.exp_min, job.exp_max = infer_exp_from_text(job.description)
            m = matcher.score_job(job)
        except Exception as e:
            logger.warning("%s: JD fetch failed for %s: %s", job.platform, job.url, e)
    db.save_score(conn, job.key, m.score, m.reasons, m.variant)
    if m.skipped:
        db.set_status(conn, job.key, SKIPPED, m.skip_reason)
    elif m.score < threshold:
        db.set_status(conn, job.key, SKIPPED, f"score {m.score} < {threshold}")
    else:
        db.set_status(conn, job.key, MATCHED, f"score {m.score}")
    return m


def hand_off_linkedin(conn, row, notes: str) -> bool:
    """Foundit reposts many LinkedIn jobs: give those to the LinkedIn adapter (often Easy Apply)
    instead of listing them as external. True if the job was handed over."""
    m = re.search(r"linkedin\.com/jobs/view/(\d+)", notes or "")
    if not m or row["platform"] == "linkedin" or not platform_settings("linkedin").get("enabled"):
        return False
    lid = m.group(1)
    db.hand_off(conn, row, "linkedin", lid, f"https://www.linkedin.com/jobs/view/{lid}/")
    db.set_status(conn, row["key"], SKIPPED, f"handed to linkedin:{lid}")
    return True


def run_platform(conn, name: str, submit: bool, search: bool = True, apply: bool = True,
                 total_left: int = 10 ** 6) -> dict:
    stats = Counter()
    done_status = APPLIED if submit else READY
    cap = int(platform_settings(name).get("cap", 10))
    left = min(cap - db.count_today(conn, (done_status,), name), total_left)

    with session(name) as (ctx, page):
        p = REGISTRY[name](ctx, page)
        logged_in = p.is_logged_in()
        if not logged_in:
            stats["not_logged_in"] = 1
            logger.warning("%s: not logged in - run `python -m app.run login %s`", name, name)
            if name not in PUBLIC_SEARCH:
                return dict(stats)

        def store(found, prefix=""):
            stats[prefix + "found"] += len(found)
            for job in found:
                if db.upsert_job(conn, job) is None:
                    stats[prefix + "new"] += 1
                    m = _score(conn, job, p)
                    stats[prefix + ("matched" if not m.skipped and m.score >= MATCHING["min_score_to_apply"]
                                    else "skipped")] += 1

        if search:
            searched = set()
            for query in SEARCH["queries"]:
                for location in SEARCH["locations"]:
                    key = p.search_key(query, location)
                    if key in searched:
                        continue
                    searched.add(key)
                    try:
                        found = p.search(query, location, SEARCH.get("max_results_per_query", 40))
                    except Exception as e:
                        logger.warning("%s: search %r/%r failed: %s", name, query, location, e)
                        snapshot(page, name, "search_error")
                        stats["search_errors"] += 1
                        continue
                    store(found)
                    time.sleep(random.uniform(2, 6))
            if logged_in:
                try:
                    store(p.extra_search(), "agent_")
                except Exception as e:
                    logger.warning("%s: agent search failed: %s", name, e)
                    snapshot(page, name, "agent_search_error")
                    stats["search_errors"] += 1

        if not apply or not logged_in:
            return dict(stats)

        failed_in_a_row = 0
        for row in db.backlog(conn, name, include_ready=submit):
            if left <= 0:
                stats["cap_reached"] = 1
                break
            job = db.row_to_job(row)
            dup = db.applied_elsewhere(conn, job.key, row["dedup_key"])
            if dup:
                db.set_status(conn, job.key, SKIPPED, f"same job already {dup['status']} via {dup['platform']}")
                stats["cross_platform_dup"] += 1
                continue
            per_company = MATCHING.get("max_per_company")
            if per_company and row["dedup_key"].split("|", 1)[0]:
                days = int(MATCHING.get("company_window_days", 30))
                if db.company_count(conn, job.key, row["dedup_key"], days) >= int(per_company):
                    db.set_status(conn, job.key, SKIPPED, f"already {per_company} at {job.company} in {days} days")
                    stats["company_cap"] += 1
                    continue
            try:
                variant, resume_path = resume_files.path_for(row["resume_variant"] or DEFAULT_RESUME)
                logger.info("%s: %s %s @ %s (score %s, resume %s)", name, "APPLY" if submit else "DRY-RUN",
                            job.title, job.company, row["score"], variant)
                res = p.apply(job, resume_path, submit)
            except DailyLimitReached as e:
                logger.warning("%s: platform daily limit reached%s", name, f" ({e})" if str(e) else "")
                stats["platform_limit"] = 1
                break
            except Exception as e:
                logger.exception("%s: apply crashed on %s", name, job.url)
                snapshot(p.page, name, "apply_crash")
                db.set_status(conn, job.key, FAILED, str(e)[:500])
                stats[FAILED] += 1
                failed_in_a_row += 1
                # a crash after the Apply click may still have submitted, and FAILED doesn't use up the
                # cap: stop this platform before a broken flow walks the whole backlog
                if submit and failed_in_a_row >= MAX_FAILED_IN_A_ROW:
                    logger.error("%s: %d apply crashes in a row - stopping this platform", name, failed_in_a_row)
                    stats["stopped_after_failures"] = 1
                    break
                continue
            failed_in_a_row = 0
            if res.status == EXTERNAL and hand_off_linkedin(conn, row, res.notes):
                stats["handed_to_linkedin"] += 1
                continue
            db.set_status(conn, job.key, res.status, res.notes)
            db.log_questions(conn, job.key, name, res.questions, res.unanswered)
            stats[res.status] += 1
            if res.status == done_status:
                left -= 1
            if res.status in (APPLIED, READY, MANUAL):
                if submit:
                    time.sleep(random.uniform(AUTOMATION["min_delay_seconds_between_applications"],
                                              AUTOMATION["max_delay_seconds_between_applications"]))
                else:
                    time.sleep(random.uniform(3, 8))
    return dict(stats)


def run(platforms: list, submit: bool, search: bool = True, apply: bool = True, force_hours: bool = False) -> str:
    if apply and not force_hours and not within_active_hours():
        msg = f"Outside active hours {AUTOMATION.get('active_hours')} - not applying (use --force-hours)."
        logger.warning(msg)
        apply = False
        if not search:
            return msg
    conn = db.connect()
    done_status = APPLIED if submit else READY
    results = {}
    for name in platforms:
        total_left = int(AUTOMATION["daily_cap_total"]) - db.count_today(conn, (done_status,))
        if apply and total_left <= 0:
            results[name] = {"skipped": "total daily cap reached"}
            continue
        started = time.time()
        try:
            results[name] = run_platform(conn, name, submit, search=search, apply=apply, total_left=total_left)
        except Exception as e:
            logger.exception("%s: run failed", name)
            results[name] = {"error": str(e)[:200]}
        results[name]["minutes"] = round((time.time() - started) / 60, 1)

    mode = "LIVE" if submit else "DRY RUN"
    lines = [f"Auto-applier {mode} - {datetime.now():%d %b %H:%M}"]
    for name, s in results.items():
        bits = ", ".join(f"{k}={v}" for k, v in s.items() if k != "minutes")
        lines.append(f"• {name}: {bits or 'nothing'} ({s.get('minutes', 0)} min)")
    lines.append(f"Today: {db.count_today(conn, (APPLIED,))} applied, {db.count_today(conn, (READY,))} ready, "
                 f"{db.count_today(conn, (MANUAL, EXTERNAL))} need you  ->  python -m app.run review")
    try:
        lines.append(f"Why the rest were not applied: {report.build()}")
    except Exception as e:  # the report must never lose the run summary
        logger.warning("not-applied report failed: %s", e)
    summary = "\n".join(lines)
    notify.send(summary)
    return summary
