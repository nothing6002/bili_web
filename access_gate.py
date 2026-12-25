"""Optional HMAC cookie access gate with per-IP rate limiting for cloud deployments."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from typing import Dict, List

from app_paths import PRIVATE_DIR

GATE_COOKIE_NAME = "bilifeed_gate"


def _load_session_ttl_days() -> int:
    try:
        days = int((os.environ.get("BILIFEED_SESSION_DAYS") or "90").strip())
        return max(1, min(days, 365))
    except ValueError:
        return 90


SESSION_TTL_DAYS = _load_session_ttl_days()
SESSION_TTL_SEC = SESSION_TTL_DAYS * 86400
REMOTE_TOKEN_TTL_SEC = 24 * 3600

_SECRET_PATH = os.path.join(PRIVATE_DIR, "gate_secret.key")
_SECRET_LOCK = threading.Lock()
_CACHED_SECRET: bytes = b""

_RATE_LOCK = threading.Lock()
_FAILED_ATTEMPTS: Dict[str, List[float]] = {}
_MAX_ATTEMPTS = 8
_WINDOW_SEC = 600.0


def get_configured_password() -> str:
    return (os.environ.get("BILIFEED_ACCESS_PASSWORD") or "").strip()


def is_gate_enabled() -> bool:
    return bool(get_configured_password())


def _get_signing_secret() -> bytes:
    global _CACHED_SECRET
    with _SECRET_LOCK:
        if _CACHED_SECRET:
            return _CACHED_SECRET
        try:
            with open(_SECRET_PATH, "rb") as f:
                raw = f.read().strip()
            if len(raw) >= 32:
                _CACHED_SECRET = raw
                return _CACHED_SECRET
        except OSError:
            pass

        os.makedirs(os.path.dirname(_SECRET_PATH), exist_ok=True)
        new_secret = secrets.token_hex(32).encode("ascii")
        tmp_path = _SECRET_PATH + ".tmp"
        with open(tmp_path, "wb") as f:
            f.write(new_secret)
        os.replace(tmp_path, _SECRET_PATH)
        try:
            os.chmod(_SECRET_PATH, 0o600)
        except OSError:
            pass
        _CACHED_SECRET = new_secret
        return _CACHED_SECRET


def make_token(purpose: str, ttl_sec: int) -> str:
    exp = int(time.time()) + max(60, int(ttl_sec))
    msg = f"{purpose}:{exp}".encode("utf-8")
    sig = hmac.new(_get_signing_secret(), msg, hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def verify_token(token: str, purpose: str) -> bool:
    raw = (token or "").strip()
    if "." not in raw:
        return False
    exp_str, sig = raw.split(".", 1)
    try:
        exp = int(exp_str)
    except ValueError:
        return False
    if exp <= int(time.time()):
        return False
    expected = hmac.new(_get_signing_secret(), f"{purpose}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def verify_password(candidate: str) -> bool:
    expected = get_configured_password()
    if not expected:
        return True
    cand_hash = hashlib.sha256((candidate or "").encode("utf-8")).digest()
    exp_hash = hashlib.sha256(expected.encode("utf-8")).digest()
    return hmac.compare_digest(cand_hash, exp_hash)


def check_rate_limit(ip: str) -> bool:
    """Return True if login attempt is allowed, False if temporarily locked out."""
    now = time.monotonic()
    key = (ip or "unknown").strip()
    with _RATE_LOCK:
        recent = [ts for ts in _FAILED_ATTEMPTS.get(key, []) if (now - ts) < _WINDOW_SEC]
        if recent:
            _FAILED_ATTEMPTS[key] = recent
        else:
            _FAILED_ATTEMPTS.pop(key, None)
        return len(recent) < _MAX_ATTEMPTS


def record_failure(ip: str) -> None:
    now = time.monotonic()
    key = (ip or "unknown").strip()
    with _RATE_LOCK:
        recent = [ts for ts in _FAILED_ATTEMPTS.get(key, []) if (now - ts) < _WINDOW_SEC]
        recent.append(now)
        _FAILED_ATTEMPTS[key] = recent


def clear_failures(ip: str) -> None:
    key = (ip or "unknown").strip()
    with _RATE_LOCK:
        _FAILED_ATTEMPTS.pop(key, None)
