from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterator, Optional

import requests

import hosted
import matching
import services
import sources
import people
import storage
import transferfiles
from services import ServiceProblem, SlowDown

log = logging.getLogger("nowheard.transfer")

READY = matching.ACCEPT
CLOSE = 0.55
CHUNK = 100
CHOICES = 6
PAUSE_AFTER = 900
STAGES = {"reading": "_read_lists", "matching": "_match_songs", "adding": "_add_songs", "syncing": "_check_for_new"}
SYNC_EVERY = 3 * 3600
STATES = ("new", "ready", "check", "missing", "skipped", "added")
RESULTS = {"new": "Not checked", "ready": "Not added yet", "check": "Needs a look", "missing": "Not found", "skipped": "Skipped", "added": "Added"}
CHOICE_FIELDS = ("id", "title", "artist", "album", "artwork", "duration", "isrc", "url")

_services: dict[str, services.Service] = people.each(dict)
_make: Callable[[], dict[str, services.Service]] = dict
_lock = threading.Lock()
_lock_services = threading.RLock()
_turn: people.Turn = people.each(people.Turn)
_room = threading.Semaphore(2)


class Problem(RuntimeError):
    pass


class Busy(Problem):
    def __init__(self) -> None:
        super().__init__("Another transfer is still working. Wait for it to finish, or stop it first.")


class Stopped(Exception):
    pass


def setup(make: Callable[[], dict[str, services.Service]]) -> None:
    global _make
    _make = make


def available() -> dict[str, services.Service]:
    with _lock_services:
        if not _services:
            _services.update(_make())
        return {k: s for k, s in _services.items() if not (hosted.on() and k in hosted.NOT_OFFERED)}


def service(key: str) -> services.Service:
    found = available().get(key)
    if found is None:
        raise Problem("Choose a service from the list.")
    return found


def catalog() -> list[dict[str, Any]]:
    return [
        {"key": s.key, "name": s.name, "reads": s.reads, "writes": s.writes, "likes": s.likes, "connected": s.connected(), "lists": bool(s.likes), "signs_in": s.signs_in}
        for s in available().values()
    ]


def working() -> bool:
    return _turn.working()


def wait(timeout: float = 30) -> None:
    _turn.wait(timeout)


def stop() -> None:
    _turn.stop.set()


def _row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    for name in ("picked", "choices"):
        if name in item:
            item[name] = json.loads(item[name] or "null")
    return item


def get(transfer_id: int) -> dict[str, Any]:
    with storage.connect_db() as conn:
        row = conn.execute("SELECT * FROM transfers WHERE id = ?", (int(transfer_id),)).fetchone()
    if not row:
        raise Problem("That transfer no longer exists.")
    return dict(row)


def _update(transfer_id: int, **fields: Any) -> None:
    fields["updated_at"] = int(time.time())
    with storage.connect_db() as conn:
        conn.execute(f"UPDATE transfers SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", [*fields.values(), int(transfer_id)])


def _counts(transfer_id: int) -> dict[str, int]:
    out = dict.fromkeys(STATES, 0)
    with storage.connect_db() as conn:
        for row in conn.execute("SELECT state, COUNT(*) AS n FROM transfer_songs WHERE transfer_id = ? GROUP BY state", (int(transfer_id),)):
            out[row["state"]] = row["n"]
    return {**out, "total": sum(out.values())}


def public(transfer_id: int) -> dict[str, Any]:
    job = get(transfer_id)
    with storage.connect_db() as conn:
        lists = [dict(r) for r in conn.execute(
            "SELECT l.id, l.name, l.kind, l.target, l.cover, l.dest_url, l.notice, COUNT(s.id) AS total, "
            "COALESCE(SUM(s.state = 'added'), 0) AS added FROM transfer_lists l LEFT JOIN transfer_songs s ON s.list_id = l.id "
            "WHERE l.transfer_id = ? GROUP BY l.id ORDER BY l.position", (int(transfer_id),),
        )]
    return {
        **{k: job[k] for k in ("id", "source", "dest", "status", "note", "error", "sync", "synced_at", "created_at", "updated_at")},
        "can_sync": service(job["source"]).syncs and service(job["dest"]).syncs,
        "source_name": service(job["source"]).name, "dest_name": service(job["dest"]).name,
        "counts": _counts(transfer_id), "lists": lists,
    }


def recent(limit: int = 10) -> list[dict[str, Any]]:
    with storage.connect_db() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM transfers ORDER BY id DESC LIMIT ?", (int(limit),))]
    return [public(i) for i in ids]


def source_lists(key: str) -> list[dict[str, Any]]:
    s = service(key)
    if not s.connected():
        raise Problem(f"Connect {s.name} first.")
    return s.lists()


def find_link(url: str) -> tuple[str, str]:
    if "soundcloud.com/" in url:
        raise Problem("For SoundCloud, choose SoundCloud under From, then paste the link there.")
    for s in available().values():
        ref = s.link(url.strip())
        if ref:
            return s.key, ref
    raise Problem("That link isn't supported. Paste a playlist or album link from Spotify, Apple Music, YouTube Music, TIDAL, or Deezer.")


def create(source: str, dest: str, lists: list[dict[str, Any]], likes_to: str = "likes", songs: Optional[list[dict[str, Any]]] = None) -> int:
    src, dst = service(source), service(dest)
    if not src.reads or not dst.writes:
        raise Problem(f"Music can't be moved from {src.name} to {dst.name}.")
    if source == dest:
        raise Problem("Choose two different services.")
    if not dst.connected():
        raise Problem(f"Connect {dst.name} first.")
    if not lists:
        raise Problem("Choose at least one playlist.")
    now = int(time.time())
    with _lock:
        if working():
            raise Busy()
        with storage.connect_db() as conn:
            transfer_id = int(conn.execute(
                "INSERT INTO transfers (source, dest, status, stage, created_at, updated_at) VALUES (?, ?, 'paused', 'reading', ?, ?)",
                (source, dest, now, now),
            ).lastrowid)
            for i, item in enumerate(lists):
                target = "likes" if item.get("kind") == "likes" and likes_to == "likes" and dst.likes else "playlist"
                list_id = int(conn.execute(
                    "INSERT INTO transfer_lists (transfer_id, position, source_ref, kind, name, cover, target) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (transfer_id, i, str(item.get("id") or ""), item.get("kind") or "playlist", str(item.get("name") or "Playlist")[:200], str(item.get("cover") or ""), target),
                ).lastrowid)
                if songs is not None:
                    _insert_songs(conn, transfer_id, list_id, item["songs"])
                    conn.execute("UPDATE transfer_lists SET is_read = 1, notice = ? WHERE id = ?", (str(item.get("notice") or ""), list_id))
    resume(transfer_id)
    return transfer_id


def create_from_text(dest: str, text: str, name: str) -> int:
    found = transferfiles.read_text(text, name)
    return create("file", dest, found, songs=[])


def create_from_soundcloud(dest: str, data: dict[str, Any], likes_to: str) -> int:
    songs = transferfiles.read_soundcloud(data.get("songs"))
    likes = data.get("kind") == "likes"
    about = {"name": "SoundCloud Likes", "cover": ""} if likes else services.SoundCloud.about(str(data.get("url") or "")[:500])
    missed = data.get("missed") if type(data.get("missed")) is int else 0
    item = {
        "name": about["name"] or "SoundCloud Playlist", "cover": about["cover"], "kind": "likes" if likes else "playlist", "songs": songs,
        "notice": f"SoundCloud didn't share {missed:,} of the songs." if missed > 0 else "",
    }
    return create("soundcloud", dest, [item], likes_to, songs=[])


def _insert_songs(conn: sqlite3.Connection, transfer_id: int, list_id: int, songs: list[dict[str, Any]], first: int = 0) -> None:
    conn.executemany(
        "INSERT INTO transfer_songs (transfer_id, list_id, position, title, artist, album, isrc, duration, artwork, source_ref) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(transfer_id, list_id, first + i, s["title"], s["artist"], s["album"], s["isrc"], s["duration"], s["artwork"], s["source_ref"]) for i, s in enumerate(songs) if s["title"]],
    )


def resume(transfer_id: int) -> None:
    with _lock:
        job = get(transfer_id)
        if working():
            raise Busy()
        if job["status"] not in ("paused", "error"):
            raise Problem("That can't be done right now. Refresh the page and try again.")
        _update(transfer_id, status=job["stage"], error="", note="")
        _turn.start(_run, "transfer", _room, (transfer_id,))


def start_adding(transfer_id: int) -> None:
    with _lock:
        if working():
            raise Busy()
        if get(transfer_id)["status"] not in ("review", "done"):
            raise Problem("That can't be done right now. Refresh the page and try again.")
        if not _counts(transfer_id)["ready"]:
            raise Problem("There are no songs to add yet.")
        _update(transfer_id, status="paused", stage="adding", auto=0)
    resume(transfer_id)


def set_sync(transfer_id: int, on: bool) -> None:
    with _lock:
        job = get(transfer_id)
        if on and (job["status"] != "done" or not (service(job["source"]).syncs and service(job["dest"]).syncs)):
            raise Problem("This transfer can't be kept in sync.")
        _update(transfer_id, sync=int(on), synced_at=job["synced_at"] or int(time.time()))


def sync_now(transfer_id: int) -> None:
    with _lock:
        if working():
            raise Busy()
        job = get(transfer_id)
        if job["status"] == "done":
            _update(transfer_id, status="paused", stage="syncing", auto=1, synced_at=int(time.time()))
        elif not (job["auto"] and job["status"] in ("paused", "error")):
            raise Problem("Finish this transfer first.")
        else:
            _update(transfer_id, synced_at=int(time.time()))
    resume(transfer_id)


def keep_signed_in() -> None:
    youtube = available().get("ytmusic")
    if youtube and youtube.connected():
        youtube.renew()


def sync_due() -> None:
    if working():
        return
    with storage.connect_db() as conn:
        row = conn.execute(
            "SELECT id FROM transfers WHERE sync = 1 AND synced_at < ? AND (status = 'done' OR (auto = 1 AND status IN ('paused', 'error'))) ORDER BY synced_at LIMIT 1",
            (int(time.time()) - SYNC_EVERY,),
        ).fetchone()
    if row:
        try:
            sync_now(row["id"])
        except Problem as exc:
            log.info("Sync will try again later: %s", exc)


def delete(transfer_id: int) -> None:
    with _lock:
        job = get(transfer_id)
        if working() and job["status"] in STAGES:
            raise Busy()
        with storage.connect_db() as conn:
            for table in ("transfer_songs", "transfer_lists"):
                conn.execute(f"DELETE FROM {table} WHERE transfer_id = ?", (int(transfer_id),))
            conn.execute("DELETE FROM transfers WHERE id = ?", (int(transfer_id),))


def pause_all() -> list[int]:
    with storage.connect_db() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM transfers WHERE status IN ('reading', 'matching', 'adding', 'syncing') ORDER BY id DESC")]
    for transfer_id in ids:
        _update(transfer_id, status="paused", note="")
    return ids


def continue_after_restart() -> None:
    for transfer_id in pause_all()[:1]:
        try:
            resume(transfer_id)
        except Problem as exc:
            _update(transfer_id, error=str(exc))


def _run(transfer_id: int) -> None:
    try:
        while True:
            stage = get(transfer_id)["stage"]
            if stage not in STAGES:
                return
            globals()[STAGES[stage]](transfer_id)
            if stage == "adding":
                return
    except Stopped:
        _update(transfer_id, status="paused", note="")
    except SlowDown as slow:
        when = time.strftime("%H:%M", time.localtime(time.time() + slow.seconds))
        _update(transfer_id, status="paused", note="", error=f"{slow.service} isn't taking more requests right now. Continue after {when}. Your progress is saved.")
    except (ServiceProblem, Problem) as exc:
        _update(transfer_id, status="error", note="", error=str(exc))
    except requests.RequestException as exc:
        log.warning("Transfer %s lost its connection: %s", transfer_id, type(exc).__name__)
        _update(transfer_id, status="error", note="", error="The connection dropped. Your progress is saved, so you can continue.")
    except Exception as exc:
        log.exception("Transfer %s failed", transfer_id)
        _update(transfer_id, status="error", note="", error=f"Something went wrong: {exc}"[:300])


def _patient(transfer_id: int, work: Any, *args: Any) -> Any:
    waited = 0.0
    while True:
        if _turn.stop.is_set():
            raise Stopped()
        try:
            return work(*args)
        except SlowDown as slow:
            waited += slow.seconds
            if waited > PAUSE_AFTER:
                raise
            _update(transfer_id, note=f"{slow.service} asked for a short break. Continuing in a moment.")
            if _turn.stop.wait(slow.seconds):
                raise Stopped() from None
            _update(transfer_id, note="")


def _read_lists(transfer_id: int) -> None:
    job = get(transfer_id)
    src = service(job["source"])
    with storage.connect_db() as conn:
        waiting = [dict(r) for r in conn.execute("SELECT * FROM transfer_lists WHERE transfer_id = ? AND is_read = 0 ORDER BY position", (transfer_id,))]
    for item in waiting:
        data = _patient(transfer_id, src.read, item["source_ref"])
        with storage.connect_db() as conn:
            _insert_songs(conn, transfer_id, item["id"], data["songs"])
            conn.execute(
                "UPDATE transfer_lists SET is_read = 1, name = ?, description = ?, cover = ?, notice = ? WHERE id = ?",
                (str(data["name"])[:200], str(data["description"])[:300], str(data["cover"] or item["cover"]), data["notice"], item["id"]),
            )
    if not _counts(transfer_id)["total"]:
        raise Problem("There are no songs in what you chose.")
    if job["dest"] == "file":
        with storage.connect_db() as conn:
            conn.execute("UPDATE transfer_songs SET state = 'added' WHERE transfer_id = ?", (transfer_id,))
        _update(transfer_id, status="done", stage="done")
        return
    _update(transfer_id, status="matching", stage="matching")


def _same(s: dict[str, Any]) -> set[tuple[str, str]]:
    keys = {("song", sources.normalize_scrobble_key(s["artist"], s["title"]))}
    return keys | {(k, s[k]) for k in ("isrc", "source_ref") if s[k]}


def _check_for_new(transfer_id: int) -> None:
    src = service(get(transfer_id)["source"])
    with storage.connect_db() as conn:
        lists = [dict(r) for r in conn.execute("SELECT * FROM transfer_lists WHERE transfer_id = ? ORDER BY position", (transfer_id,))]
    for item in lists:
        data = _patient(transfer_id, src.read, item["source_ref"])
        known: set[tuple[str, str]] = set()
        last = -1
        with storage.connect_db() as conn:
            for r in conn.execute("SELECT position, title, artist, isrc, source_ref FROM transfer_songs WHERE list_id = ?", (item["id"],)):
                known |= _same(dict(r))
                last = max(last, r["position"])
            fresh = []
            for s in data["songs"]:
                keys = _same(s)
                if s["title"] and not keys & known:
                    known |= keys
                    fresh.append(s)
            _insert_songs(conn, transfer_id, item["id"], fresh, last + 1)
    _update(transfer_id, status="matching", stage="matching")


def _trim(c: dict[str, Any]) -> dict[str, Any]:
    return {k: c.get(k) or (0 if k == "duration" else "") for k in CHOICE_FIELDS}


def _judge(want: dict[str, Any], found: list[dict[str, Any]]) -> tuple[str, Optional[dict[str, Any]], list[dict[str, Any]]]:
    ranked = services.rank(want, found)
    choices = [_trim(c) for _, c in ranked[:CHOICES]]
    if not ranked:
        return "missing", None, []
    top = ranked[0][0]
    if top >= READY:
        return "ready", choices[0], choices
    return ("check" if top >= CLOSE else "missing"), None, choices


def _match_songs(transfer_id: int) -> None:
    dst = service(get(transfer_id)["dest"])
    with ThreadPoolExecutor(max_workers=dst.workers) as pool:
        while True:
            with storage.connect_db() as conn:
                batch = [_row(r) for r in conn.execute(
                    "SELECT * FROM transfer_songs WHERE transfer_id = ? AND state = 'new' ORDER BY list_id, position LIMIT ?", (transfer_id, CHUNK),
                )]
            if not batch:
                break
            exact = _patient(transfer_id, dst.by_code, [s["isrc"] for s in batch if s["isrc"]])
            done = [(s, ("ready", _trim(exact[s["isrc"]]), [_trim(exact[s["isrc"]])])) for s in batch if s["isrc"] in exact]
            _save_matches(done)
            rest = [s for s in batch if s["isrc"] not in exact]
            for start in range(0, len(rest), dst.workers * 2):
                group = rest[start : start + dst.workers * 2]
                found = list(pool.map(people.bound(lambda s: _patient(transfer_id, dst.search, s)), group))
                _save_matches([(s, _judge(s, f)) for s, f in zip(group, found)])
    if not get(transfer_id)["auto"]:
        _update(transfer_id, status="review", stage="review")
    elif _counts(transfer_id)["ready"]:
        _update(transfer_id, status="adding", stage="adding")
    else:
        _update(transfer_id, status="done", stage="done", auto=0)


def _save_matches(results: list[tuple[dict[str, Any], tuple[str, Optional[dict[str, Any]], list[dict[str, Any]]]]]) -> None:
    with storage.connect_db() as conn:
        conn.executemany(
            "UPDATE transfer_songs SET state = ?, picked = ?, choices = ? WHERE id = ?",
            [(state, json.dumps(picked), json.dumps(choices), s["id"]) for s, (state, picked, choices) in results],
        )


def _add_songs(transfer_id: int) -> None:
    dst = service(get(transfer_id)["dest"])
    with storage.connect_db() as conn:
        lists = [dict(r) for r in conn.execute("SELECT * FROM transfer_lists WHERE transfer_id = ? ORDER BY position", (transfer_id,))]
    for item in lists:
        order = "DESC" if item["target"] == "likes" else "ASC"
        with storage.connect_db() as conn:
            waiting = [_row(r) for r in conn.execute(f"SELECT * FROM transfer_songs WHERE list_id = ? AND state = 'ready' ORDER BY position {order}", (item["id"],))]
            already = {_row(r)["picked"]["id"] for r in conn.execute("SELECT picked FROM transfer_songs WHERE list_id = ? AND state = 'added'", (item["id"],))}
        if not waiting:
            continue
        ref = item["dest_ref"]
        if item["target"] == "playlist":
            if ref:
                already |= _patient(transfer_id, dst.existing, ref)
            else:
                ref, url = _patient(transfer_id, dst.create, item["name"], item["description"] or "Moved with Nowheard")
                with storage.connect_db() as conn:
                    conn.execute("UPDATE transfer_lists SET dest_ref = ?, dest_url = ? WHERE id = ?", (ref, url, item["id"]))
        for start in range(0, len(waiting), dst.batch):
            group = waiting[start : start + dst.batch]
            ids = [i for i in dict.fromkeys(s["picked"]["id"] for s in group) if i not in already]
            if ids:
                if item["target"] == "likes":
                    _patient(transfer_id, dst.like, ids)
                else:
                    _patient(transfer_id, dst.add, ref, ids)
            already.update(ids)
            with storage.connect_db() as conn:
                conn.executemany("UPDATE transfer_songs SET state = 'added' WHERE id = ?", [(s["id"],) for s in group])
    _update(transfer_id, status="done", stage="done", note="", auto=0)
    log.info("Transfer %s finished: %s songs added.", transfer_id, _counts(transfer_id)["added"])


def songs(transfer_id: int, state: str = "", offset: int = 0, limit: int = 50) -> dict[str, Any]:
    where, args = "s.transfer_id = ?", [int(transfer_id)]
    if state in STATES:
        where += " AND s.state = ?"
        args.append(state)
    with storage.connect_db() as conn:
        rows = conn.execute(
            "SELECT s.id, s.title, s.artist, s.album, s.duration, s.artwork, s.state, s.picked, s.choices, l.name AS list_name "
            f"FROM transfer_songs s JOIN transfer_lists l ON l.id = s.list_id WHERE {where} ORDER BY l.position, s.position LIMIT ? OFFSET ?",
            [*args, max(1, min(200, int(limit))), max(0, int(offset))],
        ).fetchall()
        total = conn.execute(f"SELECT COUNT(*) AS n FROM transfer_songs s WHERE {where}", args).fetchone()["n"]
    return {"items": [_row(r) for r in rows], "total": total}


def _editable(transfer_id: int) -> dict[str, Any]:
    job = get(transfer_id)
    if job["status"] not in ("review", "done") or job["dest"] == "file":
        raise Problem("Songs can be changed once matching has finished.")
    return job


def _clean_choice(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not str(raw.get("id") or "").isalnum():
        raise Problem("Choose a song from the list.")
    c = services.candidate(*(raw.get(k) for k in CHOICE_FIELDS[:5]), raw.get("duration") or 0, raw.get("isrc") or "", "")
    url = str(raw.get("url") or "")
    c["url"] = url if url.startswith("https://") else ""
    if not c["title"] or len(c["id"]) > 64:
        raise Problem("Choose a song from the list.")
    return c


def decide(transfer_id: int, song_id: int, action: str, choice: Any = None) -> dict[str, Any]:
    with _lock:
        _editable(transfer_id)
        with storage.connect_db() as conn:
            row = conn.execute("SELECT * FROM transfer_songs WHERE id = ? AND transfer_id = ?", (int(song_id), int(transfer_id))).fetchone()
            if not row:
                raise Problem("That song is no longer in this transfer.")
            s = _row(row)
            if s["state"] == "added":
                raise Problem("That song was already added.")
            if action == "pick":
                picked = _clean_choice(choice)
                choices = [picked] + [c for c in s["choices"] or [] if c["id"] != picked["id"]]
                state = "ready"
            elif action == "skip":
                picked, choices, state = None, s["choices"], "skipped"
            elif action == "undo":
                picked, choices = None, s["choices"]
                state = "check" if choices else "missing"
            else:
                raise Problem("Choose what to do with that song.")
            conn.execute("UPDATE transfer_songs SET state = ?, picked = ?, choices = ? WHERE id = ?", (state, json.dumps(picked), json.dumps(choices), int(song_id)))
    return _counts(transfer_id)


def decide_all(transfer_id: int, action: str, state: str = "") -> dict[str, Any]:
    with _lock:
        _editable(transfer_id)
        with storage.connect_db() as conn:
            if action == "skip":
                for name in [state] if state in ("check", "missing") else ["check", "missing"]:
                    conn.execute("UPDATE transfer_songs SET state = 'skipped' WHERE transfer_id = ? AND state = ?", (int(transfer_id), name))
            elif action == "suggested":
                conn.execute(
                    "UPDATE transfer_songs SET state = 'ready', picked = json_extract(choices, '$[0]') WHERE transfer_id = ? AND state = 'check' AND json_array_length(choices) > 0",
                    (int(transfer_id),),
                )
            else:
                raise Problem("Choose what to do with those songs.")
    return _counts(transfer_id)


def search(transfer_id: int, text: str) -> list[dict[str, Any]]:
    job = get(transfer_id)
    if not text.strip():
        raise Problem("Type a song or artist to search for.")
    try:
        return [_trim(c) for c in service(job["dest"]).find(text.strip()[:200]) if c["id"]][:12]
    except SlowDown as slow:
        raise Problem(f"{slow.service} asked for a short break. Try again in a moment.") from None


def rename(transfer_id: int, list_id: int, name: str) -> None:
    name = name.strip()[:100]
    if not name:
        raise Problem("Give the playlist a name.")
    with _lock:
        _editable(transfer_id)
        with storage.connect_db() as conn:
            conn.execute("UPDATE transfer_lists SET name = ? WHERE id = ? AND transfer_id = ? AND dest_ref = ''", (name, int(list_id), int(transfer_id)))


def export(transfer_id: int, only_left_out: bool = False) -> Iterator[str]:
    to_file = get(transfer_id)["dest"] == "file"
    where = "AND s.state != 'added'" if only_left_out else ""

    def rows() -> Iterator[dict[str, Any]]:
        last = (-1, -1)
        while True:
            with storage.connect_db() as conn:
                page = conn.execute(
                    "SELECT s.title, s.artist, s.album, s.isrc, s.state, s.position, l.position AS list_position, l.name AS list_name "
                    "FROM transfer_songs s JOIN transfer_lists l ON l.id = s.list_id "
                    f"WHERE s.transfer_id = ? AND (l.position, s.position) > (?, ?) {where} ORDER BY l.position, s.position LIMIT 500",
                    (int(transfer_id), *last),
                ).fetchall()
            if not page:
                return
            for r in page:
                yield {**dict(r), "result": "" if to_file else RESULTS[r["state"]]}
            last = (page[-1]["list_position"], page[-1]["position"])

    return transferfiles.write_csv(rows())
