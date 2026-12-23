"""Ed25519 signatures: on the agent's requests, and on permits and receipts."""

import base64
import hashlib
import json
import secrets
import time
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def new_key() -> tuple[str, str]:
    """(private, public), both base64."""
    key = Ed25519PrivateKey.generate()
    return base64.b64encode(key.private_bytes_raw()).decode(), base64.b64encode(
        key.public_key().public_bytes_raw()
    ).decode()


# ------------------------------------------------------------ the agent's requests
def message(method: str, path: str, stamp: str, nonce: str, body: bytes) -> bytes:
    return "\n".join([method.upper(), path, stamp, nonce, hashlib.sha256(body).hexdigest()]).encode()


def sign(
    private: str, agent_id: str, method: str, path: str, body: bytes, now: float | None = None, nonce: str | None = None
) -> dict[str, str]:
    stamp, nonce = str(int(time.time() if now is None else now)), nonce or secrets.token_hex(16)
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private))
    signature = base64.b64encode(key.sign(message(method, path, stamp, nonce, body))).decode()
    return {"X-Agent-Id": agent_id, "X-Time": stamp, "X-Nonce": nonce, "X-Signature": signature}


def valid(public: bytes, signature: str, method: str, path: str, stamp: str, nonce: str, body: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(
            base64.b64decode(signature, validate=True), message(method, path, stamp, nonce, body)
        )
    except (InvalidSignature, ValueError):
        return False
    return True


# ------------------------------------------------------------ permits and receipts
def seal(private: str, kind: str, content: dict[str, Any]) -> str:
    """Text that can be read by anyone and changed by nobody. `kind` stops a receipt being used as a permit."""
    body = json.dumps({"kind": kind, **content}, sort_keys=True, ensure_ascii=False).encode()
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private))
    return f"{base64.urlsafe_b64encode(body).decode()}.{base64.urlsafe_b64encode(key.sign(body)).decode()}"


def unseal(public: str, kind: str, text: str) -> dict[str, Any] | None:
    """The content, or None if anything about it is wrong. The signature is checked before the content is read."""
    try:
        first, second = text.strip().split(".")
        body, signature = (base64.b64decode(x, altchars=b"-_", validate=True) for x in (first, second))
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public)).verify(signature, body)
        content = json.loads(body)
    except (InvalidSignature, ValueError):
        return None
    return content if isinstance(content, dict) and content.get("kind") == kind else None
