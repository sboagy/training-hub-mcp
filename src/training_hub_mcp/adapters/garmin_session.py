"""Restore and persist Garmin SDK tokens without a plaintext disk tokenstore."""

import base64
from pathlib import Path

from fastmcp.exceptions import ToolError
from pydantic import Field, JsonValue, SecretStr, TypeAdapter

from training_hub_mcp.adapters.garmin_sdk import WorkoutGarmin as Garmin
from training_hub_mcp.sessions import EnvelopeStore, OwnerSession


class GarminSession(OwnerSession):
    # Tokens are encrypted as part of the envelope. Never represent them in logs.
    sdk_json: str = Field(repr=False)


class EncryptedGarmin:
    def __init__(self, directory: Path, key_file: Path, owner: str) -> None:
        key = base64.b64decode(key_file.read_bytes().strip(), validate=True)
        if len(key) != 32 or not owner:
            raise ValueError("Invalid provider-session configuration")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.store = EnvelopeStore(directory, key, b"THG1", GarminSession)
        self.owner = owner
        self.client: Garmin | None = None
        self.saved: SecretStr | None = None

    def connect(self) -> Garmin:
        record = self.store.load()
        if record.owner != self.owner:
            raise ToolError("session_storage_unavailable")
        return self.restore(record.sdk_json)

    def restore(self, sdk_json: str) -> Garmin:
        # The SDK accepts a JSON token store in memory. Never pass a path
        # received on stdin to the SDK's overloaded login method.
        TypeAdapter(dict[str, JsonValue]).validate_json(sdk_json)
        sdk_json = sdk_json.strip()
        client = Garmin(retry_attempts=0)
        client.login(sdk_json)
        self.client = client
        self.checkpoint()
        return client

    def checkpoint(self) -> None:
        if self.client is None:
            return
        current = self.client.client.dumps()
        if self.saved is None or current != self.saved.get_secret_value():
            self.store.save(GarminSession(owner=self.owner, sdk_json=current))
            self.saved = SecretStr(current)
