"""Interactive operator command for creating a verified Garmin session."""

import os
import sys
from getpass import getpass
from pathlib import Path
from tempfile import TemporaryDirectory

from garminconnect import Garmin
from pydantic import TypeAdapter

from training_hub_mcp.adapters.garmin import token_session


def garmin_login(directory: Path) -> None:
    if not sys.stdin.isatty():
        raise ValueError("Interactive terminal required")
    if not directory.is_absolute() or directory.is_symlink():
        raise ValueError("Expected an absolute session directory")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    with TemporaryDirectory(dir=directory) as staging:
        client = Garmin(
            getpass("Garmin email: "),
            getpass("Garmin password: "),
            return_on_mfa=True,
            retry_attempts=0,
        )
        status, state = client.login(staging)
        if status == "needs_mfa":
            challenge = TypeAdapter(dict[str, object]).validate_python(state)
            status, _ = client.resume_login(challenge, getpass("Garmin MFA code: "))
        if status is not None:
            raise ValueError("Login incomplete")
        client.client.dump(staging)
        token_session(Path(staging))
        fresh = Path(staging) / "garmin_tokens.json"
        fresh.chmod(0o600)
        os.replace(fresh, directory / fresh.name)
