"""Coach-facing running templates and their Garmin Connect representation."""

from collections.abc import Iterator
from itertools import count
from typing import Annotated, Literal, Self

from garminconnect.workout import (
    CadenceTarget,
    ConditionType,
    CustomHeartRateTarget,
    CustomPowerTarget,
    ExecutableStep,
    HeartRateZoneTarget,
    IntensityTarget,
    PaceTarget,
    PowerZoneTarget,
    RepeatGroup,
    RunningWorkout,
    SpeedTarget,
    StepType,
    WorkoutSegment,
    create_interval_step,
    create_repeat_group,
    create_targeted_interval_step,
)
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


type Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
type PositiveNumber = Annotated[float, Field(gt=0, allow_inf_nan=False)]
type Duration = Annotated[int, Field(ge=1, le=86400)]


class RangeTarget(Input):
    """Power in watts, HR in bpm, cadence in steps/min, speed or pace in m/s."""

    unit: Literal["watts", "bpm", "steps_per_minute", "speed_mps", "pace_mps"]
    low: PositiveNumber
    high: PositiveNumber

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.low > self.high:
            raise ValueError("Target low must be at most high")
        return self

    def target(self) -> IntensityTarget:
        cls = {
            "watts": CustomPowerTarget,
            "bpm": CustomHeartRateTarget,
            "steps_per_minute": CadenceTarget,
            "speed_mps": SpeedTarget,
            "pace_mps": PaceTarget,
        }[self.unit]
        return cls(lower_limit=self.low, upper_limit=self.high)


class CriticalPowerTarget(Input):
    """Percentages of a known Stryd critical power, written as fixed Garmin watts."""

    unit: Literal["percent_cp"]
    critical_power_watts: PositiveInt
    low: PositiveNumber
    high: PositiveNumber

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.low > self.high:
            raise ValueError("Target low must be at most high")
        return self

    def target(self) -> CustomPowerTarget:
        return CustomPowerTarget(
            lower_limit=round(self.critical_power_watts * self.low / 100),
            upper_limit=round(self.critical_power_watts * self.high / 100),
        )

    def note(self) -> str:
        return f"{self.low:g}-{self.high:g}% of {self.critical_power_watts} W CP"


class ZoneTarget(Input):
    unit: Literal["power_zone", "heart_rate_zone"]
    zone: PositiveInt

    def target(self) -> PowerZoneTarget | HeartRateZoneTarget:
        cls = PowerZoneTarget if self.unit == "power_zone" else HeartRateZoneTarget
        return cls(zone_number=self.zone)


class RunStep(Input):
    """Exactly one ending: seconds, meters, calories, or an open lap-button step."""

    kind: Literal["warmup", "interval", "recovery", "rest", "cooldown", "other"] = (
        "interval"
    )
    seconds: Duration | None = None
    meters: PositiveNumber | None = None
    calories: PositiveInt | None = None
    lap_button: bool = False
    target: RangeTarget | ZoneTarget | CriticalPowerTarget | None = None
    secondary_target: RangeTarget | ZoneTarget | CriticalPowerTarget | None = None
    description: str | None = None

    @model_validator(mode="after")
    def check_ending(self) -> Self:
        if (
            sum(v is not None for v in (self.seconds, self.meters, self.calories))
            + self.lap_button
            != 1
        ):
            raise ValueError("Choose exactly one step ending")
        return self

    def build(self, orders: Iterator[int]) -> ExecutableStep:
        step = create_targeted_interval_step(
            self.seconds or 0,
            next(orders),
            self.target.target() if self.target else None,
            self.secondary_target.target() if self.secondary_target else None,
        )
        step_type = {
            "warmup": StepType.WARMUP,
            "interval": StepType.INTERVAL,
            "rest": StepType.REST,
            "recovery": StepType.RECOVERY,
            "cooldown": StepType.COOLDOWN,
            "other": StepType.OTHER,
        }[self.kind]
        step.stepType = {
            "stepTypeId": step_type,
            "stepTypeKey": self.kind,
            "displayOrder": step_type,
        }
        if self.seconds is None:
            if self.meters is not None:
                cid, key, value = ConditionType.DISTANCE, "distance", self.meters
            elif self.calories is not None:
                cid, key, value = (
                    ConditionType.CALORIES,
                    "calories",
                    float(self.calories),
                )
            else:
                cid, key, value = ConditionType.LAP_BUTTON, "lap.button", None
            step.endCondition = {"conditionTypeId": cid, "conditionTypeKey": key}
            step.endConditionValue = value
        notes = [self.description] if self.description else []
        notes.extend(
            t.note()
            for t in (self.target, self.secondary_target)
            if isinstance(t, CriticalPowerTarget)
        )
        step.description = "\n".join(notes) or None
        return step


class RunRepeat(Input):
    """Repeat the ordered steps; optionally skip the last recovery/rest."""

    repetitions: PositiveInt
    steps: list[RunStep] = Field(min_length=1)
    skip_last_rest: bool = False

    @model_validator(mode="after")
    def check_final_rest(self) -> Self:
        if self.skip_last_rest and self.steps[-1].kind not in ("rest", "recovery"):
            raise ValueError("skip_last_rest requires a final rest or recovery step")
        return self

    def build(self, orders: Iterator[int]) -> RepeatGroup:
        order = next(orders)
        return create_repeat_group(
            self.repetitions,
            [s.build(orders) for s in self.steps],
            order,
            self.skip_last_rest,
        )

    def timed_seconds(self) -> int | None:
        if any(s.seconds is None for s in self.steps):
            return None
        total = sum(s.seconds or 0 for s in self.steps) * self.repetitions
        return total - (self.steps[-1].seconds or 0) if self.skip_last_rest else total


class CreateRunSpec(Input):
    """Use steps for structure and description for the original coaching notes.

    For timed steps the total is calculated. Supply duration_seconds as an
    estimate for distance, calorie or open steps. For a simple run supply
    just name and duration_seconds. Use percent_cp with a known
    critical_power_watts baseline, or preserve the percentage in notes.
    """

    name: Name
    duration_seconds: Duration | None = None
    description: str | None = None
    steps: list[RunStep | RunRepeat] | None = Field(default=None, min_length=1)

    def duration(self) -> int:
        times = [
            s.seconds if isinstance(s, RunStep) else s.timed_seconds()
            for s in self.steps or []
        ]
        if times and all(value is not None for value in times):
            total = sum(value for value in times if value is not None)
            if total < 1 or (
                self.duration_seconds is not None and total != self.duration_seconds
            ):
                raise ValueError("The duration must match the timed steps")
            return total
        if self.duration_seconds is None:
            raise ValueError("Supply an estimated duration_seconds for this run")
        return self.duration_seconds

    @model_validator(mode="after")
    def check_duration(self) -> Self:
        self.duration()
        return self

    def workout(self) -> RunningWorkout:
        orders = count(1)
        duration = self.duration()
        steps: list[ExecutableStep | RepeatGroup] = (
            [s.build(orders) for s in self.steps]
            if self.steps
            else [create_interval_step(duration, 1)]
        )
        return RunningWorkout(
            workoutName=self.name,
            description=self.description,
            estimatedDurationInSecs=duration,
            workoutSegments=[
                WorkoutSegment(
                    segmentOrder=1,
                    sportType={"sportTypeId": 1, "sportTypeKey": "running"},
                    workoutSteps=steps,
                )
            ],
        )
