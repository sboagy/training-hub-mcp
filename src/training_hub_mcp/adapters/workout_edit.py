"""Edit a structured run and retain the identity of its local occurrence."""

from datetime import date
from hashlib import sha256
from typing import Literal
from uuid import UUID

from fastmcp.exceptions import ToolError
from garminconnect.exceptions import GarminConnectNotFoundError
from pydantic import BaseModel, ConfigDict, PositiveInt, ValidationError

from training_hub_mcp.adapters.calendar import (
    CalendarEditor,
    RunSpec,
    ScheduleID,
    TemplateRef,
    Uploaded,
)
from training_hub_mcp.adapters.garmin import GarminWrites
from training_hub_mcp.adapters.run_edit import RunEditSpec, read_edit
from training_hub_mcp.state import WorkoutEdit

EditScope = Literal["preview", "confirmed_date_copy", "saved_template"]


class EditResult(BaseModel):
    outcome: Literal["confirmation_required", "updated"]
    schedule_id: int
    workout_id: int
    other_tracked_dates: list[date] | None = None
    message: str


# Garmin PUT replaces the entire document. Retain extra fields and explicit
# nulls at every level, including step targets and provider-assigned IDs.
class GarminDocument(BaseModel):
    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)


class TimedStep(GarminDocument):
    type: Literal["ExecutableStepDTO"]
    endCondition: dict[str, object]
    endConditionValue: float


class Segment(GarminDocument):
    workoutSteps: list[TimedStep]


class TimedRun(GarminDocument):
    workoutId: PositiveInt
    workoutName: str
    sportType: dict[str, object]
    estimatedDurationInSecs: int
    workoutSegments: list[Segment]

    @classmethod
    def read(cls, client: GarminWrites, workout_id: int) -> "TimedRun":
        raw = client.get_workout_by_id(workout_id)
        try:
            run = cls.model_validate(raw)
        except ValidationError:
            raise ToolError("unsupported_workout_structure") from None
        if run.workoutId != workout_id:
            raise ToolError("calendar_conflict")
        if (
            run.sportType.get("sportTypeKey") != "running"
            or len(run.workoutSegments) != 1
            or len(run.workoutSegments[0].workoutSteps) != 1
            or run.step.endCondition.get("conditionTypeKey") != "time"
        ):
            raise ToolError("unsupported_workout_structure")
        return run

    @property
    def step(self) -> TimedStep:
        return self.workoutSegments[0].workoutSteps[0]

    def matches(self, spec: RunSpec) -> bool:
        return (
            self.workoutName == spec.name
            and self.estimatedDurationInSecs == spec.duration_seconds
            and self.step.endConditionValue == spec.duration_seconds
        )


class ScheduledRunEditor:
    def __init__(self, calendar: CalendarEditor) -> None:
        self.calendar = calendar
        self.state = calendar.state

    def library(
        self, client: GarminWrites, request: UUID, wid: int, spec: RunEditSpec
    ) -> TemplateRef:
        intent = sha256(
            f"library/{wid}/{spec.model_dump_json(exclude_unset=True)}".encode()
        ).hexdigest()
        edit = self.state.edit(request, intent)
        if edit is None:
            read_edit(client, wid, spec)
            self.state.begin_library_edit(request, intent, wid)
        while True:
            edit = self.state.edit(request, intent)
            if edit is None:
                raise ToolError("occurrence_unavailable")
            if edit.stage == "done":
                return TemplateRef(workout_id=wid)
            self.update(client, request, edit, spec, copy=False)

    def check_entry(
        self, client: GarminWrites, schedule_id: int, workout_id: int, day: date
    ) -> None:
        entry = self.calendar.entry(client, schedule_id)
        if entry.workout_id != workout_id or entry.day != day:
            raise ToolError("calendar_conflict")

    def apply(
        self,
        client: GarminWrites,
        request: UUID,
        schedule_id: int,
        day: date,
        spec: RunSpec | RunEditSpec,
        scope: EditScope,
    ) -> EditResult:
        if isinstance(spec, RunSpec):
            spec = RunEditSpec.model_validate(spec.model_dump())
        copy = scope == "confirmed_date_copy"
        intended_scope = "confirmed_date_copy" if scope == "preview" else scope
        intent = sha256(
            f"{schedule_id}/{day}/{intended_scope}/{spec.model_dump_json(exclude_unset=True)}".encode()
        ).hexdigest()
        edit = self.state.edit(request, intent) if scope != "preview" else None
        if edit is None:
            wid, version, siblings = self.state.edit_source(schedule_id, day)
            self.check_entry(client, schedule_id, wid, day)
            read_edit(client, wid, spec)
            if scope == "preview":
                self.state.offer_copy(request, intent, wid, version)
                return EditResult(
                    outcome="confirmation_required",
                    schedule_id=schedule_id,
                    workout_id=wid,
                    other_tracked_dates=siblings,
                    message="Other Garmin dates may use this saved workout. "
                    "Offer a separate edited copy for this date and wait for approval.",
                )
            self.state.begin_edit(request, intent, schedule_id, wid, day, copy=copy)
        while True:
            edit = self.state.edit(request, intent)
            if edit is None:
                raise ToolError("occurrence_unavailable")
            if edit.stage == "done":
                return EditResult(
                    outcome="updated",
                    schedule_id=edit.schedule_id,
                    workout_id=edit.workout_id,
                    message="Workout edit verified.",
                )
            self.advance(client, request, edit, schedule_id, day, spec, copy=copy)

    def advance(
        self,
        client: GarminWrites,
        request: UUID,
        edit: WorkoutEdit,
        original: int,
        day: date,
        spec: RunEditSpec,
        *,
        copy: bool,
    ) -> None:
        wid = edit.workout_id
        match edit.stage:
            case "ready_to_copy":
                self.check_entry(client, original, edit.original_workout, day)
                name, _, plan = read_edit(client, wid, spec)
                self.state.advance_edit(request, edit.stage, "copying")
                copied = Uploaded.model_validate(client.copy_workout(wid, name)).id
                if copied == wid:
                    raise ToolError("calendar_conflict")
                self.state.advance_edit(
                    request, "copying", "ready_to_update", workout_id=copied, plan=plan
                )
            case "ready_to_update" | "updating":
                self.check_entry(client, original, edit.original_workout, day)
                self.update(client, request, edit, spec, copy=copy)
            case "ready_to_schedule":
                self.check_entry(client, original, edit.original_workout, day)
                self.state.advance_edit(request, edit.stage, "scheduling")
                sid = ScheduleID.model_validate(
                    client.schedule_workout(wid, day.isoformat())
                ).id
                if sid == original:
                    raise ToolError("calendar_conflict")
                self.state.advance_edit(
                    request, "scheduling", "replacement_scheduled", schedule_id=sid
                )
            case "replacement_scheduled" | "removing_original":
                self.remove_original(client, request, edit, original, day, spec)
            case _:
                # A lost copy/schedule response gives us no verified provider ID.
                raise ToolError("calendar_outcome_unconfirmed")

    def update(
        self,
        client: GarminWrites,
        request: UUID,
        edit: WorkoutEdit,
        spec: RunEditSpec,
        *,
        copy: bool,
    ) -> None:
        wid = edit.workout_id
        pending = self.state.pending_plan(request, wid)
        _, payload, plan = read_edit(
            client, wid, spec, pending if edit.stage == "updating" else None
        )
        if pending and plan != pending:
            raise ToolError("strength_copy_mismatch_check_source_and_copy")
        if payload is None:
            self.state.advance_edit(
                request, edit.stage, "ready_to_schedule" if copy else "done"
            )
        elif edit.stage == "ready_to_update":
            self.state.advance_edit(
                request, edit.stage, "updating", plan=None if copy else plan
            )
            client.update_workout(wid, payload)
        else:
            raise ToolError("calendar_outcome_unconfirmed")

    def remove_original(
        self,
        client: GarminWrites,
        request: UUID,
        edit: WorkoutEdit,
        original: int,
        day: date,
        spec: RunEditSpec,
    ) -> None:
        self.check_entry(client, edit.schedule_id, edit.workout_id, day)
        _, outstanding, _ = read_edit(client, edit.workout_id, spec)
        if outstanding is not None:
            raise ToolError("calendar_conflict")
        try:
            self.check_entry(client, original, edit.original_workout, day)
        except GarminConnectNotFoundError:
            if edit.stage != "removing_original":
                raise ToolError("calendar_conflict") from None
            self.state.advance_edit(request, edit.stage, "done")
            return
        if edit.stage == "removing_original":
            raise ToolError("calendar_outcome_unconfirmed")
        self.state.advance_edit(request, edit.stage, "removing_original")
        client.unschedule_workout(original)
