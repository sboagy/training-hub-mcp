"""Garmin's account-specific strength benchmark catalog and workout targets."""

from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal, Self

from fastmcp.exceptions import ToolError
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    NonNegativeInt,
    TypeAdapter,
    model_validator,
)

from training_hub_mcp.adapters.garmin import GarminWrites


class StrengthBenchmark(BaseModel):
    """Garmin's benchmark record. Missing max or unit means it was not reported."""

    model_config = ConfigDict(extra="allow")
    id: NonNegativeInt | None = None
    benchmarkKey: str
    benchmarkCategoryKey: str
    oneRepMax: float | None = None
    maxWeight: float | None = None
    reps: int | None = None
    weightUnit: dict[str, JsonValue] | None = None
    linkedBenchmarkExercises: list[dict[str, JsonValue]] | None = None


class BenchmarkLoad(BaseModel):
    """Use the exact benchmark_key from garmin_list_strength_benchmarks."""

    model_config = ConfigDict(extra="forbid")
    benchmark_key: Annotated[str, Field(min_length=1)]
    percentage: Annotated[float, Field(strict=True, gt=0, le=200, allow_inf_nan=False)]


def read_benchmarks(client: GarminWrites) -> list[StrengthBenchmark]:
    return TypeAdapter(list[StrengthBenchmark]).validate_python(
        TypeAdapter(list[dict[str, JsonValue]]).validate_python(
            client.get_strength_benchmarks()
        )
    )


def check_benchmarks(
    client: GarminWrites, links: Iterable[tuple[str, str, str]]
) -> None:
    requested = set(links)
    if not requested:
        return
    available = read_benchmarks(client)
    for name, category, exercise in requested:
        matches = [b for b in available if b.benchmarkKey == name]
        if len(matches) != 1:
            raise ToolError(
                "unknown_strength_benchmark_use_garmin_list_strength_benchmarks"
            )
        record = matches[0]
        if not record.oneRepMax or record.oneRepMax <= 0:
            raise ToolError("unset_one_rep_max_use_manual_weight_or_set_benchmark")
        if (category, exercise) != (
            record.benchmarkCategoryKey,
            record.benchmarkKey,
        ) and not any(
            link.get("categoryKey") == category and link.get("exerciseKey") == exercise
            for link in record.linkedBenchmarkExercises or []
        ):
            raise ToolError("exercise_not_linked_to_strength_benchmark")


class BenchmarkValue(BaseModel):
    """Measured weight and repetitions. For a known one-rep max, use reps=1."""

    model_config = ConfigDict(extra="forbid")
    weight: Annotated[float, Field(ge=0.1, le=999.9, allow_inf_nan=False)]
    unit: Literal["kilogram", "pound"]
    reps: Annotated[int, Field(ge=1, le=20)] = 1

    @model_validator(mode="after")
    def valid_weight(self) -> Self:
        if self.unit == "kilogram" and self.weight > 453.5:
            raise ValueError("Maximum benchmark weight is 453.5 kg")
        if round(self.weight, 1) != self.weight:
            raise ValueError("Use at most one decimal place for weight")
        return self

    def maximum(self) -> float:
        # Garmin Connect uses Brzycki, rounded to one decimal in the input unit.
        return float(
            (Decimal(str(self.weight)) * 36 / (37 - self.reps)).quantize(
                Decimal("0.1"), rounding=ROUND_HALF_UP
            )
        )


def find_benchmark(client: GarminWrites, key: str) -> StrengthBenchmark:
    matches = [b for b in read_benchmarks(client) if b.benchmarkKey == key]
    if len(matches) != 1:
        raise ToolError("unknown_or_ambiguous_strength_benchmark")
    return matches[0]


def matches_value(record: StrengthBenchmark, value: BenchmarkValue) -> bool:
    return bool(
        record.id
        and record.maxWeight == value.weight
        and record.oneRepMax == value.maximum()
        and record.reps == value.reps
        and record.weightUnit
        and record.weightUnit.get("unitKey") == value.unit
    )


def set_benchmark(
    client: GarminWrites, key: str, value: BenchmarkValue
) -> StrengthBenchmark:
    record = find_benchmark(client, key)
    if matches_value(record, value):
        return record
    links = record.linkedBenchmarkExercises
    if links is None:
        links = [
            {
                "exerciseKey": record.benchmarkKey,
                "categoryKey": record.benchmarkCategoryKey,
            }
        ]
    linked_exercises = TypeAdapter(list[JsonValue]).validate_python(links)
    body: dict[str, JsonValue] = {
        "benchmarkKey": record.benchmarkKey,
        "benchmarkCategoryKey": record.benchmarkCategoryKey,
        "maxWeight": value.weight,
        "reps": value.reps,
        "oneRepMax": value.maximum(),
        "weightUnit": {"unitKey": value.unit},
        "linkedBenchmarkExercises": linked_exercises,
    }
    client.save_strength_benchmark(record.id or 0, body)
    updated = find_benchmark(client, key)
    if not matches_value(updated, value):
        raise ToolError("benchmark_outcome_unconfirmed")
    return updated


def clear_benchmark(client: GarminWrites, key: str) -> StrengthBenchmark:
    record = find_benchmark(client, key)
    if record.id:
        client.clear_strength_benchmark(record.id)
        record = find_benchmark(client, key)
    if record.id or record.oneRepMax is not None:
        raise ToolError("benchmark_outcome_unconfirmed")
    return record
