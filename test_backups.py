import io
import sqlite3
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import app
import backups
import people
import security
import storage
from test_import import T0, StorageCase, key


class BackupTests(StorageCase):
    def setUp(self):
        super().setUp()
        security.reset_key_cache()
        self.addCleanup(security.reset_key_cache)
        self.client = app.app.test_client()
        user = storage.create_user("owner", "longpassword1", role="admin")
        with self.client.session_transaction() as sess:
            sess.update(user_id=user["id"], session_version=1, csrf_token="tok")
        self.h = {"X-CSRF-Token": "tok"}

    def play(self, i):
        storage.record_play("endpoint:navidrome", f"Song {i}", "Queen", "", "", key("Queen", f"Song {i}"), T0 + i * 300, 200)

    def restore(self, raw, **form):
        res = self.client.post("/api/restore", data={"file": (io.BytesIO(raw), "b.db"), **form}, headers=self.h)
        return res.json

    def healthy(self):
        conn = sqlite3.connect(storage.DB_PATH)
        try:
            return conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            conn.close()

    def new_server(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        move = patch.object(storage, "DB_PATH", Path(folder.name) / "new.db")
        move.start()
        self.addCleanup(move.stop)
        security.reset_key_cache()
        storage.db_init()

    def test_restoring_while_plays_are_saved_never_breaks_the_database(self):
        for i in range(50):
            self.play(i)
        raw = backups.create()
        for i in range(1000, 2500):
            self.play(i)
        stop, errors, count = threading.Event(), [], [0]

        def work(write):
            while not stop.is_set():
                try:
                    if write:
                        count[0] += 1
                        self.play(90000 + count[0])
                    else:
                        storage.search_plays("Song", 20)
                except Exception as exc:
                    errors.append(repr(exc))
                time.sleep(0.001)

        threads = [people.thread(work, "plays", (w,)) for w in (True, False, False)]
        for t in threads:
            t.start()
        time.sleep(0.1)
        results = [self.client.post("/api/restore", data={"file": (io.BytesIO(raw), "b.db")}, headers=self.h).json for _ in range(5)]
        time.sleep(0.1)
        stop.set()
        for t in threads:
            t.join()
        self.assertEqual([r["ok"] for r in results], [True] * 5, results)
        self.assertEqual(errors, [])
        self.assertEqual(self.healthy(), "ok")
        self.assertLess(storage.plays_count(), 1500)
        self.assertGreaterEqual(storage.plays_count(), 50)
        self.assertEqual(len(list((self.folder / "backups").glob("before-restore-*.db"))), 3)

    def test_previous_data_can_be_brought_back(self):
        self.play(1)
        raw = backups.create()
        self.play(2)
        self.assertTrue(self.restore(raw)["ok"])
        self.assertEqual(storage.plays_count(), 1)
        saved = next((self.folder / "backups").glob("before-restore-*.db"))
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.restore(saved.read_bytes())["ok"])
        self.assertEqual(storage.plays_count(), 2)

    def test_bad_files_change_nothing(self):
        for i in range(400):
            self.play(i)
        good = backups.create()
        torn = bytearray(good)
        torn[8192:60000] = b"\x55" * (60000 - 8192)
        other = sqlite3.connect(":memory:")
        other.execute("CREATE TABLE cats (name TEXT)")
        newer = self.folder / "newer.db"
        newer.write_bytes(good)
        conn = sqlite3.connect(newer)
        conn.execute("PRAGMA user_version = 999")
        conn.close()
        for raw in (b"hello", b"", bytes(torn), good[: len(good) // 2], other.serialize(), newer.read_bytes()):
            res = self.restore(raw)
            self.assertFalse(res["ok"])
            self.assertIn("Nothing was changed", res["error"])
        self.assertEqual((storage.plays_count(), self.healthy()), (400, "ok"))
        self.assertEqual(list(self.folder.glob("restore-*")), [])

    def test_failure_partway_puts_the_old_data_back(self):
        self.play(1)
        raw = backups.create()
        self.play(2)
        real, calls = storage.db_init, []

        def broken():
            calls.append(1)
            if len(calls) == 1:
                raise sqlite3.OperationalError("disk full")
            real()

        with patch.object(storage, "db_init", broken):
            res = self.restore(raw)
        self.assertIn("unchanged", res["error"])
        self.assertEqual(storage.plays_count(), 2)

    def test_logins_move_to_a_new_server_only_with_the_password(self):
        storage.set_config("listenbrainz_token", "secret-token")
        storage.set_config("plex_token", "plex-secret")
        badge = storage.get_config("badge_token")
        self.play(1)
        plain, locked = backups.create(), backups.create("correct horse")
        for raw in (plain, locked):
            self.assertNotIn(b"secret-token", raw)
        self.assertNotIn(security.get_master_key(storage.DB_PATH.parent), locked)
        self.assertEqual(self.client.post("/api/backup", json={"password": "short"}, headers=self.h).status_code, 400)

        self.new_server()
        self.assertEqual(backups.restore(_File(plain)), ["ListenBrainz", "Plex", "Webhook and app links", "Live badge link"])
        self.assertEqual((storage.plays_count(), storage.get_config("plex_token")), (1, ""))
        self.assertTrue(storage.get_config("badge_token"))

        for password in ("", "wrong password"):
            with self.assertRaises(backups.PasswordNeeded):
                backups.restore(_File(locked), password)
        self.assertEqual(backups.restore(_File(locked), "correct horse"), [])
        self.assertEqual(storage.get_config("listenbrainz_token"), "secret-token")
        self.assertEqual(storage.get_config("badge_token"), badge)
        self.assertEqual(storage.get_config(backups.KEY_ROW), "")
        self.assertIn("Plex", backups.restore(_File(locked), "", skip_logins=True))

    def test_locked_backup_needs_no_password_on_its_own_server(self):
        storage.set_config("plex_token", "plex-secret")
        raw = backups.create("correct horse")
        storage.set_config("plex_token", "changed")
        self.assertEqual(self.restore(raw), {"ok": True, "reconnect": []})
        self.assertEqual(storage.get_config("plex_token"), "plex-secret")

    def test_unfinished_imports_settle(self):
        done = storage.create_import("file", "half.csv", "running", {})
        storage.update_import(done, added=5)
        storage.create_import("file", "waiting.csv", "ready", {})
        online = storage.create_import("lastfm", "demo", "running", {"secret": security.encrypt_value("k", storage.DB_PATH.parent)})
        raw = backups.create("correct horse")
        self.new_server()
        backups.restore(_File(raw), "correct horse")
        jobs = {j["id"]: j for j in storage.list_imports()}
        self.assertEqual({i: j["status"] for i, j in jobs.items()}, {done: "error", online: "paused"})
        self.assertEqual(security.decrypt_value(jobs[online]["params"]["secret"], storage.DB_PATH.parent), "k")


class _File:
    def __init__(self, raw):
        self.raw = raw

    def save(self, path):
        Path(path).write_bytes(self.raw)


class EveryPlayCountsTests(StorageCase):
    def test_insights_and_badge_work_without_spotify(self):
        now = int(time.time())
        for i, (track, source) in enumerate((("Old", "import:lastfm"), ("New", "import:spotify"), ("Now", "endpoint:navidrome"))):
            storage.record_play(source, track, "Queen", "", "", key("Queen", track), now - (2 - i) * 86400, 200)
        client = app.app.test_client()
        user = storage.create_user("owner", "longpassword1", role="admin")
        with client.session_transaction() as sess:
            sess.update(user_id=user["id"], session_version=1, csrf_token="tok")
        with patch.object(app, "_attach_artist_images"):
            data = client.get("/api/insights?days=0").json
        self.assertEqual((data["plays"], data["streak_days"], data["match_rate"]), (3, 3, None))
        self.assertEqual(data["top_artists"], [{"artist": "Queen", "plays": 3}])
        with patch.object(app, "_fetch_badge_art_data_uri", return_value=""):
            svg = client.get(f"/badge.svg?token={storage.get_config('badge_token')}").get_data(as_text=True)
        self.assertIn("Now", svg)
        self.assertIn("Navidrome", svg)
        self.assertNotIn("AirScrobble", svg)

    def test_failed_scrobbles_retry_when_only_webhooks_are_used(self):
        class Stop(Exception):
            pass

        with patch.object(app, "_active_pollers", return_value=[]), patch.object(app.pipeline, "process_due_dlq", return_value=0) as retry, \
                patch.object(app._poll_wakeup, "wait", side_effect=[None, None, Stop]):
            with self.assertRaises(Stop):
                app.source_poller_loop()
            app._schedule.finish()
        retry.assert_called_once()


if __name__ == "__main__":
    unittest.main()
