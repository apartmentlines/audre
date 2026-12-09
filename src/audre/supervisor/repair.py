"""Invoke the configured Codex profile with a strict final-result contract."""

from __future__ import annotations

from importlib.resources import files
import json
from pathlib import Path
import time
from typing import Any

from pydantic import ValidationError

from audre.supervisor.models import RepairResult, Settings
from audre.supervisor.output import Feed
from audre.supervisor.processes import Processes


class CodexRepair:
    """Consume Codex events for progress and validate only its separate final response."""

    def __init__(self, settings: Settings, processes: Processes) -> None:
        self.settings: Settings = settings
        self.processes: Processes = processes

    @staticmethod
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        """Decode an object only when every key occurs once.

        :raises ValueError: If an object contains duplicate keys.
        """
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Duplicate JSON object key")
            value[key] = item
        return value

    def read_response(self, path: Path) -> RepairResult:
        """Validate the complete final response while retaining its original evidence.

        :param path: File containing the final Codex message.
        :return: A strictly validated repair decision.
        :raises RuntimeError: If reading, JSON decoding, or schema validation fails.
        """
        try:
            response = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise RuntimeError(f"Cannot read Codex repair response: {path}") from exc
        try:
            value = json.loads(response, object_pairs_hook=self.unique_object)
        except ValueError as exc:
            raise RuntimeError(
                f"Invalid JSON or duplicate object keys in Codex repair response: {path}"
            ) from exc
        try:
            return RepairResult.model_validate(value)
        except ValidationError as exc:
            raise RuntimeError(f"Codex repair response does not match schema: {path}") from exc

    def run(self, directory: Path, context: dict[str, Any]) -> RepairResult:
        """Run one bounded repair without retrying protocol or transport failures."""
        schema = directory / "response-schema.json"
        schema.write_text(json.dumps(RepairResult.model_json_schema(), indent=2) + "\n")
        prompt = directory / "prompt.txt"
        template = files("audre.supervisor").joinpath("repair_prompt.txt").read_text()
        prompt.write_text(template + "\nContext JSON:\n" + json.dumps(context, indent=2))
        result = directory / "response.json"
        if result.exists():
            raise RuntimeError(f"Refusing stale Codex response: {result}")
        offset = 0
        started = time.monotonic()

        def progress(*, heartbeat: bool = True) -> None:
            """Read only complete JSONL events and report concise agent messages."""
            nonlocal offset
            reported = False
            stream = directory / "codex.stdout"
            with stream.open() as events:
                events.seek(offset)
                while line := events.readline():
                    if not line.endswith("\n"):
                        break
                    offset = events.tell()
                    event = json.loads(line)
                    if event.get("type") in {"turn.failed", "error"}:
                        raise RuntimeError(f"Codex reported a failed event; inspect {stream}")
                    if event.get("type") == "item.completed":
                        item = event.get("item", {})
                        if item.get("type") == "agent_message":
                            message = item.get("text", "").strip()
                            if (
                                message
                                and item.get("phase") != "final_answer"
                                and not message.startswith(("{", "```"))
                            ):
                                Feed.event(
                                    "REPAIR",
                                    f"Agent update · {Feed.duration(time.monotonic() - started)}",
                                    profile=context["profile"],
                                    plan=context["plan"],
                                    details=message,
                                )
                                reported = True
            if heartbeat and not reported:
                Feed.event(
                    "REPAIR",
                    f"Agent active · {Feed.duration(time.monotonic() - started)}",
                    profile=context["profile"],
                    plan=context["plan"],
                )

        code = self.processes.run(
            [
                "codex",
                "exec",
                "--profile",
                self.settings.codex_profile,
                "--cd",
                str(self.settings.repository),
                "--add-dir",
                str(directory),
                "--json",
                "--output-schema",
                str(schema),
                "--output-last-message",
                str(result),
                "-",
            ],
            directory,
            "codex",
            cwd=self.settings.repository,
            timeout=self.settings.repair_timeout,
            progress=progress,
            stdin=prompt,
        )
        if code != 0:
            raise RuntimeError(f"Codex exited {code}; evidence: {directory}")
        progress(heartbeat=False)
        return self.read_response(result)
