"""Deterministic offline data for deployment and client acceptance tests."""

from copy import deepcopy
from itertools import count

from fastmcp.exceptions import ToolError
from garminconnect.exceptions import GarminConnectNotFoundError
from garminconnect.workout import RunningWorkout
from pydantic import JsonValue, TypeAdapter

from training_hub_mcp.adapters.calendar import RunSpec
from training_hub_mcp.adapters.garmin import GarminClient, GarminReads
from training_hub_mcp.adapters.workout_edit import TimedRun
from training_hub_mcp.models import ScheduledWorkout

DAY = "2000-01-02"


class SyntheticGarmin(GarminReads):
    def __init__(self) -> None:
        example = RunSpec(name="Example workout", duration_seconds=300).workout()
        self._workouts: dict[int, dict[str, JsonValue]] = {
            4: example.to_dict() | {"workoutId": 4}
        }
        self._scheduled = {12: (4, DAY)}
        self._workout_ids = count(5)
        self._schedule_ids = count(13)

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
                "sportType": {"sportTypeKey": "running"},
            },
        }

    def upload_running_workout(self, workout: RunningWorkout) -> object:
        workout_id = next(self._workout_ids)
        self._workouts[workout_id] = workout.to_dict() | {"workoutId": workout_id}
        return {"workoutId": workout_id}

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
