"""Runtime profiles loaded only from environment variables."""

from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from typing import Literal, Self
from zoneinfo import ZoneInfo

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True)
    mcp_auth_mode: Literal["hosted", "local", "fixture-jwt"] = "hosted"
    mcp_host: IPv4Address | IPv6Address = IPv4Address("127.0.0.1")
    mcp_port: int = Field(default=8000, ge=1, le=65535)
    mcp_public_url: AnyHttpUrl | None = None
    mcp_bearer_token: SecretStr | None = None
    garmin_source: Literal["live", "synthetic"] = "live"
    garmin_key_file: Path | None = None
    cronometer_live_dir: Path | None = None
    cronometer_key_file: Path | None = None
    cronometer_export_dir: Path | None = None
    garmin_tokenstore: Path = Path("/var/lib/training-hub-mcp/garmin")
    mcp_athlete_timezone: ZoneInfo | None = None
    mcp_handoff_stale_minutes: int = Field(default=60, ge=1)
    mcp_calendar_writes: bool = False
    mcp_calendar_state: Path = Path("/var/lib/training-hub-mcp/calendar.sqlite")
    mcp_fixture_public_key: Path | None = None

    def _check_hosted_endpoint(self) -> None:
        url = self.mcp_public_url
        if (
            not url
            or url.scheme != "https"
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.path not in (None, "/")
        ):
            raise ValueError("Hosted mode requires an HTTPS public origin")
        if not self.mcp_host.is_loopback:
            raise ValueError("Hosted service must bind to loopback behind the proxy")

    def _check_export_directory(self, directory: Path) -> None:
        if not directory.is_absolute() or self.mcp_auth_mode == "fixture-jwt":
            raise ValueError(
                "Cronometer exports need an absolute path in hosted or local mode"
            )

    @model_validator(mode="after")
    def check_live_source(self) -> Self:
        if self.cronometer_live_dir is not None:
            self._check_export_directory(self.cronometer_live_dir)
            if self.cronometer_export_dir or not self.mcp_athlete_timezone:
                raise ValueError(
                    "Live Cronometer requires an athlete timezone and exclusive source"
                )
        return self

    @model_validator(mode="after")
    def check_profile(self) -> Self:
        if self.mcp_auth_mode == "hosted":
            self._check_hosted_endpoint()
        elif self.mcp_public_url is not None:
            raise ValueError("Test profiles cannot use a public origin")
        if self.mcp_auth_mode == "local":
            if (
                not self.mcp_host.is_loopback
                or not self.mcp_bearer_token
                or len(self.mcp_bearer_token.get_secret_value()) < 32
            ):
                raise ValueError(
                    "Local mode requires loopback and a strong bearer token"
                )
        elif self.mcp_bearer_token is not None:
            raise ValueError("A static bearer is only permitted in local mode")
        if self.mcp_auth_mode == "fixture-jwt" and (
            self.garmin_source != "synthetic" or self.mcp_fixture_public_key is None
        ):
            raise ValueError(
                "Fixture JWT mode requires synthetic data and a public key"
            )
        if self.mcp_calendar_writes and (
            self.mcp_auth_mode != "hosted" or not self.mcp_calendar_state.is_absolute()
        ):
            raise ValueError("Hosted calendar writes require an absolute state path")
        if self.cronometer_export_dir is not None:
            self._check_export_directory(self.cronometer_export_dir)
        if not self.garmin_tokenstore.is_absolute():
            raise ValueError("GARMIN_TOKENSTORE must be an absolute directory")
        return self
