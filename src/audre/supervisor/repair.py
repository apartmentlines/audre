"""Invoke the configured Codex profile with a strict final-result contract."""

from __future__ import annotations

from importlib.resources import files
import json
import logging
from pathlib import Path
from typing import Any

from audre.supervisor.models import RepairResult, Settings
from audre.supervisor.processes import Processes


class CodexRepair:
    """Consume Codex events for progress and validate only its separate final response."""

    def __init__(self, settings: Settings, processes: Processes) -> None:
        self.settings: Settings = settings
        self.processes: Processes = processes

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

        def progress() -> None:
            """Read only complete JSONL events and report concise agent messages."""
            nonlocal offset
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
                            logging.info(f"Repair {context['profile']}: {item.get('text', '')}")
            logging.info(f"Repair {context['profile']} active; evidence: {directory}")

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
        progress()
        return RepairResult.model_validate_json(result.read_text())
