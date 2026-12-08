import hashlib
import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastmcp.exceptions import ToolError

from training_hub_mcp.adapters.cronometer_live import Session, SessionStore
from training_hub_mcp.adapters.garmin_session import GarminSession
from training_hub_mcp.rotate_sessions import rotate
from training_hub_mcp.sessions import EnvelopeStore


def test_legacy_rotation_and_interrupted_retry(tmp_path: Path) -> None:
    garmin, crono = tmp_path / "garmin", tmp_path / "cronometer"
    garmin.mkdir()
    crono.mkdir()
    old, new, data_key = (AESGCM.generate_key(bit_length=256) for _ in range(3))
    session = Session(owner="fixture", cookies={"session": "synthetic"})
    header = b"THC1" + hashlib.sha256(session.owner.encode()).digest()
    wrap_nonce, nonce = os.urandom(12), os.urandom(12)
    wrapped = AESGCM(old).encrypt(wrap_nonce, data_key, header)
    payload = AESGCM(data_key).encrypt(
        nonce, session.model_dump_json().encode(), header
    )
    legacy = header + wrap_nonce + wrapped + nonce + payload
    original = SessionStore(crono, old)
    original.path.write_bytes(legacy)
    assert original.load() == session

    workout_store = EnvelopeStore(garmin, old, b"THG1", GarminSession)
    workout_store.path.write_bytes(legacy)
    with pytest.raises(ToolError, match="session_storage_unavailable"):
        workout_store.load()
    workout_store.save(GarminSession(owner="fixture", sdk_json="synthetic"))
    workout_store.rewrap(new)
    completed = workout_store.path.read_bytes()
    assert rotate(garmin, crono, old, new) == 2
    assert workout_store.path.read_bytes() == completed
    assert original.path.read_bytes().endswith(nonce + payload)
    assert SessionStore(crono, new).load() == session
    with pytest.raises(ToolError, match="session_storage_unavailable"):
        original.load()
