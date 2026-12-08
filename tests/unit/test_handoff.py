from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from fastmcp.exceptions import ToolError

from training_hub_mcp.adapters.calendar import CalendarEditor, RunSpec
from training_hub_mcp.adapters.handoff import HandoffEditor, PreparedHandoff
from training_hub_mcp.adapters.synthetic import (
    SyntheticGarmin,
    fixture_create_arguments,
)
from training_hub_mcp.adapters.workout_edit import ScheduledRunEditor
from training_hub_mcp.state import CalendarState

DAY = date(2000, 1, 2)
NEXT = date(2000, 1, 3)
RUN = RunSpec(name="Fixture", duration_seconds=300)


def test_lost_create_response_reopens_with_one_destination_workout(
    tmp_path: Path,
) -> None:
    path = tmp_path / "calendar.sqlite"
    editor = CalendarEditor(CalendarState(path))
    client = SyntheticGarmin()
    occurrence = uuid4()
    entry = editor.schedule(client, occurrence, DAY, RUN)
    assert entry.schedule_id is not None
    first = HandoffEditor(editor, fixture_create_arguments).prepare(
        client, occurrence, DAY
    )
    assert first.reported_stryd_id is None
    assert first.create_arguments["request_id"] == str(first.request_id)
    destination: dict[str, str] = {}

    def create(prepared: PreparedHandoff) -> str:
        return destination.setdefault(
            str(prepared.create_arguments["request_id"]), "fixture-workout"
        )

    create(first)  # Destination accepted the request. Its reply was lost.
    reopened = CalendarEditor(CalendarState(path))
    handoffs = HandoffEditor(reopened, fixture_create_arguments)
    retry = handoffs.prepare(client, occurrence, NEXT)
    assert retry == first
    wid = create(retry)
    assert len(destination) == 1
    reopened.state.record_handoff(occurrence, first.request_id, wid)
    reopened.state.record_handoff(occurrence, first.request_id, wid)
    assert handoffs.prepare(client, occurrence, NEXT).reported_stryd_id == wid
    assert reopened.due_runs(client, DAY) == []
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        reopened.change(client, entry.schedule_id, None)
    assert reopened.entry(client, entry.schedule_id) == entry


def test_concurrent_prepare_and_conflicting_reports(tmp_path: Path) -> None:
    path = tmp_path / "calendar.sqlite"
    client = SyntheticGarmin()
    editor = CalendarEditor(CalendarState(path))
    occurrence = uuid4()
    editor.schedule(client, occurrence, DAY, RUN)
    barrier = Barrier(2, timeout=5)

    def prepare() -> PreparedHandoff:
        worker = HandoffEditor(
            CalendarEditor(CalendarState(path)), fixture_create_arguments
        )
        barrier.wait()
        return worker.prepare(client, occurrence, DAY)

    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = [pool.submit(prepare) for _ in range(2)]
        saved = one.result()
        assert two.result() == saved
    wrong_request = uuid4()
    with pytest.raises(ToolError, match="handoff_conflict"):
        editor.state.record_handoff(occurrence, wrong_request, "fixture")
    editor.state.record_handoff(occurrence, saved.request_id, "fixture")
    with pytest.raises(ToolError, match="handoff_conflict"):
        editor.state.record_handoff(occurrence, saved.request_id, "different")
    other = uuid4()
    editor.schedule(client, other, DAY, RUN)
    second = HandoffEditor(editor, fixture_create_arguments).prepare(client, other, DAY)
    with pytest.raises(ToolError, match="handoff_conflict"):
        editor.state.record_handoff(other, second.request_id, "fixture")


def test_template_edit_invalidates_sibling_and_reservation_blocks_global_edit(
    tmp_path: Path,
) -> None:
    editor = CalendarEditor(CalendarState(tmp_path / "calendar.sqlite"))
    client = SyntheticGarmin()
    occurrence = uuid4()
    editor.schedule(client, occurrence, DAY, 4)
    sibling = editor.schedule(client, uuid4(), NEXT, 4)
    assert sibling.schedule_id is not None
    source = editor.state.handoff_source(occurrence)
    edits = ScheduledRunEditor(editor)
    edits.apply(client, uuid4(), sibling.schedule_id, NEXT, RUN, "saved_template")
    request = uuid4()
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        editor.state.prepare_handoff(occurrence, source, "{}", request)
    HandoffEditor(editor, fixture_create_arguments).prepare(client, occurrence, DAY)
    edit_id = uuid4()
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        edits.apply(client, edit_id, sibling.schedule_id, NEXT, RUN, "saved_template")
