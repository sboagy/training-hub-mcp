"""Allowlisted Garmin fields. Missing measurements remain null."""

from datetime import date

from pydantic import AliasChoices, AliasPath, BaseModel, ConfigDict, Field, PositiveInt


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


class WorkoutDocument(BaseModel):
    """Complete Garmin library record, retaining provider fields and nested data."""

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)
    workoutId: PositiveInt
    workoutName: str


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


class StrengthSet(Measurement):
    kind: str | None = Field(None, validation_alias="setType")
    repetitions: int | None = None
    duration_seconds: float | None = Field(None, validation_alias="duration")


class ExerciseSets(Measurement):
    sets: list[StrengthSet] = Field(validation_alias="exerciseSets")


class ActivityDetails(Measurement):
    activity: Activity
    exercise_sets: list[StrengthSet]


class WeighIn(Measurement):
    day: date = Field(validation_alias="calendarDate")
    weight_g: float | None = Field(None, validation_alias="weight")
    body_fat_percent: float | None = Field(None, validation_alias="bodyFat")
    muscle_mass_g: float | None = Field(None, validation_alias="muscleMass")


class BodyComposition(Measurement):
    measurements: list[WeighIn] = Field(validation_alias="dateWeightList")
