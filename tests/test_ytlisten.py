import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import app
import pipeline
import services
import sources
import storage
import transfer
import ytlisten
from test_import import StorageCase

CFG = {"scrobble_percent": "50", "scrobble_max_seconds": "240", "ytmusic_cookie": "a"}
NOON = time.mktime((2026, 12, 18, 12, 0, 0, 0, 0, -1))


def row(ref, played="Today", length=200, **extra):
    return {"videoId": ref, "title": f"Song {ref}", "artists": [{"name": f"Artist {ref}"}], "duration_seconds": length, "played": played, "videoType": "MUSIC_VIDEO_TYPE_ATV"} | extra


class Fake:
    def __init__(self):
        self.rows, self.problem, self.calls, self.account = [], None, 0, "Kai"

    def history(self):
        self.calls += 1
        if self.problem:
            raise self.problem
        return self.account, self.rows

    def length(self, ref):
        return 180


class ListenTests(StorageCase):
    def setUp(self):
        super().setUp()
        self.now = NOON
        self.yt = Fake()
        self.old = [row(f"o{i}") for i in range(60)]
        self.yt.rows = list(self.old)
        self.listener = ytlisten.Listener(self.yt, clock=lambda: self.now)
        self.played, self.shown = [], []
        self.poll()

    def poll(self, after=0):
        self.now += after
        self.listener._next = 0
        return self.listener.poll(CFG, lambda i, at: self.played.append((i["id"], round(at - NOON))), lambda i, at: self.shown.append(i["id"]))

    def play(self, *refs, **extra):
        for ref in refs:
            self.yt.rows = [row(ref, **extra)] + [r for r in self.yt.rows if r["videoId"] != ref]

    def names(self):
        return [p[0] for p in self.played]

    def test_old_plays_are_left_alone(self):
        self.poll(5000)
        self.assertEqual((self.played, self.shown), ([], []))

    def test_counts_at_the_halfway_point_once(self):
        self.play("a")
        self.poll(20)
        self.assertEqual((self.played, self.shown), ([], ["a"]))
        for _ in range(20):
            self.poll(20)
        self.assertEqual(self.played, [("a", 10)])

    def test_skipped_songs_do_not_count(self):
        self.play("a")
        self.poll(20)
        self.play("b")
        self.poll(20)
        self.play("c", "d", "e")
        self.poll(20)
        for _ in range(10):
            self.poll(20)
        self.assertEqual(self.names(), ["e"])

    def test_next_song_starts_when_the_last_one_ended(self):
        self.play("a")
        self.poll(20)
        self.poll(180)
        self.play("b")
        self.poll(20)
        self.poll(100)
        self.assertEqual(self.played, [("a", 10), ("b", 210)])

    def test_replays_count_again(self):
        self.play("o30")
        self.poll(20)
        self.poll(150)
        self.assertEqual(self.names(), ["o30"])
        self.yt.rows[0] = row("o30", "Yesterday")
        self.yt.rows[1:] = [row(r["videoId"], "Yesterday") for r in self.yt.rows[1:]]
        self.poll(86400)
        self.assertEqual(self.names(), ["o30"])
        self.yt.rows[0] = row("o30", "Today")
        self.poll(20)
        self.poll(150)
        self.assertEqual(self.names(), ["o30", "o30"])

    def test_removed_songs_and_old_lists_add_nothing(self):
        self.play("a")
        self.poll(20)
        self.poll(150)
        before = self.yt.rows
        self.play("o5")
        self.poll(60)
        after = self.yt.rows
        self.yt.rows = before
        self.poll(20)
        self.yt.rows = after
        self.poll(20)
        self.poll(100)
        self.yt.rows = after[1:3] + after[6:]
        self.poll(100)
        self.poll(300)
        self.assertEqual(self.names(), ["a", "o5"])

    def test_switching_accounts_starts_fresh_and_returning_catches_nothing_twice(self):
        self.play("a")
        self.poll(20)
        mine = self.yt.rows
        self.yt.account, self.yt.rows = "Kai 12345678", [row(f"b{i}") for i in range(50)]
        self.poll(200)
        self.play("new")
        self.poll(20)
        self.poll(150)
        self.assertEqual(self.names(), ["new"])
        self.yt.account, self.yt.rows = "Kai", mine
        self.poll(20)
        self.poll(200)
        self.assertEqual(self.names(), ["new"])

    def test_catches_up_after_being_off(self):
        self.yt.rows = [row("t1"), row("y2", "Yesterday"), row("y1", "Yesterday")] + [row(r["videoId"], "This week") for r in self.old]
        self.poll(2 * 86400)
        self.assertEqual(self.names(), ["y1", "y2", "t1"])
        midnight = 36 * 3600
        self.assertTrue(12 * 3600 <= self.played[0][1] < self.played[1][1] < midnight <= self.played[2][1])
        self.assertEqual(self.shown, [])

    def test_a_short_outage_cannot_hold_more_than_fits(self):
        self.play(*[f"n{i}" for i in range(20)])
        self.poll(1000)
        self.assertEqual(len(self.played), 9)
        self.poll(100)
        self.assertEqual(len(self.played), 10)
        self.assertTrue(all(0 <= at <= 1000 for _, at in self.played))

    def test_a_crash_while_sending_neither_loses_nor_changes_a_play(self):
        self.play("a")
        self.poll(20)
        self.now += 150
        self.listener._next = 0
        with self.assertRaises(ValueError):
            self.listener.poll(CFG, lambda i, at: (_ for _ in ()).throw(ValueError()), lambda i, at: None)
        self.listener = ytlisten.Listener(self.yt, clock=lambda: self.now)
        self.poll(20)
        self.assertEqual(self.played, [("a", 10)])

    def test_podcasts_are_ignored_and_missing_lengths_are_looked_up(self):
        self.play("pod", videoType="MUSIC_VIDEO_TYPE_PODCAST_EPISODE")
        self.poll(20)
        self.poll(500)
        self.play("a", length=0)
        self.poll(20)
        self.poll(80)
        self.assertEqual(self.names(), ["a"])

    def test_problems_slow_it_down_and_a_new_sign_in_wakes_it(self):
        self.yt.problem = services.ServiceProblem("signed out")
        with self.assertRaises(services.ServiceProblem):
            self.poll(20)
        self.assertEqual(self.listener._next - self.now, 300)
        calls = self.yt.calls
        self.assertFalse(self.listener.poll(CFG, None, None))
        self.assertEqual(self.yt.calls, calls)
        self.yt.problem = None
        self.assertTrue(self.listener.poll(CFG | {"ytmusic_cookie": "b"}, None, None))

    def test_checks_often_only_while_listening(self):
        self.poll(6000)
        self.assertEqual(self.listener._next - self.now, 90)
        self.play("a")
        self.poll(90)
        self.assertLessEqual(self.listener._next - self.now, 20)


class NameTests(unittest.TestCase):
    def test_names(self):
        def read(title, artists, kind):
            e = ytlisten.entry(row("x", title=title, artists=[{"name": a} for a in artists], videoType="MUSIC_VIDEO_TYPE_" + kind))
            return e["artist"], e["title"]

        self.assertEqual(read("One - Two", ["A", "B", "C"], "ATV"), ("A, B & C", "One - Two"))
        self.assertEqual(read("SZA - Snooze", ["SZA"], "OMV"), ("SZA", "Snooze"))
        self.assertEqual(read("Noah - Blue", ["Some Channel"], "UGC"), ("Noah", "Blue"))
        self.assertEqual(read("Blue", ["NoahVEVO"], "UGC"), ("Noah", "Blue"))
        self.assertFalse(ytlisten.entry(row("x", artists=None))["song"])


class PipelineTests(StorageCase):
    def send(self, source, title, artist, at):
        return pipeline.scrobble(sources.SourceTrack(track=title, artist=artist, source=source, duration=200, played_at=at), {"client_spotify_enabled": "0"}, None, None, None)

    def test_the_same_play_from_two_places_counts_once(self):
        now = int(time.time()) - 5000
        self.send("ytmusic", "Snooze", "SZA", now)
        self.assertTrue(self.send("webscrobbler:youtube music", "Snooze (Official Audio)", "SZA", now + 100)["duplicate"])
        self.assertNotIn("duplicate", self.send("webscrobbler:youtube music", "Snooze", "SZA", now + 205))
        self.assertTrue(self.send("ytmusic", "Snooze", "SZA & Someone", now + 260)["duplicate"])
        self.assertNotIn("duplicate", self.send("ytmusic", "Kill Bill", "SZA", now + 100))
        self.assertEqual(len(storage.plays_between(now - 10, now + 1000)), 3)


class SignInTests(StorageCase):
    def test_history_reports_a_lost_sign_in(self):
        from ytmusicapi.exceptions import YTMusicServerError

        youtube = services.YouTubeMusic()
        signed_out = SimpleNamespace(get_history=unittest.mock.Mock(side_effect=YTMusicServerError("Sign in")), get_account_info=unittest.mock.Mock(side_effect=KeyError("x")))
        with patch.object(youtube, "_open", return_value=signed_out), self.assertRaisesRegex(services.ServiceProblem, "signed you out"):
            youtube.history()

    def test_renewed_sign_in_is_saved(self):
        youtube = services.YouTubeMusic()
        storage.set_config("ytmusic_cookie", "SID=1; __Secure-3PAPISID=k; SIDCC=old")
        storage.set_config("ytmusic_brand", "12345678")
        jar = [SimpleNamespace(name="SIDCC", value="new"), SimpleNamespace(name="OTHER", value="z"), SimpleNamespace(name="SID", value="EXPIRED")]
        with patch.object(youtube, "_open", return_value=SimpleNamespace(_session=SimpleNamespace(cookies=jar))) as opened:
            youtube._keep_signed_in(youtube._yt())
            self.assertEqual(opened.call_args.args[2], "12345678")
        self.assertEqual(storage.get_config("ytmusic_cookie"), "SID=1; __Secure-3PAPISID=k; SIDCC=new")

    COOKIE = "SID=1; __Secure-3PAPISID=k; __Secure-1PSIDTS=old; SIDCC=old"

    def google(self, *answers):
        self.asked = []
        left = list(answers)

        def request(method, url, headers, timeout, allow_redirects, **more):
            self.assertTrue(url.startswith("https://accounts.youtube.com/"))
            self.assertFalse(allow_redirects)
            self.asked.append((method, url.rsplit("/", 1)[1], headers["Cookie"], more.get("data")))
            status, text, fresh = left.pop(0)
            return SimpleNamespace(status_code=status, text=text, cookies=[SimpleNamespace(name=n, value=v, domain=d) for n, v, d in fresh])

        return patch("services.requests.request", request)

    PAGE = (200, "<script>init('-123', 0.0, 1.0, 0.0, 600.0)</script>", [])
    DONE = (200, ")]}'\n[[\"identity.hfcr\",600],[\"di\",9]]", [("__Secure-1PSIDTS", "new", ".youtube.com"), ("__Secure-3PSIDTS", "new3", ".youtube.com"), ("NID", "x", ".google.com"), ("SIDCC", "EXPIRED", ".youtube.com")])

    def test_the_sign_in_is_renewed_and_saved(self):
        youtube = services.YouTubeMusic()
        storage.set_config("ytmusic_cookie", self.COOKIE)
        with self.google(self.PAGE, self.DONE):
            self.assertTrue(youtube.renew())
            self.assertFalse(youtube.renew())
        self.assertEqual([(m, p.split("?")[0], d) for m, p, _, d in self.asked], [("GET", "RotateCookiesPage", None), ("POST", "RotateCookies", '[null, "-123", 1, null]')])
        kept = storage.get_config("ytmusic_cookie")
        self.assertEqual(kept, "SID=1; __Secure-3PAPISID=k; __Secure-1PSIDTS=new; SIDCC=old; __Secure-3PSIDTS=new3")
        self.assertIn("__Secure-1PSIDTS=new;", youtube._yt().base_headers["cookie"])
        youtube._renew_next = 0
        with self.google(self.PAGE, self.DONE):
            youtube.renew()
        self.assertIn("__Secure-1PSIDTS=new;", self.asked[0][2])

    def test_renewed_right_after_signing_in(self):
        youtube = services.YouTubeMusic()
        with self.google(self.PAGE, self.DONE), patch("ytmusicapi.YTMusic.get_account_info", lambda yt: {"accountName": "Ben"}):
            self.assertEqual(youtube.sign_in(f"cookie: {self.COOKIE}"), "Ben")
        self.assertIn("__Secure-1PSIDTS=new;", storage.get_config("ytmusic_cookie"))

    def test_trouble_renewing_never_breaks_the_sign_in(self):
        for answers in ([(401, "", [])], [(200, "something else", [])], [self.PAGE, (429, "", [])]):
            youtube = services.YouTubeMusic()
            storage.set_config("ytmusic_cookie", self.COOKIE)
            with self.google(*answers):
                self.assertFalse(youtube.renew())
            self.assertEqual(storage.get_config("ytmusic_cookie"), self.COOKIE)
        youtube = services.YouTubeMusic()
        with patch("services.requests.request", side_effect=services.requests.ConnectionError("offline")):
            self.assertFalse(youtube.renew())
        self.assertEqual(storage.get_config("ytmusic_cookie"), self.COOKIE)
        early = (200, self.PAGE[1], [("__Secure-1PSIDTS", "early", ".youtube.com")])
        youtube = services.YouTubeMusic()
        with self.google(early, (500, "", [])):
            youtube.renew()
        self.assertIn("__Secure-1PSIDTS=early;", storage.get_config("ytmusic_cookie"))

    def test_signing_in_again_while_renewing_keeps_the_new_sign_in(self):
        youtube = services.YouTubeMusic()
        storage.set_config("ytmusic_cookie", self.COOKIE)
        other = self.COOKIE.replace("SID=1", "SID=2")
        real = youtube._ask_for_new

        def meanwhile(cookie, fresh):
            storage.set_config("ytmusic_cookie", other)
            return real(cookie, fresh)

        with self.google(self.PAGE, self.DONE), patch.object(youtube, "_ask_for_new", meanwhile):
            self.assertFalse(youtube.renew())
        self.assertEqual(storage.get_config("ytmusic_cookie"), other)

    def test_everyone_connected_is_kept_signed_in(self):
        youtube = services.YouTubeMusic()
        with patch.object(transfer, "available", lambda: {"ytmusic": youtube}), patch.object(youtube, "renew") as renew:
            transfer.keep_signed_in()
            renew.assert_not_called()
            storage.set_config("ytmusic_cookie", self.COOKIE)
            transfer.keep_signed_in()
            renew.assert_called_once()

    def test_brand_account_is_used_for_every_request(self):
        youtube = services.YouTubeMusic()
        brand = "101234161234936123473"
        bash = f"curl 'https://music.youtube.com/youtubei/v1/browse' -b 'SID=1; __Secure-3PAPISID=k/v' -H 'x-goog-authuser: 1' -H 'X-Goog-PageId: {brand}' --data-raw '{{}}'"
        windows = f'curl ^"https://music.youtube.com/^" ^\n  -b ^"SID=1; P=a^%^3D; __Secure-3PAPISID=k/v^" ^\n  -H ^"x-goog-authuser: 1^" ^\n  -H ^"x-goog-pageid: {brand}^"'
        body = "cookie: __Secure-3PAPISID=k/v\n" + '{"context":{"user":{"onBehalfOfUser":"' + brand + '"}}}'
        self.assertEqual(youtube.read_sign_in(bash), ("SID=1; __Secure-3PAPISID=k/v", "1", brand))
        self.assertEqual(youtube.read_sign_in(windows), ("SID=1; P=a%3D; __Secure-3PAPISID=k/v", "1", brand))
        self.assertEqual(youtube.read_sign_in(body)[2], brand)
        sent = []

        def post(session, url, **kwargs):
            if kwargs.get("json"):
                sent.append(kwargs)
            return SimpleNamespace(status_code=200, text=json.dumps({"ok": 1}))

        with patch("requests.Session.request", lambda session, method, url, **kwargs: post(session, url, **kwargs)):
            with patch("ytmusicapi.YTMusic.get_account_info", lambda yt: yt._send_request("account/account_menu", {}) and {"accountName": "Night Radio", "channelHandle": "@night"}):
                self.assertEqual(youtube.sign_in(bash), "Night Radio (@night)")
            youtube._yt()._send_request("browse", {})
        self.assertEqual(len(sent), 2)
        for request in sent:
            self.assertEqual(request["headers"]["x-goog-pageid"], brand)
            self.assertEqual(request["headers"]["x-goog-authuser"], "1")
            self.assertEqual(request["json"]["context"]["user"]["onBehalfOfUser"], brand)
        with patch.object(youtube, "_open", return_value=SimpleNamespace(get_account_info=lambda: {"accountName": "Kai"})) as opened:
            youtube.sign_in("cookie: SID=1; __Secure-3PAPISID=k/v")
            youtube._yt()
        self.assertEqual(opened.call_args.args[2], "")


class RouteTests(StorageCase):
    def test_connect_switch_and_scrobble(self):
        client = app.app.test_client()
        storage.set_config("client_spotify_enabled", "0")
        with client.session_transaction() as s:
            s["csrf_token"] = "t"
        client.environ_base["HTTP_X_CSRF_TOKEN"] = "t"
        self.assertEqual(client.post("/api/ytmusic/connect", json={}).status_code, 401)
        user = storage.create_user("boss", "longpassword1", role="admin")
        with client.session_transaction() as s:
            s.update(authed=True, user_id=user["id"], session_version=user.get("session_version", 1), csrf_token="t")
        self.assertEqual(client.post("/api/ytmusic/scrobbling", json={"on": True}).status_code, 400)
        youtube = app.transfer.service("ytmusic")
        fake = SimpleNamespace(get_account_info=lambda: {"accountName": "Kai"}, get_history=lambda: [row("a")], _session=SimpleNamespace(cookies=[]))
        with patch.object(youtube, "_open", return_value=fake):
            got = client.post("/api/ytmusic/connect", json={"sign_in": "cookie: __Secure-3PAPISID=k; SID=1"}).get_json()
            self.assertEqual((got["ok"], got["account"], got["latest"]), (True, "Kai", "Song a by Artist a"))
            self.assertIn("ytmusic", [name for name, _ in app._active_pollers(storage.get_all_config())])
            fake.get_history = lambda: [row("b", length=40), row("a")]
            app._poll_ytmusic(storage.get_all_config())
            fake.get_history = lambda: [row("c", length=40), row("b", length=40), row("a")]
            state = json.loads(storage.get_source_state("ytmusic"))
            state["at"] -= 100
            storage.set_source_state("ytmusic", json.dumps(state))
            app._ytmusic_listener.wake()
            app._poll_ytmusic(storage.get_all_config())
        source = next(s for s in client.get("/api/pipeline/overview").get_json()["sources"] if s["id"] == "ytmusic")
        self.assertTrue(source["enabled"] and source["configured"] and not source["note"])
        self.assertIn("c", pipeline.get_listening()["track"])
        self.assertTrue(client.post("/api/ytmusic/scrobbling", json={"on": False}).get_json()["ok"])
        self.assertNotIn("ytmusic", [name for name, _ in app._active_pollers(storage.get_all_config())])
        self.assertEqual(storage.get_source_state("ytmusic") != "", True)


if __name__ == "__main__":
    unittest.main()
