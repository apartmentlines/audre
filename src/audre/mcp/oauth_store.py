"""Adapt persistent AUDRE authentication rows to Authlib model interfaces."""

from __future__ import annotations

from typing import override

from datetime import UTC, datetime, timedelta
from collections.abc import Collection
from hashlib import sha256
import secrets
from typing import Any
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from authlib.oauth2.rfc6749.models import AuthorizationCodeMixin, ClientMixin, TokenMixin
from sqlalchemy import select
from sqlalchemy.orm import Session

from audre.domain.errors import ConfigurationError
from audre.mcp.address import ServiceAddress
from audre.storage.database import Database
from audre.storage.tables import (
    OAuthClientRow,
    OAuthCodeRow,
    OAuthTokenRow,
    ServiceSecretRow,
    UserRow,
)
from audre.users.service import Principal


class OAuthClient(ClientMixin):
    """Apply persisted registration metadata through Authlib client callbacks."""

    def __init__(self, row: OAuthClientRow) -> None:
        self.row: OAuthClientRow = row

    @override
    def get_client_id(self) -> str:
        """Return the registered identifier."""
        return self.row.client_id

    @override
    def get_default_redirect_uri(self) -> str:
        """Return the first registered exact redirect URI."""
        redirects = self.row.client_metadata.get("redirect_uris")
        if not isinstance(redirects, list) or not redirects or not isinstance(redirects[0], str):
            raise ConfigurationError("OAuth client redirect metadata is invalid")
        return redirects[0]

    @override
    def get_allowed_scope(self, scope: Collection[str] | str | None) -> str:
        """Restrict this service to the observation scope."""
        values = scope.split() if isinstance(scope, str) else scope
        return "audre:read" if values is None or "audre:read" in values else ""

    @override
    def check_redirect_uri(self, redirect_uri: str) -> bool:
        """Use exact redirect matching; never redirect to an unregistered destination."""
        redirects = self.row.client_metadata.get("redirect_uris", [])
        return isinstance(redirects, list) and redirect_uri in redirects

    @override
    def check_client_secret(self, client_secret: str) -> bool:
        """Verify confidential-client secrets using the existing password hashing library."""
        if not self.row.client_secret_hash:
            return False
        try:
            return PasswordHasher().verify(self.row.client_secret_hash, client_secret)
        except VerificationError:
            return False

    @override
    def check_endpoint_auth_method(self, method: str, endpoint: str) -> bool:
        """Apply the registered authentication method to token requests."""
        return endpoint == "token" and method == self.row.client_metadata.get(
            "token_endpoint_auth_method", "none"
        )

    @override
    def check_response_type(self, response_type: str) -> bool:
        """Support authorization codes only."""
        return response_type == "code"

    @override
    def check_grant_type(self, grant_type: str) -> bool:
        """Permit only the registered authorization-code and refresh grants."""
        grants = self.row.client_metadata.get("grant_types", [])
        return isinstance(grants, list) and grant_type in grants


class OAuthCode(AuthorizationCodeMixin):
    """Expose code binding and PKCE fields without persisting the raw code."""

    def __init__(self, row: OAuthCodeRow) -> None:
        self.row: OAuthCodeRow = row
        self.code_challenge: str = row.code_challenge
        self.code_challenge_method: str = row.code_challenge_method

    @override
    def get_redirect_uri(self) -> str:
        """Return the exact consented redirect URI."""
        return self.row.redirect_uri

    @override
    def get_scope(self) -> str:
        """Return the consented observation scope."""
        return self.row.scope


class OAuthToken(TokenMixin):
    """Expose expiry, revocation, and client binding to the grant library."""

    def __init__(self, row: OAuthTokenRow) -> None:
        self.row: OAuthTokenRow = row

    @override
    def check_client(self, client: OAuthClient) -> bool:
        """Reject refresh attempts by a different registered client."""
        return self.row.client_id == client.get_client_id()

    @override
    def get_scope(self) -> str:
        """Return the original authorization scope."""
        return self.row.scope

    @override
    def get_expires_in(self) -> int:
        """Return remaining access-token lifetime."""
        return max(0, int((self.row.expires_at - datetime.now(UTC)).total_seconds()))

    @override
    def is_expired(self) -> bool:
        """Evaluate expiry on every use."""
        return self.row.expires_at <= datetime.now(UTC)

    @override
    def is_revoked(self) -> bool:
        """Expose persisted credential revocation."""
        return self.row.revoked


class OAuthStore:
    """Persist only digests of library-generated codes and tokens in short transactions."""

    def __init__(self, database: Database, address: ServiceAddress) -> None:
        self.database: Database = database
        self.address: ServiceAddress = address

    @staticmethod
    def digest(value: str) -> str:
        """Hash high-entropy OAuth credentials before storage."""
        return sha256(value.encode()).hexdigest()

    def session_secret(self) -> str:
        """Create session signing material once and retain it across service restarts."""
        with self.database.transaction() as session:
            row = session.get(ServiceSecretRow, "oauth.session", with_for_update=True)
            if row is None:
                row = ServiceSecretRow(name="oauth.session", value=secrets.token_urlsafe(48))
                session.add(row)
            if len(row.value) < 32:
                raise ConfigurationError("Stored OAuth session secret is invalid")
            return row.value

    @staticmethod
    def principal(session: Session, user_id: str, version: int) -> Principal | None:
        """Check the current account generation before issuing or accepting credentials."""
        user = session.get(UserRow, user_id)
        if user is None or not user.active or user.credential_version != version:
            return None
        return Principal(user_id=UUID(user_id), credential_version=version)

    def save_token(self, session: Session, token: dict[str, Any], request: Any) -> None:
        """Bind library-issued tokens to the authenticated subject, issuer, and resource."""
        principal: Principal = request.user
        now = datetime.now(UTC)
        previous: OAuthToken | None = getattr(request, "refresh_token", None)
        refresh_expiry = previous.row.refresh_expires_at if previous else now + timedelta(days=30)
        session.add(
            OAuthTokenRow(
                token_digest=self.digest(token["access_token"]),
                refresh_digest=(
                    self.digest(token["refresh_token"]) if token.get("refresh_token") else None
                ),
                client_id=request.client.get_client_id(),
                user_id=str(principal.user_id),
                credential_version=principal.credential_version,
                scope=token.get("scope", "audre:read"),
                issuer=self.address.origin,
                resource=self.address.resource,
                expires_at=now + timedelta(seconds=token["expires_in"]),
                refresh_expires_at=refresh_expiry,
                revoked=False,
            )
        )

    def access(self, value: str) -> tuple[OAuthTokenRow, Principal] | None:
        """Resolve a bearer token with current account, issuer, audience, and expiry checks."""
        with self.database.read() as session:
            row = session.get(OAuthTokenRow, self.digest(value))
            if row is None or row.revoked or row.expires_at <= datetime.now(UTC):
                return None
            if row.issuer != self.address.origin or row.resource != self.address.resource:
                return None
            principal = self.principal(session, row.user_id, row.credential_version)
            if principal is None or "audre:read" not in row.scope.split():
                return None
            return row, principal

    def client(self, session: Session, client_id: str) -> OAuthClient | None:
        """Resolve persisted registration metadata."""
        row = session.get(OAuthClientRow, client_id)
        return OAuthClient(row) if row else None

    def code(self, session: Session, value: str, client: ClientMixin) -> OAuthCode | None:
        """Lock a live code until the surrounding token transaction consumes it."""
        row = session.scalar(
            select(OAuthCodeRow)
            .where(
                OAuthCodeRow.code_digest == self.digest(value),
                OAuthCodeRow.client_id == client.get_client_id(),
            )
            .with_for_update()
        )
        if row is None or row.expires_at <= datetime.now(UTC):
            return None
        return OAuthCode(row)
