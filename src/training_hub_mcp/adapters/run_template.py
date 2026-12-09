"""Coach-facing workout templates and their Garmin Connect representation."""

from collections.abc import Iterator
from itertools import count
from typing import Annotated, Literal, Self

from fastmcp.exceptions import ToolError
from garminconnect import exercises
from garminconnect.workout import (
    WEIGHT_UNIT_KILOGRAM,
    BaseWorkout,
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
    SpeedTarget,
    StepType,
    WorkoutSegment,
    create_interval_step,
    create_repeat_group,
    create_targeted_interval_step,
)
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PositiveInt,
    model_validator,
)

from training_hub_mcp.adapters.benchmarks import BenchmarkLoad


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


type Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
type PositiveNumber = Annotated[float, Field(gt=0, allow_inf_nan=False)]
type Duration = Annotated[int, Field(ge=1, le=86400)]


_MENU = {
    "Run": "running",
    "Bike": "cycling",
    "Strength": "strength_training",
    "Pool Swim": "swimming",
    "Multisport": "multi_sport",
    "Cardio": "cardio_training",
    "HIIT": "hiit",
    "Yoga": "yoga",
    "Pilates": "pilates",
    "Mobility": "mobility",
    "Custom": "other",
}
_MENU_KEYS = {label.lower().replace(" ", "_"): key for label, key in _MENU.items()}


def normalize_sport(value: object) -> object:
    if isinstance(value, str):
        key = "_".join(value.lower().split())
        return _MENU_KEYS.get(key, key)
    return value


type SportKey = Annotated[
    str,
    Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_ ]{0,63}$"),
    BeforeValidator(normalize_sport),
]


class Pool(Input):
    length: PositiveNumber
    unit: Literal["meter", "yard"] = "meter"

    def unit_info(self) -> dict[str, str | int | float]:
        if self.unit == "yard":
            return {"unitId": 2, "unitKey": "yard", "factor": 91.44}
        return {"unitId": 1, "unitKey": "meter", "factor": 100}


type Stroke = Literal[
    "any_stroke",
    "backstroke",
    "breaststroke",
    "drill",
    "fly",
    "free",
    "individual_medley",
    "mixed",
    "individual_medley_by_round",
    "reverse_individual_medley_by_round",
]
_STROKES: tuple[Stroke, ...] = (
    "any_stroke",
    "backstroke",
    "breaststroke",
    "drill",
    "fly",
    "free",
    "individual_medley",
    "mixed",
    "individual_medley_by_round",
    "reverse_individual_medley_by_round",
)


class WorkoutSport(BaseModel):
    sportTypeId: PositiveInt
    sportTypeKey: str
    displayOrder: int | None = None


class SportCatalog(BaseModel):
    workoutSportTypes: list[WorkoutSport] = Field(min_length=1)

    def menu(self) -> dict[str, str]:
        labels = {key: label for label, key in _MENU.items()}
        return {
            labels.get(s.sportTypeKey, s.sportTypeKey): s.sportTypeKey
            for s in self.workoutSportTypes
        }

    def resolve(self, requested: str) -> WorkoutSport:
        sports = {sport.sportTypeKey: sport for sport in self.workoutSportTypes}
        aliases = {"walking": "other", "hiking": "other", "trail_running": "running"}
        sport = sports.get(requested) or sports.get(aliases.get(requested, ""))
        if sport is None:
            raise ToolError("unsupported_garmin_workout_sport")
        return sport


class RangeTarget(Input):
    """Power in watts, HR in bpm, cadence in steps/min, speed or pace in m/s."""

    unit: Literal["watts", "bpm", "steps_per_minute", "rpm", "speed_mps", "pace_mps"]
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
            "rpm": CadenceTarget,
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
    """End on time, distance, calories, repetitions or a lap-button press."""

    kind: Literal[
        "warmup", "interval", "recovery", "rest", "cooldown", "other", "main"
    ] = "interval"
    seconds: Duration | None = None
    meters: PositiveNumber | None = None
    calories: PositiveInt | None = None
    reps: PositiveInt | None = None
    stroke: Stroke | None = None
    exercise: Name | None = Field(
        default=None, description="Exact Garmin exercise catalog name"
    )
    weight_kg: PositiveNumber | None = Field(
        default=None, description="Exercise load in kg"
    )
    benchmark_load: BenchmarkLoad | None = None
    lap_button: bool = False
    target: RangeTarget | ZoneTarget | CriticalPowerTarget | None = None
    secondary_target: RangeTarget | ZoneTarget | CriticalPowerTarget | None = None
    description: str | None = None

    @model_validator(mode="after")
    def check_ending(self) -> Self:
        if (
            sum(
                v is not None
                for v in (self.seconds, self.meters, self.calories, self.reps)
            )
            + self.lap_button
            != 1
        ):
            raise ValueError("Choose exactly one step ending")
        if self.weight_kg is not None and self.benchmark_load is not None:
            raise ValueError("Choose a fixed weight or a benchmark percentage")
        if self.exercise is not None and exercises.resolve(self.exercise) is None:
            raise ValueError("Unknown Garmin exercise name")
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
            "main": StepType.MAIN,
        }[self.kind]
        step.stepType = {
            "stepTypeId": step_type,
            "stepTypeKey": self.kind,
            "displayOrder": step_type,
        }
        if self.seconds is None:
            if self.meters is not None:
                cid, key, value = ConditionType.DISTANCE, "distance", self.meters
            elif self.reps is not None:
                cid, key, value = ConditionType.REPS, "reps", float(self.reps)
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
        exercise = exercises.resolve(self.exercise) if self.exercise else None
        extra: dict[str, object] = {}
        if exercise:
            extra.update(
                category=exercise["category"], exerciseName=exercise["exercise"]
            )
        if self.stroke is not None:
            stroke_id = _STROKES.index(self.stroke) + 1
            step.strokeType = {
                "strokeTypeId": stroke_id,
                "strokeTypeKey": self.stroke,
                "displayOrder": stroke_id,
            }
        if self.benchmark_load:
            extra.update(
                benchmarkKey=self.benchmark_load.benchmark_key,
                benchmarkPercentage=self.benchmark_load.percentage,
            )
        if self.weight_kg is not None:
            extra.update(
                weightValue=self.weight_kg, weightUnit=dict(WEIGHT_UNIT_KILOGRAM)
            )
        notes = [self.description] if self.description else []
        notes.extend(
            t.note()
            for t in (self.target, self.secondary_target)
            if isinstance(t, CriticalPowerTarget)
        )
        step.description = "\n".join(notes) or None
        return step.model_copy(update=extra)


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


def step_benchmark_keys(steps: list[RunStep | RunRepeat]) -> Iterator[str]:
    for node in steps:
        children = node.steps if isinstance(node, RunRepeat) else [node]
        yield from (
            s.benchmark_load.benchmark_key for s in children if s.benchmark_load
        )


class WorkoutLeg(Input):
    sport: SportKey
    steps: list[RunStep | RunRepeat] = Field(min_length=1)


class CreateWorkoutSpec(Input):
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

    sport: SportKey | None = Field(
        default=None,
        description=(
            "Run (default), Bike, Strength, Pool Swim, Multisport, Cardio, HIIT, "
            "Yoga, Pilates, Mobility, Custom, or a garmin_list_workout_sports key. "
            "Walking/hiking use Custom and trail_running uses Run if absent."
        ),
    )
    pool: Pool | None = None
    transitions: bool | None = None
    segments: list[WorkoutLeg] | None = Field(
        default=None,
        min_length=2,
        description="Ordered sport-specific legs of a Multisport workout.",
    )

    def benchmark_keys(self) -> Iterator[str]:
        groups = (
            [leg.steps for leg in self.segments]
            if self.segments
            else [self.steps or []]
        )
        for group in groups:
            yield from step_benchmark_keys(group)

    def duration(self) -> int:
        steps = (
            [s for leg in self.segments for s in leg.steps]
            if self.segments
            else self.steps or []
        )
        times = [
            s.seconds if isinstance(s, RunStep) else s.timed_seconds() for s in steps
        ]
        if times and all(value is not None for value in times):
            total = sum(value for value in times if value is not None)
            if total < 1 or (
                self.duration_seconds is not None and total != self.duration_seconds
            ):
                raise ValueError("The duration must match the timed steps")
            return total
        if self.duration_seconds is None:
            raise ValueError("Supply an estimated duration_seconds for this workout")
        return self.duration_seconds

    @model_validator(mode="after")
    def check_duration(self) -> Self:
        if self.segments:
            if self.sport not in (None, "multi_sport") or self.steps:
                raise ValueError("Use segments alone for a multi_sport workout")
            if any(leg.sport == "multi_sport" for leg in self.segments):
                raise ValueError("A multisport leg must have an individual sport")
        elif self.transitions is not None:
            raise ValueError("Transitions require a multisport workout")
        elif self.sport == "multi_sport":
            raise ValueError("Supply at least two legs for a multi_sport workout")
        if (
            self.pool is not None
            and self.sport != "swimming"
            and not any(leg.sport == "swimming" for leg in self.segments or [])
        ):
            raise ValueError("Pool settings require a swim workout or leg")
        self.duration()
        return self

    def workout(self, catalog: SportCatalog | None = None) -> BaseWorkout:
        if catalog is None:
            catalog = SportCatalog(
                workoutSportTypes=[
                    WorkoutSport(sportTypeId=1, sportTypeKey="running", displayOrder=1)
                ]
            )
        sport = "multi_sport" if self.segments else self.sport or "running"
        top = catalog.resolve(sport)
        orders = count(1)
        duration = self.duration()
        notes = [self.description] if self.description else []
        legs = (
            [(leg.sport, leg.steps) for leg in self.segments]
            if self.segments
            else [(sport, self.steps or [])]
        )
        segments: list[WorkoutSegment] = []
        for index, (requested, steps) in enumerate(legs, start=1):
            native = catalog.resolve(requested)
            if native.sportTypeKey != requested:
                prefix = f"Leg {index}: " if self.segments else ""
                notes.append(prefix + requested.replace("_", " ").title())
            segments.append(
                WorkoutSegment(
                    segmentOrder=index,
                    sportType=native.model_dump(exclude_none=True),
                    workoutSteps=[s.build(orders) for s in steps]
                    if steps
                    else [create_interval_step(duration, next(orders))],
                )
            )
        workout = BaseWorkout(
            workoutName=self.name,
            sportType=top.model_dump(exclude_none=True),
            description="\n".join(notes) or None,
            estimatedDurationInSecs=duration,
            workoutSegments=segments,
        )

        options: dict[str, object] = {}
        if self.pool:
            options.update(
                poolLength=self.pool.length, poolLengthUnit=self.pool.unit_info()
            )
        if self.transitions is not None:
            options["isSessionTransitionEnabled"] = self.transitions
        return workout.model_copy(update=options)


# Older internal callers use this name for the default running template.
CreateRunSpec = CreateWorkoutSpec
