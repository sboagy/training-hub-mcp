from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from training_hub_mcp.adapters.calendar import CalendarEditor
from training_hub_mcp.adapters.garmin import GarminAdapter
from training_hub_mcp.adapters.synthetic import SyntheticGarmin
from training_hub_mcp.state import CalendarState
from training_hub_mcp.tools.calendar import register_calendar


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("instant", "today"),
    [
        (datetime(2026, 3, 8, 4, 30, tzinfo=UTC), date(2026, 3, 7)),
        (datetime(2026, 11, 1, 3, 30, tzinfo=UTC), date(2026, 10, 31)),
    ],
)
async def test_due_window_in_athletes_zone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, instant: datetime, today: date
) -> None:
    editor = CalendarEditor(CalendarState(tmp_path / "calendar.sqlite"))
    provider = SyntheticGarmin()
    ids = {offset: uuid4() for offset in (-1, 0, 13, 14)}
    for offset, request in ids.items():
        editor.schedule(provider, request, today + timedelta(days=offset), 4)
    clock = Mock()
    clock.now.side_effect = instant.astimezone
    monkeypatch.setattr("training_hub_mcp.tools.calendar.datetime", clock)
    from fastmcp import Client, FastMCP

    server = FastMCP("fixture")
    register_calendar(
        server, GarminAdapter(lambda: provider), editor, ZoneInfo("America/New_York")
    )
    async with Client(server) as reader:
        result = await reader.call_tool("garmin_list_due_runs")
        assert result.structured_content is not None
        runs = result.structured_content["result"]
        assert [run["occurrence_id"] for run in runs] == [str(ids[0]), str(ids[13])]
        again = await reader.call_tool("garmin_list_due_runs")
        assert again.structured_content == result.structured_content


def test_due_scan_requires_pending_matching_provider_entry(tmp_path: Path) -> None:
    provider = SyntheticGarmin()
    editor = CalendarEditor(CalendarState(tmp_path / "calendar.sqlite"))
    day = date(2000, 1, 2)
    stale = editor.schedule(provider, uuid4(), day, 4)
    assert stale.schedule_id is not None
    provider.reschedule_workout(stale.schedule_id, "2000-01-03")
    reserved = editor.schedule(provider, uuid4(), day, 4)
    assert reserved.schedule_id is not None
    editor.state.reserve(reserved.schedule_id, None)
    # The fixture also contains an independently scheduled run on this date.
    assert editor.due_runs(provider, day) == []
