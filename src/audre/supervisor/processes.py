"""Capture subprocess evidence and stop owned process groups on cancellation."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
from threading import Condition, Event, Lock
import time


class Cancelled(RuntimeError):
    """Supervision was interrupted without authorizing another target."""


class LaunchGate:
    """Serialize repairs and gate starts without holding up existing collectors."""

    def __init__(self, cancellation: Event, interval: float = 30) -> None:
        self.cancellation: Event = cancellation
        self.interval: float = interval
        self.condition: Condition = Condition()
        self.repairs: int = 0
        self.repair_lock: Lock = Lock()

    @contextmanager
    def launch(self, waiting: Callable[[], None] | None = None) -> Generator[None]:
        """Keep the repair check and child creation inside one critical section."""
        with self.condition:
            next_progress = 0.0
            while self.repairs and not self.cancellation.is_set():
                if waiting is not None and time.monotonic() >= next_progress:
                    waiting()
                    next_progress = time.monotonic() + self.interval
                self.condition.wait(0.1)
            if self.cancellation.is_set():
                raise Cancelled("Supervisor stopped")
            yield

    @contextmanager
    def repair(self, waiting: Callable[[], None] | None = None) -> Generator[None]:
        """Block new starts as soon as a repair is queued, including between repairs."""
        with self.condition:
            self.repairs += 1
        acquired = False
        try:
            next_progress = 0.0
            while not (acquired := self.repair_lock.acquire(blocking=False)):
                if self.cancellation.is_set():
                    raise Cancelled("Supervisor stopped")
                if waiting is not None and time.monotonic() >= next_progress:
                    waiting()
                    next_progress = time.monotonic() + self.interval
                self.cancellation.wait(0.1)
            if self.cancellation.is_set():
                raise Cancelled("Supervisor stopped")
            yield
        finally:
            if acquired:
                self.repair_lock.release()
            with self.condition:
                self.repairs -= 1
                self.condition.notify_all()


class Processes:
    """Run commands with bounded monitoring and separate stdout/stderr files."""

    def __init__(self, cancellation: Event, interval: float) -> None:
        self.cancellation: Event = cancellation
        self.interval: float = interval

    @staticmethod
    def alive(pid: int) -> bool:
        """Conservatively refuse resume while a recorded process could still own work."""
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                return True
            return True
        except PermissionError:
            return True
        return True

    @staticmethod
    def stop(process: subprocess.Popen[bytes]) -> None:
        """Let the owner close its children before escalating to process-group termination."""
        for sig, grace in ((signal.SIGINT, 10), (signal.SIGTERM, 5), (signal.SIGKILL, 5)):
            try:
                if sig == signal.SIGINT:
                    process.send_signal(sig)
                else:
                    os.killpg(process.pid, sig)
            except ProcessLookupError:
                break
            try:
                process.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                continue
            if sig == signal.SIGKILL:
                break
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                break
        process.wait(timeout=5)

    def run(
        self,
        command: list[str],
        directory: Path,
        name: str,
        *,
        cwd: Path,
        timeout: float | None = 90,
        gate: LaunchGate | None = None,
        started: Callable[[int], None] | None = None,
        progress: Callable[[], None] | None = None,
        waiting: Callable[[], None] | None = None,
        stdin: Path | None = None,
    ) -> int:
        """Run one command and persist its exit status before returning.

        :param gate: Gate collection starts only; observers and repairs bypass it.
        :param timeout: Wall-clock limit, or None for AUDRE-controlled collection deadlines.
        :return: The child process's exit code.
        :raises Cancelled: On supervisor cancellation after owned child cleanup.
        :raises TimeoutError: After a command exceeds its wall-clock limit.
        """
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        logging.debug(f"Executing {command!r} in {cwd}")
        (directory / f"{name}.command.json").write_text(json.dumps(command) + "\n")
        with (
            (directory / f"{name}.stdout").open("wb") as output,
            (directory / f"{name}.stderr").open("wb") as errors,
            (stdin or Path(os.devnull)).open("rb") as input_file,
        ):
            if gate is None:
                if self.cancellation.is_set():
                    raise Cancelled("Supervisor stopped")
                process = subprocess.Popen(
                    command,
                    cwd=cwd,
                    stdin=input_file,
                    stdout=output,
                    stderr=errors,
                    start_new_session=True,
                )
            else:
                with gate.launch(waiting):
                    process = subprocess.Popen(
                        command,
                        cwd=cwd,
                        stdin=input_file,
                        stdout=output,
                        stderr=errors,
                        start_new_session=True,
                    )
            start = time.monotonic()
            next_progress = start
            try:
                (directory / f"{name}.pid").write_text(str(process.pid))
                if started is not None:
                    started(process.pid)
                while process.poll() is None:
                    if self.cancellation.is_set():
                        raise Cancelled("Supervisor stopped")
                    now = time.monotonic()
                    if timeout is not None and now - start >= timeout:
                        raise TimeoutError(f"{name} exceeded {timeout:g}s; evidence: {directory}")
                    if progress is not None and now >= next_progress:
                        progress()
                        next_progress = time.monotonic() + self.interval
                    self.cancellation.wait(0.1)
                return process.wait()
            finally:
                self.stop(process)
                (directory / f"{name}.exit").write_text(str(process.wait()))
