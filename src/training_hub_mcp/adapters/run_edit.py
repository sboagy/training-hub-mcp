"""Apply coach edits to a copy of the complete Garmin running workout."""

import re
from collections.abc import Iterator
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

from training_hub_mcp.adapters.garmin import GarminWrites
from training_hub_mcp.adapters.run_template import (
    CriticalPowerTarget,
    Duration,
    Input,
    Name,
    PositiveNumber,
    RangeTarget,
    RunRepeat,
    RunStep,
    ZoneTarget,
)

type Document = dict[str, JsonValue]
_DOCUMENT = TypeAdapter(Document)
_NO_TARGET = "no.target"
type Target = RangeTarget | ZoneTarget | CriticalPowerTarget
type StepKind = Literal["warmup", "interval", "recovery", "rest", "cooldown", "other"]


class StepEdit(Input):
    """Identify an executable step by its Garmin stepOrder. Omit unchanged fields.
    Set a target or description to null to clear it. Select at most one ending.
    """

    step_order: NonNegativeInt
    kind: StepKind | None = None
    seconds: Duration | None = None
    meters: PositiveNumber | None = None
    calories: PositiveInt | None = None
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
            self.model_fields_set & {"seconds", "meters", "calories", "lap_button"}
        )

    @model_validator(mode="after")
    def validate_patch(self) -> Self:
        if self.model_fields_set <= {"step_order"}:
            raise ValueError("Specify at least one change")
        if any(
            getattr(self, field) is None
            for field in self.model_fields_set
            - {"description", "target", "secondary_target"}
        ):
            raise ValueError("Only notes and targets can be cleared")
        self.builder()
        return self


class RepeatEdit(Input):
    """Change an existing repeat group by its Garmin stepOrder."""

    step_order: NonNegativeInt
    repetitions: PositiveInt | None = None
    skip_last_rest: bool | None = None

    @model_validator(mode="after")
    def validate_patch(self) -> Self:
        if self.repetitions is None and self.skip_last_rest is None:
            raise ValueError("Specify a repeat count or skip_last_rest")
        return self


class RunEditSpec(Input):
    """Omit unchanged fields. Use step_edits for surgical changes, or steps to
    replace the complete sequence. duration_seconds sets a single timed step's
    length or supplies an estimate for a mixed workout. Timed totals are derived.
    """

    name: Name | None = None
    duration_seconds: Duration | None = None
    description: str | None = None
    steps: Annotated[list[RunStep | RunRepeat], Field(min_length=1)] | None = None
    segment_order: PositiveInt | None = None
    step_edits: Annotated[list[StepEdit | RepeatEdit], Field(min_length=1)] | None = (
        None
    )

    @model_validator(mode="after")
    def validate_edit(self) -> Self:
        if not self.model_fields_set or any(
            getattr(self, field) is None
            for field in self.model_fields_set - {"description"}
        ):
            raise ValueError("Specify a change. Only the description can be cleared")
        if self.steps and self.step_edits:
            raise ValueError("Choose steps or step_edits")
        if self.segment_order is not None and not (self.steps or self.step_edits):
            raise ValueError("Use segment_order with steps or step_edits")
        orders = [op.step_order for op in self.step_edits or []]
        if len(orders) != len(set(orders)):
            raise ValueError("Combine changes for the same step")
        return self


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


def change_step(node: Document, edit: StepEdit) -> None:
    if node.get("type") != "ExecutableStepDTO":
        raise ToolError("expected_executable_step")
    source = _DOCUMENT.validate_python(
        edit.builder().build(count(edit.step_order)).model_dump()
    )
    if edit.kind:
        enum(node, source, "stepType", "stepTypeKey")
    if edit.changes_ending:
        enum(node, source, "endCondition", "conditionTypeKey")
        assign(node, "endConditionValue", source.get("endConditionValue"))
    change_targets(node, source, edit)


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
    ]
    result = [step.get(k) for k in fields]
    result.extend(
        [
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


def apply_structure(segment: Document, spec: RunEditSpec) -> None:
    steps = records(segment.get("workoutSteps"))
    if spec.steps:
        orders = count(1)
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
    apply_structure(selected[0], spec)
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


def read_edit(
    client: GarminWrites, workout_id: int, spec: RunEditSpec
) -> tuple[str, str | None]:
    """Return the name and a complete PUT body when an edit is needed."""
    original = _DOCUMENT.validate_python(client.get_workout_by_id(workout_id))
    if original.get("workoutId") != workout_id:
        raise ToolError("calendar_conflict")
    if key(original, "sportType", "sportTypeKey") != "running":
        raise ToolError("unsupported_workout_structure")
    doc = deepcopy(original)
    name = spec.name or doc.get("workoutName")
    if not isinstance(name, str):
        raise ToolError("unsupported_workout_structure")
    assign(doc, "workoutName", name)
    if "description" in spec.model_fields_set:
        assign(doc, "description", spec.description)
    if spec.steps or spec.step_edits or spec.duration_seconds:
        update_structure(doc, spec)
    return name, _DOCUMENT.dump_json(doc).decode() if doc != original else None
