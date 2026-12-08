from pathlib import Path
from uuid import uuid4

import pytest
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

from training_hub_mcp.adapters.calendar import CalendarEditor
from training_hub_mcp.adapters.run_template import CreateRunSpec
from training_hub_mcp.adapters.synthetic import SyntheticGarmin
from training_hub_mcp.state import CalendarState


def test_targets_ending_and_original_notes() -> None:
    spec = CreateRunSpec.model_validate(
        {
            "name": "Fixture",
            "duration_seconds": 250,
            "steps": [
                {
                    "meters": 300,
                    "description": "Test cue",
                    "target": {
                        "unit": "percent_cp",
                        "low": 65,
                        "high": 75,
                        "critical_power_watts": 200,
                    },
                    "secondary_target": {"unit": "heart_rate_zone", "zone": 2},
                },
                {"lap_button": True},
                {"calories": 10},
            ],
        }
    )
    first, lap, calories = spec.workout().to_dict()["workoutSegments"][0][
        "workoutSteps"
    ]
    assert first["endConditionValue"] == 300
    assert first["endCondition"]["conditionTypeKey"] == "distance"
    assert first["targetValueOne"] == 130
    assert first["targetValueTwo"] == 150
    assert first["secondaryZoneNumber"] == 2
    assert first["description"] == "Test cue\n65-75% of 200 W CP"
    assert lap["endCondition"]["conditionTypeKey"] == "lap.button"
    assert calories["endConditionValue"] == 10


def test_skip_last_rest_and_template_retry(tmp_path: Path) -> None:
    spec = CreateRunSpec.model_validate(
        {
            "name": "Fixture",
            "steps": [
                {
                    "repetitions": 3,
                    "skip_last_rest": True,
                    "steps": [{"seconds": 30}, {"kind": "recovery", "seconds": 10}],
                }
            ],
        }
    )
    assert spec.workout().estimatedDurationInSecs == 110
    state = CalendarState(tmp_path / "occurrences.sqlite")
    provider = SyntheticGarmin()
    request = uuid4()
    ref = CalendarEditor(state).create_template(provider, request, spec)
    assert CalendarEditor(state).create_template(provider, request, spec) == ref
    modified = spec.model_copy(update={"description": "Different"})
    editor = CalendarEditor(state)
    with pytest.raises(ToolError, match="request_id_conflict"):
        editor.create_template(provider, request, modified)
    assert len(provider.get_workouts(0, 10)) == 2


@pytest.mark.parametrize(
    "step",
    [
        {"seconds": 60, "meters": 100},
        {"seconds": 0},
        {"seconds": 5, "target": {"unit": "watts", "low": 110, "high": 90}},
        {"seconds": 5, "target": {"unit": "percent_cp", "low": 85, "high": 95}},
        {"kind": "interval", "unknown": True},
        {"repetitions": 1, "steps": []},
    ],
)
def test_reject_invalid_structure(step: dict[str, object]) -> None:
    payload = {"name": "Fixture", "steps": [step]}
    with pytest.raises(ValidationError):
        CreateRunSpec.model_validate(payload)
