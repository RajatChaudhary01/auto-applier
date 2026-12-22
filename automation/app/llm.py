"""Optional Ollama fallback for screening questions config/answers.yaml can't answer.

Only ever called for a handful of questions per run, so the slow CPU-only
Ollama box is fine. If Ollama or the model is unavailable, everything still
works - those questions just go to manual review.

Two lessons carried over from v1 testing on the same box: always cap
`num_ctx` (models default to 32K-262K context and the KV-cache allocation can
crash the server), and keep "thinking" off for structured JSON answers.
"""
import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Optional

import requests

from app.config import LLM, OLLAMA_HOST, CANDIDATE, ANSWERS, PROFILE, RESUMES_DIR
from app.resume_utils import read_resume_text

logger = logging.getLogger("llm")


@lru_cache(maxsize=1)
def available() -> bool:
    if not LLM.get("enabled"):
        return False
    try:
        tags = requests.get(f"{OLLAMA_HOST}/api/tags", timeout=5).json()
        names = {m["name"] for m in tags.get("models", [])}
        ok = LLM["model"] in names
        if not ok:
            logger.warning("LLM model %s not on %s (has: %s) - LLM answers disabled",
                           LLM["model"], OLLAMA_HOST, ", ".join(sorted(names)) or "none")
        return ok
    except requests.RequestException as e:
        logger.warning("Ollama unreachable at %s (%s) - LLM answers disabled", OLLAMA_HOST, e)
        return False


@lru_cache(maxsize=1)
def _facts() -> str:
    cand = {k: v for k, v in CANDIDATE.items() if v is not None}
    default = PROFILE["resumes"].get("default", "cloud_devops")
    resume = read_resume_text(RESUMES_DIR / Path(PROFILE["resumes"][default]["file"]).name)
    return (f"CANDIDATE PROFILE (JSON): {json.dumps(cand)}\n"
            f"YEARS OF EXPERIENCE PER SKILL: {json.dumps(ANSWERS.get('skill_years', {}))}\n\n"
            f"RESUME:\n{resume}")


def answer_question(question: str, options: Optional[list] = None, max_chars: int = 400) -> Optional[str]:
    """Returns an answer grounded in the candidate's facts, or None if the model
    isn't sure / the facts don't cover it."""
    if not available():
        return None
    system = (
        "You fill in job application screening questions on behalf of a candidate. "
        "Answer ONLY from the candidate facts provided. Never invent employers, skills, numbers, "
        "certifications, dates or personal details. If the facts do not clearly answer the question, "
        'set "confident" to false. Reply ONLY with JSON: {"answer": "...", "confident": true|false}'
    )
    prompt = f"{_facts()}\n\nQUESTION: {question}\n"
    if options:
        prompt += f"Choose exactly one of these options (copy it verbatim): {json.dumps(options)}\n"
    else:
        prompt += f"Answer in at most {max_chars} characters, first person, plain text.\n"
    try:
        resp = requests.post(f"{OLLAMA_HOST}/api/chat", json={
            "model": LLM["model"],
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "format": "json", "stream": False, "think": False,
            "options": {"temperature": 0.1, "num_ctx": 4096},
        }, timeout=LLM.get("timeout_seconds", 180))
        resp.raise_for_status()
        out = json.loads(resp.json()["message"]["content"])
    except (requests.RequestException, json.JSONDecodeError, KeyError) as e:
        logger.warning("LLM answer failed for %r: %s", question, e)
        return None
    if not out.get("confident") or not str(out.get("answer", "")).strip():
        return None
    answer = str(out["answer"]).strip()
    if options and answer not in options:
        return None
    return answer[:max_chars]
