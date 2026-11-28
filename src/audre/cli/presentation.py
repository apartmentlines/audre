"""Render concise human summaries while keeping full values available in JSON mode."""

from __future__ import annotations

from collections.abc import Iterator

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
            publication = item.get("publication")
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

    @classmethod
    def lines(cls, data: JsonObject) -> Iterator[str]:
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
                yield from cls.plans(run.get("attempts"))
        elif "events" in data:
            events = list(cls.objects(data["events"]))
            if not events:
                yield "No matching events."
            for event in events:
                yield f"{event['id']}  {event['occurred_at']}  {event['severity']}  {event['operation']}: {event['message']}"
            if data.get("next_cursor"):
                yield f"Next cursor: {data['next_cursor']}"
            else:
                yield f"Next polling event ID: {data.get('next_after_event_id', 0)}"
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
