"""Discover configuration and bounded retained history for interactive completion."""

from __future__ import annotations

from collections.abc import Generator

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from itertools import islice
from pathlib import Path
from time import monotonic
from urllib.parse import quote

from cmd2 import Choices, CompletionItem
from pydantic import ValidationError
from sqlalchemy import URL, Select, exists, or_, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from audre.cli.options import InvocationOptions
from audre.config.loader import ConfigurationLoader
from audre.config.paths import PathResolver
from audre.diagnostics.reader import EventReader
from audre.domain.contracts import Outcome, Plan
from audre.domain.errors import ConfigurationError, ErrorCategory
from audre.domain.event_queries import EventQuery
from audre.sites.registry import Sites
from audre.storage.database import Database
from audre.storage.target_queries import TargetQueries
from audre.storage.tables import (
    AttemptEntityRow,
    AttemptRow,
    EventEntityRow,
    EventRow,
    EntityRow,
    RunRow,
    UserRow,
)


class CompletionCatalog:
    """Offer suggestions without initializing storage, loading secrets or contacting sites."""

    limit: int = 200
    event_limit: int = 500
    seconds: float = 0.2
    arrays: dict[str, str] = {
        "entity": "entities",
        "profile": "profiles",
        "plan": "plans",
        "site": "sites",
        "step": "steps",
        "operation": "operations",
        "category": "categories",
        "outcome": "outcomes",
    }

    def __init__(self, resolver: PathResolver, options: InvocationOptions) -> None:
        self.resolver: PathResolver = resolver
        self.options: InvocationOptions = options
        self.root: Path = resolver.absolute(
            options.directories.config_dir or resolver.defaults.config_dir
        )

    def choices(
        self, category: str, tokens: dict[str, list[str]], *, historical: bool = False
    ) -> Choices:
        """Combine current names with recent evidence, preserving useful partial results."""
        if category == "outcomes":
            return Choices.from_values(item.value for item in Outcome)
        if category == "categories":
            return Choices.from_values(item.value for item in ErrorCategory)
        values: dict[str, CompletionItem] = {}
        if not historical or not (tokens.get("run") or tokens.get("attempt")):
            for name in self.configured(category, tokens):
                values[name] = CompletionItem(name)
        if historical or category == "users":
            try:
                with self.session() as session:
                    items = (
                        self.stored_data(session, category, tokens)
                        if category in {"data_entities", "data_targets"}
                        else self.retained(session, category, self.request(category, tokens))
                    )
                    for item in items:
                        values[str(item.value)] = item
            except Exception:
                logging.getLogger(__name__).debug(
                    "Retained completion unavailable for %s", category
                )
        return Choices(items=list(values.values())[: self.limit])

    def stored_data(
        self, session: Session, category: str, tokens: dict[str, list[str]]
    ) -> Iterator[CompletionItem]:
        """Complete durable data scopes independently of configuration and event retention."""
        if category == "data_entities":
            statement = select(EntityRow.name).order_by(EntityRow.name).limit(self.limit)
        elif tokens.get("entity"):
            page = TargetQueries.choices(
                session,
                tokens["entity"][-1],
                search=tokens.get("target", [""])[-1],
                limit=self.limit,
            )
            for target in page.targets:
                yield CompletionItem(target, display_meta=page.names.get(target, ""))
            return
        else:
            return
        for name in session.scalars(statement):
            yield CompletionItem(name)

    def configured(self, category: str, tokens: dict[str, list[str]]) -> list[str]:
        """Narrow configured names through selected profiles, plans, entities and sites."""
        if category == "sites" and not any(
            tokens.get(key) for key in ("profile", "plan", "entity")
        ):
            return list(Sites.builtins().names())
        if category not in {"profiles", "plans", "entities", "sites", "steps", "targets"}:
            return []
        constrained = any(
            tokens.get(key)
            for key in ("profile", "plan", "entity", "site")
            if self.arrays[key] != category
        )
        if category in {"profiles", "plans", "entities"} and not constrained:
            return sorted(
                path.stem
                for path in islice((self.root / category).glob("*.toml"), self.limit)
                if path.is_file()
            )
        plans = self.configured_plans(category, tokens)
        if category == "profiles":
            return self.configured_profiles({plan.name for plan in plans})
        if category == "plans":
            return sorted(plan.name for plan in plans)
        if category == "entities":
            return sorted({entity for plan in plans for entity in plan.entities})
        if category == "sites":
            return sorted({site for plan in plans for site in plan.sites})
        if category == "targets":
            return sorted({target for plan in plans for target in plan.targets})
        return sorted({step.id for plan in plans for step in plan.steps})

    def configured_profiles(self, plans: set[str]) -> list[str]:
        """Find current profiles referencing any selected plan."""
        loader = ConfigurationLoader(self.root)
        names: list[str] = []
        for path in islice((self.root / "profiles").glob("*.toml"), self.limit):
            try:
                if plans & set(loader.profile(path.stem).plans):
                    names.append(path.stem)
            except ConfigurationError:
                continue
        return sorted(names)

    def configured_plans(self, category: str, tokens: dict[str, list[str]]) -> list[Plan]:
        """Read only bounded local configuration; malformed files do not block other choices."""
        loader = ConfigurationLoader(self.root)
        selected_plans = set(tokens.get("plan", [])) if category != "plans" else set()
        profiles = tokens.get("profile", []) if category != "profiles" else []
        profile_plans: set[str] = set()
        for profile in profiles:
            try:
                profile_plans.update(loader.profile(profile).plans)
            except ConfigurationError:
                continue
        plans: list[Plan] = []
        for path in islice((self.root / "plans").glob("*.toml"), self.limit):
            try:
                plan = loader.plan(path.stem)
            except ConfigurationError:
                continue
            if profiles and plan.name not in profile_plans:
                continue
            if selected_plans and plan.name not in selected_plans:
                continue
            if (
                category != "entities"
                and tokens.get("entity")
                and not set(tokens["entity"]) & set(plan.entities)
            ):
                continue
            if (
                category != "sites"
                and tokens.get("site")
                and not set(tokens["site"]) & set(plan.sites)
            ):
                continue
            plans.append(plan)
        return plans

    @classmethod
    def request(cls, category: str, tokens: dict[str, list[str]]) -> EventQuery:
        """Ignore the value being completed while retaining other already-entered selectors."""
        values: dict[str, object] = {
            plural: tokens[key]
            for key, plural in cls.arrays.items()
            if plural != category and tokens.get(key)
        }
        for key, plural in (("run", "runs"), ("attempt", "attempts")):
            if plural != category and tokens.get(key):
                values[f"{key}_id"] = tokens[key][-1]
        for key in ("since", "until"):
            if tokens.get(key):
                values[key] = datetime.fromisoformat(tokens[key][-1])
        values["severity"] = tokens.get("severity", ["debug"])[-1]
        try:
            return EventQuery.model_validate(values)
        except ValidationError as exc:
            raise ConfigurationError("Incomplete completion filters") from exc

    @contextmanager
    def session(self) -> Generator[Session]:
        """Open existing storage for SELECTs; cap local lock waits and SQLite query work."""
        if not (self.root / "audre.toml").is_file():
            raise ConfigurationError("Installation is not initialized")
        setup = self.resolver.resolve(self.options.directories)
        url = make_url(setup.paths.database_url(setup.settings))
        if url.get_backend_name() == "sqlite":
            path = url.database
            if not path or path == ":memory:" or not self.resolver.absolute(Path(path)).is_file():
                raise ConfigurationError("No existing completion database")
            url = URL.create(
                "sqlite",
                database=f"file:{quote(str(self.resolver.absolute(Path(path))), safe='/')}",
                query={"mode": "ro", "uri": "true"},
            )
        database = Database(url)
        try:
            with database.read() as session:
                connection = session.connection().connection.driver_connection
                if isinstance(connection, sqlite3.Connection):
                    connection.execute("PRAGMA busy_timeout=100")
                    connection.execute("PRAGMA query_only=ON")
                    deadline = monotonic() + self.seconds
                    connection.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
                try:
                    yield session
                finally:
                    if isinstance(connection, sqlite3.Connection):
                        connection.set_progress_handler(None, 0)
        finally:
            database.close()

    @staticmethod
    def attempts(request: EventQuery) -> Select[AttemptRow]:
        """Filter current execution rows even when diagnostic recording is disabled."""
        statement = select(AttemptRow).join(RunRow, RunRow.id == AttemptRow.run_id)
        for column, values in (
            (RunRow.profile, request.profiles),
            (AttemptRow.plan, request.plans),
            (AttemptRow.outcome, request.outcomes),
        ):
            if values:
                statement = statement.where(column.in_(values))
        if request.run_id:
            statement = statement.where(RunRow.id == str(request.run_id))
        if request.attempt_id:
            statement = statement.where(AttemptRow.id == str(request.attempt_id))
        if request.entities:
            statement = statement.where(
                exists(
                    select(AttemptEntityRow.attempt_id).where(
                        AttemptEntityRow.attempt_id == AttemptRow.id,
                        AttemptEntityRow.entity.in_(request.entities),
                    )
                )
            )
        if request.since:
            statement = statement.where(RunRow.started_at >= request.since)
        if request.until:
            statement = statement.where(RunRow.started_at < request.until)
        if request.sites or request.steps or request.operations or request.categories:
            statement = statement.where(
                AttemptRow.id.in_(
                    EventReader.statement(request, None).with_only_columns(EventRow.attempt_id)
                )
            )
        return statement

    def runs(self, request: EventQuery) -> Select[RunRow]:
        """Select recent runs while retaining executions with no recorded events."""
        runs = select(RunRow)
        if request.run_id:
            runs = runs.where(RunRow.id == str(request.run_id))
        if request.profiles:
            runs = runs.where(RunRow.profile.in_(request.profiles))
        if request.since:
            runs = runs.where(RunRow.started_at >= request.since)
        if request.until:
            runs = runs.where(RunRow.started_at < request.until)
        matching = RunRow.id.in_(self.attempts(request).with_only_columns(AttemptRow.run_id))
        if (
            request.attempt_id
            or request.plans
            or request.entities
            or request.sites
            or request.steps
            or request.operations
            or request.categories
        ):
            runs = runs.where(matching)
        elif request.outcomes:
            runs = runs.where(or_(matching, RunRow.outcome.in_(request.outcomes)))
        return runs.order_by(RunRow.started_at.desc(), RunRow.id).limit(self.limit)

    def retained(
        self, session: Session, category: str, request: EventQuery
    ) -> Iterator[CompletionItem]:
        """Read bounded recent identities and labels without loading event bodies or secrets."""
        if category == "users":
            for username in session.scalars(
                select(UserRow.username).order_by(UserRow.username).limit(self.limit)
            ):
                yield CompletionItem(username)
            return
        attempts = self.attempts(request)
        if category in {"runs", "profiles"}:
            for run in session.scalars(self.runs(request)):
                yield CompletionItem(
                    run.id if category == "runs" else run.profile,
                    display_meta=f"{run.profile} · {run.outcome} · {run.started_at.isoformat()}",
                )
            if category == "runs":
                return
        if category in {"attempts", "plans", "entities"}:
            if category == "entities":
                names = (
                    select(AttemptEntityRow.entity)
                    .where(
                        AttemptEntityRow.attempt_id.in_(
                            attempts.order_by(AttemptRow.started_at.desc())
                            .limit(self.limit)
                            .with_only_columns(AttemptRow.id)
                        )
                    )
                    .distinct()
                    .limit(self.limit)
                )
                for name in session.scalars(names):
                    yield CompletionItem(name)
            else:
                for attempt in session.scalars(
                    attempts.order_by(AttemptRow.started_at.desc(), AttemptRow.id).limit(self.limit)
                ):
                    yield CompletionItem(
                        attempt.id if category == "attempts" else attempt.plan,
                        display_meta=f"{attempt.plan} · {attempt.outcome} · {attempt.started_at.isoformat()}",
                    )
            if category == "attempts":
                return
        columns = {
            "profiles": EventRow.profile,
            "plans": EventRow.plan,
            "sites": EventRow.site,
            "steps": EventRow.step,
            "operations": EventRow.operation,
            "entities": EventEntityRow.entity,
        }
        column = columns.get(category)
        if column is None:
            return
        events = EventReader.statement(request, None)
        if category == "entities":
            events = events.join(EventEntityRow, EventEntityRow.event_id == EventRow.id)
        for name in session.scalars(
            events.with_only_columns(column)
            .where(column.is_not(None))
            .order_by(EventRow.id.desc())
            .limit(self.event_limit)
        ):
            yield CompletionItem(name)
