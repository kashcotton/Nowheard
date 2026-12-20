from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any, Callable, Optional

import regex

import matching
import people
import sources
import storage

log = logging.getLogger("nowheard.pipeline")

_RE_VIDEO_TAGS = re.compile(
    r"\s*[\(\[]\s*(?:official\s+(?:music\s+)?video|official\s+audio|official\s+lyric\s+video|lyric\s+video|lyrics|audio|hd|4k|hq)\s*[\)\]]",
    re.IGNORECASE,
)
_RE_REMASTER = re.compile(
    r"\s*[\(\[]\s*(?:\d{4}\s+)?(?:remaster(?:ed)?(?:\s+\d{4})?|deluxe(?:\s+edition)?|bonus\s+track|explicit|anniversary\s+edition|expanded\s+edition)\s*[\)\]]",
    re.IGNORECASE,
)
_RE_FEAT_PARENS = re.compile(
    r"\s*[\(\[]\s*(?:feat\.?|ft\.?|featuring)\s+[^\)\]]+[\)\]]",
    re.IGNORECASE,
)
_RE_FEAT_TAIL = re.compile(
    r"\s+(?:feat\.?|ft\.?|featuring)\s+.*$",
    re.IGNORECASE,
)


_rules_cache: dict[str, Any] = people.each(dict)
_executor: Optional[ThreadPoolExecutor] = None
_executor_lock = threading.Lock()
_record_lock = threading.Lock()


def _pool() -> ThreadPoolExecutor:
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="fanout")
        return _executor


def _cached_rules() -> list[dict[str, Any]]:
    gen = storage.write_generation()
    key = (str(storage.db_path()), gen)
    if _rules_cache.get("key") != key:
        _rules_cache["rules"] = storage.list_transformers()
        _rules_cache["key"] = key
    return _rules_cache["rules"]


RULE_SECONDS = 0.1
RULE_LENGTH = 300
_regex_cache: dict[str, Any] = {}


def _compile(pattern: str) -> Any:
    if pattern not in _regex_cache:
        if len(_regex_cache) > 256:
            _regex_cache.clear()
        try:
            _regex_cache[pattern] = regex.compile(pattern, regex.IGNORECASE)
        except (regex.error, OverflowError, RecursionError):
            _regex_cache[pattern] = None
    return _regex_cache[pattern]


def _swap_text(pattern: str, replacement: str, text: str) -> str:
    rx = _compile(pattern)
    if rx is None or not text:
        return text
    try:
        return rx.sub(replacement, text[:1000], timeout=RULE_SECONDS).strip()
    except TimeoutError:
        _regex_cache[pattern] = None
        log.warning("A title rule took too long and is being skipped: %s", pattern[:80])
    except (regex.error, IndexError):
        pass
    return text


def check_rule(pattern: str, replacement: str) -> str:
    if len(pattern) > RULE_LENGTH or len(replacement) > RULE_LENGTH:
        return "That rule is too long."
    try:
        rx = regex.compile(pattern, regex.IGNORECASE)
    except (regex.error, OverflowError, RecursionError) as exc:
        return f"That rule isn't valid: {exc}"
    try:
        for text in ("a" * 60 + "!", "Song Name (Official Video) [HD] " * 6 + "!", " " * 60 + "!"):
            rx.sub(replacement, text, timeout=RULE_SECONDS)
    except TimeoutError:
        return "That rule is too slow. Try a simpler one."
    except (regex.error, IndexError) as exc:
        return f"The replacement isn't valid: {exc}"
    return ""


def apply_transformers(
    track: str,
    artist: str,
    album: str = "",
    cfg: Optional[dict[str, str]] = None,
    rules: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, str, str]:
    c = cfg if cfg is not None else storage.get_all_config()
    t = (track or "").strip()
    a = (artist or "").strip()
    al = (album or "").strip()

    if c.get("tf_strip_video_tags", "1") == "1":
        t = _RE_VIDEO_TAGS.sub("", t).strip()
    if c.get("tf_strip_remaster", "0") == "1":
        t = _RE_REMASTER.sub("", t).strip()
        al = _RE_REMASTER.sub("", al).strip()
    if c.get("tf_strip_feat", "0") == "1":
        t = _RE_FEAT_PARENS.sub("", t).strip()
        t = _RE_FEAT_TAIL.sub("", t).strip()

    active_rules = rules if rules is not None else _cached_rules()
    for rule in active_rules:
        if not rule.get("enabled", True):
            continue
        pat = rule.get("pattern") or ""
        repl = rule.get("replacement") or ""
        field = rule.get("field") or "track"
        if not pat:
            continue
        if field in ("track", "all"):
            t = _swap_text(pat, repl, t)
        if field in ("artist", "all"):
            a = _swap_text(pat, repl, a)
        if field in ("album", "all"):
            al = _swap_text(pat, repl, al)

    return (t or track.strip()), (a or artist.strip()), al


SCROBBLE_CLIENTS = ("lastfm", "listenbrainz", "maloja")
SPOTIFY_LIVE_WINDOW = 1800
_echo_lock = threading.Lock()
_echoes: dict[tuple[str, str], float] = people.each(dict)


def _int_cfg(cfg: dict[str, str], key: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(cfg.get(key) or default)))
    except (TypeError, ValueError):
        return default


def listen_rule(cfg: dict[str, str]) -> dict[str, int]:
    return {"percent": _int_cfg(cfg, "scrobble_percent", 50, 1, 100), "cap": _int_cfg(cfg, "scrobble_max_seconds", 240, 30, 3600)}


def scrobble_threshold(duration: int, cfg: dict[str, str]) -> Optional[float]:
    pct = _int_cfg(cfg, "scrobble_percent", 50, 1, 100)
    cap = _int_cfg(cfg, "scrobble_max_seconds", 240, 30, 3600)
    if duration and duration > 0:
        if duration < 30:
            return None
        return min(duration * pct / 100.0, float(cap))
    return float(min(cap, 60))


def _note_echo(client: str, norm_key: str) -> None:
    now = time.monotonic()
    with _echo_lock:
        if len(_echoes) > 200:
            for k in [k for k, v in _echoes.items() if now - v > 1800]:
                _echoes.pop(k, None)
        _echoes[(client, norm_key)] = now


def is_echo(client: str, artist: str, track: str, window_seconds: int = 1200) -> bool:
    key = (client, sources.normalize_scrobble_key(artist, track))
    with _echo_lock:
        ts = _echoes.get(key)
    return ts is not None and (time.monotonic() - ts) < window_seconds


def _source_base(item: sources.SourceTrack) -> str:
    return (item.source or "unknown").split(":")[0].lower()


def _prepare(item: sources.SourceTrack, cfg: dict[str, str]) -> Optional[sources.SourceTrack]:
    track, artist, album = apply_transformers(item.track, item.artist, item.album, cfg=cfg)
    if sources.is_ignored_track(artist, track, cfg.get("ignore_keywords", "")):
        return None
    return replace(item, track=track, artist=artist, album=album)


def _targets(source_base: str, cfg: dict[str, str]) -> list[str]:
    out: list[str] = []
    if (cfg.get("client_lastfm_enabled") == "1" or cfg.get("apple_to_lastfm") == "1") and source_base != "lastfm":
        if storage.has_lastfm_scrobbler_configured(cfg):
            out.append("lastfm")
    if (cfg.get("client_listenbrainz_enabled") == "1" or cfg.get("apple_to_listenbrainz") == "1") and source_base != "listenbrainz":
        if cfg.get("listenbrainz_token"):
            out.append("listenbrainz")
    if (cfg.get("client_maloja_enabled") == "1" or cfg.get("maloja_enabled") == "1") and source_base != "maloja":
        if storage.has_maloja_configured(cfg):
            out.append("maloja")
    return out


def _enqueue_spotify(item: sources.SourceTrack, cfg: dict[str, str], recent_window: int) -> bool:
    if _source_base(item) == "spotify" or cfg.get("client_spotify_enabled", "1") == "0" or not cfg.get("spotify_sp_dc"):
        return False
    if recent_window > 0 and storage.recently_enqueued(item.track, item.artist, recent_window):
        return False
    queued = storage.enqueue_track(
        source=item.source,
        track=item.track,
        artist=item.artist,
        album=item.album,
        artwork=item.artwork,
        dedupe_key=item.dedupe_key,
        isrc=item.isrc,
        duration=int(item.duration or 0),
    )
    if queued:
        storage.record_endpoint_stat(
            "client",
            "spotify",
            status="active",
            detail=f"Queued: {item.track}",
            delivered_delta=1,
            last_event=f"{item.track} — {item.artist}",
        )
    return bool(queued)


def _deliver_to_client(
    client_name: str,
    track: str,
    artist: str,
    album: str,
    source_name: str,
    dedupe_key: str,
    ts: int,
    cfg: dict[str, str],
    lastfm_client: sources.LastFmClient,
    listenbrainz_client: sources.ListenBrainzClient,
    maloja_client: sources.MalojaClient,
    duration: int = 0,
    isrc: str = "",
) -> tuple[bool, str, bool]:
    try:
        if client_name == "lastfm":
            if not storage.has_lastfm_scrobbler_configured(cfg):
                return False, "Last.fm scrobbler not configured", False
            return lastfm_client.submit_scrobble(
                api_key=cfg["lastfm_api_key"],
                api_secret=cfg["lastfm_api_secret"],
                session_key=cfg["lastfm_session_key"],
                username=cfg["lastfm_username"],
                artist=artist,
                track=track,
                album=album,
                dedupe_key=dedupe_key,
                timestamp=ts,
                duration=duration,
            )
        if client_name == "listenbrainz":
            token = cfg.get("listenbrainz_token", "")
            if not token:
                return False, "ListenBrainz token not configured", False
            return listenbrainz_client.submit(
                token=token,
                artist=artist,
                track=track,
                album=album,
                timestamp=ts,
                base_url=cfg.get("listenbrainz_url", ""),
                duration=duration,
                isrc=isrc,
                source=source_name,
            )
        if client_name == "maloja":
            if not storage.has_maloja_configured(cfg):
                return False, "Maloja not configured", False
            return maloja_client.submit(
                url=cfg["maloja_url"],
                api_key=cfg["maloja_api_key"],
                artist=artist,
                track=track,
                album=album,
                timestamp=ts,
                duration=duration,
            )
    except Exception as exc:
        return False, str(exc), True
    return False, f"Unknown client: {client_name}", False


def _is_duplicate_msg(msg: str) -> bool:
    low = (msg or "").lower()
    return low.startswith("already") or "duplicate" in low


def _record_result(client_name: str, item: sources.SourceTrack, ts: int, ok: bool, msg: str, retry: bool) -> str:
    if ok:
        _note_echo(client_name, sources.normalize_scrobble_key(item.artist, item.track))
        storage.record_endpoint_stat(
            "client",
            client_name,
            status="active",
            detail=f"Scrobbled: {item.track}",
            delivered_delta=1,
            last_event=f"{item.track} — {item.artist}",
        )
        log.info("Scrobbled to %s: %s — %s", client_name, item.track, item.artist)
        return "scrobbled"
    if _is_duplicate_msg(msg):
        return "duplicate"
    if retry:
        storage.dlq_enqueue(
            client=client_name,
            source=item.source,
            track=item.track,
            artist=item.artist,
            album=item.album,
            artwork=item.artwork,
            isrc=item.isrc,
            played_at=ts,
            error=msg,
        )
        storage.record_endpoint_stat("client", client_name, status="error", detail=msg, failed_delta=1)
        log.warning("Queued to DLQ (%s): %s — %s (%s)", client_name, item.track, item.artist, msg)
        return "queued"
    storage.record_endpoint_stat("client", client_name, status="error", detail=msg, failed_delta=1)
    log.warning("Scrobble rejected by %s: %s — %s (%s)", client_name, item.track, item.artist, msg)
    return "failed"


def now_playing(
    item: sources.SourceTrack,
    cfg: dict[str, str],
    lastfm_client: sources.LastFmClient,
    listenbrainz_client: sources.ListenBrainzClient,
    maloja_client: sources.MalojaClient,
) -> dict[str, Any]:
    prepared = _prepare(item, cfg)
    if prepared is None:
        return {"queued_spotify": False, "ignored": True, "clients": {}}
    queued = _enqueue_spotify(prepared, cfg, recent_window=90)
    set_listening(prepared)
    storage.record_endpoint_stat(
        "source",
        _source_base(prepared),
        status="active",
        detail=f"Now playing: {prepared.track} — {prepared.artist}",
        last_event=f"{prepared.track} — {prepared.artist}",
    )
    sent: list[str] = []
    if cfg.get("now_playing_enabled", "1") != "0":
        norm = sources.normalize_scrobble_key(prepared.artist, prepared.track)
        for client_name in _targets(_source_base(prepared), cfg):
            if client_name == "lastfm":
                _note_echo("lastfm", norm)
                _pool().submit(
                    people.bound(lastfm_client.update_now_playing),
                    cfg["lastfm_api_key"],
                    cfg["lastfm_api_secret"],
                    cfg["lastfm_session_key"],
                    prepared.artist,
                    prepared.track,
                    prepared.album,
                    prepared.duration,
                )
                sent.append(client_name)
            elif client_name == "listenbrainz":
                _note_echo("listenbrainz", norm)
                _pool().submit(
                    people.bound(listenbrainz_client.playing_now),
                    cfg.get("listenbrainz_token", ""),
                    prepared.artist,
                    prepared.track,
                    prepared.album,
                    prepared.duration,
                    cfg.get("listenbrainz_url", ""),
                )
                sent.append(client_name)
    return {
        "queued_spotify": queued,
        "ignored": False,
        "track": prepared.track,
        "artist": prepared.artist,
        "album": prepared.album,
        "now_playing": sent,
        "clients": {},
    }


def same_song(a_title: str, a_artist: str, b_title: str, b_artist: str) -> bool:
    if sources.normalize_scrobble_key(a_artist, a_title) == sources.normalize_scrobble_key(b_artist, b_title):
        return True
    return matching.title_similarity(a_title, b_title) >= 0.85 and matching.artist_similarity(a_artist, [b_artist]) >= 0.7


def _family(source: str) -> str:
    base = (source or "").split(":")[0].lower()
    return base if base in ("ytmusic", "web") else ""


def _heard_elsewhere(item: sources.SourceTrack, ts: int) -> bool:
    ours = _family(item.source)
    window = max(90, min(240, int((item.duration or 200) * 0.6)))
    return any(
        _family(p["source"]) != ours and same_song(item.track, item.artist, p["track"], p["artist"])
        for p in storage.plays_between(ts - window, ts + window)
    )


def scrobble(
    item: sources.SourceTrack,
    cfg: dict[str, str],
    lastfm_client: sources.LastFmClient,
    listenbrainz_client: sources.ListenBrainzClient,
    maloja_client: sources.MalojaClient,
    timestamp: Optional[int] = None,
    spotify: bool = True,
) -> dict[str, Any]:
    prepared = _prepare(item, cfg)
    if prepared is None:
        return {"queued_spotify": False, "ignored": True, "clients": {}}
    ts = int(timestamp or prepared.played_at or time.time())
    norm = sources.normalize_scrobble_key(prepared.artist, prepared.track)
    base = {
        "ignored": False,
        "track": prepared.track,
        "artist": prepared.artist,
        "album": prepared.album,
        "played_at": ts,
    }
    with _record_lock:
        if storage.play_exists(norm, ts, sources.dedupe_window(prepared.duration)) or _heard_elsewhere(prepared, ts):
            return {**base, "queued_spotify": False, "duplicate": True, "clients": {}}

        queued = False
        if spotify and ts >= time.time() - SPOTIFY_LIVE_WINDOW:
            window = (prepared.duration + 60) if prepared.duration else 600
            queued = _enqueue_spotify(prepared, cfg, recent_window=min(900, window))

        storage.record_endpoint_stat(
            "source",
            _source_base(prepared),
            status="active",
            detail=f"{prepared.track} — {prepared.artist}",
            captured_delta=1,
            last_event=f"{prepared.track} — {prepared.artist}",
        )
        live_limit = (prepared.duration or 240) + 30
        if spotify and time.time() - ts < live_limit:
            cur = get_listening()
            if not cur or cur.get("norm") != norm:
                set_listening(prepared, started_at=float(ts))
        play_id = storage.record_play(
            prepared.source, prepared.track, prepared.artist, prepared.album,
            prepared.artwork, norm, ts, prepared.duration,
        )

    targets = _targets(_source_base(prepared), cfg)
    messages: dict[str, str] = {}
    statuses: dict[str, str] = {}
    if targets:
        futures = {
            name: _pool().submit(
                people.bound(_deliver_to_client),
                name,
                prepared.track,
                prepared.artist,
                prepared.album,
                prepared.source,
                prepared.dedupe_key,
                ts,
                cfg,
                lastfm_client,
                listenbrainz_client,
                maloja_client,
                prepared.duration,
                prepared.isrc,
            )
            for name in targets
        }
        for name, fut in futures.items():
            try:
                ok, msg, retry = fut.result(timeout=60)
            except Exception as exc:
                ok, msg, retry = False, str(exc), True
            messages[name] = msg
            statuses[name] = _record_result(name, prepared, ts, ok, msg, retry)
        storage.set_play_clients(play_id, statuses)

    return {**base, "queued_spotify": queued, "clients": messages, "statuses": statuses, "play_id": play_id}


def dispatch_track(
    item: sources.SourceTrack,
    cfg: dict[str, str],
    lastfm_client: sources.LastFmClient,
    listenbrainz_client: sources.ListenBrainzClient,
    maloja_client: sources.MalojaClient,
    timestamp: Optional[int] = None,
) -> dict[str, Any]:
    return scrobble(item, cfg, lastfm_client, listenbrainz_client, maloja_client, timestamp=timestamp, spotify=True)


@dataclass
class _Play:
    item: sources.SourceTrack
    norm: str
    started_at: float
    listened: float
    last_mono: float
    last_pos: Optional[float]
    playing: bool
    allow_scrobble: bool
    np_sent: bool = False
    scrobbled: bool = False


class PlayTracker:
    MAX_GAP = 120.0
    EXPIRE_SECONDS = 3600.0

    def __init__(self, clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic) -> None:
        self._plays: dict[tuple[str, str], _Play] = {}
        self._lock = threading.Lock()
        self._clock = clock
        self._mono = mono

    def active_plays(self) -> list[_Play]:
        with self._lock:
            return list(self._plays.values())

    def active(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "source": p.item.source,
                    "session": key[1],
                    "track": p.item.track,
                    "artist": p.item.artist,
                    "listened": int(max(p.listened, p.last_pos or 0)),
                    "duration": p.item.duration,
                    "playing": p.playing,
                    "scrobbled": p.scrobbled,
                }
                for key, p in self._plays.items()
            ]

    def _check(self, p: _Play, cfg: dict[str, str], actions: list[tuple[str, sources.SourceTrack]]) -> None:
        if p.scrobbled or not p.allow_scrobble:
            return
        threshold = scrobble_threshold(p.item.duration, cfg)
        if threshold is None:
            return
        if max(p.listened, p.last_pos or 0.0) >= threshold:
            p.scrobbled = True
            actions.append(("scrobble", replace(p.item, played_at=int(p.started_at), event="scrobble")))

    def update(
        self,
        source_key: str,
        items: list[sources.SourceTrack],
        cfg: dict[str, str],
        authoritative: bool = True,
        allow_scrobble: bool = True,
    ) -> list[tuple[str, sources.SourceTrack]]:
        now_w = self._clock()
        now_m = self._mono()
        actions: list[tuple[str, sources.SourceTrack]] = []
        with self._lock:
            seen: set[tuple[str, str]] = set()
            for it in items:
                key = (source_key, it.session or "default")
                seen.add(key)
                norm = sources.normalize_scrobble_key(it.artist, it.track)
                p = self._plays.get(key)
                restarted = (
                    p is not None
                    and p.norm == norm
                    and it.position is not None
                    and p.last_pos is not None
                    and it.position + 15 < p.last_pos
                    and it.position < 30
                )
                if p is None or p.norm != norm or restarted:
                    if p is not None:
                        self._finalize(p, now_m, cfg, actions)
                    pos0 = it.position or 0.0
                    p = _Play(
                        item=it,
                        norm=norm,
                        started_at=now_w - pos0,
                        listened=0.0,
                        last_mono=now_m,
                        last_pos=it.position,
                        playing=it.playing,
                        allow_scrobble=allow_scrobble,
                    )
                    self._plays[key] = p
                else:
                    gap = max(0.0, now_m - p.last_mono)
                    if p.playing:
                        if it.position is not None and p.last_pos is not None:
                            delta = it.position - p.last_pos
                            if 0 <= delta <= gap + 10:
                                p.listened += delta
                        else:
                            p.listened += min(gap, self.MAX_GAP)
                    p.last_mono = now_m
                    p.last_pos = it.position if it.position is not None else p.last_pos
                    p.playing = it.playing
                    if it.duration and not p.item.duration:
                        p.item = replace(p.item, duration=it.duration)
                if it.playing and not p.np_sent and it.event != "stop":
                    p.np_sent = True
                    actions.append(("now_playing", p.item))
                self._check(p, cfg, actions)
                if it.event == "stop":
                    self._plays.pop(key, None)

            for key in list(self._plays):
                p = self._plays[key]
                gone = authoritative and key[0] == source_key and key not in seen
                stale = (now_m - p.last_mono) > self.EXPIRE_SECONDS
                if gone or stale:
                    if gone:
                        self._finalize(p, now_m, cfg, actions)
                    self._plays.pop(key, None)
        return actions

    def _finalize(self, p: _Play, now_m: float, cfg: dict[str, str], actions: list[tuple[str, sources.SourceTrack]]) -> None:
        if p.playing and p.last_pos is None:
            p.listened += min(max(0.0, now_m - p.last_mono), self.MAX_GAP)
        self._check(p, cfg, actions)


def run_actions(
    actions: list[tuple[str, sources.SourceTrack]],
    cfg: dict[str, str],
    lastfm_client: sources.LastFmClient,
    listenbrainz_client: sources.ListenBrainzClient,
    maloja_client: sources.MalojaClient,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for kind, item in actions:
        if kind == "now_playing":
            results.append(now_playing(item, cfg, lastfm_client, listenbrainz_client, maloja_client))
        else:
            results.append(
                scrobble(item, cfg, lastfm_client, listenbrainz_client, maloja_client, spotify=True)
            )
    return results


def retry_dlq_item(
    entry: dict[str, Any],
    cfg: dict[str, str],
    lastfm_client: sources.LastFmClient,
    listenbrainz_client: sources.ListenBrainzClient,
    maloja_client: sources.MalojaClient,
) -> tuple[bool, str]:
    client_name = entry["client"]
    if client_name == "spotify":
        storage.enqueue_track(
            source=entry.get("source") or "dlq",
            track=entry["track"],
            artist=entry["artist"],
            album=entry.get("album", ""),
            artwork=entry.get("artwork", ""),
            dedupe_key=f"dlq-retry:{entry['id']}:{int(time.time())}",
            isrc=entry.get("isrc", ""),
            force=True,
        )
        storage.dlq_remove(entry["id"])
        return True, "Re-queued for Spotify playback"

    ok, msg, _ = _deliver_to_client(
        client_name=client_name,
        track=entry["track"],
        artist=entry["artist"],
        album=entry.get("album", ""),
        source_name=entry.get("source", "dlq"),
        dedupe_key=f"dlq:{entry['id']}",
        ts=int(entry.get("played_at") or time.time()),
        cfg=cfg,
        lastfm_client=lastfm_client,
        listenbrainz_client=listenbrainz_client,
        maloja_client=maloja_client,
        isrc=entry.get("isrc", ""),
    )
    if ok or _is_duplicate_msg(msg):
        storage.dlq_remove(entry["id"])
        if ok:
            storage.record_endpoint_stat(
                "client",
                client_name,
                status="active",
                detail=f"DLQ recovered: {entry['track']}",
                delivered_delta=1,
                last_event=f"{entry['track']} — {entry['artist']}",
            )
        return True, msg
    storage.dlq_mark_retry_failed(entry["id"], msg)
    storage.record_endpoint_stat("client", client_name, status="error", detail=msg, failed_delta=1)
    return False, msg


def process_due_dlq(
    cfg: dict[str, str],
    lastfm_client: sources.LastFmClient,
    listenbrainz_client: sources.ListenBrainzClient,
    maloja_client: sources.MalojaClient,
) -> int:
    due = storage.dlq_due(int(time.time()), limit=20)
    recovered = 0
    for entry in due:
        ok, _ = retry_dlq_item(entry, cfg, lastfm_client, listenbrainz_client, maloja_client)
        if ok:
            recovered += 1
    return recovered


_listening_lock = threading.Lock()
_listening: dict[str, Any] = people.each(dict)


def set_listening(item: sources.SourceTrack, started_at: Optional[float] = None, playing: bool = True) -> None:
    start = float(started_at if started_at is not None else time.time() - (item.position or 0.0))
    with _listening_lock:
        _listening.clear()
        _listening.update(
            {
                "track": item.track,
                "artist": item.artist,
                "album": item.album,
                "artwork": item.artwork,
                "duration": int(item.duration or 0),
                "started_at": start,
                "source": item.source,
                "playing": playing,
                "norm": sources.normalize_scrobble_key(item.artist, item.track),
            }
        )


def clear_listening(norm_key: str = "") -> None:
    with _listening_lock:
        if not norm_key or _listening.get("norm") == norm_key:
            _listening.clear()


def enrich_listening(artwork: str = "", duration: int = 0) -> None:
    with _listening_lock:
        if artwork and not _listening.get("artwork"):
            _listening["artwork"] = artwork
        if duration and not _listening.get("duration"):
            _listening["duration"] = int(duration)


def get_listening(now: Optional[float] = None) -> Optional[dict[str, Any]]:
    now = time.time() if now is None else now
    with _listening_lock:
        if not _listening:
            return None
        cur = dict(_listening)
    duration = cur.get("duration") or 0
    limit = duration + 30 if duration else 600
    if now - cur["started_at"] > limit:
        return None
    cur["elapsed"] = int(max(0.0, now - cur["started_at"]))
    return cur


def sync_tracker_listening(tracker: "PlayTracker") -> None:
    active = tracker.active_plays()
    if not active:
        return
    playing = [p for p in active if p.playing] or active
    p = max(playing, key=lambda x: x.last_mono)
    cur = get_listening()
    if cur and cur.get("norm") == p.norm and cur.get("playing") == p.playing:
        return
    set_listening(p.item, started_at=p.started_at, playing=p.playing)


def resend_play(
    play: dict[str, Any],
    clients: list[str],
    cfg: dict[str, str],
    lastfm_client: sources.LastFmClient,
    listenbrainz_client: sources.ListenBrainzClient,
    maloja_client: sources.MalojaClient,
) -> dict[str, str]:
    item = sources.SourceTrack(
        track=play["track"],
        artist=play["artist"],
        album=play.get("album") or "",
        artwork=play.get("artwork") or "",
        source=play.get("source") or "resend",
        dedupe_key=f"resend:{play['id']}:{int(time.time())}",
        duration=int(play.get("duration") or 0),
        played_at=int(play["played_at"]),
    )
    statuses = dict(play.get("clients") or {})
    for name in clients:
        if name not in SCROBBLE_CLIENTS:
            continue
        ok, msg, retry = _deliver_to_client(
            name, item.track, item.artist, item.album, item.source, item.dedupe_key,
            item.played_at, cfg, lastfm_client, listenbrainz_client, maloja_client, item.duration,
        )
        statuses[name] = _record_result(name, item, item.played_at, ok, msg, retry)
    storage.set_play_clients(int(play["id"]), statuses)
    return statuses
