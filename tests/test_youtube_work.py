from __future__ import annotations

import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from my_lastfm_player import youtube_work
from my_lastfm_player.youtube_work import (
    WorkCancelled,
    YouTubeWorkLimiter,
    run_cancellable_command,
)


def test_limiter_caps_all_work_and_serializes_matching_tracks() -> None:
    limiter = YouTubeWorkLimiter(2)
    state_lock = threading.Lock()
    active = 0
    max_active = 0
    active_keys: set[str] = set()

    def work(key: str) -> None:
        nonlocal active, max_active
        with limiter.slot(work_key=key) as acquired:
            assert acquired
            with state_lock:
                assert key not in active_keys
                active_keys.add(key)
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.03)
            with state_lock:
                active -= 1
                active_keys.remove(key)

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(work, ["same", "same", "other-1", "other-2"]))

    assert max_active == 2
    assert limiter.active == 0
    assert limiter.limit == 2

    limiter.configure(99)
    assert limiter.limit == 5
    limiter.configure(0)
    assert limiter.limit == 1


def test_waiting_limiter_slot_wakes_on_operation_cancellation() -> None:
    limiter = YouTubeWorkLimiter(1)
    stop_event = threading.Event()
    result: list[bool] = []

    with limiter.slot() as acquired:
        assert acquired
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(_try_slot, limiter, stop_event, result)
            stop_event.set()
            future.result(timeout=2)

    assert result == [False]


def test_limiter_rejects_an_already_cancelled_operation() -> None:
    stop_event = threading.Event()
    stop_event.set()

    with YouTubeWorkLimiter().slot(stop_event) as acquired:
        assert not acquired


def _try_slot(
    limiter: YouTubeWorkLimiter, stop_event: threading.Event, result: list[bool]
) -> None:
    with limiter.slot(stop_event) as acquired:
        result.append(acquired)


def test_cancellable_command_terminates_active_process_promptly() -> None:
    stop_event = threading.Event()
    timer = threading.Timer(0.1, stop_event.set)
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(WorkCancelled):
            run_cancellable_command(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                stop_event=stop_event,
                timeout=30,
            )
    finally:
        timer.cancel()

    assert time.monotonic() - started < 3


def test_cancellable_command_returns_completed_output() -> None:
    completed = run_cancellable_command(
        [sys.executable, "-c", "print('ready')"],
        stop_event=None,
        timeout=2,
    )

    assert completed.returncode == 0
    assert completed.stdout.strip() == "ready"


def test_cancellable_command_enforces_timeout() -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        run_cancellable_command(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stop_event=None,
            timeout=0.05,
        )


def test_process_group_is_killed_if_terminate_does_not_finish(monkeypatch) -> None:
    calls: list[int] = []

    class FakeProcess:
        pid = 123

        def communicate(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired("command", timeout)
            return "", ""

    monkeypatch.setattr(youtube_work.os, "killpg", lambda _pid, sig: calls.append(sig))

    youtube_work._terminate_process(FakeProcess())  # type: ignore[arg-type]

    assert calls == [youtube_work.signal.SIGTERM, youtube_work.signal.SIGKILL]


def test_slot_releases_the_lock_before_running_a_cancelled_body() -> None:
    limiter = YouTubeWorkLimiter(limit=1)
    stop_event = threading.Event()
    stop_event.set()
    observed: list[int] = []

    with limiter.slot(stop_event, "track") as acquired:
        assert not acquired
        # A foreign thread proves the lock is free; the same thread would re-enter it.
        reader = threading.Thread(target=lambda: observed.append(limiter.active))
        reader.start()
        reader.join(2)

    assert observed == [0]


def test_slot_releases_the_lock_while_the_body_runs() -> None:
    limiter = YouTubeWorkLimiter(limit=2)
    observed: list[int] = []

    with limiter.slot(None, "track") as acquired:
        assert acquired
        reader = threading.Thread(target=lambda: observed.append(limiter.active))
        reader.start()
        reader.join(2)

    assert observed == [1]
    assert limiter.active == 0


def test_cancellable_command_returns_text_stdout_and_stderr_separately() -> None:
    command = [
        sys.executable,
        "-c",
        "import sys; sys.stdout.buffer.write('Björk\\n'.encode()); "
        "sys.stderr.write('warn'); sys.exit(4)",
    ]

    completed = run_cancellable_command(command, stop_event=None, timeout=0.9)

    assert completed.args == command
    assert completed.returncode == 4
    assert completed.stdout == "Björk\n"
    assert completed.stderr == "warn"


def test_cancellable_command_timeout_reports_command_and_budget() -> None:
    command = [sys.executable, "-c", "import time; time.sleep(30)"]

    with pytest.raises(subprocess.TimeoutExpired) as raised:
        run_cancellable_command(command, stop_event=None, timeout=0.2)

    assert raised.value.cmd == command
    assert raised.value.timeout == 0.2


def test_cancellable_command_cancellation_message() -> None:
    stop_event = threading.Event()
    stop_event.set()

    with pytest.raises(WorkCancelled, match="^YouTube work cancelled$"):
        run_cancellable_command(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stop_event=stop_event,
            timeout=30,
        )


def test_sigkill_fallback_targets_the_process_group_of_the_child(monkeypatch) -> None:
    calls: list[tuple[int, int]] = []

    class FakeProcess:
        pid = 4242

        def communicate(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired("command", timeout)
            return "", ""

    monkeypatch.setattr(youtube_work.os, "killpg", lambda pid, sig: calls.append((pid, sig)))

    youtube_work._terminate_process(FakeProcess())  # type: ignore[arg-type]

    assert calls == [(4242, youtube_work.signal.SIGTERM), (4242, youtube_work.signal.SIGKILL)]


@pytest.mark.parametrize("pid", [-1, 0, 1])
def test_process_group_signal_refuses_pids_that_reach_other_processes(monkeypatch, pid) -> None:
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(youtube_work.os, "killpg", lambda *args: calls.append(args))

    with pytest.raises(ValueError, match=f"^Refusing to signal process group {pid}$"):
        youtube_work._signal_process_group(pid, youtube_work.signal.SIGTERM)

    assert calls == []


def test_process_group_signal_accepts_the_lowest_ordinary_pid(monkeypatch) -> None:
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(youtube_work.os, "killpg", lambda *args: calls.append(args))

    youtube_work._signal_process_group(2, youtube_work.signal.SIGTERM)

    assert calls == [(2, youtube_work.signal.SIGTERM)]
