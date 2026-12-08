from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from fastmcp.exceptions import ToolError

from training_hub_mcp.adapters.calendar import CalendarEditor, RunSpec
from training_hub_mcp.adapters.synthetic import SyntheticGarmin
from training_hub_mcp.state import CalendarState

MONDAY = date(2000, 1, 3)
TUESDAY = date(2000, 1, 4)
RUN = RunSpec(name="Fixture", duration_seconds=300)


def test_reopen_after_lost_move_and_removal_responses(tmp_path: Path) -> None:
    class LostResponses(SyntheticGarmin):
        moves = 0
        removals = 0

        def reschedule_workout(self, schedule_id: int, day: str) -> None:
            self.moves += 1
            super().reschedule_workout(schedule_id, day)
            raise TimeoutError

        def unschedule_workout(self, schedule_id: int) -> None:
            self.removals += 1
            super().unschedule_workout(schedule_id)
            raise TimeoutError

    path = tmp_path / "occurrences.sqlite"
    provider = LostResponses()
    editor = CalendarEditor(CalendarState(path))
    request = uuid4()
    entry = editor.schedule(provider, request, MONDAY, RUN)
    sid = entry.schedule_id
    assert sid is not None
    with pytest.raises(TimeoutError):
        editor.change(provider, sid, TUESDAY)
    resumed = CalendarEditor(CalendarState(path))
    resumed.change(provider, sid, TUESDAY)
    assert provider.moves == 1
    assert resumed.schedule(provider, request, MONDAY, RUN).day == TUESDAY
    with pytest.raises(TimeoutError):
        resumed.change(provider, sid, None)
    resumed.change(provider, sid, None)
    assert provider.removals == 1
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        resumed.schedule(provider, request, MONDAY, RUN)


def test_unknown_create_outcome_blocks_second_upload(tmp_path: Path) -> None:
    class LostSchedule(SyntheticGarmin):
        def schedule_workout(self, workout_id: int, day: str) -> object:
            super().schedule_workout(workout_id, day)
            raise TimeoutError

    editor = CalendarEditor(CalendarState(tmp_path / "occurrences.sqlite"))
    provider = LostSchedule()
    request = uuid4()
    with pytest.raises(TimeoutError):
        editor.schedule(provider, request, MONDAY, RUN)
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        editor.schedule(provider, request, MONDAY, RUN)
    with pytest.raises(ToolError, match="request_id_conflict"):
        editor.schedule(provider, request, TUESDAY, RUN)
    assert provider.get_scheduled_workouts_by_period(
        MONDAY.isoformat(), MONDAY.isoformat()
    ) == [provider.get_scheduled_workout_by_id(13)]


def test_schedule_response_saved_before_readback(tmp_path: Path) -> None:
    class LostRead(SyntheticGarmin):
        def schedule_workout(self, workout_id: int, day: str) -> object:
            result = super().schedule_workout(workout_id, day)
            self.fail_read = True
            return result

        fail_read = False

        def get_scheduled_workout_by_id(self, schedule_id: int) -> object:
            if self.fail_read:
                self.fail_read = False
                raise TimeoutError
            return super().get_scheduled_workout_by_id(schedule_id)

    editor = CalendarEditor(CalendarState(tmp_path / "occurrences.sqlite"))
    provider = LostRead()
    request = uuid4()
    with pytest.raises(TimeoutError):
        editor.schedule(provider, request, MONDAY, RUN)
    retried = editor.schedule(provider, request, MONDAY, RUN)
    assert retried.schedule_id == 13
    editor.change(provider, retried.schedule_id, TUESDAY)


def test_foreign_or_reserved_occurrence_is_protected(tmp_path: Path) -> None:
    editor = CalendarEditor(CalendarState(tmp_path / "occurrences.sqlite"))
    provider = SyntheticGarmin()
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        editor.change(provider, 12, None)
    entry = editor.schedule(provider, uuid4(), MONDAY, RUN)
    assert entry.schedule_id is not None
    editor.state.reserve(entry.schedule_id, TUESDAY)
    with pytest.raises(ToolError, match="occurrence_unavailable"):
        editor.change(provider, entry.schedule_id, None)
    with pytest.raises(ToolError, match="calendar_outcome_unconfirmed"):
        editor.change(provider, entry.schedule_id, TUESDAY)
    assert editor.entry(provider, entry.schedule_id).day == MONDAY
