import asyncio
import json
from datetime import date, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastmcp.exceptions import ToolError
from garminconnect.exceptions import GarminConnectNotFoundError

from training_hub_mcp.adapters.calendar import (
    CalendarEditor,
    RunSpec,
    ScheduleID,
    Uploaded,
)
from training_hub_mcp.adapters.garmin import GarminAdapter
from training_hub_mcp.adapters.handoff import HandoffEditor
from training_hub_mcp.adapters.recovery import HandoffRecovery
from training_hub_mcp.adapters.synthetic import (
    SyntheticGarmin,
    fixture_create_arguments,
    fixture_match_mirror,
    fixture_original_matches,
)
from training_hub_mcp.adapters.workout_edit import ScheduledRunEditor
from training_hub_mcp.state import CalendarState, TerminalOutcome

DAY = date(2000, 1, 2)


def add_mirror(
    provider: SyntheticGarmin,
    source: str,
    token: UUID,
    *,
    changed_steps: bool = False,
    from_plan: bool = False,
) -> int:
    wid = provider.copy_workout(4, "Example workout")
    workout_id = Uploaded.model_validate(wid).id
    doc = provider.get_workout_by_id(workout_id)
    doc.update(
        fixtureSource=source,
        fixtureRequestId=str(token),
        fixtureFromPlan=from_plan,
        fixtureDestinationId=str(token),
    )
    if changed_steps:
        doc["workoutSegments"] = []
    provider.update_workout(workout_id, json.dumps(doc))
    return ScheduleID.model_validate(
        provider.schedule_workout(workout_id, DAY.isoformat())
    ).id


@pytest.mark.asyncio
async def test_restart_finds_delayed_mirror_without_coach(tmp_path: Path) -> None:
    path = tmp_path / "calendar.sqlite"
    editor = CalendarEditor(CalendarState(path))
    provider = SyntheticGarmin()
    occurrence = uuid4()
    entry = editor.schedule(provider, occurrence, DAY, 4)
    prepared = HandoffEditor(editor, fixture_create_arguments).prepare(
        provider, occurrence, DAY
    )
    state = CalendarState(path)
    waiting = asyncio.Event()
    matched = asyncio.Event()

    class ObservedRecovery(HandoffRecovery):
        async def scan(self) -> None:
            await super().scan()
            if state.open_handoffs()[0].mirror_status == "waiting":
                waiting.set()
            if state.open_handoffs()[0].mirror_status == "matched":
                matched.set()

    worker = ObservedRecovery(
        state,
        GarminAdapter(lambda: provider),
        fixture_match_mirror,
        timedelta(hours=1),
        fixture_original_matches,
    )
    await worker.scan()
    (initial,) = state.open_handoffs()
    assert initial.mirror_status == "waiting"
    assert initial.reported_stryd_id is None
    add_mirror(provider, "other", prepared.request_id)
    add_mirror(provider, "stryd", uuid4())
    waiting.clear()
    task = asyncio.create_task(worker.run(0.01))
    try:
        async with asyncio.timeout(3):
            await waiting.wait()
            mirror = add_mirror(provider, "stryd", prepared.request_id)
            await matched.wait()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    (observed,) = CalendarState(path).open_handoffs()
    assert observed.mirror_schedule_id == mirror
    assert observed.checked_at is not None
    add_mirror(provider, "stryd", prepared.request_id)
    await worker.scan()
    (ambiguous,) = state.open_handoffs()
    assert ambiguous.mirror_status == "ambiguous"
    assert ambiguous.mirror_schedule_id is None
    assert entry.schedule_id is not None
    with pytest.raises(GarminConnectNotFoundError):
        editor.entry(provider, entry.schedule_id)
    assert observed.stage == "promoted_to_stryd"


@pytest.mark.asyncio
async def test_v4_journal_resumes_and_reports_conflict(tmp_path: Path) -> None:
    path = tmp_path / "calendar.sqlite"
    state = CalendarState(path)
    editor = CalendarEditor(state)
    provider = SyntheticGarmin()
    occurrence = uuid4()
    editor.schedule(provider, occurrence, DAY, 4)
    saved = HandoffEditor(editor, fixture_create_arguments).prepare(
        provider, occurrence, DAY
    )
    with state.transaction() as db:
        db.execute("DROP TABLE mirror_observation")
        db.execute("PRAGMA user_version=4")
    migrated = CalendarState(path)
    worker = HandoffRecovery(
        migrated,
        GarminAdapter(lambda: provider),
        fixture_match_mirror,
        timedelta(0),
        fixture_original_matches,
    )
    await worker.scan()
    (stale,) = migrated.open_handoffs()
    assert stale.mirror_status == "stale"
    assert stale.request_id == saved.request_id
    add_mirror(provider, "stryd", saved.request_id, changed_steps=True)
    await worker.scan()
    (conflict,) = migrated.open_handoffs()
    assert conflict.mirror_status == "conflict"
    assert conflict.mirror_schedule_id is None


@pytest.mark.asyncio
async def test_reopen_after_unschedule_timeout_and_follow_moved_mirror(
    tmp_path: Path,
) -> None:
    class LostReply(SyntheticGarmin):
        removals = 0

        def unschedule_workout(self, schedule_id: int) -> None:
            self.removals += 1
            super().unschedule_workout(schedule_id)
            raise TimeoutError

    provider = LostReply()
    path = tmp_path / "state.sqlite"
    state = CalendarState(path)
    editor = CalendarEditor(state)
    occurrence = uuid4()
    entry = editor.schedule(provider, occurrence, DAY, 4)
    saved = HandoffEditor(editor, fixture_create_arguments).prepare(
        provider, occurrence, DAY
    )
    mirror_id = add_mirror(provider, "stryd", saved.request_id)

    def new_worker() -> HandoffRecovery:
        return HandoffRecovery(
            CalendarState(path),
            GarminAdapter(lambda: provider),
            fixture_match_mirror,
            timedelta(hours=1),
            fixture_original_matches,
        )

    interrupted = await new_worker().reconcile(occurrence)
    assert interrupted.stage == "removing_original"
    completed = await new_worker().reconcile(occurrence)
    assert completed.stage == "promoted_to_stryd"
    assert completed.original_schedule_id == entry.schedule_id
    assert completed.linked_schedule_id == mirror_id
    assert completed.reported_stryd_id == str(saved.request_id)
    assert provider.removals == 1
    tomorrow = DAY + timedelta(days=1)
    provider.reschedule_workout(mirror_id, tomorrow.isoformat())
    moved = await new_worker().reconcile(occurrence)
    assert moved.mirror_day == tomorrow
    assert moved.day == DAY
    assert editor.due_runs(provider, DAY) == []
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        editor.change(provider, mirror_id, None)
    state.resolve_handoff(occurrence, "completed", tomorrow, 42)
    state.resolve_handoff(occurrence, "completed", tomorrow, 42)
    final = state.handoff_status(occurrence)
    assert final.activity_id == 42
    assert final.stage == "completed"
    assert state.open_handoffs() == []
    assert provider.removals == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    ["ambiguous", "plan", "report_conflict", "changed_original", "unavailable_write"],
)
async def test_original_survives_unverified_or_failed_promotion(
    tmp_path: Path, scenario: str
) -> None:
    class Provider(SyntheticGarmin):
        def unschedule_workout(self, schedule_id: int) -> None:
            if scenario == "unavailable_write":
                raise PermissionError
            super().unschedule_workout(schedule_id)

    state = CalendarState(tmp_path / "state.sqlite")
    editor = CalendarEditor(state)
    provider = Provider()
    occurrence = uuid4()
    entry = editor.schedule(provider, occurrence, DAY, 4)
    saved = HandoffEditor(editor, fixture_create_arguments).prepare(
        provider, occurrence, DAY
    )
    add_mirror(provider, "stryd", saved.request_id, from_plan=scenario == "plan")
    if scenario == "ambiguous":
        add_mirror(provider, "stryd", saved.request_id)
    elif scenario == "report_conflict":
        state.record_handoff(occurrence, saved.request_id, "different")
    elif scenario == "changed_original":
        doc = provider.get_workout_by_id(4)
        doc["workoutSegments"] = []
        provider.update_workout(4, json.dumps(doc))
    worker = HandoffRecovery(
        state,
        GarminAdapter(lambda: provider),
        fixture_match_mirror,
        timedelta(hours=1),
        fixture_original_matches,
    )
    await worker.scan()
    status = state.handoff_status(occurrence)
    assert status.mirror_status in ("ambiguous", "conflict", "unavailable")
    assert entry.schedule_id is not None
    assert editor.entry(provider, entry.schedule_id) == entry


@pytest.mark.parametrize("outcome", ["cancelled", "missed"])
def test_owner_closes_pending_handoff(tmp_path: Path, outcome: TerminalOutcome) -> None:
    state = CalendarState(tmp_path / "state.sqlite")
    editor = CalendarEditor(state)
    provider = SyntheticGarmin()
    occurrence = uuid4()
    editor.schedule(provider, occurrence, DAY, 4)
    prepared = HandoffEditor(editor, fixture_create_arguments)
    prepared.prepare(provider, occurrence, DAY)
    if outcome == "missed":
        with pytest.raises(ToolError, match="workout_not_past"):
            state.resolve_handoff(occurrence, outcome, DAY, None)
    state.resolve_handoff(occurrence, outcome, DAY + timedelta(days=1), None)
    assert state.handoff_status(occurrence).stage == outcome
    with pytest.raises(ToolError, match="handoff_closed"):
        prepared.prepare(provider, occurrence, DAY)


@pytest.mark.asyncio
async def test_racing_scans_and_calendar_mutations(tmp_path: Path) -> None:
    from threading import Event

    class PausedGarmin(SyntheticGarmin):
        removing = Event()
        release = Event()
        calls = 0

        def unschedule_workout(self, schedule_id: int) -> None:
            self.calls += 1
            self.removing.set()
            if not self.release.wait(5):
                raise TimeoutError
            super().unschedule_workout(schedule_id)

    client = PausedGarmin()
    state = CalendarState(tmp_path / "state.sqlite")
    editor = CalendarEditor(state)
    occurrence = uuid4()
    entry = editor.schedule(client, occurrence, DAY, 4)
    saved = HandoffEditor(editor, fixture_create_arguments).prepare(
        client, occurrence, DAY
    )
    sid = add_mirror(client, "stryd", saved.request_id)
    wid = editor.entry(client, sid).workout_id
    assert wid is not None
    sibling_day = DAY + timedelta(days=1)
    sibling = editor.schedule(client, uuid4(), sibling_day, wid)
    assert sibling.schedule_id is not None
    assert entry.schedule_id is not None
    workers = [
        HandoffRecovery(
            state,
            GarminAdapter(lambda: client),
            fixture_match_mirror,
            timedelta(hours=1),
            fixture_original_matches,
        )
        for _ in range(2)
    ]
    scans = asyncio.gather(*(worker.scan() for worker in workers))
    try:
        assert await asyncio.to_thread(client.removing.wait, 3)
        with pytest.raises(ToolError, match="occurrence_unavailable"):
            editor.change(client, entry.schedule_id, None)
        with pytest.raises(ToolError, match="occurrence_unavailable"):
            editor.change(client, sid, DAY)
        edit = uuid4()
        spec = RunSpec(name="Revised", duration_seconds=350)
        edits = ScheduledRunEditor(editor)
        with pytest.raises(ToolError, match="occurrence_unavailable"):
            edits.apply(
                client, edit, sibling.schedule_id, sibling_day, spec, "saved_template"
            )
        with pytest.raises(ToolError, match="occurrence_unavailable"):
            state.resolve_handoff(occurrence, "cancelled", DAY, None)
    finally:
        client.release.set()
        await scans
    assert client.calls == 1
    assert state.handoff_status(occurrence).stage == "promoted_to_stryd"
    assert editor.entry(client, sibling.schedule_id) == sibling
