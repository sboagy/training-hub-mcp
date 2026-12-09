"""Calendar tools for journal-tracked Garmin workout occurrences."""

from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import anyio
from fastmcp import FastMCP
from fastmcp.server.auth import require_scopes
from mcp.types import ToolAnnotations
from pydantic import PositiveInt

from training_hub_mcp.adapters.benchmarks import (
    BenchmarkValue,
    StrengthBenchmark,
    clear_benchmark,
    set_benchmark,
)
from training_hub_mcp.adapters.calendar import (
    CalendarEditor,
    DueRun,
    TemplateRef,
)
from training_hub_mcp.adapters.garmin import GarminAdapter
from training_hub_mcp.adapters.run_edit import WorkoutEditSpec
from training_hub_mcp.adapters.run_template import CreateWorkoutSpec
from training_hub_mcp.adapters.workout_edit import (
    EditResult,
    EditScope,
    ScheduledRunEditor,
)
from training_hub_mcp.models import ScheduledWorkout
from training_hub_mcp.state import HandoffStatus
from training_hub_mcp.tools.garmin import READ_ONLY

WRITE_SCOPE = "training:calendar:write"
BENCHMARK_SCOPE = "training:benchmarks:write"


def register_calendar(
    server: FastMCP,
    adapter: GarminAdapter,
    editor: CalendarEditor,
    timezone: ZoneInfo | None,
) -> None:
    write = require_scopes(WRITE_SCOPE)
    edits = ScheduledRunEditor(editor)
    benchmarks = require_scopes(BENCHMARK_SCOPE)

    @server.tool(auth=benchmarks, annotations=ToolAnnotations(destructive_hint=True))
    async def garmin_set_strength_benchmark(
        benchmark_key: str, value: BenchmarkValue
    ) -> StrengthBenchmark:
        """Set or update an account-wide lifting benchmark using a recorded weight
        and reps. For a measured one-rep max use reps=1. Read the benchmark list
        for the exact key. This can change loads for every workout linked to it.
        """
        return await adapter.call(lambda c: set_benchmark(c, benchmark_key, value))

    @server.tool(auth=benchmarks, annotations=ToolAnnotations(destructive_hint=True))
    async def garmin_clear_strength_benchmark(benchmark_key: str) -> StrengthBenchmark:
        """Clear the selected saved lifting max in Garmin. The exercise remains
        listed as unset. This affects every workout linked to that benchmark.
        """
        return await adapter.call(lambda c: clear_benchmark(c, benchmark_key))

    @server.tool(annotations=READ_ONLY)
    async def list_workout_handoffs() -> list[HandoffStatus]:
        """Recover outstanding workout handoffs and their last Garmin mirror checks."""
        return await anyio.to_thread.run_sync(editor.state.open_handoffs)

    if timezone is not None:

        @server.tool(annotations=READ_ONLY)
        async def garmin_list_due_runs() -> list[DueRun]:
            """List tracked Garmin runs for handoff review over 14 athlete-local dates.

            Each result includes the stable local occurrence ID.
            """
            today = datetime.now(timezone).date()
            return await adapter.call(lambda c: editor.due_runs(c, today))

    @server.tool(auth=write, annotations=ToolAnnotations(destructive_hint=False))
    async def garmin_create_workout_template(
        workout_spec: CreateWorkoutSpec, request_id: UUID
    ) -> TemplateRef:
        """Save a reusable structured Garmin workout without scheduling it. Reuse the
        request ID on retry.
        """
        return await adapter.call(
            lambda c: editor.create_template(c, request_id, workout_spec)
        )

    @server.tool(auth=write, annotations=ToolAnnotations(destructive_hint=False))
    async def garmin_create_and_schedule_workout(
        date_ymd: date, workout_spec: CreateWorkoutSpec, request_id: UUID
    ) -> ScheduledWorkout:
        """Save and schedule a Garmin workout with notes, steps, repeats and targets.
        Reuse the request ID on retry.
        """
        return await adapter.call(
            lambda c: editor.schedule(c, request_id, date_ymd, workout_spec)
        )

    @server.tool(auth=write, annotations=ToolAnnotations(destructive_hint=False))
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

    @server.tool(auth=write, annotations=ToolAnnotations(destructive_hint=True))
    async def garmin_delete_workout_template(workout_id: PositiveInt) -> None:
        """Permanently delete the library template. This can affect every scheduled
        use. For a single date use garmin_delete_scheduled_workout. Unschedule
        any active Training Hub occurrences before explicitly deleting the template.
        """
        await adapter.call(lambda c: editor.delete_template(c, workout_id))

    @server.tool(auth=write)
    async def garmin_edit_workout_template(
        workout_id: PositiveInt, workout_spec: WorkoutEditSpec, request_id: UUID
    ) -> TemplateRef:
        """Edit a saved workout template in place, including unscheduled templates.
        This changes ALL dates using it. Use only for an explicit library-wide edit.
        Use segment_order for one leg or segments to replace all Multisport legs.
        Read the template first for stepOrder values. For one date use
        garmin_edit_scheduled_workout. Reuse the same request ID on retry.
        """
        return await adapter.call(
            lambda c: edits.library(c, request_id, workout_id, workout_spec)
        )

    @server.tool(auth=write)
    async def garmin_edit_scheduled_workout(
        schedule_id: PositiveInt,
        date_ymd: date,
        workout_spec: WorkoutEditSpec,
        request_id: UUID,
        apply_to: EditScope = "preview",
    ) -> EditResult:
        """Edit a tracked structured workout. Read its template for stepOrder values.
        Use step_edits for individual steps and steps for a full replacement.

        For one date, offer a separate copy and wait for the athlete's permission
        before confirmed_date_copy with identical arguments and request ID.
        Use saved_template only when explicitly asked
        to edit the library workout for all dates. Reuse the request ID on retry.
        A successful date copy returns the replacement schedule and workout IDs.
        """
        return await adapter.call(
            lambda c: edits.apply(
                c, request_id, schedule_id, date_ymd, workout_spec, apply_to
            )
        )
