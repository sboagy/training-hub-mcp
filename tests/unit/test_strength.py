"""Exercise real workout builders, adapter and SQLite journal with synthetic Garmin."""

from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from garminconnect.exceptions import GarminConnectNotFoundError
from pydantic import JsonValue, ValidationError

from training_hub_mcp.adapters.calendar import CalendarEditor
from training_hub_mcp.adapters.garmin import GarminAdapter
from training_hub_mcp.adapters.run_edit import WorkoutEditSpec, records, walk
from training_hub_mcp.adapters.run_template import CreateWorkoutSpec, RunStep
from training_hub_mcp.adapters.synthetic import SyntheticGarmin
from training_hub_mcp.adapters.workout_edit import ScheduledRunEditor
from training_hub_mcp.models import WorkoutDocument
from training_hub_mcp.state import CalendarState
from training_hub_mcp.strength import resolve, search
from training_hub_mcp.tools.garmin import register

DAY = date(2000, 1, 5)
FULL_BODY = Path(__file__).parents[1] / "fixtures" / "strength_full_body.json"


def full_body() -> CreateWorkoutSpec:
    return CreateWorkoutSpec.model_validate_json(FULL_BODY.read_bytes())


def nodes(doc: dict[str, JsonValue]) -> dict[int, dict[str, JsonValue]]:
    segment = records(doc["workoutSegments"])[0]
    return {
        n["stepOrder"]: n
        for n in walk(records(segment["workoutSteps"]))
        if isinstance(n["stepOrder"], int)
    }


def strength(step: dict[str, object]) -> CreateWorkoutSpec:
    return CreateWorkoutSpec.model_validate(
        {
            "name": "Strength",
            "sport": "strength_training",
            "duration_seconds": 90,
            "steps": [step],
        }
    )


def test_catalog() -> None:
    page = search("bench press", "bench press", "dumbbell", "triceps", 0, 1)
    assert len(page.results) == 1
    assert page.total > 1
    assert page.next_start == 1
    second = search("bench press", "BENCH_PRESS", "DUMBBELL", "TRICEPS", 1, 1)
    assert second.results != page.results
    assert search(None, None, None, None, 0, 10).total == 1830
    assert search("absent fixture", None, None, None, 0, 10).results == []
    for start in range(0, 1830, 50):
        for row in search(None, None, None, None, start, 50).results:
            resolved = resolve(row.exercise, row.category)
            assert (row.exercise, row.category) == (
                resolved["exercise"],
                resolved["category"],
            )
    assert resolve("DUMBBELL_BENCH_PRESS", None)["category"] == "BENCH_PRESS"
    assert resolve("Plank", None)["category"] == "PLANK"
    assert resolve("PLANK", "SUSPENSION")["name"] == "Suspension Plank"
    with pytest.raises(ValueError, match="exact category"):
        resolve("PLANK", None)


@pytest.mark.asyncio
async def test_full_body_history_and_athlete_edit(tmp_path: Path) -> None:
    db = tmp_path / "journal.sqlite"
    editor = CalendarEditor(CalendarState(db))
    client = SyntheticGarmin()
    request = uuid4()
    ref = editor.create_template(client, request, full_body())
    wid = ref.workout_id
    doc = client.get_workout_by_id(wid)
    steps = nodes(doc)
    assert len(steps) == 20
    assert steps[1]["description"] == "Gentle mobility and shoulder preparation."
    assert steps[2]["numberOfIterations"] == 2
    assert steps[3]["category"] == "SQUAT"
    assert steps[3]["weightValue"] == 12
    assert steps[4]["endConditionValue"] == 45
    assert "Bodyweight" in str(steps[5]["description"])
    assert "weightValue" not in steps[5]
    assert steps[10]["weightValue"] == 9.0718474
    assert steps[10]["endConditionValue"] == 10
    assert steps[12]["weightValue"] == 11.33980925
    assert steps[12]["endConditionValue"] == 8
    assert (
        steps[13]["description"]
        == "Eight per side.\n[Training Hub load] One light dumbbell"
    )
    assert steps[17]["weightValue"] == 40
    assert steps[19]["exerciseName"] == "PLANK"
    assert steps[19]["endConditionValue"] == 30
    assert WorkoutDocument.model_validate(doc).model_dump() == doc
    # Simulate a later Connect edit independent of Training Hub.
    steps[10]["endConditionValue"] = 7
    steps[10]["weightValue"] = 8
    steps[10]["providerExtension"] = "preserved"
    client.update_workout(wid, WorkoutDocument.model_validate(doc).model_dump_json())
    assert editor.create_template(client, request, full_body()) == ref
    actual = await GarminAdapter(lambda: client).workout(wid)
    assert actual.model_dump() == doc
    original = CalendarState(db).prescription(wid, None)
    assert original
    assert original.verified
    assert original.latest_version == 1
    assert original.prescription.strength_steps[9].value == 10
    assert original.prescription.strength_steps[9].weight == 9.0718474
    assert original.prescription.strength_steps[2].parent_step_order == 2
    patch = WorkoutEditSpec.model_validate(
        {
            "duration_seconds": 2300,
            "step_edits": [
                {
                    "step_order": 3,
                    "weight": {"mode": "manual", "unit": "lb", "value": 15},
                    "reps": 9,
                },
                {"step_order": 13, "description": "Slower"},
                {
                    "step_order": 19,
                    "exercise": "PUSH_UP",
                    "category": "PUSH_UP",
                    "reps": 5,
                },
            ],
        }
    )
    edit = ScheduledRunEditor(editor)
    rid = uuid4()
    edit.library(client, rid, wid, patch)
    edit.library(client, rid, wid, patch)
    revised = nodes(client.get_workout_by_id(wid))
    assert revised[3]["weightValue"] == 6.80388555
    assert revised[3]["endConditionValue"] == 9
    assert revised[10] == steps[10]
    assert (
        revised[13]["description"] == "Slower\n[Training Hub load] One light dumbbell"
    )
    assert revised[19]["exerciseName"] == "PUSH_UP"
    change = editor.state.prescription(wid, 2)
    assert change
    assert change.verified
    assert change.latest_version == 2
    assert change.prescription.strength_steps[9].value == 7
    assert "providerExtension" not in change.model_dump_json()
    assert editor.state.prescription(wid, 3) is None


def test_copy_only_and_clear_load(tmp_path: Path) -> None:
    client = SyntheticGarmin()
    editor = CalendarEditor(CalendarState(tmp_path / "db"))
    scheduled = editor.schedule(client, uuid4(), DAY, full_body())
    wid, sid = scheduled.workout_id, scheduled.schedule_id
    assert wid
    assert sid
    before = client.get_workout_by_id(wid)
    changes = WorkoutEditSpec.model_validate(
        {
            "step_edits": [
                {"step_order": 3, "weight": None},
                {"step_order": 13, "weight": {"mode": "bodyweight"}},
            ]
        }
    )
    edit = ScheduledRunEditor(editor)
    rid = uuid4()
    assert (
        edit.apply(client, rid, sid, DAY, changes, "preview").outcome
        == "confirmation_required"
    )
    copy = edit.apply(client, rid, sid, DAY, changes, "confirmed_date_copy")
    assert copy.workout_id != wid
    assert client.get_workout_by_id(wid) == before
    after = nodes(client.get_workout_by_id(copy.workout_id))
    assert after[3]["weightValue"] is None
    assert after[3]["weightUnit"] is None
    assert after[13]["description"] == "Eight per side.\n[Training Hub load] Bodyweight"
    plan = editor.state.prescription(copy.workout_id, None)
    assert plan
    assert plan.verified
    assert plan.source_workout_id == wid
    assert plan.source_version == 1


@pytest.mark.parametrize(
    "step",
    [
        {"exercise": "PLANK", "category": "ROW", "seconds": 30},
        {"exercise": "PLANK", "reps": 5},
        {"kind": "exercise", "exercise": "Bench Press", "reps": 5},
        {"exercise": "Deadlift", "category": "DEADLIFT", "reps": 5},
        {"kind": "exercise", "reps": 5},
        {"category": "SQUAT", "seconds": 10},
        {"reps": 0},
        {"reps": True},
        {"reps": 8, "exercise": "Squat", "weight_kg": True},
        {"reps": 8, "weight": {"mode": "manual", "unit": "lb", "value": True}},
        {
            "reps": 8,
            "benchmark_load": {"benchmark_key": "BARBELL_ROW", "percentage": True},
        },
        {"seconds": 10, "heart_rate_bpm": 130},
        {"reps": 8, "weight": {"mode": "manual", "unit": "oz", "value": 1}},
        {"reps": 8, "weight": {"mode": "manual", "unit": "lb", "value": 0}},
        {"reps": 8, "weight": {"mode": "bodyweight", "value": 12}},
        {"reps": 8, "weight": {"mode": "verbal", "text": ""}},
        {"reps": 8, "weight": {"mode": "bodyweight"}, "weight_kg": 5},
        {
            "reps": 8,
            "benchmark_load": {"benchmark_key": "BARBELL_ROW", "percentage": 201},
        },
        {"kind": "rest", "seconds": 10, "exercise": "Plank"},
        {"repetitions": 0, "steps": [{"seconds": 10}]},
        {"repetitions": 2, "steps": [{"repetitions": 2, "steps": [{"seconds": 1}]}]},
    ],
)
def test_invalid_strength(step: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        strength(step)


@pytest.mark.parametrize("field", ["weight_kg", "repetitions"])
def test_reject_boolean_numeric_edits(field: str) -> None:
    patch = {"step_edits": [{"step_order": 2, field: True}]}
    with pytest.raises(ValidationError):
        WorkoutEditSpec.model_validate(patch)


@pytest.mark.parametrize(
    ("step", "message"),
    [
        ({"reps": 10, "weight_kg": 5}, "load_requires_named"),
        ({"kind": "rest", "reps": 5}, "for_rest"),
        ({"meters": 100}, "distance"),
        (
            {"reps": 5, "target": {"unit": "rpm", "low": 10, "high": 20}},
            "intensity_target",
        ),
        (
            {
                "reps": 8,
                "exercise": "Barbell Row",
                "benchmark_load": {"benchmark_key": "BARBELL_ROW", "percentage": 60},
            },
            "unset_one_rep_max",
        ),
        (
            {
                "reps": 8,
                "exercise": "Barbell Row",
                "benchmark_load": {
                    "benchmark_key": "BARBELL_BACK_SQUAT",
                    "percentage": 60,
                },
            },
            "not_linked",
        ),
    ],
)
def test_invalid_final_shape(step: dict[str, object], message: str) -> None:
    client = SyntheticGarmin()
    spec = strength(step)
    with pytest.raises(ToolError, match=message):
        CalendarEditor.build_template(client, spec)


@pytest.mark.parametrize(
    ("ending", "key", "value"),
    [
        ({"heart_rate_bpm": 130}, "heart.rate", 130),
        ({"lap_button": True}, "lap.button", None),
        ({"calories": 12}, "calories", 12),
        ({"seconds": 15}, "time", 15),
        ({"reps": 9}, "reps", 9),
    ],
)
def test_endings(ending: dict[str, object], key: str, value: int | None) -> None:
    step = RunStep.model_validate({"kind": "other", **ending}).build(iter([1]))
    assert step.endCondition
    assert step.endCondition["conditionTypeKey"] == key
    assert step.endConditionValue == value


class CountedWrites(SyntheticGarmin):
    uploads = 0
    schedules = 0

    def upload_workout(self, payload: str) -> object:
        self.uploads += 1
        return super().upload_workout(payload)

    def schedule_workout(self, workout_id: int, day: str) -> object:
        self.schedules += 1
        return super().schedule_workout(workout_id, day)


def test_resume_upload_check_after_restart(tmp_path: Path) -> None:
    class Interrupted(CountedWrites):
        fail_once = True

        def get_workout_by_id(self, workout_id: int) -> dict[str, JsonValue]:
            if self.fail_once:
                self.fail_once = False
                raise TimeoutError
            return super().get_workout_by_id(workout_id)

    client = Interrupted()
    db = tmp_path / "journal"
    editor = CalendarEditor(CalendarState(db))
    request, spec = uuid4(), full_body()
    with pytest.raises(TimeoutError):
        editor.schedule(client, request, DAY, spec)
    assert client.schedules == 0
    resumed = CalendarEditor(CalendarState(db))
    different = spec.model_copy(update={"name": "Changed"})
    with pytest.raises(ToolError, match="request_id_conflict"):
        resumed.schedule(client, request, DAY, different)
    entry = resumed.schedule(client, request, DAY, spec)
    assert entry.workout_id
    plan = resumed.state.prescription(entry.workout_id, None)
    assert plan
    assert plan.verified
    assert plan.latest_version == 1
    assert editor.schedule(client, request, DAY, spec) == entry
    assert client.uploads == 1
    assert client.schedules == 1


def test_only_one_verifier_can_schedule(tmp_path: Path) -> None:
    db = tmp_path / "journal"
    request, spec = uuid4(), full_body()
    editor = CalendarEditor(CalendarState(db))

    class RacingRead(CountedWrites):
        first_read = True

        def get_workout_by_id(self, workout_id: int) -> dict[str, JsonValue]:
            if self.first_read:
                self.first_read = False
                other = CalendarEditor(CalendarState(db))
                other.schedule(self, request, DAY, spec)
            return super().get_workout_by_id(workout_id)

    client = RacingRead()
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        editor.schedule(client, request, DAY, spec)
    assert editor.schedule(client, request, DAY, spec).schedule_id
    assert client.uploads == 1
    assert client.schedules == 1


def test_strength_lost_schedule_response_is_not_replayed(tmp_path: Path) -> None:
    class LostSchedule(CountedWrites):
        def schedule_workout(self, workout_id: int, day: str) -> object:
            super().schedule_workout(workout_id, day)
            raise TimeoutError

    client = LostSchedule()
    editor = CalendarEditor(CalendarState(tmp_path / "db"))
    request, spec = uuid4(), full_body()
    with pytest.raises(TimeoutError):
        editor.schedule(client, request, DAY, spec)
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        editor.schedule(client, request, DAY, spec)
    assert client.uploads == 1
    assert client.schedules == 1


def test_no_scheduling_on_silent_data_loss(tmp_path: Path) -> None:
    class Stripped(SyntheticGarmin):
        def get_workout_by_id(self, workout_id: int) -> dict[str, JsonValue]:
            doc = super().get_workout_by_id(workout_id)
            nodes(doc)[3]["exerciseName"] = ""
            return doc

    client = Stripped()
    editor = CalendarEditor(CalendarState(tmp_path / "db"))
    before = client.get_scheduled_workouts_by_period(DAY.isoformat(), DAY.isoformat())
    req = uuid4()
    workout = full_body()
    with pytest.raises(ToolError, match="strength_readback_mismatch"):
        editor.schedule(client, req, DAY, workout)
    retry_workout = full_body()
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        editor.schedule(client, req, DAY, retry_workout)
    assert (
        client.get_scheduled_workouts_by_period(DAY.isoformat(), DAY.isoformat())
        == before
    )


@pytest.mark.asyncio
async def test_completed_sets_fresh_and_separate() -> None:
    class Completed(SyntheticGarmin):
        count = 7

        def get_activity(self, activity_id: str) -> object:
            return {
                "activityId": 1,
                "activityTypeDTO": {"typeKey": "strength_training"},
                "metadataDTO": {"associatedWorkoutId": 42},
            }

        def get_activity_workouts(self, activity_id: str) -> object:
            return [{"workoutId": 42, "workoutName": "Full body"}]

        def get_activity_exercise_sets(self, activity_id: str) -> object:
            return {
                "activityId": 1,
                "exerciseSets": [
                    {
                        "setType": "ACTIVE",
                        "messageIndex": 4,
                        "wktStepIndex": 2,
                        "duration": 32.409,
                        "startTime": "2026-08-08T10:41:26.0",
                        "weight": 20411.65665,
                        "weightDisplayUnit": "pound",
                        "exercises": [
                            {
                                "probability": 87,
                                "category": "BENCH_PRESS",
                                "name": "DUMBBELL_BENCH_PRESS",
                            },
                            {
                                "probability": 13,
                                "category": "UNKNOWN",
                                "name": "NEW_VARIANT",
                            },
                        ],
                        "repetitionCount": self.count,
                        "userCorrected": True,
                    },
                    {"setType": "REST", "weight": -1, "duration": 40},
                    {"setType": "ACTIVE", "weight": 0, "repetitions": 4},
                    {"setType": "ACTIVE", "isBodyWeight": True, "duration": 30},
                    {},
                ],
            }

    client = Completed()
    adapter = GarminAdapter(lambda: client)
    result = await adapter.details(1)
    assert result.linked_workouts
    assert result.linked_workouts[0].workout_id == 42
    assert result.associated_workout_id == 42
    assert result.exercise_sets_available
    first, rest, zero, body, missing = result.exercise_sets
    assert first.weight_kg == pytest.approx(20.41165665)
    assert first.repetitions == 7
    assert first.exercises
    assert first.exercises[0].name == "Dumbbell Bench Press"
    assert first.exercises[1].name is None
    assert first.exercises[1].exercise == "NEW_VARIANT"
    assert first.exercises[0].probability == 87
    assert first.user_corrected
    assert first.workout_step_index == 2
    assert first.message_index == 4
    assert rest.rest_seconds == 40
    assert rest.weight_g is None
    assert rest.set_index == 1
    assert zero.weight_g == 0
    assert zero.repetitions == 4
    assert zero.bodyweight is None
    assert body.bodyweight
    assert body.repetitions is None
    assert body.weight_g is None
    assert missing.duration_seconds is None
    assert missing.kind is None
    client.count = 9
    assert (await adapter.details(1)).exercise_sets[0].repetitions == 9


@pytest.mark.asyncio
async def test_missing_sets() -> None:
    class Missing(SyntheticGarmin):
        def get_activity_workouts(self, activity_id: str) -> object:
            raise GarminConnectNotFoundError()

        def get_activity_exercise_sets(self, activity_id: str) -> object:
            return {"exerciseSets": None}

    result = await GarminAdapter(Missing).details(1)
    assert result.exercise_sets == []
    assert result.exercise_sets_available is False
    assert result.linked_workouts is None


@pytest.mark.asyncio
async def test_discovery_examples_execute(tmp_path: Path) -> None:
    server = FastMCP("offline")
    provider = SyntheticGarmin()
    register(server, GarminAdapter(lambda: provider))
    page = (
        await server.call_tool("garmin_search_strength_exercises", {})
    ).structured_content
    assert page
    assert len(page["results"]) == 10
    guide = (
        await server.call_tool("garmin_get_workout_step_schema", {})
    ).structured_content
    assert guide
    workout = CreateWorkoutSpec.model_validate(guide["create_workout_spec"])
    patch = WorkoutEditSpec.model_validate(guide["edit_workout_spec"])
    editor = CalendarEditor(CalendarState(tmp_path / "db"))
    wid = editor.create_template(provider, uuid4(), workout).workout_id
    ScheduledRunEditor(editor).library(provider, uuid4(), wid, patch)
    stored = nodes(provider.get_workout_by_id(wid))[3]
    assert stored["weightValue"] == 10
    assert stored["endConditionValue"] == 8
