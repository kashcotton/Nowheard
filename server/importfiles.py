from __future__ import annotations

import csv
import io
import json
import re
import time
import zipfile
import zlib
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple, Optional
from zoneinfo import ZoneInfo

import hosted
import songkeys

PLAY, SHORT, OTHER, BAD = "play", "short", "other", "bad"
MIN_PLAYED_MS = 30_000
EARLIEST = 946_684_800
MAX_MEMBERS = 5000
MAX_UNPACKED = 4 * 1024**3
MAX_RECORD = 16 * 1024**2
PROBE = 50
CONTAINERS = ("plays", "scrobbles", "listens", "payload", "track", "items", "recenttracks")

FORMAT_NAMES = {
    "spotify": "Spotify",
    "listenbrainz": "ListenBrainz",
    "lastfm": "Last.fm",
    "nowheard": "Nowheard",
    "csv": "Spreadsheet",
}


class ImportFileError(ValueError):
    pass


class NeedsColumns(ImportFileError):
    def __init__(self, rows: list[list[str]]) -> None:
        super().__init__("Choose which column is which.")
        self.rows = rows


class Item(NamedTuple):
    result: str
    format: str = ""
    row: Optional[dict[str, Any]] = None
    local_time: bool = False


def time_zone(name: str) -> tzinfo:
    if not name or name == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(name)
    except Exception:
        raise ImportFileError("That time zone isn't available on this server. Use UTC instead.") from None


_DATE_FORMATS = ("%d %b %Y %H:%M", "%d %b %Y %H:%M:%S", "%d %b %Y, %H:%M", "%b %d, %Y %H:%M", "%b %d, %Y, %I:%M %p", "%d %B %Y %H:%M")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def parse_time(value: Any, zone: tzinfo) -> tuple[int, bool]:
    if value is None or isinstance(value, bool):
        return 0, False
    text = str(value).strip()
    ts = 0.0
    local = False
    if _NUMBER.fullmatch(text):
        ts = float(text)
        if ts > 1e14:
            ts /= 1e6
        elif ts > 1e11:
            ts /= 1e3
    elif text:
        moment = None
        try:
            moment = datetime.fromisoformat(text.replace(" UTC", "+00:00"))
        except ValueError:
            for fmt in _DATE_FORMATS:
                try:
                    moment = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
        if moment is None:
            return 0, False
        local = moment.tzinfo is None
        try:
            ts = (moment.replace(tzinfo=zone) if local else moment).timestamp()
        except (OverflowError, ValueError):
            return 0, False
    return (int(ts), local) if EARLIEST <= ts <= time.time() + 86400 else (0, False)


def _text(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("#text") or value.get("name") or ""
    return str(value or "").replace("\x00", "").strip()[:500]


def _whole(value: Any) -> int:
    try:
        return max(0, min(86400, int(float(value or 0))))
    except (TypeError, ValueError, OverflowError):
        return 0


_RE_SOURCE = re.compile(r"[\w:. \-]{1,60}")


def make_row(track: Any, artist: Any, album: Any, played_at: int, source: str, duration: int = 0, artwork: Any = "") -> Optional[dict[str, Any]]:
    title, name = _text(track), _text(artist)
    if not title or not name or not played_at:
        return None
    art = str(artwork or "").strip()
    return {
        "track": title,
        "artist": name,
        "album": _text(album),
        "artwork": art if art.startswith("https://") and len(art) < 1000 else "",
        "played_at": int(played_at),
        "duration": int(duration),
        "norm_key": songkeys.song_key(name, title),
        "source": source,
    }


def _item(fmt: str, row: Optional[dict[str, Any]], local: bool = False) -> Item:
    return Item(PLAY, fmt, row, local) if row else Item(BAD, fmt)


def _read_record(rec: Any, zone: tzinfo) -> Optional[Item]:
    if not isinstance(rec, dict):
        return None
    if "ms_played" in rec and "ts" in rec:
        title = rec.get("master_metadata_track_name")
        if not title:
            return Item(OTHER, "spotify")
        return _spotify(rec["ts"], rec["ms_played"], title, rec.get("master_metadata_album_artist_name"), rec.get("master_metadata_album_album_name"))
    if "msPlayed" in rec and "endTime" in rec:
        if "trackName" not in rec:
            return Item(OTHER, "spotify")
        return _spotify(rec["endTime"], rec["msPlayed"], rec["trackName"], rec.get("artistName"), "")
    if "track_metadata" in rec and "listened_at" in rec:
        return listenbrainz_item(rec)
    if "played_at" in rec and "track" in rec and "artist" in rec:
        ts, local = parse_time(rec["played_at"], zone)
        source = str(rec.get("source") or "")
        return _item("nowheard", make_row(
            rec["track"], rec["artist"], rec.get("album"), ts,
            source if _RE_SOURCE.fullmatch(source) else "import:nowheard", _whole(rec.get("duration")), rec.get("artwork"),
        ), local)
    if "name" in rec and "artist" in rec and ("date" in rec or "@attr" in rec):
        return lastfm_item(rec)
    if "track" in rec and "artist" in rec and "date" in rec:
        ts, local = parse_time(rec["date"], zone)
        return _item("lastfm", make_row(rec["track"], rec["artist"], rec.get("album"), ts, "import:lastfm"), local)
    return None


def _spotify(ended: Any, played_ms: Any, title: Any, artist: Any, album: Any) -> Item:
    ms = _number(played_ms)
    if ms < MIN_PLAYED_MS:
        return Item(SHORT, "spotify")
    ts, _ = parse_time(ended, timezone.utc)
    seconds = round(ms / 1000)
    return _item("spotify", make_row(title, artist, album, ts - seconds if ts else 0, "import:spotify", _whole(seconds)))


def _number(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def lastfm_item(rec: dict[str, Any]) -> Item:
    attr = rec.get("@attr")
    if isinstance(attr, dict) and str(attr.get("nowplaying")) == "true":
        return Item(OTHER, "lastfm")
    date = rec.get("date")
    ts, _ = parse_time(date.get("uts") if isinstance(date, dict) else date, timezone.utc)
    images = rec.get("image")
    art = next((i["#text"] for i in reversed(images) if isinstance(i, dict) and i.get("#text")), "") if isinstance(images, list) else ""
    return _item("lastfm", make_row(rec.get("name"), rec.get("artist"), rec.get("album"), ts, "import:lastfm", artwork=art))


def listenbrainz_item(rec: dict[str, Any]) -> Item:
    meta = rec.get("track_metadata")
    meta = meta if isinstance(meta, dict) else {}
    info = meta.get("additional_info")
    info = info if isinstance(info, dict) else {}
    ts, _ = parse_time(rec.get("listened_at"), timezone.utc)
    seconds = _whole(_number(info.get("duration_ms")) / 1000) or _whole(info.get("duration"))
    return _item("listenbrainz", make_row(meta.get("track_name"), meta.get("artist_name"), meta.get("release_name"), ts, "import:listenbrainz", seconds))


class _JsonStream:
    def __init__(self, stream: io.TextIOBase) -> None:
        self.stream = stream
        self.buf = ""
        self.pos = 0
        self.ended = False
        self.decode = json.JSONDecoder().raw_decode

    def _fill(self) -> bool:
        if self.ended:
            return False
        left = self.buf[self.pos:]
        if len(left) > MAX_RECORD:
            raise ImportFileError("This file has an entry that's too large to read.")
        more = self.stream.read(max(65536, len(left)))
        self.ended = not more
        self.buf, self.pos = left + more, 0
        return bool(more)

    def peek(self) -> str:
        while True:
            while self.pos < len(self.buf):
                ch = self.buf[self.pos]
                if ch not in " \t\r\n\ufeff":
                    return ch
                self.pos += 1
            if not self._fill():
                return ""

    def take(self, expected: str) -> None:
        if self.peek() != expected:
            raise ImportFileError("This file looks damaged or incomplete.")
        self.pos += 1

    def value(self) -> Any:
        self.peek()
        while True:
            try:
                out, end = self.decode(self.buf, self.pos)
                if end < len(self.buf) or self.ended:
                    self.pos = end
                    return out
            except (json.JSONDecodeError, RecursionError):
                if self.ended:
                    raise ImportFileError("This file looks damaged or incomplete.") from None
            self._fill()

    def records(self) -> Iterator[Any]:
        first = self.peek()
        if first == "[":
            yield from self._list()
        elif first == "{":
            yield from self._object()

    def _list(self) -> Iterator[Any]:
        self.take("[")
        if self.peek() == "]":
            self.pos += 1
            return
        while True:
            yield self.value()
            if self.peek() == "]":
                self.pos += 1
                return
            self.take(",")

    def _object(self) -> Iterator[Any]:
        self.take("{")
        if self.peek() == "}":
            self.pos += 1
            return
        while True:
            name = self.value()
            self.take(":")
            first = self.peek()
            if name in CONTAINERS and first == "[":
                yield from self._list()
            elif name in CONTAINERS and first == "{":
                yield from self._object()
            else:
                self.value()
            if self.peek() == "}":
                self.pos += 1
                return
            self.take(",")


def _flatten(rec: Any) -> Iterator[Any]:
    if isinstance(rec, list):
        for part in rec:
            yield from _flatten(part)
        return
    if isinstance(rec, dict):
        for name in CONTAINERS:
            inner = rec.get(name)
            if isinstance(inner, list) or (name == "recenttracks" and isinstance(inner, dict)):
                yield from _flatten(inner)
                return
    yield rec


_BROKEN = object()


def _json_records(stream: io.TextIOBase) -> Iterator[Any]:
    line = stream.readline(1024**2)
    while line and not line.strip("\ufeff \t\r\n"):
        line = stream.readline(1024**2)
    start = line.strip("\ufeff \t\r\n")
    if line.endswith("\n") and start.startswith("{") and start.endswith("}"):
        try:
            first = json.loads(start)
        except ValueError:
            first = None
        if first is not None:
            yield from _flatten(first)
            for line in iter(lambda: stream.readline(MAX_RECORD), ""):
                if line.strip():
                    try:
                        yield from _flatten(json.loads(line))
                    except ValueError:
                        yield _BROKEN
            return
    reader = _JsonStream(stream)
    reader.buf = line
    for rec in reader.records():
        yield from _flatten(rec)


def _json_items(stream: io.TextIOBase, zone: tzinfo) -> Iterator[Item]:
    held: list[Any] = []
    known = ""
    for rec in _json_records(stream):
        item = _read_record(rec, zone)
        if item is None and not known:
            held.append(rec)
            if len(held) >= PROBE:
                return
            continue
        if not known:
            known = item.format
            for _ in held:
                yield Item(BAD, known)
        yield item or Item(BAD, known)


COLUMN_NAMES = {
    "time": ("played_at", "uts", "timestamp", "listened_at", "utc_time", "datetime", "date_time", "played", "date", "time", "ts"),
    "track": ("track", "track_name", "trackname", "song", "song_name", "title", "name"),
    "artist": ("artist", "artist_name", "artistname", "track_artist", "artists"),
    "album": ("album", "album_name", "albumname", "release", "release_name"),
    "duration": ("duration", "duration_seconds", "seconds", "duration_ms"),
    "source": ("source",),
    "artwork": ("artwork",),
}


def guess_columns(header: list[str]) -> dict[str, int]:
    names = [re.sub(r"[^a-z0-9]+", "_", h.split("#")[0].lower()).strip("_") for h in header]
    found: dict[str, int] = {}
    for field, options in COLUMN_NAMES.items():
        for option in options:
            if option in names:
                found[field] = names.index(option)
                break
    return found


def _csv_items(stream: io.TextIOBase, zone: tzinfo, columns: Optional[dict[str, int]], header: Optional[bool], ask: bool) -> Iterator[Item]:
    lead = [line for line in (stream.readline(100_000) for _ in range(20)) if line]
    if not lead:
        return
    best, width = ",", 1
    for delimiter in ",;\t|":
        try:
            sizes = [len(r) for r in csv.reader(lead, delimiter=delimiter) if r]
        except csv.Error:
            continue
        common = max(set(sizes), key=sizes.count) if sizes else 1
        if common > width:
            best, width = delimiter, common
    rest = iter(lambda: stream.readline(100_000), "")
    rows = csv.reader((line.replace("\x00", "") for part in (lead, rest) for line in part), delimiter=best)
    try:
        first = next(rows)
    except (csv.Error, StopIteration):
        return
    ms = False
    fmt = "csv"
    if columns is None:
        columns = guess_columns([c.lstrip("\ufeff") for c in first])
        if all(f in columns for f in ("time", "track", "artist")):
            header = True
            if "source" in columns and "artwork" in columns:
                fmt = "nowheard"
            elif any(c.lower().lstrip("\ufeff") == "uts" or c.lower().startswith("date#") for c in first):
                fmt = "lastfm"
        elif len(first) == 4 and parse_time(first[3], zone)[0]:
            columns, header, fmt = {"artist": 0, "album": 1, "track": 2, "time": 3}, False, "lastfm"
        elif ask and len(first) >= 3:
            sample = [first]
            for row in rows:
                sample.append(row)
                if len(sample) == 4:
                    break
            raise NeedsColumns([[c[:80] for c in r[:20]] for r in sample])
        else:
            return
    if header and "duration" in columns and columns["duration"] < len(first):
        ms = "ms" in first[columns["duration"]].lower()

    def cell(row: list[str], field: str) -> str:
        i = columns.get(field, -1)
        return row[i] if 0 <= i < len(row) else ""

    def read(row: list[str]) -> Item:
        ts, local = parse_time(cell(row, "time"), zone)
        source = cell(row, "source") if fmt == "nowheard" else ""
        seconds = _number(cell(row, "duration")) / (1000 if ms else 1)
        return _item(fmt, make_row(
            cell(row, "track"), cell(row, "artist"), cell(row, "album"), ts,
            source if _RE_SOURCE.fullmatch(source) else f"import:{fmt}", _whole(seconds), cell(row, "artwork"),
        ), local)

    if not header:
        yield read(first)
    while True:
        try:
            row = next(rows)
        except StopIteration:
            return
        except csv.Error:
            yield Item(BAD, fmt)
            continue
        if row:
            yield read(row)


def _members(paths: list[Path]) -> Iterator[tuple[bool, Callable[[], Any]]]:
    for path in paths:
        if not zipfile.is_zipfile(path):
            yield True, lambda p=path: open(p, "rb")
            continue
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_MEMBERS or sum(e.file_size for e in entries) > (MAX_UNPACKED // 4 if hosted.on() else MAX_UNPACKED):
                raise ImportFileError("This zip file is too large to open safely.")
            wanted = [
                e for e in entries
                if not e.is_dir() and e.filename.lower().endswith((".json", ".jsonl", ".csv"))
                and "__MACOSX" not in e.filename and not e.filename.rsplit("/", 1)[-1].startswith(".")
            ]
            for entry in sorted(wanted, key=lambda e: e.filename):
                if entry.flag_bits & 1:
                    raise ImportFileError("This zip file is password protected. Unzip it first, then choose the files inside.")
                yield False, lambda a=archive, e=entry: a.open(e)


def _decode(raw: Any) -> io.TextIOWrapper:
    buffered = raw if hasattr(raw, "peek") else io.BufferedReader(raw)
    lead = buffered.peek(4)[:4]
    encoding = "utf-16" if lead[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    return io.TextIOWrapper(buffered, encoding=encoding, errors="replace", newline="")


def read_items(paths: list[Path], zone_name: str = "", columns: Optional[dict[str, int]] = None, header: Optional[bool] = None) -> Iterator[Item]:
    zone = time_zone(zone_name)
    try:
        for direct, opener in _members(paths):
            with opener() as raw:
                probe = (raw.peek(64)[:64]).lstrip(b"\xef\xbb\xbf\xff\xfe \t\r\n\x00")
                stream = _decode(raw)
                if probe[:1] in (b"{", b"["):
                    yield from _json_items(stream, zone)
                else:
                    yield from _csv_items(stream, zone, columns, header, direct)
                stream.detach()
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError):
        raise ImportFileError("This zip file looks damaged. Try downloading it again.") from None
