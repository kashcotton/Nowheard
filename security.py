from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from typing import Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ENC_PREFIX = "enc:v1:"

SENSITIVE_KEYS = frozenset(
    {
        "apple_private_key",
        "apple_user_token",
        "apple_dev_token",
        "spotify_sp_dc",
        "spotify_client_secret",
        "lastfm_api_key",
        "lastfm_api_secret",
        "lastfm_session_key",
        "listenbrainz_token",
        "ytmusic_cookie",
        "extension_token",
        "tidal_tokens",
        "spotify_listen_tokens",
        "webhook_token",
        "badge_token",
        "notify_webhook_url",
        "service_alert_url",
        "plex_token",
        "jellyfin_api_key",
        "subsonic_password",
        "maloja_api_key",
    }
)

_key_lock = threading.Lock()
_cached_key: Optional[bytes] = None
_cached_key_path: Optional[Path] = None


def _derive_key(raw: bytes) -> bytes:
    return hashlib.sha256(raw).digest()


def get_master_key(data_dir: Path) -> bytes:
    global _cached_key, _cached_key_path
    env_key = (os.getenv("NOWHEARD_ENCRYPTION_KEY") or os.getenv("AIRSCROBBLE_ENCRYPTION_KEY") or "").strip()
    if env_key:
        return _derive_key(env_key.encode("utf-8"))

    key_path = data_dir / ".master.key"
    with _key_lock:
        if _cached_key is not None and _cached_key_path == key_path:
            return _cached_key
        data_dir.mkdir(parents=True, exist_ok=True)
        if key_path.exists():
            raw = base64.b64decode(key_path.read_text().strip())
            if len(raw) == 32:
                _cached_key = raw
                _cached_key_path = key_path
                return _cached_key
        raw = secrets.token_bytes(32)
        key_path.write_text(base64.b64encode(raw).decode("ascii"))
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
        _cached_key = raw
        _cached_key_path = key_path
        return _cached_key


def reset_key_cache() -> None:
    global _cached_key, _cached_key_path
    with _key_lock:
        _cached_key = None
        _cached_key_path = None


def encrypt_value(plaintext: str, data_dir: Path) -> str:
    if not plaintext:
        return ""
    if plaintext.startswith(ENC_PREFIX):
        return plaintext
    return seal_value(plaintext, get_master_key(data_dir))


def seal_value(plaintext: str, key: bytes) -> str:
    nonce = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return ENC_PREFIX + base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def open_value(stored: str, key: bytes) -> Optional[str]:
    try:
        raw = base64.urlsafe_b64decode(stored[len(ENC_PREFIX) :].encode("ascii"))
        return AESGCM(key).decrypt(raw[:12], raw[12:], None).decode("utf-8")
    except Exception:
        return None


def _password_key(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=32768, r=8, p=1, dklen=32, maxmem=64 * 1024 * 1024)


def wrap_key(key: bytes, password: str) -> str:
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    sealed = AESGCM(_password_key(password, salt)).encrypt(nonce, key, None)
    return "key:v1:" + base64.urlsafe_b64encode(salt + nonce + sealed).decode("ascii")


def unwrap_key(wrapped: str, password: str) -> Optional[bytes]:
    try:
        raw = base64.urlsafe_b64decode(wrapped.removeprefix("key:v1:").encode("ascii"))
        return AESGCM(_password_key(password, raw[:16])).decrypt(raw[16:28], raw[28:], None)
    except Exception:
        return None


def decrypt_value(stored: str, data_dir: Path) -> str:
    if not stored:
        return ""
    if not stored.startswith(ENC_PREFIX):
        return stored
    token = stored[len(ENC_PREFIX) :]
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        nonce, ct = raw[:12], raw[12:]
        key = get_master_key(data_dir)
        return AESGCM(key).decrypt(nonce, ct, None).decode("utf-8")
    except Exception:
        return ""


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$" + base64.b64encode(salt).decode("ascii") + "$" + base64.b64encode(dk).decode("ascii")


_NOBODYS = hash_password(secrets.token_hex(16))


def waste_time(password: str) -> None:
    verify_password(password or "-", _NOBODYS)


def verify_password(password: str, stored_hash: str) -> bool:
    if not password or not stored_hash or not stored_hash.startswith("scrypt$"):
        return False
    try:
        parts = stored_hash.split("$")
        if len(parts) != 6:
            return False
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4])
        expected = base64.b64decode(parts[5])
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected))
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


class LoginRateLimiter:
    def __init__(self, max_attempts: int = 5, window_seconds: int = 900) -> None:
        self._max = max_attempts
        self._window = window_seconds
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def _prune(self, dq: deque, now: float) -> None:
        cutoff = now - self._window
        while dq and dq[0] < cutoff:
            dq.popleft()

    def is_blocked(self, ip: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            dq = self._hits.get(ip)
            if not dq:
                return False, 0
            self._prune(dq, now)
            if len(dq) >= self._max:
                retry_after = max(1, int(self._window - (now - dq[0])))
                return True, retry_after
            return False, 0

    def record_failure(self, ip: str) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 2000:
                self._hits.clear()
            dq = self._hits.setdefault(ip, deque())
            self._prune(dq, now)
            dq.append(now)

    def clear(self, ip: str) -> None:
        with self._lock:
            self._hits.pop(ip, None)
