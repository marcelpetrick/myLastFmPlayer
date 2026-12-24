from __future__ import annotations

import json
from pathlib import Path

from tools.write_badges import main

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_badges_show_the_measured_scores_and_the_gate_result(tmp_path) -> None:
    coverage = tmp_path / "coverage.json"
    coverage.write_text('{"line": 99.95, "branch": 98.99}', encoding="utf-8")
    mutation = tmp_path / "mutation.json"
    mutation.write_text('{"score": 99.0, "detected": 99, "total": 100}', encoding="utf-8")
    output = tmp_path / "badges"

    assert main(["write_badges", str(coverage), str(mutation), str(output)]) == 0

    written = {path.stem: json.loads(path.read_text("utf-8")) for path in output.iterdir()}
    assert written == {
        "line-coverage": {
            "schemaVersion": 1,
            "label": "line coverage",
            "message": "99.95%",
            "color": "brightgreen",
        },
        "branch-coverage": {
            "schemaVersion": 1,
            "label": "branch coverage",
            "message": "98.99%",
            "color": "red",
        },
        "mutation-score": {
            "schemaVersion": 1,
            "label": "mutation score",
            "message": "99.00%",
            "color": "brightgreen",
        },
    }
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for name in written:
        assert f"/badges/{name}.json" in readme
