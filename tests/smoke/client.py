"""External MCP client and short-lived fixture issuer for Compose acceptance."""

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from training_hub_mcp.server import FIXTURE_AUDIENCE, FIXTURE_ISSUER, READ_SCOPE


def issue(directory: Path) -> None:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    (directory / "issuer.pem").write_bytes(public)
    (directory / "issuer.pem").chmod(0o644)
    claims: dict[str, object] = {
        "iss": FIXTURE_ISSUER,
        "aud": FIXTURE_AUDIENCE,
        "sub": "fixture",
        "scope": READ_SCOPE,
        "exp": datetime.now(UTC) + timedelta(minutes=20),
    }
    variants: dict[str, dict[str, object]] = {
        "token": {},
        "audience": {"aud": "other"},
        "issuer": {"iss": "other"},
        "expired": {"exp": 1},
        "scope": {"scope": "other"},
    }
    for name, overrides in variants.items():
        (directory / name).write_text(
            jwt.encode(claims | overrides, private, algorithm="RS256")
        )


async def probe(origin: str, token_path: Path) -> None:
    token = await asyncio.to_thread(token_path.read_text)
    url = origin + "/mcp"
    async with httpx.AsyncClient() as http:
        for headers in ({}, {"Authorization": "Bearer invalid"}):
            reply = await http.post(url, headers=headers)
            assert reply.status_code == 401
            assert "bearer" in reply.headers["www-authenticate"].lower()
        for name in ("audience", "issuer", "expired", "scope"):
            invalid_token = await asyncio.to_thread(
                token_path.with_name(name).read_text
            )
            denied = await http.post(
                url, headers={"Authorization": "Bearer " + invalid_token}
            )
            assert denied.status_code in (401, 403)
        bad_host = await http.post(
            url,
            headers={"Host": "untrusted.invalid", "Authorization": "Bearer " + token},
        )
        assert bad_host.status_code in (400, 403, 421)
    transport = StreamableHttpTransport(
        url, headers={"Authorization": "Bearer " + token}
    )
    async with Client(transport) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        expected = {
            "garmin_get_calendar": {"start_date", "end_date"},
            "garmin_get_daily_readiness": {"date_ymd"},
            "garmin_list_activities": {"start_date", "end_date", "sport_type"},
            "garmin_get_activity_details": {"activity_id"},
            "garmin_get_body_composition": {"start_date", "end_date"},
        }
        assert {
            name: set(t.inputSchema["properties"]) for name, t in tools.items()
        } == expected
        result = await client.call_tool(
            "garmin_get_daily_readiness", {"date_ymd": "2000-01-02"}
        )
        assert result.structured_content is not None
        assert result.structured_content["sleep_seconds"] == 27000
        assert result.structured_content["stats"]["active_kcal"] == 125
        interval = {"start_date": "2000-01-02", "end_date": "2000-01-02"}
        calendar = await client.call_tool("garmin_get_calendar", interval)
        assert calendar.structured_content is not None
        assert calendar.structured_content["result"] == [
            {
                "day": "2000-01-02",
                "schedule_id": 12,
                "workout_id": 4,
                "workout_name": "Example workout",
                "scheduled_name": None,
                "sport": "running",
            }
        ]
        listed = await client.call_tool("garmin_list_activities", interval)
        assert listed.structured_content is not None
        assert listed.structured_content["result"][0]["activity_id"] == 1
        details = await client.call_tool(
            "garmin_get_activity_details", {"activity_id": 1}
        )
        assert details.structured_content is not None
        assert details.structured_content["exercise_sets"][0]["repetitions"] == 8
        body = await client.call_tool("garmin_get_body_composition", interval)
        assert body.structured_content is not None
        assert body.structured_content["measurements"][0]["weight_g"] == 70000
        invalid = await client.call_tool(
            "garmin_get_daily_readiness",
            {"date_ymd": "synthetic-secret-marker"},
            raise_on_error=False,
        )
        assert invalid.is_error
        assert "synthetic-secret-marker" not in str(invalid.content)
    print("Authenticated MCP discovery, tool call and rejection checks passed.")


if __name__ == "__main__":
    if sys.argv[1] == "issue":
        issue(Path(sys.argv[2]))
    else:
        asyncio.run(probe(sys.argv[2], Path(sys.argv[3])))
