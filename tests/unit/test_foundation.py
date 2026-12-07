"""Public repository contracts that apply before any adapters are enabled."""

import re
import shutil
import subprocess
from importlib.metadata import distribution
from pathlib import Path

import pytest

import training_hub_mcp


def test_package_is_installed() -> None:
    package = distribution("training-hub-mcp")
    assert package.metadata["Name"].replace("-", "_") == training_hub_mcp.__name__


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (
            ".env.template",
            {
                "GOOGLE_CLIENT_ID",
                "GOOGLE_CLIENT_SECRET",
                "GOOGLE_OWNER_SUB",
                "MCP_PROXY_SIGNING_KEY",
                "MCP_STORAGE_ENCRYPTION_KEY",
            },
        ),
        ("tests/local-bearer.env.template", {"MCP_BEARER_TOKEN"}),
    ],
)
def test_template_contains_only_expected_vault_references(
    path: str, expected: set[str]
) -> None:
    template = Path(__file__).resolve().parents[2] / path
    names: set[str] = set()
    for line in template.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(
            r"([A-Z][A-Z0-9_]*)=op://Training-Hub-MCP/[\w.-]+/[\w.-]+", line
        )
        assert match is not None, "Expected a Training-Hub-MCP secret reference"
        name = match[1]
        assert name not in names
        names.add(name)
    assert names == expected


def test_git_ignores_private_files_and_allows_synthetic_csv() -> None:
    root = Path(__file__).resolve().parents[2]
    private_paths = {
        ".env",
        "deploy/.env.template",
        "op.env",
        "deploy/op.env",
        "garmin_tokens.json",
        "nested/oauth1_token.json",
        "oauth2_token.json",
        "cronometer-session.json",
        ".garth/tokens",
        ".garminconnect/tokens",
        "servings.csv",
        "nested/dailysummary.csv",
        "activity.fit",
        "run.tcx",
        "route.gpx",
        "state.db-wal",
        "state.sqlite-shm",
        "data/sample.csv",
        "exports/sample.csv",
        "tests/fixtures/op.env",
        "tests/fixtures/garmin_tokens.json",
        "tests/fixtures/private-session.json",
    }
    public_paths = {
        ".env.template",
        "tests/fixtures/sample.csv",
        "tests/fixtures/nutrition/example.csv",
    }
    git = shutil.which("git")
    assert git is not None
    # Fixed Git command with synthetic paths passed as data on stdin.
    result = subprocess.run(  # noqa: S603
        [git, "check-ignore", "--no-index", "--stdin"],
        cwd=root,
        input="\n".join(sorted(private_paths | public_paths)) + "\n",
        text=True,
        capture_output=True,
        check=True,
    )
    assert set(result.stdout.splitlines()) == private_paths
