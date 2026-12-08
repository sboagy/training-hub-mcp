"""Write-scoped tools for individual Garmin workout occurrences."""

from datetime import date
from uuid import UUID

from fastmcp import FastMCP
from fastmcp.server.auth import require_scopes
from mcp.types import ToolAnnotations
from pydantic import PositiveInt

from training_hub_mcp.adapters.calendar import CalendarEditor, RunSpec
from training_hub_mcp.adapters.garmin import GarminAdapter
from training_hub_mcp.models import ScheduledWorkout

WRITE_SCOPE = "training:calendar:write"


def register_calendar(
    server: FastMCP, adapter: GarminAdapter, editor: CalendarEditor
) -> None:
    write = require_scopes(WRITE_SCOPE)

    @server.tool(auth=write, annotations=ToolAnnotations(destructiveHint=False))
    async def garmin_create_and_schedule_workout(
        date_ymd: date, workout_spec: RunSpec, request_id: UUID
    ) -> ScheduledWorkout:
        """Create a timed run and schedule it. Reuse the request ID on retry."""
        return await adapter.call(
            lambda c: editor.schedule(c, request_id, date_ymd, workout_spec)
        )

    @server.tool(auth=write, annotations=ToolAnnotations(destructiveHint=False))
    async def garmin_schedule_workout(
        date_ymd: date, workout_id: PositiveInt, request_id: UUID
    ) -> ScheduledWorkout:
        """Schedule another occurrence of a template. Reuse the request ID on retry."""
        return await adapter.call(
            lambda c: editor.schedule(c, request_id, date_ymd, workout_id)
        )

    @server.tool(auth=write)
    async def garmin_reschedule_workout(
        schedule_id: PositiveInt, date_ymd: date
    ) -> None:
        """Move one Training Hub calendar occurrence to the specified day."""
        await adapter.call(lambda c: editor.change(c, schedule_id, date_ymd))

    @server.tool(auth=write)
    async def garmin_delete_scheduled_workout(schedule_id: PositiveInt) -> None:
        """Unschedule one Training Hub occurrence and preserve its workout template."""
        await adapter.call(lambda c: editor.change(c, schedule_id, None))
