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


@dataclass(frozen=True)
class CreatedSchedule:
    workout_id: int
    schedule_id: int
    verifying: bool


class CalendarState:
    def __init__(self, path: Path) -> None:
        self.path = path
        with self.transaction() as db:
            db.execute("PRAGMA journal_mode=WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise ValueError("Unsupported calendar state version")
            db.execute(
                """CREATE TABLE IF NOT EXISTS occurrence (
                    request_id TEXT PRIMARY KEY, intent TEXT NOT NULL,
                    workout_id INTEGER, schedule_id INTEGER UNIQUE, day TEXT NOT NULL,
                    status TEXT NOT NULL, target_day TEXT
                )"""
            )
            db.execute("PRAGMA user_version=1")

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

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
                """UPDATE occurrence SET status=?, target_day=?
                   WHERE schedule_id=? AND status='pending_garmin'""",
                (operation, target_day, schedule_id),
            ).rowcount
            row = db.execute(
                """SELECT workout_id, day FROM occurrence WHERE schedule_id=?
                   AND status=? AND target_day IS ?""",
                (schedule_id, operation, target_day),
            ).fetchone()
            if row is None:
                raise ToolError("occurrence_unavailable")
            return Reservation(
                int(row["workout_id"]), date.fromisoformat(row["day"]), bool(changed)
            )

    def finish(self, schedule_id: int, target: date | None) -> None:
        with self.transaction() as db:
            changed = db.execute(
                """UPDATE occurrence SET status=?, day=coalesce(target_day,day),
                   target_day=NULL WHERE schedule_id=? AND status=?
                   AND target_day IS ?""",
                (
                    "pending_garmin" if target else "cancelled",
                    schedule_id,
                    "moving" if target else "removing",
                    target.isoformat() if target else None,
                ),
            ).rowcount
            if changed != 1:
                raise ToolError("occurrence_unavailable")
