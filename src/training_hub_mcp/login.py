"""Interactive operator command for creating a verified Garmin session."""

import os
import sys
from getpass import getpass
from pathlib import Path
from tempfile import TemporaryDirectory

from garminconnect import Garmin
from pydantic import TypeAdapter

from training_hub_mcp.adapters.garmin import token_session
from training_hub_mcp.adapters.garmin_session import EncryptedGarmin


def _operator_credentials() -> tuple[str, str]:
    secrets_dir = os.getenv("GARMIN_LOGIN_SECRETS_DIR")
    if secrets_dir is None:
        return getpass("Garmin email: "), getpass("Garmin password: ")
    directory = Path(secrets_dir)
    username = (directory / "username").read_text(encoding="utf-8")
    password = (directory / "password").read_text(encoding="utf-8")
    if not username or not password:
        raise ValueError("Missing Garmin login credentials")
    return username, password


def _sign_in(staging: str | None = None) -> Garmin:
    client = Garmin(
        *_operator_credentials(),
        return_on_mfa=True,
        retry_attempts=0,
    )
    status, state = client.login(staging)
    if status == "needs_mfa":
        challenge = TypeAdapter(dict[str, object]).validate_python(state)
        status, _ = client.resume_login(challenge, getpass("\aGarmin MFA code: "))
    if status is not None:
        raise ValueError("Login incomplete")
    return client


def garmin_login(directory: Path, encrypted: EncryptedGarmin | None = None) -> None:
    if not sys.stdin.isatty():
        raise ValueError("Interactive terminal required")
    if not directory.is_absolute() or directory.is_symlink():
        raise ValueError("Expected an absolute session directory")
    if encrypted is not None:
        authenticated = _sign_in()
        encrypted.restore(authenticated.client.dumps())
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    with TemporaryDirectory(dir=directory) as staging:
        client = _sign_in(staging)
        client.client.dump(staging)
        token_session(Path(staging))
        fresh = Path(staging) / "garmin_tokens.json"
        fresh.chmod(0o600)
        os.replace(fresh, directory / fresh.name)
