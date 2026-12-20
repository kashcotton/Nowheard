import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import app
import pipeline
import sources
import storage


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.wall = start
        self.mono = 1000.0

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono


def _session(track, artist="Frank Ocean", position=None, duration=200, session="s1", playing=True, event=""):
    return sources.SourceTrack(
        track=track,
        artist=artist,
        source="plex",
        dedupe_key=f"plex:{track}",
        duration=duration,
        position=position,
        session=session,
        playing=playing,
        event=event,
    )


class ScrobblerTestBase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db_patch = patch.object(storage, "DB_PATH", Path(folder.name) / "test.db")
        db_patch.start()
        self.addCleanup(db_patch.stop)
        storage.db_init()
        storage.set_config("spotify_sp_dc", "test")
        self.cfg = dict(storage.get_all_config())


class PlayTrackerTests(ScrobblerTestBase):
    def test_threshold_and_single_now_playing(self):
        clock = FakeClock()
        tracker = pipeline.PlayTracker(clock=clock.time, mono=clock.monotonic)
        actions = tracker.update("plex", [_session("Nights", position=0)], self.cfg)
        self.assertEqual([a[0] for a in actions], ["now_playing"])

        for pos in (30, 60, 90):
            clock.advance(30)
            self.assertEqual(tracker.update("plex", [_session("Nights", position=pos)], self.cfg), [])

        clock.advance(15)
        actions = tracker.update("plex", [_session("Nights", position=105)], self.cfg)
        self.assertEqual([a[0] for a in actions], ["scrobble"])
        self.assertEqual(actions[0][1].played_at, int(clock.wall - 105))

        clock.advance(30)
        self.assertEqual(tracker.update("plex", [_session("Nights", position=135)], self.cfg), [])

    def test_skipped_track_is_not_scrobbled(self):
        clock = FakeClock()
        tracker = pipeline.PlayTracker(clock=clock.time, mono=clock.monotonic)
        tracker.update("plex", [_session("Nights", position=0)], self.cfg)
        clock.advance(20)
        actions = tracker.update("plex", [_session("Ivy", position=0)], self.cfg)
        self.assertEqual([a[0] for a in actions], ["now_playing"])
        self.assertEqual(actions[0][1].track, "Ivy")

    def test_long_track_scrobbles_at_four_minutes(self):
        clock = FakeClock()
        tracker = pipeline.PlayTracker(clock=clock.time, mono=clock.monotonic)
        tracker.update("plex", [_session("Epic", position=0, duration=1200)], self.cfg)
        clock.advance(239)
        self.assertEqual(tracker.update("plex", [_session("Epic", position=239, duration=1200)], self.cfg), [])
        clock.advance(2)
        actions = tracker.update("plex", [_session("Epic", position=241, duration=1200)], self.cfg)
        self.assertEqual([a[0] for a in actions], ["scrobble"])

    def test_short_tracks_never_scrobble(self):
        clock = FakeClock()
        tracker = pipeline.PlayTracker(clock=clock.time, mono=clock.monotonic)
        tracker.update("plex", [_session("Intro", position=0, duration=20)], self.cfg)
        clock.advance(20)
        self.assertEqual(tracker.update("plex", [_session("Intro", position=20, duration=20)], self.cfg), [])

    def test_seek_forward_does_not_count_as_listening_but_position_does(self):
        clock = FakeClock()
        tracker = pipeline.PlayTracker(clock=clock.time, mono=clock.monotonic)
        tracker.update("plex", [_session("Nights", position=0, duration=600)], self.cfg)
        clock.advance(5)
        actions = tracker.update("plex", [_session("Nights", position=250, duration=600)], self.cfg)
        self.assertEqual([a[0] for a in actions], ["scrobble"])

    def test_paused_time_is_not_counted(self):
        clock = FakeClock()
        tracker = pipeline.PlayTracker(clock=clock.time, mono=clock.monotonic)
        item = lambda playing: sources.SourceTrack(
            track="Nights", artist="Frank Ocean", source="subsonic", duration=300, session="p", playing=playing
        )
        tracker.update("subsonic", [item(True)], self.cfg)
        clock.advance(60)
        tracker.update("subsonic", [item(False)], self.cfg)
        clock.advance(600)
        self.assertEqual(tracker.update("subsonic", [item(True)], self.cfg), [])
        clock.advance(60)
        self.assertEqual(tracker.update("subsonic", [item(True)], self.cfg), [])
        clock.advance(40)
        actions = tracker.update("subsonic", [item(True)], self.cfg)
        self.assertEqual([a[0] for a in actions], ["scrobble"])

    def test_sessions_are_independent(self):
        clock = FakeClock()
        tracker = pipeline.PlayTracker(clock=clock.time, mono=clock.monotonic)
        actions = tracker.update(
            "plex",
            [_session("Nights", position=0, session="a"), _session("Ivy", position=0, session="b")],
            self.cfg,
        )
        self.assertEqual(sorted(a[1].track for a in actions), ["Ivy", "Nights"])
        clock.advance(10)
        actions = tracker.update(
            "plex",
            [_session("Nights", position=10, session="a"), _session("Ivy", position=10, session="b")],
            self.cfg,
        )
        self.assertEqual(actions, [])

    def test_session_ending_finalizes_wall_clock_play(self):
        clock = FakeClock()
        tracker = pipeline.PlayTracker(clock=clock.time, mono=clock.monotonic)
        item = sources.SourceTrack(track="Nights", artist="Frank Ocean", source="subsonic", duration=200, session="p")
        tracker.update("subsonic", [item], self.cfg)
        clock.advance(60)
        tracker.update("subsonic", [item], self.cfg)
        clock.advance(60)
        actions = tracker.update("subsonic", [], self.cfg)
        self.assertEqual([a[0] for a in actions], ["scrobble"])

    def test_repeat_play_restarts(self):
        clock = FakeClock()
        tracker = pipeline.PlayTracker(clock=clock.time, mono=clock.monotonic)
        tracker.update("plex", [_session("Nights", position=0)], self.cfg)
        clock.advance(150)
        first = tracker.update("plex", [_session("Nights", position=150)], self.cfg)
        self.assertEqual([a[0] for a in first], ["scrobble"])
        clock.advance(60)
        again = tracker.update("plex", [_session("Nights", position=5)], self.cfg)
        self.assertEqual([a[0] for a in again], ["now_playing"])


class PipelineTests(ScrobblerTestBase):
    def test_nothing_queues_for_spotify_without_a_login(self):
        lfm, lb, mlj = self._clients()
        cfg = {**self.cfg, "spotify_sp_dc": ""}
        self.assertFalse(pipeline.now_playing(_session("Nights"), cfg, lfm, lb, mlj)["queued_spotify"])
        self.assertEqual(storage.queue_stats()["pending"], 0)

    def _clients(self):
        lfm = Mock(spec=sources.LastFmClient)
        lb = Mock(spec=sources.ListenBrainzClient)
        mlj = Mock(spec=sources.MalojaClient)
        lb.submit.return_value = (True, "Submitted", False)
        return lfm, lb, mlj

    def _enable_lb(self):
        storage.set_config("client_listenbrainz_enabled", "1")
        storage.set_config("listenbrainz_token", "tok")
        return storage.get_all_config()

    def test_same_play_from_two_sources_scrobbles_once(self):
        cfg = self._enable_lb()
        lfm, lb, mlj = self._clients()
        ts = 1_700_000_000
        a = pipeline.scrobble(_session("Nights", duration=200), cfg, lfm, lb, mlj, timestamp=ts)
        b = pipeline.scrobble(
            sources.SourceTrack(track="Nights", artist="Frank Ocean", source="jellyfin", duration=200),
            cfg, lfm, lb, mlj, timestamp=ts + 20,
        )
        self.assertFalse(a.get("duplicate"))
        self.assertTrue(b.get("duplicate"))
        self.assertEqual(lb.submit.call_count, 1)
        self.assertEqual(storage.plays_count(), 1)
        self.assertEqual(storage.list_plays()[0]["clients"], {"listenbrainz": "scrobbled"})

    def test_repeat_listen_minutes_later_is_scrobbled(self):
        cfg = self._enable_lb()
        lfm, lb, mlj = self._clients()
        ts = 1_700_000_000
        pipeline.scrobble(_session("Nights", duration=200), cfg, lfm, lb, mlj, timestamp=ts, spotify=False)
        res = pipeline.scrobble(_session("Nights", duration=200), cfg, lfm, lb, mlj, timestamp=ts + 210, spotify=False)
        self.assertFalse(res.get("duplicate"))
        self.assertEqual(lb.submit.call_count, 2)

    def test_retryable_failures_go_to_dlq_and_permanent_ones_do_not(self):
        cfg = self._enable_lb()
        lfm, lb, mlj = self._clients()
        lb.submit.return_value = (False, "HTTP 503", True)
        res = pipeline.scrobble(_session("Nights"), cfg, lfm, lb, mlj, timestamp=1_700_000_000)
        self.assertEqual(res["statuses"], {"listenbrainz": "queued"})
        self.assertEqual(storage.dlq_count(), 1)

        lb.submit.return_value = (False, "HTTP 400: bad", False)
        res = pipeline.scrobble(_session("Ivy"), cfg, lfm, lb, mlj, timestamp=1_700_000_500)
        self.assertEqual(res["statuses"], {"listenbrainz": "failed"})
        self.assertEqual(storage.dlq_count(), 1)

    def test_spotify_dlq_retry_requeues(self):
        lfm, lb, mlj = self._clients()
        dlq_id = storage.dlq_enqueue("spotify", "plex", "Ivy", "Frank Ocean", error="x")
        ok, _ = pipeline.retry_dlq_item(storage.dlq_get(dlq_id), self.cfg, lfm, lb, mlj)
        self.assertTrue(ok)
        self.assertEqual(storage.queue_stats()["pending"], 1)

    def test_now_playing_queues_spotify_once_and_notifies_clients(self):
        cfg = self._enable_lb()
        lfm, lb, mlj = self._clients()
        with patch.object(pipeline, "_pool") as pool:
            res = pipeline.now_playing(_session("Nights"), cfg, lfm, lb, mlj)
            again = pipeline.now_playing(_session("Nights"), cfg, lfm, lb, mlj)
        self.assertTrue(res["queued_spotify"])
        self.assertFalse(again["queued_spotify"])
        self.assertEqual(res["now_playing"], ["listenbrainz"])
        self.assertTrue(pipeline.is_echo("listenbrainz", "Frank Ocean", "Nights"))
        self.assertEqual(pool.return_value.submit.call_count, 2)
        scrob = pipeline.scrobble(_session("Nights"), cfg, lfm, lb, mlj, timestamp=1_700_000_000)
        self.assertFalse(scrob["queued_spotify"])


class ClientTests(ScrobblerTestBase):
    def test_lastfm_ignored_scrobble_is_not_success(self):
        http = Mock()
        empty = Mock()
        empty.raise_for_status = Mock()
        empty.json.return_value = {"recenttracks": {"track": []}}
        http.get.return_value = empty
        post = Mock()
        post.json.return_value = {
            "scrobbles": {
                "@attr": {"accepted": 0, "ignored": 1},
                "scrobble": {"ignoredMessage": {"code": "3", "#text": "Timestamp too old"}},
            }
        }
        http.post.return_value = post
        client = sources.LastFmClient(http=http)
        ok, msg, retry = client.submit_scrobble("k", "s", "sk", "u", "Frank Ocean", "Nights", timestamp=1_600_000_000)
        self.assertFalse(ok)
        self.assertFalse(retry)
        self.assertIn("Timestamp too old", msg)

    def test_lastfm_rate_limit_is_retryable(self):
        http = Mock()
        empty = Mock()
        empty.raise_for_status = Mock()
        empty.json.return_value = {"recenttracks": {"track": []}}
        http.get.return_value = empty
        post = Mock()
        post.json.return_value = {"error": 29, "message": "Rate limit exceeded"}
        http.post.return_value = post
        client = sources.LastFmClient(http=http)
        ok, _, retry = client.submit_scrobble("k", "s", "sk", "u", "Frank Ocean", "Nights")
        self.assertFalse(ok)
        self.assertTrue(retry)

    def test_lastfm_catchup_uses_real_timestamp(self):
        http = Mock()
        resp = Mock()
        resp.raise_for_status = Mock()
        resp.json.return_value = {
            "recenttracks": {
                "track": [{"name": "Ivy", "artist": {"#text": "Frank Ocean"}, "date": {"uts": "1690000000"}}]
            }
        }
        http.get.return_value = resp
        storage.mark_seen("lastfm", ["seed"])
        now_item, history = sources.LastFmClient(http=http).poll_state("k", "u", catchup=True)
        self.assertIsNone(now_item)
        self.assertEqual(history[0].played_at, 1690000000)

    def test_jellyfin_webhook_events(self):
        client = sources.JellyfinSourceClient(http=Mock())
        base = {"Name": "Nights", "Artist": "Frank Ocean", "ItemType": "Audio", "RunTimeTicks": 2_000_000_000}
        start = client.parse_webhook({**base, "NotificationType": "PlaybackStart"})
        stop = client.parse_webhook(
            {**base, "NotificationType": "PlaybackStop", "PlaybackPositionTicks": 50_000_000, "PlayedToCompletion": "True"}
        )
        self.assertEqual(start.event, "play")
        self.assertEqual(stop.event, "stop")
        self.assertEqual(stop.position, 200.0)

    def test_plex_webhook_scrobble_event_has_timestamp(self):
        client = sources.PlexSourceClient(http=Mock())
        st = client.parse_webhook(
            {
                "event": "media.scrobble",
                "Metadata": {"type": "track", "title": "Nights", "grandparentTitle": "Frank Ocean", "duration": 300000, "viewOffset": 270000},
            }
        )
        self.assertEqual(st.event, "scrobble")
        self.assertAlmostEqual(st.played_at, int(__import__("time").time()) - 270, delta=2)
        self.assertIsNone(client.parse_webhook({"event": "media.rate", "Metadata": {"type": "track"}}))


class EndpointTests(ScrobblerTestBase):
    def setUp(self):
        super().setUp()
        self.client = app.app.test_client()
        self.token = storage.get_config("webhook_token")
        app._play_tracker = pipeline.PlayTracker()

    def test_webhooks_no_longer_crash_and_queue_spotify(self):
        plex_payload = {
            "event": "media.play",
            "Player": {"uuid": "p1"},
            "Metadata": {"type": "track", "title": "Nights", "grandparentTitle": "Frank Ocean", "duration": 300000},
        }
        res = self.client.post(f"/api/webhook/plex?token={self.token}", data={"payload": __import__("json").dumps(plex_payload)})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(storage.queue_stats()["pending"], 1)

        jf = {"NotificationType": "PlaybackStart", "Name": "Ivy", "Artist": "Frank Ocean", "ItemType": "Audio", "DeviceId": "d"}
        res = self.client.post(f"/api/webhook/jellyfin?token={self.token}", json=jf)
        self.assertEqual(res.status_code, 200)

        ws = {"eventName": "nowplaying", "data": {"song": {"parsed": {"track": "Solo", "artist": "Frank Ocean"}}}}
        res = self.client.post(f"/api/webhook/webscrobbler?token={self.token}", json=ws)
        self.assertEqual(res.status_code, 200)
        ws["eventName"] = "scrobble"
        res = self.client.post(f"/api/webhook/webscrobbler?token={self.token}", json=ws)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(storage.queue_stats()["pending"], 3)
        self.assertEqual(storage.plays_count(), 1)

    def test_jellyfin_progress_events_do_not_spam_scrobbles(self):
        base = {"Name": "Ivy", "Artist": "Frank Ocean", "ItemType": "Audio", "DeviceId": "d", "RunTimeTicks": 2_000_000_000}
        self.client.post(f"/api/webhook/jellyfin?token={self.token}", json={**base, "NotificationType": "PlaybackStart"})
        for sec in range(10, 200, 10):
            self.client.post(
                f"/api/webhook/jellyfin?token={self.token}",
                json={**base, "NotificationType": "PlaybackProgress", "PlaybackPositionTicks": sec * 10_000_000},
            )
        self.client.post(
            f"/api/webhook/jellyfin?token={self.token}",
            json={**base, "NotificationType": "PlaybackStop", "PlaybackPositionTicks": 2_000_000_000, "PlayedToCompletion": "True"},
        )
        self.assertEqual(storage.plays_count(), 1)

    def test_listenbrainz_compatible_endpoint(self):
        bad = self.client.get("/1/validate-token", headers={"Authorization": "Token nope"})
        self.assertFalse(bad.json["valid"])
        good = self.client.get("/1/validate-token", headers={"Authorization": f"Token {self.token}"})
        self.assertTrue(good.json["valid"])

        headers = {"Authorization": f"Token {self.token}"}
        np = self.client.post(
            "/1/submit-listens",
            headers=headers,
            json={"listen_type": "playing_now", "payload": [{"track_metadata": {"artist_name": "Frank Ocean", "track_name": "Nights"}}]},
        )
        self.assertEqual(np.status_code, 200)
        self.assertEqual(storage.queue_stats()["pending"], 1)

        single = self.client.post(
            "/apis/listenbrainz/1/submit-listens",
            headers=headers,
            json={
                "listen_type": "import",
                "payload": [
                    {"listened_at": 1_700_000_000, "track_metadata": {"artist_name": "Frank Ocean", "track_name": "Nights"}},
                    {"listened_at": 1_700_000_300, "track_metadata": {"artist_name": "Frank Ocean", "track_name": "Ivy"}},
                ],
            },
        )
        self.assertEqual(single.status_code, 200)
        self.assertEqual(storage.plays_count(), 2)
        self.assertEqual(storage.queue_stats()["pending"], 1)
        self.assertEqual(self.client.post("/1/submit-listens", json={"payload": []}).status_code, 401)

    def test_scrobble_api_and_history(self):
        headers = {"Authorization": f"Bearer {self.token}"}
        now = int(__import__("time").time())
        res = self.client.post("/api/scrobble", headers=headers, json={"track": "Ivy", "artist": "Frank Ocean", "timestamp": now})
        self.assertTrue(res.json["queued"])
        dup = self.client.post("/api/scrobble", headers=headers, json={"track": "Ivy", "artist": "Frank Ocean", "timestamp": now + 10})
        self.assertTrue(dup.json["duplicate"])
        old = self.client.post("/api/scrobble", headers=headers, json={"track": "Solo", "artist": "Frank Ocean", "timestamp": now - 86400})
        self.assertFalse(old.json["queued"])
        with self.client.session_transaction() as sess:
            sess["authed"] = True
        hist = self.client.get("/api/scrobbles").json
        self.assertEqual(hist["total"], 2)
        self.assertEqual(hist["items"][0]["played_at"], now)


class ArtistImageLookupTests(unittest.TestCase):
    def _http(self, payload, status=200):
        resp = Mock(status_code=status)
        resp.json.return_value = payload
        return Mock(get=Mock(return_value=resp))

    def test_picks_exact_name_with_most_fans(self):
        http = self._http({"data": [
            {"name": "Frank Ocean Tribute", "nb_fan": 999999, "picture_xl": "https://x/tribute.jpg"},
            {"name": "Frank Ocean", "nb_fan": 10, "picture_xl": "https://x/small.jpg"},
            {"name": "frank ocean", "nb_fan": 5000, "picture_xl": "https://x/real.jpg"},
        ]})
        self.assertEqual(sources.lookup_artist_image("Frank Ocean", http=http), "https://x/real.jpg")

    def test_skips_placeholder_and_mismatch(self):
        http = self._http({"data": [{"name": "Beyoncé", "nb_fan": 1, "picture_xl": "https://e-cdns-images.dzcdn.net/images/artist//1000x1000.jpg"}]})
        self.assertEqual(sources.lookup_artist_image("Beyonce", http=http), "")
        http = self._http({"data": [{"name": "Someone Else", "picture_xl": "https://x/a.jpg"}]})
        self.assertEqual(sources.lookup_artist_image("Beyonce", http=http), "")
        self.assertEqual(sources.lookup_artist_image("Beyonce", http=self._http({}, status=500)), "")


class FeatureEndpointTests(ScrobblerTestBase):
    def setUp(self):
        super().setUp()
        lookup = patch.object(sources, "lookup_artist_image", return_value="")
        lookup.start()
        self.addCleanup(lookup.stop)
        self.addCleanup(self._join_background)
        self.client = app.app.test_client()
        app._play_tracker = pipeline.PlayTracker()
        user = storage.create_user("owner", "longpassword1", role="admin")
        with self.client.session_transaction() as sess:
            sess["user_id"] = user["id"]
            sess["session_version"] = 1
            sess["csrf_token"] = "tok"
        self.h = {"X-CSRF-Token": "tok"}
        now = int(__import__("time").time())
        self.now = now
        storage.import_plays(
            [
                {"track": "Nights", "artist": "Frank Ocean", "album": "Blonde", "artwork": "", "played_at": now - 3600, "duration": 300,
                 "norm_key": sources.normalize_scrobble_key("Frank Ocean", "Nights"), "source": "plex"},
                {"track": "Nights", "artist": "Frank Ocean", "album": "Blonde", "artwork": "", "played_at": now - 7200, "duration": 300,
                 "norm_key": sources.normalize_scrobble_key("Frank Ocean", "Nights"), "source": "plex"},
                {"track": "Let It Happen", "artist": "Tame Impala", "album": "Currents", "artwork": "", "played_at": now - 9000, "duration": 900,
                 "norm_key": sources.normalize_scrobble_key("Tame Impala", "Let It Happen"), "source": "plex"},
            ]
        )

    def _join_background(self):
        for t in threading.enumerate():
            if t.name == "artist-images":
                t.join(timeout=5)

    def test_csrf_required_for_writes(self):
        res = self.client.post("/api/setup/save", json={"lastfm_username": "x"})
        self.assertEqual(res.status_code, 403)
        res = self.client.post("/api/setup/save", json={"lastfm_username": "x"}, headers=self.h)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(storage.get_config("lastfm_username"), "x")

    def test_replay_ranks_artists_by_minutes(self):
        data = self.client.get("/api/replay?period=30d").json
        self.assertEqual(data["plays"], 3)
        self.assertEqual(data["top_artists"][0]["artist"], "Tame Impala")
        self.assertEqual(data["top_tracks"][0]["track"], "Nights")
        self.assertIn("periods", data)

    def test_artist_image_redirects_to_cached_photo(self):
        storage.save_artist_image("Frank Ocean", "https://cdn-images.dzcdn.net/images/artist/abc/1000x1000.jpg")
        res = self.client.get("/api/artist-image?name=Frank%20Ocean")
        self.assertEqual(res.status_code, 302)
        self.assertIn("dzcdn.net", res.headers["Location"])
        data = self.client.get("/api/replay?period=30d").json
        frank = next(a for a in data["top_artists"] if a["artist"] == "Frank Ocean")
        self.assertIn("dzcdn.net", frank["image"])

    def test_artist_image_falls_back_safely(self):
        storage.save_artist_image("Nobody Here", "")
        res = self.client.get("/api/artist-image?name=Nobody%20Here&fallback=https://is1-ssl.mzstatic.com/a.jpg")
        self.assertEqual(res.status_code, 302)
        self.assertIn("mzstatic.com", res.headers["Location"])
        res = self.client.get("/api/artist-image?name=Nobody%20Here&fallback=https://evil.example/x.jpg")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.mimetype, "image/svg+xml")
        self.assertIn("NH", res.get_data(as_text=True))
        res = self.client.get("/api/artist-image?name=%3Cscript%3E")
        self.assertNotIn("<script>", res.get_data(as_text=True))

    def test_preview_only_returns_apple_audio(self):
        with patch.object(app.discord_rpc, "lookup_track_meta", return_value={"preview": "https://audio-ssl.itunes.apple.com/a.m4a", "artwork": ""}):
            self.assertTrue(self.client.get("/api/preview?artist=a&track=b").json["ok"])
        with patch.object(app.discord_rpc, "lookup_track_meta", return_value={"preview": "https://evil.example/itunes.apple.com.m4a"}):
            self.assertFalse(self.client.get("/api/preview?artist=a&track=b").json["ok"])
        self.assertEqual(self.client.get("/api/preview?artist=a").status_code, 400)

    def test_edit_search_and_delete_scrobble(self):
        items = self.client.get("/api/scrobbles/search?q=happen").json["items"]
        self.assertEqual(len(items), 1)
        pid = items[0]["id"]
        res = self.client.patch(f"/api/scrobbles/{pid}", json={"track": "Let It Happen (Live)"}, headers=self.h)
        self.assertTrue(res.json["ok"])
        self.assertEqual(storage.get_play(pid)["track"], "Let It Happen (Live)")
        bad = self.client.patch(f"/api/scrobbles/{pid}", json={"track": ""}, headers=self.h)
        self.assertEqual(bad.status_code, 400)
        self.client.delete(f"/api/scrobbles/{pid}", headers=self.h)
        self.assertIsNone(storage.get_play(pid))
        self.assertEqual(storage.plays_count(), 2)

    def test_import_dedupes_against_existing(self):
        added = storage.import_plays(
            [{"track": "Nights", "artist": "Frank Ocean", "album": "", "artwork": "", "played_at": self.now - 3590, "duration": 300,
              "norm_key": sources.normalize_scrobble_key("Frank Ocean", "Nights"), "source": "import:lastfm"}]
        )
        self.assertEqual(added, 0)
        self.assertEqual(storage.plays_count(), 3)
        res = self.client.post("/api/import", json={"source": "lastfm"}, headers=self.h)
        self.assertEqual(res.status_code, 400)

    def test_setup_state_and_summary(self):
        st = self.client.get("/api/setup/state").json
        self.assertIn("sources", st)
        self.assertTrue(st["endpoint"]["token"])
        self.client.post("/api/setup/save", json={"setup_completed": True, "bogus_key": "x"}, headers=self.h)
        self.assertEqual(storage.get_config("setup_completed"), "1")
        self.assertEqual(storage.get_config("bogus_key"), "")
        summary = self.client.get("/api/summary").json
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["today_plays"] + summary["week_plays"] >= 3, True)

    def test_pages_render(self):
        for path in ("/", "/scrobbles", "/move", "/replay", "/setup", "/pipeline", "/settings", "/insights", "/library", "/blends", "/logs", "/account"):
            res = self.client.get(path)
            self.assertIn(res.status_code, (200, 302), path)
            if res.status_code == 200:
                self.assertIn(b"Nowheard", res.data, path)


class FirstRunTests(ScrobblerTestBase):
    def test_first_account_creation(self):
        client = app.app.test_client()
        with patch.object(app, "DASHBOARD_PASS", ""):
            page = client.get("/login")
            self.assertIn(b"confirm", page.data)
            code = app._setup_code()
            self.assertNotIn(code.encode(), page.data)
            self.assertIn(code.encode(), client.get(f"/login?code={code}").data)
            self.assertEqual(app._setup_code_path().stat().st_mode & 0o777, 0o600)
            for wrong in ("", "AAAA-AAAA"):
                res = client.post("/login", data={"username": "me", "password": "longpassword1", "confirm": "longpassword1", "setup_code": wrong})
                self.assertEqual((res.status_code, storage.user_count()), (400, 0))
            bad = client.post("/login", data={"username": "me", "password": "longpassword1", "confirm": "nope", "setup_code": code})
            self.assertEqual(bad.status_code, 400)
            ok = client.post("/login", data={"username": "me", "password": "longpassword1", "confirm": "longpassword1", "setup_code": code.lower().replace("-", " ")})
            self.assertEqual(ok.status_code, 302)
            self.assertIn("/setup", ok.headers["Location"])
            self.assertEqual(storage.user_count(), 1)
            self.assertFalse(app._setup_code_path().exists())

    def test_setup_code_cannot_be_guessed_quickly(self):
        client = app.app.test_client()
        with patch.object(app, "DASHBOARD_PASS", ""):
            for _ in range(5):
                client.post("/login", data={"username": "me", "password": "longpassword1", "confirm": "longpassword1", "setup_code": "AAAA-AAAA"})
            res = client.post("/login", data={"username": "me", "password": "longpassword1", "confirm": "longpassword1", "setup_code": app._setup_code()})
        self.assertEqual((res.status_code, storage.user_count()), (429, 0))

    def test_saved_lastfm_key_is_encrypted(self):
        with storage.connect_db() as conn:
            conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('lastfm_api_key', 'plain-key')")
        storage.db_init()
        with storage.connect_db() as conn:
            stored = conn.execute("SELECT value FROM config WHERE key = 'lastfm_api_key'").fetchone()["value"]
        self.assertTrue(stored.startswith("enc:v1:"))
        self.assertEqual(storage.get_config("lastfm_api_key"), "plain-key")

    def test_error_pages(self):
        client = app.app.test_client()
        page = client.get("/nope")
        self.assertEqual(page.status_code, 404)
        self.assertIn(b"Page Not Found", page.data)
        self.assertEqual(client.get("/api/nope").json["ok"], False)


class DiscordPayloadTests(unittest.TestCase):
    def test_activity_uses_real_timestamps(self):
        import discord_rpc

        listen = {"track": "Nights", "artist": "Frank Ocean", "album": "Blonde", "duration": 300, "position": 100, "playing": True}
        payload = discord_rpc.build_activity_payload(listen, {"discord_rpc_enabled": "1"}, now=1_000_000)
        self.assertEqual(payload["details"], "Nights")
        self.assertIn("Frank Ocean", payload["state"])
        self.assertEqual(payload["timestamps"]["start"], 1_000_000 - 100)
        self.assertEqual(payload["timestamps"]["end"], 1_000_000 + 200)
        self.assertIsNone(discord_rpc.build_activity_payload({**listen, "playing": False}, {}, now=1))


class MatchingTests(unittest.TestCase):
    def _c(self, name, artists, secs=0, album="", isrc="", album_type="album", cid="x"):
        return {"id": cid, "name": name, "artists": [{"name": a} for a in artists], "duration_ms": secs * 1000,
                "album": {"name": album, "album_type": album_type}, "external_ids": {"isrc": isrc}}

    def test_prefers_original_over_live_karaoke_and_sped_up(self):
        import matching

        cands = [
            self._c("Chasing Cars - Live from Wembley", ["Snow Patrol"], 280, cid="live"),
            self._c("Chasing Cars (Karaoke Version)", ["Karaoke Hits Band"], 267, cid="karaoke"),
            self._c("Chasing Cars (Sped Up)", ["Snow Patrol"], 210, cid="sped"),
            self._c("Chasing Cars", ["Snow Patrol"], 267, album="Eyes Open", cid="orig"),
        ]
        best, sc = matching.best_candidate("Chasing Cars", "Snow Patrol", cands, duration=268, album="Eyes Open")
        self.assertEqual(best["id"], "orig")
        self.assertGreaterEqual(sc, matching.ACCEPT)
        for c in cands[:3]:
            self.assertLess(matching.score("Chasing Cars", "Snow Patrol", c, duration=268), matching.FALLBACK)

    def test_keeps_live_when_live_was_played(self):
        import matching

        cands = [self._c("Chasing Cars", ["Snow Patrol"], 267, cid="orig"), self._c("Chasing Cars - Live", ["Snow Patrol"], 290, cid="live")]
        best, _ = matching.best_candidate("Chasing Cars (Live)", "Snow Patrol", cands, duration=291)
        self.assertEqual(best["id"], "live")

    def test_remaster_and_feat_are_neutral(self):
        import matching

        c = self._c("Bohemian Rhapsody - Remastered 2011", ["Queen"], 355)
        self.assertGreaterEqual(matching.score("Bohemian Rhapsody", "Queen", c, duration=354), matching.ACCEPT)
        c2 = self._c("Nice For What", ["Drake"], 210)
        self.assertGreaterEqual(matching.score("Nice For What (feat. Big Freedia)", "Drake & Big Freedia", c2, duration=210), matching.ACCEPT)
        c3 = self._c("Under Pressure", ["Queen", "David Bowie"], 248)
        self.assertGreaterEqual(matching.score("Under Pressure", "David Bowie", c3, duration=248), matching.ACCEPT)

    def test_non_latin_titles_match_and_differ(self):
        import matching
        import spotify_worker

        c = self._c("夜に駆ける", ["YOASOBI"], 261)
        self.assertGreaterEqual(matching.score("夜に駆ける", "YOASOBI", c, duration=261), matching.ACCEPT)
        self.assertLess(matching.score("群青", "YOASOBI", c, duration=248), matching.FALLBACK)
        self.assertNotEqual(spotify_worker.normalize_text("夜に駆ける"), spotify_worker.normalize_text("群青"))
        self.assertTrue(spotify_worker.normalize_text("다이너마이트"))

    def test_duration_breaks_ties_and_rejects_wrong_song(self):
        import matching

        radio = self._c("Song", ["Artist"], 200, cid="radio")
        extended = self._c("Song", ["Artist"], 420, cid="ext")
        best, _ = matching.best_candidate("Song", "Artist", [extended, radio], duration=201)
        self.assertEqual(best["id"], "radio")
        other = self._c("Different Song", ["Artist"], 200)
        self.assertLess(matching.score("Song", "Artist", other, duration=200), matching.FALLBACK)
        wrong_artist = self._c("Song", ["Somebody Else"], 330)
        self.assertLess(matching.score("Song", "Artist", wrong_artist, duration=200), matching.FALLBACK)

    def test_album_breaks_ties_between_same_recording(self):
        import matching

        comp = self._c("Chasing Cars", ["Snow Patrol"], 268, album="Class Of '05", isrc="GBUM70600345", cid="comp")
        orig = self._c("Chasing Cars", ["Snow Patrol"], 268, album="Eyes Open (20 Year Anniversary Edition)", isrc="GBUM70600345", cid="orig")
        best, sc = matching.best_candidate("Chasing Cars", "Snow Patrol", [comp, orig], duration=267, album="Eyes Open", isrc="GBUM70600345")
        self.assertEqual(best["id"], "orig")
        self.assertEqual(sc, 1.0)

    def test_parse_web_search_skips_unplayable(self):
        import spotify_worker

        def item(uri, name, playable=True):
            return {"item": {"data": {"uri": uri, "name": name, "playability": {"playable": playable},
                                      "artists": {"items": [{"profile": {"name": "Snow Patrol"}}]},
                                      "duration": {"totalMilliseconds": 267960}, "albumOfTrack": {"name": "Eyes Open"}}}}

        body = {"data": {"searchV2": {"tracksV2": {"items": [item("spotify:track:a", "Chasing Cars", False), item("spotify:track:b", "Chasing Cars")]}}}}
        rows = spotify_worker.parse_search_tracks(body)
        self.assertEqual([r["id"] for r in rows], ["b"])
        self.assertEqual(rows[0]["duration_ms"], 267960)
        self.assertEqual(spotify_worker.parse_search_tracks({"errors": []}), [])

    def test_isrc_wins(self):
        import matching

        c = self._c("Totally Different Title", ["X"], 10, isrc="USRC12204591")
        self.assertEqual(matching.score("Snooze", "SZA", c, isrc="usrc12204591"), 1.0)

    def test_queries_drop_noise_and_keep_versions(self):
        import matching

        q = matching.search_queries("Nights (feat. Someone) - 2016 Remaster", "Frank Ocean, Someone")
        self.assertEqual(q[0], 'track:"Nights" artist:"Frank Ocean"')
        live = matching.search_queries("Chasing Cars (Live)", "Snow Patrol")
        self.assertIn("Chasing Cars Live Snow Patrol", live)

    def test_worker_search_ranks_all_sources(self):
        import spotify_worker

        player = spotify_worker.SpotifyPlayer.__new__(spotify_worker.SpotifyPlayer)
        player._track_cache = {}
        player._miss_cache = {}
        player._page = None
        player._songlink_blocked_until = 0.0
        player._api_search_blocked_until = 0.0
        player._api_candidates = lambda *a: [self._c("Chasing Cars - Live", ["Snow Patrol"], 290, cid="live")]
        player._deezer_track = lambda *a: {"id": "1", "name": "Chasing Cars", "artists": [{"name": "Snow Patrol"}], "isrc": "GBUM70600956", "link": "dz"}
        player._api_get = lambda params: [self._c("Chasing Cars", ["Snow Patrol"], 267, isrc="GBUM70600956", cid="orig")]
        player._songlink_candidate = lambda link: None
        with patch.object(spotify_worker.storage, "get_spotify_cache", return_value=None), patch.object(spotify_worker.storage, "save_spotify_cache") as save:
            res = player.search_track("Chasing Cars", "Snow Patrol", duration=267, allow_browser=False)
        self.assertEqual(res[0], "orig")
        keys = {c.args[0] for c in save.call_args_list}
        self.assertIn("isrc:GBUM70600956", keys)

    def test_worker_remembers_misses(self):
        import spotify_worker

        player = spotify_worker.SpotifyPlayer.__new__(spotify_worker.SpotifyPlayer)
        player._track_cache = {}
        player._miss_cache = {}
        player._page = None
        calls = []
        player._api_candidates = lambda *a: calls.append(1) or []
        player._deezer_track = lambda *a: None
        player._itunes_track = lambda *a: None
        player._songlink_candidate = lambda link: None
        with patch.object(spotify_worker.storage, "get_spotify_cache", return_value=None):
            self.assertIsNone(player.search_track("Unreleased", "Nobody", allow_browser=False))
            self.assertIsNone(player.search_track("Unreleased", "Nobody", allow_browser=False))
        self.assertEqual(len(calls), 1)


class StorageTests(ScrobblerTestBase):
    def test_config_cache_invalidates_on_write_and_restore(self):
        storage.set_config("poll_interval", "9")
        self.assertEqual(storage.get_all_config()["poll_interval"], "9")
        storage.set_config("poll_interval", "11")
        self.assertEqual(storage.get_config("poll_interval"), "11")
        storage.set_config("listenbrainz_token", "secret")
        self.assertEqual(storage.get_all_config()["listenbrainz_token"], "secret")

    def test_renamed_defaults_migrate_but_custom_values_stay(self):
        storage.set_config("apple_auth_server", "https://airscrobble.pages.dev")
        storage.set_config("discord_button2_url", "https://example.com/me")
        storage.db_init()
        self.assertEqual(storage.get_config("apple_auth_server"), "https://nowheard.pages.dev")
        self.assertEqual(storage.get_config("discord_button2_url"), "https://example.com/me")

    def test_status_is_in_memory(self):
        storage.db_set_status("syncing", track="Nights", artist="Frank Ocean", elapsed=5)
        st = storage.db_get_status()
        self.assertEqual(st["state"], "syncing")
        self.assertEqual(st["elapsed"], 5)

    def test_nested_connections_commit_once(self):
        with storage.connect_db() as outer:
            outer.execute("INSERT INTO config (key, value) VALUES ('a', '1')")
            with storage.connect_db() as inner:
                inner.execute("INSERT INTO config (key, value) VALUES ('b', '2')")
            outer.rollback()
        storage._invalidate_config()
        self.assertEqual(storage.get_config("a"), "")


if __name__ == "__main__":
    unittest.main()
