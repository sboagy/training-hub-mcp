"""Two-phase handoff tools. Registration requires an approved destination converter."""

from datetime import datetime
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import require_scopes
from mcp.types import ToolAnnotations
from pydantic import Field, PositiveInt

from training_hub_mcp.adapters.garmin import GarminAdapter
from training_hub_mcp.adapters.handoff import HandoffEditor, PreparedHandoff
from training_hub_mcp.adapters.recovery import HandoffRecovery
from training_hub_mcp.state import HandoffStatus, TerminalOutcome
from training_hub_mcp.tools.calendar import WRITE_SCOPE


def register_handoff(
    server: FastMCP,
    adapter: GarminAdapter,
    handoffs: HandoffEditor,
    timezone: ZoneInfo,
    recovery: HandoffRecovery,
) -> None:
    write = require_scopes(WRITE_SCOPE)
    annotation = ToolAnnotations(destructive_hint=False, idempotent_hint=True)

    @server.tool(auth=write, annotations=annotation)
    async def prepare_stryd_handoff(occurrence_id: UUID) -> PreparedHandoff:
        """Reserve a due run and retrieve its saved create arguments on retries.

        A reported Stryd ID means the coach has already reported a creation.
        A missing ID after a timeout requires checking the destination first.
        """
        saved = await anyio.to_thread.run_sync(
            handoffs.calendar.state.handoff, occurrence_id
        )
        if saved is not None:
            return PreparedHandoff.from_record(saved)
        today = datetime.now(timezone).date()
        return await adapter.call(
            lambda client: handoffs.prepare(client, occurrence_id, today)
        )

    @server.tool(auth=write, annotations=annotation)
    async def record_stryd_handoff(
        occurrence_id: UUID,
        request_id: UUID,
        stryd_id: Annotated[str, Field(min_length=1, max_length=256, pattern=r"\S")],
        from_plan: bool,
    ) -> None:
        """Record the standalone workout ID after readback and keep Garmin scheduled."""
        if from_plan:
            raise ToolError("plan_workout_protected")
        await anyio.to_thread.run_sync(
            handoffs.calendar.state.record_handoff, occurrence_id, request_id, stryd_id
        )

        recovery.wake.set()

    @server.tool(auth=write)
    async def reconcile_workout_handoff(occurrence_id: UUID) -> HandoffStatus:
        """Recheck Garmin and finish a verified handoff in the synthetic profile."""
        return await recovery.reconcile(occurrence_id)

    @server.tool(auth=write, annotations=annotation)
    async def resolve_workout_handoff(
        occurrence_id: UUID,
        outcome: TerminalOutcome,
        owner_confirmed: bool,
        activity_id: PositiveInt | None = None,
    ) -> HandoffStatus:
        """Record the owner's confirmed workout outcome in the journal.

        Ask the athlete before calling. This only changes the journal. Supply an
        activity ID only when the owner identifies it as the completed workout.
        """
        if not owner_confirmed:
            raise ToolError("owner_confirmation_required")
        today = datetime.now(timezone).date()
        state = handoffs.calendar.state
        await anyio.to_thread.run_sync(
            state.resolve_handoff, occurrence_id, outcome, today, activity_id
        )
        return await anyio.to_thread.run_sync(state.handoff_status, occurrence_id)
