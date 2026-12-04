"""Administer local accounts and resolve current entity grants for each request."""

from __future__ import annotations

import secrets
from pathlib import Path
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from pydantic import Field
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from audre.config.entities import EntityLoader
from audre.domain.contracts import Contract
from audre.domain.errors import AudreError, ConfigurationError
from audre.storage.catalog import EntityCatalog
from audre.storage.database import Database
from audre.storage.tables import EntityRow, GrantRow, OAuthCodeRow, OAuthTokenRow, UserRow


class AuthorizationDenied(AudreError):
    """The supplied subject or current entity grant does not permit the request."""


class Principal(Contract):
    """Stable authenticated subject and the credential generation used at login."""

    user_id: UUID
    credential_version: int = Field(ge=1)


class UserView(Contract):
    """Safe administration output with no hashes, credentials or token material."""

    id: UUID
    username: str
    active: bool
    entities: list[str]


class UserService:
    """Keep account mutation and fresh permission resolution outside CLI/OAuth adapters."""

    minimum_password_length: int = 12
    maximum_password_length: int = 1024

    def __init__(self, database: Database, config_dir: Path) -> None:
        self.database: Database = database
        self.entities: EntityLoader = EntityLoader(config_dir)
        self.hasher: PasswordHasher = PasswordHasher()
        self._dummy_hash: str = self.hasher.hash(secrets.token_urlsafe(32))

    @staticmethod
    def normalize_username(username: str) -> str:
        """Normalize printable account names, including email addresses, to lowercase."""
        normalized = username.lower()
        if (
            not 1 <= len(normalized) <= 100
            or not normalized.isprintable()
            or normalized != normalized.strip()
        ):
            raise ConfigurationError(
                "Username must contain 1–100 printable characters after lowercasing, "
                + "without leading or trailing whitespace"
            )
        return normalized

    def _hash(self, password: str) -> str:
        """Validate and hash private input without including it in exceptions."""
        if (
            not self.minimum_password_length <= len(password) <= self.maximum_password_length
            or not password.strip()
        ):
            raise ConfigurationError("Password must contain 12–1024 characters and cannot be blank")
        if "\n" in password or "\r" in password or "\x00" in password:
            raise ConfigurationError("Password cannot contain line breaks or NUL characters")
        return self.hasher.hash(password)

    @staticmethod
    def _user(session: Session, username: str) -> UserRow:
        """Resolve a normalized account inside the caller's transaction."""
        user = session.scalar(select(UserRow).where(UserRow.username == username))
        if user is None:
            raise ConfigurationError(f"Unknown user: {username}")
        return user

    @staticmethod
    def _view(session: Session, user: UserRow) -> UserView:
        """Return only account identity, active state and sorted grants."""
        entities = list(
            session.scalars(
                select(GrantRow.entity).where(GrantRow.user_id == user.id).order_by(GrantRow.entity)
            )
        )
        return UserView(
            id=UUID(user.id), username=user.username, active=user.active, entities=entities
        )

    def add(self, username: str, password: str) -> UserView:
        """Create a stable account with no entity grants; never replace an existing user."""
        username = self.normalize_username(username)
        hashed = self._hash(password)
        try:
            with self.database.transaction() as session:
                if (
                    session.scalar(select(UserRow.id).where(UserRow.username == username))
                    is not None
                ):
                    raise ConfigurationError(f"User already exists: {username}")
                user = UserRow(
                    id=str(uuid4()),
                    username=username,
                    password_hash=hashed,
                    credential_version=1,
                    active=True,
                )
                session.add(user)
                session.flush()
                return self._view(session, user)
        except IntegrityError as exc:
            raise ConfigurationError(f"User already exists: {username}") from exc

    def list(self) -> list[UserView]:
        """List accounts and grants without any authentication material."""
        with self.database.read() as session:
            return [
                self._view(session, user)
                for user in session.scalars(select(UserRow).order_by(UserRow.username))
            ]

    def change_password(self, username: str, password: str) -> None:
        """Invalidate every earlier login/session/token generation when changing a password."""
        username = self.normalize_username(username)
        hashed = self._hash(password)
        with self.database.transaction() as session:
            user = self._user(session, username)
            session.execute(
                update(UserRow)
                .where(UserRow.id == user.id)
                .values(password_hash=hashed, credential_version=UserRow.credential_version + 1)
            )
            session.execute(delete(OAuthCodeRow).where(OAuthCodeRow.user_id == user.id))
            session.execute(delete(OAuthTokenRow).where(OAuthTokenRow.user_id == user.id))

    def delete(self, username: str) -> None:
        """Delete the account/grants/authentication material, preserving collected data and audit."""
        username = self.normalize_username(username)
        with self.database.transaction() as session:
            session.delete(self._user(session, username))

    def grant(self, username: str, entity_name: str) -> None:
        """Resolve configured entity metadata even before its first collection."""
        username = self.normalize_username(username)
        entity = self.entities.load(entity_name)
        with self.database.transaction() as session:
            user = self._user(session, username)
            EntityCatalog().ensure_namespace(session, entity.name)
            if session.get(GrantRow, (user.id, entity.name)) is None:
                session.add(GrantRow(user_id=user.id, entity=entity.name))

    def revoke(self, username: str, entity_name: str) -> None:
        """Remove a grant idempotently, including one whose configuration was later removed."""
        username = self.normalize_username(username)
        self.entities.configuration.path("entities", entity_name)
        with self.database.transaction() as session:
            user = self._user(session, username)
            if session.get(EntityRow, entity_name) is None:
                self.entities.load(entity_name)
            grant = session.get(GrantRow, (user.id, entity_name))
            if grant is not None:
                session.delete(grant)

    def authenticate(self, username: str, password: str) -> Principal | None:
        """Verify a password privately and return a subject, never a cached permission list."""
        try:
            normalized = self.normalize_username(username)
        except ConfigurationError:
            normalized = ""
        with self.database.read() as session:
            user = session.scalar(select(UserRow).where(UserRow.username == normalized))
            hashed = user.password_hash if user else self._dummy_hash
            try:
                self.hasher.verify(hashed, password)
            except VerificationError, InvalidHashError:
                return None
            if user is None or not user.active:
                return None
            return Principal(user_id=UUID(user.id), credential_version=user.credential_version)

    def permissions(self, principal: Principal) -> frozenset[str]:
        """Check account activity, credential revocation and grants on each protected request."""
        with self.database.read() as session:
            user = session.get(UserRow, str(principal.user_id))
            if (
                user is None
                or not user.active
                or user.credential_version != principal.credential_version
            ):
                raise AuthorizationDenied("Fresh authentication is required")
            return frozenset(
                session.scalars(select(GrantRow.entity).where(GrantRow.user_id == user.id))
            )
