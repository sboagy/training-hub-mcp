"""Reserve calendar mutations before provider I/O and retain uncertain outcomes."""

import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastmcp.exceptions import ToolError
from pydantic import BaseModel

from training_hub_mcp.adapters.strength_workout import Prescription, PrescriptionVersion

_BEGIN_IMMEDIATE = "BEGIN IMMEDIATE"


@dataclass(frozen=True)
class Reservation:
    workout_id: int
    day: date
    fresh: bool
    version: int


@dataclass(frozen=True)
class PendingUploadCheck:
    workout_id: int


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


@dataclass(frozen=True)
class HandoffSource:
    schedule_id: int
    workout_id: int
    day: date
    version: int


@dataclass(frozen=True)
class Handoff:
    request_id: UUID
    payload: str
    stryd_id: str | None


MirrorStatus = Literal[
    "unchecked",
    "waiting",
    "stale",
    "stale_ambiguous",
    "matched",
    "ambiguous",
    "conflict",
    "unavailable",
]


TerminalOutcome = Literal["completed", "missed", "cancelled"]
HandoffStage = Literal[
    "promoting",
    "removing_original",
    "promoted_to_stryd",
    "completed",
    "missed",
    "cancelled",
]


@dataclass(frozen=True)
class Mirror:
    schedule_id: int
    workout_id: int
    destination_id: str
    day: date


class HandoffStatus(BaseModel):
    occurrence_id: UUID
    request_id: UUID
    day: date
    original_schedule_id: int
    original_workout_id: int
    reported_stryd_id: str | None
    prepared_at: datetime
    checked_at: datetime | None
    stage: HandoffStage
    linked_schedule_id: int | None
    linked_workout_id: int | None
    mirror_day: date | None
    activity_id: int | None
    mirror_status: MirrorStatus
    mirror_schedule_id: int | None


class CalendarState:
    def __init__(self, path: Path) -> None:
        self.path = path
        with self.transaction() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(_BEGIN_IMMEDIATE)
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
            if version in (0, 1, 2, 3):
                db.execute("""CREATE TABLE handoff (
                    occurrence_id TEXT PRIMARY KEY REFERENCES occurrence(request_id),
                    request_id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL,
                    stryd_id TEXT UNIQUE
                )""")
            if version in (0, 1, 2, 3, 4):
                db.execute("""CREATE TABLE mirror_observation (
                    occurrence_id TEXT PRIMARY KEY REFERENCES handoff(occurrence_id),
                    prepared_at INTEGER NOT NULL DEFAULT (unixepoch()),
                    checked_at INTEGER,
                    mirror_status TEXT NOT NULL DEFAULT 'unchecked',
                    mirror_schedule_id INTEGER
                )""")
                db.execute("""INSERT INTO mirror_observation(occurrence_id)
                              SELECT occurrence_id FROM handoff""")
            if version in (0, 1, 2, 3, 4, 5):
                db.execute(
                    "ALTER TABLE mirror_observation ADD linked_schedule_id INTEGER"
                )
                db.execute(
                    "ALTER TABLE mirror_observation ADD linked_workout_id INTEGER"
                )
                db.execute("ALTER TABLE mirror_observation ADD mirror_day TEXT")
                db.execute("ALTER TABLE mirror_observation ADD activity_id INTEGER")
                db.execute("""CREATE UNIQUE INDEX claimed_schedule
                              ON mirror_observation(linked_schedule_id)""")
                db.execute("PRAGMA user_version=6")
            elif version != 6:
                raise ValueError("Unsupported calendar state version")

            db.execute("""CREATE TABLE IF NOT EXISTS event_create (
                request_id TEXT PRIMARY KEY, intent TEXT NOT NULL, event_id INTEGER
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS strength_prescription_v1 (
                workout_id INTEGER NOT NULL, version INTEGER NOT NULL,
                request_id TEXT NOT NULL, operation TEXT NOT NULL,
                recorded_at INTEGER NOT NULL DEFAULT (unixepoch()),
                source_workout_id INTEGER, source_version INTEGER,
                verified INTEGER NOT NULL DEFAULT 0, payload TEXT NOT NULL,
                PRIMARY KEY(workout_id, version)
            )""")

    @staticmethod
    def _record_plan(
        db: sqlite3.Connection,
        request: UUID,
        wid: int,
        operation: str,
        payload: str | None,
        source: int | None = None,
    ) -> None:
        if payload is not None:
            db.execute(
                """INSERT INTO strength_prescription_v1
                (workout_id,version,request_id,operation,payload,source_workout_id,source_version)
                VALUES (?,(SELECT coalesce(max(version),0)+1
                           FROM strength_prescription_v1
                           WHERE workout_id=?),?,?,?,?,(SELECT max(version) FROM
                           strength_prescription_v1 WHERE workout_id=?))""",
                (wid, wid, str(request), operation, payload, source, source),
            )

    def pending_plan(self, request: UUID, wid: int) -> str | None:
        with self.transaction() as db:
            row = db.execute(
                """SELECT payload FROM strength_prescription_v1
                WHERE request_id=? AND workout_id=? AND verified=0""",
                (str(request), wid),
            ).fetchone()
            return str(row["payload"]) if row else None

    def confirm_upload(self, request: UUID, wid: int, *, schedule: bool) -> None:
        with self.transaction() as db:
            if schedule:
                # Only one verifier may proceed to the non-idempotent Garmin call.
                self._finish_upload_check(db, request, wid, "creating")
            db.execute(
                """UPDATE strength_prescription_v1 SET verified=1
                WHERE request_id=? AND workout_id=? AND operation='create'""",
                (str(request), wid),
            )

    @staticmethod
    def _finish_upload_check(
        db: sqlite3.Connection,
        request: UUID,
        wid: int,
        status: Literal["creating", "cancelled"],
    ) -> None:
        changed = db.execute(
            """UPDATE occurrence SET status=?
               WHERE request_id=? AND workout_id=? AND status='checking_upload'""",
            (status, str(request), wid),
        ).rowcount
        if changed != 1:
            raise ToolError("occurrence_unavailable")

    def reject_upload(self, request: UUID, wid: int) -> None:
        with self.transaction() as db:
            self._finish_upload_check(db, request, wid, "cancelled")

    def prescription(self, wid: int, version: int | None) -> PrescriptionVersion | None:
        with self.transaction() as db:
            row = db.execute(
                """SELECT *, (SELECT max(version)
                FROM strength_prescription_v1 WHERE workout_id=?) AS latest_version
                FROM strength_prescription_v1 WHERE workout_id=?
                AND version=coalesce(?,1)
                """,
                (wid, wid, version),
            ).fetchone()
            if row is None:
                return None
            return PrescriptionVersion.model_validate(
                {
                    **dict(row),
                    "prescription": Prescription.model_validate_json(row["payload"]),
                }
            )

    def reserve_event(self, request: UUID, intent: str) -> int | None:
        with self.transaction() as db:
            db.execute(_BEGIN_IMMEDIATE)
            row = db.execute(
                "SELECT intent, event_id FROM event_create WHERE request_id=?",
                (str(request),),
            ).fetchone()
            if row is None:
                db.execute(
                    "INSERT INTO event_create VALUES (?, ?, NULL)",
                    (str(request), intent),
                )
                return None
            if row["intent"] != intent:
                raise ToolError("request_id_conflict")
            if row["event_id"] is None:
                raise ToolError("event_create_outcome_unknown_check_calendar")
            return int(row["event_id"])

    def record_event(self, request: UUID, event_id: int) -> None:
        with self.transaction() as db:
            db.execute(
                "UPDATE event_create SET event_id=? WHERE request_id=?",
                (event_id, str(request)),
            )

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

    def handoff_source(self, occurrence: UUID) -> HandoffSource:
        with self.transaction() as db:
            row = db.execute(
                """SELECT schedule_id, workout_id, day, version FROM occurrence
                   WHERE request_id=? AND status='pending_garmin'""",
                (str(occurrence),),
            ).fetchone()
        if row is None:
            raise ToolError("occurrence_unavailable")
        return HandoffSource(
            row["schedule_id"],
            row["workout_id"],
            date.fromisoformat(row["day"]),
            row["version"],
        )

    @staticmethod
    def _handoff(db: sqlite3.Connection, occurrence: UUID) -> Handoff | None:
        row = db.execute(
            """SELECT h.request_id, h.payload, h.stryd_id, c.status FROM handoff h
               JOIN occurrence c ON c.request_id=h.occurrence_id
               WHERE h.occurrence_id=?""",
            (str(occurrence),),
        ).fetchone()
        if row is None:
            return None
        if row["status"] in ("cancelled", "missed", "completed"):
            raise ToolError("handoff_closed")
        return Handoff(UUID(row["request_id"]), row["payload"], row["stryd_id"])

    def handoff(self, occurrence: UUID) -> Handoff | None:
        with self.transaction() as db:
            return self._handoff(db, occurrence)

    def prepare_handoff(
        self, occurrence: UUID, source: HandoffSource, payload: str, request: UUID
    ) -> Handoff:
        # The converter has finished reading Garmin. Reserve that exact revision.
        with self.transaction() as db:
            db.execute(_BEGIN_IMMEDIATE)
            saved = self._handoff(db, occurrence)
            if saved is not None:
                return saved
            changed = db.execute(
                """UPDATE occurrence SET status='promoting', version=version+1
                   WHERE request_id=? AND status='pending_garmin' AND version=?
                   AND workout_id=? AND schedule_id=? AND day=?
                   AND NOT EXISTS (SELECT 1 FROM workout_edit
                       WHERE original_workout=? AND stage!='done')""",
                (
                    str(occurrence),
                    source.version,
                    source.workout_id,
                    source.schedule_id,
                    source.day.isoformat(),
                    source.workout_id,
                ),
            ).rowcount
            if changed != 1:
                raise ToolError("occurrence_unavailable")
            db.execute(
                "INSERT INTO handoff(occurrence_id, request_id, payload) VALUES(?,?,?)",
                (str(occurrence), str(request), payload),
            )
            db.execute(
                "INSERT INTO mirror_observation(occurrence_id) VALUES(?)",
                (str(occurrence),),
            )
            return Handoff(request, payload, None)

    _STATUS = """SELECT h.occurrence_id, h.request_id, c.day, c.status AS stage,
                c.schedule_id AS original_schedule_id,
                c.workout_id AS original_workout_id,
                h.stryd_id AS reported_stryd_id, m.prepared_at, m.checked_at,
                m.mirror_status, m.mirror_schedule_id, m.linked_schedule_id,
                m.linked_workout_id, m.mirror_day, m.activity_id
                FROM handoff h JOIN occurrence c ON c.request_id=h.occurrence_id
                JOIN mirror_observation m ON m.occurrence_id=h.occurrence_id """

    def open_handoffs(self) -> list[HandoffStatus]:
        with self.transaction() as db:
            rows = db.execute(
                self._STATUS
                + """WHERE c.status IN
                ('promoting','removing_original','promoted_to_stryd')
                ORDER BY c.day,h.occurrence_id"""
            )
            return [HandoffStatus.model_validate(dict(row)) for row in rows]

    def handoff_status(self, occurrence: UUID) -> HandoffStatus:
        with self.transaction() as db:
            row = db.execute(
                self._STATUS + "WHERE c.request_id=?", (str(occurrence),)
            ).fetchone()
        if row is None:
            raise ToolError("occurrence_unavailable")
        return HandoffStatus.model_validate(dict(row))

    def claim_mirror(self, item: HandoffStatus, mirror: Mirror) -> None:
        with self.transaction() as db:
            db.execute(_BEGIN_IMMEDIATE)
            values = (str(item.occurrence_id), mirror.schedule_id, mirror.workout_id)
            # A separately tracked Garmin occurrence cannot serve as the mirror.
            claimed = db.execute(
                """UPDATE mirror_observation SET linked_schedule_id=?,
                linked_workout_id=?, mirror_day=? WHERE occurrence_id=?
                AND (linked_schedule_id IS NULL OR
                     (linked_schedule_id=? AND linked_workout_id=?))
                AND NOT EXISTS (SELECT 1 FROM occurrence WHERE schedule_id=?)
                AND NOT EXISTS (SELECT 1 FROM mirror_observation
                                WHERE linked_schedule_id=? AND occurrence_id!=?)
                AND NOT EXISTS (SELECT 1 FROM workout_edit WHERE stage!='done'
                                AND original_workout=?)""",
                (
                    mirror.schedule_id,
                    mirror.workout_id,
                    mirror.day.isoformat(),
                    *values,
                    mirror.schedule_id,
                    mirror.schedule_id,
                    str(item.occurrence_id),
                    mirror.workout_id,
                ),
            )
            changed = db.execute(
                """UPDATE occurrence SET status='removing_original'
                WHERE request_id=? AND status IN ('promoting','removing_original')""",
                (str(item.occurrence_id),),
            )
            if claimed.rowcount != 1 or changed.rowcount != 1:
                raise ToolError("handoff_conflict")
            self._record_destination(
                db, item.occurrence_id, item.request_id, mirror.destination_id
            )

    def finish_promotion(self, item: HandoffStatus, mirror: Mirror) -> None:
        with self.transaction() as db:
            changed = db.execute(
                """UPDATE occurrence SET status='promoted_to_stryd',
                version=version+1 WHERE request_id=? AND status='removing_original'
                AND EXISTS (SELECT 1 FROM mirror_observation WHERE occurrence_id=?
                    AND linked_schedule_id=? AND linked_workout_id=?)""",
                (
                    str(item.occurrence_id),
                    str(item.occurrence_id),
                    mirror.schedule_id,
                    mirror.workout_id,
                ),
            )
            if changed.rowcount != 1:
                raise ToolError("handoff_conflict")
            db.execute(
                """UPDATE mirror_observation SET mirror_status='matched',
                mirror_schedule_id=?, checked_at=unixepoch() WHERE occurrence_id=?""",
                (mirror.schedule_id, str(item.occurrence_id)),
            )

    def resolve_handoff(
        self,
        occurrence: UUID,
        outcome: TerminalOutcome,
        today: date,
        activity_id: int | None,
    ) -> None:
        with self.transaction() as db:
            db.execute(_BEGIN_IMMEDIATE)
            row = db.execute(
                self._STATUS + "WHERE c.request_id=?", (str(occurrence),)
            ).fetchone()
            if row is None:
                raise ToolError("occurrence_unavailable")
            item = HandoffStatus.model_validate(dict(row))
            if item.stage == outcome and item.activity_id == activity_id:
                return
            if item.stage not in ("promoting", "promoted_to_stryd"):
                raise ToolError("occurrence_unavailable")
            if outcome == "missed" and (item.mirror_day or item.day) >= today:
                raise ToolError("workout_not_past")
            if activity_id is not None and outcome != "completed":
                raise ToolError("invalid_activity_link")
            db.execute(
                "UPDATE occurrence SET status=?, version=version+1 WHERE request_id=?",
                (outcome, str(occurrence)),
            )
            db.execute(
                "UPDATE mirror_observation SET activity_id=? WHERE occurrence_id=?",
                (activity_id, str(occurrence)),
            )

    def observe_mirror(
        self, item: HandoffStatus, status: MirrorStatus, mirror: Mirror | None
    ) -> None:
        with self.transaction() as db:
            db.execute(
                """UPDATE mirror_observation SET mirror_status=?,
                       mirror_schedule_id=?, checked_at=unixepoch(),
                       mirror_day=coalesce(?,mirror_day)
                       WHERE occurrence_id=? AND EXISTS (
                       SELECT 1 FROM handoff h JOIN occurrence c
                       ON c.request_id=h.occurrence_id
                       WHERE h.request_id=? AND h.stryd_id IS ?
                       AND c.status=?)""",
                (
                    status,
                    mirror.schedule_id if mirror else None,
                    mirror.day.isoformat() if mirror else None,
                    str(item.occurrence_id),
                    str(item.request_id),
                    item.reported_stryd_id,
                    item.stage,
                ),
            )

    def record_handoff(self, occurrence: UUID, request: UUID, stryd_id: str) -> None:
        with self.transaction() as db:
            self._record_destination(db, occurrence, request, stryd_id)

    @staticmethod
    def _record_destination(
        db: sqlite3.Connection, occurrence: UUID, request: UUID, stryd_id: str
    ) -> None:
        try:
            changed = db.execute(
                """UPDATE handoff SET stryd_id=? WHERE occurrence_id=? AND request_id=?
                   AND (stryd_id=? OR (stryd_id IS NULL AND EXISTS
                     (SELECT 1 FROM occurrence WHERE request_id=?
                      AND status IN ('promoting','removing_original'))))""",
                (stryd_id, str(occurrence), str(request), stryd_id, str(occurrence)),
            ).rowcount
        except sqlite3.IntegrityError:
            raise ToolError("handoff_conflict") from None
        if changed != 1:
            raise ToolError("handoff_conflict")

    def begin_template(self, request: UUID, intent: str) -> int | None:
        # This independent, additive journal is also compatible with older services.
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS template_create_v1 (
                request_id TEXT PRIMARY KEY, intent TEXT NOT NULL, workout_id INTEGER
            )""")
            inserted = db.execute(
                """INSERT INTO template_create_v1(request_id, intent) VALUES (?, ?)
                   ON CONFLICT(request_id) DO NOTHING""",
                (str(request), intent),
            ).rowcount
            if inserted:
                return None
            row = db.execute(
                "SELECT intent, workout_id FROM template_create_v1 WHERE request_id=?",
                (str(request),),
            ).fetchone()
            if row["intent"] != intent:
                raise ToolError("request_id_conflict")
            if row["workout_id"] is None:
                raise ToolError("calendar_outcome_unconfirmed")
            return int(row["workout_id"])

    def finish_template(
        self, request: UUID, workout_id: int, plan: str | None = None
    ) -> None:
        with self.transaction() as db:
            db.execute(
                "UPDATE template_create_v1 SET workout_id=? WHERE request_id=?",
                (workout_id, str(request)),
            )
            self._record_plan(db, request, workout_id, "create", plan)

    def begin_create(
        self, request: UUID, intent: str, day: date
    ) -> CreatedSchedule | PendingUploadCheck | None:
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
            if row["status"] == "checking_upload":
                return PendingUploadCheck(int(row["workout_id"]))
            if row["status"] not in ("verifying", "pending_garmin"):
                raise ToolError("occurrence_unavailable")
            return CreatedSchedule(
                int(row["workout_id"]),
                int(row["schedule_id"]),
                row["status"] == "verifying",
            )

    def uploaded(self, request: UUID, workout_id: int, plan: str | None = None) -> None:
        with self.transaction() as db:
            db.execute(
                "UPDATE occurrence SET workout_id=?, status=? WHERE request_id=?",
                (workout_id, "checking_upload" if plan else "creating", str(request)),
            )
            self._record_plan(db, request, workout_id, "create", plan)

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

    @staticmethod
    def _check_template_available(db: sqlite3.Connection, workout_id: int) -> None:
        conflict = db.execute(
            """SELECT 1 FROM occurrence WHERE workout_id=?
               AND status NOT IN ('pending_garmin','cancelled')
               UNION ALL SELECT 1 FROM mirror_observation WHERE linked_workout_id=?
               UNION ALL SELECT 1 FROM workout_edit
               WHERE original_workout=? AND stage!='done'""",
            (workout_id, workout_id, workout_id),
        ).fetchone()
        if conflict:
            raise ToolError("occurrence_unavailable")

    @contextmanager
    def template_deletion(self, workout_id: int) -> Generator[None]:
        with self.transaction() as db:
            db.execute(_BEGIN_IMMEDIATE)
            self._check_template_available(db, workout_id)
            active = db.execute(
                """SELECT 1 FROM occurrence WHERE workout_id=? AND status!='cancelled'
                   UNION ALL SELECT 1 FROM workout_edit
                   WHERE workout_id=? AND stage!='done'""",
                (workout_id, workout_id),
            ).fetchone()
            if active:
                raise ToolError("unschedule_tracked_workout_first")
            yield

    def begin_library_edit(self, request: UUID, intent: str, workout_id: int) -> None:
        # Zero denotes a library operation with no originating calendar occurrence.
        with self.transaction() as db:
            db.execute(_BEGIN_IMMEDIATE)
            self._check_template_available(db, workout_id)
            db.execute(
                """INSERT INTO workout_edit
                   VALUES (?, ?, 0, ?, 0, 'ready_to_update', ?, 0)""",
                (str(request), intent, workout_id, workout_id),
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
            db.execute(_BEGIN_IMMEDIATE)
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
                self._check_template_available(db, workout_id)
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
        plan: str | None = None,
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
            if plan:
                source = row["original_workout"] if stage == "copying" else None
                self._record_plan(
                    db,
                    request,
                    row["workout_id"],
                    "date_copy" if source else "edit",
                    plan,
                    source,
                )
            if stage in ("updating", "ready_to_update") and next_stage in (
                "done",
                "ready_to_schedule",
            ):
                db.execute(
                    """UPDATE strength_prescription_v1 SET verified=1
                    WHERE request_id=? AND workout_id=? AND operation!='create'""",
                    (str(request), row["workout_id"]),
                )
            if next_stage == "done" and row["original_schedule"] == 0:
                db.execute(
                    """UPDATE occurrence SET version=version+1 WHERE workout_id=?
                       AND status='pending_garmin'""",
                    (row["workout_id"],),
                )
            elif next_stage == "done":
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
                if row["original_workout"] == row["workout_id"]:
                    # A saved-template edit also invalidates sibling snapshots.
                    db.execute(
                        """UPDATE occurrence SET version=version+1 WHERE workout_id=?
                           AND schedule_id!=? AND status='pending_garmin'""",
                        (row["workout_id"], row["schedule_id"]),
                    )
