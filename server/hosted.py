from __future__ import annotations

import os
import re
import threading
import time
from collections import OrderedDict, deque

TURNED_OFF = {"spotify_sp_dc": "", "client_spotify_enabled": "0", "ytmusic_cookie": "", "ytmusic_scrobble": "0"}
NOT_OFFERED = frozenset({"spotify", "ytmusic"})
SLOWEST_CHECK = 15
JSON_BYTES = 4 * 1024**2
UPLOAD_PATHS = frozenset({"/api/import/upload"})
CLOSED = (
    "/blends", "/api/blends", "/api/playlists", "/api/control/", "/api/queue", "/api/override", "/api/seek", "/api/test-spotify",
    "/api/ytmusic/", "/api/transfer/connect/ytmusic", "/api/restore", "/api/players",
)
RESERVED = frozenset(
    "about abuse account admin administrator api app billing blog contact demo help home info join legal login logout mail me moderator news nobody "
    "nowheard official owner postmaster privacy root security server settings setup signup spotify staff status support system team terms webmaster www you".split()
)


def on() -> bool:
    return os.getenv("NOWHEARD_HOSTED", "").strip() == "1"


def _number(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, "") or default))
    except ValueError:
        return default


def address() -> str:
    return os.getenv("NOWHEARD_PUBLIC_URL", "").strip().rstrip("/")


def link(name: str) -> str:
    url = os.getenv(f"NOWHEARD_{name}_URL", "").strip()
    return url if url.startswith("https://") else ""


def most_people() -> int:
    return _number("NOWHEARD_MAX_PEOPLE", 100)


def person_bytes() -> int:
    return _number("NOWHEARD_MAX_PERSON_MB", 250) * 1024**2


def upload_bytes() -> int:
    return _number("NOWHEARD_MAX_UPLOAD_MB", 100) * 1024**2


def closed(path: str) -> bool:
    return any(path == p.rstrip("/") or path.startswith(p.rstrip("/") + "/") for p in CLOSED)


def name_problem(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,28}[A-Za-z0-9])", name):
        return "Use 2 to 30 letters, numbers, dashes, or underscores for your username."
    if name.lower() in RESERVED:
        return "That username is taken."
    return ""


class Allowance:
    def __init__(self, most: int, seconds: float, clock=time.monotonic) -> None:
        self.most, self.seconds = most, seconds
        self._clock = clock
        self._seen: OrderedDict[str, deque] = OrderedDict()
        self._lock = threading.Lock()

    def take(self, who: str) -> bool:
        now = self._clock()
        with self._lock:
            times = self._seen.setdefault(who, deque())
            self._seen.move_to_end(who)
            while times and times[0] <= now - self.seconds:
                times.popleft()
            while len(self._seen) > 20_000:
                self._seen.popitem(last=False)
            if len(times) >= self.most:
                return False
            times.append(now)
            return True


anything = Allowance(900, 60)
sign_ins = Allowance(30, 900)
sign_ups = Allowance(10, 3600)
mails = Allowance(4, 3600)
mails_all = Allowance(300, 3600)
downloads = Allowance(6, 3600)
uploads = Allowance(20, 3600)
checks = Allowance(30, 60)
