from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.coverage_gate import main


def _report(tmp_path: Path, lines: tuple[int, int], branches: tuple[int, int]) -> str:
    path = tmp_path / "coverage.xml"
    path.write_text(
        f'<coverage lines-covered="{lines[0]}" lines-valid="{lines[1]}" '
        f'branches-covered="{branches[0]}" branches-valid="{branches[1]}"/>',
        encoding="utf-8",
    )
    return str(path)


@pytest.mark.parametrize(
    ("lines", "branches", "exit_code"),
    [
        ((99, 100), (99, 100), 0),
        ((100, 100), (9899, 10000), 1),
        ((9899, 10000), (100, 100), 1),
        ((98999, 100000), (100, 100), 1),
        ((100, 100), (0, 0), 1),
    ],
)
def test_each_ratio_must_reach_the_minimum_unrounded(
    tmp_path, lines, branches, exit_code
) -> None:
    assert main(["gate", _report(tmp_path, lines, branches)]) == exit_code


def test_scores_are_written_for_the_badges(tmp_path) -> None:
    output = tmp_path / "scores.json"

    assert main(["gate", _report(tmp_path, (1999, 2000), (3, 4)), "75", str(output)]) == 0

    assert json.loads(output.read_text(encoding="utf-8")) == {"line": 99.95, "branch": 75.0}
