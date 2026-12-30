"""Validate merged Garmin steps and retain only coach-facing prescription fields."""

from collections.abc import Iterator
from datetime import datetime
from typing import Literal

from fastmcp.exceptions import ToolError
from pydantic import AliasPath, BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

from training_hub_mcp.adapters.benchmarks import check_benchmarks
from training_hub_mcp.adapters.garmin import GarminWrites

type Document = dict[str, JsonValue]
WORKOUT_DOCUMENT = TypeAdapter(Document)


def records(value: JsonValue | None) -> list[Document]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(v, dict) for v in value)
    ):
        raise ToolError("unsupported_workout_structure")
    return [v for v in value if isinstance(v, dict)]


def key(node: Document, field: str, attribute: str) -> JsonValue:
    obj = node.get(field)
    return obj.get(attribute) if isinstance(obj, dict) else None


def walk(steps: list[Document]) -> Iterator[Document]:
    for step in steps:
        yield step
        if step.get("type") == "RepeatGroupDTO":
            yield from walk(records(step.get("workoutSteps")))


class PrescribedStep(BaseModel):
    """Ordered Garmin step. A repeat precedes its children in this list."""

    model_config = ConfigDict(populate_by_name=True)
    segment_order: int
    parent_step_order: int | None
    step_order: int = Field(validation_alias="stepOrder")
    kind: str = Field(validation_alias=AliasPath("stepType", "stepTypeKey"))
    ending: str = Field(validation_alias=AliasPath("endCondition", "conditionTypeKey"))
    value: float | None = Field(None, validation_alias="endConditionValue")
    iterations: int | None = Field(None, validation_alias="numberOfIterations")
    skip_last_rest: bool = Field(False, validation_alias="skipLastRestStep")
    category: str | None = None
    exercise: str | None = Field(None, validation_alias="exerciseName")
    weight: float | None = Field(None, validation_alias="weightValue")
    unit: str | None = Field(None, validation_alias=AliasPath("weightUnit", "unitKey"))
    benchmark_key: str | None = Field(None, validation_alias="benchmarkKey")
    percentage: float | None = Field(None, validation_alias="benchmarkPercentage")
    description: str | None = None


class Prescription(BaseModel):
    name: str
    description: str | None
    strength_steps: list[PrescribedStep]


class PrescriptionVersion(BaseModel):
    workout_id: int
    version: int
    latest_version: int
    recorded_at: datetime
    operation: Literal["create", "edit", "date_copy"]
    source_workout_id: int | None
    source_version: int | None
    verified: bool
    prescription: Prescription


def _steps(
    nodes: list[Document], segment: int, parent: int | None = None
) -> Iterator[PrescribedStep]:
    for node in nodes:
        step = PrescribedStep.model_validate(
            {
                **node,
                "segment_order": segment,
                "parent_step_order": parent,
                "skipLastRestStep": bool(node.get("skipLastRestStep")),
            }
        )
        if step.benchmark_key:
            # Computed display weights can change when a benchmark changes.
            step.weight = step.unit = None
        yield step
        if node.get("type") == "RepeatGroupDTO":
            yield from _steps(
                records(node.get("workoutSteps")), segment, step.step_order
            )


def snapshot(doc: Document) -> Prescription | None:
    if key(doc, "sportType", "sportTypeKey") not in (
        "strength_training",
        "multi_sport",
    ):
        return None
    steps = [
        step
        for i, leg in enumerate(records(doc.get("workoutSegments")), 1)
        if key(leg, "sportType", "sportTypeKey") == "strength_training"
        for step in _steps(records(leg.get("workoutSteps")), i)
    ]
    if not steps:
        return None
    return Prescription.model_validate(
        {
            "name": doc.get("workoutName"),
            "description": doc.get("description"),
            "strength_steps": steps,
        }
    )


def prescription_json(payload: str | int) -> str | None:
    if isinstance(payload, int):
        return None
    plan = snapshot(WORKOUT_DOCUMENT.validate_json(payload))
    return plan.model_dump_json() if plan else None


def verify_prescription(expected: str, actual: object, workout_id: int) -> None:
    doc = WORKOUT_DOCUMENT.validate_python(actual)
    plan = snapshot(doc)
    if (
        doc.get("workoutId") != workout_id
        or not plan
        or plan.model_dump_json() != expected
    ):
        raise ToolError(
            f"strength_readback_mismatch_check_workout_{workout_id}_before_retry"
        )


def _validate_strength_step(node: Document, loaded: bool) -> None:
    end = key(node, "endCondition", "conditionTypeKey")
    rest = key(node, "stepType", "stepTypeKey") in ("rest", "recovery")
    if rest and (node.get("exerciseName") or loaded or end == "reps"):
        raise ToolError("use_time_lap_calories_or_heart_rate_for_rest")
    if end == "distance" or node.get("strokeType"):
        raise ToolError("strength_does_not_support_distance_or_swim_stroke")
    if any(
        key(node, t, "workoutTargetTypeKey") not in (None, "no.target")
        for t in ("targetType", "secondaryTargetType")
    ):
        raise ToolError("use_strength_ending_and_load_instead_of_intensity_target")


def _validate_load(node: Document, *, strength: bool) -> tuple[str, str, str] | None:
    exercise, category = node.get("exerciseName"), node.get("category")
    benchmark = node.get("benchmarkKey")
    loaded = bool(
        benchmark
        or node.get("weightValue") is not None
        or "[Training Hub load] " in str(node.get("description") or "")
    )
    if loaded and not exercise:
        raise ToolError("load_requires_named_exercise")
    if strength:
        _validate_strength_step(node, loaded)
    if not isinstance(benchmark, str):
        return None
    if not isinstance(category, str) or not isinstance(exercise, str):
        raise ToolError("benchmark_requires_named_exercise")
    return benchmark, category, exercise


def validate_strength(client: GarminWrites, doc: Document) -> None:
    """Validate the final document, including fields inherited during partial edits."""
    links: list[tuple[str, str, str]] = []
    for leg in records(doc.get("workoutSegments")):
        strength = key(leg, "sportType", "sportTypeKey") == "strength_training"
        for node in walk(records(leg.get("workoutSteps"))):
            if link := _validate_load(node, strength=strength):
                links.append(link)
    check_benchmarks(client, links)
