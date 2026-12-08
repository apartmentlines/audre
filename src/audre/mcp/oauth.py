"""Serve Authlib OAuth endpoints and verify persistent opaque MCP access tokens."""

from __future__ import annotations

from datetime import timedelta
import logging
import secrets
from typing import Any, cast
from urllib.parse import quote, urlsplit

from authlib.integrations.flask_oauth2 import AuthorizationServer
from authlib.oauth2.rfc6749 import OAuth2Error
from flask import Flask, Response, g, jsonify, render_template, request, session
from mcp.server.auth.provider import AccessToken
from starlette.concurrency import run_in_threadpool

from audre.mcp.address import ServiceAddress
from audre.branding import Branding
from audre.mcp.oauth_grants import (
    CodeGrant,
    OAuthContext,
    PKCEPolicy,
    RefreshGrant,
    RegistrationEndpoint,
)
from audre.mcp.oauth_store import OAuthClient, OAuthStore
from audre.domain.contracts import JsonObject
from authlib.oauth2.rfc6749 import OAuth2Request
from audre.storage.database import Database
from audre.users.service import UserService


class OAuthVerifier:
    """Validate opaque credentials and preserve the AUDRE subject for every MCP request."""

    def __init__(self, store: OAuthStore) -> None:
        self.store: OAuthStore = store

    async def verify_token(self, token: str) -> AccessToken | None:
        """Keep blocking database access off the ASGI event loop."""
        verified = await run_in_threadpool(self.store.access, token)
        if verified is None:
            return None
        row, principal = verified
        return AccessToken(
            token=token,
            client_id=row.client_id,
            scopes=row.scope.split(),
            expires_at=int(row.expires_at.timestamp()),
            resource=row.resource,
            subject=str(principal.user_id),
            claims={"iss": row.issuer, "credential_version": principal.credential_version},
        )


class OAuthApplication:
    """Keep authentication state separate from collected data and observation tools."""

    def __init__(self, database: Database, users: UserService, address: ServiceAddress) -> None:
        self.store: OAuthStore = OAuthStore(database, address)
        self.users: UserService = users
        self.address: ServiceAddress = address
        self.app: Flask = Flask(__name__)
        self.app.register_blueprint(Branding.blueprint())
        self.app.extensions["audre.oauth"] = self.store
        self.app.config.update(
            SECRET_KEY=self.store.session_secret(),
            SESSION_COOKIE_NAME="__Host-audre-oauth",
            SESSION_COOKIE_SECURE=True,
            SESSION_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SAMESITE="Lax",
            PERMANENT_SESSION_LIFETIME=timedelta(minutes=15),
            MAX_CONTENT_LENGTH=65536,
            OAUTH2_REFRESH_TOKEN_GENERATOR=True,
            OAUTH2_TOKEN_EXPIRES_IN={"authorization_code": 3600, "refresh_token": 3600},
            OAUTH2_SCOPES_SUPPORTED=["audre:read"],
        )
        logging.getLogger("authlib.oauth2").setLevel(logging.WARNING)

        def query_client(client_id: str) -> OAuthClient | None:
            """Resolve the client within the current OAuth transaction."""
            return self.store.client(OAuthContext.session(), client_id)

        def save_token(token: JsonObject, oauth_request: OAuth2Request) -> None:
            """Save issued tokens in the current OAuth transaction."""
            return self.store.save_token(OAuthContext.session(), token, oauth_request)

        self.server: AuthorizationServer = AuthorizationServer(
            self.app,
            query_client=query_client,
            save_token=save_token,
        )
        self.server.register_grant(CodeGrant, [PKCEPolicy(required=True)])
        self.server.register_grant(RefreshGrant)
        self.server.register_endpoint(RegistrationEndpoint)
        self.app.add_url_rule("/.well-known/oauth-authorization-server", view_func=self.metadata)
        self.app.add_url_rule("/authorize", view_func=self.authorize, methods=["GET", "POST"])
        self.app.add_url_rule("/token", view_func=self.token, methods=["POST"])
        self.app.add_url_rule("/register", view_func=self.register, methods=["POST"])
        self.app.after_request(self.secure_response)

    def metadata(self) -> Response:
        """Construct discovery URLs from configuration, never forwarded request headers."""
        return jsonify(
            {
                "issuer": self.address.origin,
                "authorization_endpoint": f"{self.address.origin}/authorize",
                "token_endpoint": f"{self.address.origin}/token",
                "registration_endpoint": f"{self.address.origin}/register",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "token_endpoint_auth_methods_supported": CodeGrant.TOKEN_ENDPOINT_AUTH_METHODS,
                "code_challenge_methods_supported": ["S256"],
                "scopes_supported": ["audre:read"],
            }
        )

    @staticmethod
    def secure_response(response: Response) -> Response:
        """Prevent credential-page caching, framing, and referrer leakage."""
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["Referrer-Policy"] = "strict-origin"
        response.headers["X-Content-Type-Options"] = "nosniff"
        form_action = "'self'"
        if destination := g.get("oauth_form_destination"):
            form_action += f" {destination}"
        response.headers["Content-Security-Policy"] = (
            f"default-src 'none'; style-src 'self'; img-src 'self'; form-action {form_action}; "
            + "frame-ancestors 'none'; base-uri 'none'"
        )
        return response

    def authorize(self) -> Response | tuple[Response, int]:
        """Validate the client before asking for private login and explicit consent."""
        with self.store.database.transaction() as transaction:
            g.oauth_session = transaction
            try:
                grant = self.server.get_consent_grant()
            except OAuth2Error as error:
                description = (
                    "Unknown or missing OAuth client ID. Register the OAuth client first; "
                    + "an AUDRE login username is not an OAuth client ID."
                    if error.error == "invalid_client"
                    else "Invalid authorization request"
                )
                logging.getLogger(__name__).warning(
                    "OAuth authorization rejected (%s): %s", error.error, description
                )
                return (
                    jsonify(error=error.error, error_description=description),
                    400,
                )
            redirect = urlsplit(grant.redirect_uri)
            g.oauth_form_destination = f"{redirect.scheme}://{quote(redirect.netloc, safe='[]:.-')}"
            request_digest = self.store.digest(
                request.query_string.decode("ascii", errors="replace")
            )
            if request.method == "GET":
                session.clear()
                session.permanent = True
                session["csrf"] = secrets.token_urlsafe(32)
                session["authorization"] = request_digest
                return self.form(grant.request.client)
            csrf = session.get("csrf")
            if (
                not isinstance(csrf, str)
                or not secrets.compare_digest(csrf, request.form.get("csrf", ""))
                or session.get("authorization") != request_digest
            ):
                return (
                    jsonify(error="invalid_request", error_description="Invalid consent session"),
                    400,
                )
            if request.form.get("decision") == "deny":
                session.clear()
                return cast(
                    Response,
                    self.server.create_authorization_response(grant_user=None, grant=grant),
                )
            if request.form.get("decision") != "allow":
                return jsonify(error="invalid_request"), 400
            principal = self.users.authenticate(
                request.form.get("username", ""), request.form.get("password", "")
            )
            if principal is None:
                logging.getLogger(__name__).warning(
                    "OAuth sign-in failed: invalid credentials or inactive account"
                )
                return self.form(grant.request.client, "Unable to sign in with those credentials.")
            session.clear()
            return cast(
                Response,
                self.server.create_authorization_response(grant_user=principal, grant=grant),
            )

    def form(self, client: Any, error: str | None = None) -> Response:
        """Render escaped client metadata and never echo submitted passwords."""
        return self.app.make_response(
            render_template(
                "authorize.html",
                client=client.row.client_metadata.get("client_name") or client.get_client_id(),
                csrf=session["csrf"],
                error=error,
            )
        )

    def token(self) -> Response:
        """Commit code consumption or refresh rotation as one library-driven operation."""
        with self.store.database.transaction() as transaction:
            g.oauth_session = transaction
            return cast(Response, cast(object, self.server.create_token_response()))

    def register(self) -> Response:
        """Register clients through Authlib without creating users or grants."""
        with self.store.database.transaction() as transaction:
            g.oauth_session = transaction
            return self.server.create_endpoint_response("client_registration")

    def wsgi(self, environ: Any, start_response: Any) -> Any:
        """Supply the configured HTTPS origin behind ingress after ASGI authority validation."""
        public = urlsplit(self.address.origin)
        environ["wsgi.url_scheme"] = "https"
        environ["HTTP_HOST"] = public.netloc
        environ["SERVER_NAME"] = public.hostname
        environ["SERVER_PORT"] = str(public.port or 443)
        return self.app(environ, start_response)
