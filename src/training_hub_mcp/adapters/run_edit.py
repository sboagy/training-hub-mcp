"""Apply coach edits to a copy of the complete Garmin workout."""

import re
from copy import deepcopy
from itertools import count
from typing import Annotated, Literal, Self

from fastmcp.exceptions import ToolError
from pydantic import (
    Field,
    JsonValue,
    NonNegativeInt,
    PositiveInt,
    TypeAdapter,
    model_validator,
)

from training_hub_mcp.adapters.benchmarks import BenchmarkLoad
from training_hub_mcp.adapters.garmin import GarminWrites
from training_hub_mcp.adapters.run_template import (
    CreateWorkoutSpec,
    CriticalPowerTarget,
    Duration,
    HeartRateEnd,
    Input,
    LoadValue,
    Name,
    Pool,
    PositiveNumber,
    RangeTarget,
    RunRepeat,
    RunStep,
    SportCatalog,
    StepKind,
    Stroke,
    Weight,
    WorkoutLeg,
    ZoneTarget,
    load_note,
)
from training_hub_mcp.adapters.strength_workout import (
    Document as Document,
)
from training_hub_mcp.adapters.strength_workout import (
    key as key,
)
from training_hub_mcp.adapters.strength_workout import (
    records as records,
)
from training_hub_mcp.adapters.strength_workout import (
    snapshot,
    validate_strength,
    verify_prescription,
)
from training_hub_mcp.adapters.strength_workout import (
    walk as walk,
)

_DOCUMENT = TypeAdapter(Document)
_NO_TARGET = "no.target"
_LOAD_MARKER = "[Training Hub load] "
type Target = RangeTarget | ZoneTarget | CriticalPowerTarget


class StepEdit(Input):
    """Identify an executable step by its Garmin stepOrder. Omit unchanged fields.
    Set a target or description to null to clear it. Select at most one ending.
    """

    step_order: NonNegativeInt
    kind: StepKind | None = None
    seconds: Duration | None = None
    meters: PositiveNumber | None = None
    calories: PositiveInt | None = None
    reps: Annotated[int, Field(strict=True, gt=0)] | None = None
    heart_rate_bpm: HeartRateEnd | None = None
    stroke: Stroke | None = None
    exercise: Name | None = Field(
        None, description="Exact name or native ID with category. Null clears exercise."
    )
    category: Name | None = None
    weight: Weight | None = Field(
        None, description="Replace any load or pass null to clear all load modes."
    )
    weight_kg: LoadValue | None = None
    benchmark_load: BenchmarkLoad | None = None
    lap_button: Literal[True] | None = None
    target: Target | None = None
    secondary_target: Target | None = None
    description: str | None = None

    def builder(self) -> RunStep:
        fields = self.model_dump(exclude_none=True, exclude={"step_order"})
        if not self.changes_ending:
            fields["seconds"] = 1  # Only the selected fields are copied into Garmin.
        return RunStep.model_validate(fields)

    @property
    def changes_ending(self) -> bool:
        return bool(
            self.model_fields_set
            & {"seconds", "meters", "calories", "reps", "lap_button", "heart_rate_bpm"}
        )

    @model_validator(mode="after")
    def validate_patch(self) -> Self:
        if self.model_fields_set <= {"step_order"}:
            raise ValueError("Specify at least one change")
        if any(
            getattr(self, field) is None
            for field in self.model_fields_set
            - {
                "description",
                "target",
                "secondary_target",
                "weight_kg",
                "weight",
                "benchmark_load",
                "exercise",
                "stroke",
            }
        ):
            raise ValueError("Only notes and targets can be cleared")
        self.builder()
        return self


class RepeatEdit(Input):
    """Change an existing repeat group by its Garmin stepOrder."""

    step_order: NonNegativeInt
    repetitions: Annotated[int, Field(strict=True, gt=0)] | None = None
    skip_last_rest: bool | None = None

    @model_validator(mode="after")
    def validate_patch(self) -> Self:
        if self.repetitions is None and self.skip_last_rest is None:
            raise ValueError("Specify a repeat count or skip_last_rest")
        return self


class WorkoutEditSpec(Input):
    """Omit unchanged fields. Use step_edits for surgical changes, or steps to
    replace the complete sequence. duration_seconds sets a single timed step's
    length or supplies an estimate for a mixed workout. Timed totals are derived.
    """

    name: Name | None = None
    duration_seconds: Duration | None = None
    description: str | None = None
    steps: Annotated[list[RunStep | RunRepeat], Field(min_length=1)] | None = None
    segments: Annotated[list[WorkoutLeg], Field(min_length=2)] | None = None
    pool: Pool | None = None
    transitions: bool | None = None
    segment_order: PositiveInt | None = None
    step_edits: list[StepEdit | RepeatEdit] | None = Field(
        default=None,
        min_length=1,
        description="Patch by stepOrder, including repeat children.",
        examples=[
            [
                {
                    "step_order": 2,
                    "reps": 8,
                    "weight": {"mode": "manual", "unit": "kg", "value": 10},
                }
            ]
        ],
    )

    @model_validator(mode="after")
    def validate_edit(self) -> Self:
        if not self.model_fields_set or any(
            getattr(self, field) is None
            for field in self.model_fields_set - {"description"}
        ):
            raise ValueError("Specify a change. Only the description can be cleared")
        if self.segments and (self.steps or self.step_edits or self.segment_order):
            raise ValueError(
                "Choose full multisport legs or changes within a single segment"
            )
        if self.steps and self.step_edits:
            raise ValueError("Choose steps or step_edits")
        if self.segment_order is not None and not (self.steps or self.step_edits):
            raise ValueError("Use segment_order with steps or step_edits")
        orders = [op.step_order for op in self.step_edits or []]
        if len(orders) != len(set(orders)):
            raise ValueError("Combine changes for the same step")
        return self


RunEditSpec = WorkoutEditSpec


def seconds(step: Document) -> float | None:
    condition = key(step, "endCondition", "conditionTypeKey")
    value = step.get("endConditionValue")
    if condition == "time" and isinstance(value, (float, int)):
        return value
    reps = step.get("numberOfIterations")
    if condition != "iterations" or not isinstance(reps, int):
        return None
    parts = [seconds(s) for s in records(step.get("workoutSteps"))]
    if any(t is None for t in parts):
        return None
    total = sum(t for t in parts if t is not None) * reps
    return total - (parts[-1] or 0) if step.get("skipLastRestStep") else total


def assign(node: Document, field: str, value: JsonValue) -> None:
    if node.get(field) != value:
        node[field] = value


def enum(node: Document, source: Document, field: str, attribute: str) -> None:
    current, desired = key(node, field, attribute), key(source, field, attribute)
    if (
        field == "secondaryTargetType"
        and current in (None, _NO_TARGET)
        and desired in (None, _NO_TARGET)
    ):
        return
    if current != desired:
        assign(node, field, source.get(field))


def cp_watts(note: str) -> tuple[int, int] | None:
    # Only recognize the complete annotation emitted by CriticalPowerTarget.note().
    number = r"(\d{1,18}(?:\.\d{1,18})?(?:e[+-]?\d{1,3})?)"
    match = re.fullmatch(rf"{number}-{number}% of (\d{{1,18}}) W CP", note)
    if not match:
        return None
    try:
        baseline = int(match[3])
        return round(float(match[1]) * baseline / 100), round(
            float(match[2]) * baseline / 100
        )
    except (OverflowError, ValueError):
        return None


def change_targets(node: Document, source: Document, edit: StepEdit) -> None:
    removed: list[tuple[JsonValue, JsonValue]] = []
    preserved: list[tuple[JsonValue, JsonValue]] = []
    for field, type_field, values in (
        ("target", "targetType", ("targetValueOne", "targetValueTwo", "zoneNumber")),
        (
            "secondary_target",
            "secondaryTargetType",
            (
                "secondaryTargetValueOne",
                "secondaryTargetValueTwo",
                "secondaryZoneNumber",
            ),
        ),
    ):
        selected = field in edit.model_fields_set
        if key(node, type_field, "workoutTargetTypeKey") == "power.zone":
            ranges = removed if selected else preserved
            ranges.append((node.get(values[0]), node.get(values[1])))
        if selected:
            enum(node, source, type_field, "workoutTargetTypeKey")
            for name in values:
                assign(node, name, source.get(name))
    change_notes(node, edit, removed, preserved)


def change_notes(
    node: Document,
    edit: StepEdit,
    removed: list[tuple[JsonValue, JsonValue]],
    preserved: list[tuple[JsonValue, JsonValue]],
) -> None:
    if "description" in edit.model_fields_set:
        assign(node, "description", edit.description)
    elif removed and isinstance(description := node.get("description"), str):
        lines = description.splitlines()
        kept = [
            line
            for line in lines
            if (pair := cp_watts(line)) not in removed or pair in preserved
        ]
        if kept != lines:
            assign(node, "description", "\n".join(kept) or None)
    for target in (edit.target, edit.secondary_target):
        if isinstance(target, CriticalPowerTarget):
            notes = str(node.get("description") or "").splitlines()
            if target.note() not in notes:
                assign(node, "description", "\n".join([*notes, target.note()]))


def _change_load(node: Document, source: Document, edit: StepEdit) -> None:
    # Garmin may add a display weight to a linked load. Preserve it on readback.
    if edit.benchmark_load and all(
        node.get(k) == source.get(k) for k in ("benchmarkKey", "benchmarkPercentage")
    ):
        return
    if any(node.get(k) != source.get(k) for k in ("weightValue", "benchmarkKey")):
        assign(node, "weightDisplayUnit", None)
    for attr in ("benchmarkKey", "benchmarkPercentage", "weightValue"):
        assign(node, attr, source.get(attr))
    enum(node, source, "weightUnit", "unitKey")


def _change_load_note(node: Document, note: str | None) -> None:
    lines = str(node.get("description") or "").splitlines()
    kept = [line for line in lines if not line.startswith(_LOAD_MARKER)]
    if not note and kept == lines:
        return
    if note:
        kept.append(note)
    assign(node, "description", "\n".join(kept) or None)


def change_step(node: Document, edit: StepEdit) -> None:
    if node.get("type") != "ExecutableStepDTO":
        raise ToolError("expected_executable_step")
    source = _DOCUMENT.validate_python(
        edit.builder().build(count(edit.step_order)).model_dump()
    )
    if edit.kind:
        enum(node, source, "stepType", "stepTypeKey")
    if edit.changes_ending:
        if key(node, "endCondition", "endConditionZone") is not None:
            assign(node, "endCondition", source.get("endCondition"))
        else:
            enum(node, source, "endCondition", "conditionTypeKey")
        assign(node, "endConditionValue", source.get("endConditionValue"))
    if "stroke" in edit.model_fields_set:
        enum(node, source, "strokeType", "strokeTypeKey")
    if "exercise" in edit.model_fields_set:
        for attr in ("category", "exerciseName"):
            assign(node, attr, source.get(attr))
    changing_load = bool(
        edit.model_fields_set & {"weight", "weight_kg", "benchmark_load"}
    )
    if changing_load:
        _change_load(node, source, edit)
        note = load_note(edit.weight)
    else:
        previous = str(node.get("description") or "").splitlines()
        note = next((line for line in previous if line.startswith(_LOAD_MARKER)), None)
    change_targets(node, source, edit)
    if changing_load or "description" in edit.model_fields_set:
        _change_load_note(node, note)


def change_repeat(node: Document, edit: RepeatEdit) -> None:
    if (
        node.get("type") != "RepeatGroupDTO"
        or key(node, "endCondition", "conditionTypeKey") != "iterations"
    ):
        raise ToolError("expected_counted_repeat")
    if edit.repetitions is not None:
        assign(node, "numberOfIterations", edit.repetitions)
        assign(node, "endConditionValue", float(edit.repetitions))
    if edit.skip_last_rest is not None:
        assign(node, "skipLastRestStep", edit.skip_last_rest)


def edit_steps(steps: list[Document], edits: list[StepEdit | RepeatEdit]) -> None:
    nodes = list(walk(steps))
    for edit in edits:
        matches = [node for node in nodes if node.get("stepOrder") == edit.step_order]
        if len(matches) != 1:
            raise ToolError("step_order_missing_or_ambiguous")
        if isinstance(edit, StepEdit):
            change_step(matches[0], edit)
        else:
            change_repeat(matches[0], edit)
    for node in nodes:
        if node.get("skipLastRestStep") and node.get("type") == "RepeatGroupDTO":
            last = records(node.get("workoutSteps"))[-1]
            if key(last, "stepType", "stepTypeKey") not in ("rest", "recovery"):
                raise ToolError("skip_last_rest_requires_final_recovery")


def structure(step: Document) -> list[JsonValue]:
    """Compare the fields the builder controls; Garmin may enrich IDs and enums."""
    fields = [
        "type",
        "stepOrder",
        "description",
        "endConditionValue",
        "targetValueOne",
        "targetValueTwo",
        "zoneNumber",
        "secondaryTargetValueOne",
        "secondaryTargetValueTwo",
        "secondaryZoneNumber",
        "numberOfIterations",
        "category",
        "exerciseName",
        "weightValue",
        "benchmarkKey",
        "benchmarkPercentage",
    ]
    result = [
        None if k == "weightValue" and step.get("benchmarkKey") else step.get(k)
        for k in fields
    ]
    result.extend(
        [
            None if step.get("benchmarkKey") else key(step, "weightUnit", "unitKey"),
            key(step, "strokeType", "strokeTypeKey"),
            key(step, "stepType", "stepTypeKey"),
            key(step, "endCondition", "conditionTypeKey"),
            key(step, "targetType", "workoutTargetTypeKey"),
            key(step, "secondaryTargetType", "workoutTargetTypeKey") or _NO_TARGET,
            bool(step.get("skipLastRestStep")),
        ]
    )
    if step.get("type") == "RepeatGroupDTO":
        result.extend(structure(child) for child in records(step.get("workoutSteps")))
    return result


def apply_structure(segment: Document, spec: RunEditSpec, first_order: int) -> None:
    steps = records(segment.get("workoutSteps"))
    if spec.steps:
        orders = count(first_order)
        replacement = [
            _DOCUMENT.validate_python(s.build(orders).model_dump(exclude_none=True))
            for s in spec.steps
        ]
        if [structure(s) for s in steps] != [structure(s) for s in replacement]:
            segment["workoutSteps"] = list(replacement)
            return
    if spec.step_edits:
        edit_steps(steps, spec.step_edits)
    elif (
        not spec.steps
        and spec.duration_seconds
        and len(steps) == 1
        and key(steps[0], "endCondition", "conditionTypeKey") == "time"
    ):
        assign(steps[0], "endConditionValue", float(spec.duration_seconds))


def update_structure(doc: Document, spec: RunEditSpec) -> None:
    segments = records(doc.get("workoutSegments"))
    selected = [
        s
        for s in segments
        if spec.segment_order is None or s.get("segmentOrder") == spec.segment_order
    ]
    if len(selected) != 1:
        raise ToolError("select_a_unique_segment_order")
    # Garmin requires globally unique step orders, including repeat children.
    first_order = 1
    if spec.steps:
        other_orders = (
            order
            for segment in segments
            if segment is not selected[0]
            for step in walk(records(segment.get("workoutSteps")))
            if isinstance(order := step.get("stepOrder"), int)
        )
        first_order = max(other_orders, default=0) + 1
    apply_structure(selected[0], spec, first_order)
    if not (
        spec.steps
        or spec.duration_seconds
        or any(
            isinstance(e, RepeatEdit) or e.changes_ending for e in spec.step_edits or []
        )
    ):
        return
    times = [
        seconds(s) for segment in segments for s in records(segment.get("workoutSteps"))
    ]
    duration = spec.duration_seconds
    if all(t is not None for t in times):
        total = round(sum(t for t in times if t is not None))
        if duration is not None and duration != total:
            raise ToolError("duration_must_match_steps")
        duration = total
    if duration is None:
        raise ToolError("supply_estimated_duration_seconds")
    assign(doc, "estimatedDurationInSecs", duration)


def replace_legs(doc: Document, client: GarminWrites, spec: WorkoutEditSpec) -> None:
    if key(doc, "sportType", "sportTypeKey") != "multi_sport":
        raise ToolError("leg_replacement_requires_multisport")
    # Re-use the creation rules for nested repeats, total duration and sport IDs.
    replacement = CreateWorkoutSpec(
        name="Multisport",
        sport="multi_sport",
        segments=spec.segments,
        duration_seconds=spec.duration_seconds,
        pool=spec.pool,
    ).workout(SportCatalog.model_validate(client.get_workout_types()))
    desired = [
        _DOCUMENT.validate_python(s.model_dump(exclude_none=True))
        for s in replacement.workoutSegments
    ]
    current = records(doc.get("workoutSegments"))

    def definition(
        segment: Document,
    ) -> tuple[JsonValue, JsonValue, list[list[JsonValue]]]:
        return (
            segment.get("segmentOrder"),
            key(segment, "sportType", "sportTypeKey"),
            [structure(s) for s in records(segment.get("workoutSteps"))],
        )

    if [definition(s) for s in current] != [definition(s) for s in desired]:
        doc["workoutSegments"] = list(desired)
    assign(doc, "estimatedDurationInSecs", replacement.estimatedDurationInSecs)
    if replacement.description:
        notes = str(doc.get("description") or "").splitlines()
        for line in replacement.description.splitlines():
            if line not in notes:
                notes.append(line)
        assign(doc, "description", "\n".join(notes))
    if not any(key(s, "sportType", "sportTypeKey") == "swimming" for s in desired):
        doc.pop("poolLength", None)
        doc.pop("poolLengthUnit", None)


def _edit_structure(doc: Document, client: GarminWrites, spec: RunEditSpec) -> None:
    if spec.transitions is not None:
        if key(doc, "sportType", "sportTypeKey") != "multi_sport":
            raise ToolError("transitions_require_multisport")
        assign(doc, "isSessionTransitionEnabled", spec.transitions)
    if spec.segments:
        replace_legs(doc, client, spec)
    if spec.pool:
        if not any(
            key(seg, "sportType", "sportTypeKey") == "swimming"
            for seg in records(doc.get("workoutSegments"))
        ):
            raise ToolError("pool_settings_require_swimming")
        assign(doc, "poolLength", spec.pool.length)
        if key(doc, "poolLengthUnit", "unitKey") != spec.pool.unit:
            doc["poolLengthUnit"] = dict(spec.pool.unit_info())
    if not spec.segments and (spec.steps or spec.step_edits or spec.duration_seconds):
        update_structure(doc, spec)
    if spec.steps or spec.segments or spec.step_edits:
        validate_strength(client, doc)


def read_edit(
    client: GarminWrites,
    workout_id: int,
    spec: RunEditSpec,
    expected: str | None = None,
) -> tuple[str, str | None, str | None]:
    """Return the name and a complete PUT body when an edit is needed."""

    original = _DOCUMENT.validate_python(client.get_workout_by_id(workout_id))
    if original.get("workoutId") != workout_id:
        raise ToolError("calendar_conflict")
    if not isinstance(key(original, "sportType", "sportTypeKey"), str):
        raise ToolError("unsupported_workout_structure")
    if expected:
        verify_prescription(expected, original, workout_id)
    doc = deepcopy(original)
    name = spec.name or doc.get("workoutName")
    if not isinstance(name, str):
        raise ToolError("unsupported_workout_structure")
    assign(doc, "workoutName", name)
    if "description" in spec.model_fields_set:
        assign(doc, "description", spec.description)
    _edit_structure(doc, client, spec)
    plan = snapshot(doc)
    return (
        name,
        _DOCUMENT.dump_json(doc).decode() if doc != original else None,
        plan.model_dump_json() if plan else None,
    )
