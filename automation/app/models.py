from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class Job:
    platform: str
    external_id: str            # platform's own job id (stable dedup key)
    url: str
    title: str
    company: str = ""
    location: str = ""
    exp_min: Optional[float] = None    # years
    exp_max: Optional[float] = None
    salary_min_lpa: Optional[float] = None
    salary_max_lpa: Optional[float] = None
    salary_text: str = ""
    remote: Optional[bool] = None
    skills: list = field(default_factory=list)
    description: str = ""       # plain text; may be just a snippet until fetch_description()
    posted: str = ""
    easy_apply: Optional[bool] = None   # False = known to redirect to an external site
    extra: dict = field(default_factory=dict)  # platform-specific bits needed later (e.g. apply ids)

    @property
    def key(self) -> str:
        return f"{self.platform}:{self.external_id}"

    def to_dict(self) -> dict:
        return asdict(self)


# Outcome statuses written to the DB
APPLIED = "applied"            # submitted for real
READY = "ready"                # dry run: everything filled, stopped before Submit
MANUAL = "manual"              # needs you: unanswered questions, unexpected form, etc.
EXTERNAL = "external"          # applies on the company's own site; listed for you to do by hand
FAILED = "failed"              # error; see notes + data/debug/
SKIPPED = "skipped"            # filtered out by the matcher
ALREADY = "already_applied"    # the platform says you already applied
CLOSED = "closed"              # job expired / no longer accepting applications; nothing to do


@dataclass
class ApplyResult:
    status: str
    notes: str = ""
    questions: list = field(default_factory=list)   # [{"question", "answer", "source"}]
    unanswered: list = field(default_factory=list)  # question texts we could not answer
