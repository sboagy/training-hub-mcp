"""Phase 2 MCP schemas and read-only operations."""

from datetime import date
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from training_hub_mcp.adapters.benchmarks import StrengthBenchmark, read_benchmarks
from training_hub_mcp.adapters.events import (
    CalendarEvent,
    get_event,
    list_events,
    primary_event,
)
from training_hub_mcp.adapters.garmin import GarminAdapter
from training_hub_mcp.adapters.run_template import SportCatalog
from training_hub_mcp.models import (
    Activity,
    ActivityDetails,
    BodyComposition,
    Readiness,
    ScheduledWorkout,
    WorkoutDocument,
)

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True
)


def check_dates(start: date, end: date) -> None:
    if not 0 <= (end - start).days < 366:
        raise ToolError("invalid_date_range")


def register(server: FastMCP, adapter: GarminAdapter) -> None:
    @server.tool(annotations=READ_ONLY)
    async def garmin_list_calendar_events(
        start_date: date, end_date: date
    ) -> list[CalendarEvent]:
        """List Garmin calendar events, including races, over an inclusive date range.
        Use garmin_get_calendar for scheduled workouts.
        """
        check_dates(start_date, end_date)
        return await adapter.call(lambda c: list_events(c, start_date, end_date))

    @server.tool(annotations=READ_ONLY)
    async def garmin_get_calendar_event(
        event_id: Annotated[int, Field(gt=0)],
    ) -> CalendarEvent:
        """Read an event by ID, including its distance, goal and priority."""
        return await adapter.call(lambda c: get_event(c, event_id))

    @server.tool(annotations=READ_ONLY)
    async def garmin_get_primary_event() -> CalendarEvent | None:
        """Read the athlete's primary Garmin event, or null when none is selected."""
        return await adapter.call(primary_event)

    @server.tool(annotations=READ_ONLY)
    async def garmin_list_strength_benchmarks() -> list[StrengthBenchmark]:
        """Read all Garmin Benchmark Exercises, including entries with no saved max.
        Use benchmarkKey in a workout step's benchmark_load. Preserve the reported
        weight unit. Never infer a max from an unset entry.
        """
        return await adapter.call(read_benchmarks)

    @server.tool(annotations=READ_ONLY)
    async def garmin_list_workout_sports() -> dict[str, str]:
        """List Garmin's native structured workout sport keys for template creation.
        Walking and hiking map to Custom (other), trail_running to Run, when absent.
        The requested profile is recorded in coaching notes in those cases.
        """
        return await adapter.call(
            lambda c: SportCatalog.model_validate(c.get_workout_types()).menu()
        )

    @server.tool(annotations=READ_ONLY)
    async def garmin_get_workout_template(
        workout_id: Annotated[int, Field(gt=0)],
    ) -> WorkoutDocument:
        """Read the full saved Garmin workout by library workout_id, including steps,
        repeats, notes, targets and provider metadata. Use the workout_id from
        calendar or library results.
        """
        return await adapter.workout(workout_id)

    @server.tool(annotations=READ_ONLY)
    async def garmin_list_workout_templates(
        start: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 25,
    ) -> list[WorkoutDocument]:
        """Read a page of Garmin library records, including unscheduled workouts.
        Advance start by the number returned. Use get_workout_template for the
        complete definition.
        """
        return await adapter.templates(start, limit)

    @server.tool(annotations=READ_ONLY)
    async def garmin_get_calendar(
        start_date: date, end_date: date
    ) -> list[ScheduledWorkout]:
        """List scheduled Garmin workouts in an inclusive calendar date range."""
        check_dates(start_date, end_date)
        return await adapter.calendar(start_date, end_date)

    @server.tool(annotations=READ_ONLY)
    async def garmin_get_daily_readiness(date_ymd: date) -> Readiness:
        """Read sleep, HRV, resting HR, Body Battery and active calories for a day."""
        return await adapter.readiness(date_ymd)

    @server.tool(annotations=READ_ONLY)
    async def garmin_list_activities(
        start_date: date,
        end_date: date,
        sport_type: Annotated[str, Field(pattern=r"^[a-z_]{1,64}$")] | None = None,
    ) -> list[Activity]:
        """List activities in an inclusive date range, optionally filtered by sport."""
        check_dates(start_date, end_date)
        return await adapter.activities(start_date, end_date, sport_type)

    @server.tool(annotations=READ_ONLY)
    async def garmin_get_activity_details(
        activity_id: Annotated[int, Field(gt=0)],
    ) -> ActivityDetails:
        """Read an activity summary and its exercise sets for strength training."""
        return await adapter.details(activity_id)

    @server.tool(annotations=READ_ONLY)
    async def garmin_get_body_composition(
        start_date: date, end_date: date
    ) -> BodyComposition:
        """Read recorded scale measurements over an inclusive date range."""
        check_dates(start_date, end_date)
        return await adapter.composition(start_date, end_date)
