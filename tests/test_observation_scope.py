"""Verify shared remote boundaries before adding discovery and aggregation consumers."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from pathlib import Path

from audre.domain.errors import ConfigurationError
from audre.domain.target_queries import TargetIdentity, TargetQuery
from audre.storage.cursors import CursorCodec
from audre.storage.database import Database
from audre.storage.observation_scope import ObservationScope
from .test_retrieval_tracking import TrackingFixture


def test_scope_aliases_permissions_and_continuations(database: Database) -> None:
    """Resolve entity-local aliases and reject cross-account or changed-grant continuations."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection(empty=True))
    scope = ObservationScope(database, frozenset({"discussion"}), "alice:1")
    request = TargetQuery(entity="discussion")
    with database.read() as session:
        selected = scope.targets(
            session,
            [TargetIdentity(entity="discussion", target=fixture.scope.target.rstrip("/"))],
        )
        assert selected[0].target == fixture.scope.target
        with pytest.raises(ConfigurationError, match="access denied"):
            scope.targets(session, [TargetIdentity(entity="hidden", target="unknown")])
        token = CursorCodec.encode(scope.boundary(session, request, "test", None))
        assert scope.boundary(session, request, "test", token).horizon > 0
        for other in (
            ObservationScope(database, frozenset({"discussion"}), "bob:1"),
            ObservationScope(database, frozenset({"discussion", "other"}), "alice:1"),
            ObservationScope(database, frozenset({"discussion"}), "alice:2"),
        ):
            with pytest.raises(ConfigurationError, match="permissions"):
                other.boundary(session, request, "test", token)
        with pytest.raises(ConfigurationError, match="query"):
            scope.boundary(
                session, TargetQuery(entity="discussion", search="changed"), "test", token
            )
    with pytest.raises(ValidationError):
        TargetIdentity(entity="../hidden", target="unknown")


def test_continuation_cannot_cross_installations(database: Database, tmp_path: Path) -> None:
    """Identical grants and selections in a different installation do not validate a token."""
    request = TargetQuery(entity="discussion")
    with database.read() as session:
        token = CursorCodec.encode(
            ObservationScope(database).boundary(session, request, "test", None)
        )
    other = Database(f"sqlite:///{tmp_path / 'other.sqlite'}")
    try:
        other.upgrade()
        with other.read() as session:
            with pytest.raises(ConfigurationError, match="query"):
                ObservationScope(other).boundary(session, request, "test", token)
    finally:
        other.close()
