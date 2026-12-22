"""Naukri.com.

Search: reads the JSON the results page itself loads (/jobapi/v3/search), with
a DOM fallback. JD: /jobapi/v4/job/<id> JSON, DOM fallback.
Apply: "Apply" click submits immediately; Naukri may then open a chatbot
drawer with screening questions, which _chatbot() answers from
config/answers.yaml (radio / chip / free-text turns).

Extra source: extra_search() harvests the "Neo: Job Agent" suggestions (see there).

STATUS: search + JD verified live 2026-10-14 (works logged out too); apply not yet.
Failures save screenshots + HTML into data/debug/.
"""
import re
from urllib.parse import quote

from app import answers
from app.models import Job, ApplyResult, APPLIED, READY, MANUAL, EXTERNAL, ALREADY
from app.platforms.base import Platform
from app.textutil import html_to_text, parse_exp_range, parse_salary_lpa

BASE = "https://www.naukri.com"
SUCCESS = (r"(you have successfully applied|successfully applied|application (sent|submitted)|^\s*applied\s*$|"
           r"thank you for your responses)")
SKIP = re.compile(r"^\s*skip( this question)?\s*$", re.I)
CHATBOT = '[class*="chatbot_Drawer"], [class*="chatbot_drawer"], [class*="chatbot-container"]'
NEO_URL = f"{BASE}/job-apply-agent?navBarVisibility=false"


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


class Naukri(Platform):
    name = "naukri"
    home_url = BASE
    login_url = f"{BASE}/nlogin/login"

    def is_logged_in(self) -> bool:
        self.goto(f"{BASE}/mnjuser/homepage", wait_ms=4000)
        return "nlogin" not in self.page.url and "login" not in self.page.url.split("?")[0][-12:]

    # ---------------------------------------------------------------- search
    def search(self, query: str, location: str, limit: int) -> list:
        from app.config import CANDIDATE
        years = int(CANDIDATE["experience_years"])
        q, loc = _slug(query), location.lower()
        jobs, seen = [], set()
        for page_no in range(1, 4):
            suffix = "" if page_no == 1 else f"-{page_no}"
            if loc == "remote":
                url = f"{BASE}/{q}-jobs{suffix}?k={quote(query)}&experience={years}&jobAge=7&wfhType=2"
            else:
                url = f"{BASE}/{q}-jobs-in-{_slug(loc)}{suffix}?k={quote(query)}&l={quote(loc)}&experience={years}&jobAge=7"
            bodies = self.goto_capture(url, lambda u: "/jobapi/v3/search" in u, wait_ms=9000)
            details = [d for b in bodies for d in (b.get("jobDetails") or [])]
            batch = [self._from_api(d) for d in details] if details else self._from_dom()
            if not batch:
                if page_no == 1:
                    self.snap("search_empty")
                break
            for j in batch:
                if j.external_id not in seen:
                    seen.add(j.external_id)
                    jobs.append(j)
            if len(jobs) >= limit or len(batch) < 15:
                break
        return jobs[:limit]

    # ---------------------------------------------------------------- Neo job agent
    def extra_search(self) -> list:
        """Jobs from Naukri's "Neo: Job Agent" (the orb in the top bar, free tier).

        The page is a guided chat: it first asks to confirm the profile preferences
        ("These are correct!"), then POSTs agent-msg and polls agent-response until it
        returns a jobList in the same shape as /jobapi/v3/search. We only harvest that
        list: every job is scored by our rules and applied one by one through apply(),
        never via Neo's "Apply to all" (it suggests L1 support / service desk roles too).
        Clicking "These are correct!" re-confirms the preferences already on the profile
        and changes nothing. Verified live 2026-11-04 (14 jobs)."""
        from app.config import platform_settings
        if not platform_settings(self.name).get("neo_agent", True):
            return []
        lists = []

        def on_response(resp):
            if "/agent-response" not in resp.url:
                return
            try:
                data = ((resp.json() or {}).get("data") or {}).get("data") or {}
            except Exception:
                return
            if data.get("jobList"):
                lists.append(data["jobList"])

        self.page.on("response", on_response)
        try:
            self.goto(NEO_URL, wait_ms=6000)
            if not lists:
                btn = self.button(r"these are correct", timeout_ms=6000)
                if btn is None:
                    loc = self.page.get_by_text(re.compile(r"these are correct", re.I)).first
                    btn = loc if loc.count() and loc.is_visible() else None
                if btn is not None:
                    btn.click()
            for _ in range(60):             # the agent answers INPROGRESS for a few seconds first
                if lists:
                    break
                self.page.wait_for_timeout(500)
        finally:
            self.page.remove_listener("response", on_response)
        if not lists:
            self.snap("neo_no_jobs")
            self.log.warning("neo agent: no job list (page changed, or preferences step not found)")
            return []
        jobs = []
        for d in lists[-1]:
            if d.get("isApplied") or d.get("applied") is True:
                continue
            job = self._from_api(d)
            job.extra["source"] = "neo_agent"
            jobs.append(job)
        self.log.info("neo agent: %d jobs (%d already applied)", len(jobs), len(lists[-1]) - len(jobs))
        return jobs

    def _from_api(self, d: dict) -> Job:
        ph = {p.get("type"): p.get("label", "") for p in d.get("placeholders") or []}
        exp_min, exp_max = parse_exp_range(ph.get("experience", ""))
        smin, smax = parse_salary_lpa(ph.get("salary", ""))
        url = d.get("jdURL") or ""
        if url.startswith("/"):
            url = BASE + url
        loc = ph.get("location", "")
        return Job(
            platform=self.name, external_id=str(d.get("jobId")), url=url, title=d.get("title", "").strip(),
            company=d.get("companyName", ""), location=loc, exp_min=exp_min, exp_max=exp_max,
            salary_min_lpa=smin, salary_max_lpa=smax, salary_text=ph.get("salary", ""),
            remote="remote" in loc.lower() or "work from home" in loc.lower(),
            skills=[s.strip() for s in (d.get("tagsAndSkills") or "").split(",") if s.strip()],
            description=html_to_text(d.get("jobDescription") or ""),
            posted=d.get("footerPlaceholderLabel", ""),
        )

    def _from_dom(self) -> list:
        cards = self.page.evaluate("""() => [...document.querySelectorAll('[data-job-id]')].map(c => {
            const q = s => c.querySelector(s);
            const t = q('a.title');
            return {id: c.getAttribute('data-job-id'), title: t?.innerText || '', url: t?.href || '',
                    company: q('a.comp-name')?.innerText || '', exp: q('.expwdth, .exp-wrap')?.innerText || '',
                    sal: q('.sal-wrap, .sal')?.innerText || '', loc: q('.locWdth, .loc-wrap')?.innerText || '',
                    skills: [...c.querySelectorAll('.tags-gt li, ul.tags li')].map(li => li.innerText),
                    desc: q('.job-desc, .job-description')?.innerText || ''};
        })""")
        out = []
        for c in cards:
            if not c["url"]:
                continue
            emin, emax = parse_exp_range(c["exp"])
            smin, smax = parse_salary_lpa(c["sal"])
            out.append(Job(platform=self.name, external_id=c["id"], url=c["url"], title=c["title"].strip(),
                           company=c["company"].strip(), location=c["loc"].strip(), exp_min=emin, exp_max=emax,
                           salary_min_lpa=smin, salary_max_lpa=smax, salary_text=c["sal"], skills=c["skills"],
                           description=c["desc"], remote="remote" in c["loc"].lower()))
        return out

    # ---------------------------------------------------------------- JD
    def fetch_description(self, job: Job) -> Job:
        bodies = self.goto_capture(job.url, lambda u: "/jobapi/v4/job/" in u, wait_ms=8000)
        jd = next((b.get("jobDetails") for b in bodies if b.get("jobDetails")), None)
        if jd:
            job.description = html_to_text(jd.get("description") or "") or job.description
            if jd.get("applyRedirectUrl") or jd.get("companyApplyUrl"):
                job.easy_apply = False
                job.extra["apply_url"] = jd.get("applyRedirectUrl") or jd.get("companyApplyUrl")
        else:
            el = self.page.locator('section[class*="job-desc"], [class*="dang-inner-html"]').first
            if el.count():
                job.description = el.inner_text().strip()
        if self.button(r"apply on company site"):
            job.easy_apply = False
        job.extra["jd_loaded_url"] = self.page.url
        return job

    # ---------------------------------------------------------------- apply
    def apply(self, job: Job, resume_path: str, submit: bool) -> ApplyResult:
        if job.easy_apply is False:
            return ApplyResult(EXTERNAL, f"applies on company site {job.extra.get('apply_url', '')}".strip())
        if self.page.url.split("?")[0] != job.url.split("?")[0]:
            self.goto(job.url, wait_ms=3500)
        if self.button(r"apply on company site"):
            return ApplyResult(EXTERNAL, "applies on company site")
        if self.text_visible(r"^\s*applied\s*$") and not self.button(r"^\s*apply\s*$"):
            return ApplyResult(ALREADY, "Naukri shows Applied")
        btn = self.button(r"^\s*(apply|i am interested)\s*$", timeout_ms=6000)
        if not btn:
            self.snap("no_apply_button")
            return ApplyResult(MANUAL, "no Apply button (job closed or selector drift)")
        if not submit:
            return ApplyResult(READY, "dry run: Apply button found (Naukri submits on click; chatbot questions "
                                      "can only be seen after)")
        btn.click()
        for _ in range(20):
            self.page.wait_for_timeout(500)
            if self.page.locator(CHATBOT).first.is_visible():
                return self._chatbot()
            if self.text_visible(SUCCESS) or "saveApply" in self.page.url or "myapply" in self.page.url:
                return ApplyResult(APPLIED)
        self.snap("after_apply")
        return ApplyResult(MANUAL, "clicked Apply, no confirmation or chatbot seen - check Naukri")

    def _chatbot(self) -> ApplyResult:
        """Answer Naukri's screening chatbot one turn at a time."""
        res = ApplyResult(MANUAL)
        drawer = self.page.locator(CHATBOT).first
        last_q = None
        for turn in range(20):
            self.page.wait_for_timeout(1500)
            if not drawer.is_visible() or self.text_visible(SUCCESS):
                res.status = APPLIED
                return res
            msgs = drawer.locator('[class*="botMsg"], li[class*="botItem"]')
            q = msgs.last.inner_text().strip() if msgs.count() else ""
            if not q or q == last_q:
                # bot hasn't moved on: give it a moment, then bail
                self.page.wait_for_timeout(2500)
                q2 = msgs.last.inner_text().strip() if msgs.count() else ""
                if q2 == last_q:
                    res.notes = f"chatbot stuck on: {q2[:200]}"
                    res.unanswered.append(q2)
                    self.snap("chatbot_stuck")
                    return res
                q = q2
            last_q = q

            if re.search(SUCCESS, q, re.I):         # closing bot message, e.g. "Thank you for your responses."
                res.status = APPLIED
                return res

            radios = drawer.locator('input[type="radio"]')
            chips = drawer.locator('[class~="chatbot_Chip"]')     # not "chipMsg"/"chatbot_Chips" containers
            labels, kind = [], "text"
            if radios.count():
                kind = "radio"
                labels = [self.page.evaluate("e => (e.labels && e.labels[0] ? e.labels[0].innerText : e.value)",
                                             radios.nth(i).element_handle()).strip() for i in range(radios.count())]
            elif chips.count() and chips.first.is_visible():
                kind = "chip"
                labels = [chips.nth(i).inner_text().strip() for i in range(chips.count())]
            # "Skip this question" is offered next to text boxes too: it's a fallback, not an answer option
            skip_i = next((i for i, o in enumerate(labels) if SKIP.match(o)), None)
            options = [o for i, o in enumerate(labels) if o and i != skip_i]
            if kind != "text" and not options:
                kind = "text"

            ans = answers.answer(q, kind="choice" if options else "text", options=options or None)
            if not ans and skip_i is not None:
                ans = answers.Answer(labels[skip_i], "skip")    # no honest rule: skip rather than guess
                kind = "radio" if radios.count() else "chip"
            if not ans:
                res.unanswered.append(q)
                res.notes = f"Naukri chatbot question not answered - finish it on naukri.com: {q[:200]}"
                self.snap("chatbot_unanswered")
                return res
            res.questions.append({"question": q, "answer": ans.value, "source": ans.source})

            if kind == "radio":
                i = labels.index(ans.value)
                rid = radios.nth(i).get_attribute("id")
                (drawer.locator(f'label[for="{rid}"]') if rid else radios.nth(i)).first.click(force=True)
            elif kind == "chip":
                chips.nth(labels.index(ans.value)).click()
            else:
                box = drawer.locator('[contenteditable="true"], textarea, input[type="text"]').last
                box.click()
                box.fill(ans.value) if box.evaluate("e => e.tagName") != "DIV" else self.page.keyboard.type(ans.value)
            self.page.wait_for_timeout(600)
            send = drawer.locator('[class*="sendMsg"], [class*="send"]:visible').first
            if send.count() and send.is_visible():
                send.click()
            elif self.button(r"^(save|submit|send|next)$", scope=drawer):
                self.button(r"^(save|submit|send|next)$", scope=drawer).click()
        res.notes = "chatbot: too many turns"
        return res
