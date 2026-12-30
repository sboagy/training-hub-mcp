"""Deterministic offline data for deployment and client acceptance tests."""

from copy import deepcopy
from datetime import date
from io import StringIO
from itertools import count

from fastmcp.exceptions import ToolError
from garminconnect.exceptions import GarminConnectNotFoundError
from pydantic import BaseModel, JsonValue, StrictBool, TypeAdapter

from training_hub_mcp.adapters.calendar import CalendarEditor, RunSpec
from training_hub_mcp.adapters.cronometer import Export
from training_hub_mcp.adapters.garmin import GarminClient, GarminReads, read_calendar
from training_hub_mcp.adapters.workout_edit import TimedRun
from training_hub_mcp.models import ScheduledWorkout
from training_hub_mcp.state import HandoffStatus, Mirror, MirrorStatus

DAY = "2000-01-02"


def fixture_export(kind: Export) -> StringIO:
    if kind == "biometrics":
        return StringIO(
            "Day,Time,Metric,Unit,Amount\n2000-01-02,8:00 AM,Pulse,bpm,64\n"
        )
    return StringIO(
        "Date,Energy (kcal),Protein (g),Carbs (g),Fat (g),Fiber (g)\n"
        "2000-01-02,1800,75,240,60,\n"
    )


class SyntheticGarmin(GarminReads):
    def __init__(self) -> None:
        example = RunSpec(name="Example workout", duration_seconds=300).workout()
        self._workouts: dict[int, dict[str, JsonValue]] = {
            4: example.to_dict() | {"workoutId": 4}
        }
        self._scheduled = {12: (4, DAY)}
        self._workout_ids = count(5)
        self._schedule_ids = count(13)
        self._events: dict[int, dict[str, JsonValue]] = {}
        self._event_ids = count(1)
        self._benchmark_ids = count(2)
        self.benchmarks: list[dict[str, JsonValue]] = [
            {
                "id": 1,
                "benchmarkKey": "BARBELL_BACK_SQUAT",
                "benchmarkCategoryKey": "SQUAT",
                "reps": 1,
                "maxWeight": 100.0,
                "oneRepMax": 100.0,
                "weightUnit": {"unitKey": "kilogram"},
            },
            {"benchmarkKey": "BARBELL_ROW", "benchmarkCategoryKey": "ROW"},
        ]

    def get_scheduled_workouts_by_period(self, start: str, end: str) -> object:
        return [
            self.get_scheduled_workout_by_id(sid)
            for sid, (_, day) in self._scheduled.items()
            if start <= day <= end
        ]

    def get_scheduled_workout_by_id(self, schedule_id: int) -> object:
        if schedule_id not in self._scheduled:
            raise GarminConnectNotFoundError()
        workout_id, day = self._scheduled[schedule_id]
        return {
            "calendarDate": day,
            "workoutScheduleId": schedule_id,
            "workout": {
                "workoutId": workout_id,
                "workoutName": self._workouts[workout_id]["workoutName"],
                "sportType": self._workouts[workout_id]["sportType"],
            },
        }

    def get_strength_benchmarks(self) -> object:
        return deepcopy(self.benchmarks)

    def save_strength_benchmark(
        self, benchmark_id: int, body: dict[str, JsonValue]
    ) -> None:
        for record in self.benchmarks:
            if (
                record["benchmarkKey"] == body["benchmarkKey"]
                and (record.get("id") or 0) == benchmark_id
            ):
                record.update(deepcopy(body))
                record["id"] = benchmark_id or next(self._benchmark_ids)
                return
        raise GarminConnectNotFoundError()

    def clear_strength_benchmark(self, benchmark_id: int) -> None:
        for record in self.benchmarks:
            if record.get("id") == benchmark_id:
                keep = {k: record[k] for k in ("benchmarkKey", "benchmarkCategoryKey")}
                record.clear()
                record.update(keep)
                return
        raise GarminConnectNotFoundError()

    def get_calendar_events(self, start: str, end: str) -> object:
        return [
            deepcopy(e) for e in self._events.values() if start <= str(e["date"]) <= end
        ]

    def get_primary_event(self) -> object:
        for event in self._events.values():
            custom = event.get("eventCustomization")
            if isinstance(custom, dict) and custom.get("isPrimaryEvent"):
                return deepcopy(event)
        return None

    def get_calendar_event(self, event_id: int) -> dict[str, JsonValue]:
        if event_id not in self._events:
            raise GarminConnectNotFoundError()
        return deepcopy(self._events[event_id])

    def create_calendar_event(self, event: dict[str, JsonValue]) -> object:
        event_id = next(self._event_ids)
        self._events[event_id] = deepcopy(event) | {"id": event_id}
        return self.get_calendar_event(event_id)

    def update_calendar_event(self, event_id: int, event: dict[str, JsonValue]) -> None:
        self.get_calendar_event(event_id)
        self._events[event_id] = deepcopy(event)

    def delete_calendar_event(self, event_id: int) -> None:
        self.get_calendar_event(event_id)
        del self._events[event_id]

    def get_workout_types(self) -> object:
        keys = {
            1: "running",
            2: "cycling",
            3: "other",
            4: "swimming",
            5: "strength_training",
            6: "cardio_training",
            7: "yoga",
            8: "pilates",
            9: "hiit",
            10: "multi_sport",
            11: "mobility",
        }
        return {
            "workoutSportTypes": [
                {"sportTypeId": i, "sportTypeKey": key} for i, key in keys.items()
            ]
        }

    def delete_workout(self, workout_id: int) -> None:
        self.get_workout_by_id(workout_id)
        del self._workouts[workout_id]
        self._scheduled = {
            sid: entry
            for sid, entry in self._scheduled.items()
            if entry[0] != workout_id
        }

    def upload_workout(self, payload: str) -> object:
        workout = TypeAdapter(dict[str, JsonValue]).validate_json(payload)
        workout_id = next(self._workout_ids)
        self._workouts[workout_id] = workout | {"workoutId": workout_id}
        return {"workoutId": workout_id}

    def get_workouts(self, start: int, limit: int) -> list[dict[str, JsonValue]]:
        return deepcopy(list(self._workouts.values())[start : start + limit])

    def get_workout_by_id(self, workout_id: int) -> dict[str, JsonValue]:
        if workout_id not in self._workouts:
            raise GarminConnectNotFoundError()
        return deepcopy(self._workouts[workout_id])

    def copy_workout(self, workout_id: int, name: str) -> object:
        source = self.get_workout_by_id(workout_id)
        copied = next(self._workout_ids)
        self._workouts[copied] = source | {"workoutId": copied, "workoutName": name}
        return {"workoutId": copied}

    def update_workout(self, workout_id: int, payload: str) -> object:
        self.get_workout_by_id(workout_id)
        document = TypeAdapter(dict[str, JsonValue]).validate_json(payload)
        self._workouts[workout_id] = document | {"workoutId": workout_id}
        return self.get_workout_by_id(workout_id)

    def schedule_workout(self, workout_id: int, day: str) -> object:
        if workout_id not in self._workouts:
            raise GarminConnectNotFoundError()
        schedule_id = next(self._schedule_ids)
        self._scheduled[schedule_id] = (workout_id, day)
        return self.get_scheduled_workout_by_id(schedule_id)

    def reschedule_workout(self, schedule_id: int, day: str) -> None:
        workout_id, _ = self._scheduled[schedule_id]
        self._scheduled[schedule_id] = (workout_id, day)

    def unschedule_workout(self, schedule_id: int) -> None:
        del self._scheduled[schedule_id]

    def get_stats(self, day: str) -> object:
        return {
            "activeKilocalories": 125,
            "restingHeartRate": 60,
            "bodyBatteryHighestValue": 80,
            "bodyBatteryLowestValue": 30,
        }

    def get_sleep_data(self, day: str) -> object:
        return {"dailySleepDTO": {"sleepTimeSeconds": 27000}}

    def get_hrv_data(self, day: str) -> object:
        return {"hrvSummary": {"lastNightAvg": 50}}

    def get_activities_by_date(self, start: str, end: str, sport: str | None) -> object:
        return (
            [self.get_activity("1")]
            if start <= DAY <= end and sport in (None, "strength_training")
            else []
        )

    def get_activity(self, activity_id: str) -> object:
        if activity_id != "1":
            raise GarminConnectNotFoundError()
        return {
            "activityId": 1,
            "activityType": {"typeKey": "strength_training"},
            "startTimeLocal": DAY + " 12:00:00",
            "duration": 1200,
        }

    def get_activity_workouts(self, activity_id: str) -> object:
        return []

    def get_activity_exercise_sets(self, activity_id: str) -> object:
        return {
            "exerciseSets": [{"setType": "ACTIVE", "repetitions": 8, "duration": 30}]
        }

    def get_weight_snapshot(self, start: str, end: str) -> object:
        return {
            "dateWeightList": [{"calendarDate": DAY, "weight": 70000}]
            if start <= DAY <= end
            else []
        }


def fixture_create_arguments(
    client: GarminClient, entry: ScheduledWorkout
) -> dict[str, JsonValue]:
    """Synthetic destination contract for offline acceptance of the handoff protocol."""
    if entry.workout_id is None:
        raise ToolError("calendar_conflict")
    workout = TimedRun.read(client, entry.workout_id)
    return {
        "date": entry.day.isoformat(),
        "workout": workout.model_dump(mode="json", exclude_unset=True),
    }


class _FixtureWorkout(BaseModel):
    workoutId: int
    workoutSegments: list[JsonValue]
    workoutName: str
    fixtureFromPlan: StrictBool | None = None
    fixtureDestinationId: str | None = None
    fixtureSource: str | None = None
    fixtureRequestId: str | None = None


class _FixtureCreate(BaseModel):
    workout: _FixtureWorkout


def fixture_original_matches(
    client: GarminClient, item: HandoffStatus, payload: str
) -> bool:
    expected = _FixtureCreate.model_validate_json(payload).workout
    actual = _FixtureWorkout.model_validate(
        client.get_workout_by_id(item.original_workout_id)
    )
    return (
        actual.workoutId == expected.workoutId == item.original_workout_id
        and actual.workoutName == expected.workoutName
        and actual.workoutSegments == expected.workoutSegments
    )


def _mirror_candidate(
    client: GarminClient,
    item: HandoffStatus,
    expected: _FixtureWorkout,
    entry: ScheduledWorkout,
) -> tuple[MirrorStatus, Mirror | None]:
    if entry.workout_id is None or entry.schedule_id is None:
        return "waiting", None
    actual = _FixtureWorkout.model_validate(client.get_workout_by_id(entry.workout_id))
    if actual.fixtureSource != "stryd" or actual.fixtureRequestId != str(
        item.request_id
    ):
        return "waiting", None
    if (
        actual.fixtureFromPlan is not False
        or not actual.fixtureDestinationId
        or actual.workoutId != entry.workout_id
        or entry.sport != "running"
        or (
            item.reported_stryd_id is not None
            and actual.fixtureDestinationId != item.reported_stryd_id
        )
        or actual.workoutSegments != expected.workoutSegments
    ):
        return "conflict", None
    return "matched", Mirror(
        entry.schedule_id, actual.workoutId, actual.fixtureDestinationId, entry.day
    )


def _mirror_day(client: GarminClient, item: HandoffStatus) -> date | None:
    if item.stage != "promoted_to_stryd" or item.linked_schedule_id is None:
        return item.day
    try:
        linked = CalendarEditor.entry(client, item.linked_schedule_id)
    except GarminConnectNotFoundError:
        return None
    return linked.day


def fixture_match_mirror(
    client: GarminClient, item: HandoffStatus, payload: str
) -> tuple[MirrorStatus, Mirror | None]:
    expected = _FixtureCreate.model_validate_json(payload).workout
    day = _mirror_day(client, item)
    if day is None:
        return "waiting", None
    entries = read_calendar(client, day, day)
    found: list[Mirror] = []
    for entry in entries:
        if (
            entry.schedule_id == item.original_schedule_id
            or entry.workout_id == item.original_workout_id
            or entry.day != day
        ):
            continue
        status, mirror = _mirror_candidate(client, item, expected, entry)
        if status == "conflict":
            return status, None
        if mirror is not None:
            found.append(mirror)
    if len(found) > 1:
        return "ambiguous", None
    if not found:
        return "waiting", None
    mirror = found[0]
    if item.linked_schedule_id is not None and (
        item.linked_schedule_id != mirror.schedule_id
        or item.linked_workout_id != mirror.workout_id
    ):
        return "conflict", None
    return "matched", mirror
