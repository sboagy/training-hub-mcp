"""Public repository contracts that apply before any adapters are enabled."""

import re
from importlib.metadata import distribution
from pathlib import Path

import training_hub_mcp


def test_package_is_installed() -> None:
    package = distribution("training-hub-mcp")
    assert package.metadata["Name"].replace("-", "_") == training_hub_mcp.__name__


def test_template_contains_only_vault_references() -> None:
    template = Path(__file__).resolve().parents[2] / ".env.template"
    names: set[str] = set()
    for line in template.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(
            r"([A-Z][A-Z0-9_]*)=op://Training-Hub-MCP/[\w.-]+/[\w.-]+", line
        )
        assert match is not None, "Expected a Training-Hub-MCP secret reference"
        name = match[1]
        assert name not in names
        names.add(name)
    assert {
        "MCP_BEARER_TOKEN",
        "GARMIN_EMAIL",
        "GARMIN_PASSWORD",
        "CRONOMETER_USERNAME",
        "CRONOMETER_PASSWORD",
    } <= names
