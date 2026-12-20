import base64
import hashlib
import json
import time
import unittest
import urllib.parse
from datetime import datetime, timezone
from types import SimpleNamespace
from xml.etree import ElementTree

import app
import lastfmapi
import people
import pipeline
import spotlisten
import storage
from songkeys import song_key as key
from test_import import StorageCase
from test_people import PeopleCase


def md5(text):
    return hashlib.md5(text.encode()).hexdigest()


class AppCase(PeopleCase):
    def setUp(self):
        super().setUp()
        lastfmapi.limiter = type(lastfmapi.limiter)(max_attempts=5, window_seconds=900)
        lastfmapi._waiting.clear()
        self.out = app.app.test_client()
        self.token = {}
        for user in (self.anna, self.ben):
            with people.acting_as(user["space"]):
                storage.set_config("webhook_token", f"token-{user['username']}")
            self.token[user["username"]] = f"token-{user['username']}"

    def plays(self, user):
        with people.acting_as(user["space"]):
            return storage.plays_page(0, 2**40, 500, 0)

    def call(self, name, user="ben", post=True, **fields):
        data = {"method": name, "api_key": "x", "api_sig": "y", "sk": self.token.get(user, user), "format": "json", **fields}
        return self.out.post("/2.0/", data=data) if post else self.out.get("/2.0/", query_string=data)


class LastFmAddressTests(AppCase):
    def test_signs_in_with_password_or_token(self):
        for fields in (
            {"username": "Ben", "password": "longpassword1"}, {"username": "ben", "password": "token-ben"},
            {"username": "ben", "authToken": md5("ben" + md5("token-ben"))},
        ):
            got = self.out.post("/2.0/", data={"method": "auth.getMobileSession", "format": "json", **fields}).get_json()
            self.assertEqual((got["session"]["name"], got["session"]["key"]), ("ben", "token-ben"))

    def test_wrong_passwords_are_refused_and_limited(self):
        ask = lambda: self.out.post("/2.0/", data={"method": "auth.getMobileSession", "username": "ben", "password": "no", "format": "json"})
        self.assertEqual([ask().get_json()["error"] for _ in range(7)], [4] * 5 + [29] * 2)

    def test_single_scrobble_belongs_to_one_person(self):
        at = int(time.time()) - 600
        got = self.call("track.scrobble", artist="Air", track="Sexy Boy", album="Moon Safari", timestamp=at, duration=298).get_json()
        self.assertEqual(got["scrobbles"]["@attr"], {"accepted": 1, "ignored": 0})
        self.assertEqual([(p["artist"], p["track"], p["album"], p["played_at"]) for p in self.plays(self.ben)], [("Air", "Sexy Boy", "Moon Safari", at)])
        self.assertEqual(self.plays(self.anna), [])

    def test_a_batch_keeps_its_order_and_reports_bad_rows(self):
        now, fields = int(time.time()), {}
        for i, (artist, track, at) in enumerate((("A", "One", now - 900), ("B", "", now - 600), ("C", "Three", now + 900000), ("D", "Four", now - 300))):
            fields |= {f"artist[{i}]": artist, f"track[{i}]": track, f"timestamp[{i}]": at}
        got = self.call("track.scrobble", **fields).get_json()["scrobbles"]
        self.assertEqual(got["@attr"], {"accepted": 2, "ignored": 2})
        self.assertEqual([s["ignoredMessage"]["code"] for s in got["scrobble"]], ["0", "1", "4", "0"])
        self.assertEqual([p["track"] for p in self.plays(self.ben)], ["Four", "One"])

    def test_sending_twice_counts_once(self):
        at = int(time.time()) - 600
        for _ in range(2):
            self.call("track.scrobble", artist="Air", track="Sexy Boy", timestamp=at)
        self.assertEqual(len(self.plays(self.ben)), 1)

    def test_answers_in_xml_unless_asked_for_json(self):
        res = self.out.post("/2.0/", data={"method": "track.scrobble", "sk": "token-ben", "artist": "A & <B>", "track": "It's\x0b", "timestamp": int(time.time()) - 60})
        root = ElementTree.fromstring(res.data)
        self.assertEqual((root.get("status"), root.find("scrobbles").get("accepted"), root.find("scrobbles/scrobble/artist").text), ("ok", "1", "A & <B>"))
        bad = ElementTree.fromstring(self.out.post("/2.0/", data={"method": "user.getInfo", "sk": "nope"}).data)
        self.assertEqual((bad.get("status"), bad.find("error").get("code")), ("failed", "9"))

    def test_wrong_keys_and_unknown_methods(self):
        self.assertEqual(self.call("track.scrobble", user="nope", artist="a", track="b").get_json()["error"], 9)
        self.assertEqual(self.call("track.scrobble", user="", artist="a", track="b").get_json()["error"], 9)
        self.assertEqual(self.call("album.addTags").get_json()["error"], 3)
        self.assertEqual(self.call("track.love", post=False, artist="a", track="b").get_json()["error"], 3)

    def test_now_playing_love_and_reading_back(self):
        self.assertIn("nowplaying", self.call("track.updateNowPlaying", artist="Air", track="Talisman", duration=240).get_json())
        self.assertEqual(self.plays(self.ben), [])
        for i in range(3):
            self.call("track.scrobble", artist="Air", track="Talisman" if i else "Remember", album="Moon Safari", timestamp=int(time.time()) - 900 * (i + 1))
        self.call("track.love", artist="air", track="talisman")
        info = self.call("track.getInfo", artist="Air", track="Talisman").get_json()["track"]
        self.assertEqual((info["userplaycount"], info["userloved"]), ("2", "1"))
        recent = self.call("user.getRecentTracks", post=False, limit=2).get_json()["recenttracks"]
        self.assertEqual((recent["@attr"]["total"], recent["@attr"]["totalPages"], recent["track"][0]["@attr"]), ("3", "2", {"nowplaying": "true"}))
        self.assertEqual(self.call("user.getTopTracks", post=False).get_json()["toptracks"]["track"][0]["playcount"], "2")
        self.assertEqual(self.call("user.getTopArtists", post=False).get_json()["topartists"]["artist"][0]["name"], "Air")
        self.assertEqual(self.call("user.getLovedTracks", post=False).get_json()["lovedtracks"]["@attr"]["total"], "1")
        self.assertEqual(self.call("user.getInfo", post=False).get_json()["user"]["playcount"], "3")
        self.call("track.unlove", artist="Air", track="Talisman")
        self.assertEqual(self.call("user.getLovedTracks", post=False).get_json()["lovedtracks"]["track"], [])

    def test_sign_in_through_the_browser(self):
        token = self.out.get("/2.0/?method=auth.getToken&format=json").get_json()["token"]
        collect = lambda: self.out.get(f"/2.0/?method=auth.getSession&format=json&token={token}").get_json()
        self.assertEqual(collect()["error"], 14)
        ben = self.sign_in(self.ben)
        self.assertIn(b"Connect This App?", ben.get(f"/api/auth/?api_key=x&token={token}").data)
        self.assertEqual(collect()["error"], 14)
        self.assertIn(b"Connected", ben.post("/api/auth", data={"token": token, "csrf_token": "tok"}).data)
        self.assertEqual(collect()["session"]["key"], "token-ben")
        self.assertEqual(collect()["error"], 15)

    def test_approving_needs_the_form_and_a_safe_return_address(self):
        ben = self.sign_in(self.ben)
        self.assertEqual(ben.post("/api/auth", data={"cb": "https://app.example/x"}).status_code, 403)
        self.assertEqual(ben.get("/api/auth?cb=javascript:alert(1)").status_code, 400)
        page = ben.get("/api/auth?cb=https://app.example/x").get_data(as_text=True)
        self.assertIn("app.example", page)
        back = ben.post("/api/auth", data={"cb": "https://app.example/x?a=1", "csrf_token": "tok"}).location
        self.assertTrue(back.startswith("https://app.example/x?a=1&token="))

    def test_signing_in_first_returns_to_the_question(self):
        client = app.app.test_client()
        self.assertEqual(client.get("/api/auth?token=abc").location, "/login")
        with client.session_transaction() as sess:
            csrf = sess.setdefault("csrf_token", "tok")
        res = client.post("/login", data={"username": "ben", "password": "longpassword1", "csrf_token": csrf})
        self.assertEqual(res.location, "/api/auth?token=abc")

    def test_old_protocol(self):
        stamp = str(int(time.time()))
        ask = lambda auth, t=stamp: self.out.get("/", query_string={"hs": "true", "p": "1.2.1", "u": "ben", "t": t, "a": auth}).get_data(as_text=True).split("\n")
        self.assertEqual(ask("bad")[0], "BADAUTH")
        self.assertEqual(ask("bad", "1000")[0], "BADTIME")
        ok = ask(md5(md5("token-ben") + stamp))
        self.assertEqual(ok[:2], ["OK", "token-ben"])
        song = {"s": ok[1], "a[0]": "Air", "t[0]": "Venus", "i[0]": int(stamp) - 600, "l[0]": 240, "b[0]": "Talkie Walkie"}
        self.assertEqual(self.out.post(urllib.parse.urlparse(ok[2]).path, data={"s": ok[1], "a": "Air", "t": "Venus"}).data, b"OK\n")
        self.assertEqual(self.out.post(urllib.parse.urlparse(ok[3]).path, data=song).data, b"OK\n")
        self.assertEqual(self.out.post("/protocol_1.2.1", data=song | {"s": "x"}).data, b"BADSESSION\n")
        self.assertEqual([p["track"] for p in self.plays(self.ben)], ["Venus"])


class MusicPagesTests(AppCase):
    def setUp(self):
        super().setUp()
        self.web = self.sign_in(self.ben)
        self.now = int(time.time())
        with people.acting_as(self.ben["space"]):
            for i in range(12):
                artist, track, album = (("Björk", "Jóga", "Homogenic"), ("Björk", "Bachelorette", "Homogenic"), ("100% Mix", "A_B", "X"))[0 if i < 6 else 1 if i < 10 else 2]
                storage.record_play("plex", track, artist, album, "", key(artist, track), self.now - i * 86400 * 5, 300)

    def get(self, url, **q):
        return self.web.get(url, query_string=q).get_json()

    def test_charts_count_search_and_page(self):
        songs = self.get("/api/charts/song", range="all")
        self.assertEqual([(s["track"], s["plays"]) for s in songs["items"]], [("Jóga", 6), ("Bachelorette", 4), ("A_B", 2)])
        self.assertEqual(self.get("/api/charts/artist", range="7d")["items"][0]["plays"], 2)
        self.assertEqual(self.get("/api/charts/album", q="homo")["total"], 1)
        self.assertEqual(self.get("/api/charts/artist", q="100%")["total"], 1)
        self.assertEqual(self.get("/api/charts/artist", q="%k")["total"], 0)
        self.assertEqual([self.get("/api/charts/song", q="A_B")["total"], self.get("/api/charts/song", q="AxB")["total"]], [1, 0])
        page = self.get("/api/charts/song", limit=1, offset=1)
        self.assertEqual((page["total"], page["items"][0]["track"]), (3, "Bachelorette"))
        self.assertEqual(self.get("/api/charts/song", offset=50)["total"], 3)
        self.assertEqual(self.web.get("/api/charts/other").status_code, 404)

    def test_item_pages(self):
        artist = self.get("/api/music/artist", artist="Björk")["item"]
        self.assertEqual((artist["plays"], artist["rank"], artist["song_count"], artist["album_count"], artist["minutes"]), (10, 1, 2, 1, 50))
        self.assertEqual(sum(artist["months"].values()), 10)
        album = self.get("/api/music/album", artist="Björk", name="Homogenic")["item"]
        self.assertEqual([s["track"] for s in album["songs"]], ["Jóga", "Bachelorette"])
        song = self.get("/api/music/song", artist="björk", name="jóga")["item"]
        self.assertEqual((song["track"], song["last"], song["loved"]), ("Jóga", self.now, False))
        self.assertEqual(self.web.get("/api/music/song?artist=No&name=No").status_code, 404)
        self.assertEqual([self.web.get(f"/music/{k}").status_code for k in ("artist", "album", "song", "x")], [200, 200, 200, 404])

    def test_loving_is_private_and_stays(self):
        love = lambda on: self.web.post("/api/love", json={"artist": "Björk", "track": "Jóga", "on": on}, headers=self.h).status_code
        self.assertEqual([love(True), love(True)], [200, 200])
        got = self.get("/api/charts/loved")
        self.assertEqual([(i["track"], i["album"], i["plays"]) for i in got["items"]], [("Jóga", "Homogenic", 6)])
        self.assertTrue(self.get("/api/charts/song")["items"][0]["loved"])
        self.assertEqual(self.sign_in(self.anna).get("/api/charts/loved").get_json()["total"], 0)
        love(False)
        self.assertEqual(self.get("/api/charts/loved")["total"], 0)
        self.assertEqual(self.web.post("/api/love", json={"artist": "x"}, headers=self.h).status_code, 400)


class Answer(SimpleNamespace):
    def __init__(self, status=200, body=None, **headers):
        super().__init__(status_code=status, body=body, headers={k.replace("_", "-"): v for k, v in headers.items()}, content=b"" if body is None else b"x")

    def json(self):
        if self.body is None:
            raise ValueError
        return self.body


def track(name, length=200):
    return {"type": "track", "id": name, "name": name, "artists": [{"name": f"By {name}"}], "album": {"name": "LP", "images": [{"url": "https://i.scdn.co/x"}]}, "duration_ms": length * 1000}


class FakeSpotify:
    def __init__(self):
        self.playing, self.recent, self.problem, self.refreshes, self.good, self.calls = None, [], None, 0, "a0", []

    def post(self, url, data=None, timeout=None):
        self.form = data
        if self.problem == "gone":
            return Answer(400, {"error": "invalid_grant"})
        self.refreshes += 1
        self.good = f"a{self.refreshes}"
        return Answer(200, {"access_token": self.good, "refresh_token": f"r{self.refreshes}", "expires_in": 3600})

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(url.rpartition("/")[2])
        if isinstance(self.problem, Answer):
            return self.problem
        if headers["Authorization"] != f"Bearer {self.good}":
            return Answer(401, {})
        if url.endswith("/me"):
            return Answer(200, {"display_name": "Kai"})
        if url.endswith("recently-played"):
            return Answer(200, {"items": self.recent})
        return Answer(200, self.playing) if self.playing else Answer(204)


class SpotifyTests(StorageCase):
    def setUp(self):
        super().setUp()
        self.now = float(int(time.time()) - 7200)
        self.web = FakeSpotify()
        self.listener = spotlisten.Listener(self.web, clock=lambda: self.now)
        self.cfg = {"scrobble_percent": "50", "scrobble_max_seconds": "240"}
        self.tracker = pipeline.PlayTracker(clock=lambda: self.now)
        self.counted, self.late = [], []
        self.back, self.started = self.listener.address("c" * 32, spotlisten.RELAY, "http://pi.local:5000/api/spotify/callback")
        self.listener.finish("code", self.started)

    def live(self, items):
        for action in self.tracker.update("spotify", items, self.cfg):
            if action[0] == "scrobble":
                self.counted.append(action[1].track)

    def poll(self, after=10):
        self.now += after
        self.listener._next = 0
        return self.listener.poll(self.cfg, self.live, lambda items: self.late.extend(items))

    def play(self, name, seconds, length=200, start=0, step=10):
        for at in range(start, seconds + 1, step):
            self.web.playing = {"is_playing": True, "progress_ms": at * 1000, "item": track(name, length)}
            self.poll(step)

    def ended(self, name, ago, length=200):
        stamp = datetime.fromtimestamp(self.now - ago, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return {"played_at": stamp, "track": track(name, length)}

    def test_sign_in_address(self):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.back).query))
        wanted = base64.urlsafe_b64encode(hashlib.sha256(self.started["verifier"].encode()).digest()).rstrip(b"=").decode()
        self.assertEqual((q["redirect_uri"], q["code_challenge"], q["code_challenge_method"]), (spotlisten.RELAY, wanted, "S256"))
        home = q["state"].split(".")[1]
        self.assertEqual(base64.urlsafe_b64decode(home + "=" * (-len(home) % 4)), b"http://pi.local:5000/api/spotify/callback")
        self.assertEqual((storage.get_config("spotify_listen"), storage.get_config("spotify_listen_account")), ("1", "Kai"))

    def test_sign_in_is_encrypted_on_disk(self):
        self.assertNotIn(b"refresh", (self.folder / "test.db").read_bytes())

    def test_counts_after_half_and_once(self):
        self.play("a", 90)
        self.assertEqual(self.counted, [])
        self.play("a", 190, start=100)
        self.assertEqual(self.counted, ["a"])

    def test_skips_do_not_count_and_nothing_is_fetched_twice(self):
        self.play("a", 40)
        self.play("b", 150)
        self.assertEqual(self.counted, ["b"])
        self.assertNotIn("recently-played", self.web.calls)

    def test_history_from_before_connecting_is_left_alone(self):
        self.web.recent = [self.ended("old", 4000)]
        self.poll(1000)
        self.assertEqual(self.late, [])

    def test_gaps_are_filled_without_skips(self):
        self.poll()
        self.now += 1500
        self.web.recent = [self.ended("c", 100), self.ended("skipped", 310), self.ended("a", 330), self.ended("before", 1700)]
        self.poll(0)
        self.assertEqual([t.track for t in self.late], ["a", "c"])
        self.assertEqual(self.late[1].played_at, int(self.now - 300))

    def test_gap_songs_already_counted_are_left_out(self):
        self.poll()
        self.now += 1500
        storage.record_play("spotify", "a", "By a", "", "", key("By a", "a"), int(self.now - 530), 200)
        self.web.recent = [self.ended("a", 330)]
        self.poll(0)
        self.assertEqual(self.late, [])

    def test_a_busy_spotify_is_left_alone_for_as_long_as_it_asks(self):
        self.web.problem = Answer(429, {}, Retry_After="120")
        with self.assertRaises(spotlisten.Busy):
            self.poll()
        self.web.problem, before = None, len(self.web.calls)
        self.now += 100
        self.assertFalse(self.listener.poll(self.cfg, self.live, self.late.extend))
        self.assertEqual(len(self.web.calls), before)
        self.now += 30
        self.assertTrue(self.listener.poll(self.cfg, self.live, self.late.extend))

    def test_access_is_renewed_and_the_new_sign_in_kept(self):
        self.poll(4000)
        self.assertEqual(self.web.form["refresh_token"], "r1")
        self.assertEqual(json.loads(storage.get_config("spotify_listen_tokens"))["refresh"], "r2")
        self.web.good = "revoked"
        self.poll()
        self.assertEqual(json.loads(storage.get_config("spotify_listen_tokens"))["refresh"], "r3")

    def test_signed_out_and_not_allowed_are_explained(self):
        self.web.problem = "gone"
        with self.assertRaisesRegex(spotlisten.SignedOut, "Connect it again"):
            self.poll(4000)
        self.web.problem = Answer(403, {})
        self.listener._access = lambda force=False: "x"
        with self.assertRaisesRegex(spotlisten.Problem, "User Management"):
            self.poll()

    def test_podcasts_and_local_mirrors_are_ignored(self):
        self.web.playing = {"is_playing": True, "progress_ms": 1000, "item": {"type": "episode", "name": "Talk"}}
        self.poll()
        with storage.connect_db() as conn:
            cols = {"track": "m", "artist": "By m", "status": "playing", "created_at": datetime.now(timezone.utc).isoformat(), "updated_at": datetime.now(timezone.utc).isoformat()}
            have = {r["name"]: r for r in conn.execute("PRAGMA table_info(queue)")}
            for name, r in have.items():
                if r["notnull"] and r["dflt_value"] is None and name not in cols and not r["pk"]:
                    cols[name] = "x"
            conn.execute(f"INSERT INTO queue ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", list(cols.values()))
        self.now = time.time()
        self.play("m", 190)
        self.assertEqual(self.counted, [])


class SpotifyRouteTests(AppCase):
    def setUp(self):
        super().setUp()
        self.web = self.sign_in(self.ben)
        self.fake = FakeSpotify()
        with people.acting_as(self.ben["space"]):
            app._spotify_listener.http = self.fake

    def start(self, base="http://localhost"):
        with self.web.session_transaction(base_url=base) as sess:
            sess.update(authed=True, user_id=self.ben["id"], session_version=1, csrf_token="tok")
        return self.web.post("/api/spotify/connect", json={"client_id": "d" * 32}, headers=self.h, base_url=base).get_json()

    def test_connects_only_the_person_who_started(self):
        url = self.start()["url"]
        state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
        self.assertIn("spotify=connected", self.web.get("/api/spotify/callback", query_string={"state": state, "code": "c"}).location)
        with people.acting_as(self.ben["space"]):
            self.assertTrue(storage.has_spotify_listen_configured(storage.get_all_config()))
        with people.acting_as(self.anna["space"]):
            self.assertFalse(storage.has_spotify_listen_configured(storage.get_all_config()))
        self.assertIn("spotify_problem", self.web.get("/api/spotify/callback", query_string={"state": state, "code": "c"}).location)
        self.assertTrue(self.web.get("/api/setup/state").get_json()["sources"]["spotify"])
        self.assertNotIn("refresh", self.web.get("/api/setup/state").get_data(as_text=True))
        self.web.delete("/api/spotify/listening", headers=self.h)
        self.assertFalse(self.web.get("/api/setup/state").get_json()["sources"]["spotify"])

    def test_someone_elses_sign_in_link_is_refused(self):
        self.start()
        self.assertIn("spotify_problem", self.web.get("/api/spotify/callback?state=other&code=c").location)
        self.assertEqual(self.fake.refreshes, 0)

    def test_the_return_address_fits_the_server(self):
        back = lambda url: urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["redirect_uri"][0]
        self.assertEqual(back(self.start("http://192.168.1.5:5000")["url"]), spotlisten.RELAY)
        self.assertEqual(back(self.start("https://music.example")["url"]), "https://music.example/api/spotify/callback")

    def test_bad_client_ids_are_caught(self):
        self.assertEqual(self.web.post("/api/spotify/connect", json={"client_id": "nope"}, headers=self.h).status_code, 400)
        self.assertEqual(self.web.post("/api/spotify/connect", json={}, headers=self.h).status_code, 400)


if __name__ == "__main__":
    unittest.main()
