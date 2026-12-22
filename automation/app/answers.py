"""Screening-question answer engine (rules in config/answers.yaml, LLM optional).

    answer("How many years of experience do you have with Kubernetes?", kind="number")
      -> Answer(value="2", source="skill_years")

Never guesses: if a rule's profile field is null (e.g. expected CTC not filled
in yet) or nothing matches, it returns None and the caller routes the job to
manual review.
"""
import re
from dataclasses import dataclass
from typing import Optional

from app.config import ANSWERS, CANDIDATE
from app import llm

YES = {"yes", "y", "true", "1"}
NO = {"no", "n", "false", "0"}


@dataclass
class Answer:
    value: str
    source: str     # "skill_years" | "rule" | "llm"


def normalize(q: str) -> str:
    q = (q or "").replace("\n", " ").replace("*", " ")
    q = re.sub(r"\b(required|optional|mandatory)\b", " ", q, flags=re.I)
    return re.sub(r"\s+", " ", q).strip().lower()


# ---------------------------------------------------------------- skills

_SKILL_YEARS_RE = [
    r"(?:years?|yrs?)\b.*?\b(?:experience|exp|worked|working|hands[- ]on)\b.*?\b(?:with|in|on|using|of)\b\s+(?P<skill>.+)",
    r"experience\b.*?\b(?:with|in|on|using)\b\s+(?P<skill>.+?)\s*\(?(?:in )?(?:years?|yrs?)\)?\??$",
    r"^(?P<skill>.+?)\s+experience\s*\(?(?:in )?(?:years?|yrs?)\)?\??$",
]
# Looser phrasings, answered only when they name a known skill (never the unknown-skill default):
#   "years of experience as an Azure Infra Engineer", "how many years of DevOps experience"
_LOOSE_YEARS_RE = [
    r"(?:years?|yrs?)\b.*?\b(?:experience|exp|worked|working)\b.*?\bas (?:an? )?(?P<skill>.+)",
    r"(?:years?|yrs?) of (?P<skill>.+?) (?:experience|exp)\b",
]
#   "do you have experience SRE Automation & Observability", "...experience implementing IaC using Terraform"
_LOOSE_YESNO_RE = (r"(?:do|have) you (?:have )?(?:any )?(?:hands[- ]on |prior |working |practical )?experience\b"
                   r"(?:.*?\b(?:with|in|on|using|implementing|managing))?\s+(?P<skill>.+)")
_SKILL_YESNO_RE = [
    r"(?:do|have) you (?:have )?(?:any )?(?:hands[- ]on |prior |working |practical )?(?:experience|exposure|worked) (?:with|in|on|using) (?P<skill>.+)",
    r"are you (?:familiar|proficient|comfortable|experienced) (?:with|in) (?P<skill>.+)",
]
_GENERIC_SKILL_WORDS = {"", "this", "this role", "this field", "total", "it", "the industry", "relevant field",
                        "a similar role", "similar role", "professional", "work"}


def _skill_lookup(phrase: str, known_only: bool = False) -> Optional[float]:
    """Years for the skill named in `phrase`. Uses the longest skill key found in
    it; None if the phrase isn't really a skill (e.g. 'this role')."""
    phrase = re.sub(r"[?.:]+$", "", phrase).strip()
    phrase = re.sub(r"^(the|a|an)\s+", "", phrase)
    if phrase in _GENERIC_SKILL_WORDS or len(phrase) > 200:
        return None
    table = {k.lower(): float(v) for k, v in (ANSWERS.get("skill_years") or {}).items()}
    hits = [k for k in table if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", phrase)]
    hits = [k for k in hits if not any(k != o and k in o for o in hits)]   # "azure" inside "azure devops"
    if hits and re.search(r",|\band\b|&", phrase) and not re.search(r"\bor\b", phrase):
        # "Jenkins, Docker/Kubernetes, AWS/Azure and Python": every listed group must be held.
        # Within a group "Docker/Kubernetes" one is enough, so take max per "/" group, min overall.
        groups = [g for g in re.split(r",|\band\b|&", phrase) if g.strip()]
        unknown = float(ANSWERS.get("unknown_skill_years", 0))
        per = []
        for g in groups:
            ys = [table[k] for k in hits if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", g)]
            if ys:
                per.append(max(ys))
            elif 0 < len(g.split()) <= 2:        # a short item we don't know, e.g. "Golang"
                per.append(unknown)
        return min(per) if per else None
    if len(phrase) > 80 and not hits:
        return None
    if hits:
        # several skills named ("AWS or Azure") -> report the best one honestly held
        return max(table[k] for k in hits)
    if known_only:
        return None
    return float(ANSWERS.get("unknown_skill_years", 0))


def _skill_answer(q: str) -> Optional[tuple]:
    for pat in _SKILL_YEARS_RE:
        m = re.search(pat, q)
        if m:
            years = _skill_lookup(m.group("skill"))
            if years is not None:
                return "years", years
    for pat in _LOOSE_YEARS_RE:
        m = re.search(pat, q)
        if m:
            years = _skill_lookup(m.group("skill"), known_only=True)
            if years is not None:
                return "years", years
    for pat in _SKILL_YESNO_RE:
        m = re.search(pat, q)
        if m:
            years = _skill_lookup(m.group("skill"))
            if years is not None:
                return "yesno", years > 0
    m = re.search(_LOOSE_YESNO_RE, q)
    if m:
        years = _skill_lookup(m.group("skill"), known_only=True)
        if years is not None:
            return "yesno", years > 0
    return None


# ---------------------------------------------------------------- rules

_MISSING = object()


def _render(template) -> object:
    """'{candidate.expected_ctc_lpa}' -> the profile value (or _MISSING if null)."""
    if template is None:
        return _MISSING
    if not isinstance(template, str):
        return template
    m = re.fullmatch(r"\{candidate\.(\w+)\}", template.strip())
    if m:
        v = CANDIDATE.get(m.group(1))
        return _MISSING if v is None else v
    return template


def _fmt_num(v: float) -> str:
    return f"{v:g}"


def _convert(value, kind: str, q: str) -> str:
    if kind == "lpa":
        lpa = float(value)
        if re.search(r"lakh|lac|lpa|\bl\b", q):
            return _fmt_num(lpa)
        if re.search(r"\binr\b|rupees|per annum|annual|\brs\b|₹", q):
            return str(int(round(lpa * 1e5)))
        return _fmt_num(lpa)
    if kind == "days":
        days = int(value)
        if "month" in q:
            return _fmt_num(round(days / 30, 1))
        if "week" in q:
            return _fmt_num(round(days / 7, 1))
        return str(days)
    if kind == "immediate":
        return "Yes" if int(value) <= 15 else "No"
    if kind == "yesno":
        return "Yes" if value in (True, "yes", "Yes", "true") else "No"
    if isinstance(value, float):
        return _fmt_num(value)
    return str(value)


def _rule_answer(q: str):
    """Returns (value, kind) / (_MISSING, None) if a rule matched but is
    deliberately blank / None if no rule matched."""
    for rule in ANSWERS.get("rules") or []:
        if any(re.search(p, q) for p in rule["match"]):
            value = _render(rule.get("answer"))
            if value is _MISSING:
                return _MISSING, None
            return value, rule.get("kind", "text")
    return None


# ---------------------------------------------------------------- options

def _range_of(option: str):
    o = option.lower()
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", o)]
    if not nums:
        if re.search(r"\b(none|no experience|fresher|never)\b", o):
            return 0.0, 0.0
        return None
    if re.search(r"less than|under|below|<|upto|up to", o):
        return 0.0, nums[0]
    if re.search(r"more than|above|over|\+|>|or more", o):
        return nums[0], float("inf")
    if len(nums) >= 2:
        return nums[0], nums[1]
    return nums[0], nums[0]


def _days_of(option: str) -> Optional[float]:
    o = option.lower()
    if re.search(r"immediate|serving|0 days|already", o):
        return 0
    m = re.search(r"(\d+)\s*(day|week|month)", o)
    if not m:
        return None
    n = float(m.group(1))
    return n * {"day": 1, "week": 7, "month": 30}[m.group(2)]


def choose_option(value: str, options: list, kind: str = "text") -> Optional[str]:
    opts = [o for o in options if o and o.strip() and not re.match(r"^(select|choose|--)", o.strip(), re.I)]
    if not opts:
        return None
    v = str(value).strip().lower()
    for o in opts:
        if o.strip().lower() == v:
            return o
    if v in YES or v in NO:
        want = YES if v in YES else NO
        for o in opts:
            first = re.split(r"[\s,.(]", o.strip().lower())[0]
            if first in want:
                return o
        return None
    if kind == "days":
        try:
            days = float(value)
        except ValueError:
            return None
        scored = [(abs(d - days), o) for o in opts if (d := _days_of(o)) is not None]
        return min(scored)[1] if scored else None
    try:
        num = float(v)
    except ValueError:
        num = None
    if num is not None:
        for o in opts:
            r = _range_of(o)
            if r and r[0] <= num <= r[1]:
                return o
        scored = [(min(abs(num - r[0]), abs(num - r[1])), o) for o in opts if (r := _range_of(o))]
        return min(scored)[1] if scored else None
    for o in opts:
        if v in o.lower() or o.lower() in v:
            return o
    return None


# ---------------------------------------------------------------- entry point

def answer(question: str, kind: str = "text", options: Optional[list] = None,
           use_llm: bool = True) -> Optional[Answer]:
    """kind: 'text' | 'number' | 'choice' (pass options) | 'checkbox'."""
    q = normalize(question)
    if not q:
        return None

    raw, raw_kind, source = None, "text", None
    skill = _skill_answer(q)
    if skill:
        raw_kind, val = skill
        raw = ("Yes" if val else "No") if raw_kind == "yesno" else _fmt_num(val)
        raw_kind = "text"
        source = "skill_years"
    else:
        rule = _rule_answer(q)
        if rule is not None:
            value, rkind = rule
            if value is _MISSING:
                return None          # deliberately blank -> manual review, never the LLM
            raw_kind = rkind
            raw = value if rkind == "days" and options else _convert(value, rkind, q)
            source = "rule"

    if raw is not None:
        if options:
            picked = choose_option(str(raw), options, kind=raw_kind)
            return Answer(picked, source) if picked else None
        if kind == "number":
            m = re.search(r"\d+(?:\.\d+)?", str(raw))
            return Answer(m.group(0), source) if m else None
        return Answer(str(raw), source)

    if use_llm and kind in ("text", "choice"):
        got = llm.answer_question(question, options=options)
        if got:
            return Answer(got, "llm")
    return None
