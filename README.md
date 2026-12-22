# Auto Applier: Cloud/DevOps/SRE job applications across 8 portals

Searches, scores and applies to Cloud / DevOps / SRE / Platform roles (Hyderabad,
Bangalore, Pune, Remote; 15+ LPA) on **Naukri, LinkedIn (Easy Apply), Instahyre,
Hirist, Foundit, Cutshort, Indeed and Wellfound**, from one local command.

## Before your first run

- Edit `config/profile.yaml`: your details, CTC, notice period, cover note, cities, job titles.
- Edit `config/answers.yaml`: set `skill_years` to your real experience (all start at 0),
  replace `yourcompany`, and check the yes/no rules (location, relocation, shifts).
- Put your resumes at `resumes/cloud_devops.docx` and `resumes/sre.docx`.
- Leave `automation.submit: false` until you have reviewed a dry run.

## How it works

```
./aa run
  for each enabled platform (its own persistent Chrome profile, already logged in):
    1. search   every query x location  -> new jobs into data/jobs.db
    2. score    rule-based matcher (title, skills, experience, salary, location)
                promising jobs get their full JD fetched and re-scored
    3. apply    best-first, up to the platform/total daily caps
                screening questions answered from config/answers.yaml
                dry run (default): fill everything, stop before Submit -> "ready"
                live: submit -> "applied"
  summary -> terminal + Telegram
```

- **No passwords stored.** `./aa login <platform>` opens Chrome and you log in by hand
  (OTP/CAPTCHA included). The profile in `data/browser/<platform>/` keeps the session.
- **No LLM needed.** Matching is rule-based (`automation/app/matcher.py`). An Ollama
  model can optionally answer free-text questions (`config/profile.yaml: llm`), off by
  default.
- **Never guesses.** A required question with no rule (or whose profile value is
  blank) sends the job to manual review instead of submitting. `./aa questions`
  lists those so you can add rules.
- **One application per opening.** The same company + title seen on several portals is
  applied to only once.
- **Safe resumes.** Uploads a PDF of the matching resume variant, and refuses any
  resume that still contains placeholders like `[ADD %]`.

## Setup (once)

```bash
cd auto_applier
python3 -m venv .venv && .venv/bin/pip install -r automation/requirements.txt
.venv/bin/playwright install chromium        # only needed for the tests; runs use Google Chrome
cp .env.example .env                          # Telegram token/chat id (optional)
```

1. **Fill in `config/profile.yaml` → `candidate`:** `current_ctc_lpa`,
   `expected_ctc_lpa`, `notice_period_days`. Until then, every CTC/notice question
   goes to manual review.
2. Check `config/answers.yaml → skill_years`. Those are the years you'll claim per
   skill, so keep them honest.
3. Log in to each platform once (a Chrome window opens for each):
   ```bash
   ./aa login naukri linkedin instahyre hirist foundit cutshort indeed wellfound
   ```
4. Verify each platform against the live site (never submits):
   ```bash
   ./aa check            # or: ./aa check naukri
   ```
   Anything unexpected saves a screenshot + HTML in `data/debug/`.

## Daily use

```bash
./aa run                 # dry run (automation.submit: false)
./aa review              # ready / needs-you / company-site lists with links
./aa questions           # unanswered screening questions -> add rules to answers.yaml
./aa retry manual        # re-queue manual jobs after adding answers
./aa run --submit        # live run (or set automation.submit: true)
./aa status | ./aa export | ./aa rescore | ./aa ask "Notice period?"
```

Recommended rollout: dry-run for a day or two, read `./aa review`, fix answers,
then go live with the default caps (40/day total; LinkedIn 8, Wellfound 5).

### Scheduling (optional)

The browser runs headful by default (less bot-flagging), so schedule it for when
you're logged into the desktop. Example crontab (`crontab -e`), weekdays 10:30:

```
30 10 * * 1-5  DISPLAY=:0 /path/to/auto_applier/aa run --yes >> /path/to/auto_applier/data/logs/cron.log 2>&1
```

## Network requirement

All of these portals must be reachable directly. Some networks (corporate
FortiGate/FortiClient web filtering) block the "Job Search" category: you'll see
`ERR_CERT_AUTHORITY_INVALID` or a "Web Filter Violation" page. Run from a personal
network. If the machine reaches the internet *through* a work laptop's hotspot,
that laptop's filter still applies.

## Platform notes

| Platform  | Search source | Apply flow | Notes |
|-----------|---------------|------------|-------|
| Naukri    | page's `/jobapi/v3/search` JSON | Apply click submits; chatbot screening questions answered turn by turn | most India volume |
| LinkedIn  | results page DOM | Easy Apply modal, multi-step; dry run discards the draft | most bot-hostile; uses the resume already on LinkedIn |
| Instahyre | `/api/v1/` JSON (matched opportunities + search) | Apply / Interested | keep your Instahyre profile current |
| Hirist    | public JSON API | Apply click | search works without login |
| Foundit   | middleware search JSON | Apply click | |
| Cutshort  | `__NEXT_DATA__` on listing pages | Apply click | listings keyed by skill slug |
| Indeed    | embedded job-card JSON | Indeed Apply (smartapply), multi-step | "Easily apply" jobs only; Cloudflare |
| Wellfound | Apollo cache in `__NEXT_DATA__` | Apply modal + note (`candidate.cover_note`) | many US-only roles get filtered |

On Naukri, Hirist, Foundit, Instahyre and Cutshort the first Apply click *is* the
application, so a dry run there can only confirm the Apply button exists. Their
follow-up questions appear on the first live run.

## Known risk: Terms of Service

LinkedIn and Indeed prohibit automated use and can restrict accounts. Mitigations:
real logged-in sessions in a normal Chrome profile, headful browser, randomized
delays, low per-platform caps, active-hours window, never submitting a form with
unanswered questions. Residual account risk remains, especially on LinkedIn.

## Layout

```
aa                         CLI wrapper (./aa --help)
config/profile.yaml        you, targets, matching rules, caps, platforms
config/answers.yaml        screening-question answers + per-skill years
resumes/                   Cloud/DevOps + SRE resume variants (.docx)
automation/app/
  run.py                   CLI          pipeline.py   daily run
  matcher.py               scoring      answers.py    question engine
  forms.py                 generic form filler        browser.py  Chrome profiles
  db.py                    SQLite store resume_files.py  PDF + placeholder guard
  platforms/               one class per portal (base.py = shared apply loops)
automation/tests/          offline tests: cd automation && ../.venv/bin/python -m pytest -q tests
data/                      jobs.db, browser profiles, debug dumps, logs (gitignored)
```
