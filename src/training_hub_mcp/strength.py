"""Garmin exercise taxonomy supplied by the pinned garminconnect release."""

from importlib.metadata import version

from garminconnect import exercises
from pydantic import BaseModel, Field

_CATALOG = [e for e in exercises.EXERCISES if e["exercise"]]
_PAIRS = {(e["category"], e["exercise"]): e for e in _CATALOG}
_VERSION = version("garminconnect")


class Exercise(BaseModel):
    name: str
    category: str = Field(description="Copy this category and exercise together.")
    exercise: str = Field(description="Native exerciseName within category.")
    primary_muscles: list[str]
    secondary_muscles: list[str]
    equipment: list[str]


class ExercisePage(BaseModel):
    garminconnect_version: str = _VERSION
    total: int
    next_start: int | None
    results: list[Exercise]


def normalize(value: str) -> str:
    return " ".join(value.replace("_", " ").replace("-", " ").casefold().split())


def search(
    name: str | None,
    category: str | None,
    equipment: str | None,
    muscle_group: str | None,
    start: int,
    limit: int,
) -> ExercisePage:
    term, group, gear, muscle = [
        normalize(f or "") for f in (name, category, equipment, muscle_group)
    ]
    matches = [
        e
        for e in _CATALOG
        if (not group or group == normalize(e["category"]))
        and (
            not term
            or any(
                term in normalize(v)
                for v in (e["name"], e["exercise"], e["display_name"])
            )
        )
        and (
            not gear
            or any(
                gear in (normalize(k), normalize(exercises.EQUIPMENT_NAMES.get(k, k)))
                for k in e["equipment"]
            )
        )
        and (
            not muscle
            or any(
                muscle == normalize(m)
                for m in e["primary_muscles"] + e["secondary_muscles"]
            )
        )
    ]
    end = start + limit
    return ExercisePage(
        total=len(matches),
        next_start=end if end < len(matches) else None,
        results=[Exercise.model_validate(e) for e in matches[start:end]],
    )


def exercise_label(category: str | None, exercise: str | None) -> str | None:
    row = _PAIRS.get((category or "", exercise or ""))
    return row["name"] if row else None


def resolve(exercise: str, category: str | None) -> exercises.Exercise:
    """Preserve legacy exact names. Never guess between colliding native IDs."""
    if category and (row := _PAIRS.get((category, exercise))):
        return row
    friendly = exercises.resolve(exercise)
    # Garmin's friendly-name lookup also returns category-only placeholders.
    if (
        friendly
        and friendly["exercise"]
        and (not category or friendly["category"] == category)
    ):
        return friendly
    if not category:
        matches = [e for e in _CATALOG if e["exercise"] == exercise]
        if len(matches) == 1:
            return matches[0]
    raise ValueError(
        "Supply an exact category and exercise from garmin_search_strength_exercises"
    )
