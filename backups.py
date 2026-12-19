from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Optional

import importer
import transfer
import security
import songkeys
import storage

log = logging.getLogger("nowheard.backups")

KEY_ROW = "backup_key"
MIN_PASSWORD = 8
SERVICES = (
    ("apple_", "Apple Music"),
    ("spotify_", "Spotify"),
    ("lastfm_", "Last.fm"),
    ("listenbrainz_", "ListenBrainz"),
    ("plex_", "Plex"),
    ("jellyfin_", "Jellyfin"),
    ("subsonic_", "Navidrome"),
    ("maloja_", "Maloja"),
    ("notify_", "Alerts"),
    ("webhook_", "Webhook and app links"),
    ("badge_", "Live badge link"),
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
            conn.execute("DELETE FROM config WHERE key = ?", (KEY_ROW,))
            if password:
                wrapped = security.wrap_key(security.get_master_key(storage.DB_PATH.parent), password)
                conn.execute("INSERT INTO config (key, value) VALUES (?, ?)", (KEY_ROW, wrapped))
            conn.commit()
        finally:
            conn.close()
        return target.read_bytes()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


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
        shutil.rmtree(storage.DB_PATH.parent / "imports", ignore_errors=True)
        return lost
    finally:
        shutil.rmtree(folder, ignore_errors=True)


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
