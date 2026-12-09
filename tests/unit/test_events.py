from pathlib import Path
from uuid import uuid4

import pytest
from fastmcp.exceptions import ToolError
from pydantic import JsonValue, ValidationError

from training_hub_mcp.adapters.events import (
    EventChanges,
    NewEvent,
    create_event,
    edit_event,
    primary_event,
)
from training_hub_mcp.adapters.synthetic import SyntheticGarmin
from training_hub_mcp.state import CalendarState


def test_interrupted_post_cannot_duplicate_an_event(tmp_path: Path) -> None:
    class LostResponse(SyntheticGarmin):
        calls = 0

        def create_calendar_event(self, event: dict[str, JsonValue]) -> object:
            super().create_calendar_event(event)
            self.calls += 1
            raise TimeoutError

    client = LostResponse()
    path = tmp_path / "state.sqlite"
    state = CalendarState(path)
    request = uuid4()
    spec = NewEvent.model_validate({"name": "Fixture race", "day": "2000-05-07"})
    with pytest.raises(TimeoutError):
        create_event(client, state, request, spec)
    reopened = CalendarState(path)
    with pytest.raises(ToolError, match="outcome_unknown"):
        create_event(client, reopened, request, spec)
    different = spec.model_copy(update={"name": "Other race"})
    with pytest.raises(ToolError, match="request_id_conflict"):
        create_event(client, reopened, request, different)
    assert client.calls == 1


def test_event_edit_preserves_provider_metadata_and_can_clear_goal() -> None:
    client = SyntheticGarmin()
    client.create_calendar_event(
        {
            "eventName": "Fixture",
            "date": "2000-01-09",
            "courseId": 17,
            "eventCustomization": {
                "isPrimaryEvent": True,
                "trainingPlanId": 23,
                "customGoal": {"unit": "second", "value": 50, "unitType": "time"},
            },
        }
    )
    before = primary_event(client)
    assert before and before.id == 1
    changes = EventChanges.model_validate(
        {
            "goal_time_seconds": None,
            "start": {"time": "09:30", "timezone": "America/New_York"},
        }
    )
    actual = edit_event(client, 1, changes).model_dump(mode="json")
    assert actual["courseId"] == 17
    assert actual["eventCustomization"] == {
        "isPrimaryEvent": True,
        "trainingPlanId": 23,
        "customGoal": None,
    }
    assert actual["eventTimeLocal"] == {
        "startTimeHhMm": "09:30",
        "timeZoneId": "America/New_York",
    }


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"day": None},
        {"name": "   "},
        {"distance": {"value": 0, "unit": "mile"}},
        {"start": {"time": "25:01", "timezone": "UTC"}},
        {"start": {"time": "05:00", "timezone": "Unknown/Place"}},
    ],
)
def test_invalid_event_changes_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        EventChanges.model_validate(changes)
