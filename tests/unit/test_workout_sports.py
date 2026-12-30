"""Exercise Garmin's workout menu without connecting to an athlete's account."""

from datetime import date
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastmcp.exceptions import ToolError
from garminconnect.exceptions import GarminConnectNotFoundError
from pydantic import ValidationError

from training_hub_mcp.adapters.benchmarks import (
    BenchmarkValue,
    clear_benchmark,
    read_benchmarks,
    set_benchmark,
)
from training_hub_mcp.adapters.calendar import CalendarEditor
from training_hub_mcp.adapters.garmin_sdk import WorkoutGarmin
from training_hub_mcp.adapters.run_edit import WorkoutEditSpec, key, records
from training_hub_mcp.adapters.run_template import CreateWorkoutSpec, SportCatalog
from training_hub_mcp.adapters.synthetic import SyntheticGarmin
from training_hub_mcp.adapters.workout_edit import ScheduledRunEditor
from training_hub_mcp.state import CalendarState

MENU = {
    "Run": "running",
    "Bike": "cycling",
    "Strength": "strength_training",
    "Pool Swim": "swimming",
    "Multisport": "multi_sport",
    "Cardio": "cardio_training",
    "HIIT": "hiit",
    "Yoga": "yoga",
    "Pilates": "pilates",
    "Mobility": "mobility",
    "Custom": "other",
}
LEGS = [
    {"sport": "Bike", "steps": [{"seconds": 50}]},
    {"sport": "Run", "steps": [{"seconds": 10}]},
]
DAY = date(2000, 1, 6)


@pytest.mark.parametrize(("label", "native"), MENU.items())
def test_library_and_calendar_crud(label: str, native: str, tmp_path: Path) -> None:
    provider = SyntheticGarmin()
    editor = CalendarEditor(CalendarState(tmp_path / "state.sqlite"))
    assert SportCatalog.model_validate(provider.get_workout_types()).menu() == MENU
    payload: dict[str, object] = {
        "name": "Fixture",
        "sport": label,
        "duration_seconds": 60,
    }
    if label == "Multisport":
        payload.update(segments=LEGS, transitions=True)
    workout = CreateWorkoutSpec.model_validate(payload)
    entry = editor.schedule(provider, uuid4(), DAY, workout)
    sid, wid = entry.schedule_id, entry.workout_id
    assert sid
    assert wid
    assert entry.sport == native
    assert key(provider.get_workout_by_id(wid), "sportType", "sportTypeKey") == native
    changes = WorkoutEditSpec(name="Revised")
    ScheduledRunEditor(editor).library(provider, uuid4(), wid, changes)
    assert editor.entry(provider, sid).workout_name == "Revised"
    assert bool(editor.due_runs(provider, DAY)) == (label == "Run")
    editor.change(provider, sid, date(2000, 1, 7))
    with pytest.raises(ToolError, match="unschedule_tracked_workout_first"):
        editor.delete_template(provider, wid)
    editor.change(provider, sid, None)
    assert provider.get_workout_by_id(wid)["workoutName"] == "Revised"
    editor.delete_template(provider, wid)
    editor.delete_template(provider, wid)
    with pytest.raises(GarminConnectNotFoundError):
        provider.get_workout_by_id(wid)


def test_full_leg_edit_and_pool_swim(tmp_path: Path) -> None:
    provider = SyntheticGarmin()
    calendar = CalendarEditor(CalendarState(tmp_path / "state.sqlite"))
    spec = CreateWorkoutSpec.model_validate({"name": "Brick", "segments": LEGS})
    wid = calendar.create_template(provider, uuid4(), spec).workout_id
    legs = [
        {"sport": "Pool Swim", "steps": [{"meters": 200, "stroke": "free"}]},
        *LEGS,
    ]
    edit = WorkoutEditSpec.model_validate(
        {
            "segments": legs,
            "duration_seconds": 500,
            "pool": {"length": 25, "unit": "yard"},
            "transitions": True,
        }
    )
    ScheduledRunEditor(calendar).library(provider, uuid4(), wid, edit)
    doc = provider.get_workout_by_id(wid)
    assert doc["poolLength"] == 25
    assert key(doc, "poolLengthUnit", "unitKey") == "yard"
    assert doc["isSessionTransitionEnabled"] is True
    segments = records(doc["workoutSegments"])
    assert [key(s, "sportType", "sportTypeKey") for s in segments] == [
        "swimming",
        "cycling",
        "running",
    ]
    steps = [records(s["workoutSteps"])[0] for s in segments]
    assert [s["stepOrder"] for s in steps] == [1, 2, 3]
    assert key(steps[0], "strokeType", "strokeTypeKey") == "free"
    step_edit = WorkoutEditSpec.model_validate(
        {"segment_order": 1, "step_edits": [{"step_order": 1, "stroke": "backstroke"}]}
    )
    ScheduledRunEditor(calendar).library(provider, uuid4(), wid, step_edit)
    after = records(provider.get_workout_by_id(wid)["workoutSegments"])
    assert after[1:] == segments[1:]
    assert (
        key(records(after[0]["workoutSteps"])[0], "strokeType", "strokeTypeKey")
        == "backstroke"
    )


def test_profile_fallback_and_unknown_type(tmp_path: Path) -> None:
    provider = SyntheticGarmin()
    calendar = CalendarEditor(CalendarState(tmp_path / "state.sqlite"))
    request = uuid4()
    invalid = CreateWorkoutSpec(
        name="Fixture", sport="not_a_sport", duration_seconds=60
    )
    with pytest.raises(ToolError, match="unsupported_garmin_workout_sport"):
        calendar.create_template(provider, request, invalid)
    for profile, native in [("Walking", "other"), ("Trail Running", "running")]:
        spec = CreateWorkoutSpec(name="Fixture", sport=profile, duration_seconds=60)
        wid = calendar.create_template(provider, request, spec).workout_id
        doc = provider.get_workout_by_id(wid)
        assert key(doc, "sportType", "sportTypeKey") == native
        assert doc["description"] == profile
        request = uuid4()


def test_benchmark_list_and_linked_load(tmp_path: Path) -> None:
    class ExtraBenchmark(SyntheticGarmin):
        def get_strength_benchmarks(self) -> object:
            return [
                {
                    "benchmarkKey": f"FIXTURE_{n}",
                    "benchmarkCategoryKey": "CURL",
                    "oneRepMax": 25 if n == 19 else None,
                    "linkedBenchmarkExercises": [
                        {"categoryKey": "CURL", "exerciseKey": "BARBELL_BICEPS_CURL"}
                    ],
                }
                for n in range(20)
            ]

    provider = ExtraBenchmark()
    refs = read_benchmarks(provider)
    assert len(refs) == 20
    assert refs[0].oneRepMax is None
    assert refs[-1].oneRepMax == 25
    load = {"benchmark_key": "FIXTURE_19", "percentage": 75}
    calendar = CalendarEditor(CalendarState(tmp_path / "state.sqlite"))
    workout = CreateWorkoutSpec.model_validate(
        {
            "name": "Strength",
            "sport": "Strength",
            "duration_seconds": 900,
            "steps": [
                {
                    "repetitions": 3,
                    "steps": [
                        {
                            "reps": 8,
                            "exercise": "Barbell Biceps Curl",
                            "benchmark_load": load,
                        }
                    ],
                }
            ],
        }
    )
    wid = calendar.create_template(provider, uuid4(), workout).workout_id

    def stored_step() -> dict[str, object]:
        segment = records(provider.get_workout_by_id(wid)["workoutSegments"])[0]
        return dict(records(records(segment["workoutSteps"])[0]["workoutSteps"])[0])

    step = stored_step()
    assert step["benchmarkKey"] == "FIXTURE_19"
    assert step["benchmarkPercentage"] == 75
    assert step["exerciseName"] == "BARBELL_BICEPS_CURL"
    assert step["endConditionValue"] == 8
    assert step.get("weightValue") is None
    editor = ScheduledRunEditor(calendar)
    editor.library(
        provider,
        uuid4(),
        wid,
        WorkoutEditSpec.model_validate(
            {"step_edits": [{"step_order": 2, "weight_kg": 12.5}]}
        ),
    )
    assert stored_step()["weightValue"] == 12.5
    assert stored_step().get("benchmarkKey") is None
    editor.library(
        provider,
        uuid4(),
        wid,
        WorkoutEditSpec.model_validate(
            {"step_edits": [{"step_order": 2, "benchmark_load": load}]}
        ),
    )
    assert stored_step().get("weightValue") is None
    assert stored_step()["benchmarkPercentage"] == 75
    bad = WorkoutEditSpec.model_validate(
        {
            "step_edits": [
                {
                    "step_order": 2,
                    "benchmark_load": {"benchmark_key": "UNKNOWN", "percentage": 70},
                }
            ]
        }
    )
    with pytest.raises(ToolError, match="unknown_strength_benchmark"):
        editor.library(provider, uuid4(), wid, bad)
    with pytest.raises(ValidationError):
        WorkoutEditSpec.model_validate(
            {"step_edits": [{"step_order": 2, "weight_kg": 5, "benchmark_load": load}]}
        )


def test_set_update_and_clear_benchmark_preserve_other_links() -> None:
    provider = SyntheticGarmin()
    other = read_benchmarks(provider)[0]
    key = "BARBELL_ROW"
    value = BenchmarkValue(weight=60, reps=3, unit="kilogram")
    initial = set_benchmark(provider, key, value)
    assert initial.id
    assert initial.oneRepMax == 63.5
    assert set_benchmark(provider, key, value) == initial
    links = [
        {"exerciseKey": "BARBELL_ROW", "categoryKey": "ROW"},
        {"exerciseKey": "DUMBBELL_ROW", "categoryKey": "ROW"},
    ]
    provider.benchmarks[1]["linkedBenchmarkExercises"] = [dict(link) for link in links]
    changed = set_benchmark(provider, key, BenchmarkValue(weight=125, unit="pound"))
    assert changed.id == initial.id
    assert changed.linkedBenchmarkExercises == links
    assert changed.oneRepMax == 125
    assert changed.weightUnit == {"unitKey": "pound"}
    assert clear_benchmark(provider, key).oneRepMax is None
    assert clear_benchmark(provider, key).id is None
    assert read_benchmarks(provider)[0] == other
    with pytest.raises(ToolError, match="unknown_or_ambiguous"):
        set_benchmark(provider, "UNKNOWN", value)


def test_sdk_benchmark_write_routes() -> None:
    sdk = WorkoutGarmin(retry_attempts=0)
    with (
        patch.object(sdk.client, "post") as create,
        patch.object(sdk.client, "put") as update,
        patch.object(sdk.client, "delete") as remove,
    ):
        sdk.save_strength_benchmark(0, {"reps": 2})
        sdk.save_strength_benchmark(9, {"reps": 1})
        sdk.clear_strength_benchmark(9)
        create.assert_called_once_with(
            "connectapi", "/workout-service/benchmarks", json={"reps": 2}, api=True
        )
        update.assert_called_once_with(
            "connectapi", "/workout-service/benchmarks/9", json={"reps": 1}, api=True
        )
        remove.assert_called_once_with(
            "connectapi", "/workout-service/benchmarks/9", api=True
        )
