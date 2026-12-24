"""The conftest guard keeps os.killpg away from processes the tests do not own.

Every guard called here wraps a recording fake, never the real ``os.killpg``.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys

import pytest
from conftest import UnsafeKillpgError, make_killpg_guard

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows has no os.killpg")


class RecordingKillpg:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    def __call__(self, pid: int, sig: int) -> None:
        self.calls.append((pid, sig))


def assert_refused(pid: int) -> None:
    fake_killpg = RecordingKillpg()

    with pytest.raises(UnsafeKillpgError, match=rf"pid {pid} .*must stub killpg"):
        make_killpg_guard(fake_killpg)(pid, signal.SIGTERM)

    assert not fake_killpg.calls


@pytest.mark.parametrize("pid", [0, 1, -1])
def test_guard_refuses_special_pids(pid: int) -> None:
    assert_refused(pid)


def test_guard_refuses_the_own_process_group() -> None:
    assert_refused(os.getpgrp())


def test_guard_refuses_a_pid_that_is_not_a_child() -> None:
    with subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True) as child:
        pass

    # Leaving the block reaped the child, so its pid is free for any other process.
    assert_refused(child.pid)


def test_guard_allows_an_unreaped_child() -> None:
    fake_killpg = RecordingKillpg()

    # Leaving the block reaps the child.
    with subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True) as child:
        make_killpg_guard(fake_killpg)(child.pid, signal.SIGTERM)

    assert fake_killpg.calls == [(child.pid, signal.SIGTERM)]
    assert child.returncode == 0


def test_guard_is_installed_during_the_suite(killpg_guard) -> None:
    assert killpg_guard is not None
    assert os.killpg is killpg_guard
