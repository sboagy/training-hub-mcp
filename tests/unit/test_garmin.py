import asyncio
import threading
from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastmcp import FastMCP
from garminconnect.exceptions import (
    GarminConnectAuthenticationError,
    GarminConnectNotFoundError,
    GarminConnectTooManyRequestsError,
)

from training_hub_mcp.adapters import garmin
from training_hub_mcp.adapters.garmin import GarminAdapter, ProviderError, token_session
from training_hub_mcp.adapters.synthetic import DAY, SyntheticGarmin
from training_hub_mcp.tools.garmin import register

DAY_KEY = date.fromisoformat(DAY)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sport", "provider_filter", "expected_ids"),
    [
        ("strength_training", None, [4, 2]),
        (None, None, [4, 3, 2, 1]),
        ("running", "running", [3]),
    ],
)
async def test_activity_search_filters_strength_locally(
    sport: str | None, provider_filter: str | None, expected_ids: list[int]
) -> None:
    provider = Mock(spec=SyntheticGarmin)
    run = {"activityId": 3, "activityType": {"typeKey": "running"}}
    provider.get_activities_by_date.return_value = (
        [run]
        if provider_filter
        else [
            {"activityId": 4, "activityType": {"typeKey": "strength_training"}},
            run,
            {"activityId": 2, "activityTypeDTO": {"typeKey": "strength_training"}},
            {"activityId": 1, "activityType": {"typeKey": "fitness_equipment"}},
        ]
    )
    server = FastMCP("offline")
    register(server, GarminAdapter(lambda: provider))
    args = {"start_date": "2000-01-01", "end_date": "2000-01-30"}
    if sport is not None:
        args["sport_type"] = sport
    response = await server.call_tool("garmin_list_activities", args)
    provider.get_activities_by_date.assert_called_once_with(
        "2000-01-01", "2000-01-30", provider_filter
    )
    data = response.structured_content
    assert data is not None
    assert [item["activity_id"] for item in data["result"]] == expected_ids


@pytest.mark.asyncio
async def test_concurrent_reads_share_one_session_and_serialize() -> None:
    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    class SlowProvider(SyntheticGarmin):
        def get_stats(self, day: str) -> object:
            calls.append(day)
            entered.set()
            assert release.wait(5)
            return super().get_stats(day)

    connect = Mock(return_value=SlowProvider())
    adapter = GarminAdapter(connect)
    first = asyncio.create_task(adapter.readiness(DAY_KEY))
    assert await asyncio.to_thread(entered.wait, 5)
    second = asyncio.create_task(adapter.readiness(DAY_KEY))
    await asyncio.sleep(0)
    assert calls == [DAY]
    release.set()
    assert await first == await second
    assert calls == [DAY, DAY]
    connect.assert_called_once_with()


@pytest.mark.parametrize(
    ("exception", "code", "delay"),
    [
        (GarminConnectAuthenticationError, "reauth_required", 60),
        (GarminConnectTooManyRequestsError, "provider_rate_limited", 300),
        (ValueError, "provider_unavailable", 15),
    ],
)
@pytest.mark.asyncio
async def test_provider_backoff_and_recovery(
    monkeypatch: pytest.MonkeyPatch, exception: type[Exception], code: str, delay: int
) -> None:
    clock = Mock(return_value=0)
    monkeypatch.setattr(garmin, "monotonic", clock)
    connect = Mock(
        side_effect=[exception("synthetic-secret-marker"), SyntheticGarmin()]
    )
    adapter = GarminAdapter(connect)
    for timestamp in (0, delay - 1):
        clock.return_value = timestamp
        with pytest.raises(ProviderError) as error:
            await adapter.readiness(DAY_KEY)
        assert str(error.value) == code
    connect.assert_called_once()
    clock.return_value = delay
    assert (await adapter.readiness(DAY_KEY)).stats.active_kcal == 125


@pytest.mark.asyncio
async def test_missing_optional_measurements() -> None:
    class Partial(SyntheticGarmin):
        def get_sleep_data(self, day: str) -> object:
            return None

        def get_hrv_data(self, day: str) -> object:
            raise GarminConnectNotFoundError()

    result = await GarminAdapter(Partial).readiness(DAY_KEY)
    assert result.sleep_seconds is result.overnight_hrv_ms is None
    assert result.stats.resting_hr_bpm == 60


def test_saved_session_uses_token_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctor = Mock()
    monkeypatch.setattr(garmin, "Garmin", ctor)
    with pytest.raises(GarminConnectAuthenticationError):
        token_session(tmp_path)
    ctor.assert_not_called()
    (tmp_path / "garmin_tokens.json").touch()
    token_session(tmp_path)
    ctor.assert_called_once_with(retry_attempts=0)
    ctor.return_value.login.assert_called_once_with(str(tmp_path))
