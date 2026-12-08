import json
from copy import deepcopy
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

from training_hub_mcp.adapters.calendar import CalendarEditor
from training_hub_mcp.adapters.run_edit import RunEditSpec, records
from training_hub_mcp.adapters.run_template import CreateRunSpec
from training_hub_mcp.adapters.synthetic import SyntheticGarmin
from training_hub_mcp.adapters.workout_edit import ScheduledRunEditor
from training_hub_mcp.state import CalendarState

FIRST = date(2000, 1, 4)
SECOND = date(2000, 1, 7)
SOURCE = CreateRunSpec.model_validate(
    {
        "name": "Fixture",
        "description": "Original plan",
        "steps": [
            {"seconds": 90, "kind": "warmup"},
            {
                "repetitions": 3,
                "steps": [
                    {
                        "seconds": 60,
                        "description": "Relax",
                        "target": {
                            "unit": "percent_cp",
                            "low": 70,
                            "high": 80,
                            "critical_power_watts": 200,
                        },
                    },
                    {"kind": "recovery", "seconds": 30},
                ],
            },
        ],
    }
)
POWER_CHANGE = RunEditSpec.model_validate(
    {
        "step_edits": [
            {"step_order": 3, "target": {"unit": "watts", "low": 190, "high": 220}}
        ]
    }
)


def test_date_copy_keeps_every_unedited_garmin_field(tmp_path: Path) -> None:
    provider = SyntheticGarmin()
    calendar = CalendarEditor(CalendarState(tmp_path / "calendar.sqlite"))
    editor = ScheduledRunEditor(calendar)
    original = calendar.schedule(provider, uuid4(), FIRST, SOURCE)
    wid, sid = original.workout_id, original.schedule_id
    assert wid
    assert sid
    sibling = calendar.schedule(provider, uuid4(), SECOND, wid)
    assert sibling.schedule_id
    before = provider.get_workout_by_id(wid)
    segment = records(before["workoutSegments"])[0]
    step = records(records(segment["workoutSteps"])[1]["workoutSteps"])[0]
    step["providerExtension"] = {"field": None}
    segment["providerScore"] = 7
    provider.update_workout(wid, json.dumps(before))
    request = uuid4()
    editor.apply(provider, request, sid, FIRST, POWER_CHANGE, "preview")
    updated = editor.apply(
        provider, request, sid, FIRST, POWER_CHANGE, "confirmed_date_copy"
    )
    assert provider.get_workout_by_id(wid) == before
    assert calendar.entry(provider, sibling.schedule_id).workout_id == wid
    expected = deepcopy(before)
    target = records(
        records(records(expected["workoutSegments"])[0]["workoutSteps"])[1][
            "workoutSteps"
        ]
    )[0]
    target.update(targetValueOne=190, targetValueTwo=220, description="Relax")
    expected["workoutId"] = updated.workout_id
    assert provider.get_workout_by_id(updated.workout_id) == expected


def test_saved_template_reconciles_lost_put_without_reapplying(tmp_path: Path) -> None:
    class LostResponse(SyntheticGarmin):
        writes = 0

        def update_workout(self, workout_id: int, payload: str) -> object:
            super().update_workout(workout_id, payload)
            self.writes += 1
            raise TimeoutError

    path = tmp_path / "calendar.sqlite"
    provider = LostResponse()
    calendar = CalendarEditor(CalendarState(path))
    editor = ScheduledRunEditor(calendar)
    wid = calendar.create_template(provider, uuid4(), SOURCE).workout_id
    edit = RunEditSpec.model_validate(
        {
            "description": None,
            "step_edits": [
                {"step_order": 2, "repetitions": 2, "skip_last_rest": True},
                {
                    "step_order": 3,
                    "seconds": 40,
                    "target": None,
                    "secondary_target": {"unit": "heart_rate_zone", "zone": 3},
                },
            ],
        }
    )
    request = uuid4()
    with pytest.raises(TimeoutError):
        editor.library(provider, request, wid, edit)
    other = uuid4()
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        editor.library(provider, other, wid, POWER_CHANGE)
    reopened = ScheduledRunEditor(CalendarEditor(CalendarState(path)))
    assert reopened.library(provider, request, wid, edit).workout_id == wid
    assert provider.writes == 1
    doc = provider.get_workout_by_id(wid)
    assert doc["description"] is None
    assert doc["estimatedDurationInSecs"] == 200
    segment = records(doc["workoutSegments"])[0]
    group = records(segment["workoutSteps"])[1]
    assert group["numberOfIterations"] == group["endConditionValue"] == 2
    assert group["skipLastRestStep"] is True
    step = records(group["workoutSteps"])[0]
    assert step["secondaryZoneNumber"] == 3
    assert step["targetValueOne"] is None
    assert step["description"] == "Relax"
    with pytest.raises(ToolError, match="request_id_conflict"):
        reopened.library(provider, request, wid, POWER_CHANGE)


def test_replace_steps_preserves_identity_and_shared_dates(tmp_path: Path) -> None:
    provider = SyntheticGarmin()
    calendar = CalendarEditor(CalendarState(tmp_path / "calendar.sqlite"))
    editor = ScheduledRunEditor(calendar)
    wid = calendar.create_template(provider, uuid4(), SOURCE).workout_id
    entries = [
        calendar.schedule(provider, uuid4(), day, wid) for day in (FIRST, SECOND)
    ]
    spec = RunEditSpec.model_validate(
        {"steps": [{"meters": 400}, {"lap_button": True}], "duration_seconds": 180}
    )
    request = uuid4()
    assert editor.library(provider, request, wid, spec).workout_id == wid
    doc = provider.get_workout_by_id(wid)
    assert doc["description"] == "Original plan"
    segment = records(doc["workoutSegments"])[0]
    a, b = records(segment["workoutSteps"])
    assert a["endConditionValue"] == 400
    assert b["endCondition"] == {"conditionTypeId": 1, "conditionTypeKey": "lap.button"}
    for entry in entries:
        assert entry.schedule_id
        assert calendar.entry(provider, entry.schedule_id) == entry


def test_invalid_edits_never_reserve_or_mutate(tmp_path: Path) -> None:
    provider = SyntheticGarmin()
    calendar = CalendarEditor(CalendarState(tmp_path / "calendar.sqlite"))
    editor = ScheduledRunEditor(calendar)
    wid = calendar.create_template(provider, uuid4(), SOURCE).workout_id
    baseline = provider.get_workout_by_id(wid)
    for fields, message in [
        ({"step_edits": [{"step_order": 99, "target": None}]}, "step_order_missing"),
        ({"step_edits": [{"step_order": 2, "target": None}]}, "expected_executable"),
        ({"steps": [{"meters": 500}]}, "supply_estimated_duration"),
        ({"duration_seconds": 1}, "duration_must_match_steps"),
    ]:
        spec = RunEditSpec.model_validate(fields)
        request = uuid4()
        with pytest.raises(ToolError, match=message):
            editor.library(provider, request, wid, spec)
    assert provider.get_workout_by_id(wid) == baseline
    assert editor.library(provider, uuid4(), wid, POWER_CHANGE).workout_id == wid


@pytest.mark.parametrize(
    "spec",
    [
        {},
        {"steps": []},
        {"name": None},
        {"step_edits": [{"step_order": 1, "meters": 100, "seconds": 2}]},
        {
            "step_edits": [
                {"step_order": 1, "description": "a"},
                {"step_order": 1, "seconds": 8},
            ]
        },
        {
            "step_edits": [{"step_order": 1, "description": "a"}],
            "steps": [{"seconds": 30}],
        },
    ],
)
def test_invalid_partial_input(spec: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RunEditSpec.model_validate(spec)
