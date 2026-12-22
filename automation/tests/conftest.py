"""Tests assume 2 years per listed skill, whatever config/answers.yaml currently claims."""
import pytest

from app.config import ANSWERS


@pytest.fixture(autouse=True)
def sample_skill_years(monkeypatch):
    for skill in ANSWERS["skill_years"]:
        monkeypatch.setitem(ANSWERS["skill_years"], skill, 2)
