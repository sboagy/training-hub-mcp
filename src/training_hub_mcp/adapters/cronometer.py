"""Read Cronometer daily totals and individual biometric measurements from CSV."""

import csv
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from datetime import date, datetime, time
from pathlib import Path
from typing import Literal, TextIO

import anyio
from fastmcp.exceptions import ToolError
from pydantic import Field

from training_hub_mcp.models import Measurement

type Export = Literal["dailysummary", "biometrics"]
type OpenExport = Callable[[Export], AbstractContextManager[TextIO]]


class DailyNutrition(Measurement):
    day: date
    kcal: float | None
    protein_g: float | None
    carbs_g: float | None
    fat_g: float | None
    fiber_g: float | None


class Biometric(Measurement):
    day: date
    recorded_time: time | None
    metric: str = Field(min_length=1)
    amount: float | None
    unit: str | None


def rows(source: TextIO, required: set[str]) -> Iterator[dict[str, str]]:
    reader = csv.reader(source, strict=True, skipinitialspace=True)
    headers = [
        name.strip().removeprefix("\ufeff") for name in next(reader, list[str]())
    ]
    if len(headers) != len(set(headers)) or not required.issubset(headers):
        raise ValueError("Unexpected export headers")
    for values in reader:
        if values:
            yield dict(zip(headers, (value.strip() for value in values), strict=True))


def number(value: str) -> float | None:
    return float(value) if value else None


def daily_totals(source: TextIO, start: date, end: date) -> list[DailyNutrition]:
    required = {
        "Date",
        "Energy (kcal)",
        "Protein (g)",
        "Carbs (g)",
        "Fat (g)",
        "Fiber (g)",
    }
    days: set[date] = set()
    totals: dict[date, DailyNutrition] = {}
    for row in rows(source, required):
        day = date.fromisoformat(row["Date"])
        if not start <= day <= end:
            continue
        days.add(day)
        if row.get("Group", "Total") != "Total":
            continue
        if day in totals:
            raise ValueError("Duplicate daily total")
        totals[day] = DailyNutrition(
            day=day,
            kcal=number(row["Energy (kcal)"]),
            protein_g=number(row["Protein (g)"]),
            carbs_g=number(row["Carbs (g)"]),
            fat_g=number(row["Fat (g)"]),
            fiber_g=number(row["Fiber (g)"]),
        )
    if days != totals.keys():
        raise ValueError("Missing daily total")
    return [totals[day] for day in sorted(totals)]


def local_time(value: str) -> time | None:
    if not value:
        return None
    if value.endswith((" AM", " PM")):
        return datetime.strptime(value, "%I:%M %p").time()
    return time.fromisoformat(value)


def measurements(source: TextIO, start: date, end: date) -> list[Biometric]:
    result: list[Biometric] = []
    for row in rows(source, {"Day", "Metric", "Amount", "Unit"}):
        day = date.fromisoformat(row["Day"])
        if start <= day <= end:
            result.append(
                Biometric(
                    day=day,
                    recorded_time=local_time(row.get("Time", "")),
                    metric=row["Metric"],
                    amount=number(row["Amount"]),
                    unit=row["Unit"] or None,
                )
            )
    return result


class CronometerAdapter:
    def __init__(self, open_export: OpenExport) -> None:
        self.open_export = open_export
        self._lock = anyio.Lock()

    @classmethod
    def from_directory(cls, directory: Path) -> "CronometerAdapter":
        def open_export(kind: Export) -> TextIO:
            return (directory / f"{kind}.csv").open(encoding="utf-8-sig", newline="")

        return cls(open_export)

    async def _read[T](
        self,
        kind: Export,
        parse: Callable[[TextIO, date, date], T],
        start: date,
        end: date,
    ) -> T:
        def read() -> T:
            with self.open_export(kind) as source:
                return parse(source, start, end)

        async with self._lock:
            try:
                return await anyio.to_thread.run_sync(read)
            except (OSError, ValueError, csv.Error):
                raise ToolError("provider_unavailable") from None

    async def nutrition(
        self, start: date, end: date, force_refresh: bool = False
    ) -> list[DailyNutrition]:
        if force_refresh:
            raise ToolError("live_refresh_unavailable_for_file_exports")
        return await self._read("dailysummary", daily_totals, start, end)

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
        if force_refresh:
            raise ToolError("live_refresh_unavailable_for_file_exports")
        entries = await self._read("biometrics", measurements, start, end)
        selected = [
            r
            for r in entries
            if (metric is None or r.metric.casefold() == metric.casefold())
            and (unit is None or (r.unit or "").casefold() == unit.casefold())
            and (above is None or (r.amount is not None and r.amount > above))
        ]
        if latest_only:
            return sorted(
                selected,
                key=lambda r: (r.day, r.recorded_time or time.min),
                reverse=True,
            )[:1]
        return selected
