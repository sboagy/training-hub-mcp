"""Reserve calendar mutations before provider I/O and retain uncertain outcomes."""

import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from uuid import UUID

from fastmcp.exceptions import ToolError


@dataclass(frozen=True)
class Reservation:
    workout_id: int
    day: date
    fresh: bool
    version: int


@dataclass(frozen=True)
class CreatedSchedule:
    workout_id: int
    schedule_id: int
    verifying: bool


@dataclass(frozen=True)
class WorkoutEdit:
    stage: str
    original_workout: int
    workout_id: int
    schedule_id: int


class CalendarState:
    def __init__(self, path: Path) -> None:
        self.path = path
        with self.transaction() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.execute(
                    """CREATE TABLE IF NOT EXISTS occurrence (
                        request_id TEXT PRIMARY KEY, intent TEXT NOT NULL,
                        workout_id INTEGER, schedule_id INTEGER UNIQUE,
                        day TEXT NOT NULL, status TEXT NOT NULL, target_day TEXT
                    )"""
                )
            if version in (0, 1):
                db.execute(
                    "ALTER TABLE occurrence ADD COLUMN version "
                    "INTEGER NOT NULL DEFAULT 0"
                )
            if version in (0, 1, 2):
                db.execute(
                    """CREATE TABLE workout_edit (
                        request_id TEXT PRIMARY KEY, intent TEXT NOT NULL,
                        original_schedule INTEGER NOT NULL,
                        original_workout INTEGER NOT NULL,
                        version INTEGER NOT NULL, stage TEXT NOT NULL,
                        workout_id INTEGER NOT NULL, schedule_id INTEGER NOT NULL
                    )"""
                )
                db.execute("""CREATE TABLE workout_edit_offer (
                    request_id TEXT PRIMARY KEY, intent TEXT NOT NULL,
                    workout_id INTEGER NOT NULL, version INTEGER NOT NULL)""")
                db.execute("PRAGMA user_version=3")
            elif version != 3:
                raise ValueError("Unsupported calendar state version")

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def pending_occurrences(
        self, start: date, end: date
    ) -> dict[tuple[int, int, date], UUID]:
        with self.transaction() as db:
            rows = db.execute(
                """SELECT schedule_id, workout_id, day, request_id FROM occurrence
                   WHERE status='pending_garmin' AND day BETWEEN ? AND ?""",
                (start.isoformat(), end.isoformat()),
            )
            return {
                (
                    row["schedule_id"],
                    row["workout_id"],
                    date.fromisoformat(row["day"]),
                ): UUID(row["request_id"])
                for row in rows
            }

    def begin_create(
        self, request: UUID, intent: str, day: date
    ) -> CreatedSchedule | None:
        with self.transaction() as db:
            inserted = db.execute(
                """INSERT INTO occurrence(request_id, intent, day, status)
                   VALUES (?, ?, ?, 'creating') ON CONFLICT(request_id) DO NOTHING""",
                (str(request), intent, day.isoformat()),
            ).rowcount
            if inserted:
                return None
            row = db.execute(
                "SELECT * FROM occurrence WHERE request_id=?", (str(request),)
            ).fetchone()
            if row["intent"] != intent:
                raise ToolError("request_id_conflict")
            if row["status"] not in ("verifying", "pending_garmin"):
                raise ToolError("occurrence_unavailable")
            return CreatedSchedule(
                int(row["workout_id"]),
                int(row["schedule_id"]),
                row["status"] == "verifying",
            )

    def uploaded(self, request: UUID, workout_id: int) -> None:
        with self.transaction() as db:
            db.execute(
                "UPDATE occurrence SET workout_id=? WHERE request_id=?",
                (workout_id, str(request)),
            )

    def scheduled(self, request: UUID, schedule_id: int) -> None:
        with self.transaction() as db:
            db.execute(
                """UPDATE occurrence SET schedule_id=?, status='verifying'
                   WHERE request_id=? AND status='creating'""",
                (schedule_id, str(request)),
            )

    def verified(self, request: UUID) -> None:
        with self.transaction() as db:
            db.execute(
                """UPDATE occurrence SET status='pending_garmin'
                   WHERE request_id=? AND status='verifying'""",
                (str(request),),
            )

    def reserve(self, schedule_id: int, target: date | None) -> Reservation:
        operation = "moving" if target else "removing"
        target_day = target.isoformat() if target else None
        with self.transaction() as db:
            changed = db.execute(
                """UPDATE occurrence SET status=?, target_day=?, version=version+1
                   WHERE schedule_id=? AND status='pending_garmin'""",
                (operation, target_day, schedule_id),
            ).rowcount
            row = db.execute(
                """SELECT workout_id, day, version FROM occurrence WHERE schedule_id=?
                   AND status=? AND target_day IS ?""",
                (schedule_id, operation, target_day),
            ).fetchone()
            if row is None:
                raise ToolError("occurrence_unavailable")
            return Reservation(
                int(row["workout_id"]),
                date.fromisoformat(row["day"]),
                bool(changed),
                int(row["version"]),
            )

    def finish(self, schedule_id: int, target: date | None, version: int) -> None:
        with self.transaction() as db:
            changed = db.execute(
                """UPDATE occurrence SET status=?, day=coalesce(target_day,day),
                   target_day=NULL WHERE schedule_id=? AND status=?
                   AND target_day IS ? AND version=?""",
                (
                    "pending_garmin" if target else "cancelled",
                    schedule_id,
                    "moving" if target else "removing",
                    target.isoformat() if target else None,
                    version,
                ),
            ).rowcount
            if changed != 1:
                raise ToolError("occurrence_unavailable")

    def edit_source(self, schedule_id: int, day: date) -> tuple[int, int, list[date]]:
        with self.transaction() as db:
            row = db.execute(
                """SELECT workout_id, version FROM occurrence
                   WHERE schedule_id=? AND day=? AND status='pending_garmin'""",
                (schedule_id, day.isoformat()),
            ).fetchone()
            if row is None:
                raise ToolError("occurrence_unavailable")
            workout_id = int(row["workout_id"])
            siblings = db.execute(
                """SELECT day FROM occurrence WHERE workout_id=? AND schedule_id!=?
                   AND status='pending_garmin' ORDER BY day, schedule_id""",
                (workout_id, schedule_id),
            )
            return (
                workout_id,
                int(row["version"]),
                [date.fromisoformat(sibling["day"]) for sibling in siblings],
            )

    def offer_copy(
        self, request: UUID, intent: str, workout_id: int, version: int
    ) -> None:
        with self.transaction() as db:
            db.execute(
                """INSERT INTO workout_edit_offer VALUES (?, ?, ?, ?)
                   ON CONFLICT(request_id) DO NOTHING""",
                (str(request), intent, workout_id, version),
            )
            offer = db.execute(
                """SELECT 1 FROM workout_edit_offer
                   WHERE request_id=? AND intent=? AND workout_id=? AND version=?""",
                (str(request), intent, workout_id, version),
            ).fetchone()
            if offer is None:
                raise ToolError("request_id_conflict")

    def edit(self, request: UUID, intent: str) -> WorkoutEdit | None:
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM workout_edit WHERE request_id=?", (str(request),)
            ).fetchone()
            if row is None:
                return None
            if row["intent"] != intent:
                raise ToolError("request_id_conflict")
            return WorkoutEdit(
                row["stage"],
                row["original_workout"],
                row["workout_id"],
                row["schedule_id"],
            )

    def begin_edit(
        self,
        request: UUID,
        intent: str,
        schedule_id: int,
        workout_id: int,
        day: date,
        *,
        copy: bool,
    ) -> None:
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if copy:
                offer = db.execute(
                    """SELECT 1 FROM workout_edit_offer o JOIN occurrence c
                       ON c.version=o.version AND c.workout_id=o.workout_id
                       WHERE o.request_id=? AND o.intent=? AND c.schedule_id=?""",
                    (str(request), intent, schedule_id),
                ).fetchone()
                if offer is None:
                    raise ToolError("preview_and_confirm_copy_first")
            else:
                # An in-place update reaches every occurrence of the template.
                conflict = db.execute(
                    """SELECT 1 FROM occurrence WHERE workout_id=?
                       AND status NOT IN ('pending_garmin','cancelled')""",
                    (workout_id,),
                ).fetchone()
                if conflict:
                    raise ToolError("occurrence_unavailable")
            row = db.execute(
                """UPDATE occurrence SET status='editing', version=version+1
                   WHERE schedule_id=? AND workout_id=? AND day=?
                   AND status='pending_garmin' AND NOT EXISTS (
                   SELECT 1 FROM workout_edit WHERE original_workout=?
                   AND stage!='done') RETURNING version""",
                (schedule_id, workout_id, day.isoformat(), workout_id),
            ).fetchone()
            if row is None:
                raise ToolError("occurrence_unavailable")
            db.execute(
                """INSERT INTO workout_edit
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(request),
                    intent,
                    schedule_id,
                    workout_id,
                    row["version"],
                    "ready_to_copy" if copy else "ready_to_update",
                    workout_id,
                    schedule_id,
                ),
            )

    def advance_edit(
        self,
        request: UUID,
        stage: str,
        next_stage: str,
        *,
        workout_id: int | None = None,
        schedule_id: int | None = None,
    ) -> None:
        with self.transaction() as db:
            row = db.execute(
                """UPDATE workout_edit SET stage=?, workout_id=coalesce(?,workout_id),
                   schedule_id=coalesce(?,schedule_id) WHERE request_id=? AND stage=?
                   RETURNING *""",
                (next_stage, workout_id, schedule_id, str(request), stage),
            ).fetchone()
            if row is None:
                raise ToolError("occurrence_unavailable")
            if next_stage == "done":
                changed = db.execute(
                    """UPDATE occurrence SET status='pending_garmin',
                       workout_id=?, schedule_id=? WHERE schedule_id=? AND workout_id=?
                       AND status='editing' AND version=?""",
                    (
                        row["workout_id"],
                        row["schedule_id"],
                        row["original_schedule"],
                        row["original_workout"],
                        row["version"],
                    ),
                ).rowcount
                if changed != 1:
                    raise ToolError("occurrence_unavailable")
