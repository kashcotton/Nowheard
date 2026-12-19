from __future__ import annotations

import logging
import shutil
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import requests

import importfiles
import security
import sources
import storage

log = logging.getLogger("nowheard.importer")

BATCH = 500
ABANDONED_SECONDS = 86400
ONLINE = ("lastfm", "listenbrainz")
LASTFM_BLOCKED = (
    "Last.fm only lets Last.fm Pro API keys read listening history. "
    "Choose a file instead: any Last.fm export in CSV or JSON works. "
    "See How to get your Last.fm history without an API key."
)

_lock = threading.Lock()
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


class ImportProblem(RuntimeError):
    pass


class Busy(ImportProblem):
    def __init__(self) -> None:
        super().__init__("Another import is still working. Wait for it to finish, or stop it first.")


def files_dir(import_id: int) -> Path:
    return storage.DB_PATH.parent / "imports" / str(int(import_id))


def _files(import_id: int) -> list[Path]:
    folder = files_dir(import_id)
    return sorted(folder.iterdir()) if folder.is_dir() else []


def _remove_files(import_id: int) -> None:
    shutil.rmtree(files_dir(import_id), ignore_errors=True)


def working() -> bool:
    return _thread is not None and _thread.is_alive()


def wait(timeout: float = 30) -> None:
    thread = _thread
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout)


def public(job: dict[str, Any]) -> dict[str, Any]:
    summary = dict(job["summary"])
    return {
        **{k: job[k] for k in ("id", "kind", "label", "status", "scanned", "added", "total", "error", "created_at", "updated_at")},
        "summary": summary,
        "can_resume": job["status"] in ("paused", "error") and (job["kind"] in ONLINE or bool(_files(job["id"]))),
        "can_undo": job["added"] > 0 and job["status"] in ("done", "paused", "error"),
    }


def _launch(import_id: int, work: Callable[[dict[str, Any]], None], status: str) -> None:
    global _thread
    with _lock:
        if working():
            raise Busy()
        _stop.clear()
        storage.update_import(import_id, status=status, error="")

        def run() -> None:
            try:
                work(storage.get_import(import_id) or {})
            except (ImportProblem, importfiles.ImportFileError) as exc:
                storage.update_import(import_id, status="error", error=str(exc))
            except requests.RequestException as exc:
                log.warning("Import %s lost its connection: %s", import_id, type(exc).__name__)
                storage.update_import(import_id, status="error", error="The connection dropped. Your progress is saved, so you can resume.")
            except Exception as exc:
                log.exception("Import %s failed", import_id)
                storage.update_import(import_id, status="error", error=f"Something went wrong: {exc}"[:300])

        _thread = threading.Thread(target=run, daemon=True, name="importer")
        _thread.start()


def stop() -> None:
    _stop.set()


def add_files(uploads: Iterable[Any]) -> dict[str, Any]:
    if working():
        raise Busy()
    clean_abandoned()
    uploads = [u for u in uploads if u and u.filename]
    if not uploads:
        raise ImportProblem("Choose a file to import.")
    names = [str(u.filename).replace("\\", "/").rsplit("/", 1)[-1] for u in uploads]
    label = names[0] if len(names) == 1 else f"{names[0]} and {len(names) - 1} more"
    import_id = storage.create_import("file", label, "scanning")
    folder = files_dir(import_id)
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        for i, upload in enumerate(uploads):
            upload.save(folder / f"{i:03d}")
        _launch(import_id, _scan, "scanning")
    except Exception as exc:
        _remove_files(import_id)
        storage.delete_import(import_id)
        if isinstance(exc, OSError):
            raise ImportProblem("There isn't enough space to save that file.") from None
        raise
    return storage.get_import(import_id) or {}


def rescan(import_id: int, columns: Optional[dict[str, int]], header: bool, zone: str) -> None:
    job = _need(import_id, ("ready", "columns", "error"))
    if job["kind"] != "file" or job["scanned"] or not _files(import_id):
        raise ImportProblem("Choose the file again.")
    importfiles.time_zone(zone)
    params = {**job["params"], "zone": zone}
    if columns:
        params.update(columns=columns, header=header)
    storage.update_import(import_id, params=params)
    _launch(import_id, _scan, "scanning")


def _read(job: dict[str, Any]) -> Iterable[importfiles.Item]:
    p = job["params"]
    return importfiles.read_items(_files(job["id"]), p.get("zone", ""), p.get("columns"), p.get("header"))


def _scan(job: dict[str, Any]) -> None:
    import_id = job["id"]
    counts = {importfiles.PLAY: 0, importfiles.SHORT: 0, importfiles.OTHER: 0, importfiles.BAD: 0}
    formats: dict[str, int] = {}
    sample: list[dict[str, Any]] = []
    batch: list[dict[str, Any]] = []
    first = last = duplicates = seen = 0
    local_time = False
    try:
        for item in _read(job):
            if _stop.is_set():
                discard(import_id, force=True)
                return
            seen += 1
            counts[item.result] += 1
            formats[item.format] = formats.get(item.format, 0) + 1
            local_time = local_time or item.local_time
            if item.row:
                ts = item.row["played_at"]
                first, last = min(first or ts, ts), max(last, ts)
                if len(sample) < 4:
                    sample.append({k: item.row[k] for k in ("track", "artist", "album", "played_at")})
                batch.append(item.row)
            if len(batch) >= BATCH:
                duplicates += storage.count_already_here(batch)
                batch = []
            if seen % 5000 == 0:
                storage.update_import(import_id, total=counts[importfiles.PLAY])
    except importfiles.NeedsColumns as exc:
        storage.update_import(import_id, status="columns", summary={"rows": exc.rows, "guess": importfiles.guess_columns(exc.rows[0])})
        return
    duplicates += storage.count_already_here(batch)
    plays = counts[importfiles.PLAY]
    if not plays:
        if counts[importfiles.BAD]:
            raise ImportProblem("No plays with a song, artist, and readable date were found in this file.")
        raise ImportProblem("No listening history was found in this file. Choose a Last.fm, ListenBrainz, Spotify, or Nowheard export.")
    main = max(formats, key=lambda f: formats[f])
    storage.update_import(import_id, status="ready", total=seen, summary={
        "format": importfiles.FORMAT_NAMES.get(main, "File"),
        "plays": plays, "duplicates": duplicates, "first": first, "last": last, "sample": sample, "local_time": local_time,
        "zone": job["params"].get("zone") or "UTC",
        "short": counts[importfiles.SHORT], "other": counts[importfiles.OTHER], "bad": counts[importfiles.BAD],
    })


def start(import_id: int) -> None:
    job = _need(import_id, ("ready", "paused", "error"))
    if job["kind"] == "file":
        if not job["summary"].get("plays") or not _files(import_id):
            raise ImportProblem("Choose the file again.")
        _launch(import_id, _run_file, "running")
    else:
        _launch(import_id, _run_lastfm if job["kind"] == "lastfm" else _run_listenbrainz, "running")


def start_online(kind: str, username: str, secret: str = "", base_url: str = "") -> int:
    if working():
        raise Busy()
    params = {"username": username, "until": int(time.time())}
    if secret:
        params["secret"] = security.encrypt_value(secret, storage.DB_PATH.parent)
    if base_url:
        params["base_url"] = base_url
    import_id = storage.create_import(kind, username, "paused", params)
    start(import_id)
    return import_id


def undo(import_id: int) -> int:
    with _lock:
        if working():
            raise Busy()
        _need(import_id, ("done", "paused", "error"))
        removed = storage.remove_imported_plays(import_id)
        storage.update_import(import_id, status="undone", params={}, error="")
        _remove_files(import_id)
    log.info("Undid import %s: removed %s plays.", import_id, removed)
    return removed


def discard(import_id: int, force: bool = False) -> None:
    job = storage.get_import(import_id)
    if not job:
        return
    if not force and working():
        raise Busy()
    if job["added"]:
        raise ImportProblem("This import already added plays. Use Undo instead.")
    _remove_files(import_id)
    storage.delete_import(import_id)


def clean_abandoned() -> None:
    cutoff = time.time() - ABANDONED_SECONDS
    for job in storage.list_imports(100):
        if job["updated_at"] < cutoff and not job["added"] and job["kind"] == "file" and job["status"] in ("ready", "columns", "error"):
            discard(job["id"], force=True)


def continue_after_restart() -> None:
    for job in storage.list_imports(100):
        if job["status"] not in ("running", "scanning"):
            continue
        storage.update_import(job["id"], status="paused" if job["status"] == "running" else "error")
        try:
            if job["status"] == "running":
                start(job["id"])
            else:
                _launch(job["id"], _scan, "scanning")
        except ImportProblem as exc:
            storage.update_import(job["id"], error=str(exc))


def _need(import_id: int, statuses: tuple[str, ...]) -> dict[str, Any]:
    job = storage.get_import(import_id)
    if not job:
        raise ImportProblem("That import no longer exists.")
    if job["status"] not in statuses:
        raise ImportProblem("That can't be done right now. Refresh the page and try again.")
    return job


RETRIES = 7
PAUSE = 1.0
BACKOFF = 2
INCOMPLETE = "The service stopped sending your history partway. Your progress is saved, so you can resume later."


class _Progress:
    def __init__(self, job: dict[str, Any]) -> None:
        self.id = job["id"]
        self.scanned = job["scanned"]
        self.added = job["added"]

    def save(self, rows: list[dict[str, Any]], scanned: int, position: dict[str, Any], **extra: Any) -> None:
        with storage.connect_db():
            added = storage.import_plays(rows, import_id=self.id)
            storage.update_import(self.id, scanned=self.scanned + scanned, added=self.added + added, position=position, **extra)
        self.scanned += scanned
        self.added += added

    def finish(self, stopped: bool) -> None:
        if stopped:
            storage.update_import(self.id, status="paused")
            return
        storage.update_import(self.id, status="done", total=self.scanned, params={})
        _remove_files(self.id)
        log.info("Import %s finished: %s plays added, %s entries checked.", self.id, self.added, self.scanned)


def _run_file(job: dict[str, Any]) -> None:
    progress = _Progress(job)
    skip = int(job["position"].get("items") or 0)
    rows: list[dict[str, Any]] = []
    count = waiting = 0
    for item in _read(job):
        if _stop.is_set():
            break
        count += 1
        if count <= skip:
            continue
        waiting += 1
        if item.row:
            rows.append(item.row)
        if waiting >= BATCH:
            progress.save(rows, waiting, {"items": count})
            rows, waiting = [], 0
            time.sleep(0.005)
    if waiting:
        progress.save(rows, waiting, {"items": count})
    progress.finish(_stop.is_set())


def _get(http: Any, url: str, params: dict[str, Any], headers: Optional[dict[str, str]] = None, tries: int = 0) -> dict[str, Any]:
    for attempt in range(tries or RETRIES):
        if attempt and _stop.wait(min(60, 2**attempt * BACKOFF)):
            break
        try:
            r = http.get(url, params=params, headers={"User-Agent": "Nowheard", **(headers or {})}, timeout=30)
        except requests.RequestException:
            continue
        if r.status_code == 429 or r.status_code >= 500:
            continue
        try:
            body = r.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not body:
            if r.status_code < 400:
                continue
            body = {}
        problem = body.get("error") or r.status_code >= 400
        if problem:
            message = str(body.get("message") or body.get("error") or "")
            if body.get("error") == 33 or "pro required" in message.lower():
                raise ImportProblem(LASTFM_BLOCKED)
            raise ImportProblem(message[:200] or f"The service refused the request (error {r.status_code}).")
        _respect_limit(r)
        return body
    raise ImportProblem("The service isn't responding. Your progress is saved, so you can resume later.")


def _respect_limit(r: Any) -> None:
    limits = getattr(r, "headers", None) or {}
    try:
        left, reset = int(limits.get("X-RateLimit-Remaining", 99)), float(limits.get("X-RateLimit-Reset-In", 0))
    except (TypeError, ValueError):
        return
    if left <= 1:
        _stop.wait(min(60.0, max(0.0, reset)))


def _items(http: Any, username: str, key: str, until: int, page: int, limit: int = 200, tries: int = 0) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    body = _get(http, sources.LASTFM_API_BASE, {
        "method": "user.getRecentTracks", "user": username, "api_key": key, "format": "json", "limit": limit, "page": page, "to": until,
    }, tries=tries)
    recent = body.get("recenttracks")
    if not isinstance(recent, dict) or not isinstance(recent.get("@attr"), dict):
        raise ImportProblem(INCOMPLETE)
    raw = recent.get("track") or []
    return (raw if isinstance(raw, list) else [raw]), recent["@attr"]


def preview_online(kind: str, username: str, secret: str = "", base_url: str = "", http: Any = None) -> int:
    http = http or requests.Session()
    if kind == "lastfm":
        _, attr = _items(http, username, secret, int(time.time()), 1, 1, tries=3)
        return int(attr.get("total") or 0)
    return _listen_count(http, username, secret, base_url, tries=3)


def _listen_count(http: Any, username: str, token: str, base_url: str, tries: int = 0) -> int:
    body = _get(http, f"{_lb_user(username, base_url)}/listen-count", {}, _lb_headers(token), tries=tries)
    return int((body.get("payload") or {}).get("count") or 0)


def _lb_user(username: str, base_url: str) -> str:
    return f"{sources.ListenBrainzClient().resolve_base(base_url)}/user/{urllib.parse.quote(username, safe='')}"


def _lb_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Token {token}"} if token else {}


def _secret(job: dict[str, Any]) -> str:
    stored = job["params"].get("secret")
    return security.decrypt_value(stored, storage.DB_PATH.parent) if stored else ""


def _run_lastfm(job: dict[str, Any], http: Any = None) -> None:
    http = http or requests.Session()
    progress = _Progress(job)
    page = int(job["position"].get("page") or 0) + 1
    until = int(job["params"].get("until") or time.time())
    pages = page
    while page <= pages and not _stop.is_set():
        raw, attr = _items(http, job["params"]["username"], _secret(job), until, page)
        pages = int(attr.get("totalPages") or 0)
        items = [importfiles.lastfm_item(r) for r in raw if isinstance(r, dict)]
        items = [i for i in items if i.result != importfiles.OTHER]
        if not items and page < pages:
            raise ImportProblem(INCOMPLETE)
        progress.save([i.row for i in items if i.row], len(items), {"page": page}, total=int(attr.get("total") or 0))
        page += 1
        _stop.wait(0.25)
    progress.finish(_stop.is_set() and page <= pages)


def _run_listenbrainz(job: dict[str, Any], http: Any = None) -> None:
    http = http or requests.Session()
    progress = _Progress(job)
    params = job["params"]
    token, base_url = _secret(job), params.get("base_url", "")
    if not job["total"]:
        try:
            storage.update_import(job["id"], total=_listen_count(http, params["username"], token, base_url))
        except ImportProblem:
            pass
    before = int(job["position"].get("before") or params.get("until") or time.time())
    finished = False
    while not finished and not _stop.is_set():
        body = _get(http, f"{_lb_user(params['username'], base_url)}/listens", {"count": 1000, "max_ts": before}, _lb_headers(token))
        payload = body.get("payload") or {}
        if not isinstance(payload.get("listens"), list):
            raise ImportProblem(INCOMPLETE)
        listens = [i for i in payload["listens"] if isinstance(i, dict)]
        times = [int(i.get("listened_at") or 0) for i in listens]
        if not times:
            if 0 < int(payload.get("oldest_listen_ts") or 0) < before:
                raise ImportProblem(INCOMPLETE)
            finished = True
            break
        oldest = min(times)
        items = [importfiles.listenbrainz_item(i) for i in listens]
        following = oldest + 1 if oldest + 1 < before else oldest
        fresh = len(times) if following == oldest else sum(t > oldest for t in times)
        finished = following <= 0
        progress.save([i.row for i in items if i.row], fresh, {"before": following})
        before = following
        _stop.wait(PAUSE)
    progress.finish(_stop.is_set() and not finished)
