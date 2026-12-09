"""Exercise profile ordering, verified advancement, repair decisions, and explicit resume."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
import json
import logging
from pathlib import Path
import subprocess
from threading import Barrier, Event, Lock
import time
from typing import Any, override
from uuid import uuid4

import pytest
from pydantic import ValidationError

from audre.supervisor.__main__ import Application
from audre.supervisor.models import Attempt, RepairResult, Settings, State
from audre.supervisor.processes import LaunchGate, Processes
from audre.supervisor.repair import CodexRepair
from audre.supervisor.runner import Supervisor
from audre.supervisor.workspace import Workspace


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """Create an isolated Git fixture with an existing developer edit."""
    path = tmp_path / "repo"
    path.mkdir()
    (path / "source.py").write_text("original\n")
    for arguments in (
        ["init", "-q"],
        ["add", "source.py"],
        ["-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "fixture"],
    ):
        subprocess.run(["git", "-C", str(path), *arguments], check=True, capture_output=True)
    (path / "source.py").write_text("developer edit\n")
    return path


class FakeAudre(Processes):
    """Simulate the public subprocess protocol without network or real installations."""

    def __init__(self, cancellation: Event) -> None:
        super().__init__(cancellation, 0.01)
        self.profiles: dict[str, list[str]] = {"first": ["one", "two"], "second": ["three"]}
        self.plans: dict[str, list[str]] = {"one": ["a", "b"], "two": ["c"], "three": ["d"]}
        self.outcomes: dict[str, list[str]] = {}
        self.runs: dict[str, dict[str, Any]] = {}
        self.collections: list[tuple[str, str, str]] = []
        self.commands: list[list[str]] = []
        self.barrier: Barrier | None = None
        self.active: set[str] = set()
        self.maximum_active: int = 0
        self.lock: Lock = Lock()
        self.repair_outcome: str = "fixed"
        self.repairs: int = 0
        self.bad_records: bool = False
        self.modify_on_repair: bool = False
        self.codex_exit: int = 0
        self.codex_events: str = '{"type":"turn.completed"}\n'
        self.missing_response: bool = False
        self.raw_response: bytes | None = None

    @override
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
        """Write realistic output envelopes and hold only subprocess launch under the gate."""
        del timeout, stdin
        directory.mkdir(parents=True, exist_ok=True)
        self.commands.append(command)
        code = 0
        data: dict[str, Any] = {}
        if command[0] == "codex":
            self.repairs += 1
            if self.modify_on_repair:
                (cwd / "source.py").write_text("repair edit\n")
            response = Path(command[command.index("--output-last-message") + 1])
            if self.missing_response:
                pass
            elif self.raw_response is not None:
                response.write_bytes(self.raw_response)
            elif self.repair_outcome == "malformed":
                response.write_text('{"outcome":"fixed"}')
            else:
                response.write_text(
                    json.dumps(
                        {
                            "outcome": self.repair_outcome,
                            "summary": "Test diagnosis",
                            "evidence": ["Fixture and login probe verified"],
                        }
                    )
                )
            (directory / f"{name}.stdout").write_text(self.codex_events)
            return self.codex_exit
        arguments = command[3:]
        action = arguments[0]
        if action == "config":
            group, selected = arguments[1:3]
            item = (
                {"name": selected, "plans": self.profiles[selected]}
                if group == "profiles"
                else {"name": selected, "targets": self.plans[selected]}
            )
            data = {"items": [item]}
        elif action == "run":
            profile = arguments[1]
            plan = arguments[arguments.index("--plan") + 1]
            target = arguments[arguments.index("--target") + 1]
            with gate.launch(waiting) if gate else nullcontext():
                with self.lock:
                    assert profile not in self.active
                    self.active.add(profile)
                    self.maximum_active = max(self.maximum_active, len(self.active))
                    self.collections.append((profile, plan, target))
                if started:
                    started(99999999)
            if self.barrier and target in {"a", "d"}:
                self.barrier.wait(timeout=5)
            time.sleep(0.01)
            outcome = self.outcomes.get(target, ["succeeded"])[0]
            if len(self.outcomes.get(target, [])) > 1:
                self.outcomes[target].pop(0)
            identifier = str(uuid4())
            counts = {"publications": 1, "inserted": 0, "updated": 0, "unchanged": 0}
            self.runs[identifier] = {
                "id": identifier,
                "profile": profile,
                "outcome": outcome,
                "finished_at": datetime.now(UTC).isoformat(),
                "attempts": [
                    {
                        "plan": plan,
                        "target": target,
                        "outcome": outcome,
                        "publication_counts": counts,
                        "entities": ["entity"],
                    }
                ],
            }
            (directory / f"{name}.stderr").write_text(f"Run {identifier}\n")
            if progress:
                progress()
            data = {"run": {"id": {"value": identifier}, "outcome": outcome}}
            code = 0 if outcome == "succeeded" else 1
            with self.lock:
                self.active.remove(profile)
        elif action == "status":
            data = {"runs": [self.runs[arguments[arguments.index("--run") + 1]]]}
        elif action == "records":
            data = {
                "total_matches": 1 if self.bad_records else 0,
                "records": [],
                "target_metadata": [],
            }
        elif action == "diagnostics":
            data = {"path": str(directory / "bundle.zip")}
        envelope = {
            "schema_version": 1,
            "status": ("succeeded" if action == "run" else "success") if code == 0 else "error",
            "data": data,
        }
        (directory / f"{name}.stdout").write_text(json.dumps(envelope))
        (directory / f"{name}.exit").write_text(str(code))
        return code


@pytest.fixture
def supervisor(repository: Path, tmp_path: Path) -> tuple[Supervisor, FakeAudre]:
    """Bind a real supervisor to the deterministic CLI and Codex transport."""
    directory = tmp_path / "execution"
    directory.mkdir()
    settings = Settings(
        profiles=["first", "second"],
        codex_profile="repair",
        repository=repository,
        directories={"config_dir": tmp_path / "config"},
        retry_delay=0,
        progress_interval=0.01,
    )
    runner = Supervisor(directory, State(settings=settings))
    transport = FakeAudre(runner.cancellation)
    runner.processes = transport
    runner.codex = CodexRepair(settings, transport)
    runner.prepare(resume=False)
    return runner, transport


def test_profiles_overlap_but_plans_and_targets_are_sequential(
    supervisor: tuple[Supervisor, FakeAudre],
) -> None:
    """Configured order survives parallel scheduling across distinct profiles."""
    runner, transport = supervisor
    transport.barrier = Barrier(2)
    assert runner.run() == 0
    assert transport.maximum_active == 2
    assert [row for row in transport.collections if row[0] == "first"] == [
        ("first", "one", "a"),
        ("first", "one", "b"),
        ("first", "two", "c"),
    ]
    assert transport.repairs == 0
    assert all("--config-dir" in command for command in transport.commands)


@pytest.mark.parametrize("outcome", ["fixed", "healthy"])
def test_repair_retries_exact_target_before_advancing(
    supervisor: tuple[Supervisor, FakeAudre],
    outcome: str,
) -> None:
    """A valid repair decision still requires the full target rerun to pass."""
    runner, transport = supervisor
    transport.outcomes["a"] = ["failed", "succeeded"]
    transport.repair_outcome = outcome
    transport.modify_on_repair = True
    assert runner.run() == 0
    assert [row[2] for row in transport.collections if row[0] == "first"] == ["a", "a", "b", "c"]
    assert transport.repairs == 1
    assert (runner.settings.repository / "source.py").read_text() == (
        "repair edit\n" if outcome == "fixed" else "developer edit\n"
    )


@pytest.mark.parametrize("outcome", ["failed", "malformed"])
def test_repair_failure_stops_plan_restores_edits_and_allows_other_plans(
    supervisor: tuple[Supervisor, FakeAudre],
    outcome: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Protocol failure and explicit blockers have the same deterministic stop boundary."""
    runner, transport = supervisor
    transport.outcomes["a"] = ["failed"]
    transport.repair_outcome = outcome
    transport.modify_on_repair = True
    with caplog.at_level(logging.INFO):
        assert runner.run() == 1
    assert "0 succeeded · 1 failed · 1 skipped · 0 unfinished" in caplog.text
    assert [row[2] for row in transport.collections if row[0] == "first"] == ["a", "c"]
    assert ("second", "three", "d") in transport.collections
    assert runner.state.profiles[0].plans[0].targets[1].status == "skipped"
    assert (runner.settings.repository / "source.py").read_text() == "developer edit\n"
    assert list(runner.directory.rglob("changes.json"))


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(
            b'{"outcome":"failed","outcome":"fixed","summary":"ok","evidence":["test"]}',
            id="duplicate-outcome",
        ),
        pytest.param(
            b'{"outcome":"fixed","summary":"blocked","summary":"ok","evidence":["test"]}',
            id="duplicate-summary",
        ),
        pytest.param(
            b'{"outcome":"fixed","summary":"ok","evidence":[],"evidence":["test"]}',
            id="duplicate-evidence",
        ),
        pytest.param(
            b'Here is the result: {"outcome":"fixed","summary":"ok","evidence":["test"]}',
            id="leading-prose",
        ),
        pytest.param(
            b'{"outcome":"fixed","summary":"ok","evidence":["test"]} Done.',
            id="trailing-prose",
        ),
        pytest.param(
            b'```json\n{"outcome":"fixed","summary":"ok","evidence":["test"]}\n```',
            id="markdown-fence",
        ),
        pytest.param(b'{"outcome":"fixed","summary":', id="truncated-json"),
        pytest.param(b"", id="empty-file"),
        pytest.param(b"\xff", id="invalid-utf8"),
        pytest.param(b'{"outcome":true,"summary":"ok","evidence":["test"]}', id="outcome-type"),
        pytest.param(b'{"outcome":"fixed","summary":42,"evidence":["test"]}', id="summary-type"),
        pytest.param(b'{"outcome":"fixed","summary":"ok","evidence":"test"}', id="evidence-type"),
        pytest.param(
            b'{"outcome":"fixed","summary":"ok","evidence":[42]}', id="evidence-item-type"
        ),
    ],
)
def test_invalid_response_stops_plan_and_preserves_evidence(
    supervisor: tuple[Supervisor, FakeAudre], response: bytes
) -> None:
    """Reject ambiguous or malformed replies before retaining edits or authorizing a retry."""
    runner, transport = supervisor
    transport.outcomes["a"] = ["failed", "succeeded"]
    transport.modify_on_repair = True
    transport.raw_response = response
    assert runner.run() == 1
    assert [row[2] for row in transport.collections if row[0] == "first"] == ["a", "c"]
    plan = runner.state.profiles[0].plans[0]
    target = plan.targets[0]
    result = target.attempts[0].directory / "repair" / "response.json"
    assert str(result) in (target.error or "")
    assert result.read_bytes() == response
    assert target.attempts[0].repair is None
    assert plan.targets[1].status == "skipped"
    assert (runner.settings.repository / "source.py").read_text() == "developer edit\n"


def test_retry_budget_exhaustion_exports_final_failure(
    supervisor: tuple[Supervisor, FakeAudre],
) -> None:
    """Repeated optimistic model responses cannot produce an unbounded retry loop."""
    runner, transport = supervisor
    transport.outcomes["a"] = ["failed"]
    assert runner.run() == 1
    assert sum(row[2] == "a" for row in transport.collections) == 3
    assert transport.repairs == 2
    attempts = runner.state.profiles[0].plans[0].targets[0].attempts
    assert (attempts[-1].directory / "repair" / "evidence.json").exists()


@pytest.mark.parametrize("failure", ["exit", "event", "missing"])
def test_codex_transport_failures_do_not_authorize_retry(
    supervisor: tuple[Supervisor, FakeAudre],
    failure: str,
) -> None:
    """A purported success payload cannot override a failed invocation or event stream."""
    runner, transport = supervisor
    transport.outcomes["a"] = ["failed"]
    transport.modify_on_repair = True
    if failure == "exit":
        transport.codex_exit = 1
    elif failure == "event":
        transport.codex_events = '{"type":"turn.failed"}\n'
    else:
        transport.missing_response = True
    assert runner.run() == 1
    assert sum(row[2] == "a" for row in transport.collections) == 1
    assert (runner.settings.repository / "source.py").read_text() == "developer edit\n"
    if failure == "missing":
        target = runner.state.profiles[0].plans[0].targets[0]
        result = target.attempts[0].directory / "repair" / "response.json"
        assert f"Cannot read Codex repair response: {result}" in (target.error or "")


def test_publication_mismatch_never_advances(supervisor: tuple[Supervisor, FakeAudre]) -> None:
    """A zero exit code cannot hide inconsistent publication evidence."""
    runner, transport = supervisor
    transport.bad_records = True
    transport.repair_outcome = "failed"
    assert runner.run() == 1
    assert not any(row[2] == "b" for row in transport.collections)


def test_completed_resume_does_not_recollect(supervisor: tuple[Supervisor, FakeAudre]) -> None:
    """An explicit resume retains successful targets and rejects changed scope."""
    runner, transport = supervisor
    assert runner.run() == 0
    saved = State.model_validate_json((runner.directory / "state.json").read_text())
    runner.state = saved
    count = len(transport.collections)
    runner.prepare(resume=True)
    assert runner.run() == 0
    assert len(transport.collections) == count
    transport.plans["one"].append("new-target")
    with pytest.raises(ValueError, match="changed"):
        runner.prepare(resume=True)


def test_resume_reconciles_committed_target_without_replaying(
    supervisor: tuple[Supervisor, FakeAudre],
) -> None:
    """A crash after publication but before ledger completion is reconciled by run ID."""
    runner, transport = supervisor
    assert runner.run() == 0
    target = runner.state.profiles[0].plans[0].targets[0]
    target.status = "running"
    target.attempts[-1].exit_code = None
    runner.reconcile()
    assert target.status == "succeeded"
    assert len(transport.collections) == 4


def test_resume_refuses_live_run(supervisor: tuple[Supervisor, FakeAudre]) -> None:
    """No second collector starts while an interrupted target remains active."""
    runner, transport = supervisor
    assert runner.run() == 0
    target = runner.state.profiles[0].plans[0].targets[0]
    target.status = "running"
    identifier = target.attempts[-1].run_id
    assert identifier is not None
    transport.runs[identifier]["finished_at"] = None
    with pytest.raises(RuntimeError, match="still active"):
        runner.reconcile()


@pytest.mark.parametrize("outcome, repairs", [("cancelled", 0), ("failed", 1)])
def test_resume_distinguishes_cancelled_collection_from_failure(
    supervisor: tuple[Supervisor, FakeAudre], outcome: str, repairs: int
) -> None:
    """Cancelled work restarts directly; actual failures still require diagnosis."""
    runner, transport = supervisor
    assert runner.run() == 0
    target = runner.state.profiles[0].plans[0].targets[0]
    target.status = "running"
    attempt = target.attempts[-1]
    assert attempt.run_id is not None
    transport.runs[attempt.run_id]["outcome"] = outcome
    runner.prepare(resume=True)
    assert runner.run() == 0
    assert transport.repairs == repairs
    assert [row[2] for row in transport.collections].count("a") == 2
    assert len(transport.collections) == 5


def test_repeated_cancellation_preserves_budget_and_evidence_on_resume(
    supervisor: tuple[Supervisor, FakeAudre], caplog: pytest.LogCaptureFixture
) -> None:
    """Even a one-attempt budget permits repeated deliberate stops without overwriting evidence."""
    runner, transport = supervisor
    runner.settings.max_attempts = 1
    assert runner.run() == 0
    for _ in range(3):
        target = runner.state.profiles[0].plans[0].targets[0]
        target.status = "running"
        attempt = target.attempts[-1]
        assert attempt.run_id is not None
        transport.runs[attempt.run_id]["outcome"] = "cancelled"
        runner.save()
        runner.state = State.model_validate_json((runner.directory / "state.json").read_text())
        runner.prepare(resume=True)
        target = runner.state.profiles[0].plans[0].targets[0]
        assert target.attempt_count == 0
        originals = {
            a.directory / "collection.stdout": (a.directory / "collection.stdout").read_bytes()
            for a in target.attempts
        }
        with caplog.at_level(logging.INFO):
            assert runner.run() == 0
        assert all(path.read_bytes() == contents for path, contents in originals.items())
        assert target.attempt_count == 1
    target = runner.state.profiles[0].plans[0].targets[0]
    assert len(target.attempts) == 4
    assert [a.directory.name for a in target.attempts] == [
        "attempt-01",
        "attempt-02",
        "attempt-03",
        "attempt-04",
    ]
    assert [a.cancelled for a in target.attempts] == [True, True, True, False]
    assert "attempt 1/1" in caplog.text
    assert "attempt 2/1" not in caplog.text
    assert transport.repairs == 0
    assert len(transport.collections) == 7


def test_failure_limit_and_repair_number_exclude_cancelled_runs(
    supervisor: tuple[Supervisor, FakeAudre], caplog: pytest.LogCaptureFixture
) -> None:
    """Real failures still exhaust the budget after cancelled evidence has been retained."""
    runner, transport = supervisor
    runner.settings.max_attempts = 2
    assert runner.run() == 0
    target = runner.state.profiles[0].plans[0].targets[0]
    target.status = "running"
    attempt = target.attempts[-1]
    assert attempt.run_id is not None
    transport.runs[attempt.run_id]["outcome"] = "cancelled"
    runner.prepare(resume=True)
    transport.outcomes["a"] = ["failed", "failed"]
    with caplog.at_level(logging.INFO):
        assert runner.run() == 1
    assert target.attempt_count == 2
    assert len(target.attempts) == 3
    assert transport.repairs == 1
    assert "attempt 1/2" in caplog.text and "attempt 2/2" in caplog.text
    assert "attempt 3/2" not in caplog.text
    prompt = (target.attempts[1].directory / "repair" / "prompt.txt").read_text()
    context = json.loads(prompt.split("\nContext JSON:\n", 1)[1])
    assert context["attempt"] == 1
    assert context["previous_attempts"][0]["cancelled"] is True


def test_duplicate_profiles_are_validation_error() -> None:
    """Duplicate profile names are rejected before installation discovery or subprocesses."""
    app = Application()
    args = app.parser().parse_args(["first", "first", "--codex-profile", "repair"])
    with pytest.raises(ValueError, match="Duplicate profiles"):
        app.settings(args)


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"outcome": "success", "summary": "x", "evidence": ["x"]},
        {"outcome": "fixed", "summary": "x", "evidence": ["x"], "retry": True},
        {"outcome": "healthy", "summary": " ", "evidence": ["x"]},
        {"outcome": "fixed", "summary": "x", "evidence": []},
    ],
)
def test_strict_repair_response(value: dict[str, Any]) -> None:
    """Ambiguous, incomplete, and unexpected response shapes fail closed."""
    with pytest.raises(ValidationError):
        RepairResult.model_validate(value)


def test_workspace_rollback_preserves_index_and_developer_files(
    repository: Path, tmp_path: Path
) -> None:
    """Rollback restores preexisting edits/deletions and retains rejected new files privately."""
    subprocess.run(["git", "-C", str(repository), "add", "source.py"], check=True)
    (repository / "source.py").write_text("developer incremental edit\n")
    (repository / "untracked.py").write_text("developer untracked\n")
    workspace = Workspace(repository, tmp_path / "repair")
    index = (repository / ".git" / "index").read_bytes()
    workspace.capture()
    (repository / "source.py").write_text("bad fix\n")
    (repository / "untracked.py").unlink()
    (repository / "new.py").write_text("new bad fix\n")
    workspace.finish(keep=False)
    assert (repository / "source.py").read_text() == "developer incremental edit\n"
    assert (repository / "untracked.py").read_text() == "developer untracked\n"
    assert not (repository / "new.py").exists()
    assert (repository / ".git" / "index").read_bytes() == index
    assert len(json.loads((tmp_path / "repair" / "changes.json").read_text())) == 3


def test_workspace_detects_index_changes_without_resetting_them(
    repository: Path,
    tmp_path: Path,
) -> None:
    """An unexpected staging operation aborts restoration instead of rewriting the index."""
    workspace = Workspace(repository, tmp_path / "repair")
    workspace.capture()
    (repository / "source.py").write_text("unexpected staged edit\n")
    subprocess.run(["git", "-C", str(repository), "add", "source.py"], check=True)
    staged_index = (repository / ".git" / "index").read_bytes()
    with pytest.raises(RuntimeError, match="index or HEAD changed"):
        workspace.finish(keep=False)
    assert (repository / ".git" / "index").read_bytes() == staged_index
    assert (repository / "source.py").read_text() == "unexpected staged edit\n"


def test_healthy_retry_preserves_scheduled_delay(
    supervisor: tuple[Supervisor, FakeAudre],
) -> None:
    """The next collection cannot start before the durable healthy-retry deadline."""
    runner, transport = supervisor
    runner.settings.retry_delay = 0.05
    transport.outcomes["a"] = ["failed", "succeeded"]
    transport.repair_outcome = "healthy"
    assert runner.run() == 0
    attempts = runner.state.profiles[0].plans[0].targets[0].attempts
    assert attempts[0].retry_at is not None
    assert attempts[1].started_at >= attempts[0].retry_at


@pytest.mark.parametrize("kept_before_crash", [False, True])
def test_resume_rolls_back_interrupted_repair(
    supervisor: tuple[Supervisor, FakeAudre],
    kept_before_crash: bool,
) -> None:
    """An abandoned repair cannot silently become accepted code on resume."""
    runner, _ = supervisor
    target = runner.state.profiles[0].plans[0].targets[0]
    attempt = Attempt(directory=runner.directory / "interrupted", repair_started=True)
    workspace = Workspace(runner.settings.repository, attempt.directory / "repair")
    workspace.capture()
    (runner.settings.repository / "source.py").write_text("incomplete repair\n")
    if kept_before_crash:
        workspace.finish(keep=True)
    target.attempts.append(attempt)
    target.status = "running"
    runner.reconcile()
    assert target.status == "failed"
    assert (runner.settings.repository / "source.py").read_text() == "developer edit\n"


def test_progress_includes_counts_and_retry_deadline(
    supervisor: tuple[Supervisor, FakeAudre],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Progress uses recorded activity and dates, including expected cooldown waits."""
    runner, transport = supervisor
    assert runner.run() == 0
    profile = runner.state.profiles[0]
    plan = profile.plans[0]
    target = plan.targets[0]
    attempt = target.attempts[0]
    assert attempt.run_id is not None
    run = transport.runs[attempt.run_id]
    run["latest_activity"] = {"message": "Waiting for site cooldown"}
    deadline = datetime.now(UTC) + timedelta(minutes=10)
    run["attempts"][0]["next_retry_at"] = deadline.isoformat()
    run["attempts"][0]["outcome"] = "retrying"
    with caplog.at_level(logging.INFO):
        runner.progress(profile, plan, target, attempt)
    assert "completed 2/2" in caplog.text
    assert "Waiting for site cooldown" in caplog.text
    assert "retry in" in caplog.text
    assert deadline.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z") in caplog.text


@pytest.mark.parametrize("has_activity", [False, True])
def test_progress_ignores_browser_pacing_and_finished_retry_deadlines(
    supervisor: tuple[Supervisor, FakeAudre],
    caplog: pytest.LogCaptureFixture,
    has_activity: bool,
) -> None:
    """Debug pacing cannot hide real observations or imply an ongoing wait."""
    runner, transport = supervisor
    assert runner.run() == 0
    profile = runner.state.profiles[0]
    plan = profile.plans[0]
    target = plan.targets[0]
    attempt = target.attempts[0]
    assert attempt.run_id is not None
    run = transport.runs[attempt.run_id]
    run["latest_event"] = {"message": "Browser pacing wait", "severity": "debug"}
    run["attempts"][0]["next_retry_at"] = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    if has_activity:
        run["latest_activity"] = {
            "message": "Collection progress",
            "occurred_at": (datetime.now(UTC) - timedelta(minutes=2)).isoformat(),
            "details": {
                "pass": "comments",
                "count_scope": "target_observed",
                "records": 505,
                "posts": 32,
                "comments": 272,
                "replies": 201,
            },
        }
    with caplog.at_level(logging.INFO):
        runner.progress(profile, plan, target, attempt)
    assert "Browser pacing" not in caplog.text
    assert "WAITING" not in caplog.text
    if has_activity:
        assert "pass: comments" in caplog.text
        assert "observed 505 records, 32 posts, 272 comments, 201 replies" in caplog.text
        assert "updated 2m 00s ago" in caplog.text
    else:
        assert "no recorded activity yet" in caplog.text


def test_repair_feed_shows_updates_and_validated_result(
    supervisor: tuple[Supervisor, FakeAudre], caplog: pytest.LogCaptureFixture
) -> None:
    """Raw final JSON stays in evidence while readable progress and the validated outcome appear."""
    runner, transport = supervisor
    transport.outcomes["a"] = ["failed", "succeeded"]
    final = json.dumps(
        {"outcome": "fixed", "summary": "Test diagnosis", "evidence": ["Probe verified"]}
    )
    transport.codex_events = (
        "\n".join(
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}})
            for text in ("Inspecting the failed operation", final)
        )
        + "\n"
    )
    with caplog.at_level(logging.INFO):
        assert runner.run() == 0
    assert "Inspecting the failed operation" in caplog.text
    assert '"outcome": "fixed"' not in caplog.text
    assert "FIXED: Test diagnosis" in caplog.text
    assert "Evidence: Fixture and login probe verified" in caplog.text
    assert "attempt 2/3" in caplog.text
    assert "2 profiles · 3 plans · 4 targets" in caplog.text
    assert "2 succeeded · 0 failed · 0 skipped · 0 unfinished" in caplog.text
    attempt = runner.state.profiles[0].plans[0].targets[0].attempts[0]
    assert (attempt.directory / "repair" / "codex.stdout").read_text() == transport.codex_events
