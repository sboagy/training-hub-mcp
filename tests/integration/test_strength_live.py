"""Explicit operator-only round trip. Never scheduled. No passwords or MCP service."""

import os
from pathlib import Path
from uuid import uuid4

import pytest
from garminconnect.exceptions import GarminConnectNotFoundError

from training_hub_mcp.adapters.calendar import CalendarEditor, Uploaded
from training_hub_mcp.adapters.garmin import token_session
from training_hub_mcp.adapters.run_template import CreateWorkoutSpec
from training_hub_mcp.adapters.strength_workout import (
    WORKOUT_DOCUMENT,
    prescription_json,
    verify_prescription,
)


@pytest.mark.skipif(
    os.environ.get("TRAINING_HUB_LIVE_STRENGTH") != "create-read-delete-temporary",
    reason="Requires explicit opt-in and an isolated local Garmin session",
)
def test_live_unscheduled_strength_round_trip() -> None:
    directory = Path(os.environ["GARMIN_TOKENSTORE"])
    assert directory.is_absolute()
    assert directory.is_dir()
    client = token_session(directory)
    fixture = Path(__file__).parents[1] / "fixtures" / "strength_full_body.json"
    spec = CreateWorkoutSpec.model_validate_json(fixture.read_bytes())
    name = f"Training Hub strength test {uuid4().hex}"
    spec.name = name
    payload = CalendarEditor.build_template(client, spec)
    plan = prescription_json(payload)
    assert plan
    wid = Uploaded.model_validate(client.upload_workout(payload)).id
    try:
        verify_prescription(plan, client.get_workout_by_id(wid), wid)
    finally:
        # Never search by name or delete anything without both identity checks.
        current = WORKOUT_DOCUMENT.validate_python(client.get_workout_by_id(wid))
        if current.get("workoutId") != wid or current.get("workoutName") != name:
            pytest.fail(f"Unverified temporary identity for ID {wid}. No deletion.")
        client.delete_workout(wid)
        with pytest.raises(GarminConnectNotFoundError):
            client.get_workout_by_id(wid)
