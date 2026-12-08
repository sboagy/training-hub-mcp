"""Hosted OAuth using the operator's Google identity and FastMCP's OAuth proxy."""

from contextvars import ContextVar
from html import escape
from pathlib import Path
from time import time
from urllib.parse import urlencode

from cryptography.fernet import Fernet
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.auth.redirect_validation import validate_redirect_uri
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
)
from mcp.server.auth.routes import build_metadata, cors_middleware
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, OAuthToken
from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.datastructures import URL, MutableHeaders
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from training_hub_mcp.config import Settings
from training_hub_mcp.tools.calendar import WRITE_SCOPE

# The proxy scope translation hook receives only the upstream response. Carry
# the consented local permission for the duration of a single token exchange.
_calendar_grant: ContextVar[bool] = ContextVar("calendar_grant", default=False)


class GoogleSettings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True)
    google_client_id: str = Field(min_length=1)
    google_client_secret: SecretStr = Field(min_length=1)
    google_owner_sub: str = Field(min_length=1)
    mcp_client_redirect_uris: list[AnyHttpUrl] = Field(min_length=1)
    mcp_proxy_signing_key: SecretStr = Field(min_length=32)
    mcp_storage_encryption_key: SecretStr
    mcp_oauth_state: Path = Path("/var/lib/training-hub-mcp/oauth")

    @field_validator("mcp_client_redirect_uris")
    @classmethod
    def exact_https_callbacks(cls, urls: list[AnyHttpUrl]) -> list[AnyHttpUrl]:
        if any(
            url.scheme != "https"
            or url.username
            or url.password
            or url.fragment
            or any(char in str(url) for char in "*?[]")
            for url in urls
        ):
            raise ValueError("Expected exact HTTPS client redirect URIs")
        return urls


class IssuerMetadata(OAuthMetadata):
    authorization_response_iss_parameter_supported: bool = True


def identify_authorization_server(
    app: ASGIApp, issuer: str, callbacks: list[str]
) -> ASGIApp:
    """Attach RFC 9207 iss to the proxy's redirects back to registered clients."""

    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        async def send_response(message: Message) -> None:
            if (
                message["type"] == "http.response.start"
                and 300 <= message["status"] < 400
            ):
                headers = MutableHeaders(scope=message)
                location = headers.get("location")
                if location and validate_redirect_uri(location, callbacks):
                    headers["location"] = str(
                        URL(location).include_query_params(iss=issuer)
                    )
            await send(message)

        await app(scope, receive, send_response)

    return wrapped


class OwnerGoogleProvider(GoogleProvider):
    def __init__(
        self, config: GoogleSettings, origin: AnyHttpUrl, *, calendar_writes: bool
    ) -> None:
        self.calendar_writes = calendar_writes
        self.owner_sub = config.google_owner_sub
        self.google_audience = config.google_client_id
        self.origin = origin
        self.callbacks = [str(url) for url in config.mcp_client_redirect_uris]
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
            valid_scopes=["openid", WRITE_SCOPE] if calendar_writes else ["openid"],
            extra_authorize_params={"scope": "openid"},
            forward_resource=False,
            enable_cimd=False,
            allowed_client_redirect_uris=self.callbacks,
            client_storage=storage,
            jwt_signing_key=config.mcp_proxy_signing_key.get_secret_value(),
        )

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
        if WRITE_SCOPE in scopes and not self.calendar_writes:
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
            return create_secure_html_response(
                "Authorization expired.", status_code=400
            )
        if WRITE_SCOPE not in txn.scopes:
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
        notice = (
            '<div class="info-box"><p>This connection can edit saved workouts and '
            "create, schedule, move, and remove workouts from your Garmin calendar.</p>"
            f'<p><a href="{escape(read_url, quote=True)}">'
            "Continue with read-only access</a></p></div>"
        ).encode()
        marker = b'<form id="consentForm"'
        body = bytes(page.body)
        if marker not in body:
            return create_secure_html_response(
                "Calendar consent unavailable.", status_code=503
            )
        page.body = body.replace(marker, notice + marker, 1).replace(
            b">Allow Access</button>", b">Allow calendar changes</button>", 1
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
        return ["openid", WRITE_SCOPE] if _calendar_grant.get() else ["openid"]

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        grant = _calendar_grant.set(
            self.calendar_writes and WRITE_SCOPE in authorization_code.scopes
        )
        try:
            return await super().exchange_authorization_code(client, authorization_code)
        finally:
            _calendar_grant.reset(grant)

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        grant = _calendar_grant.set(
            self.calendar_writes
            and WRITE_SCOPE in refresh_token.scopes
            and WRITE_SCOPE in scopes
        )
        try:
            return await super().exchange_refresh_token(client, refresh_token, scopes)
        finally:
            _calendar_grant.reset(grant)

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
                    IssuerMetadata.model_validate(metadata, from_attributes=True)
                )
                methods = ["GET", "OPTIONS"]
                routes[index] = Route(
                    route.path,
                    cors_middleware(handler.handle, methods),
                    methods=methods,
                )
            elif route.path in {"/authorize", "/consent", "/auth/callback"}:
                route.app = identify_authorization_server(
                    route.app, str(self.origin), self.callbacks
                )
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
        scopes = (
            ["openid", WRITE_SCOPE]
            if WRITE_SCOPE in grant_scopes.split()
            else ["openid"]
        )
        return validated.model_copy(update={"scopes": scopes})


def hosted_auth(settings: Settings) -> OwnerGoogleProvider:
    if settings.mcp_public_url is None:
        raise ValueError("Hosted origin required")
    return OwnerGoogleProvider(
        GoogleSettings.model_validate({}),
        settings.mcp_public_url,
        calendar_writes=settings.mcp_calendar_writes,
    )
