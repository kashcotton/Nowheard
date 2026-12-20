from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Callable, Optional

import pipeline
import sources
import storage
import transferfiles
from services import ServiceProblem, SlowDown

SOURCE = "ytmusic"
KEEP = 200
COMPARE = 40
USUAL_LENGTH = 210
LIVE_GAP = 300
DAY = 86400
NOT_SONGS = ("PODCAST", "EPISODE", "AUDIOBOOK")


def entry(row: dict[str, Any]) -> dict[str, Any]:
    kind = str(row.get("videoType") or "")
    names = [re.sub(r"\s+-\s+Topic$", "", a["name"]).strip() for a in row.get("artists") or [] if a.get("name")]
    title = str(row.get("title") or "").strip()
    credit = " & ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
    if kind.endswith("_UGC"):
        credit, title = transferfiles.tidy(title, "", re.sub(r"VEVO$", "", credit).strip())
    elif kind and not kind.endswith("_ATV"):
        credit, title = transferfiles.tidy(title, credit, credit)
    pictures = row.get("thumbnails") or []
    cover = re.sub(r"=w\d+-h\d+", "=w544-h544", str(pictures[-1].get("url") or "")) if pictures else ""
    try:
        length = max(0, int(row.get("duration_seconds") or 0))
    except (TypeError, ValueError):
        length = 0
    return {
        "id": str(row.get("videoId") or f"{credit}|{title}"), "day": str(row.get("played") or ""), "title": title, "artist": credit,
        "album": str((row.get("album") or {}).get("name") or ""), "artwork": cover if cover.startswith("https://") else "", "duration": length,
        "song": bool(title and credit) and not any(word in kind for word in NOT_SONGS),
    }


def _is_today(item: dict[str, Any]) -> bool:
    return item["day"].strip().lower() == "today"


def _follows(new: list[list[Any]], old: list[list[Any]]) -> bool:
    at = 0
    for ref, today in new:
        while at < len(old) and not (old[at][0] == ref and (old[at][1] or not today)):
            at += 1
        if at == len(old):
            return False
        at += 1
    return True


def count_new(old: list[list[Any]], new: list[list[Any]]) -> int:
    enough = min(5, len(old))
    for k in range(len(new) + 1):
        rest = new[k:k + COMPARE]
        if len(rest) < enough:
            break
        if _follows(rest, old):
            return k
    known = {ref for ref, _ in old}
    return next((i for i, (ref, _) in enumerate(new) if ref in known), len(new))


def _length(item: dict[str, Any]) -> int:
    return item["duration"] or USUAL_LENGTH


def _midnight(now: float) -> float:
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def _bounds(item: dict[str, Any], since: float, now: float, midnight: float) -> tuple[float, float]:
    day = item["day"].strip().lower()
    if day == "today":
        low, high = midnight, now
    elif day == "yesterday":
        low, high = midnight - DAY, midnight
    else:
        low, high = since, midnight - DAY
    low, high = max(low, since), min(high, now)
    return (low, high) if high > low else (since, now)


def place(items: list[dict[str, Any]], since: float, now: float, previous: Optional[dict[str, Any]], cfg: dict[str, str], midnight: Optional[float] = None) -> list[tuple[dict[str, Any], float, bool]]:
    midnight = _midnight(now) if midnight is None else midnight
    gap = max(0.0, now - since)
    expected = previous["start"] + _length(previous) if previous else 0.0
    if gap <= LIVE_GAP:
        first = expected if since - 5 <= expected <= now else since + gap / (2 * len(items))
        step = (now - first) / len(items)
        starts = [first + i * step for i in range(len(items))]
        out = []
        for i, item in enumerate(items):
            need = pipeline.scrobble_threshold(item["duration"], cfg)
            heard = starts[i + 1] - starts[i] if i + 1 < len(items) else None
            out.append((item, starts[i], heard is None or (need is not None and heard + 5 >= need)))
        return out
    groups: list[tuple[tuple[float, float], list[dict[str, Any]]]] = []
    for item in items:
        where = _bounds(item, since, now, midnight)
        if groups and groups[-1][0] == where:
            groups[-1][1].append(item)
        else:
            groups.append((where, [item]))
    out = []
    for (low, high), group in groups:
        room = high - low
        if sum(_length(x) for x in group) <= room:
            at = high
            placed = []
            for item in reversed(group):
                at -= _length(item)
                placed.append((item, at, True))
            out.extend(reversed(placed))
            continue
        left = room
        keep = set()
        for i in range(len(group) - 1, -1, -1):
            need = pipeline.scrobble_threshold(group[i]["duration"], cfg)
            if need is not None and need <= left:
                keep.add(i)
                left -= need
        out.extend((item, low + (i + 0.5) * room / len(group), i in keep) for i, item in enumerate(group))
    return out


class OtherAccount(Exception):
    pass


def from_browser(raw: Any) -> list[dict[str, Any]]:
    def text(value: Any, most: int = 300) -> str:
        return value[:most] if isinstance(value, str) else ""

    rows = []
    for r in raw[:KEEP] if isinstance(raw, list) else []:
        if not isinstance(r, dict):
            continue
        artists = r.get("artists") if isinstance(r.get("artists"), list) else []
        length = r.get("seconds")
        rows.append(entry({
            "videoId": text(r.get("id"), 40), "title": text(r.get("title")), "artists": [{"name": text(a)} for a in artists[:20]], "album": {"name": text(r.get("album"))},
            "thumbnails": [{"url": text(r.get("cover"), 600)}], "duration_seconds": length if isinstance(length, int) and 0 <= length <= DAY else 0,
            "videoType": text(r.get("kind"), 60), "played": text(r.get("day"), 60),
        }))
    return rows


class Listener:
    def __init__(self, service: Any, clock: Callable[[], float] = time.time) -> None:
        self._service = service
        self._clock = clock
        self._lock = threading.Lock()
        self._next = 0.0
        self._failures = 0
        self._seen_cookie: Optional[str] = None

    def wake(self) -> None:
        self._next = 0.0
        self._failures = 0

    def forget(self) -> None:
        with self._lock:
            storage.set_source_state(SOURCE, "")
            self.wake()

    def poll(self, cfg: dict[str, str], play: Callable[[dict[str, Any], int], Any], show: Callable[[dict[str, Any], int], Any]) -> bool:
        with self._lock:
            now = self._clock()
            if cfg.get("ytmusic_cookie") != self._seen_cookie:
                self._seen_cookie = cfg.get("ytmusic_cookie")
                self.wake()
            if now < self._next and self._next - now < 3600:
                return False
            try:
                account, rows = self._service.history()
            except SlowDown as slow:
                self._wait(now, max(60, slow.seconds))
                raise
            except ServiceProblem:
                self._wait(now, 300)
                raise
            except Exception:
                self._wait(now, 30)
                raise
            self._failures = 0
            state = self._read(now, account, [entry(r) for r in rows], cfg, self._service.length)
            self._next = now + self._pause(state, now, cfg)
            self._send(state, play, show)
            return True

    @staticmethod
    def _send(state: dict[str, Any], play: Callable[[dict[str, Any], int], Any], show: Callable[[dict[str, Any], int], Any]) -> None:
        storage.set_source_state(SOURCE, json.dumps(state, separators=(",", ":")))
        shown = state.get("show")
        while state["due"]:
            item = state["due"][0]
            play(item, int(item["start"]))
            state["due"].pop(0)
            storage.set_source_state(SOURCE, json.dumps(state, separators=(",", ":")))
        if shown:
            show(shown, int(shown["start"]))

    def receive(
        self, account: str, items: Optional[list[dict[str, Any]]], midnight: Optional[float], switch: bool, cfg: dict[str, str],
        play: Callable[[dict[str, Any], int], Any], show: Callable[[dict[str, Any], int], Any],
    ) -> tuple[bool, float]:
        with self._lock:
            now = self._clock()
            saved = self._state()
            if saved.get("account", account) != account and not switch:
                raise OtherAccount()
            if items is None and not (saved.get("window") and saved["account"] == account):
                return False, 0
            if midnight is None or not 0 <= now - midnight <= DAY + 7200:
                midnight = None
            state = self._read(now, account, items, cfg, lambda ref: 0, midnight)
            state["changed"] = state["changed"] or now
            self._send(state, play, show)
            kept = items is None or state["window"] == self._window(items)
            pause = self._pause(state, now, cfg)
            return kept, 240 if pause >= 90 and now - state["changed"] > 7200 else max(30, pause)

    def last_read(self) -> float:
        return float(self._state().get("at") or self._clock())

    @staticmethod
    def _state() -> dict[str, Any]:
        try:
            return json.loads(storage.get_source_state(SOURCE) or "{}")
        except ValueError:
            return {}

    @staticmethod
    def _window(items: list[dict[str, Any]]) -> list[list[Any]]:
        return [[x["id"], _is_today(x)] for x in items[:KEEP]]

    def _wait(self, now: float, seconds: float) -> None:
        self._failures += 1
        self._next = now + min(1800, seconds * 2 ** min(5, self._failures - 1))

    def _read(
        self, now: float, account: str, items: Optional[list[dict[str, Any]]], cfg: dict[str, str], length: Callable[[str], int], midnight: Optional[float] = None
    ) -> dict[str, Any]:
        state = self._state()
        if items is None:
            state["show"] = None
            return self._settle(state, now, cfg)
        window = self._window(items)
        if not state.get("window") or state["account"] != account:
            return {"account": account, "window": window, "before": [], "at": now, "changed": 0, "now": None, "due": []}
        state["show"] = None
        current = state["now"]
        if not items:
            return state
        ids = [ref for ref, _ in window[:COMPARE]]
        fresh = count_new(state["window"], window)
        half = _length(current) / 2 if current else 60
        if fresh and now - state["changed"] < min(60, half) and ids in state["before"]:
            return state
        since = min(state["at"], now)
        if fresh:
            new = list(reversed(items[:fresh]))
            for item in new[-50:]:
                if item["song"] and not item["duration"]:
                    item["duration"] = length(item["id"])
            placed = place(new, since, now, current, cfg, midnight)
            if current and not current["done"]:
                self._finish(state, min(_length(current), placed[0][1] - current["start"]) + 5, cfg)
            for item, start, heard in placed[:-1]:
                if heard and item["song"]:
                    state["due"].append({**item, "start": start})
            item, start, heard = placed[-1]
            state["now"] = {**item, "start": start, "done": not heard or not item["song"]}
            if item["song"] and now - since <= LIVE_GAP and now - start < _length(item):
                state["show"] = state["now"]
            state["before"] = [[ref for ref, _ in state["window"][:COMPARE]], *state["before"]][:3]
            state["changed"] = now
        if fresh or window[0][0] == state["window"][0][0]:
            state["window"] = window
        return self._settle(state, now, cfg)

    def _settle(self, state: dict[str, Any], now: float, cfg: dict[str, str]) -> dict[str, Any]:
        if state["now"] and not state["now"]["done"]:
            self._finish(state, now - state["now"]["start"], cfg)
        state["at"] = now
        return state

    @staticmethod
    def _finish(state: dict[str, Any], heard: float, cfg: dict[str, str]) -> None:
        current = state["now"]
        need = pipeline.scrobble_threshold(current["duration"], cfg)
        if need is not None and heard >= need:
            state["due"].append({k: v for k, v in current.items() if k != "done"})
            current["done"] = True

    @staticmethod
    def _pause(state: dict[str, Any], now: float, cfg: dict[str, str]) -> float:
        current = state["now"]
        if current:
            need = pipeline.scrobble_threshold(current["duration"], cfg)
            if not current["done"] and need is not None:
                return max(4, min(20, current["start"] + need - now))
            end = current["start"] + _length(current)
            if now < end + 10:
                return max(5, min(25, end + 3 - now))
        quiet = now - state["changed"]
        return 20 if quiet < 900 else 45 if quiet < 5400 else 90


def track(item: dict[str, Any], start: int) -> sources.SourceTrack:
    return sources.SourceTrack(
        track=item["title"], artist=item["artist"], album=item["album"], artwork=item["artwork"], source=SOURCE,
        dedupe_key=f"ytm:{item['id']}:{start}", duration=item["duration"], played_at=start,
    )
