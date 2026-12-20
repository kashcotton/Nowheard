from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import requests
from flask import has_request_context, request

import accounts
import hosted
import mailer
import netguard
import people
import sources
import storage

log = logging.getLogger("nowheard.watch")

KEEP_DAYS = 7
MOST_KINDS = 300
REMIND_AFTER = 12 * 3600
FACTS_EVERY = 600
HERE = Path(__file__).resolve().parent
NAMES = {
    "apple_music": "Apple Music", "lastfm": "Last.fm", "listenbrainz": "ListenBrainz", "plex": "Plex", "jellyfin": "Jellyfin", "subsonic": "Navidrome",
    "spotify": "Spotify", "ytmusic": "YouTube Music", "maloja": "Maloja",
}
_started = time.time()
_lock = threading.Lock()
_fresh: dict[tuple[int, str], dict[str, Any]] = {}
_facts: dict[str, Any] = {"at": 0.0, "people": {}}
_facts_lock = threading.Lock()
_pace: Callable[[], dict[str, Any]] = lambda: {}
_warned_before: set[str] = set()
_told: dict[str, float] = {}


def _name(value: Any) -> str:
    return NAMES.get(str(value), "A service")


def _why(exc: BaseException) -> str:
    inner, chain = exc, []
    while inner is not None and len(chain) < 8:
        chain.append(inner)
        reason = getattr(inner.args[0], "reason", None) if inner.args else None
        inner = reason if isinstance(reason, BaseException) else inner.__cause__ or inner.__context__
    if any(isinstance(e, netguard.Blocked) for e in chain):
        return "the address isn't allowed"
    if isinstance(exc, requests.exceptions.Timeout):
        return "it took too long"
    if isinstance(exc, requests.exceptions.HTTPError) and exc.response is not None:
        return f"it answered {int(exc.response.status_code)}"
    if isinstance(exc, requests.exceptions.ConnectionError):
        return "couldn't connect"
    if isinstance(exc, sqlite3.Error):
        return f"database problem ({type(exc).__name__})"
    return type(exc).__name__


def _where(exc: BaseException) -> str:
    for frame in reversed(traceback.extract_tb(exc.__traceback__)):
        path = Path(frame.filename)
        if path.parent == HERE:
            return f" in {path.name}, line {frame.lineno}"
    return ""


KNOWN: dict[str, Callable[[tuple], str]] = {
    "%s poll failed: %s": lambda a: f"{_name(a[0])} check failed: {_why(a[1]) if isinstance(a[1], BaseException) else 'unknown reason'}",
    "Queued to DLQ (%s): %s — %s (%s)": lambda a: f"{_name(a[0])} didn't take a scrobble. It will be sent again.",
    "Scrobble rejected by %s: %s — %s (%s)": lambda a: f"{_name(a[0])} refused a scrobble.",
    "Background check %s failed": lambda a: f"{_name(a[0])} check stopped",
}


def describe(record: logging.LogRecord) -> str:
    exc = record.exc_info[1] if record.exc_info and record.exc_info[1] else None
    args = record.args if isinstance(record.args, tuple) else ()
    if record.name == "app" or (has_request_context() and str(record.msg).startswith("Exception on")):
        text = f"Page error in {request.endpoint or 'an unknown page'}" if has_request_context() else "Page error"
    elif not record.name.startswith("nowheard"):
        text = f"Message from {re.sub(r'[^A-Za-z0-9._-]', '', record.name)[:40]}"
    elif record.msg in KNOWN and args:
        text = KNOWN[record.msg](args)
    else:
        blank = iter(args)

        def fill(_: re.Match) -> str:
            value = next(blank, None)
            return _why(value) if isinstance(value, BaseException) else str(value) if isinstance(value, int) and not isinstance(value, bool) and value < 1000 else "…"

        text = re.sub(r"%[-#0 +]*\d*(?:\.\d+)?[sdrif]", fill, str(record.msg))
        text = re.sub(r"(?:\s*[:(—-]\s*…\)?)+\.?$", "", text)
    if exc is not None:
        text = f"{text.rstrip('.')}: {_why(exc)}{_where(exc)}"
    return text[:200]


class ProblemHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)

    def emit(self, record: logging.LogRecord) -> None:
        if not hosted.on() or record.name == log.name:
            return
        try:
            what, who, now = describe(record), people.whoever(), int(time.time())
            with _lock:
                key = (now // 86400, what)
                if key not in _fresh and len(_fresh) >= MOST_KINDS:
                    return
                seen = _fresh.setdefault(key, {"count": 0, "people": set(), "first": now, "last": now, "bad": False})
                seen["count"] += 1
                seen["last"] = now
                seen["bad"] = seen["bad"] or record.levelno >= logging.ERROR
                if who != people.NOBODY:
                    seen["people"].add(who)
        except Exception:
            return


@contextmanager
def _book() -> Iterator[sqlite3.Connection]:
    path = storage.DB_PATH.parent / "service.db"
    conn = sqlite3.connect(path, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE IF NOT EXISTS problems (day INTEGER, what TEXT, count INTEGER, first_at INTEGER, last_at INTEGER, bad INTEGER, PRIMARY KEY (day, what))"
        )
        conn.execute("CREATE TABLE IF NOT EXISTS problem_people (day INTEGER, what TEXT, space TEXT, PRIMARY KEY (day, what, space))")
        conn.execute("CREATE TABLE IF NOT EXISTS told (what TEXT PRIMARY KEY, at INTEGER)")
        with conn:
            yield conn
        os.chmod(path, 0o600)
    finally:
        conn.close()


def write_down() -> None:
    with _lock:
        new = dict(_fresh)
        _fresh.clear()
    today = int(time.time()) // 86400
    with _book() as conn:
        for table in ("problems", "problem_people"):
            conn.execute(f"DELETE FROM {table} WHERE day <= ?", (today - KEEP_DAYS,))
        kinds = conn.execute("SELECT COUNT(*) FROM problems WHERE day = ?", (today,)).fetchone()[0]
        for (day, what), seen in new.items():
            known = conn.execute("SELECT 1 FROM problems WHERE day = ? AND what = ?", (day, what)).fetchone()
            if not known:
                if kinds >= MOST_KINDS:
                    continue
                kinds += 1
            conn.execute(
                "INSERT INTO problems (day, what, count, first_at, last_at, bad) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (day, what) DO UPDATE SET "
                "count = count + excluded.count, last_at = MAX(last_at, excluded.last_at), bad = MAX(bad, excluded.bad)",
                (day, what, seen["count"], seen["first"], seen["last"], int(seen["bad"])),
            )
            conn.executemany("INSERT OR IGNORE INTO problem_people (day, what, space) VALUES (?, ?, ?)", [(day, what, space) for space in seen["people"]])


def problems() -> list[dict[str, Any]]:
    write_down()
    with _book() as conn:
        rows = conn.execute(
            "SELECT p.what, SUM(p.count) AS count, MIN(p.first_at) AS first_at, MAX(p.last_at) AS last_at, MAX(p.bad) AS bad, "
            "(SELECT COUNT(DISTINCT space) FROM problem_people x WHERE x.what = p.what) AS people FROM problems p GROUP BY p.what ORDER BY last_at DESC LIMIT 100"
        ).fetchall()
    return [dict(r) for r in rows]


def clear_problems() -> None:
    with _lock:
        _fresh.clear()
    with _book() as conn:
        conn.execute("DELETE FROM problems")
        conn.execute("DELETE FROM problem_people")


def forget(space: str) -> None:
    with _lock:
        for seen in _fresh.values():
            seen["people"].discard(space)
    with _facts_lock:
        _facts["people"].pop(space, None)
    try:
        with _book() as conn:
            conn.execute("DELETE FROM problem_people WHERE space = ?", (space,))
    except sqlite3.Error as exc:
        log.warning("Couldn't tidy the service records: %s", type(exc).__name__)


def _read(path: str) -> str:
    try:
        return Path(path).read_text()
    except (OSError, UnicodeDecodeError):
        return ""


def memory() -> Optional[dict[str, int]]:
    limit, used, stat = _read("/sys/fs/cgroup/memory.max").strip(), _read("/sys/fs/cgroup/memory.current").strip(), _read("/sys/fs/cgroup/memory.stat")
    machine = {k: int(v) * 1024 for k, v in re.findall(r"^(\w+):\s+(\d+) kB", _read("/proc/meminfo"), re.M)}
    if limit.isdigit() and used.isdigit():
        spare = re.search(r"^inactive_file (\d+)", stat, re.M)
        return {"used": max(0, int(used) - int(spare[1] if spare else 0)), "total": int(limit)}
    if "MemTotal" in machine:
        return {"used": machine["MemTotal"] - machine.get("MemAvailable", 0), "total": machine["MemTotal"]}
    return None


def health() -> dict[str, Any]:
    disk = shutil.disk_usage(storage.DB_PATH.parent)
    try:
        load = os.getloadavg()[1]
    except OSError:
        load = 0.0
    return {
        "memory": memory(), "load": round(load, 2), "cores": os.cpu_count() or 1, "disk": {"free": disk.free, "total": disk.total},
        "up": int(time.time() - _started), "checks": _pace(), "mail": mailer.state(),
    }


def warnings(now: dict[str, Any]) -> list[dict[str, Any]]:
    out = []

    def add(what: str, text: str, tell: bool = True) -> None:
        out.append({"id": what, "text": text, "tell": tell})

    disk, mem, mail, checks = now["disk"], now["memory"], now["mail"], now["checks"]
    if disk["free"] < 2 * 1024**3 or disk["free"] < disk["total"] * 0.08:
        add("disk", f"Disk space is low. {disk['free'] / 1024**3:.1f} GB is left.")
    if mem and mem["used"] > mem["total"] * 0.9:
        add("memory", f"Memory is almost full. {mem['used'] / 1024**3:.1f} of {mem['total'] / 1024**3:.1f} GB is in use.")
    if now["load"] > now["cores"] * 1.5:
        add("load", "The processor has had more work than it can handle for 5 minutes.")
    if checks.get("slowest", 0) > 60:
        add("checks", f"Music checks are running up to {round(checks['slowest'])} seconds late.")
    if not mail["ready"]:
        add("mail-off", "Email isn't set up, so nobody can sign up or reset a password.", False)
    elif mail["failing"]:
        add("mail", "Emails aren't going out. Check your email provider and the SMTP settings.")
    if accounts.full():
        add("full", f"All {hosted.most_people()} accounts are used, so nobody else can sign up.", False)
    return out


def _fact(space: str) -> dict[str, Any]:
    path = storage.db_path(space)
    size = sum(p.stat().st_size for p in (path, Path(f"{path}-wal")) if p.exists())
    heard = None
    if path.exists():
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT played_at FROM plays WHERE import_id = 0 ORDER BY played_at DESC LIMIT 1").fetchone()
            heard = int(row[0]) if row else None
        except sqlite3.Error:
            heard = None
        finally:
            conn.close()
    return {"size": size, "heard": heard}


def facts(fresh: bool = False) -> dict[str, dict[str, Any]]:
    spaces = {u["space"] for u in storage.list_users()}
    with _facts_lock:
        old = fresh or time.time() - _facts["at"] > FACTS_EVERY
        for space in spaces if old else spaces - set(_facts["people"]):
            _facts["people"][space] = _fact(space)
        if old:
            _facts["at"] = time.time()
        return dict(_facts["people"])


def _days(then: Optional[int]) -> Optional[int]:
    return None if not then else max(0, int(time.time()) // 86400 - int(then) // 86400)


def everyone() -> list[dict[str, Any]]:
    known, nothing = facts(), {"size": 0, "heard": None}
    return [
        {
            "id": u["id"], "username": u["username"], "email": u["email"], "role": u["role"], "main": u["space"] == people.MAIN, "suspended": bool(u["suspended"]),
            "joined": u["created_at"], "signed_in": u["last_login"], "heard_days": _days(known.get(u["space"], nothing)["heard"]), "size": known.get(u["space"], nothing)["size"],
        }
        for u in storage.list_users()
    ]


def totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    week = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 7 * 86400))
    return {
        "accounts": len(rows), "most": hosted.most_people(), "new": sum(1 for r in rows if (r["joined"] or "") > week),
        "active": sum(1 for r in rows if r["heard_days"] is not None and r["heard_days"] < 7), "suspended": sum(1 for r in rows if r["suspended"]),
        "size": sum(r["size"] for r in rows),
    }


def alert_address() -> str:
    with people.acting_as(people.MAIN):
        return storage.get_config("service_alert_url")


def tell(address: str, text: str) -> None:
    sources.post_alert(address, "Nowheard", text, f"Nowheard: {text}")


def look() -> None:
    global _warned_before
    found = {w["id"]: w["text"] for w in warnings(health()) if w["tell"]}
    lasting = [what for what in found if what in _warned_before]
    _warned_before = set(found)
    address = alert_address()
    if not address or not lasting:
        return
    now = int(time.time())
    try:
        with _book() as conn:
            _told.update({r["what"]: max(r["at"], _told.get(r["what"], 0)) for r in conn.execute("SELECT what, at FROM told")})
    except sqlite3.Error:
        pass
    for what in lasting:
        if now - _told.get(what, 0) < REMIND_AFTER:
            continue
        try:
            tell(address, found[what])
        except Exception as exc:
            log.warning("Couldn't send an alert: %s", type(exc).__name__)
            continue
        _told[what] = now
        try:
            with _book() as conn:
                conn.execute("INSERT INTO told (what, at) VALUES (?, ?) ON CONFLICT (what) DO UPDATE SET at = excluded.at", (what, now))
        except sqlite3.Error:
            pass


def keep_watch(pause: float = 60) -> None:
    while True:
        for job in (write_down, look, facts):
            try:
                job()
            except Exception as exc:
                log.warning("The service check stopped: %s", type(exc).__name__)
        time.sleep(pause)


def start(pace: Callable[[], dict[str, Any]]) -> None:
    global _pace
    _pace = pace
    threading.Thread(target=keep_watch, daemon=True, name="watch").start()
