"""Allowlisted Garmin fields. Missing measurements remain null."""

from datetime import date
from typing import Self, TypedDict

from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    field_validator,
    model_validator,
    with_config,
)

from training_hub_mcp.strength import exercise_label


class Measurement(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, allow_inf_nan=False)


class DailyStats(Measurement):
    resting_hr_bpm: int | None = Field(None, validation_alias="restingHeartRate")
    active_kcal: float | None = Field(None, validation_alias="activeKilocalories")
    body_battery_high: int | None = Field(
        None, validation_alias="bodyBatteryHighestValue"
    )
    body_battery_low: int | None = Field(
        None, validation_alias="bodyBatteryLowestValue"
    )


class Readiness(Measurement):
    day: date
    stats: DailyStats
    sleep_seconds: int | None
    overnight_hrv_ms: float | None


class Sleep(Measurement):
    seconds: int | None = Field(
        None, validation_alias=AliasPath("dailySleepDTO", "sleepTimeSeconds")
    )


class Hrv(Measurement):
    overnight_ms: float | None = Field(
        None, validation_alias=AliasPath("hrvSummary", "lastNightAvg")
    )


@with_config(ConfigDict(extra="allow"))
class NativeStep(TypedDict, total=False):
    """Native Garmin keys. Use stepOrder for step_edits, including repeat children."""

    type: str
    stepOrder: int
    stepType: dict[str, object] | None
    endCondition: dict[str, object] | None
    endConditionValue: float | None
    exerciseName: str | None
    category: str | None
    weightValue: float | None
    weightUnit: dict[str, object] | None
    benchmarkKey: str | None
    benchmarkPercentage: float | None
    description: str | None


@with_config(ConfigDict(extra="allow"))
class NativeNode(NativeStep, total=False):
    numberOfIterations: int | None
    skipLastRestStep: bool | None
    workoutSteps: list[NativeStep] | None


@with_config(ConfigDict(extra="allow"))
class NativeSegment(TypedDict, total=False):
    segmentOrder: int
    sportType: dict[str, object] | None
    workoutSteps: list[NativeNode] | None


class WorkoutDocument(BaseModel):
    """Complete Garmin library record, retaining provider fields and nested data."""

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)
    workoutId: PositiveInt
    workoutName: str
    workoutSegments: list[NativeSegment] | None = Field(
        None, exclude_if=lambda v: v is None
    )


class ScheduledWorkout(Measurement):
    day: date = Field(validation_alias="calendarDate")
    schedule_id: int | None = Field(validation_alias="workoutScheduleId")
    workout_id: int | None = Field(
        None, validation_alias=AliasPath("workout", "workoutId")
    )
    workout_name: str | None = Field(
        None, validation_alias=AliasPath("workout", "workoutName")
    )
    scheduled_name: str | None = Field(None, validation_alias="newName")
    sport: str | None = Field(
        None, validation_alias=AliasPath("workout", "sportType", "sportTypeKey")
    )


class Activity(Measurement):
    activity_id: int = Field(validation_alias="activityId")
    sport: str = Field(
        validation_alias=AliasChoices(
            AliasPath("activityType", "typeKey"),
            AliasPath("activityTypeDTO", "typeKey"),
        )
    )
    start_local: str | None = Field(
        None,
        validation_alias=AliasChoices(
            "startTimeLocal", AliasPath("summaryDTO", "startTimeLocal")
        ),
    )
    duration_seconds: float | None = Field(
        None,
        validation_alias=AliasChoices("duration", AliasPath("summaryDTO", "duration")),
    )
    distance_m: float | None = Field(
        None,
        validation_alias=AliasChoices("distance", AliasPath("summaryDTO", "distance")),
    )
    average_hr_bpm: float | None = Field(
        None,
        validation_alias=AliasChoices(
            "averageHR", AliasPath("summaryDTO", "averageHR")
        ),
    )


class ExerciseCandidate(Measurement):
    """One Garmin recognition candidate, in provider order. No winner inferred."""

    category: str | None = None
    exercise: str | None = Field(
        None, validation_alias=AliasChoices("name", "exerciseName")
    )
    probability: float | None = Field(
        None, description="Garmin confidence as reported, e.g. 100."
    )
    user_corrected: bool | None = Field(None, validation_alias="userCorrected")

    name: str | None = None

    @model_validator(mode="after")
    def label(self) -> Self:
        self.name = exercise_label(self.category, self.exercise)
        return self


class StrengthSet(Measurement):
    set_index: int = Field(
        0, description="Zero-based position in Garmin's sequence, including rests."
    )
    message_index: int | None = Field(None, validation_alias="messageIndex")
    kind: str | None = Field(None, validation_alias="setType")
    repetitions: int | None = Field(
        None, validation_alias=AliasChoices("repetitionCount", "repetitions")
    )
    duration_seconds: float | None = Field(None, validation_alias="duration")
    start_time: str | None = Field(None, validation_alias="startTime")
    weight_g: float | None = Field(
        None,
        validation_alias="weight",
        description="Recorded grams. Zero alone does not establish bodyweight.",
    )
    weight_display_unit: str | None = Field(
        None,
        validation_alias=AliasChoices(
            AliasPath("weightDisplayUnit", "unitKey"), "weightDisplayUnit"
        ),
    )
    bodyweight: bool | None = Field(
        None,
        validation_alias=AliasChoices("isBodyWeight", "isBodyweight", "bodyweight"),
    )
    exercises: list[ExerciseCandidate] | None = None
    user_corrected: bool | None = Field(None, validation_alias="userCorrected")
    workout_step_index: int | None = Field(
        None,
        validation_alias=AliasChoices("wktStepIndex", "workoutStepIndex"),
        description="Raw provider index. Do not assume it equals stepOrder.",
    )

    @field_validator("weight_g")
    @classmethod
    def recorded_weight(cls, value: float | None) -> float | None:
        return value if value is not None and value >= 0 else None

    weight_kg: float | None = None
    rest_seconds: float | None = None

    @model_validator(mode="after")
    def measurements(self) -> Self:
        self.weight_kg = None if self.weight_g is None else self.weight_g / 1000
        self.rest_seconds = (
            self.duration_seconds if self.kind in ("REST", "RECOVERY") else None
        )
        return self


class ExerciseSets(Measurement):
    sets: list[StrengthSet] | None = Field(None, validation_alias="exerciseSets")
    activity_id: int | None = Field(None, validation_alias="activityId")

    @model_validator(mode="after")
    def index_sets(self) -> Self:
        for index, record in enumerate(self.sets or []):
            record.set_index = index
        return self


class WorkoutLink(Measurement):
    workout_id: int | None = Field(
        None,
        validation_alias=AliasChoices(
            "workoutId",
            "associatedWorkoutId",
            AliasPath("metadataDTO", "associatedWorkoutId"),
            AliasPath("metadataDTO", "workoutId"),
            AliasPath("workout", "workoutId"),
        ),
    )
    name: str | None = Field(
        None,
        validation_alias=AliasChoices(
            "workoutName", AliasPath("workout", "workoutName")
        ),
    )


class ActivityDetails(Measurement):
    activity: Activity
    exercise_sets: list[StrengthSet]
    exercise_sets_available: bool | None = None
    associated_workout_id: int | None = None
    linked_workouts: list[WorkoutLink] | None = Field(
        default=None,
        description="Garmin links. Read current templates separately.",
    )


class WeighIn(Measurement):
    day: date = Field(validation_alias="calendarDate")
    weight_g: float | None = Field(None, validation_alias="weight")
    body_fat_percent: float | None = Field(None, validation_alias="bodyFat")
    muscle_mass_g: float | None = Field(None, validation_alias="muscleMass")


class BodyComposition(Measurement):
    measurements: list[WeighIn] = Field(validation_alias="dateWeightList")
