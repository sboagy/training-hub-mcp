"""External MCP client and short-lived fixture issuer for Compose acceptance."""

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from training_hub_mcp.server import FIXTURE_AUDIENCE, FIXTURE_ISSUER, READ_SCOPE
from training_hub_mcp.tools.calendar import BENCHMARK_SCOPE, WRITE_SCOPE


def issue(directory: Path) -> None:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    (directory / "issuer.pem").write_bytes(public)
    (directory / "issuer.pem").chmod(0o644)
    claims: dict[str, object] = {
        "iss": FIXTURE_ISSUER,
        "aud": FIXTURE_AUDIENCE,
        "sub": "fixture",
        "scope": READ_SCOPE,
        "exp": datetime.now(UTC) + timedelta(minutes=20),
    }
    variants: dict[str, dict[str, object]] = {
        "token": {},
        "writer": {"scope": f"{READ_SCOPE} {WRITE_SCOPE} {BENCHMARK_SCOPE}"},
        "audience": {"aud": "other"},
        "issuer": {"iss": "other"},
        "expired": {"exp": 1},
        "scope": {"scope": "other"},
    }
    for name, overrides in variants.items():
        (directory / name).write_text(
            jwt.encode(claims | overrides, private, algorithm="RS256")
        )


async def probe(origin: str, token_path: Path) -> None:
    token = await asyncio.to_thread(token_path.read_text)
    url = origin + "/mcp"
    async with httpx.AsyncClient() as http:
        for headers in ({}, {"Authorization": "Bearer invalid"}):
            reply = await http.post(url, headers=headers)
            assert reply.status_code == 401
            assert "bearer" in reply.headers["www-authenticate"].lower()
        for name in ("audience", "issuer", "expired", "scope"):
            invalid_token = await asyncio.to_thread(
                token_path.with_name(name).read_text
            )
            denied = await http.post(
                url, headers={"Authorization": "Bearer " + invalid_token}
            )
            assert denied.status_code in (401, 403)
        bad_host = await http.post(
            url,
            headers={"Host": "untrusted.invalid", "Authorization": "Bearer " + token},
        )
        assert bad_host.status_code in (400, 403, 421)
    transport = StreamableHttpTransport(
        url, headers={"Authorization": "Bearer " + token}
    )
    async with Client(transport) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        expected: dict[str, set[str]] = {
            "cronometer_get_daily_nutrition": {
                "start_date",
                "end_date",
                "force_refresh",
            },
            "cronometer_get_biometrics": {
                "start_date",
                "end_date",
                "force_refresh",
                "metric",
                "unit",
                "above",
                "latest_only",
            },
            "garmin_list_due_runs": set(),
            "garmin_list_calendar_events": {"start_date", "end_date"},
            "garmin_get_calendar_event": {"event_id"},
            "garmin_get_primary_event": set(),
            "garmin_list_workout_sports": set(),
            "garmin_list_strength_benchmarks": set(),
            "garmin_search_strength_exercises": {
                "name",
                "category",
                "equipment",
                "muscle_group",
                "start",
                "limit",
            },
            "garmin_get_workout_step_schema": {"sport"},
            "garmin_get_strength_prescription": {"workout_id", "version"},
            "list_workout_handoffs": set(),
            "garmin_get_workout_template": {"workout_id"},
            "garmin_list_workout_templates": {"start", "limit"},
            "garmin_get_calendar": {"start_date", "end_date"},
            "garmin_get_daily_readiness": {"date_ymd"},
            "garmin_list_activities": {"start_date", "end_date", "sport_type"},
            "garmin_get_activity_details": {"activity_id"},
            "garmin_get_body_composition": {"start_date", "end_date"},
        }
        assert {
            name: set(t.input_schema["properties"]) for name, t in tools.items()
        } == expected
        result = await client.call_tool(
            "garmin_get_daily_readiness", {"date_ymd": "2000-01-02"}
        )
        assert result.structured_content is not None
        assert result.structured_content["sleep_seconds"] == 27000
        assert result.structured_content["stats"]["active_kcal"] == 125
        due = await client.call_tool("garmin_list_due_runs", {})
        assert due.structured_content == {"result": []}
        interval = {"start_date": "2000-01-02", "end_date": "2000-01-02"}
        nutrition = await client.call_tool("cronometer_get_daily_nutrition", interval)
        assert nutrition.structured_content is not None
        assert nutrition.structured_content["result"][0]["kcal"] == 1800
        assert nutrition.structured_content["result"][0]["fiber_g"] is None
        biometrics = await client.call_tool("cronometer_get_biometrics", interval)
        assert biometrics.structured_content is not None
        assert biometrics.structured_content["result"][0]["unit"] == "bpm"
        calendar = await client.call_tool("garmin_get_calendar", interval)
        assert calendar.structured_content is not None
        assert calendar.structured_content["result"] == [
            {
                "day": "2000-01-02",
                "schedule_id": 12,
                "workout_id": 4,
                "workout_name": "Example workout",
                "scheduled_name": None,
                "sport": "running",
            }
        ]
        listed = await client.call_tool("garmin_list_activities", interval)
        assert listed.structured_content is not None
        assert listed.structured_content["result"][0]["activity_id"] == 1
        details = await client.call_tool(
            "garmin_get_activity_details", {"activity_id": 1}
        )
        assert details.structured_content is not None
        assert details.structured_content["exercise_sets"][0]["repetitions"] == 8
        body = await client.call_tool("garmin_get_body_composition", interval)
        assert body.structured_content is not None
        assert body.structured_content["measurements"][0]["weight_g"] == 70000
        invalid = await client.call_tool(
            "garmin_get_daily_readiness",
            {"date_ymd": "synthetic-secret-marker"},
            raise_on_error=False,
        )
        assert invalid.is_error
        assert "synthetic-secret-marker" not in str(invalid.content)
        denied_write = await client.call_tool(
            "garmin_delete_scheduled_workout", {"schedule_id": 12}, raise_on_error=False
        )
        assert denied_write.is_error
    await calendar_cycle(url, token_path.with_name("writer"))
    print("Authenticated MCP discovery, tool call and rejection checks passed.")


async def calendar_cycle(url: str, token_path: Path) -> None:
    token = await asyncio.to_thread(token_path.read_text)
    transport = StreamableHttpTransport(
        url, headers={"Authorization": "Bearer " + token}
    )
    async with Client(transport) as client:
        monday, tuesday, friday = "2000-01-03", "2000-01-04", "2000-01-07"

        async def entries() -> dict[int, str]:
            result = await client.call_tool(
                "garmin_get_calendar", {"start_date": monday, "end_date": friday}
            )
            assert result.structured_content is not None
            return {
                row["schedule_id"]: row["day"]
                for row in result.structured_content["result"]
            }

        create = {
            "date_ymd": monday,
            "workout_spec": {"name": "Fixture run", "duration_seconds": 300},
            "request_id": str(uuid4()),
        }
        created = await client.call_tool("garmin_create_and_schedule_workout", create)
        assert created.structured_content is not None
        first = created.structured_content["schedule_id"]
        template = created.structured_content["workout_id"]
        retry = await client.call_tool("garmin_create_and_schedule_workout", create)
        assert retry.structured_content == created.structured_content

        async def schedule_friday() -> int:
            result = await client.call_tool(
                "garmin_schedule_workout",
                {
                    "date_ymd": friday,
                    "workout_id": template,
                    "request_id": str(uuid4()),
                },
            )
            assert result.structured_content is not None
            assert result.structured_content["workout_id"] == template
            return int(result.structured_content["schedule_id"])

        second = await schedule_friday()
        assert first != second
        assert await entries() == {first: monday, second: friday}
        edit = {
            "schedule_id": first,
            "date_ymd": monday,
            "request_id": str(uuid4()),
            "workout_spec": {"name": "Fixture extended", "duration_seconds": 420},
        }
        preview = await client.call_tool("garmin_edit_scheduled_workout", edit)
        assert preview.structured_content is not None
        assert preview.structured_content["other_tracked_dates"] == [friday]
        assert await entries() == {first: monday, second: friday}
        applied = await client.call_tool(
            "garmin_edit_scheduled_workout", edit | {"apply_to": "confirmed_date_copy"}
        )
        assert applied.structured_content is not None
        replacement = applied.structured_content["schedule_id"]
        assert replacement != first
        assert applied.structured_content["workout_id"] != template
        first = replacement
        assert await entries() == {first: monday, second: friday}
        await client.call_tool(
            "garmin_reschedule_workout", {"schedule_id": first, "date_ymd": tuesday}
        )
        assert await entries() == {first: tuesday, second: friday}
        await client.call_tool(
            "garmin_delete_scheduled_workout", {"schedule_id": first}
        )
        assert await entries() == {second: friday}
        await client.call_tool(
            "garmin_delete_scheduled_workout", {"schedule_id": second}
        )
        assert await entries() == {}
        # With every occurrence gone, scheduling again proves the template survived.
        last = await schedule_friday()
        await client.call_tool("garmin_delete_scheduled_workout", {"schedule_id": last})
        assert await entries() == {}
        await structured_templates(client)
        await all_sports_and_benchmarks(client)
        await calendar_event_cycle(client)
        await handoff_cycle(client)


async def structured_templates(client: Client[StreamableHttpTransport]) -> None:
    spec = {
        "name": "Fixture intervals",
        "description": "Full instructions",
        "steps": [
            {"kind": "warmup", "seconds": 90},
            {
                "repetitions": 2,
                "steps": [
                    {
                        "seconds": 30,
                        "description": "Form cue",
                        "target": {"unit": "watts", "low": 110, "high": 130},
                    },
                    {"kind": "recovery", "seconds": 60},
                ],
            },
        ],
    }
    args = {"workout_spec": spec, "request_id": str(uuid4())}
    created = await client.call_tool("garmin_create_workout_template", args)
    assert created.structured_content is not None
    wid = created.structured_content["workout_id"]
    retry = await client.call_tool("garmin_create_workout_template", args)
    assert retry.structured_content == created.structured_content
    page = await client.call_tool("garmin_list_workout_templates", {})
    assert page.structured_content is not None
    assert any(w["workoutId"] == wid for w in page.structured_content["result"])
    scheduled = await client.call_tool(
        "garmin_create_and_schedule_workout",
        {"workout_spec": spec, "request_id": str(uuid4()), "date_ymd": "2000-01-05"},
    )
    assert scheduled.structured_content is not None
    for template_id in (wid, scheduled.structured_content["workout_id"]):
        result = await client.call_tool(
            "garmin_get_workout_template", {"workout_id": template_id}
        )
        doc = result.structured_content
        assert doc is not None and doc["description"] == "Full instructions"
        assert doc["estimatedDurationInSecs"] == 270
        group = doc["workoutSegments"][0]["workoutSteps"][1]
        assert group["numberOfIterations"] == 2
        interval = group["workoutSteps"][0]
        assert interval["description"] == "Form cue"
        assert (interval["targetValueOne"], interval["targetValueTwo"]) == (110, 130)
    changed = await client.call_tool(
        "garmin_edit_workout_template",
        {
            "workout_id": wid,
            "workout_spec": {
                "step_edits": [{"step_order": 3, "seconds": 45, "target": None}]
            },
            "request_id": str(uuid4()),
        },
    )
    assert changed.structured_content == {"workout_id": wid}
    reread = await client.call_tool("garmin_get_workout_template", {"workout_id": wid})
    doc = reread.structured_content
    assert doc is not None and doc["estimatedDurationInSecs"] == 300
    interval = doc["workoutSegments"][0]["workoutSteps"][1]["workoutSteps"][0]
    assert interval["description"] == "Form cue"
    assert interval["targetValueOne"] is None
    await client.call_tool(
        "garmin_delete_scheduled_workout",
        {"schedule_id": scheduled.structured_content["schedule_id"]},
    )


async def calendar_event_cycle(client: Client[StreamableHttpTransport]) -> None:
    args = {
        "request_id": str(uuid4()),
        "event": {
            "name": "Fixture 10K",
            "day": "2000-01-09",
            "distance": {"value": 10, "unit": "kilometer"},
            "sport": "running",
            "race": True,
            "primary": True,
            "goal_time_seconds": 3000,
        },
    }
    created = (
        await client.call_tool("garmin_create_calendar_event", args)
    ).structured_content
    assert created and created["eventName"] == "Fixture 10K"
    assert (
        await client.call_tool("garmin_create_calendar_event", args)
    ).structured_content == created
    ref = {"event_id": created["id"]}
    assert (
        await client.call_tool("garmin_get_calendar_event", ref)
    ).structured_content == created
    assert (await client.call_tool("garmin_get_primary_event", {})).structured_content
    edited = (
        await client.call_tool(
            "garmin_edit_calendar_event",
            ref | {"changes": {"day": "2000-01-10", "note": "Fixture note"}},
        )
    ).structured_content
    assert (
        edited
        and edited["date"] == "2000-01-10"
        and edited["completionTarget"]["value"] == 10
    )
    query = {"start_date": "2000-01-10", "end_date": "2000-01-10"}
    assert (
        await client.call_tool("garmin_list_calendar_events", query)
    ).structured_content == {"result": [edited]}
    await client.call_tool("garmin_delete_calendar_event", ref)
    assert (
        await client.call_tool("garmin_list_calendar_events", query)
    ).structured_content == {"result": []}


async def all_sports_and_benchmarks(client: Client[StreamableHttpTransport]) -> None:
    menu = await client.call_tool("garmin_list_workout_sports", {})
    catalog = menu.structured_content
    assert catalog is not None and len(catalog) == 11
    for label, sport in catalog.items():
        spec: dict[str, object] = {
            "name": "Fixture workout",
            "sport": label,
            "duration_seconds": 60,
        }
        if label == "Multisport":
            spec["segments"] = [
                {"sport": "Bike", "steps": [{"seconds": 40}]},
                {"sport": "Run", "steps": [{"seconds": 20}]},
            ]
        elif label == "Strength":
            spec["steps"] = [
                {
                    "reps": 5,
                    "exercise": "Barbell Back Squat",
                    "benchmark_load": {
                        "benchmark_key": "BARBELL_BACK_SQUAT",
                        "percentage": 70,
                    },
                }
            ]
        create = await client.call_tool(
            "garmin_create_workout_template",
            {"workout_spec": spec, "request_id": str(uuid4())},
        )
        assert create.structured_content
        ref = create.structured_content
        await client.call_tool(
            "garmin_edit_workout_template",
            ref
            | {"workout_spec": {"description": "Revised"}, "request_id": str(uuid4())},
        )
        read = await client.call_tool("garmin_get_workout_template", ref)
        assert (
            read.structured_content
            and read.structured_content["sportType"]["sportTypeKey"] == sport
        )
        assert read.structured_content["description"] == "Revised"
        await client.call_tool("garmin_delete_workout_template", ref)
        gone = await client.call_tool(
            "garmin_get_workout_template", ref, raise_on_error=False
        )
        assert gone.is_error

    key = {"benchmark_key": "BARBELL_ROW"}
    for weight in (40, 45):
        saved = await client.call_tool(
            "garmin_set_strength_benchmark",
            key | {"value": {"weight": weight, "unit": "pound", "reps": 1}},
        )
        assert (
            saved.structured_content and saved.structured_content["oneRepMax"] == weight
        )
    deleted = await client.call_tool("garmin_clear_strength_benchmark", key)
    assert (
        deleted.structured_content and deleted.structured_content["oneRepMax"] is None
    )
    read = await client.call_tool("garmin_list_strength_benchmarks", {})
    assert read.structured_content and any(
        b["benchmarkKey"] == "BARBELL_ROW" and b.get("id") is None
        for b in read.structured_content["result"]
    )


async def handoff_cycle(client: Client[StreamableHttpTransport]) -> None:
    occurrence = str(uuid4())
    day = (datetime.now(UTC) + timedelta(days=1)).date().isoformat()
    result = await client.call_tool(
        "garmin_schedule_workout",
        {"date_ymd": day, "workout_id": 4, "request_id": occurrence},
    )
    assert result.structured_content is not None
    sid = result.structured_content["schedule_id"]
    args = {"occurrence_id": occurrence}
    prepared = await client.call_tool("prepare_stryd_handoff", args)
    data = prepared.structured_content
    assert data is not None
    retry = await client.call_tool("prepare_stryd_handoff", args)
    assert retry.structured_content == data
    report = args | {
        "request_id": data["request_id"],
        "stryd_id": "fixture-destination",
    }
    denied = await client.call_tool(
        "record_stryd_handoff", report | {"from_plan": True}, raise_on_error=False
    )
    assert denied.is_error
    await client.call_tool("record_stryd_handoff", report | {"from_plan": False})
    checked = await client.call_tool("prepare_stryd_handoff", args)
    assert checked.structured_content is not None
    assert checked.structured_content["reported_stryd_id"] == "fixture-destination"
    outstanding = await client.call_tool("list_workout_handoffs")
    assert outstanding.structured_content is not None
    (row,) = outstanding.structured_content["result"]
    assert row["occurrence_id"] == occurrence
    assert row["original_schedule_id"] == sid
    assert row["reported_stryd_id"] == "fixture-destination"
    calendar = await client.call_tool(
        "garmin_get_calendar", {"start_date": day, "end_date": day}
    )
    assert calendar.structured_content is not None
    assert [row["schedule_id"] for row in calendar.structured_content["result"]] == [
        sid
    ]

    observed = await client.call_tool("reconcile_workout_handoff", args)
    assert observed.structured_content is not None
    assert observed.structured_content["stage"] == "promoting"
    assert observed.structured_content["mirror_status"] == "waiting"
    denied = await client.call_tool(
        "resolve_workout_handoff",
        args | {"outcome": "cancelled", "owner_confirmed": False},
        raise_on_error=False,
    )
    assert denied.is_error
    closed = await client.call_tool(
        "resolve_workout_handoff",
        args | {"outcome": "cancelled", "owner_confirmed": True},
    )
    assert closed.structured_content is not None
    assert closed.structured_content["stage"] == "cancelled"
    empty = await client.call_tool("list_workout_handoffs")
    assert empty.structured_content == {"result": []}


if __name__ == "__main__":
    if sys.argv[1] == "issue":
        issue(Path(sys.argv[2]))
    else:
        asyncio.run(probe(sys.argv[2], Path(sys.argv[3])))
