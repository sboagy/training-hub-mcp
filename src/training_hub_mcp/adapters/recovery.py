"""Observe Garmin mirrors of outstanding handoffs independently of a coach session."""

import asyncio
import fcntl
import sqlite3
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from garminconnect.exceptions import GarminConnectNotFoundError

from training_hub_mcp.adapters.calendar import CalendarEditor
from training_hub_mcp.adapters.garmin import GarminAdapter, GarminClient
from training_hub_mcp.state import CalendarState, HandoffStatus, Mirror, MirrorStatus


class HandoffRecovery:
    def __init__(
        self,
        state: CalendarState,
        adapter: GarminAdapter,
        match: Callable[
            [GarminClient, HandoffStatus, str], tuple[MirrorStatus, Mirror | None]
        ],
        stale_after: timedelta,
        original_matches: Callable[[GarminClient, HandoffStatus, str], bool],
    ) -> None:
        self.state = state
        self.adapter = adapter
        self.match = match
        self.wake = asyncio.Event()
        self.stale_after = stale_after
        self.original_matches = original_matches

    def original_present(
        self, client: GarminClient, item: HandoffStatus, payload: str
    ) -> bool:
        try:
            entry = CalendarEditor.entry(client, item.original_schedule_id)
        except GarminConnectNotFoundError:
            return False
        if (
            entry.day != item.day
            or entry.workout_id != item.original_workout_id
            or entry.sport != "running"
            or not self.original_matches(client, item, payload)
        ):
            raise ToolError("calendar_conflict")
        return True

    def promote(
        self, client: GarminClient, item: HandoffStatus, payload: str, mirror: Mirror
    ) -> None:
        present = self.original_present(client, item, payload)
        if not present and item.stage != "removing_original":
            raise ToolError("calendar_conflict")
        self.state.claim_mirror(item, mirror)
        if self.match(client, item, payload) != ("matched", mirror):
            raise ToolError("calendar_conflict")
        if self.original_present(client, item, payload):
            client.unschedule_workout(item.original_schedule_id)
        if self.original_present(client, item, payload) or self.match(
            client, item, payload
        ) != ("matched", mirror):
            raise ToolError("calendar_conflict")
        self.state.finish_promotion(item, mirror)

    def inspect(self, occurrence: UUID, client: GarminClient) -> None:
        # Serialize destructive reconciliation across workers without holding a
        # database transaction over provider I/O. The OS releases this on exit.
        with self.state.path.with_suffix(".reconcile.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            item = self.state.handoff_status(occurrence)
            if item.stage not in (
                "promoting",
                "removing_original",
                "promoted_to_stryd",
            ):
                return
            record = self.state.handoff(occurrence)
            if record is None:
                raise ToolError("occurrence_unavailable")
            status, mirror = self.match(client, item, record.payload)
            if mirror is not None and item.stage != "promoted_to_stryd":
                self.promote(client, item, record.payload, mirror)
            else:
                if (
                    status in ("waiting", "ambiguous")
                    and datetime.now(UTC) - item.prepared_at >= self.stale_after
                ):
                    status = "stale" if status == "waiting" else "stale_ambiguous"
                self.state.observe_mirror(item, status, mirror)

    async def reconcile(self, occurrence: UUID) -> HandoffStatus:
        item = await anyio.to_thread.run_sync(self.state.handoff_status, occurrence)
        try:
            await self.adapter.call(partial(self.inspect, occurrence))
        except ToolError as exc:
            status: MirrorStatus = (
                "conflict"
                if str(exc) in ("calendar_conflict", "handoff_conflict")
                else "unavailable"
            )
            current = await anyio.to_thread.run_sync(
                self.state.handoff_status, occurrence
            )
            if current.stage in (item.stage, "removing_original"):
                await anyio.to_thread.run_sync(
                    self.state.observe_mirror, current, status, None
                )
        return await anyio.to_thread.run_sync(self.state.handoff_status, occurrence)

    async def scan(self) -> None:
        items = await anyio.to_thread.run_sync(self.state.open_handoffs)
        for item in items:
            await self.reconcile(item.occurrence_id)

    async def run(self, interval: float = 30) -> None:
        while True:
            self.wake.clear()
            try:
                await self.scan()
            except sqlite3.OperationalError:
                # Retry transient journal locks on the next tick.
                pass
            try:
                async with asyncio.timeout(interval):
                    await self.wake.wait()
            except TimeoutError:
                continue

    @asynccontextmanager
    async def lifespan(self, _server: FastMCP) -> AsyncGenerator[None]:
        async with anyio.create_task_group() as group:
            group.start_soon(self.run)
            try:
                yield
            finally:
                group.cancel_scope.cancel()
