"""Command line entry point. From the project root use the ./aa wrapper
(= cd automation && ../.venv/bin/python -m app.run ...):

    ./aa login naukri          # one-time: log in by hand in the browser window
    ./aa check naukri          # verify search / JD / apply-button on the live site
    ./aa run                   # daily run (dry run unless automation.submit: true)
    ./aa run --submit          # force a live run
    ./aa review                # what needs you: manual, external, ready
    ./aa questions             # unanswered screening questions -> add to answers.yaml
    ./aa status                # counts per platform / status
    ./aa ask "Expected CTC?"   # test how a question would be answered
    ./aa rescore               # re-apply the matcher after editing profile.yaml
    ./aa export                # CSV of every job seen
"""
import argparse
import csv
import logging
import sys
from datetime import datetime

from app.config import AUTOMATION, CANDIDATE, DATA_DIR, SEARCH, enabled_platforms


def _setup_logging(verbose: bool):
    log_dir = DATA_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(log_dir / f"run_{datetime.now():%Y%m%d}.log")])


def _platforms(names):
    from app.platforms import REGISTRY
    names = names or enabled_platforms()
    bad = [n for n in names if n not in REGISTRY]
    if bad:
        sys.exit(f"unknown platform(s): {', '.join(bad)} (have: {', '.join(REGISTRY)})")
    return names


def cmd_login(args):
    """Open each platform's Chrome profile so you can log in by hand.

    In a terminal: press Enter when done. Without one (e.g. launched in the
    background): just close the Chrome window when you're logged in."""
    from app.browser import session
    from app.platforms import REGISTRY
    interactive = sys.stdin.isatty()
    for name in _platforms(args.platforms):
        cls = REGISTRY[name]
        with session(name, headless=False) as (ctx, page):
            page.goto(cls.login_url, wait_until="domcontentloaded")
            print(f"\n[{name}] Log in in the browser window (click Login if needed; password, OTP, CAPTCHA -"
                  " whatever it asks).", flush=True)
            if interactive:
                input(f"[{name}] Press Enter here once you can see your logged-in dashboard... ")
            else:
                print(f"[{name}] Close the Chrome window when you're logged in.", flush=True)
                ctx.wait_for_event("close", timeout=0)
                print(f"[{name}] window closed", flush=True)
                continue
            ok = cls(ctx, page).is_logged_in()
            print(f"[{name}] {'logged in - session saved' if ok else 'still looks logged OUT - try again'}")
    if not interactive:
        for name in _platforms(args.platforms):     # window is gone: re-open briefly to verify
            with session(name) as (ctx, page):
                ok = REGISTRY[name](ctx, page).is_logged_in()
            print(f"[{name}] {'logged in - session saved' if ok else 'still looks logged OUT - run login again'}",
                  flush=True)


def cmd_check(args):
    """Smoke test each platform against the live site without applying."""
    from app import matcher
    from app.browser import session
    from app.platforms import REGISTRY
    query, location = SEARCH["queries"][0], args.location or SEARCH["locations"][0]
    for name in _platforms(args.platforms):
        print(f"\n===== {name}  ({query} / {location})")
        with session(name) as (ctx, page):
            p = REGISTRY[name](ctx, page)
            try:
                print(f"  logged in : {p.is_logged_in()}")
                jobs = p.search(query, location, 20)
                print(f"  search    : {len(jobs)} jobs")
                for j in jobs[:5]:
                    print(f"     - {j.title[:60]!r} | {j.company[:30]!r} | {j.location[:30]!r} | "
                          f"exp {j.exp_min}-{j.exp_max} | sal {j.salary_min_lpa}-{j.salary_max_lpa} | {j.url[:70]}")
                if not jobs:
                    print("  -> search returned nothing: see data/debug/ for the saved page")
                    continue
                target = next((j for j in jobs if not matcher.score_job(j).skipped), jobs[0])
                p.fetch_description(target)
                print(f"  JD        : {len(target.description)} chars, easy_apply={target.easy_apply} ({target.url})")
                print(f"              {target.description[:200]!r}")
                m = matcher.score_job(target)
                print(f"  score     : {m.score} {m.skip_reason or ''} {m.reasons}")
                if not args.no_apply:
                    res = p.apply(target, "", submit=False)
                    print(f"  dry apply : {res.status} - {res.notes}")
                    for q in res.questions:
                        print(f"     Q {q['question'][:70]!r} -> {q['answer']!r} ({q['source']})")
                    for q in res.unanswered:
                        print(f"     UNANSWERED {q[:90]!r}")
            except Exception as e:
                from app.browser import snapshot
                print(f"  ERROR     : {e!r}\n  debug     : {snapshot(page, name, 'check_error')}")


def cmd_run(args):
    from app import pipeline
    submit = args.submit or bool(AUTOMATION.get("submit"))
    if submit and not args.yes and sys.stdin.isatty():
        if input("LIVE run: applications will really be submitted. Type 'yes' to continue: ").strip() != "yes":
            sys.exit("aborted")
    print(pipeline.run(_platforms(args.platforms), submit=submit, search=not args.apply_only,
                       apply=not args.search_only, force_hours=args.force_hours))


def cmd_status(args):
    from app import db
    conn = db.connect()
    rows = conn.execute("SELECT platform, status, COUNT(*) n FROM jobs GROUP BY platform, status "
                        "ORDER BY platform, n DESC").fetchall()
    cur = None
    for r in rows:
        if r["platform"] != cur:
            cur = r["platform"]
            print(f"\n{cur}")
        print(f"   {r['status'] or '-':18} {r['n']}")
    today = datetime.now().date().isoformat()
    t = conn.execute("SELECT status, COUNT(*) n FROM jobs WHERE status_at LIKE ? GROUP BY status", (f"{today}%",)).fetchall()
    print("\ntoday: " + (", ".join(f"{r['status']}={r['n']}" for r in t) or "nothing yet"))


def cmd_review(args):
    from app import db
    conn = db.connect()
    for status, title in (("manual", "NEEDS YOU (finish or check by hand)"),
                          ("external", "APPLY ON COMPANY SITE (good matches, not automatable)"),
                          ("ready", "DRY-RUN READY (would be submitted on a live run)"),
                          ("failed", "FAILED (see notes / data/debug)")):
        rows = conn.execute("SELECT * FROM jobs WHERE status = ? ORDER BY score DESC, status_at DESC LIMIT ?",
                            (status, args.limit)).fetchall()
        if not rows:
            continue
        print(f"\n=== {title}: {len(rows)}")
        for r in rows:
            print(f" [{r['score']:>3}] {r['platform']:9} {r['title'][:55]} @ {r['company'][:30]}")
            print(f"        {r['url']}")
            if r["notes"]:
                print(f"        {r['notes'][:200]}")


def cmd_questions(args):
    from app import db
    conn = db.connect()
    rows = conn.execute("SELECT question, COUNT(*) n, GROUP_CONCAT(DISTINCT platform) p FROM questions "
                        "WHERE answered = 0 GROUP BY lower(question) ORDER BY n DESC LIMIT 60").fetchall()
    if not rows:
        print("No unanswered questions yet.")
    for r in rows:
        print(f"{r['n']:>3}x [{r['p']}] {r['question'][:150]}")
    if rows:
        print("\nAdd rules for these to config/answers.yaml, then those jobs can be retried with:"
              "\n  python -m app.run retry manual")
    print("\nAnswers given by the LLM (double-check these):")
    for r in conn.execute("SELECT question, answer FROM questions WHERE source = 'llm' "
                          "ORDER BY id DESC LIMIT 20").fetchall():
        print(f"   {r['question'][:80]!r} -> {r['answer'][:80]!r}")


def cmd_retry(args):
    """Put jobs of a status back in the backlog (e.g. after adding answers)."""
    from app import db
    conn = db.connect()
    n = conn.execute("UPDATE jobs SET status = 'matched', notes = 'retry' WHERE status = ?", (args.status,)).rowcount
    conn.commit()
    print(f"{n} '{args.status}' jobs moved back to the backlog")


KEEP_SKIPPED = ("dropped by user", "same job already", "already ", "location not accepted", "handed to ")


def cmd_rescore(args):
    """Re-apply the matcher to stored jobs after editing profile.yaml (no browsing)."""
    from app import db, matcher
    from app.config import MATCHING
    conn = db.connect()
    moved = 0
    # "ready" too: a live run submits ready jobs, so ones that no longer pass must drop out
    for row in conn.execute("SELECT * FROM jobs WHERE status IN ('matched', 'skipped', 'ready')").fetchall():
        if row["status"] == "skipped" and (row["notes"] or "").startswith(KEEP_SKIPPED):
            continue    # skipped by hand / as a duplicate / per-company cap, not by the matcher
        m = matcher.score_job(db.row_to_job(row))
        passes = not m.skipped and m.score >= MATCHING["min_score_to_apply"]
        status = ("ready" if row["status"] == "ready" else "matched") if passes else "skipped"
        db.save_score(conn, row["key"], m.score, m.reasons, m.variant)
        if status != row["status"]:
            db.set_status(conn, row["key"], status, m.skip_reason or f"score {m.score}")
            moved += 1
    print(f"rescored; {moved} jobs changed status")


def cmd_ask(args):
    from app import answers
    a = answers.answer(args.question, kind="choice" if args.options else "text",
                       options=args.options or None, use_llm=not args.no_llm)
    print(f"{a.value!r}  (source: {a.source})" if a else "UNANSWERED -> would go to manual review")


def cmd_export(args):
    from app import db
    conn = db.connect()
    out = DATA_DIR / "jobs_export.csv"
    rows = conn.execute("SELECT platform, status, score, title, company, location, exp_min, exp_max, "
                        "salary_min_lpa, salary_max_lpa, resume_variant, url, notes, first_seen, status_at "
                        "FROM jobs ORDER BY status_at DESC").fetchall()
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(rows[0].keys() if rows else [])
        w.writerows([tuple(r) for r in rows])
    print(f"wrote {len(rows)} rows to {out}")


def cmd_report(args):
    from app import report
    print(f"wrote {report.build(args.day)}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m app.run", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--headless", action="store_true", help="no visible browser window (more likely to be bot-flagged)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("login", help="log in by hand once per platform")
    s.add_argument("platforms", nargs="*")
    s.set_defaults(fn=cmd_login)

    s = sub.add_parser("check", help="verify search/JD/apply-button against the live site (never submits)")
    s.add_argument("platforms", nargs="*")
    s.add_argument("--location")
    s.add_argument("--no-apply", action="store_true", help="skip the dry-run apply step")
    s.set_defaults(fn=cmd_check)

    s = sub.add_parser("run", help="search, score and apply")
    s.add_argument("platforms", nargs="*")
    s.add_argument("--submit", action="store_true", help="really submit (overrides automation.submit: false)")
    s.add_argument("--yes", action="store_true", help="don't ask for confirmation on a live run")
    s.add_argument("--search-only", action="store_true")
    s.add_argument("--apply-only", action="store_true", help="skip searching; work the existing backlog")
    s.add_argument("--force-hours", action="store_true", help="ignore automation.active_hours")
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("status")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("review")
    s.add_argument("--limit", type=int, default=50)
    s.set_defaults(fn=cmd_review)
    s = sub.add_parser("questions")
    s.set_defaults(fn=cmd_questions)
    s = sub.add_parser("retry")
    s.add_argument("status", choices=["manual", "failed", "ready"])
    s.set_defaults(fn=cmd_retry)
    s = sub.add_parser("rescore", help="re-run the matcher on stored jobs after config changes")
    s.set_defaults(fn=cmd_rescore)
    s = sub.add_parser("ask")
    s.add_argument("question")
    s.add_argument("options", nargs="*")
    s.add_argument("--no-llm", action="store_true")
    s.set_defaults(fn=cmd_ask)
    s = sub.add_parser("report", help="why jobs were not applied to (data/reports/)")
    s.add_argument("day", nargs="?", default="", help="YYYY-MM-DD (default today)")
    s.set_defaults(fn=cmd_report)
    s = sub.add_parser("export")
    s.set_defaults(fn=cmd_export)

    args = ap.parse_args(argv)
    _setup_logging(args.verbose)
    if args.headless:
        from app.config import BROWSER
        BROWSER["headless"] = True
    unedited = (CANDIDATE.get("name") == "Your Name" or CANDIDATE.get("email") == "you@example.com"
                or "REPLACE THIS" in str(CANDIDATE.get("cover_note")))
    if unedited and args.cmd in ("run", "check"):
        raise SystemExit("config/profile.yaml still has example values (name, email or cover_note). Edit it first.")
    missing = [k for k in ("current_ctc_lpa", "expected_ctc_lpa", "notice_period_days") if CANDIDATE.get(k) is None]
    if missing and args.cmd in ("run", "check"):
        logging.getLogger("run").warning("profile.yaml candidate.%s not set - those questions go to manual review",
                                         ", ".join(missing))
    args.fn(args)


if __name__ == "__main__":
    main()
