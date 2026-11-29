"""Bind immutable execution ownership to events without leaking worker context."""

from __future__ import annotations

from dataclasses import dataclass, replace

from audre.domain.contracts import AttemptId, Event, RunId
from audre.domain.errors import AudreError
from audre.domain.interfaces import EventSink


@dataclass(frozen=True)
class EventContext:
    """Carry explicit execution context across worker and operation boundaries."""

    run_id: RunId | None = None
    attempt_id: AttemptId | None = None
    profile: str | None = None
    plan: str | None = None
    step: str | None = None
    site: str | None = None
    entities: tuple[str, ...] = ()

    def apply(self, event: Event) -> Event:
        """Fill omitted context and reject conflicting ownership or entity scope."""
        fields = event.model_dump()
        for name in ("run_id", "attempt_id", "profile", "plan", "step", "site"):
            expected = getattr(self, name)
            actual = getattr(event, name)
            if expected is not None:
                if actual is not None and actual != expected:
                    raise AudreError(f"Event {name} belongs to a different execution scope")
                fields[name] = expected
        if self.entities and set(event.entities) - set(self.entities):
            raise AudreError("Event references an undeclared entity")
        fields["entities"] = event.entities or list(self.entities)
        return Event.model_validate(fields)

    def bind(self, **values: object) -> EventContext:
        """Derive a narrower context without mutating the parent.

        :raises AudreError: If an existing identity is replaced inconsistently.
        """
        for name in ("run_id", "attempt_id", "profile", "plan"):
            current = getattr(self, name)
            if current is not None and name in values and values[name] != current:
                raise AudreError(f"Cannot replace bound event {name}")
        return replace(self, **values)


@dataclass(frozen=True)
class BoundEvents:
    """Attach explicit scope before passing events to the canonical store."""

    destination: EventSink
    context: EventContext

    def emit(self, event: Event) -> None:
        """Validate context and emit once through the destination sink."""
        self.destination.emit(self.context.apply(event))
