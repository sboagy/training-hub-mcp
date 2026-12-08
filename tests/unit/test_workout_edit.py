import json
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from fastmcp.exceptions import ToolError

from training_hub_mcp.adapters.calendar import CalendarEditor, RunSpec, ScheduleID
from training_hub_mcp.adapters.synthetic import SyntheticGarmin
from training_hub_mcp.adapters.workout_edit import ScheduledRunEditor, TimedRun
from training_hub_mcp.state import CalendarState

TUESDAY = date(2000, 1, 4)
FRIDAY = date(2000, 1, 7)
EASY = RunSpec(name="Easy 30", duration_seconds=1800)
LONGER = RunSpec(name="Easy 40", duration_seconds=2400)


def shared_run(
    editor: CalendarEditor, provider: SyntheticGarmin
) -> tuple[int, int, int]:
    tuesday = editor.schedule(provider, uuid4(), TUESDAY, EASY)
    assert tuesday.workout_id is not None
    friday = editor.schedule(provider, uuid4(), FRIDAY, tuesday.workout_id)
    assert friday.schedule_id is not None
    assert tuesday.schedule_id is not None
    return tuesday.workout_id, tuesday.schedule_id, friday.schedule_id


def test_edit_one_date_preserves_sibling_and_template(tmp_path: Path) -> None:
    provider = SyntheticGarmin()
    calendar = CalendarEditor(CalendarState(tmp_path / "calendar.sqlite"))
    editor = ScheduledRunEditor(calendar)
    wid, tue, fri = shared_run(calendar, provider)
    initial = calendar.due_runs(provider, TUESDAY)
    doc = provider.get_workout_by_id(wid)
    doc["description"] = "Synthetic workout notes"
    original = TimedRun.model_validate(doc)
    original.workoutSegments[0].workoutSteps[0] = original.step.model_copy(
        update={
            "targetType": {"workoutTargetTypeKey": "speed.zone"},
            "targetValueOne": 2.5,
            "targetValueTwo": 3.5,
        }
    )
    doc = json.loads(original.model_dump_json(exclude_unset=True))
    provider.update_workout(wid, json.dumps(doc))
    request = uuid4()
    with pytest.raises(ToolError, match="preview_and_confirm_copy_first"):
        editor.apply(provider, request, tue, TUESDAY, LONGER, "confirmed_date_copy")
    offer = editor.apply(provider, request, tue, TUESDAY, LONGER, "preview")
    assert offer.other_tracked_dates == [FRIDAY]
    assert offer.outcome == "confirmation_required"
    assert calendar.entry(provider, tue).workout_id == wid
    assert provider.get_workout_by_id(wid) == doc
    result = editor.apply(
        provider, request, tue, TUESDAY, LONGER, "confirmed_date_copy"
    )
    assert result.workout_id != wid
    assert result.schedule_id != tue
    assert calendar.entry(provider, result.schedule_id).workout_id == result.workout_id
    assert calendar.entry(provider, fri).workout_id == wid
    assert provider.get_workout_by_id(wid) == doc
    assert (
        provider.get_workout_by_id(result.workout_id)["description"]
        == doc["description"]
    )
    replacement = TimedRun.read(provider, result.workout_id)
    assert replacement.matches(LONGER)
    assert replacement.step.model_dump(exclude={"endConditionValue"}) == (
        original.step.model_dump(exclude={"endConditionValue"})
    )
    assert (
        editor.apply(provider, request, tue, TUESDAY, LONGER, "confirmed_date_copy")
        == result
    )
    with pytest.raises(ToolError, match="request_id_conflict"):
        editor.apply(provider, request, tue, TUESDAY, EASY, "confirmed_date_copy")
    # The replacement inherits the tracked occurrence and remains independently movable.
    calendar.change(provider, result.schedule_id, FRIDAY)
    assert calendar.entry(provider, result.schedule_id).day == FRIDAY
    reopened = CalendarEditor(CalendarState(calendar.state.path))
    due = {
        run.occurrence_id: run.workout for run in reopened.due_runs(provider, FRIDAY)
    }
    assert due[initial[0].occurrence_id].schedule_id == result.schedule_id
    assert due[initial[1].occurrence_id].schedule_id == fri


def test_untracked_garmin_date_is_preserved(tmp_path: Path) -> None:
    calendar = CalendarEditor(CalendarState(tmp_path / "calendar.sqlite"))
    editor = ScheduledRunEditor(calendar)
    provider = SyntheticGarmin()
    entry = calendar.schedule(provider, uuid4(), TUESDAY, EASY)
    assert entry.workout_id is not None
    assert entry.schedule_id is not None
    external = ScheduleID.model_validate(
        provider.schedule_workout(entry.workout_id, FRIDAY.isoformat())
    )
    request = uuid4()
    offer = editor.apply(
        provider, request, entry.schedule_id, TUESDAY, LONGER, "preview"
    )
    assert offer.outcome == "confirmation_required"
    assert offer.other_tracked_dates == []
    result = editor.apply(
        provider, request, entry.schedule_id, TUESDAY, LONGER, "confirmed_date_copy"
    )
    assert result.workout_id != entry.workout_id
    assert calendar.entry(provider, external.id).workout_id == entry.workout_id
    assert TimedRun.read(provider, entry.workout_id).matches(EASY)


def test_explicit_saved_template_update_keeps_both_schedules(tmp_path: Path) -> None:
    calendar = CalendarEditor(CalendarState(tmp_path / "calendar.sqlite"))
    editor = ScheduledRunEditor(calendar)
    provider = SyntheticGarmin()
    wid, tue, fri = shared_run(calendar, provider)
    result = editor.apply(provider, uuid4(), tue, TUESDAY, LONGER, "saved_template")
    assert result.workout_id == wid
    assert result.schedule_id == tue
    for sid in (tue, fri):
        entry = calendar.entry(provider, sid)
        assert entry.workout_id == wid
        assert entry.workout_name == LONGER.name
    assert TimedRun.read(provider, wid).matches(LONGER)


def test_lost_unschedule_response_resumes_without_a_second_copy(tmp_path: Path) -> None:
    class LostResponse(SyntheticGarmin):
        removals = 0

        def unschedule_workout(self, schedule_id: int) -> None:
            self.removals += 1
            super().unschedule_workout(schedule_id)
            raise TimeoutError

    path = tmp_path / "calendar.sqlite"
    calendar = CalendarEditor(CalendarState(path))
    provider = LostResponse()
    wid, tue, fri = shared_run(calendar, provider)
    request = uuid4()
    editor = ScheduledRunEditor(calendar)
    editor.apply(provider, request, tue, TUESDAY, LONGER, "preview")
    with pytest.raises(TimeoutError):
        editor.apply(provider, request, tue, TUESDAY, LONGER, "confirmed_date_copy")
    reopened = ScheduledRunEditor(CalendarEditor(CalendarState(path)))
    result = reopened.apply(
        provider, request, tue, TUESDAY, LONGER, "confirmed_date_copy"
    )
    assert provider.removals == 1
    assert provider.get_scheduled_workouts_by_period(
        TUESDAY.isoformat(), FRIDAY.isoformat()
    ) == [
        provider.get_scheduled_workout_by_id(fri),
        provider.get_scheduled_workout_by_id(result.schedule_id),
    ]
    assert calendar.entry(provider, fri).workout_id == wid


def test_lost_copy_response_keeps_original_and_blocks_duplicate(tmp_path: Path) -> None:
    class LostCopy(SyntheticGarmin):
        copies = 0

        def copy_workout(self, workout_id: int, name: str) -> object:
            self.copies += 1
            super().copy_workout(workout_id, name)
            raise TimeoutError

    calendar = CalendarEditor(CalendarState(tmp_path / "calendar.sqlite"))
    editor = ScheduledRunEditor(calendar)
    provider = LostCopy()
    wid, tue, _ = shared_run(calendar, provider)
    request = uuid4()
    editor.apply(provider, request, tue, TUESDAY, LONGER, "preview")
    with pytest.raises(TimeoutError):
        editor.apply(provider, request, tue, TUESDAY, LONGER, "confirmed_date_copy")
    with pytest.raises(ToolError, match="calendar_outcome_unconfirmed"):
        editor.apply(provider, request, tue, TUESDAY, LONGER, "confirmed_date_copy")
    assert provider.copies == 1
    assert calendar.entry(provider, tue).workout_id == wid
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        calendar.change(provider, tue, None)


def test_refuse_reserved_sibling_and_complex_workout(tmp_path: Path) -> None:
    calendar = CalendarEditor(CalendarState(tmp_path / "calendar.sqlite"))
    editor = ScheduledRunEditor(calendar)
    provider = SyntheticGarmin()
    wid, tue, fri = shared_run(calendar, provider)
    calendar.state.reserve(fri, TUESDAY)
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        editor.apply(provider, uuid4(), tue, TUESDAY, LONGER, "saved_template")
    doc = provider.get_workout_by_id(wid)
    doc["workoutSegments"] = []
    provider.update_workout(wid, json.dumps(doc))
    with pytest.raises(ToolError, match="unsupported_workout_structure"):
        editor.apply(provider, uuid4(), tue, TUESDAY, LONGER, "confirmed_date_copy")
    assert provider.get_workout_by_id(wid) == doc
