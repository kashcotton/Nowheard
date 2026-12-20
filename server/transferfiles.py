from __future__ import annotations

import csv
import io
import re
from typing import Any, Iterator

import matching

MAX_TEXT = 10 * 1024 * 1024
MAX_SONGS = 20_000

COLUMNS = {
    "title": ("trackname", "title", "song", "name", "track", "songname", "songtitle"),
    "artist": ("artistname", "artistnames", "artist", "artists", "trackartist", "trackartists"),
    "album": ("album", "albumname", "albumtitle"),
    "isrc": ("isrc", "trackisrc"),
    "playlist": ("playlistname", "playlist"),
    "kind": ("type",),
    "duration_ms": ("durationms", "trackdurationms"),
}

VERSION = re.compile(r"^(?:[\w\s'’.]*\b)?(?:remix|edit|mix|live|version|remaster(?:ed)?|instrumental|acoustic|demo|bootleg|vip)\b(?:\s+\d{4})?$", re.IGNORECASE)


class ListProblem(ValueError):
    pass


def song(title: Any, artist: Any, album: Any = "", isrc: Any = "", duration: Any = 0, artwork: Any = "", ref: Any = "") -> dict[str, Any]:
    code = re.sub(r"[^A-Z0-9]", "", str(isrc or "").upper())
    try:
        seconds = max(0, int(float(duration or 0)))
    except (TypeError, ValueError, OverflowError):
        seconds = 0
    return {
        "title": str(title or "").strip()[:400],
        "artist": str(artist or "").strip()[:400],
        "album": str(album or "").strip()[:400],
        "isrc": code if len(code) == 12 else "",
        "duration": seconds,
        "artwork": str(artwork or "") if str(artwork or "").startswith("https://") else "",
        "source_ref": str(ref or "")[:200],
    }


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _columns(header: list[str]) -> dict[str, int]:
    names = [_plain(h) for h in header]
    found: dict[str, int] = {}
    for field, options in COLUMNS.items():
        for option in options:
            if option in names:
                found[field] = names.index(option)
                break
    return found


def _csv_rows(text: str) -> tuple[dict[str, int], Iterator[list[str]]]:
    first = text.split("\n", 1)[0]
    delimiter = max(",;\t", key=first.count)
    rows = csv.reader(io.StringIO(text), delimiter=delimiter)
    header = next(rows, [])
    return _columns(header), rows


def _split_line(line: str) -> tuple[str, str]:
    line = re.sub(r"^\s*\d{1,5}[.)]\s+", "", line).strip()
    parts = re.split(r"\s+[-–—]\s+|\t", line, maxsplit=1)
    return (parts[1], parts[0]) if len(parts) == 2 else (line, "")


def read_text(text: str, name: str = "") -> list[dict[str, Any]]:
    if len(text) > MAX_TEXT:
        raise ListProblem("That file is too large. Split it into smaller files.")
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    title = re.sub(r"\.(csv|txt|m3u8?|tsv)$", "", name.strip(), flags=re.IGNORECASE)[:200] or "My Songs"
    lists: dict[str, dict[str, Any]] = {}

    def add(where: str, kind: str, item: dict[str, Any]) -> None:
        if item["title"]:
            lists.setdefault(where, {"name": where, "kind": kind, "songs": []})["songs"].append(item)

    try:
        columns, rows = _csv_rows(text)
        if "title" in columns and "artist" in columns:
            for row in rows:
                def cell(field: str) -> str:
                    at = columns.get(field, -1)
                    return row[at].strip() if 0 <= at < len(row) else ""

                kind = "likes" if cell("kind").lower() in ("favorite", "favourite", "liked") else "playlist"
                ms = re.sub(r"\D", "", cell("duration_ms"))
                add(cell("playlist")[:200] or title, kind, song(cell("title"), cell("artist"), cell("album"), cell("isrc"), int(ms or 0) // 1000))
        else:
            seconds = 0
            pending = ""
            for line in text.split("\n"):
                line = line.strip()
                info = re.match(r"#EXTINF:\s*(-?\d+)[^,]*,(.*)$", line)
                if info:
                    seconds, pending = max(0, int(info.group(1))), info.group(2)
                    track, artist = _split_line(pending)
                    add(title, "playlist", song(track, artist, duration=seconds))
                elif line.startswith("#") or not line:
                    continue
                elif pending:
                    pending = ""
                else:
                    track, artist = _split_line(line)
                    add(title, "playlist", song(track, artist))
    except csv.Error:
        raise ListProblem("That file couldn't be read. Save it as CSV or plain text and try again.") from None
    found = list(lists.values())
    total = sum(len(x["songs"]) for x in found)
    if not total:
        raise ListProblem("No songs were found. Use a CSV with song and artist columns, or one “Artist - Song” per line.")
    if total > MAX_SONGS:
        raise ListProblem(f"That file has {total:,} songs. The most at once is {MAX_SONGS:,}.")
    return found


def tidy(title: str, artist: str, uploader: str) -> tuple[str, str]:
    title = re.sub(r"\s*[\[(](?:free\s*(?:download|dl)|out now)[^\])]*[\])]", "", title, flags=re.IGNORECASE) or title
    parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
    if len(parts) == 2 and all(parts):
        lead = matching.fold(parts[0])
        if artist:
            if lead and lead == matching.fold(artist):
                title = parts[1]
        elif not VERSION.search(parts[1]) or lead == matching.fold(uploader):
            artist, title = parts
    return artist or uploader, title


def _soundcloud_song(raw: dict[str, Any]) -> dict[str, Any]:
    def text(key: str) -> str:
        return re.sub(r"\s+", " ", str(raw.get(key) or "")).strip()

    artist, title = tidy(text("title"), text("artist"), text("uploader"))
    return song(title, artist, text("album"), text("isrc"), raw.get("duration"), text("artwork"), text("url"))


def read_soundcloud(songs: Any) -> list[dict[str, Any]]:
    rows = [x for x in songs if isinstance(x, dict) and x.get("title")] if isinstance(songs, list) else []
    if not rows:
        raise ListProblem("No songs were found on SoundCloud.")
    if len(rows) > MAX_SONGS:
        raise ListProblem(f"That has {len(rows):,} songs. The most at once is {MAX_SONGS:,}.")
    return [_soundcloud_song(x) for x in rows]


def write_csv(rows: Iterator[dict[str, Any]]) -> Iterator[str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Track name", "Artist name", "Album", "Playlist name", "ISRC", "Result"])
    for r in rows:
        writer.writerow([r["title"], r["artist"], r["album"], r["list_name"], r["isrc"], r["result"]])
        if buffer.tell() > 32_768:
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()
    yield buffer.getvalue()
