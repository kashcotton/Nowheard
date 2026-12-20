import csv
import io
import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import app
import services
import storage
import transfer
import transferfiles
from test_import import StorageCase


def tune(i, **extra):
    return services.candidate(f"d{i}", f"Tune {i}", f"Artist {i}", "Album", "https://x.test/a.jpg", 200, f"USAAA00{i:05d}", "https://x.test/t") | extra


class Origin(services.Service):
    key, name, reads, writes, likes = "origin", "Origin", True, True, "Likes"
    count = 12

    def connected(self):
        return True

    def lists(self):
        return [{"id": "p1", "kind": "playlist", "name": "Mix", "count": self.count, "cover": ""}]

    def read(self, ref):
        rows = [transferfiles.song(f"Tune {i}", f"Artist {i}", "Album", f"USAAA00{i:05d}" if i % 2 else "", 200) for i in range(self.count)]
        return {"name": "Mix", "description": "", "cover": "", "songs": rows, "notice": ""}


class Target(Origin):
    key, name, batch = "target", "Target", 5

    def __init__(self):
        self.lists_made, self.liked, self.slow, self.fail_after, self.gate = {}, [], 0, None, None

    def by_code(self, codes):
        return {c: tune(int(c[-5:])) for c in codes}

    def search(self, want):
        if self.gate:
            self.gate.wait(5)
        if self.slow:
            self.slow -= 1
            raise services.SlowDown("Target", 1)
        i = int(want["title"].split()[1])
        if i == 2:
            return []
        if i == 4:
            return [tune(4, title="Tune 4 (Live)"), tune(40, title="Another Song", artist="Someone")]
        return [tune(i)]

    def find(self, text):
        return [tune(99)]

    def create(self, name, description):
        ref = f"pl{len(self.lists_made) + 1}"
        self.lists_made[ref] = []
        return ref, "https://x.test/pl"

    def existing(self, ref):
        return set(self.lists_made[ref])

    def add(self, ref, ids):
        self.lists_made[ref].extend(ids)
        if self.fail_after is not None:
            self.fail_after -= 1
            if self.fail_after < 0:
                self.fail_after = None
                raise services.ServiceProblem("Dropped after adding")

    def like(self, ids):
        self.liked.extend(ids)


class TransferCase(StorageCase):
    def setUp(self):
        super().setUp()
        self.target = Target()
        before = dict(transfer.available())
        mine = {"origin": Origin(), "target": self.target, "file": services.File()}
        transfer._services.clear()
        transfer._services.update(mine)
        self.addCleanup(transfer._services.update, before)
        self.addCleanup(transfer._services.clear)
        self.addCleanup(transfer.wait)

    def begin(self, kind="playlist", dest="target", **extra):
        job = transfer.create("origin", dest, [{"id": "p1", "kind": kind, "name": "Mix"}], **extra)
        transfer.wait()
        return job


class TransferTests(TransferCase):
    def test_review_then_add_in_order(self):
        job = self.begin()
        info = transfer.public(job)
        self.assertEqual(info["status"], "review")
        self.assertEqual((info["counts"]["ready"], info["counts"]["check"] + info["counts"]["missing"]), (10, 2))
        self.assertEqual(self.target.lists_made, {})
        transfer.start_adding(job)
        transfer.wait()
        self.assertEqual(self.target.lists_made["pl1"], [f"d{i}" for i in range(12) if i not in (2, 4)])
        self.assertEqual(transfer.public(job)["status"], "done")

    def test_pick_search_skip_and_add_later(self):
        job = self.begin()
        left = transfer.songs(job, "check")["items"] + transfer.songs(job, "missing")["items"]
        by_title = {s["title"]: s for s in left}
        self.assertEqual(by_title["Tune 2"]["choices"], [])
        self.assertEqual(by_title["Tune 4"]["choices"][0]["title"], "Tune 4 (Live)")
        transfer.decide(job, by_title["Tune 4"]["id"], "skip")
        transfer.start_adding(job)
        transfer.wait()
        found = transfer.search(job, "anything")
        counts = transfer.decide(job, by_title["Tune 2"]["id"], "pick", found[0])
        self.assertEqual((counts["ready"], counts["skipped"]), (1, 1))
        transfer.start_adding(job)
        transfer.wait()
        self.assertEqual(len(self.target.lists_made), 1)
        self.assertEqual(self.target.lists_made["pl1"][-1], "d99")
        left_out = list(csv.DictReader(io.StringIO("".join(transfer.export(job, True)))))
        self.assertEqual([(r["Track name"], r["Result"]) for r in left_out], [("Tune 4", "Skipped")])

    def test_use_all_suggestions_and_skip_rest(self):
        job = self.begin()
        before = transfer.public(job)["counts"]
        counts = transfer.decide_all(job, "suggested")
        self.assertEqual((counts["check"], counts["ready"]), (0, before["ready"] + before["check"]))
        self.assertEqual(transfer.decide_all(job, "skip", "check")["missing"], before["missing"])
        self.assertEqual(transfer.decide_all(job, "skip", "missing")["missing"], 0)

    def test_continue_after_a_drop_adds_nothing_twice(self):
        job = self.begin()
        self.target.fail_after = 1
        transfer.start_adding(job)
        transfer.wait()
        self.assertEqual(transfer.public(job)["status"], "error")
        transfer.resume(job)
        transfer.wait()
        made = self.target.lists_made["pl1"]
        self.assertEqual((len(self.target.lists_made), len(made), len(set(made))), (1, 10, 10))

    def test_likes_go_in_oldest_first(self):
        job = self.begin("likes")
        transfer.start_adding(job)
        transfer.wait()
        self.assertEqual(self.target.liked, [f"d{i}" for i in reversed(range(12)) if i not in (2, 4)])
        self.assertEqual(self.target.lists_made, {})

    def test_likes_can_become_a_playlist(self):
        job = self.begin("likes", likes_to="playlist")
        transfer.start_adding(job)
        transfer.wait()
        self.assertEqual(len(self.target.lists_made["pl1"]), 10)

    def test_short_waits_continue_and_long_waits_pause(self):
        self.target.slow = 1
        self.assertEqual(transfer.public(self.begin())["status"], "review")
        with patch.object(self.target, "by_code", side_effect=services.SlowDown("Target", 7200)):
            info = transfer.public(self.begin())
        self.assertEqual(info["status"], "paused")
        self.assertIn("Continue after", info["error"])

    def test_stop_restart_and_one_at_a_time(self):
        self.target.gate = threading.Event()
        job = transfer.create("origin", "target", [{"id": "p1", "name": "Mix"}])
        with self.assertRaises(transfer.Busy):
            transfer.create("origin", "target", [{"id": "p1", "name": "Mix"}])
        deadline = time.time() + 5
        while transfer.get(job)["status"] != "matching" and time.time() < deadline:
            time.sleep(0.01)
        transfer.stop()
        self.target.gate.set()
        transfer.wait()
        self.assertIn(transfer.get(job)["status"], ("paused", "review"))
        transfer._update(job, status="matching", stage="matching")
        transfer.continue_after_restart()
        transfer.wait()
        self.assertEqual(transfer.get(job)["status"], "review")

    def finished(self):
        job = self.begin()
        transfer.start_adding(job)
        transfer.wait()
        return job

    def test_sync_adds_only_what_is_new(self):
        job = self.finished()
        before = list(self.target.lists_made["pl1"])
        transfer.set_sync(job, True)
        transfer.sync_due()
        self.assertFalse(transfer.working())
        with patch.object(Origin, "count", 15):
            transfer._update(job, synced_at=1)
            transfer.sync_due()
            transfer.wait()
        info = transfer.public(job)
        self.assertEqual((info["status"], info["sync"], info["counts"]["total"]), ("done", 1, 15))
        self.assertEqual(self.target.lists_made, {"pl1": before + ["d12", "d13", "d14"]})
        transfer.sync_now(job)
        transfer.wait()
        self.assertEqual(len(self.target.lists_made["pl1"]), 13)
        transfer._update(job, synced_at=1)
        transfer.set_sync(job, False)
        transfer.sync_due()
        self.assertFalse(transfer.working())

    def test_sync_failure_is_tried_again_and_files_cannot_sync(self):
        job = self.finished()
        transfer.set_sync(job, True)
        with patch.object(Origin, "read", side_effect=services.ServiceProblem("Signed out")):
            transfer.sync_now(job)
            transfer.wait()
        self.assertEqual(transfer.public(job)["error"], "Signed out")
        transfer._update(job, synced_at=1)
        transfer.sync_due()
        transfer.wait()
        self.assertEqual(transfer.public(job)["status"], "done")
        with self.assertRaises(transfer.Problem):
            transfer.set_sync(self.begin(dest="file"), True)

    def test_to_file_and_delete(self):
        job = self.begin(dest="file")
        self.assertEqual(transfer.public(job)["status"], "done")
        again = transferfiles.read_text("".join(transfer.export(job)))
        self.assertEqual((again[0]["name"], len(again[0]["songs"]), again[0]["songs"][1]["isrc"]), ("Mix", 12, "USAAA0000001"))
        transfer.delete(job)
        self.assertEqual(transfer.recent(), [])

    def test_bad_choices_are_refused(self):
        job = self.begin()
        s = transfer.songs(job, "missing")["items"] or transfer.songs(job, "check")["items"]
        for bad in (None, {}, {"id": "a/b", "title": "x"}, {"id": "ok"}):
            with self.assertRaises(transfer.Problem):
                transfer.decide(job, s[0]["id"], "pick", bad)
        with self.assertRaises(transfer.Problem):
            transfer.create("origin", "origin", [{"id": "p1"}])


class RankTests(unittest.TestCase):
    def test_originals_beat_new_recordings(self):
        want = transferfiles.song("Let's Twist Again", "Chubby Checker", duration=143)
        found = [services.candidate(i, t, "Chubby Checker", duration=d) for i, t, d in (("new", "Let's Twist Again (Rerecorded)", 143), ("old", "Let's Twist Again", 140))]
        self.assertEqual(services.rank(want, found)[0][1]["id"], "old")


class FileTests(unittest.TestCase):
    def test_formats(self):
        cases = {
            "Track name,Artist name,Album,Playlist name,Type,ISRC\nNights,Frank Ocean,Blonde,Late,Playlist,QZ5C81600014\nIvy,Frank Ocean,Blonde,Faves,Favorite,\n": [("Late", "playlist"), ("Faves", "likes")],
            "title;artist\nNights;Frank Ocean\n": [("My Songs", "playlist")],
            "Frank Ocean - Nights\n2. SZA – Snooze\nJust A Title": [("My Songs", "playlist")],
            "#EXTM3U\n#EXTINF:307,Frank Ocean - Nights\n/music/nights.mp3\n": [("My Songs", "playlist")],
        }
        for text, want in cases.items():
            got = transferfiles.read_text(text)
            self.assertEqual([(x["name"], x["kind"]) for x in got], want, text)
            self.assertEqual((got[0]["songs"][0]["title"], got[0]["songs"][0]["artist"]), ("Nights", "Frank Ocean"), text)
        self.assertEqual(len(transferfiles.read_text("#EXTM3U\n#EXTINF:307,A - B\nx.mp3\n#EXTINF:20,C - D\ny.mp3")[0]["songs"]), 2)
        for empty in ("", "title,artist\n"):
            with self.assertRaises(transferfiles.ListProblem):
                transferfiles.read_text(empty)


class Reply:
    def __init__(self, body=None, status=200, headers=None):
        self.body, self.status_code, self.headers, self.url = body or {}, status, headers or {}, ""

    def json(self):
        return self.body


class Http:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def request(self, method, url, **kw):
        self.calls.append((method, url.split("/v1", 1)[-1], kw))
        return self.answer(method, url.split("/v1", 1)[-1], kw)

    def get(self, url, **kw):
        return self.answer("GET", url, kw)


class SoundCloudTests(TransferCase):
    def test_names_are_cleaned_up(self):
        def read(**raw):
            s = transferfiles.read_soundcloud([raw])[0]
            return s["artist"], s["title"]

        self.assertEqual(read(title="Juice WRLD - K Like A Russian", artist="Juice WRLD", uploader="x"), ("Juice WRLD", "K Like A Russian"))
        self.assertEqual(read(title="Noah - Blue [Free Download]", uploader="FLAU"), ("Noah", "Blue"))
        self.assertEqual(read(title="Warm", uploader="Joey Pecoraro"), ("Joey Pecoraro", "Warm"))
        self.assertEqual(read(title="Warm - Slow Remix", uploader="Joey"), ("Joey", "Warm - Slow Remix"))
        self.assertEqual(read(title="Joey - Live", uploader="Joey"), ("Joey", "Live"))
        self.assertEqual(read(title="One - Two", artist="Band", uploader="x"), ("Band", "One - Two"))
        for bad in (None, [], "x", [{"title": ""}, 4]):
            with self.assertRaises(transferfiles.ListProblem):
                transferfiles.read_soundcloud(bad)

    def test_goes_to_review_without_sync(self):
        transfer._services["soundcloud"] = services.SoundCloud()
        songs = [{"title": f"Tune {i}", "artist": f"Artist {i}", "isrc": f"USAAA00{i:05d}", "duration": 200} for i in range(3)]
        with patch.object(services.SoundCloud, "about", return_value={"name": "Night", "cover": ""}):
            job = transfer.public(transfer.create_from_soundcloud("target", {"url": "https://soundcloud.com/a/sets/b", "songs": songs, "missed": 2}, "playlist"))
        transfer.wait()
        job = transfer.public(job["id"])
        self.assertEqual((job["status"], job["counts"]["ready"], job["can_sync"]), ("review", 3, False))
        self.assertEqual((job["lists"][0]["name"], job["lists"][0]["notice"]), ("Night", "SoundCloud didn't share 2 of the songs."))
        with self.assertRaises(transfer.Problem):
            transfer.find_link("https://soundcloud.com/a/sets/b")

    def test_name_lookup_only_goes_to_soundcloud(self):
        with patch.object(services.requests, "get") as get:
            self.assertEqual(services.SoundCloud.about("https://evil.test/a/b")["name"], "")
            get.assert_not_called()
            get.return_value = SimpleNamespace(ok=True, json=lambda: {"title": "Soulhack by Forss", "author_name": "Forss", "thumbnail_url": "https://i1.sndcdn.com/a.jpg"})
            self.assertEqual(services.SoundCloud.about("https://soundcloud.com/forss/sets/soulhack")["name"], "Soulhack")


class ServiceTests(StorageCase):
    def spotify(self, answer):
        http = Http(answer)
        return services.Spotify(SimpleNamespace(_http=http, user_token=lambda refresh=False: "new" if refresh else "old", _api_headers=lambda t: {"Authorization": t})), http

    def test_spotify_signs_in_again_and_uses_newer_addresses(self):
        def answer(method, path, kw):
            if kw["headers"]["Authorization"] == "old":
                return Reply(status=401)
            return Reply(status=403 if path.endswith("/tracks") else 201)
        s, http = self.spotify(answer)
        s.add("abc", ["1", "2"])
        self.assertEqual(http.calls[-1][1], "/playlists/abc/items")
        self.assertEqual(http.calls[-1][2]["json"], {"uris": ["spotify:track:1", "spotify:track:2"]})

    def test_spotify_reads_every_page(self):
        track = lambda i: {"track": {"id": f"t{i}", "name": f"S{i}", "artists": [{"name": "A"}], "external_ids": {"isrc": "USAAA0000001"}}}
        def answer(method, path, kw):
            if path == "/playlists/abc":
                return Reply({"name": "Mix", "description": "d"})
            if "offset=100" in path:
                return Reply({"items": [track(2), {"track": None}], "total": 3, "next": None})
            return Reply({"items": [track(1)], "total": 3, "next": "https://api.spotify.com/v1/playlists/abc/tracks?offset=100"})
        s, _ = self.spotify(answer)
        with patch.object(s, "connected", return_value=True):
            got = s.read("abc")
        self.assertEqual([x["title"] for x in got["songs"]], ["S1", "S2"])
        self.assertIn("1 items", got["notice"])

    def test_spotify_busy(self):
        s, _ = self.spotify(lambda *a: Reply(status=429, headers={"Retry-After": "30"}))
        with self.assertRaises(services.SlowDown) as caught:
            s.find("x")
        self.assertEqual(caught.exception.seconds, 30)

    def apple(self, answer):
        http = Http(answer)
        client = services.sources.AppleMusicClient(http)
        client._cached_dev_token, client._cached_dev_exp, client._cached_storefront = "dev", time.time() + 999, "us"
        storage.set_config("apple_user_token", "user")
        return services.AppleMusic(client), http

    def test_apple_fills_in_codes_and_keeps_order(self):
        def answer(method, path, kw):
            if path == "/me/library/playlists/p.1":
                return Reply({"data": [{"attributes": {"name": "Mix", "description": {"standard": "hello"}}}]})
            if path.endswith("/tracks"):
                return Reply({"data": [{"id": f"i.{i}", "type": "library-songs", "attributes": {"name": f"S{i}", "artistName": "A", "playParams": {"catalogId": str(100 + i)}}} for i in range(3)]})
            return Reply({"data": [{"id": i, "attributes": {"isrc": f"USAAA0000{i}"}} for i in kw["params"]["ids"].split(",")]})
        s, _ = self.apple(answer)
        got = s.read("p.1")
        self.assertEqual([(x["title"], x["isrc"]) for x in got["songs"]], [(f"S{i}", f"USAAA0000{100 + i}") for i in range(3)])
        self.assertEqual((got["name"], got["description"]), ("Mix", "hello"))

    def test_apple_signed_out(self):
        s, _ = self.apple(lambda *a: Reply(status=403))
        with self.assertRaises(services.ServiceProblem):
            s.create("x", "")

    def test_links(self):
        apple, deezer, spotify = self.apple(None)[0], services.Deezer(), self.spotify(None)[0]
        self.assertEqual(apple.link("https://music.apple.com/us/playlist/late-night/pl.u-abc123"), "catalog:us:playlists:pl.u-abc123")
        self.assertEqual(apple.link("https://music.apple.com/gb/album/blonde/1146195596"), "catalog:gb:albums:1146195596")
        self.assertEqual(deezer.link("https://www.deezer.com/en/playlist/908622995"), "playlist:908622995")
        self.assertEqual(spotify.link("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=x"), "37i9dQZF1DXcBWIGoYBM5M")
        for s in (apple, deezer, spotify):
            self.assertIsNone(s.link("https://evil.test/music.apple.com/us/playlist/x/pl.1"))


class YouTubeTests(StorageCase):
    def test_sign_in_is_found_in_whatever_was_copied(self):
        cookie = "VISITOR=a; __Secure-3PAPISID=abc/def; SID=z"
        for raw, user in [
            (cookie, "0"), (f"accept: */*\ncookie: {cookie}\nx-goog-authuser: 1", "1"),
            (f"curl 'https://music.youtube.com/youtubei/v1/browse' \\\n  -H 'accept: */*' \\\n  -b '{cookie}' \\\n  -H 'x-goog-authuser: 2'", "2"),
            (f"curl 'https://x' -H 'Cookie: {cookie}' -H 'accept: x'", "0"),
        ]:
            self.assertEqual(services.YouTubeMusic.read_sign_in(raw), (cookie, user, ""), raw)
        with self.assertRaises(services.ServiceProblem):
            services.YouTubeMusic.read_sign_in("hello")

    def test_read_add_and_links(self):
        s = services.YouTubeMusic()
        tracks = [{"videoId": "v1", "title": "Nights", "artists": [{"name": "Frank Ocean"}], "album": {"name": "Blonde"}, "duration_seconds": 307}, {"videoId": None, "title": "Gone"}]
        yt = SimpleNamespace(get_playlist=lambda ref, limit: {"title": "Mix", "tracks": tracks}, add_playlist_items=lambda *a, **k: {"status": "STATUS_FAILED"})
        with patch.object(s, "_yt", return_value=yt):
            got = s.read("PLabcdefghijk")
            self.assertEqual((got["songs"][0]["title"], len(got["songs"])), ("Nights", 1))
            self.assertIn("1 songs", got["notice"])
            with self.assertRaises(services.ServiceProblem):
                s.add("PL1", ["v1"])
        self.assertEqual(s.link("https://music.youtube.com/playlist?list=PLabcdefghijk"), "PLabcdefghijk")
        self.assertIsNone(s.link("https://evil.test/playlist?list=PLabcdefghijk"))


class TidalTests(StorageCase):
    def tidal(self, answer, until=None):
        http = Http(lambda m, u, kw: answer(m, u.replace("https://openapi.tidal.com/v2", ""), kw))
        http.post = lambda url, data, timeout: Reply({"access_token": "new", "expires_in": 3600, "refresh_token": "r2"}) if data.get("refresh_token") != "bad" else Reply(status=400)
        storage.set_config("tidal_client_id", "client")
        storage.set_config("tidal_tokens", json.dumps({"access": "old", "refresh": "r1", "until": time.time() + 999 if until is None else until, "country": "NO"}))
        return services.Tidal(http), http

    @staticmethod
    def track(i, kind="data"):
        return {"id": str(i), "type": "tracks", "attributes": {"title": f"S{i}", "version": "Live" if i == 2 else None, "duration": "PT3M5S", "isrc": f"USAAA000000{i}"}, "relationships": {"artists": {"data": [{"id": "a", "type": "artists"}]}}}

    def test_reads_every_page_and_fills_gaps(self):
        artist = {"id": "a", "type": "artists", "attributes": {"name": "Band"}}

        def answer(method, path, kw):
            self.assertEqual(kw["params"]["countryCode"], "NO")
            if path == "/playlists/p":
                return Reply({"data": {"attributes": {"name": "Mix"}}})
            if path == "/tracks":
                return Reply({"data": [self.track(int(i)) for i in kw["params"]["filter[id]"].split(",")], "included": [artist]})
            if "page[cursor]" in kw["params"]:
                return Reply({"data": [{"id": "2", "type": "tracks"}, {"id": "9", "type": "videos"}], "links": {}})
            return Reply({"data": [{"id": "1", "type": "tracks"}], "included": [self.track(1), artist], "links": {"next": "/x?page%5Bcursor%5D=abc"}})

        got = self.tidal(answer)[0].read("p")
        self.assertEqual([(s["title"], s["artist"], s["duration"]) for s in got["songs"]], [("S1", "Band", 185), ("S2 (Live)", "Band", 185)])

    def test_adds_in_the_documented_shape_and_renews_the_sign_in(self):
        t, http = self.tidal(lambda m, u, kw: Reply(status=401) if kw["headers"]["Authorization"] == "Bearer old" else Reply({"data": {"id": "new-list"}}, 201))
        self.assertEqual(t.create("Mix", "")[0], "new-list")
        t.add("new-list", ["1", "2"])
        self.assertEqual(http.calls[-1][2]["json"], {"data": [{"id": "1", "type": "tracks"}, {"id": "2", "type": "tracks"}]})
        self.assertEqual(t._saved()["refresh"], "r2")
        with storage.connect_db() as conn:
            self.assertTrue(conn.execute("SELECT value FROM config WHERE key = 'tidal_tokens'").fetchone()["value"].startswith("enc:v1:"))

    def test_signed_out(self):
        t, _ = self.tidal(None, until=0)
        storage.set_config("tidal_tokens", json.dumps({**t._saved(), "refresh": "bad"}))
        with self.assertRaises(services.ServiceProblem):
            t.lists()
        self.assertFalse(t.connected())


class RouteTests(TransferCase):
    def client(self, role):
        user = storage.create_user(role, "longpassword1", role=role)
        c = app.app.test_client()
        with c.session_transaction() as s:
            s.update(authed=True, user_id=user["id"], session_version=user.get("session_version", 1), csrf_token="t")
        return c

    def test_tidal_sign_in_checks_who_started_it(self):
        tidal = services.Tidal()
        transfer._services["tidal"] = tidal
        c, h = self.client("admin"), {"X-CSRF-Token": "t"}
        address = c.post("/api/transfer/connect/tidal", json={"client_id": "abcdefgh1234"}, headers=h).json["address"]
        state = services.urllib.parse.parse_qs(services.urllib.parse.urlparse(address).query)["state"][0]
        with patch.object(tidal, "finish_sign_in") as finish:
            self.assertIn("problem", c.get("/api/tidal/callback?code=x&state=wrong").location)
            finish.assert_not_called()
            address = c.post("/api/transfer/connect/tidal", json={"client_id": "abcdefgh1234"}, headers=h).json["address"]
            state = services.urllib.parse.parse_qs(services.urllib.parse.urlparse(address).query)["state"][0]
            self.assertIn("connected", c.get(f"/api/tidal/callback?code=x&state={state}").location)
            finish.assert_called_once()

    def test_admin_flow_and_access(self):
        c, h = self.client("admin"), {"X-CSRF-Token": "t"}
        self.assertEqual(c.get("/transfer").status_code, 200)
        job = c.post("/api/transfer", json={"source": "origin", "dest": "target", "lists": [{"id": "p1", "name": "Mix"}]}, headers=h).json["id"]
        transfer.wait()
        base = f"/api/transfer/{job}"
        self.assertEqual(c.get(base).json["item"]["status"], "review")
        self.assertTrue(c.get(f"{base}/search?q=x").json["items"])
        self.assertTrue(c.post(f"{base}/all", json={"action": "skip"}, headers=h).json["ok"])
        self.assertTrue(c.post(f"{base}/add", json={}, headers=h).json["ok"])
        transfer.wait()
        self.assertIn("Skipped", c.get(f"{base}/file?only=left-out").get_data(as_text=True))
        self.assertEqual(c.post("/api/transfer", json={"source": "file", "dest": "target", "text": ""}, headers=h).status_code, 400)
        self.assertEqual(c.post("/api/transfer", json={"dest": "target", "link": "https://evil.test/"}, headers=h).status_code, 400)
        user = self.client("user")
        self.assertEqual(user.get("/api/transfer").json["items"], [])
        self.assertFalse(user.get(base).json["ok"])
        self.assertIn('href="/transfer"', user.get("/library").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
