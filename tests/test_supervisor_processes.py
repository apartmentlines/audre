"""Verify repair gating and owned subprocess cleanup using bounded local processes."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from threading import Event, Lock

import pytest

from audre.supervisor.processes import Cancelled, LaunchGate, Processes


def test_repair_blocks_new_launches_but_existing_target_finishes() -> None:
    """The gate protects starts only, never the lifetime of an active collector."""
    gate = LaunchGate(Event())
    started, finish_target, finished = Event(), Event(), Event()
    repairing, finish_repair, new_started = Event(), Event(), Event()
    waiting = Event()

    def existing_target() -> None:
        """Represent a target process whose launch has already completed."""
        with gate.launch():
            started.set()
        assert finish_target.wait(3)
        finished.set()

    def repair() -> None:
        """Hold the repair gate while allowing existing work to drain normally."""
        with gate.repair():
            repairing.set()
            assert finish_repair.wait(3)

    def next_target() -> None:
        """Record the next actual launch, which must follow repair completion."""
        with gate.launch(waiting.set):
            new_started.set()

    with ThreadPoolExecutor(max_workers=3) as executor:
        first = executor.submit(existing_target)
        assert started.wait(3)
        fixing = executor.submit(repair)
        assert repairing.wait(3)
        following = executor.submit(next_target)
        assert waiting.wait(3)
        finish_target.set()
        assert finished.wait(3)
        assert not new_started.wait(0.05)
        finish_repair.set()
        assert new_started.wait(3)
        for future in (first, fixing, following):
            future.result()


def test_queued_repair_reports_wait_and_can_cancel() -> None:
    """A queued repair reports its wait without claiming to be active or blocking cancellation."""
    cancellation = Event()
    gate = LaunchGate(cancellation)
    waiting, entered = Event(), Event()

    def repair() -> None:
        """Wait for another repair's slot, then acknowledge cancellation."""
        with pytest.raises(Cancelled), gate.repair(waiting.set):
            entered.set()

    with gate.repair(), ThreadPoolExecutor(max_workers=1) as executor:
        queued = executor.submit(repair)
        assert waiting.wait(3)
        assert not entered.is_set()
        cancellation.set()
        queued.result(timeout=3)
        assert gate.repairs == 1
    assert gate.repairs == 0


def test_repairs_are_serial_and_cancellation_unblocks_waiting_launch() -> None:
    """Multiple failures cannot edit the checkout concurrently or strand a cancelled queue."""
    cancellation = Event()
    gate = LaunchGate(cancellation)
    first_entered, release, second_entered = Event(), Event(), Event()
    lock = Lock()
    active = 0

    def repair(entered: Event, wait: bool) -> None:
        """Assert exclusive repair ownership while coordinating two requests."""
        nonlocal active
        with gate.repair():
            with lock:
                active += 1
                assert active == 1
            entered.set()
            if wait:
                assert release.wait(3)
            with lock:
                active -= 1

    with ThreadPoolExecutor(max_workers=2) as executor:
        one = executor.submit(repair, first_entered, True)
        assert first_entered.wait(3)
        two = executor.submit(repair, second_entered, False)
        assert not second_entered.wait(0.05)
        release.set()
        one.result()
        two.result()
    cancellation.set()
    with pytest.raises(Cancelled), gate.launch():
        pytest.fail("Cancelled work launched")


def test_process_timeout_retains_evidence_and_stops_child(tmp_path: Path) -> None:
    """Repair and observation deadlines cannot leave a live owned child behind."""
    processes = Processes(Event(), 0.01)
    progress: list[bool] = []
    with pytest.raises(TimeoutError, match="exceeded"):
        processes.run(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            tmp_path,
            "child",
            cwd=tmp_path,
            timeout=0.2,
            progress=lambda: progress.append(True),
        )
    assert progress
    assert (tmp_path / "child.exit").exists()
    assert not processes.alive(int((tmp_path / "child.pid").read_text()))


def test_process_cancellation_stops_child(tmp_path: Path) -> None:
    """A stop request is acknowledged only after process cleanup is complete."""
    cancellation = Event()
    processes = Processes(cancellation, 0.01)
    with pytest.raises(Cancelled):
        processes.run(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            tmp_path,
            "child",
            cwd=tmp_path,
            progress=cancellation.set,
        )
    assert (tmp_path / "child.exit").exists()
    assert not processes.alive(int((tmp_path / "child.pid").read_text()))
