"""Connect Authlib authorization-code, PKCE, registration, and refresh callbacks."""

from __future__ import annotations

from collections.abc import Collection

from typing import override

from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from typing import Any, cast
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from authlib.oauth2.rfc6749 import InvalidGrantError, InvalidRequestError, InvalidScopeError
from authlib.oauth2.rfc6749.grants import AuthorizationCodeGrant, RefreshTokenGrant
from authlib.oauth2.rfc6749.models import ClientMixin, TokenMixin
from authlib.oauth2.rfc7591 import ClientRegistrationEndpoint, InvalidClientMetadataError
from authlib.oauth2.rfc7636 import CodeChallenge
from flask import current_app, g
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from audre.mcp.oauth_store import OAuthClient, OAuthCode, OAuthStore, OAuthToken
from audre.storage.tables import OAuthClientRow, OAuthCodeRow, OAuthTokenRow
from audre.users.service import Principal


class OAuthContext:
    """Use request-local transactions so code consumption and refresh rotation are atomic."""

    @staticmethod
    def store() -> OAuthStore:
        """Find the store attached to this Flask application."""
        return cast(OAuthStore, current_app.extensions["audre.oauth"])

    @staticmethod
    def session() -> Session:
        """Use only the transaction owned by the current protocol request."""
        return cast(Session, g.oauth_session)


class PKCEPolicy(CodeChallenge):
    """Require S256 PKCE for every authorization, including confidential clients."""

    SUPPORTED_CODE_CHALLENGE_METHOD: list[str] = ["S256"]

    @override
    def validate_code_challenge(self, grant: Any, redirect_uri: str) -> None:
        """Let Authlib validate syntax, then require explicit S256 and the MCP resource."""
        super().validate_code_challenge(grant, redirect_uri)
        data = grant.request.payload.data
        if not data.get("code_challenge") or data.get("code_challenge_method") != "S256":
            raise InvalidRequestError("S256 PKCE is required")
        if grant.request.payload.datalist.get("resource") != [
            OAuthContext.store().address.resource
        ]:
            raise InvalidRequestError("The AUDRE MCP resource is required")
        if data.get("scope", "audre:read") != "audre:read":
            raise InvalidScopeError()


class CodeGrant(AuthorizationCodeGrant):
    """Delegate grant validation and code generation to Authlib with persistent callbacks."""

    TOKEN_ENDPOINT_AUTH_METHODS: Collection[str] = [
        "none",
        "client_secret_basic",
        "client_secret_post",
    ]

    @override
    def save_authorization_code(self, code: str, request: Any) -> None:
        """Persist the subject generation, redirect, resource, and PKCE binding."""
        user: Principal = request.user
        OAuthContext.session().add(
            OAuthCodeRow(
                code_digest=OAuthContext.store().digest(code),
                client_id=request.client.get_client_id(),
                user_id=str(user.user_id),
                credential_version=user.credential_version,
                redirect_uri=request.payload.redirect_uri
                or request.client.get_default_redirect_uri(),
                scope=request.payload.scope or "audre:read",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
                code_challenge=request.payload.data["code_challenge"],
                code_challenge_method="S256",
                resource=OAuthContext.store().address.resource,
            )
        )

    @override
    def query_authorization_code(self, code: str, client: ClientMixin) -> OAuthCode | None:
        """Lock the code until the token exchange transaction finishes."""
        found = OAuthContext.store().code(OAuthContext.session(), code, client)
        payload = self.request.payload
        if found is not None and found.row.resource != OAuthContext.store().address.resource:
            raise InvalidGrantError()
        if found is not None and (
            payload is None or payload.datalist.get("resource") != [found.row.resource]
        ):
            raise InvalidRequestError("The authorized MCP resource is required")
        return found

    @override
    def delete_authorization_code(self, authorization_code: OAuthCode) -> None:
        """Consume a code in the same transaction that persists its issued tokens."""
        OAuthContext.session().delete(authorization_code.row)

    @override
    def authenticate_user(self, authorization_code: OAuthCode) -> Principal | None:
        """Refuse accounts revoked since consent."""
        return OAuthContext.store().principal(
            OAuthContext.session(),
            authorization_code.row.user_id,
            authorization_code.row.credential_version,
        )


class RefreshGrant(RefreshTokenGrant):
    """Use Authlib refresh validation and rotate persisted credentials atomically."""

    TOKEN_ENDPOINT_AUTH_METHODS: Collection[str] = CodeGrant.TOKEN_ENDPOINT_AUTH_METHODS
    INCLUDE_NEW_REFRESH_TOKEN: bool = True

    @override
    def authenticate_refresh_token(self, refresh_token: str) -> OAuthToken:
        """Check resource, absolute lifetime, and replay before Authlib issues a replacement."""
        store, session = OAuthContext.store(), OAuthContext.session()
        client = self.request.client
        if client is None:
            raise InvalidGrantError()
        row = session.scalar(
            select(OAuthTokenRow)
            .where(
                OAuthTokenRow.refresh_digest == store.digest(refresh_token),
                OAuthTokenRow.client_id == client.get_client_id(),
            )
            .with_for_update()
        )
        if row is None:
            raise InvalidGrantError()
        if row.revoked:
            session.execute(
                update(OAuthTokenRow)
                .where(
                    OAuthTokenRow.client_id == row.client_id,
                    OAuthTokenRow.user_id == row.user_id,
                )
                .values(revoked=True)
            )
            raise InvalidGrantError()
        if row.refresh_expires_at is None or row.refresh_expires_at <= datetime.now(UTC):
            raise InvalidGrantError()
        if row.issuer != store.address.origin or row.resource != store.address.resource:
            raise InvalidGrantError()
        payload = self.request.payload
        if payload is None or payload.datalist.get("resource") != [row.resource]:
            raise InvalidRequestError("The authorized MCP resource is required")
        return OAuthToken(row)

    @override
    def authenticate_user(self, refresh_token: OAuthToken) -> Principal | None:
        """Require current account status and password generation on refresh."""
        principal = OAuthContext.store().principal(
            OAuthContext.session(), refresh_token.row.user_id, refresh_token.row.credential_version
        )
        if principal is None:
            raise InvalidGrantError()
        return principal

    @override
    def revoke_old_credential(self, refresh_token: TokenMixin) -> None:
        """Invalidate the old access/refresh pair as the new pair commits."""
        if not isinstance(refresh_token, OAuthToken):
            raise InvalidGrantError()
        refresh_token.row.revoked = True


class RegistrationEndpoint(ClientRegistrationEndpoint):
    """Use Authlib dynamic registration with exact safe redirect destinations."""

    @override
    def authenticate_token(self, request: Any) -> bool:
        """Permit public client registration; registration confers no entity access."""
        return True

    @override
    def get_server_metadata(self) -> dict[str, Any]:
        """Advertise only implemented client and grant capabilities."""
        return {
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "response_types_supported": ["code"],
            "token_endpoint_auth_methods_supported": CodeGrant.TOKEN_ENDPOINT_AUTH_METHODS,
            "scopes_supported": ["audre:read"],
        }

    @override
    def generate_client_info(self, request: Any) -> dict[str, Any]:
        """Return no client secret for a public client using PKCE authentication."""
        info = super().generate_client_info(request)
        if request.payload.data.get("token_endpoint_auth_method") == "none":
            info.pop("client_secret", None)
            info.pop("client_secret_expires_at", None)
        return info

    @override
    def extract_client_metadata(self, request: Any) -> dict[str, Any]:
        """Validate metadata through Authlib and prohibit open or fragment redirects."""
        metadata = super().extract_client_metadata(request)
        redirects = metadata.get("redirect_uris", [])
        if not redirects or len(redirects) > 10:
            raise InvalidClientMetadataError("Register one to ten redirect URIs")
        for value in redirects:
            parsed = urlsplit(value)
            try:
                loopback = ip_address(parsed.hostname or "").is_loopback
            except ValueError:
                loopback = False
            if (
                not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.fragment
                or (parsed.scheme != "https" and not (parsed.scheme == "http" and loopback))
            ):
                raise InvalidClientMetadataError("Redirects require HTTPS or a loopback HTTP IP")
        metadata.setdefault("grant_types", ["authorization_code", "refresh_token"])
        metadata.setdefault("response_types", ["code"])
        metadata.setdefault("token_endpoint_auth_method", "none")
        metadata.setdefault("scope", "audre:read")
        return metadata

    @override
    def save_client(
        self, client_info: dict[str, Any], client_metadata: dict[str, Any], request: Any
    ) -> OAuthClient:
        """Persist registration and hash confidential-client secrets before storage."""
        secret = client_info.get("client_secret")
        row = OAuthClientRow(
            client_id=client_info["client_id"],
            client_metadata=client_metadata,
            client_secret_hash=PasswordHasher().hash(secret) if secret else None,
            created_at=datetime.now(UTC),
        )
        OAuthContext.session().add(row)
        return OAuthClient(row)
