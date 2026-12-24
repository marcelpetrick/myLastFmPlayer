"""The mutation gate must never run mutants that can reach the user's other processes."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def write_executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.mark.skipif(os.name == "nt", reason="The mutation gate is a Bash script")
@pytest.mark.parametrize(
    ("runner", "exit_code", "mutmut_ran"),
    [("", 2, False), ("self-hosted", 2, False), ("github-hosted", 0, True)],
)
def test_without_a_pid_namespace_only_a_disposable_runner_runs_mutants(
    tmp_path: Path, runner: str, exit_code: int, mutmut_ran: bool
) -> None:
    script = tmp_path / "tools" / "run_mutation_tests.sh"
    script.parent.mkdir()
    shutil.copy(REPO_ROOT / "tools" / "run_mutation_tests.sh", script)
    marker = tmp_path / "mutmut-ran"
    write_executable(tmp_path / ".venv" / "bin" / "mutmut", f'echo "$HOME" > "{marker}"')
    write_executable(tmp_path / ".venv" / "bin" / "python", "exit 0")
    write_executable(tmp_path / "bin" / "unshare", "exit 1")
    env = os.environ | {
        "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_ACTIONS": "true" if runner else "",
        "RUNNER_ENVIRONMENT": runner,
    }

    result = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=False, timeout=30
    )

    assert result.returncode == exit_code, result.stderr
    assert marker.exists() is mutmut_ran
    if mutmut_ran:
        sandbox_home = marker.read_text(encoding="utf-8").strip()
        assert sandbox_home != os.environ["HOME"]
        assert not Path(sandbox_home).exists()
