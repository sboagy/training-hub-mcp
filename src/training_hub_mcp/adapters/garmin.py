"""Serialized, token-only access to the Garmin read API."""

from collections.abc import Callable
from datetime import date
from pathlib import Path
from time import monotonic
from typing import Protocol

import anyio
from fastmcp.exceptions import ToolError
from garminconnect.exceptions import (
    GarminConnectAuthenticationError,
    GarminConnectNotFoundError,
    GarminConnectTooManyRequestsError,
)
from pydantic import JsonValue, TypeAdapter

from training_hub_mcp.adapters.garmin_sdk import WorkoutGarmin as Garmin
from training_hub_mcp.models import (
    Activity,
    ActivityDetails,
    BodyComposition,
    DailyStats,
    ExerciseSets,
    Hrv,
    Readiness,
    ScheduledWorkout,
    Sleep,
    WorkoutDocument,
    WorkoutLink,
)


class GarminReads(Protocol):
    def get_scheduled_workouts_by_period(self, start: str, end: str, /) -> object: ...
    def get_stats(self, cdate: str, /) -> object: ...
    def get_sleep_data(self, cdate: str, /) -> object: ...
    def get_hrv_data(self, cdate: str, /) -> object: ...
    def get_activities_by_date(
        self, start: str, end: str, sport: str | None, /
    ) -> object: ...
    def get_activity(self, activity_id: str, /) -> object: ...
    def get_activity_exercise_sets(self, activity_id: str, /) -> object: ...
    def get_activity_workouts(self, activity_id: str, /) -> object: ...
    def get_weight_snapshot(self, start: str, end: str, /) -> object: ...


class GarminWrites(Protocol):
    def get_workout_by_id(self, workout_id: int, /) -> object: ...
    def copy_workout(self, workout_id: int, name: str, /) -> object: ...
    def update_workout(self, workout_id: int, payload: str, /) -> object: ...
    def save_strength_benchmark(
        self, benchmark_id: int, body: dict[str, JsonValue], /
    ) -> None: ...
    def clear_strength_benchmark(self, benchmark_id: int, /) -> None: ...
    def get_strength_benchmarks(self) -> object: ...
    def get_workout_types(self) -> object: ...
    def upload_workout(self, payload: str, /) -> object: ...
    def delete_workout(self, workout_id: int, /) -> object: ...
    def schedule_workout(self, workout_id: int, day: str, /) -> object: ...
    def get_scheduled_workout_by_id(self, schedule_id: int, /) -> object: ...
    def reschedule_workout(self, schedule_id: int, day: str, /) -> object: ...
    def unschedule_workout(self, schedule_id: int, /) -> object: ...


class GarminClient(GarminReads, GarminWrites, Protocol):
    def get_calendar_events(self, start: str, end: str, /) -> object: ...
    def get_calendar_event(self, event_id: int, /) -> object: ...
    def get_primary_event(self) -> object: ...
    def create_calendar_event(self, event: dict[str, JsonValue], /) -> object: ...
    def update_calendar_event(
        self, event_id: int, event: dict[str, JsonValue], /
    ) -> object: ...
    def delete_calendar_event(self, event_id: int, /) -> object: ...
    def get_workouts(self, start: int, limit: int, /) -> object: ...


class ProviderError(ToolError):
    """Public fixed error code, safe to return in an MCP error."""


def token_session(directory: Path) -> Garmin:
    if not (directory / "garmin_tokens.json").is_file():
        raise GarminConnectAuthenticationError()
    client = Garmin(retry_attempts=0)
    client.login(str(directory))
    return client


def read_calendar(
    client: GarminReads, start: date, end: date
) -> list[ScheduledWorkout]:
    return TypeAdapter(list[ScheduledWorkout]).validate_python(
        client.get_scheduled_workouts_by_period(start.isoformat(), end.isoformat())
    )


def read_strength_details(client: GarminReads, details: ActivityDetails) -> None:
    activity_id = details.activity.activity_id
    key = str(activity_id)
    try:
        response = client.get_activity_exercise_sets(key)
    except GarminConnectNotFoundError:
        response = None
    sets = ExerciseSets.model_validate(response if response is not None else {})
    if sets.activity_id not in (None, activity_id):
        raise ToolError("exercise_set_activity_id_mismatch")
    details.exercise_sets_available = sets.sets is not None
    details.exercise_sets = sets.sets or []
    try:
        links = client.get_activity_workouts(key)
    except GarminConnectNotFoundError:
        links = None
    details.linked_workouts = TypeAdapter(list[WorkoutLink] | None).validate_python(
        links
    )


class GarminAdapter:
    def __init__(
        self,
        connect: Callable[[], GarminClient],
        checkpoint: Callable[[], None] | None = None,
    ) -> None:
        self.connect = connect
        self.checkpoint = checkpoint
        self._client: GarminClient | None = None
        self._lock = anyio.Lock()
        self._retry_at = 0.0
        self._reason = "provider_unavailable"

    async def call[T](self, operation: Callable[[GarminClient], T]) -> T:
        def execute() -> T:
            if self._client is None:
                self._client = self.connect()
            try:
                return operation(self._client)
            finally:
                if self.checkpoint is not None:
                    self.checkpoint()

        async with self._lock:
            if monotonic() < self._retry_at:
                raise ProviderError(self._reason)
            try:
                return await anyio.to_thread.run_sync(execute)
            except ToolError:
                raise
            except GarminConnectNotFoundError:
                raise ProviderError("not_found") from None
            except GarminConnectAuthenticationError:
                self._client = None
                self._reason, delay = "reauth_required", 60
            except GarminConnectTooManyRequestsError:
                self._reason, delay = "provider_rate_limited", 300
            except Exception:
                self._reason, delay = "provider_unavailable", 15
            self._retry_at = monotonic() + delay
            raise ProviderError(self._reason)

    async def readiness(self, day: date) -> Readiness:
        def read(client: GarminReads) -> Readiness:
            key = day.isoformat()
            stats = DailyStats.model_validate(client.get_stats(key))

            def optional_read(method: Callable[[str], object]) -> object:
                try:
                    return method(key)
                except GarminConnectNotFoundError:
                    return None

            sleep = optional_read(client.get_sleep_data)
            hrv = optional_read(client.get_hrv_data)
            return Readiness(
                day=day,
                stats=stats,
                sleep_seconds=Sleep.model_validate(sleep).seconds
                if sleep is not None
                else None,
                overnight_hrv_ms=Hrv.model_validate(hrv).overnight_ms
                if hrv is not None
                else None,
            )

        return await self.call(read)

    async def calendar(self, start: date, end: date) -> list[ScheduledWorkout]:
        return await self.call(lambda c: read_calendar(c, start, end))

    async def workout(self, workout_id: int) -> WorkoutDocument:
        def read(client: GarminClient) -> WorkoutDocument:
            document = WorkoutDocument.model_validate(
                client.get_workout_by_id(workout_id)
            )
            if document.workoutId != workout_id:
                raise ToolError("calendar_conflict")
            return document

        return await self.call(read)

    async def templates(self, start: int, limit: int) -> list[WorkoutDocument]:
        return await self.call(
            lambda c: TypeAdapter(list[WorkoutDocument]).validate_python(
                c.get_workouts(start, limit)
            )
        )

    async def activities(
        self, start: date, end: date, sport: str | None
    ) -> list[Activity]:
        # Garmin reports strength_training on activities but can reject it
        # as a search filter. Match that exact type in the requested range.
        local_strength = sport == "strength_training"
        provider_filter = None if local_strength else sport
        activities = await self.call(
            lambda c: TypeAdapter(list[Activity]).validate_python(
                c.get_activities_by_date(
                    start.isoformat(), end.isoformat(), provider_filter
                )
            )
        )
        if local_strength:
            return [activity for activity in activities if activity.sport == sport]
        return activities

    async def details(self, activity_id: int) -> ActivityDetails:
        def read(client: GarminReads) -> ActivityDetails:
            key = str(activity_id)
            raw = client.get_activity(key)
            activity = Activity.model_validate(raw)
            if activity.activity_id != activity_id:
                raise ToolError("activity_id_mismatch")
            details = ActivityDetails(
                activity=activity,
                exercise_sets=[],
                associated_workout_id=WorkoutLink.model_validate(raw).workout_id,
            )
            if activity.sport == "strength_training":
                read_strength_details(client, details)
            return details

        return await self.call(read)

    async def composition(self, start: date, end: date) -> BodyComposition:
        return await self.call(
            lambda c: BodyComposition.model_validate(
                c.get_weight_snapshot(start.isoformat(), end.isoformat())
            )
        )
