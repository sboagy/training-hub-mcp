"""Rewrap provider records while the application is stopped."""

import argparse
import base64
import sys
from pathlib import Path

from training_hub_mcp.adapters.cronometer_live import SessionStore
from training_hub_mcp.adapters.garmin_session import GarminSession
from training_hub_mcp.sessions import EnvelopeStore


def read_key(path: Path) -> bytes:
    value = base64.b64decode(path.read_bytes().strip(), validate=True)
    if len(value) != 32:
        raise ValueError("Expected a 256-bit key")
    return value


def rotate(garmin: Path, cronometer: Path, old: bytes, new: bytes) -> int:
    if old == new:
        raise ValueError("Select a different wrapping key")
    count = 0
    for store in (
        EnvelopeStore(garmin, old, b"THG1", GarminSession),
        SessionStore(cronometer, old),
    ):
        if store.path.is_file():
            store.rewrap(new)
            count += 1
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--garmin", type=Path, required=True)
    parser.add_argument("--cronometer", type=Path, required=True)
    parser.add_argument("--old-key", type=Path, required=True)
    parser.add_argument("--new-key", type=Path, required=True)
    args = parser.parse_args()
    try:
        count = rotate(
            args.garmin, args.cronometer, read_key(args.old_key), read_key(args.new_key)
        )
    except Exception:
        sys.exit(
            "Rotation failed. Keep both secrets and retry with the service stopped."
        )
    print(f"Verified {count} provider session envelopes with the new key.")


if __name__ == "__main__":
    main()
