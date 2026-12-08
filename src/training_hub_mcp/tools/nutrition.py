"""Read-only nutrition and biometric tools for Cronometer exports."""

from datetime import date

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import FiniteFloat

from training_hub_mcp.adapters.cronometer import (
    Biometric,
    CronometerAdapter,
    DailyNutrition,
)
from training_hub_mcp.adapters.cronometer_cache import CachedCronometer
from training_hub_mcp.tools.garmin import READ_ONLY, check_dates


def register_nutrition(
    server: FastMCP, adapter: CronometerAdapter | CachedCronometer
) -> None:
    @server.tool(annotations=READ_ONLY)
    async def cronometer_get_daily_nutrition(
        start_date: date, end_date: date, force_refresh: bool = False
    ) -> list[DailyNutrition]:
        """Read daily calories and macros for an inclusive range of exported dates."""
        check_dates(start_date, end_date)
        return await adapter.nutrition(start_date, end_date, force_refresh)

    @server.tool(annotations=READ_ONLY)
    async def cronometer_get_biometrics(
        start_date: date,
        end_date: date,
        force_refresh: bool = False,
        metric: str | None = None,
        unit: str | None = None,
        above: FiniteFloat | None = None,
        latest_only: bool = False,
    ) -> list[Biometric]:
        """Read biometrics over an inclusive range. Use recorded metric/unit labels.

        For the latest value strictly above a threshold, specify metric, unit, above,
        and latest_only. Set force_refresh only for an explicit upstream refresh.
        """
        check_dates(start_date, end_date)
        if above is not None and (not metric or not unit):
            raise ToolError("threshold_requires_metric_and_unit")
        return await adapter.biometrics(
            start_date, end_date, force_refresh, metric, unit, above, latest_only
        )
