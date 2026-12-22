"""Offline tests: answers engine, matcher, parsers. No browser / network needed.

    cd automation && ../.venv/bin/python -m pytest -q tests
"""
from datetime import date

import pytest

from app import answers
from app.config import ANSWERS, CANDIDATE, MATCHING
from app.matcher import score_job
from app.models import Job
from app.textutil import parse_salary_lpa, parse_exp_range, infer_exp_from_text


def ask(q, options=None):
    a = answers.answer(q, kind="choice" if options else "text", options=options, use_llm=False)
    return a.value if a else None


# ---------------------------------------------------------------- parsers

@pytest.mark.parametrize("text,expected", [
    ("12-18 Lacs PA", (12, 18)),
    ("₹2L - ₹20L / yr", (2, 20)),
    ("18,00,000 - 24,00,000 P.A.", (18, 24)),
    ("Not disclosed", (None, None)),
    ("0 - 0", (None, None)),
    ("0-3 Lacs PA", (0, 3)),
    ("$120k - $150k", (None, None)),
    ("₹1,20,000 - ₹1,80,000 a month", (14.4, 21.6)),
    ("15 LPA", (15, 15)),
])
def test_salary(text, expected):
    lo, hi = parse_salary_lpa(text)
    assert (lo and round(lo, 1), hi and round(hi, 1)) == expected


def test_exp():
    assert parse_exp_range("2-5 Yrs") == (2, 5)
    assert parse_exp_range("3+ years") == (3, None)
    assert infer_exp_from_text("We need 3-5 years of hands-on DevOps experience with AWS") == (3, 5)
    assert infer_exp_from_text("Minimum 6+ years of experience in cloud") == (6, None)
    assert infer_exp_from_text("Founded 12 years ago") == (None, None)


# ---------------------------------------------------------------- answers

def test_skill_years():
    # expectations follow config/answers.yaml, so editing your years doesn't break the test
    years = {k.lower(): v for k, v in ANSWERS["skill_years"].items()}
    fmt = lambda v: str(int(v)) if float(v).is_integer() else str(v)
    yn = lambda v: "Yes" if float(v) > 0 else "No"
    assert ask("How many years of work experience do you have with Kubernetes?") == fmt(years["kubernetes"])
    assert ask("How many years of experience do you have in Terraform?") == fmt(years["terraform"])
    assert ask("How many years of experience do you have with Golang?") == "0"   # honest unknown
    assert ask("Do you have experience with Azure DevOps?", ["Yes", "No"]) == yn(years["azure devops"])
    assert ask("Do you have experience with GCP?", ["Yes", "No"]) == yn(years["gcp"])
    # "as a <role>": answered only when the role names a known skill, never the 0 default
    assert ask("How many years of experience do you currently have as an Azure Infra Engineer?") == fmt(years["azure"])
    assert ask("How many years of experience do you have as a Senior Engineer?") is None
    # "years of X experience" / "experience X" without a preposition: known skills only
    assert ask("How many years of DevOps experience do you have?") == fmt(years["devops"])
    assert ask("How many years of relevant experience do you have?") == "2"      # total, not a skill
    assert ask("Do you have experience SRE Automation & Observability?", ["Yes", "No"]) == yn(years["sre"])


def test_total_experience_and_ranges():
    assert ask("Total years of experience") == "2"
    assert ask("How many years of experience do you have?",
               ["0-1 years", "1-3 years", "3-5 years", "5+ years"]) == "1-3 years"


def test_eligibility():
    assert ask("Are you legally authorized to work in India?", ["Yes", "No"]) == "Yes"
    assert ask("Will you now or in the future require visa sponsorship?", ["Yes", "No"]) == "No"
    assert ask("Do you have a Bachelor's degree?", ["Yes", "No"]) == "Yes"
    assert ask("Do you have a Master's degree?", ["Yes", "No"]) == "No"


def test_blank_profile_fields_are_never_guessed(monkeypatch):
    monkeypatch.setitem(CANDIDATE, "expected_ctc_lpa", None)
    monkeypatch.setitem(CANDIDATE, "notice_period_days", None)
    assert ask("What is your expected CTC (in lakhs)?") is None
    assert ask("What is your notice period?") is None
    assert ask("What is your date of birth?") is None


def test_ctc_and_notice_conversions(monkeypatch):
    monkeypatch.setitem(CANDIDATE, "expected_ctc_lpa", 18)
    monkeypatch.setitem(CANDIDATE, "current_ctc_lpa", 9.5)
    monkeypatch.setitem(CANDIDATE, "notice_period_days", 60)
    assert ask("Expected CTC (in Lakhs)") == "18"
    assert ask("What is your current CTC in INR per annum?") == "950000"
    assert ask("Notice period (in days)") == "60"
    assert ask("Notice period in months") == "2"
    assert ask("What is your notice period?", ["Immediate", "15 days", "1 month", "2 months", "3 months"]) == "2 months"
    assert ask("Are you an immediate joiner?", ["Yes", "No"]) == "No"


def test_consent_and_contact():
    assert ask("I agree to the terms and conditions", ["Yes", "No"]) == "Yes"
    assert ask("Mobile phone number") == CANDIDATE["phone_national"]
    assert ask("LinkedIn Profile") == CANDIDATE["linkedin"]
    assert ask("What is your current location?") == CANDIDATE["city"]
    assert ask("Are you eligible and available to work remotely for a US-based company "
               "from your current location?") != CANDIDATE["city"]


def test_cover_note():
    assert ask("Write a note to the hiring manager").startswith("Hi, I'm a Cloud & DevOps engineer")


# ---------------------------------------------------------------- matcher

def _job(**kw):
    base = dict(platform="t", external_id="1", url="u", title="DevOps Engineer", company="Acme",
                location="Hyderabad", description="Azure, Kubernetes, Docker, Jenkins, Terraform, Python, Linux, CI/CD")
    base.update(kw)
    return Job(**base)


def test_matcher_good_job():
    m = score_job(_job(exp_min=1, exp_max=4))
    assert not m.skipped and m.score >= 80, m


def test_matcher_skips():
    assert score_job(_job(title="Lead DevOps Engineer")).skip_reason
    assert score_job(_job(title="Sales Executive")).skip_reason
    assert score_job(_job(exp_min=6)).skip_reason
    assert score_job(_job(salary_max_lpa=12)).skip_reason
    assert score_job(_job(location="Gurgaon")).skip_reason
    assert not score_job(_job(location="Gurgaon", remote=True)).skipped
    assert score_job(_job(platform="wellfound", location="Dubai", remote=True)).skip_reason
    assert score_job(_job(platform="wellfound", location="", remote=True)).skip_reason
    assert not score_job(_job(platform="naukri", location="", remote=True)).skipped
    assert not score_job(_job(platform="wellfound", location="Bhubaneswar", remote=True)).skipped


def test_company_blocklist(monkeypatch):
    monkeypatch.setitem(MATCHING, "company_exclude", ["axnode"])
    assert "blocklisted" in score_job(_job(company="Axnode Immigration")).skip_reason
    assert not score_job(_job(company="Acme")).skipped


def test_company_cap_counts(tmp_path, monkeypatch):
    from datetime import timedelta
    from app import db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "jobs.db")
    conn = db.connect()
    for i, title in enumerate(["Azure DevOps", "AWS DevOps", "SRE", "GCP DevOps"]):
        db.upsert_job(conn, _job(external_id=str(i), title=title, company="Infosys Limited"))
    keys = [r["key"] for r in conn.execute("SELECT key FROM jobs ORDER BY external_id")]
    dkey = conn.execute("SELECT dedup_key FROM jobs WHERE key = ?", (keys[3],)).fetchone()[0]
    db.set_status(conn, keys[0], "applied")
    db.set_status(conn, keys[1], "ready")
    assert db.company_count(conn, keys[3], dkey, 30) == 2
    old = (date.today() - timedelta(days=40)).isoformat()
    conn.execute("UPDATE jobs SET status_at = ? WHERE key = ?", (old, keys[0]))
    assert db.company_count(conn, keys[3], dkey, 30) == 1      # outside the window


def test_foundit_repost_handed_to_linkedin(tmp_path, monkeypatch):
    from app import db, pipeline
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "jobs.db")
    conn = db.connect()
    db.upsert_job(conn, _job(platform="foundit", external_id="69488480"))
    db.save_score(conn, "foundit:69488480", 90, ["devops"], "sre")
    row = db.get(conn, "foundit:69488480")
    assert not pipeline.hand_off_linkedin(conn, row, "external apply https://acme.wd5.myworkdayjobs.com/x")
    assert pipeline.hand_off_linkedin(conn, row, "external apply https://www.linkedin.com/jobs/view/4478094445/")
    li = db.get(conn, "linkedin:4478094445")
    assert (li["status"], li["score"], li["resume_variant"], li["easy_apply"]) == ("matched", 90, "sre", None)
    assert li["url"] == "https://www.linkedin.com/jobs/view/4478094445/"
    assert db.get(conn, "foundit:69488480")["notes"] == "handed to linkedin:4478094445"
    # a LinkedIn row we already have keeps its own status
    db.set_status(conn, "linkedin:4478094445", "applied")
    assert pipeline.hand_off_linkedin(conn, row, "https://www.linkedin.com/jobs/view/4478094445/")
    assert db.get(conn, "linkedin:4478094445")["status"] == "applied"


def test_variant_choice():
    assert score_job(_job(title="Site Reliability Engineer")).variant == "sre"
    assert score_job(_job(title="Cloud DevOps Engineer")).variant == "cloud_devops"


def test_multi_skill_questions():
    # "X, Y and Z" = all must be held (unknown short items count as 0 years); "X or Y" = any
    years = {k.lower(): float(v) for k, v in ANSWERS["skill_years"].items()}
    yn = lambda v: "Yes" if v > 0 else "No"
    assert ask("Do you have experience with Jenkins and Golang?", ["Yes", "No"]) == "No"
    assert ask("Do you have experience with AWS or Golang?", ["Yes", "No"]) == yn(years["aws"])
    q = ('"Do you have hands-on experience with Jenkins, Docker/Kubernetes, AWS/Azure, and Python '
         'scripting in a production DevOps environment?')
    assert ask(q, ["Yes", "No"]) == yn(min(years["jenkins"], max(years["docker"], years["kubernetes"]),
                                            max(years["aws"], years["azure"]), years["python"]))
