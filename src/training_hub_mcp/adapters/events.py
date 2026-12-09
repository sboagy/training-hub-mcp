"""Read and manage Garmin Connect calendar events and races."""

from copy import deepcopy
from datetime import date
from hashlib import sha256
from typing import Annotated, Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastmcp.exceptions import ToolError
from garminconnect.exceptions import GarminConnectNotFoundError
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    JsonValue,
    PositiveInt,
    TypeAdapter,
    field_validator,
    model_validator,
)

from training_hub_mcp.adapters.garmin import GarminClient
from training_hub_mcp.state import CalendarState

type Document = dict[str, JsonValue]
_JSON = TypeAdapter(Document)


class CalendarEvent(BaseModel):
    """Complete Garmin event, including provider-specific race and goal details."""

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)
    id: PositiveInt
    eventName: str
    date: date


class EventInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Distance(EventInput):
    value: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    unit: Literal["meter", "kilometer", "yard", "mile"]


class LocalStart(EventInput):
    time: Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
    timezone: str

    @field_validator("timezone")
    @classmethod
    def check_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Use an IANA time zone") from exc
        return value


type EventName = Annotated[str, Field(pattern=r"\S")]


class EventFields(EventInput):
    sport: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")] | None = None
    race: bool | None = None
    primary: bool | None = None
    start: LocalStart | None = None
    distance: Distance | None = None
    goal_time_seconds: PositiveInt | None = None
    location: str | None = None
    url: HttpUrl | None = None
    note: str | None = None


class NewEvent(EventFields):
    name: EventName
    day: date


class EventChanges(EventFields):
    """Omit unchanged fields. Clear optional data with null."""

    name: EventName | None = None
    day: date | None = None

    @model_validator(mode="after")
    def check_changes(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Supply at least one change")
        for field in self.model_fields_set & {"name", "day", "race", "primary"}:
            if getattr(self, field) is None:
                raise ValueError("A name, date or flag cannot be cleared")
        return self


def event_body(spec: NewEvent | EventChanges, original: Document) -> Document:
    body = deepcopy(original)
    fields = spec.model_fields_set
    basic: Document = {
        "eventName": spec.name,
        "date": spec.day.isoformat() if spec.day else None,
        "location": spec.location,
        "note": spec.note,
        "url": str(spec.url) if spec.url else None,
        "eventType": spec.sport,
        "race": spec.race,
        "eventTimeLocal": {
            "startTimeHhMm": spec.start.time,
            "timeZoneId": spec.start.timezone,
        }
        if spec.start
        else None,
        "completionTarget": {
            "value": spec.distance.value,
            "unit": spec.distance.unit,
            "unitType": "distance",
        }
        if spec.distance
        else None,
    }
    names = {
        "eventName": "name",
        "date": "day",
        "eventType": "sport",
        "eventTimeLocal": "start",
        "completionTarget": "distance",
    }
    body.update({k: v for k, v in basic.items() if names.get(k, k) in fields})
    if fields & {"primary", "goal_time_seconds"}:
        customization = body.get("eventCustomization")
        if customization is None:
            customization = {}
        if not isinstance(customization, dict):
            raise ToolError("unsupported_event_customization")
        if "primary" in fields:
            customization["isPrimaryEvent"] = spec.primary
        if "goal_time_seconds" in fields:
            customization["customGoal"] = (
                {"value": spec.goal_time_seconds, "unit": "second", "unitType": "time"}
                if spec.goal_time_seconds
                else None
            )
        body["eventCustomization"] = customization
    return body


def get_event(client: GarminClient, event_id: int) -> CalendarEvent:
    result = CalendarEvent.model_validate(client.get_calendar_event(event_id))
    if result.id != event_id:
        raise ToolError("event_id_mismatch")
    return result


def list_events(client: GarminClient, start: date, end: date) -> list[CalendarEvent]:
    return TypeAdapter(list[CalendarEvent]).validate_python(
        client.get_calendar_events(start.isoformat(), end.isoformat())
    )


def primary_event(client: GarminClient) -> CalendarEvent | None:
    raw = client.get_primary_event()
    return None if raw is None else CalendarEvent.model_validate(raw)


class EventIdentity(BaseModel):
    id: PositiveInt


def create_event(
    client: GarminClient, state: CalendarState, request: UUID, spec: NewEvent
) -> CalendarEvent:
    body = event_body(spec, {})
    intent = sha256(_JSON.dump_json(body)).hexdigest()
    event_id = state.reserve_event(request, intent)
    if event_id is None:
        raw = client.create_calendar_event(body)
        event_id = EventIdentity.model_validate(raw).id
        state.record_event(request, event_id)
    return get_event(client, event_id)


def edit_event(
    client: GarminClient, event_id: int, spec: EventChanges
) -> CalendarEvent:
    record = get_event(client, event_id)
    before = _JSON.validate_python(record.model_dump(mode="json"))
    after = event_body(spec, before)
    if after == before:
        return record
    client.update_calendar_event(event_id, after)
    return get_event(client, event_id)


def delete_event(client: GarminClient, event_id: int) -> None:
    try:
        client.delete_calendar_event(event_id)
    except GarminConnectNotFoundError:
        return
    try:
        get_event(client, event_id)
    except GarminConnectNotFoundError:
        return
    raise ToolError("event_deletion_unconfirmed")
