"""The oldest Home Assistant hacs.json declares is one that CI runs.

A declared minimum that no test runs is a guess: the versions between it and the
oldest tested one can break without anyone noticing. This keeps hacs.json and the
test matrix in .github/workflows/tests.yaml in step.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def test_ci_runs_the_declared_minimum() -> None:
    declared = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))[
        "homeassistant"
    ]
    workflow = (ROOT / ".github" / "workflows" / "tests.yaml").read_text(
        encoding="utf-8"
    )
    legs = re.findall(r'^\s*- ha: "([^"]+)"', workflow, re.MULTILINE)
    assert "latest" in legs, "the matrix must run the newest Home Assistant"
    pinned = [leg for leg in legs if leg != "latest"]
    assert declared in pinned, (
        f"hacs.json declares Home Assistant {declared}, the test matrix runs {pinned}"
    )
    assert declared == min(pinned, key=_version), (
        f"{min(pinned, key=_version)} is tested but older than the minimum "
        f"{declared} in hacs.json"
    )
