from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Optional

import importer
import people
import transfer
import hosted
import security
import songkeys
import storage

log = logging.getLogger("nowheard.backups")

KEY_ROW = "backup_key"
HERE_ROW = "backup_key_here"
MIN_PASSWORD = 8
SERVICES = (
    ("apple_", "Apple Music"),
    ("spotify_", "Spotify"),
    ("ytmusic_", "YouTube Music"),
    ("lastfm_", "Last.fm"),
    ("listenbrainz_", "ListenBrainz"),
    ("plex_", "Plex"),
    ("jellyfin_", "Jellyfin"),
    ("subsonic_", "Navidrome"),
    ("maloja_", "Maloja"),
    ("notify_", "Alerts"),
    ("webhook_", "Webhook and app links"),
    ("badge_", "Live badge link"),
    ("extension_", "Browser extension"),
)


class BackupError(Exception):
    needs_password = False


class PasswordNeeded(BackupError):
    needs_password = True


def create(password: str = "") -> bytes:
    if password and len(password) < MIN_PASSWORD:
        raise BackupError(f"Use at least {MIN_PASSWORD} characters for the backup password.")
    folder = Path(tempfile.mkdtemp())
    try:
        target = folder / "backup.db"
        storage.copy_database(target)
        conn = sqlite3.connect(str(target))
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("DELETE FROM config WHERE key IN (?, ?)", (KEY_ROW, HERE_ROW))
            _leave_others_out(conn)
            conn.execute("PRAGMA secure_delete=ON")
            key = secrets.token_bytes(32) if password else b""
            _reseal(conn, key)
            if password:
                here = security.encrypt_value(f"{people.current()}:{key.hex()}", storage.DB_PATH.parent)
                conn.executemany("INSERT INTO config (key, value) VALUES (?, ?)", [(KEY_ROW, security.wrap_key(key, password)), (HERE_ROW, here)])
            conn.commit()
            conn.execute("VACUUM")
        finally:
            conn.close()
        return target.read_bytes()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _reseal(conn: sqlite3.Connection, key: bytes) -> None:
    if not key:
        if hosted.on():
            conn.executemany("DELETE FROM config WHERE key = ?", [(k,) for k in security.SENSITIVE_KEYS])
            conn.execute("UPDATE imports SET params = '{}'") if _has_table(conn, "imports") else None
        return
    folder = storage.DB_PATH.parent
    for name, value in conn.execute("SELECT key, value FROM config").fetchall():
        if str(value).startswith(security.ENC_PREFIX):
            conn.execute("UPDATE config SET value = ? WHERE key = ?", (security.seal_value(security.decrypt_value(value, folder), key), name))
    if _has_table(conn, "imports"):
        for row, raw in conn.execute("SELECT id, params FROM imports").fetchall():
            params = json.loads(raw or "{}")
            if params.get("secret"):
                params["secret"] = security.seal_value(security.decrypt_value(params["secret"], folder), key)
                conn.execute("UPDATE imports SET params = ? WHERE id = ?", (json.dumps(params), row))


def restore(upload: Any, password: str = "", skip_logins: bool = False) -> list[str]:
    storage.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="restore-", dir=storage.DB_PATH.parent))
    try:
        stage = folder / "restore.db"
        upload.save(stage)
        os.chmod(stage, 0o600)
        lost = _prepare(stage, password, skip_logins)
        importer.stop()
        transfer.stop()
        importer.wait(60)
        transfer.wait(60)
        if importer.working() or transfer.working():
            raise BackupError("An import or transfer is still finishing. Wait a moment and try again.")
        _swap(stage)
        transfer.pause_all()
        shutil.rmtree(storage.files_folder() / "imports", ignore_errors=True)
        _fresh_tokens()
        return lost
    finally:
        shutil.rmtree(folder, ignore_errors=True)


ACCOUNT_TABLES = ("users", "invites", "email_links")
ACCOUNT_KEYS = ("plex_people", "jellyfin_people")


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _leave_others_out(conn: sqlite3.Connection) -> None:
    conn.executemany("DELETE FROM config WHERE key = ?", [(key,) for key in ACCOUNT_KEYS])
    for table in ("invites", "email_links"):
        if _has_table(conn, table):
            conn.execute(f"DELETE FROM {table}")
    if not people.is_main():
        conn.execute("DELETE FROM users")
    elif "space" in {r[1] for r in conn.execute("PRAGMA table_info(users)")}:
        conn.execute("DELETE FROM users WHERE space != ''")


def _keep_accounts(conn: sqlite3.Connection) -> None:
    conn.executemany("DELETE FROM config WHERE key = ?", [(key,) for key in ACCOUNT_KEYS])
    if not people.is_main():
        for table in ACCOUNT_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        return
    if storage.user_count() < 2:
        return
    for table in ACCOUNT_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    with storage.connect_main() as here:
        for table in ACCOUNT_TABLES:
            conn.execute(here.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()[0])
            rows = [tuple(r) for r in here.execute(f"SELECT * FROM {table}")]
            if rows:
                conn.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * len(rows[0]))})", rows)
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_space ON users(space)")
        kept = [(r["key"], r["value"]) for r in here.execute("SELECT key, value FROM config WHERE key IN (?, ?)", ACCOUNT_KEYS)]
    conn.executemany("INSERT INTO config (key, value) VALUES (?, ?)", kept)


def _fresh_tokens() -> None:
    me = people.current()
    for key in storage.TOKEN_KEYS:
        mine = storage.get_config(key)
        if not mine:
            continue
        for space in storage.spaces():
            if space == me:
                continue
            with people.acting_as(space):
                taken = storage.get_config(key) == mine
            if taken:
                storage.set_config(key, secrets.token_hex(20))
                break


def _swap(stage: Path) -> None:
    saved = storage.save_copy("before-restore", keep=3)
    try:
        storage.replace_database(stage)
        storage.db_init()
    except Exception as exc:
        log.error("Restore failed, putting the previous database back: %s", exc)
        storage.replace_database(saved)
        storage.db_init()
        raise BackupError("That backup couldn't be loaded. Your current data is unchanged.") from exc
    log.info("Backup restored. The previous database was saved to %s", saved)


def _prepare(stage: Path, password: str, skip_logins: bool) -> list[str]:
    conn = sqlite3.connect(str(stage))
    conn.row_factory = sqlite3.Row
    try:
        try:
            healthy = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        except sqlite3.DatabaseError:
            raise BackupError("That file is damaged or isn't a Nowheard backup. Nothing was changed.") from None
        if not healthy:
            raise BackupError("That backup is damaged. Nothing was changed.")
        if not {"config", "queue"} <= tables:
            raise BackupError("That file isn't a Nowheard backup. Nothing was changed.")
        if int(conn.execute("PRAGMA user_version").fetchone()[0]) > songkeys.KEY_VERSION:
            raise BackupError("That backup is from a newer version of Nowheard. Update this server first. Nothing was changed.")
        conn.execute("PRAGMA journal_mode=DELETE")
        lost = _move_secrets(conn, password, skip_logins)
        _keep_accounts(conn)
        if "imports" in tables:
            _settle_imports(conn)
        conn.commit()
        conn.execute("PRAGMA page_size = 4096")
        conn.execute("VACUUM")
        return lost
    finally:
        conn.close()


def _move_secrets(conn: sqlite3.Connection, password: str, skip_logins: bool) -> list[str]:
    here = storage.DB_PATH.parent
    keys = [security.get_master_key(here)]
    saved = conn.execute("SELECT value FROM config WHERE key = ?", (HERE_ROW,)).fetchone()
    conn.execute("DELETE FROM config WHERE key = ?", (HERE_ROW,))
    owner, _, known = (security.open_value(saved["value"], keys[0]) or "" if saved else "").partition(":")
    if known and owner == people.current() and not skip_logins:
        keys.append(bytes.fromhex(known))
    wrapped = conn.execute("SELECT value FROM config WHERE key = ?", (KEY_ROW,)).fetchone()
    if wrapped and password and not skip_logins:
        other = security.unwrap_key(wrapped["value"], password)
        if other is None:
            raise PasswordNeeded("That backup password isn't right. Nothing was changed.")
        keys.append(other)

    def reopen(value: str) -> Optional[str]:
        return next((plain for key in keys if (plain := security.open_value(value, key)) is not None), None)

    lost = []
    for row in conn.execute("SELECT key, value FROM config").fetchall():
        if not str(row["value"]).startswith(security.ENC_PREFIX):
            continue
        plain = reopen(row["value"])
        if plain is None:
            lost.append(row["key"])
            conn.execute("DELETE FROM config WHERE key = ?", (row["key"],))
        else:
            conn.execute("UPDATE config SET value = ? WHERE key = ?", (security.encrypt_value(plain, here), row["key"]))
    if lost and wrapped and not skip_logins:
        raise PasswordNeeded("This backup has saved logins. Enter its backup password to bring them over.")
    conn.execute("DELETE FROM config WHERE key = ?", (KEY_ROW,))
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'imports'").fetchone():
        for row in conn.execute("SELECT id, params FROM imports").fetchall():
            params = json.loads(row["params"] or "{}")
            if not params.get("secret"):
                continue
            plain = reopen(params.pop("secret"))
            if plain:
                params["secret"] = security.encrypt_value(plain, here)
            conn.execute("UPDATE imports SET params = ? WHERE id = ?", (json.dumps(params), row["id"]))
    return [name for prefix, name in SERVICES if any(k.startswith(prefix) for k in lost)]


def _settle_imports(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM imports WHERE kind = 'file' AND added = 0 AND status NOT IN ('done', 'undone')")
    conn.execute(
        "UPDATE imports SET status = 'error', error = ? WHERE kind = 'file' AND status NOT IN ('done', 'undone')",
        ("The file for this import isn't part of the backup. Choose it again to finish. Plays you already have are skipped.",),
    )
    conn.execute("UPDATE imports SET status = 'paused' WHERE status IN ('running', 'scanning')")
