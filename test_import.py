import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import app
import importer
import importfiles
import people
import sources
import storage

key = sources.normalize_scrobble_key


class StorageCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        db = patch.object(storage, "DB_PATH", self.folder / "test.db")
        db.start()
        self.addCleanup(db.stop)
        storage.db_init()


class SongKeyTests(unittest.TestCase):
    def test_every_alphabet_gets_its_own_key(self):
        songs = [
            ("宇多田ヒカル", "初恋"), ("米津玄師", "感電"), ("아이유", "밤편지"), ("뉴진스", "디토"),
            ("Кино", "Группа крови"), ("Земфира", "Искала"), ("فيروز", "نسم علينا الهوى"),
            ("लता मंगेशकर", "लग जा गले"), ("लता मंगेशकर", "लोग जो गली"), ("!!!", "???"), ("†††", "…"), ("Sigur Rós", "🌋"),
        ]
        keys = {key(a, t) for a, t in songs}
        self.assertEqual(len(keys), len(songs))
        self.assertNotIn("::", {k.strip() for k in keys if k.startswith("::") or k.endswith("::")})

    def test_marks_that_change_the_word_are_kept(self):
        self.assertNotEqual(key("A", "ハハ"), key("A", "ババ"))
        self.assertNotEqual(key("A", "мои"), key("A", "мой"))

    def test_same_song_written_differently_matches(self):
        for a, b in [
            (("Beyoncé", "Déjà Vu"), ("Beyonce", "Deja Vu")),
            (("The Beatles", "Come Together - Remastered 2009"), ("The Beatles", "Come Together (2009 Remaster)")),
            (("The Beatles", "Come Together - 2009 Remaster"), ("the beatles", "Come Together")),
            (("SZA", "Kiss Me More (feat. SZA)"), ("SZA", "Kiss Me More")),
            (("Queen", "Don’t Stop Me Now"), ("Queen", "Don't Stop Me Now")),
            (("Simon & Garfunkel", "America"), ("Simon and Garfunkel", "America")),
            (("YOASOBI", "アイドル"), ("ＹＯＡＳＯＢＩ", "ｱｲﾄﾞﾙ")),
        ]:
            self.assertEqual(key(*a), key(*b), (a, b))

    def test_real_versions_stay_separate(self):
        base = key("Taylor Swift", "Red")
        for title in ("Red (Taylor's Version)", "Red (Live)", "Red - Live", "Red (Acoustic Version)", "Red (Radio Edit)"):
            self.assertNotEqual(key("Taylor Swift", title), base, title)
        self.assertEqual(key("A", "Song (Live)"), key("A", "Song - Live"))
        self.assertNotEqual(key("A", "Hand (Left Side)"), key("A", "Hand"))

    def test_symbol_keys_are_safe_in_markup(self):
        self.assertRegex(key("'\"", "\\');"), r"^[~0-9a-f\-]+::[~0-9a-f\-]+$")


class SongKeyUpgradeTests(StorageCase):
    def _old_database(self):
        with storage.connect_db() as conn:
            for artist, track, old in [("宇多田ヒカル", "初恋", "::"), ("米津玄師", "感電", "::"), ("Queen", "Don't Stop", "queen::don t stop")]:
                conn.execute(
                    "INSERT INTO plays (source, track, artist, norm_key, played_at, created_at) VALUES ('plex', ?, ?, ?, 1700000000, '')",
                    (track, artist, old),
                )
                conn.execute(
                    "INSERT INTO scrobble_log (norm_key, track, artist, status, scrobbled_at, created_at) VALUES (?, ?, ?, 'scrobbled', 1, '')",
                    (old, track, artist),
                )
            for nkey, track, spotify, apple in [("queen::don t stop", "Don't Stop", "sp1", ""), ("queen::dont stop", "Don’t Stop", "", "am1")]:
                conn.execute(
                    "INSERT INTO library_tracks (norm_key, track, artist, spotify_id, apple_id, in_spotify, in_apple, updated_at) VALUES (?, ?, 'Queen', ?, ?, ?, ?, '')",
                    (nkey, track, spotify, apple, int(bool(spotify)), int(bool(apple))),
                )
            conn.execute("PRAGMA user_version = 0")

    def _backups(self):
        return list((self.folder / "backups").glob("*.db"))

    def test_existing_history_is_updated_after_a_backup(self):
        self._old_database()
        storage.db_init()
        with storage.connect_db() as conn:
            for table in ("plays", "scrobble_log"):
                for r in conn.execute(f"SELECT * FROM {table}"):
                    self.assertEqual(r["norm_key"], key(r["artist"], r["track"]))
            lib = conn.execute("SELECT * FROM library_tracks").fetchall()
        self.assertEqual([(r["spotify_id"], r["apple_id"], r["in_spotify"], r["in_apple"]) for r in lib], [("sp1", "am1", 1, 1)])
        self.assertEqual(len(self._backups()), 1)
        saved = sqlite3.connect(self._backups()[0])
        self.assertEqual(saved.execute("SELECT COUNT(*) FROM plays WHERE norm_key = '::'").fetchone()[0], 2)
        saved.close()
        storage.db_init()
        self.assertEqual(len(self._backups()), 1)

    def test_nothing_changes_when_the_backup_fails(self):
        self._old_database()
        with patch.object(storage, "save_copy", side_effect=OSError("disk full")), self.assertLogs("nowheard.storage", "ERROR"):
            storage.db_init()
        with storage.connect_db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM plays WHERE norm_key = '::'").fetchone()[0], 2)
        storage.db_init()
        with storage.connect_db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM plays WHERE norm_key = '::'").fetchone()[0], 0)

    def test_new_install_makes_no_backup(self):
        self.assertEqual(self._backups(), [])


T0 = 1_600_000_000


def zipped(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def spotify_row(track, ms=200_000, ended="2021-05-01T10:00:00Z", artist="SZA"):
    return {"ts": ended, "ms_played": ms, "master_metadata_track_name": track, "master_metadata_album_artist_name": artist,
            "master_metadata_album_album_name": "SOS", "skipped": False}


class FileReadingTests(unittest.TestCase):
    def read(self, data, **kw):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "f"
            path.write_bytes(data if isinstance(data, bytes) else data.encode())
            return list(importfiles.read_items([path], **kw))

    def rows(self, data, **kw):
        return [i.row for i in self.read(data, **kw) if i.row]

    def test_lastfm_csv_without_header(self):
        items = self.read('Frank Ocean,Blonde,Nights,14 Dec 2018 10:12\n"Tyler, The Creator",Flower Boy,"See You Again",14 Dec 2018 10:20\nA,B,C,\n')
        self.assertEqual([i.result for i in items], ["play", "play", "bad"])
        self.assertEqual(items[0].row["played_at"], 1544782320)
        self.assertEqual(items[1].row["artist"], "Tyler, The Creator")
        self.assertTrue(items[0].local_time)

    def test_time_zone_choice(self):
        text = "Frank Ocean,Blonde,Nights,14 Dec 2018 10:12\n"
        utc = self.rows(text)[0]["played_at"]
        self.assertEqual(self.rows(text, zone_name="America/New_York")[0]["played_at"], utc + 5 * 3600)
        with self.assertRaises(importfiles.ImportFileError):
            self.read(text, zone_name="../etc/passwd")

    def test_lastfm_csv_with_headers(self):
        row = self.rows("uts,utc_time,artist,artist_mbid,album,album_mbid,track,track_mbid\n1600000000,x,Queen,,Jazz,,Don't Stop,\n")[0]
        self.assertEqual((row["track"], row["artist"], row["album"], row["played_at"], row["source"]), ("Don't Stop", "Queen", "Jazz", T0, "import:lastfm"))
        row = self.rows('Artist;Album;AlbumId;Track;Date#demo\n"Queen";"Jazz";"";"Bicycle; Race";"1600000000000"\n')[0]
        self.assertEqual((row["track"], row["played_at"]), ("Bicycle; Race", T0))

    def test_lastfm_json(self):
        song = {"name": "Nights", "artist": {"#text": "Frank Ocean"}, "album": {"#text": "Blonde"}, "date": {"uts": str(T0)}}
        playing = {"name": "Ivy", "artist": {"#text": "Frank Ocean"}, "@attr": {"nowplaying": "true"}}
        for shape in ([song, playing], [[song], [playing]], {"recenttracks": {"track": [playing, song], "@attr": {"total": "1"}}}, [{"recenttracks": {"track": [song]}}]):
            for indent in (None, 2):
                rows = self.rows(json.dumps(shape, indent=indent))
                self.assertEqual([(r["track"], r["played_at"]) for r in rows], [("Nights", T0)], shape)
        rows = self.rows(json.dumps({"username": "demo", "scrobbles": [{"track": "Nights", "artist": "Frank Ocean", "album": "Blonde", "date": T0 * 1000}]}))
        self.assertEqual(rows[0]["played_at"], T0)

    def test_listenbrainz_zip(self):
        listen = {"listened_at": T0, "track_metadata": {"track_name": "初恋", "artist_name": "宇多田ヒカル", "additional_info": {"duration_ms": 260500.0}}}
        data = zipped({"user.json": '{"username": "demo"}', "feedback.jsonl": '{"recording_mbid": "x", "score": 1}\n' * 60,
                       "listens/2020/9.jsonl": json.dumps(listen) + "\nnot json\n"})
        items = self.read(data)
        self.assertEqual([i.result for i in items], ["play", "bad"])
        self.assertEqual((items[0].row["track"], items[0].row["duration"]), ("初恋", 260))

    def test_spotify_zip(self):
        podcast = {**spotify_row(None), "episode_name": "Talk"}
        data = zipped({"My Data/Streaming_History_Audio_2021_0.json": json.dumps([spotify_row("Snooze"), spotify_row("Skip", 4000), podcast]),
                       "My Data/Userdata.json": '{"email": "x"}', "My Data/ReadMeFirst.pdf": "x"})
        items = self.read(data)
        self.assertEqual([i.result for i in items], ["play", "short", "other"])
        self.assertEqual(items[0].row["played_at"], 1619863200 - 200)
        old = self.rows(json.dumps([{"endTime": "2021-05-01 10:00", "artistName": "SZA", "trackName": "Snooze", "msPlayed": 200000}]))
        self.assertEqual(old[0]["played_at"], 1619863200 - 200)

    def test_unknown_csv_asks_for_columns(self):
        text = "When it was,Who,What\n2021-05-01 10:00,SZA,Snooze\n"
        with self.assertRaises(importfiles.NeedsColumns) as ctx:
            self.read(text)
        self.assertEqual(ctx.exception.rows[1], ["2021-05-01 10:00", "SZA", "Snooze"])
        rows = self.rows(text, columns={"time": 0, "artist": 1, "track": 2}, header=True)
        self.assertEqual([r["track"] for r in rows], ["Snooze"])

    def test_damaged_and_unsafe_files(self):
        for bad in ('[{"ts": "2021-05-01T10:00:00Z", "ms_pl', zipped({"a.json": "[" + json.dumps(spotify_row("x")) + "]"})[:-30] + b"x" * 30):
            with self.assertRaises(importfiles.ImportFileError):
                if not self.read(bad):
                    raise importfiles.ImportFileError
        with patch.object(importfiles, "MAX_UNPACKED", 100), self.assertRaises(importfiles.ImportFileError):
            self.read(zipped({"bomb.json": "[" + " " * 5000 + "]"}))
        self.assertEqual(self.read(zipped({"../../evil.json": json.dumps([spotify_row("Snooze")])}))[0].result, "play")
        self.assertEqual(self.read(b""), [])
        self.assertEqual(self.read(bytes(range(256)) * 4), [])

    def test_impossible_dates_are_not_imported(self):
        for date in ("0", "-5", "1e999", "99999999999", "nan", "soon"):
            self.assertEqual(self.rows(f"track,artist,timestamp\nNights,Frank Ocean,{date}\n"), [], date)

    def test_large_lists_are_read_in_pieces(self):
        text = json.dumps([spotify_row(f"Song {i} 初恋") for i in range(3000)])
        self.assertEqual(len(self.rows(text)), 3000)
        self.assertEqual(len(self.rows(text.encode("utf-16"))), 3000)


class FakeResponse:
    def __init__(self, body, status=200):
        self.status_code = status
        self.body = body

    def json(self):
        return self.body


class FakeLastFm:
    def __init__(self, count, per_page=200, fail_on=0):
        self.songs = [{"name": f"Song {i}", "artist": {"#text": "Queen"}, "album": {"#text": ""}, "date": {"uts": str(T0 - i * 200)}} for i in range(count)]
        self.per_page, self.fail_on, self.pages = per_page, fail_on, []
        self.failures = importer.RETRIES

    def get(self, url, params, headers, timeout):
        page = params["page"]
        self.pages.append(page)
        if page == self.fail_on and self.failures:
            self.failures -= 1
            raise importer.requests.ConnectionError("lost")
        n = self.per_page
        now = {"name": "Now", "artist": {"#text": "Queen"}, "@attr": {"nowplaying": "true"}}
        part = [now] + self.songs[(page - 1) * n: page * n]
        return FakeResponse({"recenttracks": {"track": part, "@attr": {"total": str(len(self.songs)), "totalPages": str(-(-len(self.songs) // n))}}})


class FakeListenBrainz:
    def __init__(self, times, size):
        self.listens = [{"listened_at": t, "track_metadata": {"track_name": f"Song {i}", "artist_name": "Queen"}} for i, t in enumerate(sorted(times, reverse=True))]
        self.size = size

    def get(self, url, params, headers, timeout):
        if url.endswith("listen-count"):
            return FakeResponse({"payload": {"count": len(self.listens)}})
        hit = [x for x in self.listens if x["listened_at"] < params["max_ts"]][: self.size]
        return FakeResponse({"payload": {"listens": hit}})


class ImportFlowTests(StorageCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(importer.wait)
        self.client = app.app.test_client()
        user = storage.create_user("owner", "longpassword1", role="admin")
        self.login(self.client, user["id"])
        self.h = {"X-CSRF-Token": "tok"}

    def login(self, client, user_id):
        with client.session_transaction() as sess:
            sess.update(user_id=user_id, session_version=1, csrf_token="tok")

    def upload(self, *files, client=None):
        res = (client or self.client).post("/api/import/upload", data={"files": [(io.BytesIO(d if isinstance(d, bytes) else d.encode()), n) for n, d in files]}, headers=self.h)
        importer.wait()
        return res

    def job(self, import_id):
        return next(j for j in self.client.get("/api/import").json["items"] if j["id"] == import_id)

    def act(self, import_id, what, body=None):
        res = self.client.post(f"/api/import/{import_id}/{what}", json=body or {}, headers=self.h)
        importer.wait()
        return res.json

    def csv(self, count, start=0):
        return "track,artist,timestamp\n" + "".join(f"Song {i},Queen,{T0 + i * 200}\n" for i in range(start, start + count))

    def test_preview_import_and_undo(self):
        storage.record_play("plex", "Song 3", "Queen", "", "", key("Queen", "Song 3"), T0 + 620, 200)
        iid = self.upload(("history.csv", self.csv(1200) + "broken,,\n")).json["id"]
        job = self.job(iid)
        self.assertEqual((job["status"], job["label"], job["summary"]["plays"], job["summary"]["duplicates"], job["summary"]["bad"]), ("ready", "history.csv", 1200, 1, 1))
        self.assertEqual((job["summary"]["first"], job["summary"]["last"]), (T0, T0 + 1199 * 200))
        self.assertEqual(storage.plays_count(), 1)
        self.assertTrue(self.act(iid, "start")["ok"])
        job = self.job(iid)
        self.assertEqual((job["status"], job["added"], job["scanned"]), ("done", 1199, 1201))
        self.assertFalse(importer.files_dir(iid).exists())
        self.assertEqual(self.act(iid, "undo")["removed"], 1199)
        self.assertEqual([p["source"] for p in storage.list_plays()], ["plex"])
        self.assertFalse(self.act(iid, "undo")["ok"])

    def test_same_history_twice_adds_nothing(self):
        for expected in (300, 0):
            iid = self.upload(("a.csv", self.csv(300))).json["id"]
            self.act(iid, "start")
            self.assertEqual(self.job(iid)["added"], expected)

    def test_stop_and_resume_keeps_every_play(self):
        iid = self.upload(("a.csv", self.csv(2300))).json["id"]
        real = storage.import_plays

        def once(rows, **kw):
            out = real(rows, **kw)
            importer.stop()
            return out

        with patch.object(storage, "import_plays", side_effect=once):
            self.act(iid, "start")
        job = self.job(iid)
        self.assertEqual((job["status"], job["added"], job["can_resume"]), ("paused", 500, True))
        self.act(iid, "start")
        self.assertEqual((self.job(iid)["status"], self.job(iid)["added"], storage.plays_count()), ("done", 2300, 2300))

    def test_import_continues_after_a_restart(self):
        iid = self.upload(("a.csv", self.csv(1500))).json["id"]
        storage.update_import(iid, status="running")
        importer.continue_after_restart()
        importer.wait()
        self.assertEqual((self.job(iid)["status"], storage.plays_count()), ("done", 1500))

    def test_column_matching(self):
        iid = self.upload(("odd.csv", "When it was,Who,What\n2021-05-01 10:00,SZA,Snooze\n")).json["id"]
        self.assertEqual(self.job(iid)["status"], "columns")
        bad = self.client.post(f"/api/import/{iid}/columns", json={"columns": {"track": 1}}, headers=self.h)
        self.assertEqual(bad.status_code, 400)
        self.act(iid, "columns", {"columns": {"track": 2, "artist": 1, "time": 1}, "header": True})
        self.assertEqual((self.job(iid)["status"], bool(self.job(iid)["summary"]["rows"])), ("error", True))
        self.act(iid, "columns", {"columns": {"track": 2, "artist": 1, "time": 0}, "header": True, "zone": "UTC"})
        self.assertEqual(self.job(iid)["summary"]["sample"][0]["track"], "Snooze")
        self.act(iid, "start")
        self.assertEqual(storage.list_plays()[0]["played_at"], 1619863200)

    def test_unrelated_file_and_discard(self):
        iid = self.upload(("cats.json", '{"cats": [1, 2]}')).json["id"]
        job = self.job(iid)
        self.assertEqual((job["status"], "No listening history" in job["error"]), ("error", True))
        self.assertTrue(self.client.delete(f"/api/import/{iid}", headers=self.h).json["ok"])
        self.assertEqual(self.client.get("/api/import").json["items"], [])
        self.assertEqual(self.client.post("/api/import/upload", headers=self.h).status_code, 400)

    def test_each_person_imports_into_their_own_history(self):
        other = app.app.test_client()
        person = storage.create_user("guest", "longpassword1")
        self.login(other, person["id"])
        iid = self.upload(("a.csv", self.csv(2)), client=other).json["id"]
        with people.acting_as(person["space"]):
            importer.wait()
        self.assertTrue(other.post(f"/api/import/{iid}/start", json={}, headers=self.h).json["ok"])
        with people.acting_as(person["space"]):
            importer.wait()
            self.assertEqual(storage.plays_count(), 2)
        self.assertEqual((storage.plays_count(), storage.list_imports()), (0, []))
        self.assertEqual(app.app.test_client().get("/api/export").status_code, 401)

    def test_lastfm_account_resumes_and_never_resends(self):
        http = FakeLastFm(850, fail_on=3)
        with patch.object(importer.requests, "Session", return_value=http), patch.object(importer, "BACKOFF", 0), patch.object(app.pipeline, "scrobble") as sent:
            res = self.client.post("/api/import", json={"source": "lastfm", "username": "demo", "api_key": "secret-key", "preview": True}, headers=self.h)
            self.assertEqual(res.json["plays"], 850)
            http.pages.clear()
            iid = self.client.post("/api/import", json={"source": "lastfm", "username": "demo", "api_key": "secret-key"}, headers=self.h).json["id"]
            importer.wait()
            self.assertEqual((self.job(iid)["status"], self.job(iid)["added"]), ("error", 400))
            self.assertNotIn("secret-key", json.dumps(storage.get_import(iid)))
            self.act(iid, "start")
            sent.assert_not_called()
        self.assertEqual(http.pages, [1, 2] + [3] * (importer.RETRIES + 1) + [4, 5])
        self.assertEqual((self.job(iid)["status"], storage.plays_count()), ("done", 850))
        self.assertEqual(storage.get_import(iid)["params"], {})

    def test_lastfm_pro_error_points_to_files(self):
        http = FakeLastFm(1)
        http.get = lambda *a, **k: FakeResponse({"error": 33, "message": "Pro Required"}, 403)
        with patch.object(importer.requests, "Session", return_value=http):
            res = self.client.post("/api/import", json={"source": "lastfm", "username": "demo", "api_key": "k", "preview": True}, headers=self.h)
        self.assertIn("Choose a file", res.json["error"])

    def test_listenbrainz_keeps_plays_that_share_a_second(self):
        http = FakeListenBrainz([T0 - i // 2 for i in range(40)], size=7)
        with patch.object(importer.requests, "Session", return_value=http), patch.object(importer, "PAUSE", 0):
            iid = self.client.post("/api/import", json={"source": "listenbrainz", "username": "demo"}, headers=self.h).json["id"]
            importer.wait(60)
        job = self.job(iid)
        self.assertEqual((job["status"], job["added"], job["scanned"], job["total"]), ("done", 40, 40, 40))

    def test_broken_pages_are_retried_and_never_end_an_import_early(self):
        class Broken(FakeResponse):
            def json(self):
                raise ValueError("html")

        for kind, fake in (("listenbrainz", FakeListenBrainz([T0 - i * 300 for i in range(40)], size=7)), ("lastfm", FakeLastFm(450))):
            for lasting in (False, True):
                with self.subTest(kind=kind, lasting=lasting):
                    real, calls = type(fake).get, []

                    def get(url, params, headers, timeout):
                        calls.append(url)
                        if (len(calls) >= 3) if lasting else (len(calls) % 3 == 0):
                            return Broken({})
                        return real(fake, url, params, headers, timeout)

                    fake.get = get
                    with storage.connect_db() as conn:
                        conn.execute("DELETE FROM plays")
                    total = 40 if kind == "listenbrainz" else 450
                    with patch.object(importer.requests, "Session", return_value=fake), patch.object(importer, "PAUSE", 0), patch.object(importer, "BACKOFF", 0):
                        iid = self.client.post("/api/import", json={"source": kind, "username": "demo", "api_key": "k"}, headers=self.h).json["id"]
                        importer.wait(60)
                        job = self.job(iid)
                        if lasting:
                            self.assertEqual(job["status"], "error")
                            self.assertTrue(job["can_resume"])
                            fake.get = lambda *a, **k: real(fake, *a, **k)
                            self.act(iid, "start")
                            importer.wait(60)
                            job = self.job(iid)
                    self.assertEqual((job["status"], job["added"]), ("done", total))

    def test_listenbrainz_empty_page_before_the_oldest_listen_is_not_the_end(self):
        http = FakeListenBrainz([T0], size=7)
        http.get = lambda *a, **k: FakeResponse({"payload": {"count": 0, "listens": [], "oldest_listen_ts": T0}})
        with patch.object(importer.requests, "Session", return_value=http):
            iid = self.client.post("/api/import", json={"source": "listenbrainz", "username": "demo"}, headers=self.h).json["id"]
            importer.wait(60)
        self.assertEqual(self.job(iid)["status"], "error")

    def test_export_and_return_loses_nothing(self):
        songs = [("初恋", "宇多田ヒカル", 'Al"bum, one'), ("!!!", "???", ""), ("Red (Taylor's Version)", "Taylor Swift", "Red"), ("Red", "Taylor Swift", "Red"), ("=1+1", "ЛСП", "x\ny")]
        for i in range(1205):
            t, a, al = songs[i % 5]
            storage.record_play("endpoint:navidrome", t, a, al, "https://x.example/a.jpg" if i % 2 else "", key(a, t), T0 + i * 9, i % 400)
        fields = ("track", "artist", "album", "played_at", "duration", "source", "artwork", "norm_key")
        before = [tuple(p[f] for f in fields) for p in storage.list_plays(5000)]
        for fmt in ("json", "csv", "listenbrainz"):
            res = self.client.get(f"/api/export?format={fmt}")
            data = res.get_data()
            self.assertIn("attachment", res.headers["Content-Disposition"])
            if fmt == "json":
                self.assertEqual(len(json.loads(data)["plays"]), 1205)
            with storage.connect_db() as conn:
                conn.execute("DELETE FROM plays")
            iid = self.upload((f"out.{fmt}", data)).json["id"]
            self.act(iid, "start")
            after = [tuple(p[f] for f in fields) for p in storage.list_plays(5000)]
            cut = 5 if fmt == "listenbrainz" else 8
            self.assertEqual([r[:cut] for r in after], [r[:cut] for r in before], fmt)
            with storage.connect_db() as conn:
                conn.execute("DELETE FROM plays")
                conn.executemany(f"INSERT INTO plays ({', '.join(fields)}, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '')", list(reversed(before)))
        self.assertEqual(self.client.get("/api/export?format=xml").status_code, 400)


if __name__ == "__main__":
    unittest.main()
