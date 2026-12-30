"""Training Hub's authenticated Streamable HTTP entry point."""

import argparse
import asyncio
import hmac
import logging
import os
import sys
import weakref
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.exceptions import ValidationError as ToolValidationError
from fastmcp.server.auth import AccessToken, AuthProvider, TokenVerifier
from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.server.http import StarletteWithLifespan
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools.base import ToolResult
from mcp.types import CallToolRequestParams
from pydantic import TypeAdapter, ValidationError

from training_hub_mcp.adapters.calendar import CalendarEditor
from training_hub_mcp.adapters.cronometer import CronometerAdapter
from training_hub_mcp.adapters.cronometer_cache import CachedCronometer
from training_hub_mcp.adapters.cronometer_live import LiveExports, login, session_store
from training_hub_mcp.adapters.garmin import GarminAdapter, token_session
from training_hub_mcp.adapters.garmin_session import EncryptedGarmin
from training_hub_mcp.adapters.handoff import HandoffEditor
from training_hub_mcp.adapters.recovery import HandoffRecovery
from training_hub_mcp.adapters.synthetic import (
    SyntheticGarmin,
    fixture_create_arguments,
    fixture_export,
    fixture_match_mirror,
    fixture_original_matches,
)
from training_hub_mcp.config import Settings
from training_hub_mcp.login import garmin_login
from training_hub_mcp.state import CalendarState
from training_hub_mcp.tools.calendar import register_calendar
from training_hub_mcp.tools.garmin import register
from training_hub_mcp.tools.handoff import register_handoff
from training_hub_mcp.tools.nutrition import register_nutrition

FIXTURE_ISSUER = "urn:training-hub:synthetic-issuer"
FIXTURE_AUDIENCE = "urn:training-hub:smoke"
READ_SCOPE = "training:read"


class LocalVerifier(TokenVerifier):
    def __init__(self, secret: str) -> None:
        super().__init__(required_scopes=[READ_SCOPE])
        self._secret = secret.encode()

    async def verify_token(self, token: str) -> AccessToken | None:
        if not hmac.compare_digest(token.encode(), self._secret):
            return None
        return AccessToken(token=token, client_id="local-operator", scopes=[READ_SCOPE])


def _unit_hint(path: tuple[str | int, ...]) -> str | None:
    if path[-2:] == ("pool", "unit"):
        return "Use meter or yard for pool length."
    if path[-3:] == ("weight", "manual", "unit"):
        return "Use kg or lb for manual weight."
    if path[-1:] == ("unit",) and ("target" in path or "secondary_target" in path):
        return "Choose a supported intensity target unit such as watts, bpm or rpm."
    return None


def _workout_validation_hint(error: ValidationError) -> str:
    # Never echo client input, arbitrary field names or provider errors.
    issues = error.errors(include_input=False, include_context=False)
    hints = {
        "reps": "Use a positive integer for reps.",
        "repetitions": "Use a positive integer for repeat rounds.",
        "percentage": "Use a benchmark percentage above 0 and at most 200.",
        "weight": "Use manual, bodyweight or verbal weight.",
        "weight_kg": "Use a positive weight in kg.",
        "heart_rate_bpm": "Use integer bpm from 1 through 255.",
        "request_id": "Supply a UUID as request_id.",
    }
    for issue in issues:
        path = issue["loc"]
        if unit_hint := _unit_hint(path):
            return unit_hint
        if issue["type"] == "value_error":
            # Workout model validators use constant, input-free messages.
            reason = issue.get("msg", "").removeprefix("Value error, ")
            if reason.startswith(
                (
                    "Choose ",
                    "Supply ",
                    "Pair category",
                    "Use weight",
                    "An exercise",
                    "Remove exercise",
                    "skip_last_rest",
                    "The duration",
                )
            ):
                return reason
        if path and (hint := hints.get(str(path[-1]))):
            return hint
    return (
        "Check the workout fields and choose one ending "
        "per step. For strength see garmin_get_workout_step_schema."
    )


class SafeArguments(Middleware):
    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        try:
            return await call_next(context)
        except ToolValidationError as error:
            if context.message.name in {
                "garmin_create_workout_template",
                "garmin_edit_workout_template",
                "garmin_create_and_schedule_workout",
                "garmin_edit_scheduled_workout",
            } and isinstance(error.__cause__, ValidationError):
                hint = _workout_validation_hint(error.__cause__)
                raise ToolError("invalid_arguments. " + hint) from None
            raise ToolError("invalid_arguments") from None


def make_auth(settings: Settings) -> AuthProvider:
    if settings.mcp_auth_mode == "local" and settings.mcp_bearer_token:
        return LocalVerifier(settings.mcp_bearer_token.get_secret_value())
    if settings.mcp_auth_mode == "fixture-jwt" and settings.mcp_fixture_public_key:
        return JWTVerifier(
            public_key=settings.mcp_fixture_public_key.read_text(),
            algorithm="RS256",
            issuer=FIXTURE_ISSUER,
            audience=FIXTURE_AUDIENCE,
            required_scopes=[READ_SCOPE],
        )
    from training_hub_mcp.hosted import hosted_auth

    return hosted_auth(settings)


def register_cronometer(server: FastMCP, settings: Settings) -> None:
    if settings.mcp_auth_mode == "fixture-jwt":
        register_nutrition(server, CronometerAdapter(fixture_export))
    elif settings.cronometer_live_dir and settings.mcp_athlete_timezone:
        directory = settings.cronometer_live_dir
        provider = LiveExports(session_store(directory, settings.cronometer_key_file))
        register_nutrition(
            server, CachedCronometer(directory, provider, settings.mcp_athlete_timezone)
        )
    elif settings.cronometer_export_dir is not None:
        register_nutrition(
            server, CronometerAdapter.from_directory(settings.cronometer_export_dir)
        )


def encrypted_garmin(directory: Path, key_file: Path) -> EncryptedGarmin:
    owner = (
        (Path(os.environ["MCP_SECRETS_DIR"]) / "google_owner_sub").read_text().strip()
    )
    return EncryptedGarmin(directory, key_file, owner)


def garmin_adapter(settings: Settings) -> GarminAdapter:
    if settings.garmin_source == "synthetic":
        return GarminAdapter(SyntheticGarmin)
    if settings.garmin_key_file:
        session = encrypted_garmin(settings.garmin_tokenstore, settings.garmin_key_file)
        return GarminAdapter(session.connect, session.checkpoint)
    return GarminAdapter(lambda: token_session(settings.garmin_tokenstore))


def create_server(settings: Settings) -> FastMCP:
    adapter = garmin_adapter(settings)
    scratch = None
    editor = None
    recovery = None
    timezone = settings.mcp_athlete_timezone
    if settings.mcp_calendar_writes and settings.garmin_source == "live":
        path = settings.mcp_calendar_state
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        editor = CalendarEditor(CalendarState(path))
    elif settings.mcp_auth_mode == "fixture-jwt" or settings.mcp_calendar_writes:
        # The fixture provider and occurrence journal share a disposable lifetime.
        scratch = TemporaryDirectory(prefix="training-hub-fixture-")
        editor = CalendarEditor(
            CalendarState(Path(scratch.name) / "occurrences.sqlite")
        )
        if settings.mcp_auth_mode == "fixture-jwt" and timezone is not None:
            recovery = HandoffRecovery(
                editor.state,
                adapter,
                fixture_match_mirror,
                timedelta(minutes=settings.mcp_handoff_stale_minutes),
                fixture_original_matches,
            )
    server = FastMCP(
        "Training Hub",
        auth=make_auth(settings),
        middleware=[SafeArguments()],
        mask_error_details=True,
        lifespan=recovery.lifespan if recovery else None,
    )
    register(server, adapter)
    register_cronometer(server, settings)
    if editor is not None:
        register_calendar(server, adapter, editor, timezone)
        if recovery is not None and timezone is not None:
            register_handoff(
                server,
                adapter,
                HandoffEditor(editor, fixture_create_arguments),
                timezone,
                recovery,
            )
    if scratch is not None:
        weakref.finalize(server, scratch.cleanup)
    return server


def create_http_app(settings: Settings) -> StarletteWithLifespan:
    public_url = settings.mcp_public_url
    return create_server(settings).http_app(
        path="/mcp",
        stateless_http=True,
        host_origin_protection=True,
        allowed_hosts=[public_url.host] if public_url and public_url.host else [],
        # Browsers use HTTPS even though the proxy connects over loopback HTTP.
        allowed_origins=[str(public_url).rstrip("/")] if public_url else [],
    )


def _garmin_command(command: str, directory: Path) -> None:
    key_file = os.getenv("GARMIN_KEY_FILE")
    session = encrypted_garmin(directory, Path(key_file)) if key_file else None
    if command == "garmin-import":
        if session is None:
            raise ValueError("Encrypted storage required")
        session.restore(sys.stdin.read())
        print("Garmin session verified and encrypted.")
    elif command == "garmin-login":
        garmin_login(directory, session)
        print("Garmin session saved and verified.")
    else:
        adapter = (
            GarminAdapter(session.connect, session.checkpoint)
            if session
            else GarminAdapter(lambda: token_session(directory))
        )
        asyncio.run(adapter.readiness(date.today()))
        print("Garmin credential-free read passed.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=[
            "serve",
            "garmin-login",
            "garmin-check",
            "garmin-import",
            "cronometer-login",
        ],
        nargs="?",
        default="serve",
    )
    args = parser.parse_args()
    # SDK diagnostics may contain request values, tokens, URLs and account details.
    # The service emits only explicit, fixed operator messages.
    logging.disable(logging.CRITICAL)
    os.umask(0o077)
    tokenstore = Path(
        os.getenv("GARMIN_TOKENSTORE", "/var/lib/training-hub-mcp/garmin")
    )
    if args.command == "cronometer-login":
        try:
            directory = Path(os.environ["CRONOMETER_LIVE_DIR"])
            key_file = os.getenv("CRONOMETER_KEY_FILE")
            fields = TypeAdapter(tuple[str, str]).validate_json(sys.stdin.read())
            login(
                session_store(directory, Path(key_file) if key_file else None),
                fields[0],
                fields[1],
            )
        except Exception:
            sys.exit(
                "Cronometer login failed. Check provider sign-in and session storage."
            )
        print("Cronometer session saved.")
        return
    if args.command.startswith("garmin-"):
        try:
            _garmin_command(args.command, tokenstore)
        except Exception:
            sys.exit(
                "Garmin operation failed. Check provider sign-in and session storage."
            )
        return
    try:
        settings = Settings()
        app = create_http_app(settings)
    except Exception:
        sys.exit("Invalid Training Hub configuration. Check profile settings.")
    uvicorn.run(
        app,
        host=str(settings.mcp_host),
        port=settings.mcp_port,
        access_log=False,
        log_config=None,
        proxy_headers=False,
    )
