from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import hosted
import people
import security
import songkeys

log = logging.getLogger("nowheard.storage")

DB_PATH = Path("data/airscrobble.db")

ENV_MAP = {
    "source_mode": "SOURCE_MODE",
    "apple_mode": "APPLE_MODE",
    "apple_auth_server": "APPLE_AUTH_SERVER",
    "apple_team_id": "APPLE_TEAM_ID",
    "apple_key_id": "APPLE_KEY_ID",
    "apple_private_key": "APPLE_PRIVATE_KEY",
    "apple_dev_token": "APPLE_DEV_TOKEN",
    "apple_user_token": "APPLE_USER_TOKEN",
    "lastfm_api_key": "LASTFM_API_KEY",
    "lastfm_api_secret": "LASTFM_API_SECRET",
    "lastfm_session_key": "LASTFM_SESSION_KEY",
    "lastfm_username": "LASTFM_USERNAME",
    "lastfm_catchup": "LASTFM_CATCHUP",
    "apple_to_lastfm": "APPLE_TO_LASTFM",
    "listenbrainz_url": "LISTENBRAINZ_URL",
    "listenbrainz_username": "LISTENBRAINZ_USERNAME",
    "listenbrainz_token": "LISTENBRAINZ_TOKEN",
    "listenbrainz_catchup": "LISTENBRAINZ_CATCHUP",
    "apple_to_listenbrainz": "APPLE_TO_LISTENBRAINZ",
    "ignore_keywords": "IGNORE_KEYWORDS",
    "quiet_hours_start": "QUIET_HOURS_START",
    "quiet_hours_end": "QUIET_HOURS_END",
    "spotify_sp_dc": "SPOTIFY_SP_DC",
    "spotify_mode": "SPOTIFY_MODE",
    "spotify_client_id": "SPOTIFY_CLIENT_ID",
    "spotify_client_secret": "SPOTIFY_CLIENT_SECRET",
    "playback_length": "PLAYBACK_LENGTH",
    "min_stream_seconds": "MIN_STREAM_SECONDS",
    "poll_interval": "POLL_INTERVAL_SECONDS",
    "idle_sleep_minutes": "IDLE_SLEEP_MINUTES",
    "sync_paused": "SYNC_PAUSED",
    "webhook_token": "WEBHOOK_TOKEN",
    "badge_token": "BADGE_TOKEN",
    "notify_webhook_url": "NOTIFY_WEBHOOK_URL",
    "plex_url": "PLEX_URL",
    "plex_token": "PLEX_TOKEN",
    "plex_user": "PLEX_USER",
    "plex_enabled": "PLEX_ENABLED",
    "jellyfin_url": "JELLYFIN_URL",
    "jellyfin_api_key": "JELLYFIN_API_KEY",
    "jellyfin_user": "JELLYFIN_USER",
    "jellyfin_enabled": "JELLYFIN_ENABLED",
    "subsonic_url": "SUBSONIC_URL",
    "subsonic_user": "SUBSONIC_USER",
    "subsonic_password": "SUBSONIC_PASSWORD",
    "subsonic_enabled": "SUBSONIC_ENABLED",
    "ytmusic_scrobble": "YTMUSIC_SCROBBLE",
    "ytmusic_cookie": "YTMUSIC_COOKIE",
    "spotify_listen": "SPOTIFY_LISTEN",
    "spotify_listen_tokens": "SPOTIFY_LISTEN_TOKENS",
    "maloja_url": "MALOJA_URL",
    "maloja_api_key": "MALOJA_API_KEY",
    "maloja_enabled": "MALOJA_ENABLED",
    "client_spotify_enabled": "CLIENT_SPOTIFY_ENABLED",
    "client_lastfm_enabled": "CLIENT_LASTFM_ENABLED",
    "client_listenbrainz_enabled": "CLIENT_LISTENBRAINZ_ENABLED",
    "client_maloja_enabled": "CLIENT_MALOJA_ENABLED",
    "tf_strip_remaster": "TF_STRIP_REMASTER",
    "tf_strip_feat": "TF_STRIP_FEAT",
    "tf_strip_video_tags": "TF_STRIP_VIDEO_TAGS",
    "scrobble_percent": "SCROBBLE_PERCENT",
    "scrobble_max_seconds": "SCROBBLE_MAX_SECONDS",
    "now_playing_enabled": "NOW_PLAYING_ENABLED",
    "discord_rpc_enabled": "DISCORD_RPC_ENABLED",
    "discord_client_id": "DISCORD_CLIENT_ID",
    "discord_display_mode": "DISCORD_DISPLAY_MODE",
    "discord_button1_enabled": "DISCORD_BUTTON1_ENABLED",
    "discord_button1_label": "DISCORD_BUTTON1_LABEL",
    "discord_button1_platform": "DISCORD_BUTTON1_PLATFORM",
    "discord_button2_enabled": "DISCORD_BUTTON2_ENABLED",
    "discord_button2_label": "DISCORD_BUTTON2_LABEL",
    "discord_button2_url": "DISCORD_BUTTON2_URL",
}

DEFAULTS = {
    "source_mode": "apple_music",
    "apple_mode": "portal",
    "apple_auth_server": "https://nowheard.pages.dev",
    "lastfm_catchup": "1",
    "apple_to_lastfm": "0",
    "listenbrainz_url": "https://api.listenbrainz.org/1",
    "listenbrainz_catchup": "1",
    "apple_to_listenbrainz": "0",
    "spotify_mode": "free_web",
    "playback_length": "full",
    "min_stream_seconds": "42",
    "poll_interval": "5",
    "idle_sleep_minutes": "20",
    "sync_paused": "0",
    "plex_enabled": "0",
    "jellyfin_enabled": "0",
    "subsonic_enabled": "0",
    "ytmusic_scrobble": "0",
    "spotify_listen": "0",
    "maloja_enabled": "0",
    "client_spotify_enabled": "1",
    "client_lastfm_enabled": "0",
    "client_listenbrainz_enabled": "0",
    "client_maloja_enabled": "0",
    "tf_strip_remaster": "0",
    "tf_strip_feat": "0",
    "tf_strip_video_tags": "1",
    "scrobble_percent": "50",
    "scrobble_max_seconds": "240",
    "now_playing_enabled": "1",
    "discord_rpc_enabled": "0",
    "discord_client_id": "",
    "discord_display_mode": "artist",
    "discord_button1_enabled": "1",
    "discord_button1_label": "Listen to Track",
    "discord_button1_platform": "spotify",
    "discord_button2_enabled": "1",
    "discord_button2_label": "Nowheard on GitHub",
    "discord_button2_url": "https://github.com/kashcotton/Nowheard",
}


_local = threading.local()
_cfg_lock = threading.Lock()
_cfg_cache: dict[str, Any] = {}
_db_epoch = 0
_write_gens: dict[str, int] = {}
_prepare_lock = threading.RLock()
_prepared: set[str] = set()
_status_lock = threading.Lock()
_status: dict[str, Any] = people.each(dict)
OPEN_PER_THREAD = 2

SHARED_GROUPS = (
    ("lastfm_api_key", "lastfm_api_secret"),
    ("apple_mode", "apple_auth_server", "apple_team_id", "apple_key_id", "apple_private_key", "apple_dev_token"),
    ("spotify_client_id", "spotify_client_secret"),
    ("tidal_client_id",),
    ("discord_client_id",),
)
SHARED_KEYS = {key: group for group in SHARED_GROUPS for key in group}
SHARED_SERVERS = {
    "plex": ("plex_url", "plex_token"),
    "jellyfin": ("jellyfin_url", "jellyfin_api_key"),
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def db_path(space: Optional[str] = None) -> Path:
    space = people.current() if space is None else space
    if space == people.MAIN:
        return DB_PATH
    if not people.valid(space):
        raise people.NotSignedIn("That account doesn't exist.")
    return DB_PATH.parent / "people" / f"{space}.db"


def files_folder() -> Path:
    if people.is_main():
        return DB_PATH.parent
    return DB_PATH.parent / "people" / people.current()


def write_generation() -> int:
    return _write_gens.get(str(db_path()), 0)


def reset_connections() -> None:
    global _db_epoch
    _db_epoch += 1
    with _cfg_lock:
        _cfg_cache.clear()
    _forget_tokens()


def _open_connection(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-1024")
    if hosted.on() and path != DB_PATH:
        size = int(conn.execute("PRAGMA page_size").fetchone()[0])
        conn.execute(f"PRAGMA max_page_count={hosted.person_bytes() * 6 // 5 // size}")
    return conn


class _Open:
    __slots__ = ("conn", "epoch", "depth")

    def __init__(self, conn: sqlite3.Connection, epoch: int) -> None:
        self.conn = conn
        self.epoch = epoch
        self.depth = 0


def _close_quietly(conn: sqlite3.Connection) -> None:
    try:
        conn.close()
    except Exception:
        pass


def _thread_connection(path: Path) -> _Open:
    opened = getattr(_local, "opened", None)
    if opened is None:
        opened = _local.opened = {}
    key = str(path)
    entry = opened.pop(key, None)
    if entry is not None and entry.epoch != _db_epoch and not entry.depth:
        _close_quietly(entry.conn)
        entry = None
    if entry is None:
        entry = _Open(_open_connection(path), _db_epoch)
    opened[key] = entry
    if len(opened) > OPEN_PER_THREAD:
        for old in [k for k, e in opened.items() if not e.depth and k != key][: len(opened) - OPEN_PER_THREAD]:
            _close_quietly(opened.pop(old).conn)
    return entry


@contextmanager
def _connect(path: Path):
    entry = _thread_connection(path)
    conn = entry.conn
    outer = entry.depth == 0
    entry.depth += 1
    before = conn.total_changes if outer else 0
    try:
        yield conn
        if outer:
            conn.commit()
    except BaseException:
        if outer:
            conn.rollback()
        raise
    finally:
        entry.depth -= 1
        if outer and conn.total_changes != before:
            _write_gens[str(path)] = _write_gens.get(str(path), 0) + 1


def connect_db():
    path = db_path()
    if path != DB_PATH and str(path) not in _prepared:
        _prepare_person(path)
    return _connect(path)


def connect_main():
    return _connect(DB_PATH)


def _prepare_person(path: Path) -> None:
    with _prepare_lock:
        if str(path) in _prepared:
            return
        _prepared.add(str(path))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(path.parent, 0o700)
            _set_up_tables()
            os.chmod(path, 0o600)
        except BaseException:
            _prepared.discard(str(path))
            raise
    _forget_tokens()


RENAMED_DEFAULTS = (
    ("apple_auth_server", "https://airscrobble.pages.dev", "https://nowheard.pages.dev"),
    ("discord_button2_url", "https://github.com/kashcotton/AirScrobble", "https://github.com/kashcotton/Nowheard"),
    ("discord_button2_label", "AirScrobble on GitHub", "Nowheard on GitHub"),
)


def db_init() -> None:
    reset_connections()
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    _set_up_tables()
    if people.is_main():
        _separate_people()


def _separate_people() -> None:
    with connect_main() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS invites (
                code_hash  TEXT PRIMARY KEY,
                role       TEXT NOT NULL DEFAULT 'user',
                user_id    INTEGER NOT NULL DEFAULT 0,
                expires_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS email_links (
                code_hash     TEXT PRIMARY KEY,
                user_id       INTEGER NOT NULL DEFAULT 0,
                username      TEXT NOT NULL DEFAULT '',
                email         TEXT NOT NULL,
                password_hash TEXT NOT NULL DEFAULT '',
                invite        TEXT NOT NULL DEFAULT '',
                expires_at    INTEGER NOT NULL
            )
            """
        )
        have = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
        if "email" not in have:
            conn.execute("ALTER TABLE users ADD COLUMN email TEXT NOT NULL DEFAULT ''")
        if "suspended" not in have:
            conn.execute("ALTER TABLE users ADD COLUMN suspended TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(LOWER(email)) WHERE email != ''")
        if "space" in have:
            return
        accounts = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
    if accounts:
        log.info("Giving every account its own history. Safety backup saved to %s", save_copy("before-separate-accounts"))
    with connect_main() as conn:
        conn.execute("ALTER TABLE users ADD COLUMN space TEXT")
        rows = conn.execute("SELECT id FROM users ORDER BY role != 'admin', id").fetchall()
        for i, row in enumerate(rows):
            conn.execute("UPDATE users SET space = ? WHERE id = ?", (secrets.token_hex(8) if i else people.MAIN, row["id"]))
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_space ON users(space)")


def _set_up_tables() -> None:
    main = people.is_main()
    with connect_db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS artist_images (
                key        TEXT PRIMARY KEY,
                name       TEXT NOT NULL,
                url        TEXT NOT NULL DEFAULT '',
                checked_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS config (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS status (
                id          INTEGER PRIMARY KEY CHECK (id = 1),
                state       TEXT NOT NULL DEFAULT 'idle',
                source      TEXT,
                track       TEXT,
                artist      TEXT,
                album       TEXT,
                artwork     TEXT,
                spotify_uri TEXT,
                detail      TEXT,
                elapsed     INTEGER NOT NULL DEFAULT 0,
                target      INTEGER NOT NULL DEFAULT 42,
                error       TEXT,
                updated     TEXT NOT NULL
            )
            """
        )
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(status)")}
        migrations = {
            "source": "ALTER TABLE status ADD COLUMN source TEXT",
            "spotify_uri": "ALTER TABLE status ADD COLUMN spotify_uri TEXT",
            "detail": "ALTER TABLE status ADD COLUMN detail TEXT",
            "elapsed": "ALTER TABLE status ADD COLUMN elapsed INTEGER NOT NULL DEFAULT 0",
            "target": "ALTER TABLE status ADD COLUMN target INTEGER NOT NULL DEFAULT 42",
        }
        for col, ddl in migrations.items():
            if col not in cols:
                conn.execute(ddl)

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS queue (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                source      TEXT NOT NULL,
                track       TEXT NOT NULL,
                artist      TEXT NOT NULL,
                album       TEXT NOT NULL DEFAULT '',
                artwork     TEXT NOT NULL DEFAULT '',
                isrc        TEXT NOT NULL DEFAULT '',
                dedupe_key  TEXT NOT NULL DEFAULT '',
                status      TEXT NOT NULL DEFAULT 'pending',
                spotify_uri TEXT,
                error       TEXT,
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_queue_status ON queue(status, id)"
        )
        q_cols = {row["name"] for row in conn.execute("PRAGMA table_info(queue)")}
        if "isrc" not in q_cols:
            conn.execute("ALTER TABLE queue ADD COLUMN isrc TEXT NOT NULL DEFAULT ''")
        if "duration" not in q_cols:
            conn.execute("ALTER TABLE queue ADD COLUMN duration INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS spotify_cache (
                cache_key   TEXT PRIMARY KEY,
                spotify_id  TEXT NOT NULL,
                spotify_uri TEXT NOT NULL,
                is_manual   INTEGER NOT NULL DEFAULT 0,
                updated_at  TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS seen_tracks (
                source     TEXT NOT NULL,
                dedupe_key TEXT NOT NULL,
                first_seen TEXT NOT NULL,
                PRIMARY KEY (source, dedupe_key)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS blends (
                id           TEXT PRIMARY KEY,
                name         TEXT NOT NULL DEFAULT 'Spotify Blend',
                url          TEXT NOT NULL,
                tracks_json  TEXT NOT NULL DEFAULT '[]',
                track_count  INTEGER NOT NULL DEFAULT 0,
                last_checked TEXT,
                error        TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS token_health (
                service TEXT PRIMARY KEY,
                ok      INTEGER NOT NULL DEFAULT 1,
                message TEXT NOT NULL DEFAULT '',
                updated TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS scrobble_log (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                dedupe_key   TEXT NOT NULL DEFAULT '',
                norm_key     TEXT NOT NULL,
                track        TEXT NOT NULL,
                artist       TEXT NOT NULL,
                status       TEXT NOT NULL,
                detail       TEXT NOT NULL DEFAULT '',
                scrobbled_at INTEGER NOT NULL,
                created_at   TEXT NOT NULL
            )
            """
        )
        sl_cols = {row["name"] for row in conn.execute("PRAGMA table_info(scrobble_log)")}
        if "client" not in sl_cols:
            conn.execute("ALTER TABLE scrobble_log ADD COLUMN client TEXT NOT NULL DEFAULT 'lastfm'")
            conn.execute("UPDATE scrobble_log SET client = 'listenbrainz', status = 'scrobbled' WHERE status = 'lb_scrobbled'")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_scrobble_norm ON scrobble_log(norm_key, scrobbled_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_scrobble_client ON scrobble_log(client, norm_key, scrobbled_at)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS source_state (
                source TEXT PRIMARY KEY,
                data   TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS plays (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                source      TEXT NOT NULL,
                track       TEXT NOT NULL,
                artist      TEXT NOT NULL,
                album       TEXT NOT NULL DEFAULT '',
                artwork     TEXT NOT NULL DEFAULT '',
                norm_key    TEXT NOT NULL,
                played_at   INTEGER NOT NULL,
                duration    INTEGER NOT NULL DEFAULT 0,
                clients     TEXT NOT NULL DEFAULT '{}',
                created_at  TEXT NOT NULL
            )
            """
        )
        play_cols = {row["name"] for row in conn.execute("PRAGMA table_info(plays)")}
        if "import_id" not in play_cols:
            conn.execute("ALTER TABLE plays ADD COLUMN import_id INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_plays_import ON plays(import_id) WHERE import_id > 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_plays_artist ON plays(LOWER(artist), played_at)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS loved_songs (
                norm_key TEXT PRIMARY KEY,
                track    TEXT NOT NULL,
                artist   TEXT NOT NULL,
                album    TEXT NOT NULL DEFAULT '',
                artwork  TEXT NOT NULL DEFAULT '',
                loved_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS imports (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                kind       TEXT NOT NULL,
                label      TEXT NOT NULL DEFAULT '',
                status     TEXT NOT NULL,
                params     TEXT NOT NULL DEFAULT '{}',
                position   TEXT NOT NULL DEFAULT '{}',
                summary    TEXT NOT NULL DEFAULT '{}',
                scanned    INTEGER NOT NULL DEFAULT 0,
                added      INTEGER NOT NULL DEFAULT 0,
                total      INTEGER NOT NULL DEFAULT 0,
                error      TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transfers (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                source     TEXT NOT NULL,
                dest       TEXT NOT NULL,
                status     TEXT NOT NULL,
                stage      TEXT NOT NULL,
                note       TEXT NOT NULL DEFAULT '',
                error      TEXT NOT NULL DEFAULT '',
                sync       INTEGER NOT NULL DEFAULT 0,
                auto       INTEGER NOT NULL DEFAULT 0,
                synced_at  INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transfer_lists (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                transfer_id INTEGER NOT NULL,
                position    INTEGER NOT NULL,
                source_ref  TEXT NOT NULL DEFAULT '',
                kind        TEXT NOT NULL DEFAULT 'playlist',
                name        TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                cover       TEXT NOT NULL DEFAULT '',
                target      TEXT NOT NULL DEFAULT 'playlist',
                dest_ref    TEXT NOT NULL DEFAULT '',
                dest_url    TEXT NOT NULL DEFAULT '',
                notice      TEXT NOT NULL DEFAULT '',
                is_read     INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transfer_songs (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                transfer_id INTEGER NOT NULL,
                list_id     INTEGER NOT NULL,
                position    INTEGER NOT NULL,
                title       TEXT NOT NULL,
                artist      TEXT NOT NULL DEFAULT '',
                album       TEXT NOT NULL DEFAULT '',
                isrc        TEXT NOT NULL DEFAULT '',
                duration    INTEGER NOT NULL DEFAULT 0,
                artwork     TEXT NOT NULL DEFAULT '',
                source_ref  TEXT NOT NULL DEFAULT '',
                state       TEXT NOT NULL DEFAULT 'new',
                picked      TEXT NOT NULL DEFAULT 'null',
                choices     TEXT NOT NULL DEFAULT '[]'
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_transfer_songs_state ON transfer_songs(transfer_id, state)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_transfer_songs_list ON transfer_songs(list_id, position)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_plays_time ON plays(played_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_plays_norm ON plays(norm_key, played_at)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_scrobble_dedupe ON scrobble_log(dedupe_key)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS playlist_syncs (
                id                  TEXT PRIMARY KEY,
                name                TEXT NOT NULL DEFAULT 'Spotify Playlist',
                description         TEXT NOT NULL DEFAULT '',
                cover_url           TEXT NOT NULL DEFAULT '',
                spotify_url         TEXT NOT NULL,
                spotify_snapshot_id TEXT NOT NULL DEFAULT '',
                apple_playlist_id   TEXT NOT NULL DEFAULT '',
                auto_sync           INTEGER NOT NULL DEFAULT 1,
                matched_count       INTEGER NOT NULL DEFAULT 0,
                total_count         INTEGER NOT NULL DEFAULT 0,
                last_synced         TEXT,
                error               TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS track_map (
                spotify_id TEXT PRIMARY KEY,
                apple_id   TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS library_tracks (
                norm_key       TEXT PRIMARY KEY,
                track          TEXT NOT NULL,
                artist         TEXT NOT NULL,
                album          TEXT NOT NULL DEFAULT '',
                artwork        TEXT NOT NULL DEFAULT '',
                isrc           TEXT NOT NULL DEFAULT '',
                spotify_id     TEXT NOT NULL DEFAULT '',
                apple_id       TEXT NOT NULL DEFAULT '',
                ytmusic_id     TEXT NOT NULL DEFAULT '',
                soundcloud_url TEXT NOT NULL DEFAULT '',
                in_spotify     INTEGER NOT NULL DEFAULT 0,
                in_apple       INTEGER NOT NULL DEFAULT 0,
                in_ytmusic     INTEGER NOT NULL DEFAULT 0,
                in_soundcloud  INTEGER NOT NULL DEFAULT 0,
                updated_at     TEXT NOT NULL
            )
            """
        )
        lib_cols = {row["name"] for row in conn.execute("PRAGMA table_info(library_tracks)")}
        for col, ddl in {
            "ytmusic_id": "ALTER TABLE library_tracks ADD COLUMN ytmusic_id TEXT NOT NULL DEFAULT ''",
            "soundcloud_url": "ALTER TABLE library_tracks ADD COLUMN soundcloud_url TEXT NOT NULL DEFAULT ''",
            "in_ytmusic": "ALTER TABLE library_tracks ADD COLUMN in_ytmusic INTEGER NOT NULL DEFAULT 0",
            "in_soundcloud": "ALTER TABLE library_tracks ADD COLUMN in_soundcloud INTEGER NOT NULL DEFAULT 0",
        }.items():
            if col not in lib_cols:
                conn.execute(ddl)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_library_flags ON library_tracks(in_spotify, in_apple)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                username        TEXT UNIQUE NOT NULL,
                password_hash   TEXT NOT NULL,
                role            TEXT NOT NULL DEFAULT 'user',
                session_version INTEGER NOT NULL DEFAULT 1,
                created_at      TEXT NOT NULL,
                last_login      TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transformers (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT NOT NULL,
                field       TEXT NOT NULL DEFAULT 'track',
                pattern     TEXT NOT NULL,
                replacement TEXT NOT NULL DEFAULT '',
                enabled     INTEGER NOT NULL DEFAULT 1,
                priority    INTEGER NOT NULL DEFAULT 100,
                created_at  TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dead_letter_queue (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                client        TEXT NOT NULL,
                source        TEXT NOT NULL DEFAULT '',
                track         TEXT NOT NULL,
                artist        TEXT NOT NULL,
                album         TEXT NOT NULL DEFAULT '',
                artwork       TEXT NOT NULL DEFAULT '',
                isrc          TEXT NOT NULL DEFAULT '',
                played_at     INTEGER NOT NULL,
                error         TEXT NOT NULL DEFAULT '',
                attempts      INTEGER NOT NULL DEFAULT 1,
                next_retry_at INTEGER NOT NULL,
                created_at    TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_dlq_retry ON dead_letter_queue(next_retry_at, client)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS endpoint_stats (
                kind            TEXT NOT NULL,
                name            TEXT NOT NULL,
                status          TEXT NOT NULL DEFAULT 'idle',
                detail          TEXT NOT NULL DEFAULT '',
                captured_count  INTEGER NOT NULL DEFAULT 0,
                delivered_count INTEGER NOT NULL DEFAULT 0,
                failed_count    INTEGER NOT NULL DEFAULT 0,
                last_event      TEXT,
                updated_at      TEXT NOT NULL,
                PRIMARY KEY (kind, name)
            )
            """
        )
        for token_key, env_name in (("webhook_token", "WEBHOOK_TOKEN"), ("badge_token", "BADGE_TOKEN")):
            existing_token = conn.execute(
                "SELECT value FROM config WHERE key = ?", (token_key,)
            ).fetchone()
            if not existing_token or not existing_token["value"]:
                token = (os.getenv(env_name) if main else "") or secrets.token_hex(20)
                stored_tok = security.encrypt_value(token, DB_PATH.parent)
                conn.execute(
                    "INSERT INTO config (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (token_key, stored_tok),
                )

        for row in conn.execute("SELECT key, value FROM config").fetchall():
            k, v = row["key"], row["value"]
            if k in security.SENSITIVE_KEYS and v and not v.startswith(security.ENC_PREFIX):
                enc = security.encrypt_value(v, DB_PATH.parent)
                conn.execute("UPDATE config SET value = ? WHERE key = ?", (enc, k))

        for key, old, new in RENAMED_DEFAULTS:
            conn.execute("UPDATE config SET value = ? WHERE key = ? AND value IN (?, ?)", (new, key, old, old + "/"))
    _invalidate_config()
    _upgrade_song_keys()


def _upgrade_song_keys() -> None:
    with connect_db() as conn:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version >= songkeys.KEY_VERSION:
            return
        stored = any(
            conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
            for table in ("plays", "scrobble_log", "library_tracks")
        )
    if stored:
        try:
            saved = save_copy("before-song-id-update")
        except Exception as exc:
            log.error("Song ID update postponed because the safety backup failed: %s", exc)
            return
        log.info("Updating song IDs. Safety backup saved to %s", saved)
    with connect_db() as conn:
        conn.create_function("song_key", 2, songkeys.song_key, deterministic=True)
        for table in ("plays", "scrobble_log"):
            conn.execute(f"UPDATE {table} SET norm_key = song_key(artist, track) WHERE norm_key != song_key(artist, track)")
        _rekey_library(conn)
        conn.execute(f"PRAGMA user_version = {songkeys.KEY_VERSION}")


def _rekey_library(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT *, song_key(artist, track) AS new_key FROM library_tracks WHERE norm_key != song_key(artist, track)"
    ).fetchall()
    for row in rows:
        cur = conn.execute("UPDATE OR IGNORE library_tracks SET norm_key = ? WHERE norm_key = ?", (row["new_key"], row["norm_key"]))
        if cur.rowcount:
            continue
        flags = ("in_spotify", "in_apple", "in_ytmusic", "in_soundcloud")
        texts = ("album", "artwork", "isrc", "spotify_id", "apple_id", "ytmusic_id", "soundcloud_url")
        sets = [f"{c} = MAX({c}, ?)" for c in flags] + [f"{c} = CASE WHEN {c} = '' THEN ? ELSE {c} END" for c in texts]
        conn.execute(
            f"UPDATE library_tracks SET {', '.join(sets)} WHERE norm_key = ?",
            [row[c] for c in flags + texts] + [row["new_key"]],
        )
        conn.execute("DELETE FROM library_tracks WHERE norm_key = ?", (row["norm_key"],))


def copy_database(target: Path) -> None:
    src = sqlite3.connect(str(db_path()), timeout=15)
    try:
        dst = sqlite3.connect(str(target))
        try:
            os.chmod(target, 0o600)
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def save_copy(label: str, keep: int = 0) -> Path:
    folder = files_folder() / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{label}-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
    partial = target.with_suffix(".partial")
    try:
        copy_database(partial)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    if keep:
        for old in sorted(folder.glob(f"{label}-*.db"))[:-keep]:
            old.unlink(missing_ok=True)
    return target


def replace_database(source: Path) -> None:
    path = db_path()
    src = sqlite3.connect(str(source))
    try:
        dst = sqlite3.connect(str(path), timeout=30)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    _write_gens[str(path)] = _write_gens.get(str(path), 0) + 1
    reset_connections()


def _invalidate_config() -> None:
    with _cfg_lock:
        _cfg_cache.pop(str(db_path()), None)


def _stored_config() -> tuple[dict[str, str], dict[str, str]]:
    key = str(db_path())
    with _cfg_lock:
        hit = _cfg_cache.get(key)
        if hit and hit[0] == _db_epoch:
            return hit[1], hit[2]
    epoch = _db_epoch
    generation = write_generation()
    with connect_db() as conn:
        raw = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM config")}
    plain: dict[str, str] = {}
    for k, v in raw.items():
        if v and k in security.SENSITIVE_KEYS:
            plain[k] = security.decrypt_value(v, DB_PATH.parent)
        else:
            plain[k] = v
    if hosted.on():
        plain.update(hosted.TURNED_OFF)
    if generation == write_generation():
        with _cfg_lock:
            _cfg_cache[key] = (epoch, raw, plain)
    return raw, plain


def _main_value(key: str) -> str:
    with people.acting_as(people.MAIN):
        return get_config(key)


def _inherited(key: str, plain: dict[str, str]) -> str:
    group = SHARED_KEYS.get(key)
    if not group or any(plain.get(k) for k in group) or (hosted.on() and key.startswith("spotify_")):
        return ""
    return _main_value(key)


def own_value(key: str) -> str:
    return _stored_config()[1].get(key, "")


def get_config(key: str, default: str = "") -> str:
    _, plain = _stored_config()
    val = plain.get(key, "")
    if val:
        return val
    if not people.is_main():
        return _inherited(key, plain) or default or DEFAULTS.get(key, "")
    env_key = ENV_MAP.get(key)
    if env_key:
        env_val = os.getenv(env_key, "")
        if env_val:
            return env_val
    return default or DEFAULTS.get(key, "")


def shared_accounts(kind: str) -> dict[str, str]:
    try:
        return dict(json.loads(_main_value(f"{kind}_people") or "{}"))
    except ValueError:
        return {}


def set_shared_account(kind: str, space: str, name: str) -> None:
    names = shared_accounts(kind)
    names.pop(space, None)
    if name:
        names[space] = name
    with people.acting_as(people.MAIN):
        set_config(f"{kind}_people", json.dumps(names))


def shared_server(kind: str) -> dict[str, str]:
    if people.is_main() or own_value(SHARED_SERVERS[kind][0]):
        return {}
    name = shared_accounts(kind).get(people.current(), "")
    if not name or _main_value(f"{kind}_enabled") != "1" or not _main_value(f"{kind}_user"):
        return {}
    shared = {key: _main_value(key) for key in SHARED_SERVERS[kind]}
    return {**shared, f"{kind}_user": name, f"{kind}_enabled": "1"} if all(shared.values()) else {}


def set_config(key: str, value: str) -> None:
    if hosted.on() and key in hosted.TURNED_OFF:
        return
    stored = (
        security.encrypt_value(value, DB_PATH.parent)
        if key in security.SENSITIVE_KEYS and value
        else value
    )
    try:
        with connect_db() as conn:
            conn.execute(
                "INSERT INTO config (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, stored),
            )
    finally:
        _invalidate_config()
        if key in TOKEN_KEYS:
            _forget_tokens()


def get_all_config() -> dict[str, str]:
    _, plain = _stored_config()
    if people.is_main():
        return {key: plain.get(key) or os.getenv(env) or DEFAULTS.get(key, "") for key, env in ENV_MAP.items()}
    result = {key: plain.get(key) or _inherited(key, plain) or DEFAULTS.get(key, "") for key in ENV_MAP}
    for kind in SHARED_SERVERS:
        result.update(shared_server(kind))
    return result


def has_apple_configured(cfg: dict[str, str]) -> bool:
    if not cfg.get("apple_user_token"):
        return False
    mode = cfg.get("apple_mode", "portal")
    if mode == "portal":
        return bool(cfg.get("apple_auth_server"))
    if mode == "musickit":
        has_key = bool(
            cfg.get("apple_team_id")
            and cfg.get("apple_key_id")
            and cfg.get("apple_private_key")
        )
        return has_key or bool(cfg.get("apple_dev_token"))
    return True


def has_lastfm_configured(cfg: dict[str, str]) -> bool:
    return bool(cfg.get("lastfm_username")) and bool(
        cfg.get("lastfm_api_key") or cfg.get("apple_auth_server")
    )


def has_lastfm_scrobbler_configured(cfg: dict[str, str]) -> bool:
    return bool(cfg.get("lastfm_api_key") and cfg.get("lastfm_api_secret") and cfg.get("lastfm_session_key"))


def has_listenbrainz_configured(cfg: dict[str, str]) -> bool:
    return bool(cfg.get("listenbrainz_username"))


def is_configured(cfg: Optional[dict[str, str]] = None) -> bool:
    if cfg is None:
        cfg = get_all_config()
    if not cfg.get("spotify_sp_dc"):
        return False
    if has_ytmusic_configured(cfg):
        return True
    mode = cfg.get("source_mode", "apple_music")
    if mode == "apple_music":
        return has_apple_configured(cfg)
    if mode == "lastfm":
        return has_lastfm_configured(cfg)
    if mode == "listenbrainz":
        return has_listenbrainz_configured(cfg)
    return has_apple_configured(cfg) or has_lastfm_configured(cfg) or has_listenbrainz_configured(cfg)


def db_set_status(
    state: str,
    *,
    source: Optional[str] = None,
    track: Optional[str] = None,
    artist: Optional[str] = None,
    album: Optional[str] = None,
    artwork: Optional[str] = None,
    spotify_uri: Optional[str] = None,
    detail: Optional[str] = None,
    elapsed: int = 0,
    target: int = 42,
    error: Optional[str] = None,
) -> None:
    snapshot = {
        "id": 1,
        "state": state,
        "source": source,
        "track": track,
        "artist": artist,
        "album": album,
        "artwork": artwork,
        "spotify_uri": spotify_uri,
        "detail": detail,
        "elapsed": elapsed,
        "target": target,
        "error": error,
        "updated": utc_now(),
    }
    with _status_lock:
        _status.clear()
        _status.update(snapshot)


def db_get_status() -> dict[str, Any]:
    with _status_lock:
        if _status:
            return dict(_status)
    return {
        "id": 1,
        "state": "idle",
        "source": None,
        "track": None,
        "artist": None,
        "album": None,
        "artwork": None,
        "spotify_uri": None,
        "detail": None,
        "elapsed": 0,
        "target": 42,
        "error": None,
        "updated": utc_now(),
    }


def set_token_health(service: str, ok: bool, message: str = "") -> None:
    with connect_db() as conn:
        conn.execute(
            """
            INSERT INTO token_health (service, ok, message, updated)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(service) DO UPDATE SET
                ok = excluded.ok,
                message = excluded.message,
                updated = excluded.updated
            """,
            (service, 1 if ok else 0, message, utc_now()),
        )


def get_token_health() -> dict[str, dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute("SELECT * FROM token_health").fetchall()
    return {
        row["service"]: {
            "ok": bool(row["ok"]),
            "message": row["message"],
            "updated": row["updated"],
        }
        for row in rows
    }


def is_seen(source: str, dedupe_key: str) -> bool:
    with connect_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM seen_tracks WHERE source = ? AND dedupe_key = ?",
            (source, dedupe_key),
        ).fetchone()
        return row is not None


def mark_seen(source: str, dedupe_keys: list[str]) -> None:
    if not dedupe_keys:
        return
    now = utc_now()
    with connect_db() as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO seen_tracks (source, dedupe_key, first_seen) VALUES (?, ?, ?)",
            [(source, key, now) for key in dedupe_keys],
        )


def seen_count(source: str) -> int:
    with connect_db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM seen_tracks WHERE source = ?",
            (source,),
        ).fetchone()
        return int(row["cnt"]) if row else 0


def enqueue_track(
    source: str,
    track: str,
    artist: str,
    album: str = "",
    artwork: str = "",
    dedupe_key: str = "",
    isrc: str = "",
    force: bool = False,
    duration: int = 0,
) -> Optional[int]:
    track = track.strip()
    artist = artist.strip()
    if not track or not artist:
        return None
    now = utc_now()
    with connect_db() as conn:
        if dedupe_key and not force:
            existing = conn.execute(
                "SELECT id FROM queue WHERE dedupe_key = ? AND status IN ('pending', 'playing')",
                (dedupe_key,),
            ).fetchone()
            if existing:
                return None
        cur = conn.execute(
            """
            INSERT INTO queue (source, track, artist, album, artwork, isrc, duration, dedupe_key, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (source, track, artist, album.strip(), artwork.strip(), isrc.strip().upper(), int(duration or 0), dedupe_key, now, now),
        )
        return int(cur.lastrowid)


def claim_next_pending() -> Optional[dict[str, Any]]:
    with connect_db() as conn:
        row = conn.execute(
            "SELECT * FROM queue WHERE status = 'pending' ORDER BY id ASC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE queue SET status = 'playing', updated_at = ? WHERE id = ?",
            (utc_now(), row["id"]),
        )
        item = dict(row)
        item["status"] = "playing"
        return item


def claim_latest_pending() -> Optional[dict[str, Any]]:
    now = utc_now()
    with connect_db() as conn:
        row = conn.execute(
            "SELECT * FROM queue WHERE status = 'pending' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE queue SET status = 'skipped', error = 'Superseded by newer track', updated_at = ? "
            "WHERE status = 'pending' AND id < ?",
            (now, row["id"]),
        )
        conn.execute(
            "UPDATE queue SET status = 'playing', updated_at = ? WHERE id = ?",
            (now, row["id"]),
        )
        item = dict(row)
        item["status"] = "playing"
        return item


def claim_next_heard(oldest_hours: int = 24) -> Optional[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    while True:
        item = claim_next_pending()
        if not item:
            return None
        queued = datetime.fromisoformat(item["created_at"])
        age = (now - queued).total_seconds()
        length = int(item.get("duration") or 240)
        if age > oldest_hours * 3600:
            finish_queue_item(item["id"], "skipped", error="Too old to catch up")
        elif age > length + 120 and not play_exists(songkeys.song_key(item["artist"], item["track"]), int(queued.timestamp()), length + 120):
            finish_queue_item(item["id"], "skipped", error="Not played long enough")
        else:
            return item


def reset_stale_playing() -> None:
    with connect_db() as conn:
        conn.execute(
            "UPDATE queue SET status = 'pending', updated_at = ? WHERE status = 'playing'",
            (utc_now(),),
        )


def finish_queue_item(
    item_id: int,
    status: str,
    spotify_uri: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    with connect_db() as conn:
        conn.execute(
            "UPDATE queue SET status = ?, spotify_uri = ?, error = ?, updated_at = ? WHERE id = ?",
            (status, spotify_uri, error, utc_now(), item_id),
        )


def retry_queue_item(item_id: int) -> bool:
    with connect_db() as conn:
        cur = conn.execute(
            "UPDATE queue SET status = 'pending', error = NULL, updated_at = ? WHERE id = ?",
            (utc_now(), item_id),
        )
        return cur.rowcount > 0


def delete_queue_item(item_id: int) -> bool:
    with connect_db() as conn:
        cur = conn.execute("DELETE FROM queue WHERE id = ?", (item_id,))
        return cur.rowcount > 0


def clear_pending_queue() -> int:
    with connect_db() as conn:
        cur = conn.execute("DELETE FROM queue WHERE status = 'pending'")
        return cur.rowcount


def recently_enqueued(track: str, artist: str, window_seconds: int = 900) -> bool:
    cutoff = datetime.fromtimestamp(
        datetime.now(timezone.utc).timestamp() - window_seconds, tz=timezone.utc
    ).isoformat()
    with connect_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM queue WHERE created_at >= ? AND LOWER(track) = LOWER(?) AND LOWER(artist) = LOWER(?) LIMIT 1",
            (cutoff, track.strip(), artist.strip()),
        ).fetchone()
        return row is not None


def has_pending_tracks() -> bool:
    with connect_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM queue WHERE status = 'pending' LIMIT 1"
        ).fetchone()
        return row is not None


def list_queue(limit: int = 50) -> list[dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT * FROM queue WHERE status IN ('playing', 'pending') ORDER BY "
            "CASE status WHEN 'playing' THEN 0 ELSE 1 END, id ASC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def list_history(limit: int = 40) -> list[dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT * FROM queue WHERE status IN ('synced', 'skipped', 'unreleased', 'failed') "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def queue_stats() -> dict[str, int]:
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM queue GROUP BY status"
        ).fetchall()
    counts = {r["status"]: int(r["cnt"]) for r in rows}
    return {
        "pending": counts.get("pending", 0),
        "playing": counts.get("playing", 0),
        "synced": counts.get("synced", 0),
        "failed": counts.get("failed", 0),
        "skipped": counts.get("skipped", 0),
    }


def upsert_blend(
    blend_id: str,
    url: str,
    name: str = "Spotify Blend",
    tracks: Optional[list[dict[str, str]]] = None,
    error: Optional[str] = None,
) -> None:
    tracks = tracks or []
    with connect_db() as conn:
        conn.execute(
            """
            INSERT INTO blends (id, name, url, tracks_json, track_count, last_checked, error)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                url = excluded.url,
                tracks_json = excluded.tracks_json,
                track_count = excluded.track_count,
                last_checked = excluded.last_checked,
                error = excluded.error
            """,
            (
                blend_id,
                name,
                url,
                json.dumps(tracks),
                len(tracks),
                utc_now(),
                error,
            ),
        )


def list_blends() -> list[dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute("SELECT * FROM blends ORDER BY name ASC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        try:
            item["tracks"] = json.loads(item.pop("tracks_json", "[]"))
        except Exception:
            item["tracks"] = []
        out.append(item)
    return out


def delete_blend(blend_id: str) -> bool:
    with connect_db() as conn:
        cur = conn.execute("DELETE FROM blends WHERE id = ?", (blend_id,))
        return cur.rowcount > 0


def has_scrobbled_dedupe_key(dedupe_key: str, client: str = "lastfm") -> bool:
    if not dedupe_key:
        return False
    with connect_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM scrobble_log WHERE dedupe_key = ? AND client = ? AND status IN ('scrobbled', 'duplicate') LIMIT 1",
            (dedupe_key, client),
        ).fetchone()
        return row is not None


def was_recently_scrobbled(norm_key: str, window_seconds: int = 900) -> bool:
    if not norm_key:
        return False
    cutoff = int(datetime.now(timezone.utc).timestamp()) - window_seconds
    with connect_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM scrobble_log WHERE norm_key = ? AND scrobbled_at >= ? AND status IN ('scrobbled', 'duplicate', 'lb_scrobbled') LIMIT 1",
            (norm_key, cutoff),
        ).fetchone()
        return row is not None


def client_has_scrobble(client: str, norm_key: str, played_at: int, window_seconds: int = 90) -> bool:
    if not norm_key:
        return False
    with connect_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM scrobble_log WHERE client = ? AND norm_key = ? AND scrobbled_at BETWEEN ? AND ? "
            "AND status IN ('scrobbled', 'duplicate') LIMIT 1",
            (client, norm_key, int(played_at) - window_seconds, int(played_at) + window_seconds),
        ).fetchone()
        return row is not None


def record_scrobble(
    dedupe_key: str,
    norm_key: str,
    track: str,
    artist: str,
    status: str,
    detail: str = "",
    scrobbled_at: Optional[int] = None,
    client: str = "lastfm",
) -> None:
    ts = scrobbled_at if scrobbled_at is not None else int(datetime.now(timezone.utc).timestamp())
    with connect_db() as conn:
        conn.execute(
            """
            INSERT INTO scrobble_log (dedupe_key, norm_key, track, artist, status, detail, scrobbled_at, created_at, client)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (dedupe_key, norm_key, track, artist, status, (detail or "")[:300], ts, utc_now(), client),
        )


def scrobble_count(client: Optional[str] = "lastfm") -> int:
    with connect_db() as conn:
        if client:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM scrobble_log WHERE status = 'scrobbled' AND client = ?",
                (client,),
            ).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM scrobble_log WHERE status = 'scrobbled'").fetchone()
        return int(row["cnt"]) if row else 0


def get_source_state(source: str) -> str:
    with connect_db() as conn:
        row = conn.execute("SELECT data FROM source_state WHERE source = ?", (source,)).fetchone()
    return row["data"] if row else ""


def set_source_state(source: str, data: str) -> None:
    with connect_db() as conn:
        conn.execute("INSERT OR REPLACE INTO source_state (source, data) VALUES (?, ?)", (source, data))


def plays_between(first: int, last: int) -> list[dict[str, Any]]:
    with connect_db() as conn:
        return [dict(r) for r in conn.execute("SELECT source, track, artist, played_at FROM plays WHERE played_at BETWEEN ? AND ?", (int(first), int(last)))]


def play_exists(norm_key: str, played_at: int, window_seconds: int = 90) -> bool:
    with connect_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM plays WHERE norm_key = ? AND played_at BETWEEN ? AND ? LIMIT 1",
            (norm_key, int(played_at) - window_seconds, int(played_at) + window_seconds),
        ).fetchone()
        return row is not None


def song_played_near(norm_key: str, played_at: float, window_seconds: float) -> bool:
    return play_exists(norm_key, int(played_at), int(window_seconds))


def mirrored_around(track: str, artist: str, first: float, last: float, slack: int = 120) -> bool:
    key = songkeys.song_key(artist, track)
    since = datetime.fromtimestamp(first - 86400, timezone.utc).isoformat()
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT track, artist, status, created_at, updated_at FROM queue WHERE status IN ('playing', 'synced') AND updated_at >= ?", (since,)
        ).fetchall()
    for r in rows:
        if songkeys.song_key(r["artist"], r["track"]) != key:
            continue
        began = datetime.fromisoformat(r["created_at"]).timestamp()
        ended = last if r["status"] == "playing" else datetime.fromisoformat(r["updated_at"]).timestamp()
        if began - slack <= last and first <= ended + slack:
            return True
    return False


def count_between(first: int, last: int) -> int:
    with connect_db() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM plays WHERE played_at BETWEEN ? AND ?", (int(first), int(last))).fetchone()[0])


def plays_page(first: int, last: int, limit: int, offset: int) -> list[dict[str, Any]]:
    with connect_db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, track, artist, album, artwork, played_at, duration, source FROM plays WHERE played_at BETWEEN ? AND ? "
            "ORDER BY played_at DESC, id DESC LIMIT ? OFFSET ?", (int(first), int(last), int(limit), int(offset)),
        )]


def first_play() -> int:
    with connect_db() as conn:
        return int(conn.execute("SELECT COALESCE(MIN(played_at), 0) FROM plays").fetchone()[0])


def record_play(
    source: str,
    track: str,
    artist: str,
    album: str,
    artwork: str,
    norm_key: str,
    played_at: int,
    duration: int = 0,
) -> int:
    with connect_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO plays (source, track, artist, album, artwork, norm_key, played_at, duration, clients, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', ?)
            """,
            (source, track, artist, album or "", artwork or "", norm_key, int(played_at), int(duration or 0), utc_now()),
        )
        return int(cur.lastrowid)


def set_play_clients(play_id: int, clients: dict[str, str]) -> None:
    with connect_db() as conn:
        conn.execute("UPDATE plays SET clients = ? WHERE id = ?", (json.dumps(clients), int(play_id)))


def list_plays(limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT * FROM plays ORDER BY played_at DESC, id DESC LIMIT ? OFFSET ?",
            (int(limit), int(offset)),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        try:
            item["clients"] = json.loads(item.get("clients") or "{}")
        except ValueError:
            item["clients"] = {}
        out.append(item)
    return out


def plays_count() -> int:
    with connect_db() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM plays").fetchone()
    return int(row["c"] or 0)


def upsert_playlist_sync(
    playlist_id: str,
    spotify_url: str,
    *,
    name: str = "Spotify Playlist",
    description: str = "",
    cover_url: str = "",
    spotify_snapshot_id: str = "",
    apple_playlist_id: str = "",
    auto_sync: bool = True,
    matched_count: int = 0,
    total_count: int = 0,
    error: Optional[str] = None,
) -> None:
    with connect_db() as conn:
        conn.execute(
            """
            INSERT INTO playlist_syncs (
                id, name, description, cover_url, spotify_url, spotify_snapshot_id,
                apple_playlist_id, auto_sync, matched_count, total_count, last_synced, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                description = excluded.description,
                cover_url = excluded.cover_url,
                spotify_url = excluded.spotify_url,
                spotify_snapshot_id = excluded.spotify_snapshot_id,
                apple_playlist_id = CASE WHEN excluded.apple_playlist_id != '' THEN excluded.apple_playlist_id ELSE playlist_syncs.apple_playlist_id END,
                auto_sync = excluded.auto_sync,
                matched_count = excluded.matched_count,
                total_count = excluded.total_count,
                last_synced = excluded.last_synced,
                error = excluded.error
            """,
            (
                playlist_id,
                name,
                description,
                cover_url,
                spotify_url,
                spotify_snapshot_id,
                apple_playlist_id,
                1 if auto_sync else 0,
                matched_count,
                total_count,
                utc_now(),
                error,
            ),
        )


def set_playlist_auto_sync(playlist_id: str, enabled: bool) -> bool:
    with connect_db() as conn:
        cur = conn.execute(
            "UPDATE playlist_syncs SET auto_sync = ? WHERE id = ?",
            (1 if enabled else 0, playlist_id),
        )
        return cur.rowcount > 0


def clear_playlist_apple_id(playlist_id: str) -> None:
    with connect_db() as conn:
        conn.execute(
            "UPDATE playlist_syncs SET apple_playlist_id = '', spotify_snapshot_id = '' WHERE id = ?",
            (playlist_id,),
        )


def list_playlist_syncs() -> list[dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute("SELECT * FROM playlist_syncs ORDER BY name ASC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["auto_sync"] = bool(d.get("auto_sync"))
        out.append(d)
    return out


def get_playlist_sync(playlist_id: str) -> Optional[dict[str, Any]]:
    with connect_db() as conn:
        row = conn.execute("SELECT * FROM playlist_syncs WHERE id = ?", (playlist_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["auto_sync"] = bool(d.get("auto_sync"))
    return d


def delete_playlist_sync(playlist_id: str) -> bool:
    with connect_db() as conn:
        cur = conn.execute("DELETE FROM playlist_syncs WHERE id = ?", (playlist_id,))
        return cur.rowcount > 0


def get_cached_apple_ids(spotify_ids: list[str]) -> dict[str, str]:
    clean = [s for s in set(spotify_ids) if s]
    if not clean:
        return {}
    placeholders = ",".join("?" for _ in clean)
    with connect_db() as conn:
        rows = conn.execute(
            f"SELECT spotify_id, apple_id FROM track_map WHERE spotify_id IN ({placeholders})",
            clean,
        ).fetchall()
    return {r["spotify_id"]: r["apple_id"] for r in rows}


def save_cached_apple_ids(mapping: dict[str, str]) -> None:
    if not mapping:
        return
    now = utc_now()
    with connect_db() as conn:
        conn.executemany(
            "INSERT INTO track_map (spotify_id, apple_id, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(spotify_id) DO UPDATE SET apple_id = excluded.apple_id, updated_at = excluded.updated_at",
            [(k, v, now) for k, v in mapping.items() if k and v],
        )


def get_insights(days: int = 30) -> dict[str, Any]:
    since = int(datetime.now(timezone.utc).timestamp()) - days * 86400 if days > 0 else 0
    with connect_db() as conn:
        totals = conn.execute(
            "SELECT COUNT(*) AS plays, COUNT(DISTINCT LOWER(artist)) AS artists, COUNT(DISTINCT norm_key) AS tracks "
            "FROM plays WHERE played_at >= ?",
            (since,),
        ).fetchone()
        artists = conn.execute(
            "SELECT artist, COUNT(*) AS plays FROM plays WHERE played_at >= ? "
            "GROUP BY LOWER(artist) ORDER BY plays DESC, LOWER(artist) LIMIT 10",
            (since,),
        ).fetchall()
        tracks = conn.execute(
            "SELECT track, artist, MAX(artwork) AS artwork, COUNT(*) AS plays FROM plays WHERE played_at >= ? "
            "GROUP BY norm_key ORDER BY plays DESC, norm_key LIMIT 10",
            (since,),
        ).fetchall()
        by_source = conn.execute(
            "SELECT source, COUNT(*) AS plays FROM plays WHERE played_at >= ? GROUP BY source ORDER BY plays DESC",
            (since,),
        ).fetchall()
        heard = {
            r["d"]
            for r in conn.execute("SELECT DISTINCT strftime('%Y-%m-%d', played_at, 'unixepoch', 'localtime') AS d FROM plays")
        }
        matched = conn.execute(
            "SELECT COALESCE(SUM(status = 'synced'), 0) AS good, COUNT(*) AS tried FROM queue "
            "WHERE status IN ('synced', 'skipped', 'failed') AND created_at >= ?",
            (datetime.fromtimestamp(since, timezone.utc).isoformat(),),
        ).fetchone()

    day = datetime.now().date()
    if day.isoformat() not in heard:
        day -= timedelta(days=1)
    streak = 0
    while day.isoformat() in heard:
        streak += 1
        day -= timedelta(days=1)
    return {
        "days": days,
        "plays": int(totals["plays"]),
        "artists": int(totals["artists"]),
        "tracks": int(totals["tracks"]),
        "match_rate": round(matched["good"] / matched["tried"] * 100, 1) if matched["tried"] else None,
        "streak_days": streak,
        "scrobbled_lastfm": scrobble_count(),
        "by_source": {r["source"]: int(r["plays"]) for r in by_source},
        "top_artists": [{"artist": r["artist"], "plays": int(r["plays"])} for r in artists],
        "top_tracks": [{"track": r["track"], "artist": r["artist"], "artwork": r["artwork"] or "", "plays": int(r["plays"])} for r in tracks],
    }


def upsert_library_tracks(tracks: list[dict[str, Any]], platform: str) -> int:
    if not tracks:
        return 0
    now = utc_now()
    in_sp = 1 if platform == "spotify" else 0
    in_am = 1 if platform == "apple_music" else 0
    in_yt = 1 if platform == "ytmusic" else 0
    in_sc = 1 if platform == "soundcloud" else 0
    with connect_db() as conn:
        for t in tracks:
            nkey = t.get("norm_key", "")
            if not nkey:
                continue
            conn.execute(
                """
                INSERT INTO library_tracks (
                    norm_key, track, artist, album, artwork, isrc,
                    spotify_id, apple_id, ytmusic_id, soundcloud_url,
                    in_spotify, in_apple, in_ytmusic, in_soundcloud, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(norm_key) DO UPDATE SET
                    album = CASE WHEN excluded.album != '' THEN excluded.album ELSE library_tracks.album END,
                    artwork = CASE WHEN excluded.artwork != '' THEN excluded.artwork ELSE library_tracks.artwork END,
                    isrc = CASE WHEN excluded.isrc != '' THEN excluded.isrc ELSE library_tracks.isrc END,
                    spotify_id = CASE WHEN excluded.spotify_id != '' THEN excluded.spotify_id ELSE library_tracks.spotify_id END,
                    apple_id = CASE WHEN excluded.apple_id != '' THEN excluded.apple_id ELSE library_tracks.apple_id END,
                    ytmusic_id = CASE WHEN excluded.ytmusic_id != '' THEN excluded.ytmusic_id ELSE library_tracks.ytmusic_id END,
                    soundcloud_url = CASE WHEN excluded.soundcloud_url != '' THEN excluded.soundcloud_url ELSE library_tracks.soundcloud_url END,
                    in_spotify = MAX(library_tracks.in_spotify, excluded.in_spotify),
                    in_apple = MAX(library_tracks.in_apple, excluded.in_apple),
                    in_ytmusic = MAX(library_tracks.in_ytmusic, excluded.in_ytmusic),
                    in_soundcloud = MAX(library_tracks.in_soundcloud, excluded.in_soundcloud),
                    updated_at = excluded.updated_at
                """,
                (
                    nkey,
                    t.get("track", ""),
                    t.get("artist", ""),
                    t.get("album", ""),
                    t.get("artwork", ""),
                    t.get("isrc", ""),
                    t.get("spotify_id", ""),
                    t.get("apple_id", ""),
                    t.get("ytmusic_id", ""),
                    t.get("soundcloud_url", ""),
                    in_sp,
                    in_am,
                    in_yt,
                    in_sc,
                    now,
                ),
            )
    return len(tracks)


def mark_library_track_platform(norm_key: str, platform: str, platform_id: str) -> None:
    now = utc_now()
    with connect_db() as conn:
        if platform == "apple_music":
            conn.execute(
                "UPDATE library_tracks SET in_apple = 1, apple_id = ?, updated_at = ? WHERE norm_key = ?",
                (platform_id, now, norm_key),
            )
        elif platform == "spotify":
            conn.execute(
                "UPDATE library_tracks SET in_spotify = 1, spotify_id = ?, updated_at = ? WHERE norm_key = ?",
                (platform_id, now, norm_key),
            )


def list_library_tracks(
    platform_filter: str = "all",
    query: str = "",
    sort: str = "recent",
    limit: int = 300,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if platform_filter == "both":
        clauses.append("in_spotify = 1 AND in_apple = 1")
    elif platform_filter == "spotify_only":
        clauses.append("in_spotify = 1 AND in_apple = 0")
    elif platform_filter == "apple_only":
        clauses.append("in_apple = 1 AND in_spotify = 0")
    elif platform_filter == "ytmusic":
        clauses.append("in_ytmusic = 1")
    elif platform_filter == "soundcloud":
        clauses.append("in_soundcloud = 1")

    q = (query or "").strip().lower()
    if q:
        clauses.append("(lower(track) LIKE ? OR lower(artist) LIKE ? OR lower(album) LIKE ?)")
        like = f"%{q}%"
        params.extend([like, like, like])

    order_map = {
        "artist": "lower(artist) ASC, lower(album) ASC, lower(track) ASC",
        "title": "lower(track) ASC, lower(artist) ASC",
        "album": "lower(album) ASC, lower(artist) ASC, lower(track) ASC",
        "recent": "updated_at DESC, lower(artist) ASC, lower(track) ASC",
    }
    order_by = order_map.get(sort, order_map["recent"])

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with connect_db() as conn:
        rows = conn.execute(
            f"SELECT * FROM library_tracks {where} ORDER BY {order_by} LIMIT ?",
            params,
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["in_spotify"] = bool(d["in_spotify"])
        d["in_apple"] = bool(d["in_apple"])
        d["in_ytmusic"] = bool(d.get("in_ytmusic"))
        d["in_soundcloud"] = bool(d.get("in_soundcloud"))
        out.append(d)
    return out


def update_library_artwork(norm_key: str, artwork_url: str) -> None:
    if not norm_key or not artwork_url:
        return
    with connect_db() as conn:
        conn.execute(
            "UPDATE library_tracks SET artwork = ? WHERE norm_key = ? AND artwork = ''",
            (artwork_url, norm_key),
        )


def get_spotify_cache(keys: list[str]) -> Optional[tuple[str, str]]:
    clean = [k for k in keys if k]
    if not clean:
        return None
    with connect_db() as conn:
        for k in clean:
            row = conn.execute(
                "SELECT spotify_id, spotify_uri FROM spotify_cache WHERE cache_key = ?",
                (k,),
            ).fetchone()
            if row:
                return str(row["spotify_id"]), str(row["spotify_uri"])
    return None


def save_spotify_cache(
    cache_key: str,
    spotify_id: str,
    spotify_uri: str,
    is_manual: bool = False,
) -> None:
    if not cache_key or not spotify_id or not spotify_uri:
        return
    with connect_db() as conn:
        conn.execute(
            """
            INSERT INTO spotify_cache (cache_key, spotify_id, spotify_uri, is_manual, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                spotify_id = excluded.spotify_id,
                spotify_uri = excluded.spotify_uri,
                is_manual = MAX(spotify_cache.is_manual, excluded.is_manual),
                updated_at = excluded.updated_at
            """,
            (cache_key, spotify_id, spotify_uri, 1 if is_manual else 0, utc_now()),
        )


def prune_old_records(days: int = 90) -> int:
    cutoff = datetime.fromtimestamp(
        datetime.now(timezone.utc).timestamp() - days * 86400, tz=timezone.utc
    ).isoformat()
    with connect_db() as conn:
        cur1 = conn.execute("DELETE FROM seen_tracks WHERE first_seen < ?", (cutoff,))
        cur2 = conn.execute("DELETE FROM scrobble_log WHERE created_at < ?", (cutoff,))
        return int(cur1.rowcount + cur2.rowcount)


def ensure_default_admin(username: str, password: str) -> None:
    with connect_main() as conn:
        count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        if count == 0:
            conn.execute(
                "INSERT INTO users (username, password_hash, role, session_version, created_at, space) "
                "VALUES (?, ?, 'admin', 1, ?, '')",
                (username.strip() or "admin", security.hash_password(password), utc_now()),
            )


class Suspended(ValueError):
    pass


def authenticate_user(username: str, password: str) -> Optional[dict[str, Any]]:
    clean = (username or "").strip()
    if not clean or not password:
        return None
    with connect_main() as conn:
        column = "email" if hosted.on() and "@" in clean else "username"
        row = conn.execute(f"SELECT * FROM users WHERE lower({column}) = lower(?)", (clean,)).fetchone()
        if not row:
            security.waste_time(password)
        if not row or not security.verify_password(password, row["password_hash"]):
            return None
        if row["suspended"]:
            raise Suspended("This account is suspended.")
        conn.execute("UPDATE users SET last_login = ? WHERE id = ?", (utc_now(), row["id"]))
        return {
            "id": row["id"],
            "username": row["username"],
            "role": row["role"],
            "space": row["space"],
            "session_version": row["session_version"],
        }


def get_user_by_id(user_id: int) -> Optional[dict[str, Any]]:
    with connect_main() as conn:
        row = conn.execute(
            "SELECT id, username, role, session_version, created_at, last_login, space, email, suspended FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return dict(row) if row else None


def verify_user_password(user_id: int, password: str) -> bool:
    with connect_main() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
    return bool(row and security.verify_password(password, row["password_hash"]))


def set_suspended(user_id: int, on: bool) -> None:
    with connect_main() as conn:
        conn.execute("UPDATE users SET suspended = ?, session_version = session_version + 1 WHERE id = ? AND space != ''", (utc_now() if on else "", user_id))
        if on:
            conn.execute("DELETE FROM invites WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM email_links WHERE user_id = ?", (user_id,))
    _forget_tokens()


def list_users() -> list[dict[str, Any]]:
    with connect_main() as conn:
        rows = conn.execute(
            "SELECT id, username, role, created_at, last_login, space, email, suspended FROM users ORDER BY id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def _clean_name(username: str) -> str:
    clean = (username or "").strip()
    if len(clean) < 2 or len(clean) > 48:
        raise ValueError("Username must be between 2 and 48 characters.")
    if hosted.on() and user_count() and (problem := hosted.name_problem(clean)):
        raise ValueError(problem)
    return clean


def check_password(password: str) -> None:
    if len(password or "") < 8:
        raise ValueError("Password must be at least 8 characters.")
    if len(password) > 1000:
        raise ValueError("That password is too long.")


def create_user(username: str, password: str, role: str = "user", email: str = "", password_hash: str = "") -> dict[str, Any]:
    clean = _clean_name(username)
    if not password_hash:
        check_password(password)
        password_hash = security.hash_password(password)
    role_val = "admin" if role == "admin" else "user"
    with connect_main() as conn:
        existing = conn.execute(
            "SELECT 1 FROM users WHERE lower(username) = lower(?)", (clean,)
        ).fetchone()
        if existing:
            raise ValueError("That username is taken.")
        taken = conn.execute("SELECT 1 FROM users WHERE space = ''").fetchone()
        space = secrets.token_hex(8) if taken else people.MAIN
        cur = conn.execute(
            "INSERT INTO users (username, password_hash, role, session_version, created_at, space, email) "
            "VALUES (?, ?, ?, 1, ?, ?, ?)",
            (clean, password_hash, role_val, utc_now(), space, email),
        )
        return {"id": int(cur.lastrowid), "username": clean, "role": role_val, "space": space}


def name_taken(username: str) -> bool:
    with connect_main() as conn:
        return conn.execute("SELECT 1 FROM users WHERE lower(username) = lower(?)", ((username or "").strip(),)).fetchone() is not None


def user_by_email(email: str) -> Optional[dict[str, Any]]:
    with connect_main() as conn:
        row = conn.execute("SELECT id FROM users WHERE email != '' AND lower(email) = lower(?)", ((email or "").strip(),)).fetchone()
    return get_user_by_id(row["id"]) if row else None


def set_email(user_id: int, email: str) -> None:
    try:
        with connect_main() as conn:
            conn.execute("UPDATE users SET email = ? WHERE id = ?", (email, user_id))
    except sqlite3.IntegrityError:
        raise ValueError("Another account uses that email.") from None


def save_email_link(email: str, hours: int, user_id: int = 0, username: str = "", password_hash: str = "", invite: str = "") -> str:
    code, now = secrets.token_urlsafe(32), int(time.time())
    with connect_main() as conn:
        conn.execute("DELETE FROM email_links WHERE expires_at < ? OR (user_id > 0 AND user_id = ?)", (now, user_id))
        conn.execute(
            "INSERT INTO email_links (code_hash, user_id, username, email, password_hash, invite, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_code_hash(code), int(user_id), username, email, password_hash, _code_hash(invite) if invite else "", now + hours * 3600),
        )
    return code


def email_link(code: str) -> Optional[dict[str, Any]]:
    with connect_main() as conn:
        row = conn.execute("SELECT * FROM email_links WHERE code_hash = ? AND expires_at > ?", (_code_hash(code), int(time.time()))).fetchone()
    return dict(row) if row else None


def finish_sign_up(code: str, username: str, need_invite: bool) -> dict[str, Any]:
    with connect_main() as conn:
        row = conn.execute(
            "DELETE FROM email_links WHERE code_hash = ? AND user_id = 0 AND expires_at > ? RETURNING *", (_code_hash(code), int(time.time()))
        ).fetchone()
        if not row:
            raise ValueError("This link has expired or was already used.")
        role = "user"
        if row["invite"]:
            invite = conn.execute("DELETE FROM invites WHERE code_hash = ? AND user_id = 0 AND expires_at > ? RETURNING role", (row["invite"], int(time.time()))).fetchone()
            if not invite and need_invite:
                raise ValueError("Your invite has expired or was already used. Ask for a new one.")
            role = invite["role"] if invite else "user"
        elif need_invite:
            raise ValueError("New accounts need an invite right now.")
        if conn.execute("SELECT 1 FROM users WHERE lower(email) = lower(?)", (row["email"],)).fetchone():
            raise ValueError("That email already has an account. Sign in instead.")
        user = create_user(username, "", role=role, email=row["email"], password_hash=row["password_hash"])
        conn.execute("DELETE FROM email_links WHERE user_id = 0 AND lower(email) = lower(?)", (row["email"],))
    return get_user_by_id(user["id"]) or user


def finish_email_change(code: str) -> dict[str, Any]:
    with connect_main() as conn:
        row = conn.execute(
            "DELETE FROM email_links WHERE code_hash = ? AND user_id > 0 AND expires_at > ? RETURNING *", (_code_hash(code), int(time.time()))
        ).fetchone()
        if not row:
            raise ValueError("This link has expired or was already used.")
        set_email(row["user_id"], row["email"])
    return dict(row)


def person_size() -> int:
    base = str(db_path())
    return sum(p.stat().st_size for p in (Path(base), Path(base + "-wal")) if p.exists())


def files_size() -> int:
    return sum(p.stat().st_size for p in files_folder().rglob("*") if p.is_file()) if not people.is_main() else 0


def update_username(user_id: int, new_username: str) -> str:
    clean = _clean_name(new_username)
    with connect_main() as conn:
        existing = conn.execute(
            "SELECT id FROM users WHERE lower(username) = lower(?) AND id != ?", (clean, user_id)
        ).fetchone()
        if existing:
            raise ValueError("Username is already taken.")
        conn.execute("UPDATE users SET username = ? WHERE id = ?", (clean, user_id))
    return clean


def update_password(user_id: int, new_password: str) -> int:
    check_password(new_password)
    with connect_main() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ?, session_version = session_version + 1 WHERE id = ?",
            (security.hash_password(new_password), user_id),
        )
        row = conn.execute("SELECT session_version FROM users WHERE id = ?", (user_id,)).fetchone()
    return int(row["session_version"]) if row else 1


def update_user_role(user_id: int, role: str) -> None:
    role_val = "admin" if role == "admin" else "user"
    with connect_main() as conn:
        found = conn.execute("SELECT space FROM users WHERE id = ?", (user_id,)).fetchone()
        if not found:
            raise ValueError("That person doesn't exist.")
        if role_val != "admin":
            if found["space"] == people.MAIN:
                raise ValueError("The main account is always an admin.")
            admins = conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE role = 'admin' AND id != ?", (user_id,)
            ).fetchone()["c"]
            if admins == 0:
                raise ValueError("Cannot demote the last admin account.")
        conn.execute(
            "UPDATE users SET role = ?, session_version = session_version + 1 WHERE id = ?",
            (role_val, user_id),
        )


def delete_user(user_id: int, keep_file: bool = False) -> str:
    with connect_main() as conn:
        row = conn.execute("SELECT role, space, username, email FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise ValueError("User not found.")
        if row["space"] == people.MAIN:
            raise ValueError("The main account can't be removed.")
        if row["role"] == "admin":
            admins = conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE role = 'admin' AND id != ?", (user_id,)
            ).fetchone()["c"]
            if admins == 0:
                raise ValueError("Cannot delete the last admin account.")
    if keep_file:
        _keep_file(row["space"], row["username"])
    with connect_main() as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.execute("DELETE FROM invites WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM email_links WHERE user_id = ? OR (email != '' AND lower(email) = lower(?))", (user_id, row["email"]))
    for kind in SHARED_SERVERS:
        set_shared_account(kind, row["space"], "")
    _erase(row["space"])
    return row["space"]


INVITE_DAYS = 7
RESET_HOURS = 24


def _code_hash(code: str) -> str:
    return hashlib.sha256((code or "").strip().encode()).hexdigest()


def create_invite(role: str = "user", user_id: int = 0, hours: int = 0) -> dict[str, Any]:
    code = secrets.token_urlsafe(24)
    expires = int(time.time()) + (hours or (RESET_HOURS if user_id else INVITE_DAYS * 24)) * 3600
    with connect_main() as conn:
        conn.execute("DELETE FROM invites WHERE expires_at < ? OR (user_id > 0 AND user_id = ?)", (int(time.time()), user_id))
        conn.execute(
            "INSERT INTO invites (code_hash, role, user_id, expires_at) VALUES (?, ?, ?, ?)",
            (_code_hash(code), "admin" if role == "admin" else "user", int(user_id), expires),
        )
    return {"code": code, "expires_at": expires}


def get_invite(code: str) -> Optional[dict[str, Any]]:
    with connect_main() as conn:
        row = conn.execute("SELECT * FROM invites WHERE code_hash = ? AND expires_at > ?", (_code_hash(code), int(time.time()))).fetchone()
    return dict(row) if row else None


def list_invites() -> list[dict[str, Any]]:
    with connect_main() as conn:
        rows = conn.execute("SELECT code_hash, role, expires_at FROM invites WHERE user_id = 0 AND expires_at > ? ORDER BY expires_at", (int(time.time()),)).fetchall()
    return [{"id": r["code_hash"][:16], "role": r["role"], "expires_at": r["expires_at"]} for r in rows]


def cancel_invite(invite_id: str) -> None:
    with connect_main() as conn:
        conn.execute("DELETE FROM invites WHERE user_id = 0 AND substr(code_hash, 1, 16) = ?", (invite_id,))


def _spend_invite(code: str) -> dict[str, Any]:
    invite = get_invite(code)
    with connect_main() as conn:
        spent = conn.execute("DELETE FROM invites WHERE code_hash = ?", (_code_hash(code),)).rowcount
    if not invite or not spent:
        raise ValueError("This link has expired or was already used. Ask for a new one.")
    return invite


def _return_invite(code: str, invite: dict[str, Any]) -> None:
    with connect_main() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO invites (code_hash, role, user_id, expires_at) VALUES (?, ?, ?, ?)",
            (_code_hash(code), invite["role"], invite["user_id"], invite["expires_at"]),
        )


def join(code: str, username: str, password: str) -> None:
    invite = _spend_invite(code)
    try:
        if invite["user_id"]:
            update_password(invite["user_id"], password)
        else:
            create_user(username, password, role=invite["role"])
    except ValueError:
        _return_invite(code, invite)
        raise


def _keep_file(space: str, name: str) -> Path:
    folder = DB_PATH.parent / "removed"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    safe = "".join(c if c.isalnum() else "-" for c in name)[:40] or "person"
    target = folder / f"{safe}-{datetime.now():%Y%m%d-%H%M%S}.db"
    with people.acting_as(space):
        with connect_db():
            pass
        copy_database(target)
    return target


def _erase(space: str) -> None:
    if space == people.MAIN:
        return
    path = db_path(space)
    with people.acting_as(space):
        folder = files_folder()
    reset_connections()
    _prepared.discard(str(path))
    people.forget(space)
    _forget_tokens()
    for end in ("", "-wal", "-shm"):
        Path(str(path) + end).unlink(missing_ok=True)
    shutil.rmtree(folder, ignore_errors=True)


def spaces() -> list[str]:
    with connect_main() as conn:
        found = [r["space"] for r in conn.execute("SELECT space FROM users ORDER BY id")]
    return [people.MAIN] + [s for s in found if s]


def working_spaces() -> list[str]:
    with connect_main() as conn:
        return [people.MAIN] + [r["space"] for r in conn.execute("SELECT space FROM users WHERE suspended = '' AND space != '' ORDER BY id")]


def username_here() -> str:
    with connect_main() as conn:
        row = conn.execute("SELECT username FROM users WHERE space = ?", (people.current(),)).fetchone()
    return row["username"] if row else ""


TOKEN_KEYS = ("webhook_token", "badge_token", "extension_token")
_tokens: dict[str, dict[str, str]] = {}
_tokens_lock = threading.Lock()
_tokens_turn = 0


def _forget_tokens() -> None:
    global _tokens_turn
    with _tokens_lock:
        _tokens_turn += 1
        _tokens.clear()


def _token_of(space: str, key: str) -> str:
    try:
        with people.acting_as(space):
            return get_config(key)
    except people.NotSignedIn:
        return ""


def space_for_token(provided: str, key: str) -> Optional[str]:
    if not provided:
        return None
    wanted = _code_hash(provided)
    with _tokens_lock:
        known, turn = _tokens.get(key), _tokens_turn
    if known is None:
        known = {}
        for space in working_spaces():
            token = _token_of(space, key)
            if token:
                known.setdefault(_code_hash(token), space)
        with _tokens_lock:
            if turn == _tokens_turn:
                _tokens[key] = known
    space = known.get(wanted)
    if space is None or not hmac.compare_digest(_token_of(space, key).encode(), provided.strip().encode()):
        return None
    return space


def library_stats() -> dict[str, int]:
    with connect_db() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN in_spotify = 1 AND in_apple = 1 THEN 1 ELSE 0 END) AS both_count,
                SUM(CASE WHEN in_spotify = 1 AND in_apple = 0 THEN 1 ELSE 0 END) AS spotify_only,
                SUM(CASE WHEN in_apple = 1 AND in_spotify = 0 THEN 1 ELSE 0 END) AS apple_only,
                SUM(CASE WHEN in_ytmusic = 1 THEN 1 ELSE 0 END) AS ytmusic_count,
                SUM(CASE WHEN in_soundcloud = 1 THEN 1 ELSE 0 END) AS soundcloud_count
            FROM library_tracks
            """
        ).fetchone()
    return {
        "total": int(row["total"] or 0),
        "both": int(row["both_count"] or 0),
        "spotify_only": int(row["spotify_only"] or 0),
        "apple_only": int(row["apple_only"] or 0),
        "ytmusic": int(row["ytmusic_count"] or 0),
        "soundcloud": int(row["soundcloud_count"] or 0),
    }


def get_library_track(norm_key: str) -> Optional[dict[str, Any]]:
    with connect_db() as conn:
        row = conn.execute(
            "SELECT * FROM library_tracks WHERE norm_key = ?", (norm_key,)
        ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["in_spotify"] = bool(d["in_spotify"])
    d["in_apple"] = bool(d["in_apple"])
    return d


def has_plex_configured(cfg: dict[str, str]) -> bool:
    return cfg.get("plex_enabled") == "1" and bool(cfg.get("plex_url") and cfg.get("plex_token"))


def has_jellyfin_configured(cfg: dict[str, str]) -> bool:
    return cfg.get("jellyfin_enabled") == "1" and bool(cfg.get("jellyfin_url") and cfg.get("jellyfin_api_key"))


def has_spotify_listen_configured(cfg: dict[str, str]) -> bool:
    return cfg.get("spotify_listen") == "1" and bool(cfg.get("spotify_listen_tokens"))


def has_ytmusic_configured(cfg: dict[str, str]) -> bool:
    return cfg.get("ytmusic_scrobble") == "1" and bool(cfg.get("ytmusic_cookie"))


def has_subsonic_configured(cfg: dict[str, str]) -> bool:
    return cfg.get("subsonic_enabled") == "1" and bool(
        cfg.get("subsonic_url") and cfg.get("subsonic_user") and cfg.get("subsonic_password")
    )


def has_maloja_configured(cfg: dict[str, str]) -> bool:
    return bool(cfg.get("maloja_url") and cfg.get("maloja_api_key"))


def list_transformers() -> list[dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT * FROM transformers ORDER BY priority ASC, id ASC"
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["enabled"] = bool(d["enabled"])
        out.append(d)
    return out


def add_transformer(
    name: str,
    field: str,
    pattern: str,
    replacement: str = "",
    priority: int = 100,
) -> int:
    clean_field = field if field in ("track", "artist", "album", "all") else "track"
    with connect_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO transformers (name, field, pattern, replacement, enabled, priority, created_at)
            VALUES (?, ?, ?, ?, 1, ?, ?)
            """,
            (name.strip() or "Custom Rule", clean_field, pattern, replacement, int(priority), utc_now()),
        )
        return int(cur.lastrowid)


def toggle_transformer(rule_id: int, enabled: bool) -> None:
    with connect_db() as conn:
        conn.execute(
            "UPDATE transformers SET enabled = ? WHERE id = ?",
            (1 if enabled else 0, int(rule_id)),
        )


def delete_transformer(rule_id: int) -> None:
    with connect_db() as conn:
        conn.execute("DELETE FROM transformers WHERE id = ?", (int(rule_id),))


def dlq_enqueue(
    client: str,
    source: str,
    track: str,
    artist: str,
    album: str = "",
    artwork: str = "",
    isrc: str = "",
    played_at: Optional[int] = None,
    error: str = "",
) -> int:
    import time as _t

    now_ts = int(_t.time())
    ts = int(played_at or now_ts)
    with connect_db() as conn:
        existing = conn.execute(
            """
            SELECT id, attempts FROM dead_letter_queue
            WHERE client = ? AND LOWER(track) = LOWER(?) AND LOWER(artist) = LOWER(?)
              AND ABS(played_at - ?) <= 120
            LIMIT 1
            """,
            (client, track, artist, ts),
        ).fetchone()
        if existing:
            attempts = int(existing["attempts"]) + 1
            delay = min(3600, 60 * (2 ** min(attempts, 6)))
            conn.execute(
                "UPDATE dead_letter_queue SET error = ?, attempts = ?, next_retry_at = ? WHERE id = ?",
                ((error or "")[:300], attempts, now_ts + delay, existing["id"]),
            )
            return int(existing["id"])
        cur = conn.execute(
            """
            INSERT INTO dead_letter_queue
                (client, source, track, artist, album, artwork, isrc, played_at, error, attempts, next_retry_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (client, source, track, artist, album, artwork, isrc, ts, (error or "")[:300], now_ts + 60, utc_now()),
        )
        return int(cur.lastrowid)


def dlq_list(limit: int = 100) -> list[dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT * FROM dead_letter_queue ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def dlq_get(item_id: int) -> Optional[dict[str, Any]]:
    with connect_db() as conn:
        row = conn.execute(
            "SELECT * FROM dead_letter_queue WHERE id = ?", (int(item_id),)
        ).fetchone()
    return dict(row) if row else None


def dlq_due(now_ts: int, limit: int = 20) -> list[dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM dead_letter_queue
            WHERE next_retry_at <= ? AND attempts < 10
            ORDER BY next_retry_at ASC LIMIT ?
            """,
            (int(now_ts), limit),
        ).fetchall()
    return [dict(r) for r in rows]


def dlq_mark_retry_failed(item_id: int, error: str) -> None:
    import time as _t

    now_ts = int(_t.time())
    with connect_db() as conn:
        row = conn.execute(
            "SELECT attempts FROM dead_letter_queue WHERE id = ?", (int(item_id),)
        ).fetchone()
        if not row:
            return
        attempts = int(row["attempts"]) + 1
        delay = min(3600, 60 * (2 ** min(attempts, 6)))
        conn.execute(
            "UPDATE dead_letter_queue SET error = ?, attempts = ?, next_retry_at = ? WHERE id = ?",
            ((error or "")[:300], attempts, now_ts + delay, int(item_id)),
        )


def dlq_remove(item_id: int) -> None:
    with connect_db() as conn:
        conn.execute("DELETE FROM dead_letter_queue WHERE id = ?", (int(item_id),))


def dlq_clear() -> None:
    with connect_db() as conn:
        conn.execute("DELETE FROM dead_letter_queue")


def dlq_count() -> int:
    with connect_db() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM dead_letter_queue").fetchone()
    return int(row["c"] or 0)


def record_endpoint_stat(
    kind: str,
    name: str,
    status: str = "active",
    detail: str = "",
    captured_delta: int = 0,
    delivered_delta: int = 0,
    failed_delta: int = 0,
    last_event: Optional[str] = None,
) -> None:
    now = utc_now()
    with connect_db() as conn:
        conn.execute(
            """
            INSERT INTO endpoint_stats
                (kind, name, status, detail, captured_count, delivered_count, failed_count, last_event, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(kind, name) DO UPDATE SET
                status = excluded.status,
                detail = excluded.detail,
                captured_count = endpoint_stats.captured_count + excluded.captured_count,
                delivered_count = endpoint_stats.delivered_count + excluded.delivered_count,
                failed_count = endpoint_stats.failed_count + excluded.failed_count,
                last_event = COALESCE(excluded.last_event, endpoint_stats.last_event),
                updated_at = excluded.updated_at
            """,
            (
                kind,
                name,
                status,
                (detail or "")[:200],
                int(captured_delta),
                int(delivered_delta),
                int(failed_delta),
                last_event,
                now,
            ),
        )


def list_endpoint_stats() -> dict[str, dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute("SELECT * FROM endpoint_stats").fetchall()
    return {f"{r['kind']}:{r['name']}": dict(r) for r in rows}


def user_count() -> int:
    with connect_main() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()
    return int(row["c"] or 0)


def get_play(play_id: int) -> Optional[dict[str, Any]]:
    with connect_db() as conn:
        row = conn.execute("SELECT * FROM plays WHERE id = ?", (int(play_id),)).fetchone()
    if not row:
        return None
    item = dict(row)
    try:
        item["clients"] = json.loads(item.get("clients") or "{}")
    except ValueError:
        item["clients"] = {}
    return item


def update_play(play_id: int, track: str, artist: str, album: str, played_at: int, norm_key: str) -> bool:
    with connect_db() as conn:
        cur = conn.execute(
            "UPDATE plays SET track = ?, artist = ?, album = ?, played_at = ?, norm_key = ? WHERE id = ?",
            (track, artist, album, int(played_at), norm_key, int(play_id)),
        )
        return cur.rowcount > 0


def delete_play(play_id: int) -> bool:
    with connect_db() as conn:
        cur = conn.execute("DELETE FROM plays WHERE id = ?", (int(play_id),))
        return cur.rowcount > 0


def _is_imported(conn: sqlite3.Connection, row: dict[str, Any], import_id: int, window_seconds: int) -> bool:
    ts = int(row["played_at"])
    near = conn.execute(
        "SELECT import_id, played_at FROM plays WHERE norm_key = ? AND played_at BETWEEN ? AND ?",
        (row["norm_key"], ts - window_seconds, ts + window_seconds),
    ).fetchall()
    return any(not import_id or r["import_id"] != import_id or r["played_at"] == ts for r in near)


def import_plays(rows: list[dict[str, Any]], window_seconds: int = 60, import_id: int = 0) -> int:
    added = 0
    now = utc_now()
    with connect_db() as conn:
        for r in rows:
            if _is_imported(conn, r, import_id, window_seconds):
                continue
            conn.execute(
                """
                INSERT INTO plays (source, track, artist, album, artwork, norm_key, played_at, duration, clients, created_at, import_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', ?, ?)
                """,
                (
                    r.get("source", "import"),
                    r["track"],
                    r["artist"],
                    r.get("album", ""),
                    r.get("artwork", ""),
                    r["norm_key"],
                    int(r["played_at"]),
                    int(r.get("duration") or 0),
                    now,
                    int(import_id),
                ),
            )
            added += 1
    return added


def count_already_here(rows: list[dict[str, Any]], window_seconds: int = 60) -> int:
    with connect_db() as conn:
        return sum(_is_imported(conn, r, 0, window_seconds) for r in rows)


_IMPORT_JSON = ("params", "position", "summary")


def _import_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    for name in _IMPORT_JSON:
        item[name] = json.loads(item[name] or "{}")
    return item


def create_import(kind: str, label: str, status: str, params: Optional[dict[str, Any]] = None) -> int:
    now = int(time.time())
    with connect_db() as conn:
        cur = conn.execute(
            "INSERT INTO imports (kind, label, status, params, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (kind, label[:200], status, json.dumps(params or {}), now, now),
        )
        return int(cur.lastrowid)


def update_import(import_id: int, **fields: Any) -> None:
    fields["updated_at"] = int(time.time())
    values = [json.dumps(v) if k in _IMPORT_JSON else v for k, v in fields.items()]
    with connect_db() as conn:
        conn.execute(f"UPDATE imports SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", values + [int(import_id)])


def get_import(import_id: int) -> Optional[dict[str, Any]]:
    with connect_db() as conn:
        row = conn.execute("SELECT * FROM imports WHERE id = ?", (int(import_id),)).fetchone()
    return _import_row(row) if row else None


def list_imports(limit: int = 20) -> list[dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute("SELECT * FROM imports ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    return [_import_row(r) for r in rows]


def delete_import(import_id: int) -> None:
    with connect_db() as conn:
        conn.execute("DELETE FROM imports WHERE id = ?", (int(import_id),))


def remove_imported_plays(import_id: int) -> int:
    if int(import_id) <= 0:
        return 0
    removed = 0
    while True:
        with connect_db() as conn:
            cur = conn.execute(
                "DELETE FROM plays WHERE id IN (SELECT id FROM plays WHERE import_id = ? AND import_id > 0 LIMIT 5000)", (int(import_id),)
            )
        removed += cur.rowcount
        if cur.rowcount < 5000:
            return removed


def iter_plays(batch: int = 1000) -> Iterator[dict[str, Any]]:
    last = (-1, -1)
    while True:
        with connect_db() as conn:
            rows = conn.execute(
                "SELECT id, played_at, track, artist, album, duration, source, artwork FROM plays "
                "WHERE (played_at, id) > (?, ?) ORDER BY played_at, id LIMIT ?",
                (*last, batch),
            ).fetchall()
        for row in rows:
            yield dict(row)
        if len(rows) < batch:
            return
        last = (rows[-1]["played_at"], rows[-1]["id"])


def search_plays(query: str = "", limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    where = ""
    params: list[Any] = []
    q = (query or "").strip()
    if q:
        where = "WHERE track LIKE ? OR artist LIKE ? OR album LIKE ?"
        like = f"%{q}%"
        params = [like, like, like]
    with connect_db() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS c FROM plays {where}", params).fetchone()["c"]
        rows = conn.execute(
            f"SELECT * FROM plays {where} ORDER BY played_at DESC, id DESC LIMIT ? OFFSET ?",
            params + [int(limit), int(offset)],
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        try:
            item["clients"] = json.loads(item.get("clients") or "{}")
        except ValueError:
            item["clients"] = {}
        out.append(item)
    return out, int(total or 0)


ASSUMED_TRACK_SECONDS = 210
_SECONDS = f"SUM(CASE WHEN duration > 0 THEN duration ELSE {ASSUMED_TRACK_SECONDS} END)"


def _labels(shape: str) -> Callable[[int], str]:
    label, until = "", -1

    def name(moment: int) -> str:
        nonlocal label, until
        if moment >= until:
            at = datetime.fromtimestamp(moment)
            label = at.strftime(shape)
            if "%H" in shape:
                until = moment + 3600 - at.minute * 60
            else:
                until = (datetime(at.year, at.month, at.day) + timedelta(days=1)).timestamp()
        return label

    return name


def _by_date(conn: sqlite3.Connection, shape: str, where: str = "1", params: tuple = ()) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    name = _labels(shape)
    for block, plays, secs in conn.execute(
        f"SELECT played_at / 900 AS block, COUNT(*), {_SECONDS} FROM plays WHERE {where} GROUP BY block ORDER BY block", params
    ):
        total = found.setdefault(name(block * 900), [0, 0])
        total[0] += plays
        total[1] += secs or 0
    return found


def replay_periods() -> dict[str, Any]:
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT strftime('%Y-%m', played_at, 'unixepoch', 'localtime') AS ym, COUNT(*) AS c "
            "FROM plays GROUP BY ym ORDER BY ym DESC"
        ).fetchall()
    months = [{"month": r["ym"], "plays": int(r["c"])} for r in rows if r["ym"]]
    years = sorted({m["month"][:4] for m in months}, reverse=True)
    return {"years": years, "months": months}


def replay_stats(start_ts: int, end_ts: int, limit: int = 10) -> dict[str, Any]:
    secs = f"CASE WHEN duration > 0 THEN duration ELSE {ASSUMED_TRACK_SECONDS} END"
    rng = "played_at >= ? AND played_at < ?"
    p = (int(start_ts), int(end_ts))
    with connect_db() as conn:
        head = conn.execute(
            f"SELECT COUNT(*) AS plays, COALESCE(SUM({secs}), 0) AS secs, "
            f"COUNT(DISTINCT LOWER(artist)) AS artists, COUNT(DISTINCT norm_key) AS tracks, "
            f"MIN(played_at) AS first_ts, MAX(played_at) AS last_ts FROM plays WHERE {rng}",
            p,
        ).fetchone()
        artists = conn.execute(
            f"SELECT artist, COUNT(*) AS plays, SUM({secs}) AS secs, "
            f"(SELECT artwork FROM plays p2 WHERE LOWER(p2.artist) = LOWER(plays.artist) AND p2.artwork != '' "
            f"ORDER BY p2.played_at DESC LIMIT 1) AS artwork, "
            f"(SELECT track FROM plays p3 WHERE LOWER(p3.artist) = LOWER(plays.artist) "
            f"GROUP BY p3.norm_key ORDER BY COUNT(*) DESC LIMIT 1) AS top_track "
            f"FROM plays WHERE {rng} GROUP BY LOWER(artist) ORDER BY secs DESC, plays DESC LIMIT ?",
            p + (limit,),
        ).fetchall()
        tracks = conn.execute(
            f"SELECT track, artist, COUNT(*) AS plays, SUM({secs}) AS secs, MAX(artwork) AS artwork "
            f"FROM plays WHERE {rng} GROUP BY norm_key ORDER BY plays DESC, secs DESC LIMIT ?",
            p + (limit,),
        ).fetchall()
        albums = conn.execute(
            f"SELECT album, artist, COUNT(*) AS plays, SUM({secs}) AS secs, MAX(artwork) AS artwork "
            f"FROM plays WHERE {rng} AND album != '' GROUP BY LOWER(album), LOWER(artist) "
            f"ORDER BY secs DESC, plays DESC LIMIT ?",
            p + (limit,),
        ).fetchall()
        hours = conn.execute(
            f"SELECT CAST(strftime('%H', played_at, 'unixepoch', 'localtime') AS INTEGER) AS h, COUNT(*) AS c "
            f"FROM plays WHERE {rng} GROUP BY h",
            p,
        ).fetchall()
        days = conn.execute(
            f"SELECT strftime('%Y-%m-%d', played_at, 'unixepoch', 'localtime') AS d, COUNT(*) AS c, SUM({secs}) AS secs "
            f"FROM plays WHERE {rng} GROUP BY d ORDER BY d",
            p,
        ).fetchall()
        sources_rows = conn.execute(
            f"SELECT source, COUNT(*) AS c FROM plays WHERE {rng} GROUP BY source ORDER BY c DESC",
            p,
        ).fetchall()

    by_hour = [0] * 24
    for r in hours:
        if r["h"] is not None:
            by_hour[int(r["h"])] = int(r["c"])
    day_list = [{"day": r["d"], "plays": int(r["c"]), "minutes": round((r["secs"] or 0) / 60)} for r in days]
    streak = best = 0
    prev = None
    for d in day_list:
        cur = datetime.strptime(d["day"], "%Y-%m-%d").date()
        streak = streak + 1 if prev is not None and (cur - prev).days == 1 else 1
        best = max(best, streak)
        prev = cur
    src_counts: dict[str, int] = {}
    for r in sources_rows:
        base = (r["source"] or "unknown").split(":")[0]
        src_counts[base] = src_counts.get(base, 0) + int(r["c"])
    return {
        "plays": int(head["plays"] or 0),
        "minutes": round((head["secs"] or 0) / 60),
        "unique_artists": int(head["artists"] or 0),
        "unique_tracks": int(head["tracks"] or 0),
        "first_ts": head["first_ts"],
        "last_ts": head["last_ts"],
        "top_artists": [
            {
                "artist": r["artist"],
                "plays": int(r["plays"]),
                "minutes": round((r["secs"] or 0) / 60),
                "artwork": r["artwork"] or "",
                "track": r["top_track"] or "",
            }
            for r in artists
        ],
        "top_tracks": [
            {"track": r["track"], "artist": r["artist"], "plays": int(r["plays"]), "minutes": round((r["secs"] or 0) / 60), "artwork": r["artwork"] or ""}
            for r in tracks
        ],
        "top_albums": [
            {"album": r["album"], "artist": r["artist"], "plays": int(r["plays"]), "minutes": round((r["secs"] or 0) / 60), "artwork": r["artwork"] or ""}
            for r in albums
        ],
        "by_hour": by_hour,
        "days": day_list,
        "best_streak": best,
        "sources": src_counts,
    }


_GROUPS = {
    "artist": ("LOWER(artist)", "artist != ''"),
    "album": ("LOWER(artist), LOWER(album)", "album != ''"),
    "song": ("norm_key", "track != ''"),
}


def chart(kind: str, since: int = 0, query: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    group, keep = _GROUPS[kind]
    where, params = f"{keep} AND played_at >= ?", [int(since)]
    for word in (query or "").split()[:6]:
        like = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        cols = {"artist": ("artist",), "album": ("album", "artist"), "song": ("track", "artist")}[kind]
        where += " AND (" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in cols) + ")"
        params += [like] * len(cols)
    with connect_db() as conn:
        rows = conn.execute(
            f"SELECT artist, album, track, norm_key, COUNT(*) AS plays, {_SECONDS} AS secs, MAX(artwork) AS artwork, COUNT(*) OVER () AS total "
            f"FROM plays WHERE {where} GROUP BY {group} ORDER BY plays DESC, secs DESC, {group} LIMIT ? OFFSET ?",
            (*params, int(limit), int(offset)),
        ).fetchall()
        total = rows[0]["total"] if rows else conn.execute(f"SELECT COUNT(*) FROM (SELECT 1 FROM plays WHERE {where} GROUP BY {group})", params).fetchone()[0]
    loved = loved_among([r["norm_key"] for r in rows]) if kind == "song" else set()
    return {"total": int(total), "items": [_chart_row(kind, r, loved) for r in rows]}


def _chart_row(kind: str, r: Any, loved: set[str]) -> dict[str, Any]:
    out = {"artist": r["artist"], "plays": int(r["plays"]), "minutes": round((r["secs"] or 0) / 60), "artwork": r["artwork"] or ""}
    if kind != "artist":
        out["album"] = r["album"]
    if kind == "song":
        out.update(track=r["track"], loved=r["norm_key"] in loved)
    return out


def music_item(kind: str, artist: str, name: str = "") -> Optional[dict[str, Any]]:
    if kind == "artist":
        where, params = "LOWER(artist) = LOWER(?)", [artist]
    elif kind == "album":
        where, params = "LOWER(artist) = LOWER(?) AND LOWER(album) = LOWER(?)", [artist, name]
    else:
        where, params = "norm_key = ?", [songkeys.song_key(artist, name)]
    group, ranked = _GROUPS[kind]
    ranked = {"artist": "LOWER(artist) != ''", "song": "1"}.get(kind, ranked)
    with connect_db() as conn:
        head = conn.execute(
            f"SELECT COUNT(*) AS plays, {_SECONDS} AS secs, MIN(played_at) AS first, MAX(played_at) AS last, MAX(artwork) AS artwork, MAX(duration) AS duration, "
            f"COUNT(DISTINCT norm_key) AS songs, COUNT(DISTINCT NULLIF(LOWER(album), '')) AS albums FROM plays WHERE {where}", params,
        ).fetchone()
        if not head["plays"]:
            return None
        newest = conn.execute(f"SELECT track, artist, album FROM plays WHERE {where} ORDER BY album = '', played_at DESC LIMIT 1", params).fetchone()
        rank = conn.execute(
            f"SELECT COUNT(*) FROM (SELECT 1 FROM plays WHERE {ranked} GROUP BY {group} HAVING COUNT(*) > ?)", (head["plays"],)
        ).fetchone()[0]
        months = {m: c for m, (c, _) in _by_date(conn, "%Y-%m", where, tuple(params)).items()}
        recent = conn.execute(
            f"SELECT id, track, artist, album, artwork, played_at, source FROM plays WHERE {where} ORDER BY played_at DESC, id DESC LIMIT 10", params
        ).fetchall()
        songs = albums = []
        if kind != "song":
            songs = conn.execute(
                f"SELECT artist, album, track, norm_key, COUNT(*) AS plays, {_SECONDS} AS secs, MAX(artwork) AS artwork FROM plays "
                f"WHERE {where} GROUP BY norm_key ORDER BY plays DESC, secs DESC LIMIT 50", params,
            ).fetchall()
        if kind == "artist":
            albums = conn.execute(
                f"SELECT artist, album, track, norm_key, COUNT(*) AS plays, {_SECONDS} AS secs, MAX(artwork) AS artwork FROM plays "
                f"WHERE {where} AND album != '' GROUP BY LOWER(album) ORDER BY plays DESC, secs DESC LIMIT 50", params,
            ).fetchall()
    years: dict[str, int] = {}
    for month, count in months.items():
        years[month[:4]] = years.get(month[:4], 0) + count
    loved = loved_among([r["norm_key"] for r in songs] + ([params[0]] if kind == "song" else []))
    return {
        "kind": kind, "artist": newest["artist"], "album": newest["album"] if kind != "artist" else "", "track": newest["track"] if kind == "song" else "",
        "artwork": head["artwork"] or "", "plays": int(head["plays"]), "minutes": round((head["secs"] or 0) / 60), "duration": int(head["duration"] or 0),
        "first": int(head["first"]), "last": int(head["last"]), "rank": int(rank) + 1, "song_count": int(head["songs"]), "album_count": int(head["albums"]),
        "loved": kind == "song" and params[0] in loved, "years": years,
        "months": months, "recent": [dict(r) for r in recent],
        "songs": [_chart_row("song", r, loved) for r in songs], "albums": [_chart_row("album", r, loved) for r in albums],
    }


def loved_among(keys: list[str]) -> set[str]:
    found: set[str] = set()
    wanted = list(dict.fromkeys(keys))
    with connect_db() as conn:
        for i in range(0, len(wanted), 400):
            part = wanted[i : i + 400]
            found.update(r[0] for r in conn.execute(f"SELECT norm_key FROM loved_songs WHERE norm_key IN ({','.join('?' * len(part))})", part))
    return found


def set_loved(artist: str, track: str, on: bool, album: str = "", artwork: str = "") -> bool:
    key = songkeys.song_key(artist, track)
    with connect_db() as conn:
        if not on:
            return conn.execute("DELETE FROM loved_songs WHERE norm_key = ?", (key,)).rowcount > 0
        known = conn.execute("SELECT album, artwork FROM plays WHERE norm_key = ? ORDER BY artwork = '', played_at DESC LIMIT 1", (key,)).fetchone()
        return conn.execute(
            "INSERT OR IGNORE INTO loved_songs (norm_key, track, artist, album, artwork, loved_at) VALUES (?, ?, ?, ?, ?, ?)",
            (key, track.strip()[:500], artist.strip()[:500], album or (known["album"] if known else ""), artwork or (known["artwork"] if known else ""), int(datetime.now().timestamp())),
        ).rowcount > 0


def loved_songs(query: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    like = f"%{(query or '').strip()}%"
    with connect_db() as conn:
        total = conn.execute("SELECT COUNT(*) FROM loved_songs WHERE track || ' ' || artist || ' ' || track LIKE ?", (like,)).fetchone()[0]
        rows = conn.execute(
            "SELECT l.*, (SELECT COUNT(*) FROM plays p WHERE p.norm_key = l.norm_key) AS plays FROM loved_songs l "
            "WHERE track || ' ' || artist || ' ' || track LIKE ? ORDER BY loved_at DESC, norm_key LIMIT ? OFFSET ?", (like, int(limit), int(offset)),
        ).fetchall()
    return {"total": int(total), "items": [{**{k: v for k, v in dict(r).items() if k != "norm_key"}, "loved": True} for r in rows]}


def artist_key(name: str) -> str:
    return " ".join((name or "").lower().split())


def get_artist_images(names: list[str]) -> dict[str, dict[str, Any]]:
    keys = sorted({artist_key(n) for n in names if n})
    if not keys:
        return {}
    with connect_main() as conn:
        rows = conn.execute(
            f"SELECT key, url, checked_at FROM artist_images WHERE key IN ({','.join('?' * len(keys))})", keys
        ).fetchall()
    return {r["key"]: {"url": r["url"], "checked_at": int(r["checked_at"])} for r in rows}


def save_artist_image(name: str, url: str) -> None:
    key = artist_key(name)
    if not key:
        return
    with connect_main() as conn:
        conn.execute(
            "INSERT INTO artist_images (key, name, url, checked_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET name = excluded.name, url = excluded.url, checked_at = excluded.checked_at",
            (key, name.strip(), url or "", int(time.time())),
        )


def backfill_artwork(norm_key: str, artwork: str) -> None:
    if not norm_key or not artwork:
        return
    with connect_db() as conn:
        conn.execute("UPDATE plays SET artwork = ? WHERE norm_key = ? AND artwork = ''", (artwork, norm_key))


def recent_plays(limit: int = 12) -> list[dict[str, Any]]:
    return list_plays(limit=limit)
