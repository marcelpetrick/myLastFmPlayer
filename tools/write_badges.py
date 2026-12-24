"""Turn the measured quality scores into shields.io endpoint files for the README badges.

Usage: python tools/write_badges.py COVERAGE_JSON MUTATION_JSON OUTPUT_DIR
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def badge(label: str, score: float, minimum: float) -> dict[str, object]:
    return {
        "schemaVersion": 1,
        "label": label,
        "message": f"{score:.2f}%",
        "color": "brightgreen" if score >= minimum else "red",
    }


def main(argv: list[str]) -> int:
    coverage = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    mutation = json.loads(Path(argv[2]).read_text(encoding="utf-8"))
    output_dir = Path(argv[3])
    output_dir.mkdir(parents=True, exist_ok=True)
    badges = {
        "line-coverage": badge("line coverage", coverage["line"], 99.0),
        "branch-coverage": badge("branch coverage", coverage["branch"], 99.0),
        "mutation-score": badge("mutation score", mutation["score"], 99.0),
    }
    for name, content in badges.items():
        (output_dir / f"{name}.json").write_text(json.dumps(content) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
