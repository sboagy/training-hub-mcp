"""Calendar operations for individually tracked workouts."""

from collections import Counter
from datetime import date, timedelta
from hashlib import sha256
from uuid import UUID

from fastmcp.exceptions import ToolError
from garminconnect.exceptions import GarminConnectNotFoundError
from garminconnect.workout import BaseWorkout
from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from training_hub_mcp.adapters.garmin import GarminReads, GarminWrites, read_calendar
from training_hub_mcp.adapters.run_template import CreateWorkoutSpec, Name, SportCatalog
from training_hub_mcp.adapters.strength_workout import (
    WORKOUT_DOCUMENT,
    prescription_json,
    validate_strength,
    verify_prescription,
)
from training_hub_mcp.models import ScheduledWorkout
from training_hub_mcp.state import CalendarState, CreatedSchedule


class RunSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    name: Name
    duration_seconds: int = Field(ge=1, le=86400)

    def workout(self) -> BaseWorkout:
        return CreateWorkoutSpec(
            name=self.name, duration_seconds=self.duration_seconds
        ).workout()


class Uploaded(BaseModel):
    id: PositiveInt = Field(validation_alias="workoutId")


class TemplateRef(BaseModel):
    workout_id: PositiveInt


class ScheduleID(BaseModel):
    id: PositiveInt = Field(validation_alias="workoutScheduleId")


class DueRun(BaseModel):
    occurrence_id: UUID
    workout: ScheduledWorkout


class CalendarEditor:
    def __init__(self, state: CalendarState) -> None:
        self.state = state

    def due_runs(self, client: GarminReads, today: date) -> list[DueRun]:
        end = today + timedelta(days=13)
        pending = self.state.pending_occurrences(today, end)
        if not pending:
            return []
        entries = read_calendar(client, today, end)
        counts = Counter(entry.schedule_id for entry in entries)
        due: list[DueRun] = []
        for entry in entries:
            if entry.schedule_id is None or entry.workout_id is None:
                continue
            key = (entry.schedule_id, entry.workout_id, entry.day)
            if (
                key in pending
                and entry.sport == "running"
                and counts[entry.schedule_id] == 1
            ):
                due.append(DueRun(occurrence_id=pending[key], workout=entry))
        return sorted(due, key=lambda run: (run.workout.day, run.occurrence_id))

    @staticmethod
    def entry(client: GarminWrites, schedule_id: int) -> ScheduledWorkout:
        result = ScheduledWorkout.model_validate(
            client.get_scheduled_workout_by_id(schedule_id)
        )
        if result.schedule_id != schedule_id:
            raise ToolError("calendar_conflict")
        return result

    @staticmethod
    def build_template(client: GarminWrites, spec: RunSpec | CreateWorkoutSpec) -> str:
        if isinstance(spec, CreateWorkoutSpec) and (spec.sport or spec.segments):
            catalog = SportCatalog.model_validate(client.get_workout_types())
            workout = spec.workout(catalog)
        else:
            workout = spec.workout()
        payload = workout.model_dump_json(exclude_none=True)
        validate_strength(client, WORKOUT_DOCUMENT.validate_json(payload))
        return payload

    def verify_upload(
        self, client: GarminWrites, request: UUID, wid: int, *, schedule: bool
    ) -> None:
        expected = self.state.pending_plan(request, wid)
        if not expected:
            if schedule:
                raise ToolError("occurrence_unavailable")
            return
        # A failed read is safe to retry. A confirmed mismatch stops this request.
        actual = client.get_workout_by_id(wid)
        try:
            verify_prescription(expected, actual, wid)
        except ToolError:
            if schedule:
                self.state.reject_upload(request, wid)
            raise
        self.state.confirm_upload(request, wid, schedule=schedule)

    def delete_template(self, client: GarminWrites, workout_id: int) -> None:
        with self.state.template_deletion(workout_id):
            try:
                client.delete_workout(workout_id)
            except GarminConnectNotFoundError:
                return
            try:
                client.get_workout_by_id(workout_id)
            except GarminConnectNotFoundError:
                return
            raise ToolError("calendar_outcome_unconfirmed")

    def create_template(
        self, client: GarminWrites, request: UUID, spec: CreateWorkoutSpec
    ) -> TemplateRef:
        intent = sha256(spec.model_dump_json(exclude_none=True).encode()).hexdigest()
        document = self.build_template(client, spec)
        plan = prescription_json(document)
        existing = self.state.begin_template(request, intent)
        if existing is None:
            existing = Uploaded.model_validate(client.upload_workout(document)).id
            self.state.finish_template(request, existing, plan)
        if plan:
            self.verify_upload(client, request, existing, schedule=False)
        return TemplateRef(workout_id=existing)

    def _resume_schedule(
        self, client: GarminWrites, request: UUID, day: date, previous: CreatedSchedule
    ) -> ScheduledWorkout:
        entry = self.entry(client, previous.schedule_id)
        if entry.workout_id != previous.workout_id:
            raise ToolError("calendar_conflict")
        if previous.verifying:
            if entry.day != day:
                raise ToolError("calendar_conflict")
            self.state.verified(request)
        return entry

    def schedule(
        self,
        client: GarminWrites,
        request: UUID,
        day: date,
        template: RunSpec | CreateWorkoutSpec | int,
    ) -> ScheduledWorkout:
        payload = (
            template.model_dump_json(exclude_none=True)
            if not isinstance(template, int)
            else str(template)
        )
        intent = sha256(f"{day}/{payload}".encode()).hexdigest()
        document = (
            template
            if isinstance(template, int)
            else self.build_template(client, template)
        )
        plan = prescription_json(document)
        previous = self.state.begin_create(request, intent, day)
        if isinstance(previous, CreatedSchedule):
            return self._resume_schedule(client, request, day, previous)
        if previous is None:
            workout_id = (
                document
                if isinstance(document, int)
                else Uploaded.model_validate(client.upload_workout(document)).id
            )
            self.state.uploaded(request, workout_id, plan)
        else:
            workout_id = previous.workout_id
        if previous is not None or plan:
            self.verify_upload(client, request, workout_id, schedule=True)
        result = client.schedule_workout(workout_id, day.isoformat())
        schedule_id = ScheduleID.model_validate(result).id
        self.state.scheduled(request, schedule_id)
        entry = self.entry(client, schedule_id)
        if entry.workout_id != workout_id or entry.day != day:
            raise ToolError("calendar_conflict")
        self.state.verified(request)
        return entry

    def change(
        self, client: GarminWrites, schedule_id: int, target: date | None
    ) -> None:
        reservation = self.state.reserve(schedule_id, target)
        try:
            entry = self.entry(client, schedule_id)
        except GarminConnectNotFoundError:
            if target is not None:
                raise
            self.state.finish(schedule_id, target, reservation.version)
            return
        if entry.workout_id != reservation.workout_id:
            raise ToolError("calendar_conflict")
        if target is not None and entry.day == target:
            self.state.finish(schedule_id, target, reservation.version)
            return
        if entry.day != reservation.day:
            raise ToolError("calendar_conflict")
        if not reservation.fresh:
            # A previous request may still be in flight. Only reconcile by observation.
            raise ToolError("calendar_outcome_unconfirmed")
        if target is None:
            client.unschedule_workout(schedule_id)
            try:
                self.entry(client, schedule_id)
            except GarminConnectNotFoundError:
                self.state.finish(schedule_id, None, reservation.version)
                return
            raise ToolError("calendar_outcome_unconfirmed")
        client.reschedule_workout(schedule_id, target.isoformat())
        moved = self.entry(client, schedule_id)
        if moved.workout_id != reservation.workout_id or moved.day != target:
            raise ToolError("calendar_conflict")
        self.state.finish(schedule_id, target, reservation.version)
