"""Persist an eligible run's create arguments before returning them to the coach."""

from collections.abc import Callable
from datetime import date
from uuid import UUID, uuid4

from fastmcp.exceptions import ToolError
from pydantic import BaseModel, JsonValue, TypeAdapter

from training_hub_mcp.adapters.calendar import CalendarEditor
from training_hub_mcp.adapters.garmin import GarminClient
from training_hub_mcp.models import ScheduledWorkout
from training_hub_mcp.state import Handoff

_ARGUMENTS = TypeAdapter(dict[str, JsonValue])
_GOAL = "Schedule the selected calendar workout."


class PreparedHandoff(BaseModel):
    request_id: UUID
    create_arguments: dict[str, JsonValue]
    reported_stryd_id: str | None

    @classmethod
    def from_record(cls, record: Handoff) -> "PreparedHandoff":
        return cls(
            request_id=record.request_id,
            create_arguments=_ARGUMENTS.validate_json(record.payload),
            reported_stryd_id=record.stryd_id,
        )


class HandoffEditor:
    def __init__(
        self,
        calendar: CalendarEditor,
        convert: Callable[[GarminClient, ScheduledWorkout], dict[str, JsonValue]],
    ) -> None:
        self.calendar = calendar
        self.convert = convert

    def prepare(
        self, client: GarminClient, occurrence: UUID, today: date
    ) -> PreparedHandoff:
        state = self.calendar.state
        saved = state.handoff(occurrence)
        if saved is not None:
            return PreparedHandoff.from_record(saved)
        try:
            return self._prepare_new(client, occurrence, today)
        except ToolError:
            # A concurrent preparer may have reserved it since the first lookup.
            saved = state.handoff(occurrence)
            if saved is None:
                raise
            return PreparedHandoff.from_record(saved)

    def _prepare_new(
        self, client: GarminClient, occurrence: UUID, today: date
    ) -> PreparedHandoff:
        state = self.calendar.state
        source = state.handoff_source(occurrence)
        for candidate in self.calendar.due_runs(client, today):
            if candidate.occurrence_id == occurrence:
                request = uuid4()
                args = self.convert(client, candidate.workout)
                args.update(request_id=str(request), goal=_GOAL)
                payload = _ARGUMENTS.dump_json(args).decode()
                record = state.prepare_handoff(occurrence, source, payload, request)
                return PreparedHandoff.from_record(record)
        raise ToolError("occurrence_not_due")
