"""Contracts for owner-exported nutrition data. All example records are synthetic."""

import secrets
from datetime import date, time
from io import StringIO
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

from training_hub_mcp.adapters.cronometer import CronometerAdapter
from training_hub_mcp.config import Settings
from training_hub_mcp.server import create_server

DAY = date(2000, 1, 2)
HEADER = "Date,Group,Energy (kcal),Protein (g),Carbs (g),Fat (g),Fiber (g)"


def adapter(text: str) -> CronometerAdapter:
    return CronometerAdapter(lambda _: StringIO(text))


@pytest.mark.asyncio
async def test_daily_totals_and_macro_units() -> None:
    source = adapter(
        f"\ufeff{HEADER},Net Carbs (g)\r\n"
        "2000-01-01,Total,400,10,40,15,3,37\r\n"
        '2000-01-02,"Dinner, late",200,10,30,5,2,28\r\n'
        "2000-01-02,Total,410,0,60,12.5,,55\r\n"
    )
    records = await source.nutrition(DAY, DAY)
    assert [record.model_dump() for record in records] == [
        dict(day=DAY, kcal=410, protein_g=0, carbs_g=60, fat_g=12.5, fiber_g=None)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "csv_text",
    [
        HEADER.replace("Energy (kcal)", "Energy (kJ)"),
        HEADER.replace("Carbs (g)", "Net Carbs (g)"),
        HEADER + ",Fat (g)",
        HEADER + "\n2000-01-02,Total,11,2,3,4",
        HEADER + "\n2000-01-02,Total,NaN,2,3,4,5",
        HEADER + "\n2000-01-02,Total,PRIVATE,2,3,4,5",
        HEADER + "\n2000-01-02,Breakfast,11,2,3,4,5",
        HEADER + "\n2000-01-02,Total,11,2,3,4,5" * 2,
        "Day,Time,Group,Food Name,Amount,Category",
    ],
)
async def test_schema_drift_returns_safe_failure(csv_text: str) -> None:
    source = adapter(csv_text)
    with pytest.raises(ToolError, match=r"^provider_unavailable$"):
        await source.nutrition(DAY, DAY)


@pytest.mark.asyncio
async def test_biometrics_preserve_entries_times_and_units() -> None:
    source = adapter(
        "Day,Time,Group,Metric,Unit,Amount\n"
        '2000-01-02,12:04 AM,,"Example, first",lbs,120.5\n'
        "2000-01-02,23:04,,Example,kg,0\n"
        "2000-01-02,,,Example,,\n"
        "2000-01-04,,,Example,kg,44\n"
    )
    records = await source.biometrics(DAY, DAY)
    assert [(r.recorded_time, r.metric, r.unit, r.amount) for r in records] == [
        (time(0, 4), "Example, first", "lbs", 120.5),
        (time(23, 4), "Example", "kg", 0),
        (None, "Example", None, None),
    ]


@pytest.mark.asyncio
async def test_header_only_exports() -> None:
    assert await adapter(HEADER).nutrition(DAY, DAY) == []
    assert await adapter("Day,Metric,Unit,Amount").biometrics(DAY, DAY) == []


@pytest.mark.asyncio
async def test_reads_new_export_after_replacement(tmp_path: Path) -> None:
    source = CronometerAdapter.from_directory(tmp_path)
    with pytest.raises(ToolError, match=r"^provider_unavailable$"):
        await source.nutrition(DAY, DAY)
    daily_file = tmp_path / "dailysummary.csv"
    daily_file.write_text(f"{HEADER}\n2000-01-02,Total,400,10,40,15,3")
    first = await source.nutrition(DAY, DAY)
    assert first[0].kcal == 400
    replacement = tmp_path / "replacement"
    replacement.write_text(HEADER)
    replacement.replace(daily_file)
    assert await source.nutrition(DAY, DAY) == []
    (tmp_path / "biometrics.csv").write_text(
        "Day,Metric,Unit,Amount\n2000-01-02,Pulse,bpm,60"
    )
    biometric = await source.biometrics(DAY, DAY)
    assert biometric[0].amount == 60


@pytest.mark.parametrize(
    "directory, mode", [("relative", "local"), ("/fixture", "fixture-jwt")]
)
def test_export_source_is_operator_selected(
    directory: str, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MCP_AUTH_MODE", mode)
    monkeypatch.setenv("GARMIN_SOURCE", "synthetic")
    if mode == "fixture-jwt":
        monkeypatch.setenv("MCP_FIXTURE_PUBLIC_KEY", "/fixture.pem")
    else:
        monkeypatch.setenv("MCP_BEARER_TOKEN", secrets.token_hex(32))
    monkeypatch.setenv("CRONOMETER_EXPORT_DIR", directory)
    with pytest.raises(ValidationError, match="Cronometer exports"):
        Settings()


@pytest.mark.asyncio
async def test_local_mcp_export_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MCP_AUTH_MODE", "local")
    monkeypatch.setenv("MCP_BEARER_TOKEN", secrets.token_hex(32))
    monkeypatch.delenv("CRONOMETER_EXPORT_DIR", raising=False)
    async with Client(create_server(Settings())) as disabled:
        assert "cronometer_get_daily_nutrition" not in {
            t.name for t in await disabled.list_tools()
        }
    monkeypatch.setenv("CRONOMETER_EXPORT_DIR", str(tmp_path))
    (tmp_path / "dailysummary.csv").write_text(
        f"{HEADER}\n2000-01-02,Total,400,10,40,15,3"
    )
    async with Client(create_server(Settings())) as enabled:
        result = await enabled.call_tool(
            "cronometer_get_daily_nutrition",
            {"start_date": DAY.isoformat(), "end_date": DAY.isoformat()},
        )
        assert result.structured_content is not None
        assert result.structured_content["result"][0]["protein_g"] == 10
        invalid = await enabled.call_tool(
            "cronometer_get_biometrics",
            {"start_date": "2000-01-04", "end_date": "2000-01-01"},
            raise_on_error=False,
        )
        assert invalid.is_error
