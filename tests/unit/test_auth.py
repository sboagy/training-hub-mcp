import re
import secrets
from pathlib import Path
from time import time
from unittest.mock import AsyncMock

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError
from starlette.types import Receive, Scope, Send

from training_hub_mcp.config import Settings
from training_hub_mcp.hosted import hosted_auth
from training_hub_mcp.server import create_http_app


@pytest.fixture
def hosted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    for name, value in {
        "GOOGLE_CLIENT_ID": "fixture-client",
        "GOOGLE_CLIENT_SECRET": secrets.token_hex(24),
        "GOOGLE_OWNER_SUB": "fixture-owner",
        "MCP_CLIENT_REDIRECT_URIS": '["https://chat.example.invalid/callback"]',
        "MCP_PROXY_SIGNING_KEY": secrets.token_hex(32),
        "MCP_STORAGE_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "MCP_OAUTH_STATE": str(tmp_path),
        "MCP_PUBLIC_URL": "https://hub.example.invalid",
        "GARMIN_SOURCE": "synthetic",
    }.items():
        monkeypatch.setenv(name, value)
    return Settings()


@pytest.mark.asyncio
async def test_hosted_discovery_and_registration(hosted: Settings) -> None:
    app = create_http_app(hosted)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://hub.example.invalid"
    ) as http:
        denied = await http.post("/mcp")
        assert denied.status_code == 401
        metadata_url = (
            "https://hub.example.invalid/.well-known/oauth-protected-resource/mcp"
        )
        assert metadata_url in denied.headers["www-authenticate"]
        resource = (await http.get(metadata_url)).json()
        assert resource["resource"] == "https://hub.example.invalid/mcp"
        auth = (await http.get("/.well-known/oauth-authorization-server")).json()
        assert auth["authorization_response_iss_parameter_supported"] is True
        assert resource["authorization_servers"] == [auth["issuer"]]
        assert "S256" in auth["code_challenge_methods_supported"]
        register = auth["registration_endpoint"]
        for callback, status in (
            ("https://chat.example.invalid/callback", 201),
            ("https://unknown.example.invalid/callback", 400),
        ):
            response = await http.post(
                register,
                json={
                    "redirect_uris": [callback],
                    "token_endpoint_auth_method": "none",
                },
            )
            assert response.status_code == status
            if status == 201:
                registered = await hosted_auth(hosted).get_client(
                    response.json()["client_id"]
                )
                assert registered is not None
                assert registered.redirect_uris
                assert str(registered.redirect_uris[0]) == callback


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "deny", "invalid_scope"])
async def test_authorization_response_issuer(
    hosted: Settings, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    monkeypatch.setattr(
        "authlib.integrations.httpx_client.AsyncOAuth2Client.fetch_token",
        AsyncMock(return_value={"access_token": secrets.token_urlsafe(32)}),
    )
    origin = "https://hub.example.invalid"
    callback = "https://chat.example.invalid/callback"
    app = create_http_app(hosted)

    async def behind_proxy(scope: Scope, receive: Receive, send: Send) -> None:
        await app({**scope, "scheme": "http"}, receive, send)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=behind_proxy), base_url=origin
    ) as http:
        metadata = (await http.get("/.well-known/oauth-authorization-server")).json()
        registration = await http.post(
            "/register", json={"redirect_uris": [callback], "scope": "openid"}
        )
        assert registration.status_code == 201
        state = "fixture + state"
        response = await http.get(
            "/authorize",
            params={
                "client_id": registration.json()["client_id"],
                "response_type": "code",
                "code_challenge": secrets.token_urlsafe(32),
                "code_challenge_method": "S256",
                "redirect_uri": callback,
                "resource": origin + "/mcp",
                "scope": "other" if action == "invalid_scope" else "openid",
                "state": state,
            },
        )
        if action != "invalid_scope":
            consent = httpx.URL(response.headers["location"])
            assert consent.path == "/consent"
            assert "iss" not in consent.params
            page = await http.get(consent)
            csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
            assert csrf
            transaction = consent.params["txn_id"]
            response = await http.post(
                "/consent",
                headers={"Origin": origin},
                data={"action": action, "txn_id": transaction, "csrf_token": csrf[1]},
            )
            if action == "approve":
                google = httpx.URL(response.headers["location"])
                assert google.host == "accounts.google.com"
                assert "iss" not in google.params
                response = await http.get(
                    "/auth/callback", params={"code": "fixture", "state": transaction}
                )
        assert response.status_code == 302
        result = httpx.URL(response.headers["location"])
        assert str(result.copy_with(query=None)) == callback
        assert result.params.get_list("iss") == [metadata["issuer"]]
        assert result.params["state"] == state
        if action == "approve":
            assert result.params["code"]
        else:
            assert result.params["error"] == (
                "access_denied" if action == "deny" else "invalid_scope"
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sub", "aud", "offset", "allowed"),
    [
        ("fixture-owner", "fixture-client", 60, True),
        ("other-user", "fixture-client", 60, False),
        ("fixture-owner", "other-client", 60, False),
        ("fixture-owner", "fixture-client", -1, False),
    ],
)
async def test_hosted_owner_only(
    hosted: Settings,
    monkeypatch: pytest.MonkeyPatch,
    sub: str,
    aud: str,
    offset: int,
    allowed: bool,
) -> None:
    from fastmcp.server.auth import AccessToken
    from fastmcp.server.auth.providers.google import GoogleProvider

    validated = AccessToken(
        token=secrets.token_hex(32),
        client_id=sub,
        scopes=["openid"],
        expires_at=int(time()) + offset,
        claims={"sub": sub, "aud": aud},
    )
    monkeypatch.setattr(
        GoogleProvider, "load_access_token", AsyncMock(return_value=validated)
    )
    assert (await hosted_auth(hosted).verify_token("fixture") is not None) == allowed


@pytest.mark.parametrize(
    "overrides",
    [
        {"mcp_auth_mode": "local", "mcp_public_url": "https://hub.example.invalid"},
        {"mcp_auth_mode": "local", "mcp_host": "192.0.2.1"},
        {"mcp_auth_mode": "fixture-jwt", "garmin_source": "live"},
    ],
)
def test_public_or_live_test_profiles_rejected(overrides: dict[str, str]) -> None:
    values = {"mcp_bearer_token": secrets.token_hex(32)} | overrides
    with pytest.raises(ValidationError):
        Settings.model_validate(values)
