"""Enforce the minimum line and branch coverage separately.

pytest-cov's ``--cov-fail-under`` checks one combined number in which the few thousand
lines outweigh the branches, so a branch shortfall can hide behind it. This gate reads
the totals of a coverage.py XML report and checks each ratio on its own, before any
rounding. With OUTPUT_JSON it also writes both numbers for the README badges.

Usage: python tools/coverage_gate.py COVERAGE_XML [MINIMUM_PERCENT] [OUTPUT_JSON]
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def read_totals(report: Path) -> dict[str, tuple[int, int]]:
    """Return (covered, total) per coverage kind."""

    root = ET.parse(report).getroot()
    return {
        "line": (int(root.attrib["lines-covered"]), int(root.attrib["lines-valid"])),
        "branch": (int(root.attrib["branches-covered"]), int(root.attrib["branches-valid"])),
    }


def main(argv: list[str]) -> int:
    minimum = float(argv[2]) if len(argv) > 2 else 99.0
    scores: dict[str, float] = {}
    failed = False
    for kind, (covered, total) in read_totals(Path(argv[1])).items():
        if total == 0:
            print(f"{kind.capitalize()} coverage gate: FAIL (nothing was measured)")
            return 1
        score = 100.0 * covered / total
        scores[kind] = round(score, 2)
        passed = score >= minimum
        failed = failed or not passed
        print(
            f"{kind.capitalize()} coverage gate: {'PASS' if passed else 'FAIL'} "
            f"({score:.2f}%, {covered}/{total}, minimum {minimum:.2f}%)"
        )
    if len(argv) > 3:
        Path(argv[3]).write_text(json.dumps(scores) + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
