import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from training_hub_mcp import login


@pytest.mark.parametrize("mounted", [True, False])
@pytest.mark.parametrize("can_verify", [True, False])
def test_interactive_mfa_and_atomic_replacement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, can_verify: bool, mounted: bool
) -> None:
    target = tmp_path / "garmin_tokens.json"
    target.write_text("old fixture")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    if mounted:
        monkeypatch.setenv("GARMIN_LOGIN_SECRETS_DIR", str(tmp_path))
        (tmp_path / "username").write_text("example")
        (tmp_path / "password").write_text(" fixture ")
    else:
        monkeypatch.delenv("GARMIN_LOGIN_SECRETS_DIR", raising=False)
    prompts = Mock(
        side_effect=["code"] if mounted else ["example", " fixture ", "code"]
    )
    monkeypatch.setattr(login, "getpass", prompts)
    initial_files = set(tmp_path.iterdir())
    ctor = Mock()
    monkeypatch.setattr(login, "Garmin", ctor)
    client = ctor.return_value
    client.login.return_value = ("needs_mfa", {"session": "synthetic"})
    client.resume_login.return_value = (None, None)

    def dump(staging: str) -> None:
        (Path(staging) / target.name).write_text("new fixture")

    def verify(staging: Path) -> None:
        assert (staging / target.name).read_text() == "new fixture"
        assert target.read_text() == "old fixture"
        if not can_verify:
            raise ValueError("fixture failure")

    client.client.dump.side_effect = dump
    monkeypatch.setattr(login, "token_session", verify)
    if can_verify:
        login.garmin_login(tmp_path)
        assert target.read_text() == "new fixture"
        assert target.stat().st_mode & 0o777 == 0o600
    else:
        with pytest.raises(ValueError, match="fixture failure"):
            login.garmin_login(tmp_path)
        assert target.read_text() == "old fixture"
    assert set(tmp_path.iterdir()) == initial_files
    ctor.assert_called_once_with(
        "example", " fixture ", return_on_mfa=True, retry_attempts=0
    )
    if mounted:
        prompts.assert_called_once_with("\aGarmin MFA code: ")
    client.resume_login.assert_called_once_with({"session": "synthetic"}, "code")


def test_noninteractive_login_never_prompts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompt = Mock()
    monkeypatch.setattr(login, "getpass", prompt)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(ValueError, match="Interactive terminal"):
        login.garmin_login(tmp_path)
    prompt.assert_not_called()


def test_empty_mounted_password_never_prompts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "username").write_text("fixture-user")
    (tmp_path / "password").write_text("")
    monkeypatch.setenv("GARMIN_LOGIN_SECRETS_DIR", str(tmp_path))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    prompt = Mock()
    monkeypatch.setattr(login, "getpass", prompt)
    with pytest.raises(ValueError, match="Missing Garmin login credentials"):
        login.garmin_login(tmp_path / "session")
    prompt.assert_not_called()


def test_encrypted_garmin_refresh_and_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from fastmcp.exceptions import ToolError

    from training_hub_mcp.adapters.garmin_session import EncryptedGarmin

    key_file = tmp_path / "wrapping-key"
    key_file.write_bytes(base64.b64encode(AESGCM.generate_key(bit_length=256)))
    directory = tmp_path / "persistent"
    storage = EncryptedGarmin(directory, key_file, "one")
    ctor = Mock()
    monkeypatch.setattr("training_hub_mcp.adapters.garmin_session.Garmin", ctor)
    old, renewed = '{"token":"fixture-old"}', '{"token":"fixture-new"}'
    client = ctor.return_value
    client.client.dumps.return_value = old
    storage.restore(old)
    client.client.dumps.return_value = renewed
    storage.checkpoint()
    assert [p.name for p in directory.iterdir()] == ["session.enc"]
    assert b"fixture" not in storage.store.path.read_bytes()
    EncryptedGarmin(directory, key_file, "one").connect()
    client.login.assert_called_with(renewed)
    other = EncryptedGarmin(directory, key_file, "two")
    with pytest.raises(ToolError, match="session_storage_unavailable"):
        other.connect()
