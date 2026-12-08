"""Cronometer web exports using an operator-established, encrypted session."""

import base64
import hashlib
import os
import re
import sys
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx2 as httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict

from training_hub_mcp.adapters.cronometer import Export

_BASE = "https://cronometer.com/cronometer/"
_INTERFACE = (
    _BASE
    + "|2D6A926E3729946302DC68073CB0D550|com.cronometer.shared.rpc.CronometerService|"
)
_HEADERS = {
    "Content-Type": "text/x-gwt-rpc; charset=UTF-8",
    "X-GWT-Module-Base": _BASE,
    "X-GWT-Permutation": "7B121DC5483BF272B1BC1916DA9FA963",
}


class _Form(HTMLParser):
    csrf: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "input" and attributes.get("name") == "anticsrf":
            self.csrf = attributes.get("value")


class Session(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    owner: str
    cookies: dict[str, str]


class SessionStore:
    def __init__(self, directory: Path, key: bytes) -> None:
        self.path = directory / "session.enc"
        self.key = AESGCM(key)

    def load(self) -> Session:
        try:
            raw = self.path.read_bytes()
            # Header binds format, provider and pseudonymous account to both layers.
            header = raw[:36]
            if header[:4] != b"THC1":
                raise ValueError
            data_key = self.key.decrypt(raw[36:48], raw[48:96], header)
            session = Session.model_validate_json(
                AESGCM(data_key).decrypt(raw[96:108], raw[108:], header)
            )
            if header != self._header(session):
                raise ValueError
            return session
        except FileNotFoundError:
            raise ToolError("reauth_required") from None
        except (ValueError, OSError, InvalidTag):
            raise ToolError("session_storage_unavailable") from None

    @staticmethod
    def _header(session: Session) -> bytes:
        return b"THC1" + hashlib.sha256(session.owner.encode()).digest()

    def save(self, session: Session) -> None:
        header = self._header(session)
        key = AESGCM.generate_key(bit_length=256)
        wrap_nonce, nonce = os.urandom(12), os.urandom(12)
        wrapped = self.key.encrypt(wrap_nonce, key, header)
        payload = AESGCM(key).encrypt(nonce, session.model_dump_json().encode(), header)
        with TemporaryDirectory(dir=self.path.parent) as staging:
            target = Path(staging) / "session"
            with target.open("wb") as temp:
                target.chmod(0o600)
                temp.write(header + wrap_nonce + wrapped + nonce + payload)
                temp.flush()
                os.fsync(temp.fileno())
            target.replace(self.path)


def session_store(directory: Path, key_file: Path | None) -> SessionStore:
    if key_file:
        key = base64.b64decode(key_file.read_bytes().strip(), validate=True)
    elif encoded := os.environ.get("CRONOMETER_SESSION_KEY"):
        key = base64.b64decode(encoded, validate=True)
    elif sys.platform == "darwin" and os.environ.get("MCP_STORAGE_ENCRYPTION_KEY"):
        root = base64.b64decode(
            os.environ["MCP_STORAGE_ENCRYPTION_KEY"], altchars=b"-_", validate=True
        )
        if len(root) != 32:
            raise ValueError("Invalid Mac storage key length")
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"training-hub-mcp/mac/cronometer/session-wrap/v1",
        ).derive(root)
    else:
        raise ValueError("Cronometer session wrapping key is unavailable")
    if len(key) != 32:
        raise ValueError("Expected a base64-encoded 256-bit provider-session key")
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    return SessionStore(directory, key)


def _check(response: httpx.Response) -> str:
    if response.status_code == 429:
        raise ToolError("provider_rate_limited")
    if response.is_redirect or response.status_code in (401, 403):
        raise ToolError("reauth_required")
    response.raise_for_status()
    return response.text


def _rpc(client: httpx.Client, payload: str) -> str:
    body = _check(client.post("/cronometer/app", headers=_HEADERS, content=payload))
    if not body.startswith("//OK"):
        if "AuthenticationException" in body or "login" in body.lower():
            raise ToolError("reauth_required")
        raise ToolError("provider_unavailable")
    return body


def _cookies(client: httpx.Client) -> dict[str, str]:
    return {
        c.name: c.value
        for c in client.cookies.jar
        if c.value and c.domain.lstrip(".") == "cronometer.com"
    }


def _client() -> httpx.Client:
    return httpx.Client(
        base_url="https://cronometer.com",
        timeout=20,
        follow_redirects=False,
        trust_env=False,
    )


def login(store: SessionStore, username: str, password: str) -> None:
    with _client() as client:
        form = _Form()
        form.feed(_check(client.get("/login/")))
        if not form.csrf:
            raise ToolError("provider_unavailable")
        response = client.post(
            "/login",
            data={
                "username": username,
                "password": password,
                "anticsrf": form.csrf,
                "userCode": "",
            },
        )
        _check(response)
        if response.json().get("error") or not client.cookies.get("sesnonce"):
            raise ToolError("reauth_required")
        body = _rpc(
            client,
            "7|0|5|"
            + _INTERFACE
            + "authenticate|java.lang.Integer/3438268394|1|2|3|4|1|5|5|-300|",
        )
        match = re.match(r"//OK\[(\d+),", body)
        if not match:
            raise ToolError("provider_unavailable")
        store.save(Session(owner=match[1], cookies=_cookies(client)))


class LiveExports:
    def __init__(self, store: SessionStore) -> None:
        self.store = store

    def fetch(self, session: Session, kind: Export, start: date, end: date) -> str:
        with _client() as client:
            for name, value in session.cookies.items():
                client.cookies.set(name, value, domain="cronometer.com")
            nonce = client.cookies.get("sesnonce")
            if not nonce:
                raise ToolError("reauth_required")
            reply = _rpc(
                client,
                "7|0|8|"
                + _INTERFACE
                + "generateAuthorizationToken|java.lang.String/2004016611|I|"
                "com.cronometer.shared.user.AuthScope/2065601159|"
                + f"{nonce}|1|2|3|4|4|5|6|6|7|8|{session.owner}|3600|7|2|",
            )
            tokens = re.findall(r'"([^"\s]+)"', reply)
            if len(tokens) != 1:
                raise ToolError("provider_unavailable")
            body = _check(
                client.get(
                    "/export",
                    params={
                        "nonce": tokens[0],
                        "generate": "dailySummary" if kind == "dailysummary" else kind,
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                    },
                )
            )
            cookies = _cookies(client)
            if session.cookies != cookies:
                self.store.save(Session(owner=session.owner, cookies=cookies))
            return body
