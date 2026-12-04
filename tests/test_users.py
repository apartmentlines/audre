"""Verify account enrollment, current grants and revocation over real entity data."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from audre.config.initialize import Initializer
from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import AttemptId, CollectedRecord, Event, RunId
from audre.domain.errors import ConfigurationError
from audre.domain.queries import RecordQuery
from audre.domain.event_queries import EventQuery, StatusPageQuery
from audre.storage.database import Database
from audre.storage.publication import PublicationContext, Publisher
from audre.storage.tables import (
    EventRow,
    OAuthClientRow,
    OAuthCodeRow,
    OAuthTokenRow,
    RecordRow,
    UserRow,
)
from audre.users.observation import AuthorizedObservation
from audre.users.service import AuthorizationDenied, Principal, UserService

PASSWORD = "test-private-password-123"


class AccountFixture:
    """Prepare two configured entity namespaces, accounts and published hierarchies."""

    def __init__(self, database: Database, tmp_path: Path) -> None:
        result = Initializer().initialize()
        self.database: Database = database
        self.service: UserService = UserService(database, Path(result.paths["config"]))
        self.observation: AuthorizedObservation = AuthorizedObservation(self.service, tmp_path)
        self.service.add("alice", PASSWORD)
        self.service.add("bob", PASSWORD)
        alice = self.service.authenticate("alice", PASSWORD)
        bob = self.service.authenticate("bob", PASSWORD)
        assert alice is not None and bob is not None
        self.alice: Principal = alice
        self.bob: Principal = bob

    def publish(self, entity_name: str, *, unavailable_parent: bool = False) -> int:
        """Publish a root and child using the complete generated entity contract."""
        entity = self.service.entities.load(entity_name)
        now = datetime.now(UTC)
        records = [
            CollectedRecord(
                entity=entity_name,
                source_identity='["target","post","root"]',
                target="target",
                retrieved_at=now,
                schema_version=entity.schema_version,
                payload={
                    "id": "root",
                    "node_type": "post",
                    "kind": "post",
                    "content": f"{entity_name} root",
                },
            ),
            CollectedRecord(
                entity=entity_name,
                source_identity='["target","comment","child"]',
                source_parent_identity='["target","post","root"]',
                target="target",
                retrieved_at=now,
                schema_version=entity.schema_version,
                payload={
                    "id": "child",
                    "node_type": "comment",
                    "kind": "comment",
                    "content": f"{entity_name} child",
                },
            ),
        ]
        if unavailable_parent:
            records[1] = records[1].model_copy(
                update={
                    "source_parent_identity": '["target","comment","missing"]',
                    "source_root_identity": records[0].source_identity,
                    "parent_unavailable_reason": "removed",
                    "parent_verified_at": now,
                    "payload": records[1].payload | {"kind": "reply"},
                }
            )
        result = Publisher(self.database).publish(
            records,
            {entity_name: entity},
            PublicationContext(
                run_id=RunId(value=uuid4()),
                attempt_id=AttemptId(value=uuid4()),
                profile="shared",
                plan="collect",
            ),
            now,
        )
        return result.record_ids[1]


@pytest.fixture
def accounts(database: Database, tmp_path: Path) -> AccountFixture:
    """Use real Argon2 hashes and a migrated isolated SQLite database."""
    return AccountFixture(database, tmp_path)


@pytest.mark.parametrize(
    ("username", "normalized"),
    [
        ("Alice", "alice"),
        ("Alice+Alerts@Example.COM", "alice+alerts@example.com"),
        ("!#$%&'*+-/=?^_`{|}~@example.com", "!#$%&'*+-/=?^_`{|}~@example.com"),
        ('"Alice Smith"@example.com', '"alice smith"@example.com'),
        (r'"Alice\"Smith"@[IPv6:2001:db8::1]', r'"alice\"smith"@[ipv6:2001:db8::1]'),
        ("用户@例子.测试", "用户@例子.测试"),
        ("A" * 100, "a" * 100),
    ],
)
def test_username_characters(username: str, normalized: str) -> None:
    """Accept email punctuation, quoted local parts and international account names."""
    assert UserService.normalize_username(username) == normalized


@pytest.mark.parametrize(
    "username",
    [
        "",
        " ",
        " alice",
        "alice ",
        "a\nb",
        "a\rb",
        "a\tb",
        "a\x00b",
        "a\x1bb",
        "a\x7fb",
        "a\u200bb",
        "a" * 101,
        "İ" * 100,
    ],
)
def test_invalid_username(username: str) -> None:
    """Reject blank, invisible, padded or oversized normalized account names."""
    with pytest.raises(ConfigurationError, match="Username"):
        UserService.normalize_username(username)


@pytest.mark.parametrize(
    "username",
    [
        "Alice+Alerts@Example.COM",
        "!#$%&'*+-/=?^_`{|}~@example.com",
        '"Alice Smith"@example.com',
        "用户@例子.测试",
    ],
)
def test_email_username_account_lifecycle(accounts: AccountFixture, username: str) -> None:
    """Use email-style names for enrollment, login, grants, password changes and deletion."""
    service = accounts.service
    user = service.add(username, PASSWORD)
    assert user.username == username.lower()
    principal = service.authenticate(username, PASSWORD)
    assert principal is not None and principal.user_id == user.id
    assert service.authenticate(username.lower(), PASSWORD) == principal
    with pytest.raises(ConfigurationError, match="already exists"):
        service.add(username.lower(), PASSWORD)
    service.grant(username, "reddit_subreddits")
    assert service.permissions(principal) == frozenset({"reddit_subreddits"})
    service.revoke(username, "reddit_subreddits")
    assert service.permissions(principal) == frozenset()
    service.change_password(username, "replacement-private-password")
    assert service.authenticate(username, PASSWORD) is None
    assert service.authenticate(username, "replacement-private-password") is not None
    service.delete(username)
    assert service.authenticate(username, "replacement-private-password") is None
    assert user.id not in {item.id for item in service.list()}


def test_create_no_grants_hashing_and_duplicates(accounts: AccountFixture) -> None:
    """Fresh users have no implicit entity access, and duplicate enrollment changes nothing."""
    users = accounts.service.list()
    assert [user.username for user in users] == ["alice", "bob"]
    assert all(not user.entities for user in users)
    assert not accounts.observation.records(accounts.alice, RecordQuery()).records
    with accounts.database.read() as session:
        row = session.get(UserRow, str(accounts.alice.user_id))
        assert row is not None and row.password_hash.startswith("$argon2id$")
        assert PASSWORD not in row.password_hash
    with pytest.raises(ConfigurationError, match="already exists"):
        accounts.service.add("ALICE", "different-private-password")
    assert accounts.service.authenticate("Alice", PASSWORD) == accounts.alice
    assert accounts.service.authenticate("alice", "wrong password") is None
    assert accounts.service.authenticate("missing", PASSWORD) is None
    assert PASSWORD not in str(users)


def test_precollection_grants_and_schema_isolation(accounts: AccountFixture) -> None:
    """Configured entities are grantable before publication, with no dummy records."""
    accounts.service.grant("alice", "facebook_groups")
    accounts.service.grant("alice", "facebook_groups")
    accounts.service.grant("bob", "reddit_subreddits")
    with accounts.database.read() as session:
        assert session.scalar(select(func.count()).select_from(RecordRow)) == 0
    schemas = accounts.observation.schemas(accounts.alice, [])
    assert [schema["entity"] for schema in schemas] == ["facebook_groups"]
    with pytest.raises(AuthorizationDenied):
        accounts.observation.schemas(accounts.alice, ["reddit_subreddits"])
    with pytest.raises(ConfigurationError):
        accounts.service.grant("alice", "nonexistent")
    with pytest.raises(ConfigurationError):
        accounts.service.grant("unknown-user", "facebook_groups")


def test_records_ancestors_counts_and_profile_do_not_confer_access(
    accounts: AccountFixture,
) -> None:
    """Two users collecting through the same profile still see only their granted entities."""
    accounts.service.grant("alice", "facebook_groups")
    accounts.service.grant("bob", "reddit_subreddits")
    facebook_child = accounts.publish("facebook_groups")
    reddit_child = accounts.publish("reddit_subreddits")
    alice = accounts.observation.records(
        accounts.alice, RecordQuery(profile="shared", mode="new_in_context")
    )
    bob = accounts.observation.records(
        accounts.bob, RecordQuery(profile="shared", mode="new_in_context")
    )
    assert alice.total_matches == bob.total_matches == 2
    assert {row.record.entity for row in alice.records} == {"facebook_groups"}
    assert {row.record.entity for row in bob.records} == {"reddit_subreddits"}
    chain = accounts.observation.records(
        accounts.alice, RecordQuery(record_ids=[facebook_child], mode="new_in_context")
    )
    assert len(chain.records) == 2 and chain.total_matches == 1
    hidden = accounts.observation.records(
        accounts.alice, RecordQuery(record_ids=[reddit_child], mode="new_in_context")
    )
    assert hidden.total_matches == 0 and hidden.records == [] and hidden.schemas == []
    with pytest.raises(AuthorizationDenied):
        accounts.observation.records(accounts.alice, RecordQuery(entities=["reddit_subreddits"]))


def test_unavailable_ancestor_metadata_obeys_entity_authorization(accounts: AccountFixture) -> None:
    """Root references, missing-parent evidence and counts remain private to the permitted entity."""
    accounts.service.grant("alice", "reddit_subreddits")
    accounts.service.grant("bob", "facebook_groups")
    identifier = accounts.publish("reddit_subreddits", unavailable_parent=True)
    request = RecordQuery(record_ids=[identifier], mode="new_in_context")
    visible = accounts.observation.records(accounts.alice, request)
    child = next(item.record for item in visible.records if item.is_match)
    assert child.parent_id is None and child.parent_unavailable_reason == "removed"
    assert child.source_parent_identity == '["target","comment","missing"]'
    assert child.source_root_identity == '["target","post","root"]'
    assert child.parent_verified_at is not None
    hidden = accounts.observation.records(accounts.bob, request)
    assert hidden.total_matches == 0 and hidden.records == [] and hidden.schemas == []


def test_revocation_is_immediate_for_existing_principal(accounts: AccountFixture) -> None:
    """Permission removal is checked anew, without trusting cached token grants."""
    accounts.service.grant("alice", "facebook_groups")
    accounts.publish("facebook_groups")
    first = accounts.observation.records(accounts.alice, RecordQuery(page_size=1))
    accounts.service.revoke("alice", "facebook_groups")
    accounts.service.revoke("alice", "facebook_groups")
    assert not accounts.observation.records(accounts.alice, RecordQuery()).records
    assert not accounts.observation.schemas(accounts.alice, [])
    with pytest.raises(ConfigurationError, match="permissions"):
        accounts.observation.records(
            accounts.alice, RecordQuery(page_size=1, cursor=first.next_cursor)
        )


def test_password_change_invalidates_principal_codes_and_tokens(accounts: AccountFixture) -> None:
    """Password recovery revokes old credentials and persisted grants in one transaction."""
    now = datetime.now(UTC)
    with accounts.database.transaction() as session:
        session.add(OAuthClientRow(client_id="test-client", client_metadata={}, created_at=now))
        session.flush()
        session.add(
            OAuthCodeRow(
                code_digest="c" * 64,
                client_id="test-client",
                user_id=str(accounts.alice.user_id),
                redirect_uri="https://client.test/callback",
                scope="read",
                expires_at=now + timedelta(minutes=5),
                code_challenge="challenge",
                code_challenge_method="S256",
                resource="https://audre.test/mcp",
                credential_version=1,
            )
        )
        session.add(
            OAuthTokenRow(
                token_digest="t" * 64,
                client_id="test-client",
                user_id=str(accounts.alice.user_id),
                scope="read",
                issuer="https://audre.test",
                resource="https://audre.test/mcp",
                expires_at=now + timedelta(hours=1),
                credential_version=1,
            )
        )
    accounts.service.change_password("alice", "replacement-private-password")
    assert accounts.service.authenticate("alice", PASSWORD) is None
    fresh = accounts.service.authenticate("alice", "replacement-private-password")
    assert fresh is not None and fresh.user_id == accounts.alice.user_id
    assert fresh.credential_version == accounts.alice.credential_version + 1
    with pytest.raises(AuthorizationDenied):
        accounts.observation.records(accounts.alice, RecordQuery())
    with accounts.database.read() as session:
        assert session.scalar(select(func.count()).select_from(OAuthCodeRow)) == 0
        assert session.scalar(select(func.count()).select_from(OAuthTokenRow)) == 0


def test_deletion_preserves_data_audit_and_denies_old_subject(accounts: AccountFixture) -> None:
    """Deleting/recreating a username never resurrects a deleted stable subject."""
    accounts.service.grant("alice", "facebook_groups")
    accounts.publish("facebook_groups")
    EventWriter(accounts.database, SecretRedactor()).append(
        Event(
            occurred_at=datetime.now(UTC),
            severity="info",
            operation="test",
            message="retained",
            entities=["facebook_groups"],
        )
    )
    accounts.service.delete("alice")
    with pytest.raises(AuthorizationDenied):
        accounts.observation.events(accounts.alice, EventQuery())
    replacement = accounts.service.add("alice", PASSWORD)
    assert replacement.id != accounts.alice.user_id
    with accounts.database.read() as session:
        assert session.scalar(select(func.count()).select_from(RecordRow)) == 2
        assert session.scalar(select(func.count()).select_from(EventRow)) == 1


def test_remote_diagnostic_counts_derive_only_from_permitted_entities(
    accounts: AccountFixture,
) -> None:
    """A shared run's hidden attempts and errors do not enter another user's summary."""
    accounts.service.grant("alice", "facebook_groups")
    accounts.service.grant("bob", "reddit_subreddits")
    writer = EventWriter(accounts.database, SecretRedactor())
    lifecycle = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = lifecycle.start_run("shared", "test", 1, "test", "owner", now)
    first = lifecycle.start_attempt(run, "facebook", ["facebook_groups"], now)
    second = lifecycle.start_attempt(run, "reddit", ["reddit_subreddits"], now)
    writer.append(
        Event(
            occurred_at=now,
            severity="warning",
            operation="warning",
            message="visible warning",
            run_id=run.id,
            attempt_id=first.id,
            entities=["facebook_groups"],
        )
    )
    writer.append(
        Event(
            occurred_at=now,
            severity="error",
            operation="failure",
            message="hidden error",
            run_id=run.id,
            attempt_id=second.id,
            entities=["reddit_subreddits"],
        )
    )
    summary = accounts.observation.status(accounts.alice, StatusPageQuery()).runs[0]
    assert (
        summary["attempt_count"] == 1
        and summary["warning_count"] == 1
        and summary["error_count"] == 0
    )
    events = accounts.observation.events(accounts.alice, EventQuery())
    assert "hidden error" not in events.model_dump_json()
    assert all(event["entities"] for event in events.events)
    denied = Principal(user_id=uuid4(), credential_version=1)
    with pytest.raises(AuthorizationDenied):
        accounts.observation.status(denied, StatusPageQuery())
