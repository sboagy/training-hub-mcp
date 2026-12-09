"""Hosted OAuth using the operator's Google identity and FastMCP's OAuth proxy."""

import os
from contextvars import ContextVar
from html import escape
from pathlib import Path
from time import time
from urllib.parse import parse_qs, urlencode

from cryptography.fernet import Fernet
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.utilities.ui import create_secure_html_response
from joserfc.errors import JoseError
from key_value.aio.stores.filetree import FileTreeStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.provider import (
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
)
from mcp.server.auth.routes import build_metadata, cors_middleware
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, OAuthToken
from pydantic import AnyHttpUrl, AnyUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.datastructures import URL, MutableHeaders
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from training_hub_mcp.config import Settings
from training_hub_mcp.tools.calendar import BENCHMARK_SCOPE, WRITE_SCOPE

EXPIRED_AUTHORIZATION = "Authorization expired."

# The proxy scope translation hook receives only the upstream response. Carry
# the consented local permission for the duration of a single token exchange.
_WRITE_SCOPES = (WRITE_SCOPE, BENCHMARK_SCOPE)
_local_grant: ContextVar[tuple[str, ...]] = ContextVar("local_grant", default=())


class GoogleSettings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True)
    google_client_id: str = Field(min_length=1)
    google_client_secret: SecretStr = Field(min_length=1)
    google_owner_sub: str = Field(min_length=1)
    mcp_client_redirect_uris: list[AnyHttpUrl] | None = Field(
        default=None, min_length=1
    )
    mcp_proxy_signing_key: SecretStr = Field(min_length=32)
    mcp_storage_encryption_key: SecretStr
    mcp_oauth_state: Path = Path("/var/lib/training-hub-mcp/oauth")

    @field_validator("mcp_client_redirect_uris")
    @classmethod
    def exact_https_callbacks(
        cls, urls: list[AnyHttpUrl] | None
    ) -> list[AnyHttpUrl] | None:
        if any(
            url.scheme != "https"
            or url.username
            or url.password
            or url.fragment
            or any(char in str(url) for char in "*?[]")
            for url in urls or []
        ):
            raise ValueError("Expected exact HTTPS client redirect URIs")
        return urls


# Only callbacks belonging to the client for this HTTP request may receive iss.
_client_callbacks: ContextVar[tuple[str, ...]] = ContextVar(
    "client_callbacks", default=()
)


def identify_authorization_server(app: ASGIApp, issuer: str) -> ASGIApp:
    """Attach RFC 9207 iss to the proxy's redirects back to registered clients."""

    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        async def send_response(message: Message) -> None:
            if (
                message["type"] == "http.response.start"
                and 300 <= message["status"] < 400
            ):
                headers = MutableHeaders(scope=message)
                location = headers.get("location")
                if (
                    location
                    and location.partition("?")[0] in _client_callbacks.get()
                    and {"code", "error"}.intersection(parse_qs(URL(location).query))
                ):
                    headers["location"] = str(
                        URL(location).include_query_params(iss=issuer)
                    )
            await send(message)

        token = _client_callbacks.set(())
        try:
            await app(scope, receive, send_response)
        finally:
            _client_callbacks.reset(token)

    return wrapped


class OwnerGoogleProvider(GoogleProvider):
    def __init__(
        self, config: GoogleSettings, origin: AnyHttpUrl, *, calendar_writes: bool
    ) -> None:
        self.calendar_writes = calendar_writes
        self.owner_sub = config.google_owner_sub
        self.google_audience = config.google_client_id
        self.origin = origin
        self.callbacks = tuple(
            str(url) for url in config.mcp_client_redirect_uris or ()
        )
        storage = FernetEncryptionWrapper(
            FileTreeStore(data_directory=config.mcp_oauth_state),
            fernet=Fernet(config.mcp_storage_encryption_key.get_secret_value()),
        )
        super().__init__(
            client_id=config.google_client_id,
            client_secret=config.google_client_secret.get_secret_value(),
            base_url=str(origin).rstrip("/"),
            redirect_path="/auth/callback",
            required_scopes=["openid"],
            valid_scopes=["openid", *_WRITE_SCOPES] if calendar_writes else ["openid"],
            extra_authorize_params={"scope": "openid"},
            forward_resource=False,
            enable_cimd=False,
            allowed_client_redirect_uris=list(self.callbacks) or None,
            client_storage=storage,
            jwt_signing_key=config.mcp_proxy_signing_key.get_secret_value(),
        )

    def _acceptable_callback(self, uri: AnyUrl) -> bool:
        return (
            uri.scheme == "https"
            and bool(uri.host)
            and uri.username is None
            and uri.password is None
            and uri.fragment is None
            and uri.query is None
            and "*" not in str(uri)
            and (not self.callbacks or str(uri) in self.callbacks)
        )

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.redirect_uris or not all(
            self._acceptable_callback(uri) for uri in client_info.redirect_uris
        ):
            raise RegistrationError(
                "invalid_redirect_uri", "Expected exact HTTPS callback URLs."
            )
        await super().register_client(client_info)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        # Use only persisted registrations. The SDK base model enforces exact
        # membership when handling both normal requests and authorization errors.
        stored = await self._client_store.get(key=client_id)
        if stored is None or not stored.redirect_uris:
            return None
        callbacks = [
            uri for uri in stored.redirect_uris if self._acceptable_callback(uri)
        ]
        if not callbacks:
            return None
        _client_callbacks.set(tuple(str(uri) for uri in callbacks))
        return OAuthClientInformationFull.model_validate(
            {
                **stored.model_dump(
                    include=set(OAuthClientInformationFull.model_fields)
                ),
                "redirect_uris": callbacks,
            }
        )

    async def _bind_transaction(self, transaction_id: str) -> bool:
        txn = (
            await self._transaction_store.get(key=transaction_id)
            if transaction_id
            else None
        )
        if txn is None:
            return False
        client = await self.get_client(txn.client_id)
        return client is not None and txn.client_redirect_uri in _client_callbacks.get()

    async def _handle_consent(
        self, request: Request
    ) -> HTMLResponse | RedirectResponse:
        params = (
            await request.form() if request.method == "POST" else request.query_params
        )
        if not await self._bind_transaction(str(params.get("txn_id", ""))):
            return create_secure_html_response(EXPIRED_AUTHORIZATION, status_code=400)
        return await super()._handle_consent(request)

    async def _handle_idp_callback(
        self, request: Request
    ) -> HTMLResponse | RedirectResponse:
        if not await self._bind_transaction(request.query_params.get("state", "")):
            return create_secure_html_response(EXPIRED_AUTHORIZATION, status_code=400)
        return await super()._handle_idp_callback(request)

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        # Some hosted clients omit scope at authorization. Show the registered
        # permissions on the consent page, including for existing read-only clients.
        scopes = (
            params.scopes
            if params.scopes is not None
            else (client.scope or "openid").split()
        )
        if "openid" not in scopes:
            raise AuthorizeError("invalid_scope", "Google sign-in requires openid")
        if set(_WRITE_SCOPES).intersection(scopes) and not self.calendar_writes:
            if params.scopes is not None:
                raise AuthorizeError("invalid_scope", "Calendar writes are disabled")
            scopes = ["openid"]
        return await super().authorize(
            client, params.model_copy(update={"scopes": scopes})
        )

    async def _show_consent_page(
        self, request: Request
    ) -> HTMLResponse | RedirectResponse:
        page = await super()._show_consent_page(request)
        if not isinstance(page, HTMLResponse) or page.status_code != 200:
            return page
        txn = await self._transaction_store.get(key=request.query_params["txn_id"])
        if txn is None:
            return create_secure_html_response(EXPIRED_AUTHORIZATION, status_code=400)
        requested = set(txn.scopes).intersection(_WRITE_SCOPES)
        if not requested:
            return page
        # Start an independent, read-only PKCE transaction if the owner chooses
        # it. FastMCP still handles both forms, CSRF, consent cookies and denial.
        params = {
            "response_type": "code",
            "client_id": txn.client_id,
            "redirect_uri": txn.client_redirect_uri,
            "state": txn.client_state,
            "code_challenge": txn.code_challenge,
            "code_challenge_method": txn.code_challenge_method,
            "resource": txn.resource,
            "scope": "openid",
        }
        read_url = "/authorize?" + urlencode(
            {k: v for k, v in params.items() if v is not None}
        )
        notice = '<div class="info-box">'
        if WRITE_SCOPE in requested:
            notice += (
                "<p>This connection can create, edit, and delete Garmin "
                "workouts, races, and other calendar events.</p>"
            )
        if BENCHMARK_SCOPE in requested:
            notice += (
                "<p>This connection can set and clear your saved strength "
                "benchmarks. This affects all workouts linked to those maxes.</p>"
            )
        if len(requested) == 2:
            calendar_url = str(
                URL(read_url).include_query_params(scope=f"openid {WRITE_SCOPE}")
            )
            notice += (
                f'<p><a href="{escape(calendar_url, quote=True)}">'
                "Continue with calendar changes only</a></p>"
            )
        notice += (
            f'<p><a href="{escape(read_url, quote=True)}">'
            "Continue with read-only access</a></p></div>"
        )
        label = (
            "Allow calendar and benchmark changes"
            if len(requested) == 2
            else "Allow calendar changes"
            if WRITE_SCOPE in requested
            else "Allow benchmark changes"
        )
        marker = b'<form id="consentForm"'
        body = bytes(page.body)
        if marker not in body:
            return create_secure_html_response(
                "Calendar consent unavailable.", status_code=503
            )
        page.body = body.replace(marker, notice.encode() + marker, 1).replace(
            b">Allow Access</button>", f">{label}</button>".encode(), 1
        )
        page.headers["content-length"] = str(len(page.body))
        return page

    def _prepare_scopes_for_token_exchange(self, scopes: list[str]) -> list[str]:
        return ["openid"]

    def _prepare_scopes_for_upstream_refresh(self, scopes: list[str]) -> list[str]:
        return ["openid"]

    def _translate_scopes_from_idp(self, scopes: list[str]) -> list[str]:
        if "openid" not in scopes:
            return []
        return ["openid", *_local_grant.get()]

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        grant = _local_grant.set(
            tuple(
                s
                for s in _WRITE_SCOPES
                if self.calendar_writes and s in authorization_code.scopes
            )
        )
        try:
            return await super().exchange_authorization_code(client, authorization_code)
        finally:
            _local_grant.reset(grant)

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        grant = _local_grant.set(
            tuple(
                s
                for s in _WRITE_SCOPES
                if self.calendar_writes and s in refresh_token.scopes and s in scopes
            )
        )
        try:
            return await super().exchange_refresh_token(client, refresh_token, scopes)
        finally:
            _local_grant.reset(grant)

    def get_routes(self, mcp_path: str | None = None) -> list[Route]:
        routes = super().get_routes(mcp_path)
        for index, route in enumerate(routes):
            if route.path == "/.well-known/oauth-authorization-server":
                metadata = build_metadata(
                    self.origin,
                    self.service_documentation_url,
                    self.client_registration_options or ClientRegistrationOptions(),
                    self.revocation_options or RevocationOptions(),
                )
                handler = MetadataHandler(
                    OAuthMetadata.model_validate(
                        {
                            **metadata.model_dump(),
                            "authorization_response_iss_parameter_supported": True,
                        }
                    )
                )
                methods = ["GET", "OPTIONS"]
                routes[index] = Route(
                    route.path,
                    cors_middleware(handler.handle, methods),
                    methods=methods,
                )
            elif route.path in {"/authorize", "/consent", "/auth/callback"}:
                route.app = identify_authorization_server(route.app, str(self.origin))
        return routes

    async def load_access_token(self, token: str) -> AccessToken | None:
        validated = await super().load_access_token(token)
        if (
            not isinstance(validated, AccessToken)
            or validated.claims.get("sub") != self.owner_sub
            or validated.claims.get("aud") != self.google_audience
            or "openid" not in validated.scopes
            or validated.expires_at is None
            or validated.expires_at <= time()
        ):
            return None
        # Google verifies the person. The signed Training Hub access token
        # determines which calendar permissions this particular grant received.
        if not self.calendar_writes:
            return validated.model_copy(update={"scopes": ["openid"]})
        try:
            grant_scopes = self.jwt_issuer.verify_token(token).get("scope", "")
        except JoseError:
            return None
        if not isinstance(grant_scopes, str):
            return None
        scopes = ["openid", *(s for s in _WRITE_SCOPES if s in grant_scopes.split())]
        return validated.model_copy(update={"scopes": scopes})


def hosted_auth(settings: Settings) -> OwnerGoogleProvider:
    if settings.mcp_public_url is None:
        raise ValueError("Hosted origin required")
    directory = os.getenv("MCP_SECRETS_DIR")
    mounted = (
        {
            name: (Path(directory) / name).read_text().rstrip("\r\n")
            for name in (
                "google_client_id",
                "google_client_secret",
                "google_owner_sub",
                "mcp_proxy_signing_key",
                "mcp_storage_encryption_key",
            )
        }
        if directory
        else {}
    )
    return OwnerGoogleProvider(
        GoogleSettings.model_validate(mounted),
        settings.mcp_public_url,
        calendar_writes=settings.mcp_calendar_writes,
    )
