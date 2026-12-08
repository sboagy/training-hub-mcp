"""Account-scoped daily export coverage and searchable Cronometer measurements."""

import csv
import hashlib
import sqlite3
from collections.abc import Callable, Generator, Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo

import anyio
import httpx2
from fastmcp.exceptions import ToolError

from training_hub_mcp.adapters.cronometer import (
    Biometric,
    DailyNutrition,
    Export,
    daily_totals,
    measurements,
)
from training_hub_mcp.adapters.cronometer_live import LiveExports

_SCHEMA = """
CREATE TABLE IF NOT EXISTS coverage(
    owner TEXT, kind TEXT, day TEXT, fetched_day TEXT NOT NULL,
    PRIMARY KEY(owner,kind,day));
CREATE TABLE IF NOT EXISTS daily(
    owner TEXT, day TEXT, kcal REAL, protein_g REAL, carbs_g REAL,
    fat_g REAL, fiber_g REAL,
    PRIMARY KEY(owner,day));
CREATE TABLE IF NOT EXISTS biometrics(
    owner TEXT, day TEXT, recorded_time TEXT, metric TEXT, amount REAL, unit TEXT);
CREATE INDEX IF NOT EXISTS biometrics_by_day ON biometrics(owner,day);
CREATE INDEX IF NOT EXISTS biometrics_by_metric
    ON biometrics(owner,metric COLLATE NOCASE,unit,amount);
"""


def _days(start: date, end: date) -> Iterator[date]:
    for offset in range((end - start).days + 1):
        yield start + timedelta(days=offset)


class CachedCronometer:
    def __init__(
        self, directory: Path, provider: LiveExports, timezone: ZoneInfo
    ) -> None:
        self.provider = provider
        self.path = directory / "measurements.sqlite"
        self.timezone = timezone
        self._lock = anyio.Lock()
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(_SCHEMA)

    def _refresh(
        self,
        db: sqlite3.Connection,
        kind: Export,
        owner: str,
        start: date,
        end: date,
        fetch: Callable[[date, date], str],
        today: date,
        force: bool,
    ) -> None:
        recent = today - timedelta(days=6)
        end = min(today, end)
        if start > end:
            return
        covered = dict(
            db.execute(
                "SELECT day,fetched_day FROM coverage WHERE owner=? AND kind=? "
                "AND day BETWEEN ? AND ?",
                (owner, kind, start.isoformat(), end.isoformat()),
            )
        )
        missing = [
            day
            for day in _days(start, end)
            if day.isoformat() not in covered
            or (day >= recent and covered[day.isoformat()] != today.isoformat())
        ]
        if force:
            first, last = start, end
        elif missing:
            first, last = missing[0], missing[-1]
            if last >= recent:
                first, last = min(first, recent), today
        else:
            return
        body = StringIO(fetch(first, last))
        bounds = (owner, first.isoformat(), last.isoformat())
        if kind == "dailysummary":
            daily = daily_totals(body, first, last)
            db.execute(
                "DELETE FROM daily WHERE owner=? AND day BETWEEN ? AND ?", bounds
            )
            db.executemany(
                "INSERT INTO daily VALUES(?,?,?,?,?,?,?)",
                (
                    (
                        owner,
                        r.day.isoformat(),
                        r.kcal,
                        r.protein_g,
                        r.carbs_g,
                        r.fat_g,
                        r.fiber_g,
                    )
                    for r in daily
                ),
            )
        else:
            entries = measurements(body, first, last)
            db.execute(
                "DELETE FROM biometrics WHERE owner=? AND day BETWEEN ? AND ?", bounds
            )
            db.executemany(
                "INSERT INTO biometrics VALUES(?,?,?,?,?,?)",
                (
                    (
                        owner,
                        r.day.isoformat(),
                        r.recorded_time.isoformat() if r.recorded_time else None,
                        r.metric,
                        r.amount,
                        r.unit,
                    )
                    for r in entries
                ),
            )
        db.executemany(
            "INSERT OR REPLACE INTO coverage VALUES(?,?,?,?)",
            (
                (owner, kind, d.isoformat(), today.isoformat())
                for d in _days(first, last)
            ),
        )

    @contextmanager
    def _query(
        self, kind: Export, start: date, end: date, force: bool
    ) -> Generator[tuple[sqlite3.Connection, tuple[str, str, str]]]:
        with closing(sqlite3.connect(self.path, timeout=60)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            session = self.provider.store.load()
            owner = hashlib.sha256(session.owner.encode()).hexdigest()
            self._refresh(
                db,
                kind,
                owner,
                start,
                end,
                lambda first, last: self.provider.fetch(session, kind, first, last),
                datetime.now(self.timezone).date(),
                force,
            )
            yield db, (owner, start.isoformat(), end.isoformat())

    async def _call[T](self, read: Callable[[], T]) -> T:
        async with self._lock:
            try:
                return await anyio.to_thread.run_sync(read)
            except (csv.Error, sqlite3.Error, OSError, ValueError, httpx2.HTTPError):
                raise ToolError("provider_unavailable") from None

    async def nutrition(
        self, start: date, end: date, force_refresh: bool = False
    ) -> list[DailyNutrition]:
        def read() -> list[DailyNutrition]:
            with self._query("dailysummary", start, end, force_refresh) as (db, bounds):
                return [
                    DailyNutrition.model_validate(dict(row))
                    for row in db.execute(
                        "SELECT * FROM daily WHERE owner=? AND day BETWEEN ? AND ? "
                        "ORDER BY day",
                        bounds,
                    )
                ]

        return await self._call(read)

    async def biometrics(
        self,
        start: date,
        end: date,
        force_refresh: bool = False,
        metric: str | None = None,
        unit: str | None = None,
        above: float | None = None,
        latest_only: bool = False,
    ) -> list[Biometric]:
        def read() -> list[Biometric]:
            with self._query("biometrics", start, end, force_refresh) as (db, bounds):
                records = db.execute(
                    """
                    SELECT * FROM biometrics WHERE owner=? AND day BETWEEN ? AND ?
                    AND (? IS NULL OR metric=? COLLATE NOCASE)
                    AND (? IS NULL OR unit=? COLLATE NOCASE)
                    AND (? IS NULL OR amount>?)
                    ORDER BY day DESC, recorded_time DESC, rowid DESC LIMIT ?""",
                    (
                        *bounds,
                        metric,
                        metric,
                        unit,
                        unit,
                        above,
                        above,
                        1 if latest_only else -1,
                    ),
                )
                return [Biometric.model_validate(dict(row)) for row in records]

        return await self._call(read)
