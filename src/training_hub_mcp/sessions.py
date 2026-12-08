"""Atomic encrypted records for single-owner provider sessions."""

import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict


class OwnerSession(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    owner: str


class EnvelopeStore[T: OwnerSession]:
    def __init__(
        self, directory: Path, key: bytes, magic: bytes, model: type[T]
    ) -> None:
        self.magic = magic
        self.model = model
        self.path = directory / "session.enc"
        self.key = AESGCM(key)
        self.key_header = b"THK2" + hashlib.sha256(key).digest()[:16]

    def _open(self, raw: bytes) -> tuple[T, bytes, bytes]:
        # Older envelopes used the provider header alone as wrapping AAD.
        prefix = b""
        if raw.startswith(b"THK2"):
            prefix, raw = raw[:20], raw[20:]
            if prefix != self.key_header:
                raise ValueError
        header = raw[:36]
        if header[:4] != self.magic:
            raise ValueError
        data_key = self.key.decrypt(raw[36:48], raw[48:96], prefix + header)
        session = self.model.model_validate_json(
            AESGCM(data_key).decrypt(raw[96:108], raw[108:], header)
        )
        if header != self._header(session):
            raise ValueError
        return session, data_key, raw[96:]

    def load(self) -> T:
        try:
            return self._open(self.path.read_bytes())[0]
        except FileNotFoundError:
            raise ToolError("reauth_required") from None
        except (ValueError, OSError, InvalidTag):
            raise ToolError("session_storage_unavailable") from None

    def _header(self, session: T) -> bytes:
        return self.magic + hashlib.sha256(session.owner.encode()).digest()

    def save(self, session: T) -> None:
        header = self._header(session)
        key = AESGCM.generate_key(bit_length=256)
        nonce = os.urandom(12)
        payload = AESGCM(key).encrypt(nonce, session.model_dump_json().encode(), header)
        self._write(header, key, nonce + payload)

    def rewrap(self, new_key: bytes) -> None:
        """Run offline. A retry verifies a record already using the destination key."""
        target = EnvelopeStore(self.path.parent, new_key, self.magic, self.model)
        raw = self.path.read_bytes()
        if raw.startswith(target.key_header):
            target._open(raw)
            return
        session, data_key, payload = self._open(raw)
        target._write(self._header(session), data_key, payload)
        target.load()

    def _write(self, header: bytes, key: bytes, payload: bytes) -> None:
        wrap_nonce = os.urandom(12)
        aad = self.key_header + header
        wrapped = self.key.encrypt(wrap_nonce, key, aad)
        with TemporaryDirectory(dir=self.path.parent) as staging:
            target = Path(staging) / "session"
            with target.open("wb") as temp:
                target.chmod(0o600)
                temp.write(aad + wrap_nonce + wrapped + payload)
                temp.flush()
                os.fsync(temp.fileno())
            target.replace(self.path)
        directory_fd = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
