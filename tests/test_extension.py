import json
import re
import shutil
import subprocess
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import backups
import hosted
import people
import pipeline
import security
import storage
import ytlisten
from test_import import StorageCase

HERE = Path(__file__).resolve().parent.parent
ME, OTHER = "a" * 64, "b" * 64


def song(ref, day="Today", seconds=200, **extra):
    return {"id": ref, "title": f"Song {ref}", "artists": [f"Artist {ref}"], "album": "", "cover": "https://example.com/a.jpg", "seconds": seconds, "kind": "MUSIC_VIDEO_TYPE_ATV", "day": day} | extra


class ExtensionTests(StorageCase):
    def setUp(self):
        super().setUp()
        storage.set_config("client_spotify_enabled", "0")
        user = storage.create_user("boss", "longpassword1", role="admin")
        self.page = app.app.test_client()
        with self.page.session_transaction() as s:
            s.update(authed=True, user_id=user["id"], session_version=user.get("session_version", 1), csrf_token="t")
        self.page.environ_base["HTTP_X_CSRF_TOKEN"] = "t"
        self.browser = app.app.test_client()
        self.token = self.page.post("/api/extension/connect").get_json()["token"]
        app._ytmusic_listener.forget()
        self.old = [song(f"o{i}", day="Yesterday") for i in range(30)]

    def send(self, token=None, **body):
        return self.browser.post("/api/extension/ytmusic", json={"account": ME, "start": True, **body}, headers={"Authorization": f"Bearer {token or self.token}"})

    def later(self, seconds):
        state = json.loads(storage.get_source_state("ytmusic"))
        state["at"] -= seconds
        state["changed"] -= seconds
        if state["now"]:
            state["now"]["start"] -= seconds
        storage.set_source_state("ytmusic", json.dumps(state))

    def plays(self):
        with storage.connect_db() as conn:
            return [r["track"] for r in conn.execute("SELECT track FROM plays ORDER BY id")]

    def test_connecting_needs_a_sign_in_and_gives_a_narrow_key(self):
        self.assertEqual(self.browser.post("/api/extension/connect").status_code, 401)
        self.assertEqual(self.page.post("/api/extension/connect").get_json()["token"], self.token)
        self.assertNotEqual(self.token, storage.get_config("webhook_token"))
        self.assertEqual(self.browser.post("/api/scrobble", json={"track": "A", "artist": "B"}, headers={"Authorization": f"Bearer {self.token}"}).status_code, 401)
        self.assertEqual(self.send(token=storage.get_config("webhook_token"), songs=self.old).status_code, 401)
        self.assertEqual(self.send(token="nope", songs=self.old).status_code, 401)
        self.assertIn("extension_token", security.SENSITIVE_KEYS)
        with storage.connect_db() as conn:
            self.assertNotIn(self.token, conn.execute("SELECT value FROM config WHERE key = 'extension_token'").fetchone()[0])

    def test_plays_from_any_device_count_once(self):
        first = self.send(songs=self.old).get_json()
        self.assertEqual((first["ok"], first["kept"], self.plays()), (True, True, []))
        self.assertLess(first["next"], 60)
        self.later(60)
        self.assertTrue(self.send(songs=[song("a"), *self.old]).get_json()["kept"])
        self.assertEqual(pipeline.get_listening()["track"], "Song a")
        self.assertEqual(self.plays(), [])
        self.later(130)
        got = self.send(same=True).get_json()
        self.assertEqual((got["kept"], got["added"], self.plays()), (True, 1, ["Song a"]))
        self.assertEqual(self.send(same=True).get_json()["added"], 0)
        self.assertEqual(self.send(songs=[song("a"), *self.old]).get_json()["added"], 0)
        self.assertGreaterEqual(got["next"], 30)

    def test_catches_up_after_the_browser_was_closed(self):
        self.send(songs=self.old)
        self.later(6 * 3600)
        midnight = int(time.time()) - 5 * 3600
        self.send(songs=[song("c"), song("b"), song("a"), *self.old], midnight=midnight)
        self.assertEqual(self.plays(), ["Song a", "Song b", "Song c"])
        self.later(300)
        self.send(same=True)
        self.assertEqual(self.plays(), ["Song a", "Song b", "Song c"])

    def test_the_persons_own_midnight_is_used(self):
        now = time.time()
        item = {"id": "a", "day": "Today", "duration": 200, "song": True}
        start = ytlisten.place([item], now - 50_000, now, None, {}, now - 400)[0][1]
        self.assertGreaterEqual(start, now - 400)
        for wrong in (int(now) + 9000, 5, -1, "soon", True):
            self.assertEqual(self.send(songs=self.old, midnight=wrong).status_code, 200)

    def test_another_account_is_refused_until_chosen(self):
        self.send(songs=self.old)
        self.assertEqual(self.send(account=OTHER, songs=[song("x"), *self.old]).status_code, 409)
        self.assertEqual(self.send(account=OTHER, same=True).status_code, 409)
        self.assertTrue(self.send(account=OTHER, songs=[song("x")], switch=True).get_json()["kept"])
        self.assertEqual(self.send(songs=self.old).status_code, 409)
        self.assertEqual(self.plays(), [])

    def test_asks_for_the_whole_list_when_it_has_none(self):
        self.assertEqual(self.send(songs=self.old, start=False).status_code, 410)
        self.assertFalse(app._reads_in_browser())
        self.assertFalse(self.send(same=True).get_json()["kept"])
        self.send(songs=self.old)
        storage.set_source_state("ytmusic", "")
        self.assertFalse(self.send(same=True).get_json()["kept"])

    def test_an_empty_history_can_fill_up(self):
        self.assertEqual(self.send(songs=[]).status_code, 200)
        self.assertEqual(self.send(songs=[song("a")]).status_code, 200)
        self.assertEqual(self.send(songs=[song("b"), song("a")]).status_code, 200)

    def test_odd_input_is_refused_or_tidied(self):
        for body in ({"account": "x", "songs": []}, {"songs": "x"}, {}, {"account": None, "songs": []}):
            self.assertEqual(self.send(**body).status_code, 400)
        rows = ytlisten.from_browser([None, 5, {"id": 7, "title": ["x"], "artists": "y", "cover": "javascript:1", "seconds": -4}, song("a", title="T" * 900, seconds=True)] + [song(str(i)) for i in range(400)])
        self.assertLessEqual(len(rows), ytlisten.KEEP)
        self.assertEqual((rows[0]["song"], rows[0]["artwork"], rows[0]["duration"], len(rows[1]["title"])), (False, "", 0, 300))
        self.assertEqual(self.browser.post("/api/extension/ytmusic", data="[1]", content_type="application/json", headers={"Authorization": f"Bearer {self.token}"}).status_code, 400)

    def test_only_one_way_reads_at_a_time(self):
        storage.set_config("ytmusic_cookie", "c")
        storage.set_config("ytmusic_scrobble", "1")
        self.send(songs=self.old)
        self.assertEqual(storage.get_config("ytmusic_scrobble"), "0")
        source = next(s for s in self.page.get("/api/pipeline/overview").get_json()["sources"] if s["id"] == "ytmusic")
        self.assertTrue(source["browser"] and source["enabled"] and source["configured"] and not source["note"])
        self.later(3 * 86400)
        source = next(s for s in self.page.get("/api/pipeline/overview").get_json()["sources"] if s["id"] == "ytmusic")
        self.assertIn("3 days ago", source["note"])
        app._ytmusic_scrobbling(True)
        self.assertFalse(app._reads_in_browser())
        self.assertEqual(self.send(songs=self.old, start=False).status_code, 410)

    def test_leaving_from_either_side_ends_the_key(self):
        self.send(songs=self.old)
        self.assertEqual(self.browser.post("/api/extension/leave", headers={"Authorization": f"Bearer {self.token}"}).status_code, 200)
        self.assertEqual((self.send(songs=self.old).status_code, app._reads_in_browser(), storage.get_source_state("ytmusic")), (401, False, ""))
        fresh = self.page.post("/api/extension/connect").get_json()["token"]
        self.assertNotEqual(fresh, self.token)
        self.assertEqual(self.send(token=fresh, songs=self.old).status_code, 200)
        self.assertTrue(self.page.post("/api/extension/disconnect").get_json()["ok"])
        self.assertEqual(self.send(token=fresh, songs=self.old).status_code, 401)

    def web(self, *plays, token=None):
        return self.browser.post("/api/extension/web", json={"plays": list(plays)}, headers={"Authorization": f"Bearer {token or self.token}"})

    @staticmethod
    def heard(title="Nikes", artist="Frank Ocean", site="spotify", event="played", seconds=314, ago=200, **extra):
        return {"title": title, "artist": artist, "site": site, "event": event, "seconds": seconds, "started": int(time.time()) - ago, "album": "Blonde", "cover": "https://e.com/a.jpg"} | extra

    def test_web_players_scrobble_once(self):
        got = self.web(self.heard(event="playing")).get_json()
        self.assertEqual((got["added"], got["rule"]), (0, {"percent": 50, "cap": 240}))
        listening = pipeline.get_listening()
        self.assertEqual((listening["track"], listening["source"]), ("Nikes", "web:spotify"))
        self.assertLess(abs(time.time() - listening["started_at"] - 200), 5)
        play = self.heard()
        self.assertEqual([self.web(play).get_json()["added"] for _ in range(2)], [1, 0])
        self.assertEqual(self.web(play, token="x").status_code, 401)
        self.assertEqual(self.plays(), ["Nikes"])

    def test_the_same_play_from_web_and_elsewhere_counts_once(self):
        self.send(songs=self.old)
        self.later(250)
        self.send(songs=[song("a"), *self.old])
        self.later(150)
        self.send(same=True)
        with storage.connect_db() as conn:
            at = conn.execute("SELECT played_at FROM plays").fetchone()[0]
        self.assertEqual(self.web(self.heard(title="Song a (Official Video)", artist="Artist a", site="youtube", started=at + 10)).get_json()["added"], 0)
        self.assertEqual(self.web(self.heard(title="Song a (Official Video)", artist="Artist a", site="youtube", started=at + 900)).get_json()["added"], 0 if at + 900 > time.time() + 60 else 1)

    def test_web_names_are_tidied_and_odd_plays_ignored(self):
        self.web(
            self.heard(title="SZA - Snooze (Official Video)", artist="SZAVEVO", site="youtube"), self.heard(title="Flume - Say It", artist="futureclassic", site="soundcloud", ago=900),
            self.heard(title="Preview", seconds=30), self.heard(site="elsewhere"), self.heard(title=5), self.heard(artist=""), self.heard(seconds="x", title="No Length", started=True, cover="javascript:1"), None, 7,
        )
        with storage.connect_db() as conn:
            rows = [tuple(r) for r in conn.execute("SELECT artist, track, source, artwork FROM plays ORDER BY id")]
        self.assertEqual([r[0] for r in rows], ["SZA", "Flume", "Frank Ocean"])
        self.assertTrue(rows[0][1].startswith("Snooze"))
        self.assertEqual((rows[1][1:3], rows[2][3]), (("Say It", "web:soundcloud"), ""))
        for bad in ({"plays": "x"}, {"plays": [{}] * 51}, [], {}):
            self.assertEqual(self.browser.post("/api/extension/web", json=bad, headers={"Authorization": f"Bearer {self.token}"}).status_code, 400)

    def test_turning_off_youtube_music_keeps_web_players(self):
        self.send(songs=self.old)
        self.page.post("/api/extension/disconnect", json={"only": "ytmusic"})
        self.assertEqual(self.send(songs=self.old, start=False).status_code, 410)
        self.assertEqual(self.web(self.heard()).get_json()["added"], 1)

    def test_restoring_does_not_invent_a_key(self):
        storage.set_config("extension_token", "")
        backups._fresh_tokens()
        self.assertEqual(storage.get_config("extension_token"), "")

    def test_works_when_hosted(self):
        with patch.dict("os.environ", {"NOWHEARD_HOSTED": "1"}):
            self.assertFalse(hosted.closed("/api/extension/ytmusic"))
            for store in people._stores:
                store.pop(people.MAIN, None)
                self.addCleanup(store.pop, people.MAIN, None)
            self.assertEqual(self.send(songs=self.old).status_code, 200)
            self.assertTrue(app._reads_in_browser())


class HomeServerTests(StorageCase):
    def setUp(self):
        super().setUp()
        storage.set_config("client_spotify_enabled", "0")
        self.token = storage.get_config("webhook_token")
        self.client = app.app.test_client()

    def plays(self):
        with storage.connect_db() as conn:
            return [(r["track"], r["artist"], r["source"]) for r in conn.execute("SELECT track, artist, source FROM plays ORDER BY id")]

    def test_jellyfin_sends_plain_text(self):
        for hosted_on in ("", "1"):
            with patch.dict("os.environ", {"NOWHEARD_HOSTED": hosted_on}):
                name = f'Say \\"Hi{hosted_on}\\"'
                base = {"ItemType": "Audio", "Name": name, "Artist": "Cher", "Album": "Believe", "ItemId": f"i{hosted_on}", "RunTimeTicks": 2_000_000_000, "DeviceId": "d", "NotificationUsername": "kai"}
                for more in ({"NotificationType": "PlaybackStart", "PlaybackPositionTicks": 0}, {"NotificationType": "PlaybackStop", "PlaybackPositionTicks": 0, "PlayedToCompletion": True}):
                    got = self.client.post(f"/api/webhook/jellyfin?token={self.token}", data=json.dumps(base | more), content_type="text/plain; charset=utf-8")
                    self.assertTrue(got.get_json()["ok"] and not got.get_json().get("ignored"))
                self.assertEqual(self.plays()[-1], (f'Say "Hi{hosted_on}"', "Cher", "jellyfin"))
        self.assertEqual(self.client.post(f"/api/webhook/jellyfin?token={self.token}", data="[1]", content_type="text/plain").status_code, 400)

    def test_navidrome_sends_through_its_listenbrainz_setting(self):
        with patch.dict("os.environ", {"NOWHEARD_HOSTED": "1"}):
            headers = {"Authorization": f"Token {self.token}"}
            self.assertTrue(self.client.get("/1/validate-token", headers=headers).get_json()["valid"])
            about = {"artist_name": "Cher", "track_name": "Believe", "release_name": "Believe", "additional_info": {"submission_client": "navidrome", "duration_ms": 239000}}
            self.client.post("/1/submit-listens", json={"listen_type": "playing_now", "payload": [{"track_metadata": about}]}, headers=headers)
            self.assertEqual(pipeline.get_listening()["track"], "Believe")
            self.assertEqual(self.client.post("/1/submit-listens", json={"listen_type": "single", "payload": [{"listened_at": int(time.time()) - 200, "track_metadata": about}]}, headers=headers).status_code, 200)
        self.assertEqual(self.plays(), [("Believe", "Cher", "endpoint:navidrome")])


@unittest.skipUnless(shutil.which("node"), "needs node")
class TrackerTests(unittest.TestCase):
    def run_steps(self, steps, rule=None):
        code = """const {Tracker}=require(process.argv[1]);const out=[];const t=new Tracker((s)=>out.push([s.event,s.title,s.seconds]));const [steps,rule]=JSON.parse(process.argv[2]);if(rule)t.rule=rule;let now=1e12;
        for(const [look,count,move] of steps){let p=look.position;for(let i=0;i<count;i++){now+=1000;t.feed({album:'',cover:'',seconds:200,playing:true,skip:false,artist:'A',...look,position:p==null?null:p},now);if(p!=null&&move!==false)p++}}console.log(JSON.stringify(out))"""
        done = subprocess.run(["node", "-e", code, str(HERE / "extension/listen.js"), json.dumps([steps, rule])], capture_output=True, text=True, timeout=20)
        self.assertEqual(done.stderr, "")
        return json.loads(done.stdout)

    def names(self, *args, **kwargs):
        return [(e, t) for e, t, _ in self.run_steps(*args, **kwargs)]

    def test_counts_halfway_once(self):
        self.assertEqual(self.names([[{"title": "x", "position": 0}, 98]]), [("playing", "x")])
        self.assertEqual(self.names([[{"title": "x", "position": 0}, 190]]), [("playing", "x"), ("played", "x")])

    def test_pauses_skips_and_ads_do_not_count(self):
        self.assertEqual(self.names([[{"title": "x", "position": 0}, 60], [{"title": "x", "playing": False, "position": 60}, 500, False], [{"title": "ad", "skip": True}, 60], [{"title": "x", "position": 60}, 30]]), [("playing", "x")])
        self.assertEqual(self.names([[{"title": "x", "position": 0}, 50], [{"title": "y", "position": 0}, 2], [{"title": "z", "position": 0}, 110]]), [("playing", "x"), ("playing", "z"), ("played", "z")])
        self.assertEqual(self.names([[{"title": "x", "playing": False}, 300]]), [])

    def test_repeats_count_again(self):
        once = [{"title": "x", "position": 0}, 198]
        self.assertEqual(self.names([once, once]).count(("played", "x")), 2)
        self.assertEqual(self.names([[{"title": "x"}, 430]]).count(("played", "x")), 2)
        self.assertEqual(self.names([once, [{"title": "x", "position": 100}, 60]]).count(("played", "x")), 1)

    def test_previews_long_songs_and_own_limits(self):
        self.assertEqual(self.names([[{"title": "x", "seconds": 30, "position": 0}, 30]]), [("playing", "x")])
        self.assertEqual(self.names([[{"title": "x", "seconds": 3000, "position": 0}, 235]]), [("playing", "x")])
        self.assertIn(("played", "x"), self.names([[{"title": "x", "seconds": 3000, "position": 0}, 245]]))
        self.assertIn(("played", "x"), self.names([[{"title": "x", "position": 0}, 25]], rule={"percent": 10, "cap": 240}))

    def test_sites_are_matched_exactly(self):
        code = "const {siteAt}=require(process.argv[1]);console.log(JSON.stringify(process.argv.slice(2).map(u=>siteAt(u)?.id||null)))"
        urls = ["https://open.spotify.com/x", "https://c418.bandcamp.com/a", "https://bandcamp.com/", "https://evilbandcamp.com/", "http://open.spotify.com/", "https://music.youtube.com/", "https://www.youtube.com/watch", "https://listen.tidal.com/", "nope"]
        done = subprocess.run(["node", "-e", code, str(HERE / "extension/sites.js"), *urls], capture_output=True, text=True, timeout=20)
        self.assertEqual(json.loads(done.stdout), ["spotify", "bandcamp", "bandcamp", None, None, None, "youtube", "tidal", None])


@unittest.skipUnless(shutil.which("node"), "needs node")
class PageTests(unittest.TestCase):
    def read(self, html):
        code = "const r=require(process.argv[1]);let t='';process.stdin.on('data',c=>t+=c).on('end',()=>{try{console.log(JSON.stringify(r.readPage(t)))}catch(e){console.log(JSON.stringify({error:e.message}))}})"
        done = subprocess.run(["node", "-e", code, str(HERE / "extension/read.js")], input=html, capture_output=True, text=True, timeout=20)
        return json.loads(done.stdout)

    @staticmethod
    def row(ref, title, artist):
        return {"musicResponsiveListItemRenderer": {
            "overlay": {"musicItemThumbnailOverlayRenderer": {"content": {"musicPlayButtonRenderer": {"playNavigationEndpoint": {"watchEndpoint": {"videoId": ref}}}}}},
            "flexColumns": [{"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": runs}}} for runs in (
                [{"text": title, "navigationEndpoint": {"watchEndpoint": {"videoId": ref}}}],
                [{"text": artist, "navigationEndpoint": {"browseEndpoint": {"browseEndpointContextSupportedConfigs": {"browseEndpointContextMusicConfig": {"pageType": "MUSIC_PAGE_TYPE_ARTIST"}}}}}],
            )],
            "fixedColumns": [{"musicResponsiveListItemFixedColumnRenderer": {"text": {"runs": [{"text": "3:21"}]}}}],
        }}

    def page(self, shelves, language="en", signed_in="true"):
        data = {"contents": {"singleColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {"content": {"sectionListRenderer": {"contents": [
            {"musicShelfRenderer": {"title": {"runs": [{"text": label}]}, "contents": rows}} for label, rows in shelves]}}}}]}}}
        packed = re.sub(r"[^A-Za-z0-9 .,:_]", lambda m: {"\\": "\\\\"}.get(m[0], "".join(f"\\x{b:02x}" if b < 128 else "" for b in m[0].encode()) or m[0]), json.dumps(data, ensure_ascii=False))
        return (f'<script>ytcfg.set({{"LOGGED_IN":{signed_in},"HL":"{language}","DATASYNC_ID":"123||"}});'
                f"initialData.push({{path: '\\/guide', params: JSON.parse('\\x7b\\x7d'), data: '\\x7b\\x7d'}});"
                f"initialData.push({{path: '\\/browse', params: JSON.parse('\\x7b\\x22browseId\\x22:\\x22FEmusic_history\\x22\\x7d'), data: '{packed}'}});</script>")

    def test_reads_songs_days_and_odd_characters(self):
        got = self.read(self.page([("Today", [self.row("a", 'Say "Hi" \\ it\'s <b>', "Beyoncé")]), ("Yesterday", [self.row("b", "夜に駆ける", "YOASOBI")])]))
        self.assertEqual([(s["id"], s["title"], s["artists"], s["seconds"], s["day"]) for s in got["songs"]], [("a", 'Say "Hi" \\ it\'s <b>', ["Beyoncé"], 201, "Today"), ("b", "夜に駆ける", ["YOASOBI"], 201, "Yesterday")])
        self.assertEqual(got["who"], "123||")

    def test_understands_other_languages(self):
        got = self.read(self.page([("Heute", [self.row("a", "A", "B")]), ("Gestern", [self.row("b", "A", "B")]), ("Letzte Woche", [self.row("c", "A", "B")])], language="de"))
        self.assertEqual([s["day"] for s in got["songs"]], ["Today", "Yesterday", "Letzte Woche"])

    def test_says_when_signed_out_or_changed(self):
        self.assertFalse(self.read(self.page([], signed_in="false"))["signedIn"])
        self.assertEqual(self.read("<html></html>"), {"error": "settings"})
        self.assertEqual(self.read('"LOGGED_IN":true,"DATASYNC_ID":"1||"'), {"error": "page"})
        self.assertEqual(self.read(self.page([]))["songs"], [])

    def test_each_browser_gets_its_own_manifest(self):
        from tools import build_extension

        chrome, firefox = build_extension.manifest("chrome"), build_extension.manifest("firefox")
        self.assertEqual(chrome["background"], {"service_worker": "background.js"})
        self.assertNotIn("browser_specific_settings", chrome)
        self.assertEqual(firefox["background"], {"scripts": ["read.js", "sites.js", "background.js"]})
        self.assertEqual(chrome["version"], firefox["version"])

    def test_asks_for_little(self):
        manifest = json.loads((HERE / "extension/manifest.json").read_text())
        self.assertEqual(manifest["host_permissions"], ["https://music.youtube.com/*"])
        self.assertNotIn("cookies", manifest["permissions"])
        for f in (HERE / "extension").glob("*.js"):
            self.assertNotIn("cookie", f.read_text().lower())


if __name__ == "__main__":
    unittest.main()
