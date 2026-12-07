"""Hosted OAuth using the operator's Google identity and FastMCP's OAuth proxy."""

from pathlib import Path
from time import time

from cryptography.fernet import Fernet
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.auth.redirect_validation import validate_redirect_uri
from key_value.aio.stores.filetree import FileTreeStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.routes import build_metadata, cors_middleware
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthMetadata
from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.datastructures import URL, MutableHeaders
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from training_hub_mcp.config import Settings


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
    def __init__(self, config: GoogleSettings, origin: AnyHttpUrl) -> None:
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
            valid_scopes=["openid"],
            forward_resource=False,
            enable_cimd=False,
            allowed_client_redirect_uris=self.callbacks,
            client_storage=storage,
            jwt_signing_key=config.mcp_proxy_signing_key.get_secret_value(),
        )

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
            or validated.expires_at is None
            or validated.expires_at <= time()
        ):
            return None
        return validated


def hosted_auth(settings: Settings) -> OwnerGoogleProvider:
    if settings.mcp_public_url is None:
        raise ValueError("Hosted origin required")
    return OwnerGoogleProvider(
        GoogleSettings.model_validate({}), settings.mcp_public_url
    )
