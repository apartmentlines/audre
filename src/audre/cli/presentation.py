"""Render concise human summaries while keeping full values available in JSON mode."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

from pydantic import JsonValue

from audre.domain.contracts import JsonObject


class HumanOutput:
    """Present useful account, execution and diagnostic values without framework representations."""

    @staticmethod
    def objects(value: JsonValue) -> Iterator[JsonObject]:
        """Read validated JSON object arrays without accepting unrelated scalar values."""
        if isinstance(value, list):
            yield from (item for item in value if isinstance(item, dict))

    @classmethod
    def plans(cls, value: JsonValue) -> Iterator[str]:
        """Summarize plan outcomes, including publication counts when the caller has them."""
        for item in cls.objects(value):
            attempt = item.get("attempt", item)
            if not isinstance(attempt, dict):
                continue
            text = f"  {attempt.get('plan')}: {attempt.get('outcome')}"
            if attempt.get("target"):
                text += f"; target {attempt['target']}"
            publication = item.get("publication_counts", item.get("publication"))
            if isinstance(publication, dict):
                text += (
                    " ("
                    + ", ".join(
                        f"{publication.get(name, 0)} {name}"
                        for name in ("inserted", "updated", "unchanged", "skipped")
                    )
                    + ")"
                )
            if attempt.get("next_retry_at"):
                text += f"; next retry {attempt['next_retry_at']}"
            if item.get("category"):
                text += f"; {item.get('message')}"
            yield text
            yield from cls.plans(item.get("targets"))

    @classmethod
    def lines(
        cls, data: JsonObject, *, detailed: bool = False, command_suffix: str = ""
    ) -> Iterator[str]:
        """Format structured list responses, retaining pagination handles for continued inspection."""
        if "run" in data:
            yield str(data.get("message", "Run completed"))
            yield from cls.plans(data.get("attempts"))
        elif "runs" in data:
            runs = list(cls.objects(data["runs"]))
            if not runs:
                yield "No matching runs."
            for run in runs:
                yield f"{run['id']}  {run['profile']}: {run['outcome']}  ({run['warning_count']} warnings, {run['error_count']} errors)"
                if detailed:
                    yield from cls.execution_details(run, "  ")
                    yield f"  Attempts: {run.get('attempt_count', 0)}"
                    yield from cls.activity(run, "  ")
                    for attempt in cls.objects(run.get("attempts")):
                        yield f"  {attempt.get('plan')}: {attempt.get('outcome')}"
                        yield f"    Attempt: {attempt.get('id')}"
                        if attempt.get("target"):
                            yield f"    Target: {attempt['target']}"
                        if attempt.get("parent_attempt_id"):
                            yield f"    Plan attempt: {attempt['parent_attempt_id']}"
                        counts = attempt.get("publication_counts")
                        if isinstance(counts, dict):
                            yield "    Published: " + ", ".join(
                                f"{counts.get(name, 0)} {name}"
                                for name in (
                                    "publications",
                                    "inserted",
                                    "updated",
                                    "unchanged",
                                    "skipped",
                                )
                            )
                        entities = attempt.get("entities")
                        yield f"    Entities: {', '.join(str(name) for name in entities) if isinstance(entities, list) else 'unknown'}"
                        yield from cls.execution_details(attempt, "    ")
                        yield f"    Recorded retries: {attempt.get('retry_count', 0)}"
                        if attempt.get("next_retry_at"):
                            yield f"    Next recorded retry: {attempt['next_retry_at']}"
                        yield from cls.activity(attempt, "    ")
                        yield f"    Logs: audre logs --attempt {attempt['id']}{command_suffix}"
                    yield f"  Logs: audre logs --run {run['id']}{command_suffix}"
                else:
                    yield from cls.plans(run.get("attempts"))
                for notice in cls.objects(run.get("notices")):
                    yield f"  Evidence notice ({notice.get('code')}): {notice.get('message')}"
        elif "users" in data:
            users = list(cls.objects(data["users"]))
            if not users:
                yield "No users."
            for user in users:
                entities = user.get("entities")
                grants = (
                    ", ".join(str(name) for name in entities) if isinstance(entities, list) else ""
                )
                yield f"{user['username']}: {grants or 'no entity grants'}"

    @staticmethod
    def execution_details(value: JsonObject, indent: str) -> Iterator[str]:
        """Display recorded boundaries and elapsed wall time with explicit missing values."""
        started, finished = value.get("started_at"), value.get("finished_at")
        yield f"{indent}Started: {started or 'unknown'}"
        yield f"{indent}Finished: {finished or 'not recorded'}"
        if isinstance(started, str):
            end = (
                datetime.fromisoformat(finished) if isinstance(finished, str) else datetime.now(UTC)
            )
            if finished or value.get("outcome") in {
                "pending",
                "running",
                "retrying",
                "awaiting_login",
            }:
                seconds = max(0, (end - datetime.fromisoformat(started)).total_seconds())
                yield f"{indent}Elapsed: {seconds:.1f}s"

    @staticmethod
    def activity(value: JsonObject, indent: str) -> Iterator[str]:
        """Label event-derived detail as retained evidence, never as proof of current activity."""
        latest = value.get("latest_event")
        if isinstance(latest, dict):
            context = " / ".join(str(latest[key]) for key in ("site", "step") if latest.get(key))
            yield f"{indent}Latest recorded activity: {latest.get('occurred_at')} · {latest.get('operation')}{' · ' + context if context else ''}"
            yield f"{indent}  {latest.get('message')}"
        else:
            yield f"{indent}No retained event evidence."
        error = value.get("latest_error")
        if isinstance(error, dict):
            yield f"{indent}Latest recorded error: {error.get('occurred_at')} · {error.get('category') or error.get('operation')}"
            yield f"{indent}  {error.get('message')}"
