import os
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
CONFIG_DIR = Path(os.environ.get("AUTO_APPLIER_CONFIG_DIR") or BASE_DIR / "config")
DATA_DIR = BASE_DIR / "data"
RESUMES_DIR = BASE_DIR / "resumes"

DB_PATH = DATA_DIR / "jobs.db"
BROWSER_DIR = DATA_DIR / "browser"       # one persistent Chrome profile per platform
DEBUG_DIR = DATA_DIR / "debug"           # screenshots + HTML dumps when something unexpected happens
OUTPUT_DIR = DATA_DIR / "output"
RESUME_PDF_DIR = DATA_DIR / "resumes_pdf"


def _load_yaml(name: str) -> dict:
    path = CONFIG_DIR / name
    if not path.exists():
        example = name.replace(".yaml", ".example.yaml")
        raise SystemExit(f"Missing {path}. Create it first:  cp config/{example} config/{name}")
    with open(path) as f:
        return yaml.safe_load(f) or {}


def _load_env(path: Path) -> None:
    """Minimal .env loader so secrets (Telegram token) stay out of the YAML."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_env(BASE_DIR / ".env")

PROFILE = _load_yaml("profile.yaml")
ANSWERS = _load_yaml("answers.yaml")

CANDIDATE = PROFILE["candidate"]
SEARCH = PROFILE["search"]
MATCHING = PROFILE["matching"]
AUTOMATION = PROFILE["automation"]
BROWSER = PROFILE.get("browser", {})
LLM = PROFILE.get("llm", {})
NOTIFY = PROFILE.get("notify", {})

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", LLM.get("ollama_host", "http://localhost:11434"))


DEFAULT_RESUME = PROFILE["resumes"]["default"]


def platform_settings(name: str) -> dict:
    return PROFILE.get("platforms", {}).get(name, {})


def enabled_platforms() -> list:
    return [name for name, s in PROFILE.get("platforms", {}).items() if s.get("enabled")]
