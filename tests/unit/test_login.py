import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from training_hub_mcp import login


@pytest.mark.parametrize("can_verify", [True, False])
def test_interactive_mfa_and_atomic_replacement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, can_verify: bool
) -> None:
    target = tmp_path / "garmin_tokens.json"
    target.write_text("old fixture")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(
        login, "getpass", Mock(side_effect=["example", "fixture", "code"])
    )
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
    assert list(tmp_path.iterdir()) == [target]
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
