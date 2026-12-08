import asyncio
import base64
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastmcp.exceptions import ToolError

from training_hub_mcp.adapters import cronometer_live
from training_hub_mcp.adapters.cronometer import Export
from training_hub_mcp.adapters.cronometer_cache import CachedCronometer
from training_hub_mcp.adapters.cronometer_live import LiveExports, Session, SessionStore


class ExportFixture(LiveExports):
    def __init__(self, store: SessionStore) -> None:
        super().__init__(store)
        self.requests: list[tuple[Export, date, date]] = []
        self.csv = ""

    def fetch(self, session: Session, kind: Export, start: date, end: date) -> str:
        self.requests.append((kind, start, end))
        return self.csv


def test_encrypted_session_roundtrip_and_tamper(tmp_path: Path) -> None:
    key = AESGCM.generate_key(bit_length=256)
    store = SessionStore(tmp_path, key)
    with pytest.raises(ToolError, match="reauth_required"):
        store.load()
    original = Session(owner="fixture-athlete", cookies={"sesnonce": "fixture-cookie"})
    store.save(original)
    raw = store.path.read_bytes()
    assert b"fixture" not in raw
    assert SessionStore(tmp_path, key).load() == original
    store.save(original)
    assert store.path.read_bytes() != raw
    store.path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    with pytest.raises(ToolError, match="session_storage_unavailable"):
        store.load()


def test_mac_hosted_key_reopens_only_for_same_purpose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = AESGCM.generate_key(bit_length=256)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv("CRONOMETER_SESSION_KEY", raising=False)
    monkeypatch.setenv(
        "MCP_STORAGE_ENCRYPTION_KEY", base64.urlsafe_b64encode(root).decode()
    )
    session = Session(owner="fixture", cookies={})
    cronometer_live.session_store(tmp_path, None).save(session)
    assert cronometer_live.session_store(tmp_path, None).load() == session
    wrong_store = SessionStore(tmp_path, root)
    with pytest.raises(ToolError, match="session_storage_unavailable"):
        wrong_store.load()


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (403, "", "reauth_required"),
        (429, "", "provider_rate_limited"),
        (200, "//EX AuthenticationException", "reauth_required"),
        (200, "//EX UnknownResponse", "provider_unavailable"),
    ],
)
def test_failed_export_is_a_safe_tool_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, body: str, error: str
) -> None:
    def respond(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/cronometer/app"
        return httpx2.Response(status, text=body)

    client = httpx2.Client(
        base_url="https://cronometer.com", transport=httpx2.MockTransport(respond)
    )
    monkeypatch.setattr(cronometer_live, "_client", lambda: client)
    provider = LiveExports(SessionStore(tmp_path, AESGCM.generate_key(bit_length=256)))
    session = Session(owner="42", cookies={"sesnonce": "fixture"})
    day = date(2000, 1, 1)
    with pytest.raises(ToolError, match=error):
        provider.fetch(session, "biometrics", day, day)


@pytest.mark.asyncio
async def test_biometric_cache_refresh_search_and_replacement(tmp_path: Path) -> None:
    store = SessionStore(tmp_path, AESGCM.generate_key(bit_length=256))
    store.save(Session(owner="one", cookies={}))
    provider = ExportFixture(store)
    zone = ZoneInfo("America/New_York")
    cache = CachedCronometer(tmp_path, provider, zone)
    start, end = date(2000, 1, 1), date(2000, 1, 3)
    header = "Day,Time,Metric,Unit,Amount\n"
    provider.csv = (
        header + "2000-01-01,08:00,Weight,lbs,185\n"
        "2000-01-02,08:00,Weight,lbs,184\n"
        "2000-01-03,08:00,Weight,kg,200\n"
    )
    await asyncio.gather(cache.biometrics(start, end), cache.biometrics(start, end))
    assert len(provider.requests) == 1
    reopened = CachedCronometer(tmp_path, provider, zone)
    found = await reopened.biometrics(
        start, end, metric="Weight", unit="lbs", above=184, latest_only=True
    )
    assert [row.day for row in found] == [start]
    assert len(provider.requests) == 1
    provider.csv = "unexpected header"
    with pytest.raises(ToolError, match="provider_unavailable"):
        await reopened.biometrics(start, end, force_refresh=True)
    assert len(await reopened.biometrics(start, end)) == 3
    provider.csv = header
    assert await reopened.biometrics(start, end, force_refresh=True) == []
    assert await reopened.biometrics(start, end) == []
    assert len(provider.requests) == 3
    store.save(Session(owner="two", cookies={}))
    await reopened.biometrics(start, end)
    assert len(provider.requests) == 4


@pytest.mark.asyncio
async def test_recent_nutrition_once_daily(tmp_path: Path) -> None:
    store = SessionStore(tmp_path, AESGCM.generate_key(bit_length=256))
    store.save(Session(owner="example", cookies={}))
    zone = ZoneInfo("UTC")
    day = datetime.now(zone).date()
    provider = ExportFixture(store)
    provider.csv = (
        "Date,Energy (kcal),Protein (g),Carbs (g),Fat (g),Fiber (g)\n"
        + f"{day},0,30,45,15,\n"
    )
    cache = CachedCronometer(tmp_path, provider, zone)
    records = await cache.nutrition(day, day)
    assert records[0].kcal == 0
    assert records[0].fiber_g is None
    assert await cache.nutrition(day, day) == records
    assert len(provider.requests) == 1
    assert (day - provider.requests[0][1]).days == 6
