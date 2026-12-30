"""Phase 2 MCP schemas and read-only operations."""

from datetime import date
from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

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
from training_hub_mcp.strength import ExercisePage, search

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True
)


def check_dates(start: date, end: date) -> None:
    if not 0 <= (end - start).days < 366:
        raise ToolError("invalid_date_range")


type Filter = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]


class StepGuide(BaseModel):
    sport: Literal["strength_training"]
    rules: list[str]
    create_workout_spec: dict[str, object]
    edit_workout_spec: dict[str, object]


def register(server: FastMCP, adapter: GarminAdapter) -> None:
    @server.tool(annotations=READ_ONLY)
    async def garmin_search_strength_exercises(
        name: Filter | None = None,
        category: Filter | None = None,
        equipment: Filter | None = None,
        muscle_group: Filter | None = None,
        start: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> ExercisePage:
        """Search the pinned Garmin exercise catalog. Name matches part of a name or ID.
        Other filters match exact keys ignoring case and separators. Muscle matches
        primary or secondary. Use next_start to page. Copy BOTH category and exercise
        into a strength step. Empty equipment metadata is inconclusive.
        """
        return search(name, category, equipment, muscle_group, start, limit)

    @server.tool(annotations=READ_ONLY)
    async def garmin_get_workout_step_schema(
        sport: Literal["strength_training"] = "strength_training",
    ) -> StepGuide:
        """Get strength_training creation and step-edit examples and load rules.
        Use when a client abbreviates the nested workout_spec schema.
        """
        return StepGuide(
            sport=sport,
            rules=[
                "Pass the example as workout_spec and supply a fresh request_id "
                "UUID. Reuse it on retry.",
                "Use garmin_create_workout_template or add date_ymd to "
                "garmin_create_and_schedule_workout.",
                "Use garmin_search_strength_exercises for category + exercise. "
                "Exercise kind maps to interval.",
                "Kinds: warmup, exercise, interval, rest, recovery, cooldown, "
                "other. Use description for notes.",
                "Choose one ending: reps, seconds, calories, heart_rate_bpm or "
                "lap_button=true. No reps or loads on rest.",
                "Supply duration_seconds as an estimate if any ending is not "
                "time. Repeat with repetitions + steps; optional skip_last_rest.",
                "Choose weight {mode:manual, value, unit:lb or kg}, "
                "{mode:bodyweight}, {mode:verbal, text}, or weight_kg. Bodyweight "
                "and verbal use notes. Specify per hand or total in notes.",
                "Alternatively use benchmark_load {benchmark_key, percentage} "
                "with a linked, set max from garmin_list_strength_benchmarks.",
                "Read garmin_get_workout_template for stepOrder. Edit a repeat "
                "child to change every round. Replace steps for different sets.",
                "Add workout_id to garmin_edit_workout_template for ALL dates. "
                "For one date use garmin_edit_scheduled_workout with schedule_id, "
                "date_ymd and preview first. Null weight clears the load.",
            ],
            create_workout_spec={
                "name": "Full body",
                "sport": sport,
                "duration_seconds": 720,
                "steps": [
                    {
                        "kind": "warmup",
                        "seconds": 180,
                        "description": "Gentle mobility",
                    },
                    {
                        "repetitions": 2,
                        "steps": [
                            {
                                "kind": "exercise",
                                "category": "BENCH_PRESS",
                                "exercise": "DUMBBELL_BENCH_PRESS",
                                "reps": 10,
                                "weight": {"mode": "manual", "value": 20, "unit": "lb"},
                                "description": "20 lb per hand",
                            },
                            {"kind": "rest", "seconds": 60},
                            {
                                "category": "PLANK",
                                "exercise": "PLANK",
                                "seconds": 30,
                                "weight": {"mode": "bodyweight"},
                            },
                            {"kind": "rest", "seconds": 60},
                        ],
                    },
                    {"kind": "cooldown", "seconds": 120},
                ],
            },
            edit_workout_spec={
                "duration_seconds": 720,
                "step_edits": [
                    {
                        "step_order": 3,
                        "reps": 8,
                        "weight": {"mode": "manual", "value": 10, "unit": "kg"},
                        "description": "10 kg per hand",
                    }
                ],
            },
        )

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
        calendar or library results. This is the current template. Compare
        garmin_get_strength_prescription for the original. Use exerciseName as
        exercise with category and stepOrder as step_order when editing.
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
        """Read fresh Garmin activity data including actual strength sets and rests.
        Preserve candidate probabilities and missing loads. Use linked workout IDs
        with garmin_get_strength_prescription and garmin_get_workout_template.
        Never substitute a planned value or assume a step index equals stepOrder.
        """
        return await adapter.details(activity_id)

    @server.tool(annotations=READ_ONLY)
    async def garmin_get_body_composition(
        start_date: date, end_date: date
    ) -> BodyComposition:
        """Read recorded scale measurements over an inclusive date range."""
        check_dates(start_date, end_date)
        return await adapter.composition(start_date, end_date)
