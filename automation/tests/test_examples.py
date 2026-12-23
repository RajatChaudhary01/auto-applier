from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("path", sorted((ROOT / "examples").glob("*.yaml")), ids=lambda p: p.stem)
def test_example_is_complete(path):
    example = yaml.safe_load(path.read_text())
    base = yaml.safe_load((ROOT / "config" / "profile.example.yaml").read_text())
    for section in ("resumes", "search", "matching"):
        assert set(base[section]) - {"main"} <= set(example[section]) | {"main"}, section
    assert example["resumes"]["default"] in example["resumes"]
