import base64
import json
import re
import secrets
from hashlib import sha256
from html import unescape
from pathlib import Path
from time import time
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from mcp.shared.auth import OAuthToken
from pydantic import ValidationError
from starlette.types import Receive, Scope, Send

from training_hub_mcp.config import Settings
from training_hub_mcp.hosted import hosted_auth
from training_hub_mcp.server import create_http_app, create_server
from training_hub_mcp.tools.calendar import BENCHMARK_SCOPE, WRITE_SCOPE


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
        "fastmcp.server.auth.oauth_proxy.upstream.AsyncOAuth2Client.fetch_token",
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


async def link_test_client(
    http: httpx.AsyncClient,
    *,
    client_id: str,
    read_only: bool = False,
    calendar_only: bool = False,
    callback: str = "https://chat.example.invalid/callback",
) -> OAuthToken:
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    response = await http.get(
        "/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": callback,
            "response_type": "code",
            "state": "fixture",
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        },
    )
    consent = httpx.URL(response.headers["location"])
    page = await http.get(consent)
    if read_only or calendar_only:
        assert "Allow calendar and benchmark changes" in page.text
        choice = "calendar changes only" if calendar_only else "read-only access"
        link = re.search(rf'<a href="([^"]+)">Continue with {choice}</a>', page.text)
        assert link is not None
        response = await http.get(unescape(link[1]))
        consent = httpx.URL(response.headers["location"])
        page = await http.get(consent)
        assert ("Allow calendar changes" in page.text) == calendar_only
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert csrf is not None
    response = await http.post(
        "/consent",
        headers={"Origin": str(http.base_url).rstrip("/")},
        data={
            "action": "approve",
            "txn_id": consent.params["txn_id"],
            "csrf_token": csrf[1],
        },
    )
    google = httpx.URL(response.headers["location"])
    assert google.params["scope"] == "openid"
    response = await http.get(
        "/auth/callback", params={"state": google.params["state"], "code": "fixture"}
    )
    code = httpx.URL(response.headers["location"]).params["code"]
    response = await http.post(
        "/token",
        data={
            "client_id": client_id,
            "grant_type": "authorization_code",
            "redirect_uri": callback,
            "code_verifier": verifier,
            "code": code,
        },
    )
    response.raise_for_status()
    return OAuthToken.model_validate(response.json())


async def registered_client(http: httpx.AsyncClient) -> str:
    response = await http.post(
        "/register",
        json={
            "redirect_uris": ["https://chat.example.invalid/callback"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert response.status_code == 201
    return str(response.json()["client_id"])


async def list_hosted_tools(http: httpx.AsyncClient, token: str) -> set[str]:
    response = await http.post(
        "/mcp",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    response.raise_for_status()
    tools = {tool["name"]: tool for tool in response.json()["result"]["tools"]}
    for name in (
        "garmin_search_strength_exercises",
        "garmin_get_workout_step_schema",
        "garmin_get_strength_prescription",
    ):
        assert tools[name]["annotations"]["readOnlyHint"] is True
    details = json.dumps(tools["garmin_get_activity_details"]["outputSchema"])
    assert all(k in details for k in ("weight_kg", "probability", "workout_step_index"))
    template = json.dumps(tools["garmin_get_workout_template"]["outputSchema"])
    assert all(k in template for k in ("exerciseName", "weightValue", "stepOrder"))
    assert tools["garmin_get_calendar"]["annotations"] == {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
    }
    if "garmin_create_and_schedule_workout" in tools:
        for tool_name in (
            "garmin_create_workout_template",
            "garmin_create_and_schedule_workout",
            "garmin_edit_workout_template",
            "garmin_edit_scheduled_workout",
        ):
            schema = tools[tool_name]["inputSchema"]
            data = json.dumps(schema)
            assert all(
                field in data
                for field in (
                    "category",
                    "exercise",
                    "reps",
                    "manual",
                    "verbal",
                    "bodyweight",
                    "benchmark_load",
                    "heart_rate_bpm",
                    "segments",
                    "repetitions",
                )
            )
            if "edit" in tool_name:
                assert "step_edits" in data
                assert "step_order" in data
            for ref in re.findall(r'"#/\$defs/([^"]+)"', data):
                assert ref in schema["$defs"]
        assert (
            tools["garmin_create_and_schedule_workout"]["annotations"][
                "destructiveHint"
            ]
            is False
        )
    return set(tools)


@pytest.mark.asyncio
async def test_hosted_calendar_grants(
    hosted: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp.server.auth import AccessToken
    from fastmcp.server.auth.providers.google import GoogleTokenVerifier

    google_tokens = {
        "access_token": secrets.token_urlsafe(32),
        "refresh_token": secrets.token_urlsafe(32),
        "scope": "openid",
        "expires_in": 3600,
    }
    exchange = AsyncMock(return_value=google_tokens)
    refresh = AsyncMock(return_value=google_tokens)
    monkeypatch.setattr(
        "fastmcp.server.auth.oauth_proxy.upstream.AsyncOAuth2Client.fetch_token",
        exchange,
    )
    monkeypatch.setattr(
        "fastmcp.server.auth.oauth_proxy.upstream.AsyncOAuth2Client.refresh_token",
        refresh,
    )
    upstream = AccessToken(
        token=secrets.token_urlsafe(32),
        client_id="fixture-owner",
        scopes=["openid", WRITE_SCOPE],
        expires_at=int(time()) + 3600,
        claims={"sub": "fixture-owner", "aud": "fixture-client"},
    )
    monkeypatch.setattr(
        GoogleTokenVerifier, "verify_token", AsyncMock(return_value=upstream)
    )
    origin = "https://hub.example.invalid"
    app = create_http_app(hosted)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=origin
    ) as http:
        old_client = await registered_client(http)
        old = await link_test_client(http, client_id=old_client)

    monkeypatch.setenv("MCP_ATHLETE_TIMEZONE", "America/New_York")
    write_settings = Settings(mcp_calendar_writes=True)
    server = create_server(write_settings)
    app = server.http_app(path="/mcp", stateless_http=True, json_response=True)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=origin
        ) as http,
    ):
        metadata = await http.get("/.well-known/oauth-protected-resource/mcp")
        assert WRITE_SCOPE in metadata.json()["scopes_supported"]
        read_tools = await list_hosted_tools(http, old.access_token)
        write_tool = "garmin_create_and_schedule_workout"
        assert write_tool not in read_tools
        assert "garmin_get_calendar" in read_tools
        assert "list_workout_handoffs" in read_tools
        relinked = await link_test_client(http, client_id=old_client)
        assert relinked.scope == "openid"
        client_id = await registered_client(http)
        writer = await link_test_client(http, client_id=client_id)
        full_scope = f"openid {WRITE_SCOPE} {BENCHMARK_SCOPE}"
        assert writer.scope == full_scope
        calendar = await link_test_client(http, client_id=client_id, calendar_only=True)
        assert calendar.scope == f"openid {WRITE_SCOPE}"
        calendar_tools = await list_hosted_tools(http, calendar.access_token)
        assert write_tool in calendar_tools
        assert "garmin_set_strength_benchmark" not in calendar_tools

        reader = await link_test_client(http, client_id=client_id, read_only=True)
        assert reader.scope == "openid"
        assert await list_hosted_tools(http, reader.access_token) == read_tools
        writer_tools = await list_hosted_tools(http, writer.access_token)
        assert {
            "garmin_set_strength_benchmark",
            "garmin_clear_strength_benchmark",
        } <= writer_tools
        assert write_tool in writer_tools
        assert "reconcile_workout_handoff" not in writer_tools
        assert "resolve_workout_handoff" not in writer_tools
        assert "prepare_stryd_handoff" not in writer_tools
        assert "record_stryd_handoff" not in writer_tools
        await check_strength_tools(http, writer.access_token, reader.access_token)
        request = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": write_tool,
                "arguments": {
                    "request_id": str(uuid4()),
                    "date_ymd": "2000-01-03",
                    "workout_spec": {"name": "Fixture run", "duration_seconds": 300},
                },
            },
        }
        for bearer, authorized in (
            (old.access_token, False),
            (reader.access_token, False),
            (writer.access_token, True),
        ):
            response = await http.post(
                "/mcp",
                json=request,
                headers={
                    "Authorization": f"Bearer {bearer}",
                    "Accept": "application/json, text/event-stream",
                },
            )
            response.raise_for_status()
            reply = response.json()
            if authorized:
                assert reply["result"]["structuredContent"]["day"] == "2000-01-03"
            else:
                assert "error" in reply or reply["result"]["isError"]
        assert old.refresh_token
        denied = await http.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "client_id": old_client,
                "refresh_token": old.refresh_token,
                "scope": f"openid {WRITE_SCOPE}",
            },
        )
        assert denied.status_code == 400
        assert denied.json()["error"] == "invalid_scope"
        for grant_id, initial, expected in (
            (old_client, old, "openid"),
            (client_id, calendar, f"openid {WRITE_SCOPE}"),
            (client_id, writer, full_scope),
        ):
            assert initial.refresh_token
            response = await http.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "client_id": grant_id,
                    "refresh_token": initial.refresh_token,
                },
            )
            response.raise_for_status()
            renewed = OAuthToken.model_validate(response.json())
            assert renewed.scope == expected
            available = await list_hosted_tools(http, renewed.access_token)
            assert ("garmin_set_strength_benchmark" in available) == (
                expected == full_scope
            )
            assert (write_tool in available) == (expected != "openid")
        assert renewed.refresh_token
        narrower = await http.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": renewed.refresh_token,
                "scope": "openid",
            },
        )
        narrower.raise_for_status()
        read_renewal = OAuthToken.model_validate(narrower.json())
        assert read_renewal.scope == "openid"
        assert await list_hosted_tools(http, read_renewal.access_token) == read_tools
        assert all(
            call.kwargs["scope"] == "openid" for call in exchange.await_args_list
        )
        assert all(call.kwargs["scope"] == "openid" for call in refresh.await_args_list)


def invalid_workout_units() -> list[tuple[dict[str, object], str]]:
    return [
        ({"pool": {"length": 25, "unit": "invalid"}}, "meter or yard"),
        (
            {"steps": [{"seconds": 5, "target": {"unit": "invalid"}}]},
            "intensity target",
        ),
        (
            {"steps": [{"seconds": 5, "secondary_target": {"unit": "invalid"}}]},
            "intensity target",
        ),
        (
            {
                "steps": [
                    {
                        "seconds": 5,
                        "weight": {"mode": "manual", "value": 10, "unit": "invalid"},
                    }
                ]
            },
            "kg or lb",
        ),
    ]


async def check_strength_tools(
    http: httpx.AsyncClient, writer: str, reader: str
) -> None:
    async def call(
        name: str, arguments: dict[str, object], bearer: str
    ) -> httpx.Response:
        response = await http.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 23,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            headers={
                "Authorization": f"Bearer {bearer}",
                "Accept": "application/json, text/event-stream",
            },
        )
        response.raise_for_status()
        return response

    guide = (await call("garmin_get_workout_step_schema", {}, reader)).json()["result"][
        "structuredContent"
    ]
    create = "garmin_create_workout_template"
    result = await call(
        create,
        {"request_id": str(uuid4()), "workout_spec": guide["create_workout_spec"]},
        writer,
    )
    ref = result.json()["result"]["structuredContent"]
    revised = await call(
        "garmin_edit_workout_template",
        {**ref, "request_id": str(uuid4()), "workout_spec": guide["edit_workout_spec"]},
        writer,
    )
    assert revised.json()["result"]["structuredContent"] == ref
    current = await call("garmin_get_workout_template", ref, reader)
    leg = current.json()["result"]["structuredContent"]["workoutSegments"][0]
    assert leg["workoutSteps"][1]["workoutSteps"][0]["weightValue"] == 10
    plan = await call("garmin_get_strength_prescription", ref, reader)
    first = plan.json()["result"]["structuredContent"]["result"]
    assert first["latest_version"] == 2
    assert first["version"] == 1
    assert first["prescription"]["strength_steps"][2]["weight"] == 9.0718474
    invalid = await call(
        create,
        {
            "request_id": str(uuid4()),
            "workout_spec": {
                "name": "fixture",
                "sport": "Strength",
                "duration_seconds": 60,
                "steps": [{"exercise": "synthetic-secret-marker", "reps": 5}],
            },
        },
        writer,
    )
    assert invalid.json()["result"]["isError"]
    assert "synthetic-secret-marker" not in invalid.text
    assert "garmin_search_strength_exercises" in invalid.text
    for fields, expected in invalid_workout_units():
        spec = {"name": "Test", "duration_seconds": 5, **fields}
        response = await call(
            create, {"request_id": str(uuid4()), "workout_spec": spec}, writer
        )
        assert response.json()["result"]["isError"]
        assert expected in response.text


@pytest.mark.asyncio
async def test_independent_callbacks_survive_restart(
    hosted: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MCP_CLIENT_REDIRECT_URIS")
    monkeypatch.setattr(
        "fastmcp.server.auth.oauth_proxy.upstream.AsyncOAuth2Client.fetch_token",
        AsyncMock(
            return_value={
                "access_token": secrets.token_urlsafe(32),
                "scope": "openid",
                "expires_in": 3600,
            }
        ),
    )
    origin = "https://hub.example.invalid"
    callbacks = [
        "https://one.example.invalid/first",
        "https://two.example.invalid/second",
    ]
    ids: list[str] = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_http_app(hosted)), base_url=origin
    ) as http:
        for callback in callbacks:
            response = await http.post("/register", json={"redirect_uris": [callback]})
            assert response.status_code == 201
            ids.append(str(response.json()["client_id"]))
        for bad in (
            "http://one.example.invalid/f",
            "https://*.example.invalid/f",
            "https://one.example.invalid/f#fragment",
        ):
            response = await http.post("/register", json={"redirect_uris": [bad]})
            assert response.status_code == 400
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_http_app(hosted)), base_url=origin
    ) as http:
        for client_id, callback in zip(ids, callbacks, strict=True):
            grant = await link_test_client(http, client_id=client_id, callback=callback)
            assert grant.access_token
        response = await http.get(
            "/authorize",
            params={
                "client_id": ids[0],
                "redirect_uri": callbacks[1],
                "response_type": "code",
                "code_challenge": secrets.token_urlsafe(32),
                "code_challenge_method": "S256",
            },
        )
        assert response.status_code == 400
        assert "location" not in response.headers
