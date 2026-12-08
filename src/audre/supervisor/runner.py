"""Run profile queues concurrently, advancing only after verified target publication."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
import logging
from pathlib import Path
import re
import sys
from threading import Event, RLock
from typing import Any

from audre.supervisor.models import Attempt, Plan, Profile, Settings, State, Target
from audre.supervisor.processes import Cancelled, LaunchGate, Processes
from audre.supervisor.repair import CodexRepair
from audre.supervisor.workspace import Workspace


class Supervisor:
    """Own queue decisions while delegating collection semantics to the AUDRE CLI."""

    def __init__(self, directory: Path, state: State) -> None:
        self.directory: Path = directory
        self.state: State = state
        self.settings: Settings = state.settings
        self.cancellation: Event = Event()
        self.lock: RLock = RLock()
        self.gate: LaunchGate = LaunchGate(self.cancellation)
        self.processes: Processes = Processes(self.cancellation, self.settings.progress_interval)
        self.codex: CodexRepair = CodexRepair(self.settings, self.processes)

    def save(self) -> None:
        """Atomically replace the shared ledger under the worker lock."""
        with self.lock:
            temporary = self.directory / "state.tmp"
            temporary.write_text(self.state.model_dump_json(indent=2) + "\n")
            temporary.replace(self.directory / "state.json")

    def command(self, arguments: list[str]) -> list[str]:
        """Use the active editable environment and fixed installation paths."""
        return [sys.executable, "-m", "audre", *arguments, *self.settings.invocation()]

    def query(self, arguments: list[str], directory: Path, name: str) -> dict[str, Any]:
        """Retain CLI evidence and tolerate brief maintenance contention on reads."""
        code = -1
        for retry in range(3):
            code = self.processes.run(
                self.command(arguments),
                directory,
                name,
                cwd=self.settings.repository,
            )
            envelope = json.loads((directory / f"{name}.stdout").read_text())
            if (
                code == 0
                and envelope.get("status") == "success"
                and envelope.get("schema_version") == 1
            ):
                data = envelope["data"]
                if not isinstance(data, dict):
                    raise ValueError(f"Invalid {name} response; evidence: {directory}")
                return data
            if retry == 2 or "ownership_unavailable" not in json.dumps(envelope):
                break
            if self.cancellation.wait(1):
                raise Cancelled("Supervisor stopped")
        raise RuntimeError(f"AUDRE {name} failed (exit {code}); evidence: {directory}")

    def prepare(self, *, resume: bool) -> None:
        """Validate all profiles before collection and compare scope when resuming."""
        profiles: list[Profile] = []
        for index, name in enumerate(self.settings.profiles):
            directory = self.directory / f"profile-{index + 1:02d}"
            data = self.query(["config", "profiles", name], directory, "profile")
            configuration = data["items"][0]
            plans: list[Plan] = []
            for number, plan_name in enumerate(configuration["plans"]):
                plan_configuration = self.query(
                    ["config", "plans", plan_name],
                    directory,
                    f"plan-{number + 1:02d}",
                )["items"][0]
                targets = plan_configuration["targets"]
                if not targets:
                    raise ValueError(f"Plan {plan_name} has no configured targets to supervise")
                plans.append(
                    Plan(
                        name=plan_name,
                        configuration=plan_configuration,
                        targets=[Target(value=value) for value in targets],
                    )
                )
            if not plans:
                raise ValueError(f"Profile {name} has no configured plans")
            self.query(["validate", name], directory, "validation")
            profiles.append(Profile(name=name, configuration=configuration, plans=plans))
        if resume:
            old_scope = [
                (profile.configuration, [plan.configuration for plan in profile.plans])
                for profile in self.state.profiles
            ]
            new_scope = [
                (profile.configuration, [plan.configuration for plan in profile.plans])
                for profile in profiles
            ]
            if old_scope != new_scope:
                raise ValueError(
                    "Configured profiles/plans changed; start a new supervisor execution"
                )
            self.reconcile()
        else:
            self.state.profiles = profiles
        self.save()

    def status(self, attempt: Attempt, name: str = "status") -> dict[str, Any]:
        """Select one exact run; never rely on a concurrent installation's latest run."""
        if attempt.run_id is None:
            raise RuntimeError("Collection did not provide a run ID")
        runs = self.query(["status", "--run", attempt.run_id], attempt.directory, name)["runs"]
        if len(runs) != 1 or runs[0]["id"] != attempt.run_id:
            raise RuntimeError(f"Missing or ambiguous run: {attempt.run_id}")
        return runs[0]

    @staticmethod
    def discover_run(attempt: Attempt) -> None:
        """Recover the promptly emitted run ID even when the final envelope is missing."""
        path = attempt.directory / "collection.stderr"
        if attempt.run_id is None and path.exists():
            with path.open() as stream:
                for _ in range(20):
                    match = re.fullmatch(r"Run ([a-f0-9-]{36})\n?", stream.readline())
                    if match:
                        attempt.run_id = match[1]
                        return

    def progress(self, profile: Profile, plan: Plan, target: Target, attempt: Attempt) -> None:
        """Show queue counts and recorded activity without treating observation failure as death."""
        self.discover_run(attempt)
        self.save()
        completed = sum(item.status == "succeeded" for item in plan.targets)
        number = plan.targets.index(target) + 1
        elapsed = (datetime.now(UTC) - attempt.started_at).total_seconds()
        activity = "starting"
        if attempt.run_id:
            try:
                run = self.status(attempt, "progress")
                event = run.get("latest_event") or {}
                deadlines = [
                    item["next_retry_at"] for item in run["attempts"] if item.get("next_retry_at")
                ]
                activity = f"{run['outcome']}; {event.get('message', '')}"
                if deadlines:
                    activity += f"; next retry {max(deadlines)}"
            except Cancelled:
                raise
            except Exception as exc:
                activity = f"observation unavailable ({exc}); process still monitored"
        logging.info(
            f"{profile.name}/{plan.name}: target {number}/{len(plan.targets)}, "
            + f"completed {completed}/{len(plan.targets)}, elapsed {elapsed:.0f}s; {activity}"
        )

    def verify(self, profile: Profile, plan: Plan, target: Target, attempt: Attempt) -> None:
        """Require the expected successful execution and consistent published membership."""
        run = self.status(attempt)
        selected = [item for item in run["attempts"] if item.get("target") is not None]
        if run["profile"] != profile.name or run["outcome"] != "succeeded" or len(selected) != 1:
            raise RuntimeError("Run did not succeed with exactly the selected profile and target")
        item = selected[0]
        if (
            item["plan"] != plan.name
            or item["target"] != target.value
            or item["outcome"] != "succeeded"
        ):
            raise RuntimeError("Selected target did not succeed with the expected scope")
        counts = item["publication_counts"]
        if counts["publications"] < 1:
            raise RuntimeError("Successful target has no publication evidence")
        records = self.query(
            ["records", "--run", str(attempt.run_id), "--limit", "5"],
            attempt.directory,
            "records",
        )
        expected = sum(counts[key] for key in ("inserted", "updated", "unchanged"))
        if records["total_matches"] != expected or len(records["records"]) != min(expected, 5):
            raise RuntimeError("Published record membership does not match publication counts")
        canonical = {(entry["entity"], entry["target"]) for entry in records["target_metadata"]}
        for entry in records["records"]:
            record = entry["record"]
            if (
                record["entity"] not in item["entities"]
                or (record["entity"], record["target"]) not in canonical
                or not record["source_identity"]
                or not record["retrieved_at"]
                or (record["parent_status"] == "resolved" and record["parent_id"] is None)
            ):
                raise RuntimeError(
                    "Published record sample has inconsistent provenance or ancestry"
                )
        (attempt.directory / "verified.json").write_text(
            json.dumps(
                {
                    "run_id": attempt.run_id,
                    "publication_counts": counts,
                    "records_sampled": len(records["records"]),
                    "total_records": expected,
                },
                indent=2,
            )
            + "\n"
        )

    def reconcile(self) -> None:
        """Refuse live owners and reconcile interrupted collection or repair before any launch."""
        if self.state.fatal_error:
            raise RuntimeError(self.state.fatal_error)
        for path in self.directory.rglob("*.pid"):
            exit_path = path.with_suffix(".exit")
            if not exit_path.exists() and self.processes.alive(int(path.read_text())):
                raise RuntimeError(
                    f"Recorded process may still be active: {path.read_text()}; {path}"
                )
        for profile in self.state.profiles:
            for plan in profile.plans:
                for target in plan.targets:
                    if target.status != "running":
                        continue
                    attempt = target.attempts[-1]
                    self.discover_run(attempt)
                    repair_directory = attempt.directory / "repair"
                    if attempt.repair_started and (
                        not attempt.repair_finished or attempt.repair is None
                    ):
                        workspace = Workspace(self.settings.repository, repair_directory)
                        marker = repair_directory / "finished"
                        restored = marker.exists() and marker.read_text().strip() == "restored"
                        if (repair_directory / "snapshot.json").exists() and not restored:
                            workspace.finish(keep=False)
                        attempt.repair_finished = True
                        target.status = "failed"
                        target.error = "Repair interrupted; inspect evidence before a new execution"
                        continue
                    if attempt.repair is not None:
                        continue
                    if attempt.run_id is None:
                        target.status = "failed"
                        target.error = (
                            "Interrupted launch has no run ID; manual reconciliation required"
                        )
                        continue
                    run = self.status(attempt, "reconciled-status")
                    if run.get("finished_at") is None:
                        raise RuntimeError(
                            f"Run {attempt.run_id} is still active; resume after it exits"
                        )
                    try:
                        if run["outcome"] != "succeeded":
                            raise RuntimeError(f"Interrupted target ended {run['outcome']}")
                        self.verify(profile, plan, target, attempt)
                        target.status = "succeeded"
                    except (RuntimeError, ValueError, KeyError) as exc:
                        attempt.error = str(exc)
        self.save()

    def collect(self, profile: Profile, plan: Plan, target: Target, attempt: Attempt) -> None:
        """Launch one target and await terminal process state before verification."""

        def started(pid: int) -> None:
            """Persist process ownership immediately after spawn."""
            attempt.pid = pid
            self.save()

        attempt.exit_code = self.processes.run(
            self.command(["run", profile.name, "--plan", plan.name, "--target", target.value]),
            attempt.directory,
            "collection",
            cwd=self.settings.repository,
            timeout=None,
            gate=self.gate,
            started=started,
            progress=lambda: self.progress(profile, plan, target, attempt),
        )
        self.discover_run(attempt)
        envelope = json.loads((attempt.directory / "collection.stdout").read_text())
        final_id = envelope.get("data", {}).get("run", {}).get("id", {}).get("value")
        if attempt.run_id and final_id and attempt.run_id != final_id:
            raise RuntimeError("Collection result contradicts its recorded run ID")
        attempt.run_id = attempt.run_id or final_id
        self.save()
        if (
            attempt.exit_code != 0
            or envelope.get("schema_version") != 1
            or envelope.get("status") != "succeeded"
            or envelope.get("data", {}).get("run", {}).get("outcome") != "succeeded"
        ):
            raise RuntimeError(
                f"Collection exited {attempt.exit_code}; inspect {attempt.directory}"
            )
        self.verify(profile, plan, target, attempt)

    def failure_evidence(self, attempt: Attempt) -> dict[str, Any]:
        """Export every failed execution, including the final exhausted attempt."""
        directory = attempt.directory / "repair"
        directory.mkdir(mode=0o700, exist_ok=True)
        saved = directory / "evidence.json"
        if saved.exists():
            return json.loads(saved.read_text())
        evidence: dict[str, Any] = {}
        if attempt.run_id:
            for arguments, name in (
                (["status", "--run", attempt.run_id], "failed-status"),
                (["diagnostics", "export", attempt.run_id], "diagnostics"),
            ):
                try:
                    evidence[name] = self.query(arguments, directory, name)
                except Cancelled:
                    raise
                except Exception as exc:
                    evidence[name] = {"unavailable": str(exc)}
            try:
                code = self.processes.run(
                    self.command(
                        ["logs", "--run", attempt.run_id, "--severity", "debug", "--tail", "all"]
                    ),
                    directory,
                    "logs",
                    cwd=self.settings.repository,
                )
                evidence["logs_exit_code"] = code
            except Cancelled:
                raise
            except Exception as exc:
                evidence["logs"] = {"unavailable": str(exc)}
        saved.write_text(json.dumps(evidence, indent=2) + "\n")
        return evidence

    def repair(self, profile: Profile, plan: Plan, target: Target, attempt: Attempt) -> bool:
        """Serialize repair and require a valid retry decision."""
        evidence = self.failure_evidence(attempt)
        directory = attempt.directory / "repair"
        context = {
            "profile": profile.name,
            "plan": plan.name,
            "target": target.value,
            "attempt": len(target.attempts),
            "run_id": attempt.run_id,
            "failure": attempt.error,
            "evidence_directory": str(attempt.directory),
            "repair_directory": str(directory),
            "evidence": evidence,
            "installation_arguments": self.settings.invocation(),
            "python": sys.executable,
            "previous_attempts": [item.model_dump(mode="json") for item in target.attempts],
        }
        logging.warning(f"{profile.name}/{plan.name}: repairing {target.value}; {directory}")
        with self.gate.repair():
            workspace = Workspace(self.settings.repository, directory)
            workspace.capture()
            attempt.repair_started = True
            self.save()
            keep = False
            try:
                attempt.repair = self.codex.run(directory, context)
                keep = attempt.repair.outcome == "fixed"
                delay = self.settings.retry_delay if attempt.repair.outcome == "healthy" else 0
                attempt.retry_at = datetime.now(UTC) + timedelta(seconds=delay)
            finally:
                try:
                    workspace.finish(keep=keep)
                except Exception as exc:
                    self.state.fatal_error = f"Repair workspace could not be reconciled: {exc}"
                    self.cancellation.set()
                    self.save()
                    raise
                attempt.repair_finished = True
                self.save()
        result = attempt.repair
        if result.outcome == "failed":
            target.error = result.summary
            return False
        logging.info(f"{profile.name}/{plan.name}: {result.outcome}: {result.summary}")
        self.save()
        return True

    def run_target(self, profile: Profile, plan: Plan, target: Target, directory: Path) -> None:
        """Bound target executions independently of AUDRE's internal read retries."""
        while not self.cancellation.is_set():
            if target.attempts and target.status == "running":
                previous = target.attempts[-1]
                if previous.repair is None:
                    self.failure_evidence(previous)
                    if len(target.attempts) >= self.settings.max_attempts:
                        target.error = (
                            f"Exhausted {self.settings.max_attempts} runs: {previous.error}"
                        )
                        break
                    if not self.repair(profile, plan, target, previous):
                        break
                elif previous.repair.outcome == "failed":
                    target.error = previous.repair.summary
                    break
                if previous.retry_at:
                    while (seconds := (previous.retry_at - datetime.now(UTC)).total_seconds()) > 0:
                        logging.info(
                            f"{profile.name}/{plan.name}: retry at {previous.retry_at.isoformat()}"
                        )
                        if self.cancellation.wait(min(seconds, self.settings.progress_interval)):
                            raise Cancelled("Supervisor stopped")
            if len(target.attempts) >= self.settings.max_attempts:
                target.error = f"Target exhausted {self.settings.max_attempts} executions"
                break
            attempt = Attempt(directory=directory / f"attempt-{len(target.attempts) + 1:02d}")
            with self.lock:
                target.attempts.append(attempt)
                target.status = "running"
                self.save()
            logging.info(
                f"{profile.name}/{plan.name}: "
                + f"starting {plan.targets.index(target) + 1}/{len(plan.targets)}: {target.value}"
            )
            try:
                self.collect(profile, plan, target, attempt)
                target.status = "succeeded"
                self.save()
                completed = sum(item.status == "succeeded" for item in plan.targets)
                logging.info(
                    f"{profile.name}/{plan.name}: verified {completed}/{len(plan.targets)}; "
                    + f"run {attempt.run_id}"
                )
                return
            except Cancelled:
                raise
            except Exception as exc:
                self.discover_run(attempt)
                attempt.error = str(exc)
                self.save()
                logging.warning(f"{profile.name}/{plan.name}: target failed: {exc}")
        if self.cancellation.is_set():
            raise Cancelled("Supervisor stopped")
        target.status = "failed"
        self.save()

    def run_profile(self, index: int, profile: Profile) -> None:
        """Run plans and targets serially; one failed plan does not discard later plans."""
        for plan_number, plan in enumerate(profile.plans, 1):
            failed = False
            for number, target in enumerate(plan.targets, 1):
                if self.cancellation.is_set():
                    return
                if failed:
                    target.status = "skipped"
                    self.save()
                    continue
                if target.status not in {"succeeded", "failed", "skipped"}:
                    directory = (
                        self.directory
                        / f"profile-{index + 1:02d}"
                        / f"plan-{plan_number:02d}"
                        / f"target-{number:03d}"
                    )
                    try:
                        self.run_target(profile, plan, target, directory)
                    except Cancelled:
                        return
                    except Exception as exc:
                        target.status = "failed"
                        target.error = f"Repair/supervision failed: {exc}"
                        logging.exception(f"{profile.name}/{plan.name}: {target.error}")
                        self.save()
                failed = target.status == "failed"
                if failed:
                    logging.error(
                        f"{profile.name}/{plan.name}: stopped at {target.value}: {target.error}"
                    )

    def run(self) -> int:
        """Join all profile workers and return a nonzero status for any incomplete plan."""
        with ThreadPoolExecutor(
            max_workers=len(self.state.profiles), thread_name_prefix="audre-profile"
        ) as executor:
            futures = [
                executor.submit(self.run_profile, index, profile)
                for index, profile in enumerate(self.state.profiles)
            ]
            try:
                for future in futures:
                    future.result()
            except BaseException:
                self.cancellation.set()
                raise
        self.save()
        success = True
        for profile in self.state.profiles:
            for plan in profile.plans:
                completed = sum(target.status == "succeeded" for target in plan.targets)
                success &= completed == len(plan.targets)
                logging.info(
                    f"Final {profile.name}/{plan.name}: completed {completed}/{len(plan.targets)}"
                )
        logging.info(f"Supervisor evidence: {self.directory}")
        if self.state.fatal_error:
            logging.error(self.state.fatal_error)
            return 1
        return 130 if self.cancellation.is_set() else 0 if success else 1
