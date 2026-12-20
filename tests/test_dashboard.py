import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import app
import backups
import sources
import spotify_worker
import storage


class AirScrobbleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db_patch = patch.object(storage, "DB_PATH", Path(folder.name) / "test.db")
        db_patch.start()
        self.addCleanup(db_patch.stop)
        storage.db_init()

    def test_config_and_source_modes(self):
        with patch.dict(os.environ, {"LASTFM_USERNAME": "env_user"}, clear=True):
            storage.set_config("source_mode", "lastfm")
            storage.set_config("lastfm_api_key", "k")
            storage.set_config("spotify_sp_dc", "spdc_val")
            cfg = storage.get_all_config()
            self.assertTrue(storage.is_configured(cfg))
            self.assertEqual(cfg["lastfm_username"], "env_user")
            self.assertEqual(cfg["min_stream_seconds"], "42")

            storage.set_config("source_mode", "apple_music")
            storage.set_config("apple_mode", "web")
            storage.set_config("apple_user_token", "mut_123")
            self.assertTrue(storage.is_configured())

    def test_queue_lifecycle(self):
        first = storage.enqueue_track("apple_music", "Nights", "Frank Ocean", dedupe_key="am:1")
        dup = storage.enqueue_track("apple_music", "Nights", "Frank Ocean", dedupe_key="am:1")
        self.assertIsNotNone(first)
        self.assertIsNone(dup)

        claimed = storage.claim_next_pending()
        self.assertEqual(claimed["id"], first)
        self.assertEqual(claimed["status"], "playing")

        storage.finish_queue_item(first, "failed", error="timeout")
        self.assertEqual(storage.queue_stats()["failed"], 1)

        self.assertTrue(storage.retry_queue_item(first))
        self.assertEqual(storage.queue_stats()["pending"], 1)

    def test_apple_music_rolling_diff(self):
        http = Mock()
        client = sources.AppleMusicClient(http=http)
        cfg = {
            "apple_mode": "web",
            "apple_dev_token": "dev_jwt",
            "apple_user_token": "user_tok",
        }

        def make_resp(items):
            r = Mock()
            r.status_code = 200
            r.json.return_value = {"data": items}
            r.raise_for_status = Mock()
            return r

        http.get.return_value = make_resp([
            {"id": "2", "attributes": {"name": "Song B", "artistName": "Artist B"}},
            {"id": "1", "attributes": {"name": "Song A", "artistName": "Artist A"}},
        ])
        seeded = client.poll_new_tracks(cfg)
        self.assertEqual(seeded, [])

        http.get.return_value = make_resp([
            {"id": "4", "attributes": {"name": "Song D", "artistName": "Artist D"}},
            {"id": "3", "attributes": {"name": "Song C", "artistName": "Artist C"}},
            {"id": "2", "attributes": {"name": "Song B", "artistName": "Artist B"}},
        ])
        new_tracks = client.poll_new_tracks(cfg)
        self.assertEqual([t.track for t in new_tracks], ["Song C", "Song D"])

    def test_apple_portal_token_fetch(self):
        http = Mock()
        res = Mock()
        res.raise_for_status = Mock()
        res.json.return_value = {"ok": True, "token": "portal.jwt.token"}
        http.get.return_value = res

        client = sources.AppleMusicClient(http=http)
        tok = client.get_developer_token({
            "apple_mode": "portal",
            "apple_auth_server": "https://nowheard.pages.dev",
        })
        self.assertEqual(tok, "portal.jwt.token")
        http.get.assert_called_once_with("https://nowheard.pages.dev/api/token", timeout=12)

    def test_lastfm_now_playing_and_catchup(self):
        http = Mock()
        client = sources.LastFmClient(http=http)
        resp = Mock()
        resp.raise_for_status = Mock()
        resp.json.return_value = {
            "recenttracks": {
                "track": [
                    {
                        "@attr": {"nowplaying": "true"},
                        "name": "Pink + White",
                        "artist": {"#text": "Frank Ocean"},
                        "album": {"#text": "Blonde"},
                        "image": [{"#text": "https://img/art.jpg"}],
                    }
                ]
            }
        }
        http.get.return_value = resp
        found = client.poll_tracks("key", "user", catchup=False)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].track, "Pink + White")

    def test_lastfm_scrobble_anti_duplicate_and_anti_loop(self):
        http = Mock()
        empty_recent = Mock()
        empty_recent.raise_for_status = Mock()
        empty_recent.json.return_value = {"recenttracks": {"track": []}}
        http.get.return_value = empty_recent

        post_ok = Mock()
        post_ok.raise_for_status = Mock()
        post_ok.json.return_value = {"scrobbles": {"@attr": {"accepted": 1}}}
        http.post.return_value = post_ok

        client = sources.LastFmClient(http=http)
        ok1, _ = client.scrobble_track(
            api_key="k",
            api_secret="s",
            session_key="sk",
            username="u",
            artist="Frank Ocean",
            track="Nights",
            dedupe_key="am:999",
        )
        self.assertTrue(ok1)
        self.assertEqual(http.post.call_count, 1)

        ok2, reason2 = client.scrobble_track(
            api_key="k",
            api_secret="s",
            session_key="sk",
            username="u",
            artist="Frank Ocean",
            track="Nights",
            dedupe_key="am:999",
        )
        self.assertFalse(ok2)
        self.assertEqual(reason2, "Already scrobbled")
        self.assertEqual(http.post.call_count, 1)

        echo_resp = Mock()
        echo_resp.raise_for_status = Mock()
        echo_resp.json.return_value = {
            "recenttracks": {
                "track": [
                    {
                        "@attr": {"nowplaying": "true"},
                        "name": "Nights",
                        "artist": {"#text": "Frank Ocean"},
                    }
                ]
            }
        }
        http.get.return_value = echo_resp
        looped = client.poll_tracks("k", "u", catchup=False)
        self.assertEqual(looped, [])

        ok3, reason3 = client.scrobble_track(
            api_key="k",
            api_secret="s",
            session_key="sk",
            username="u",
            artist="Frank Ocean",
            track="Nights (Remastered)",
            dedupe_key="am:1000",
        )
        self.assertFalse(ok3)
        self.assertEqual(http.post.call_count, 1)

    def test_spotify_to_apple_playlist_sync(self):
        http = Mock()

        def fake_get(url, **kwargs):
            r = Mock()
            r.status_code = 200
            r.raise_for_status = Mock()
            if url.endswith("/me/storefront"):
                r.json.return_value = {"data": [{"id": "us"}]}
            elif "/catalog/us/songs" in url:
                r.json.return_value = {
                    "data": [
                        {"id": "111", "attributes": {"isrc": "US1234567890"}},
                        {"id": "222", "attributes": {"isrc": "US0987654321"}},
                    ]
                }
            elif "/me/library/playlists/p.abc/tracks" in url:
                r.json.return_value = {
                    "data": [{"attributes": {"playParams": {"catalogId": "111"}}}]
                }
            else:
                r.json.return_value = {}
            return r

        def fake_post(url, **kwargs):
            r = Mock()
            r.status_code = 201
            r.raise_for_status = Mock()
            r.json.return_value = {"data": [{"id": "p.abc"}]}
            return r

        http.get.side_effect = fake_get
        http.post.side_effect = fake_post

        client = sources.AppleMusicClient(http=http)
        cfg = {"apple_mode": "web", "apple_dev_token": "dev", "apple_user_token": "usr"}
        playlist = {
            "name": "Late Night Drive",
            "description": "Synced from Spotify",
            "tracks": [
                {"spotify_id": "sp1", "isrc": "US1234567890", "track": "Nights", "artist": "Frank Ocean"},
                {"spotify_id": "sp2", "isrc": "US0987654321", "track": "Ivy", "artist": "Frank Ocean"},
            ],
        }

        created = client.sync_spotify_playlist(cfg, playlist)
        self.assertEqual(created["apple_playlist_id"], "p.abc")
        self.assertEqual(created["matched_count"], 2)

        updated = client.sync_spotify_playlist(cfg, playlist, existing_apple_id="p.abc")
        self.assertEqual(updated["added_count"], 1)

    def test_filters_quiet_hours_parsers_and_insights(self):
        self.assertTrue(sources.is_ignored_track("Rain Sounds", "Gentle Thunder", "white noise, rain sounds"))
        self.assertFalse(sources.is_ignored_track("Frank Ocean", "Nights", "white noise, rain sounds"))

        self.assertTrue(sources.in_quiet_hours("23:00", "07:00", current_hour=2))
        self.assertFalse(sources.in_quiet_hours("23:00", "07:00", current_hour=14))
        self.assertTrue(sources.in_quiet_hours("01:00", "06:00", current_hour=3))

        self.assertEqual(
            sources.parse_apple_song_url("https://music.apple.com/us/album/blonde/1146195596?i=1146195717"),
            ("us", "1146195717"),
        )
        self.assertEqual(
            spotify_worker.parse_track_id("https://open.spotify.com/track/7eqoqGkKwgOaWNNHx90uEZ?si=abc"),
            "7eqoqGkKwgOaWNNHx90uEZ",
        )

        item_id = storage.enqueue_track("apple_music", "Nights", "Frank Ocean", dedupe_key="am:ins1")
        storage.finish_queue_item(item_id, "synced", spotify_uri="spotify:track:7eqoqGkKwgOaWNNHx90uEZ")
        insights = storage.get_insights(days=30)
        self.assertEqual(insights["plays"], 0)
        self.assertEqual(insights["match_rate"], 100.0)
        storage.record_play("endpoint:navidrome", "Nights", "Frank Ocean", "Blonde", "", "frank ocean::nights", int(time.time()), 300)
        insights = storage.get_insights(days=30)
        self.assertEqual((insights["plays"], insights["streak_days"]), (1, 1))
        self.assertEqual(insights["top_artists"][0]["artist"], "Frank Ocean")

        http = Mock()
        res = Mock()
        res.status_code = 200
        http.post.return_value = res
        lb = sources.ListenBrainzClient(http=http)
        ok, _ = lb.submit_listen("tok_123", "Frank Ocean", "Nights", "Blonde")
        self.assertTrue(ok)

        np_resp = Mock()
        np_resp.status_code = 200
        np_resp.json.return_value = {
            "payload": {
                "listens": [
                    {"track_metadata": {"artist_name": "Frank Ocean", "track_name": "Nights"}}
                ]
            }
        }
        http.get.return_value = np_resp
        self.assertEqual(lb.poll_tracks("u", catchup=False), [])

        np_resp2 = Mock()
        np_resp2.status_code = 200
        np_resp2.json.return_value = {
            "payload": {
                "listens": [
                    {"track_metadata": {"artist_name": "Radiohead", "track_name": "Reckoner"}}
                ]
            }
        }
        http.get.return_value = np_resp2
        polled = lb.poll_tracks("u", catchup=False)
        self.assertEqual(len(polled), 1)
        self.assertEqual(polled[0].track, "Reckoner")

        storage.upsert_library_tracks(
            [{"norm_key": "frank ocean::nights", "track": "Nights", "artist": "Frank Ocean", "spotify_id": "sp1"}],
            "spotify",
        )
        storage.upsert_library_tracks(
            [{"norm_key": "frank ocean::nights", "track": "Nights", "artist": "Frank Ocean", "apple_id": "am1"}],
            "apple_music",
        )
        storage.upsert_library_tracks(
            [{"norm_key": "tame impala::let it happen", "track": "Let It Happen", "artist": "Tame Impala", "ytmusic_id": "yt1"}],
            "ytmusic",
        )
        lib_st = storage.library_stats()
        self.assertEqual(lib_st["total"], 2)
        self.assertEqual(lib_st["both"], 1)
        self.assertEqual(lib_st["ytmusic"], 1)

        yt = sources.YouTubeMusicClient()
        self.assertEqual(yt.parse_video_id("https://music.youtube.com/watch?v=dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(yt.parse_playlist_id("https://music.youtube.com/playlist?list=PL12345"), "PL12345")

        self.assertEqual(
            lb.resolve_base("https://koito.example.com/apis/listenbrainz/1/"),
            "https://koito.example.com/apis/listenbrainz/1",
        )
        ok_koito, _ = lb.submit_listen(
            "koito_tok",
            "Daft Punk",
            "Instant Crush",
            base_url="https://koito.example.com/apis/listenbrainz/1",
        )
        self.assertTrue(ok_koito)

    def test_persistent_cache_override_badge_and_backup(self):
        client = app.app.test_client()
        self.assertEqual(client.get("/badge.svg").status_code, 401)
        badge_tok = storage.get_config("badge_token")
        svg_res = client.get(f"/badge.svg?token={badge_tok}")
        self.assertEqual(svg_res.status_code, 200)
        self.assertIn(b"<svg", svg_res.data)

        with client.session_transaction() as sess:
            sess["authed"] = True
            sess["csrf_token"] = "tok"
        ov = client.post(
            "/api/override",
            headers={"X-CSRF-Token": "tok"},
            json={
                "track": "Unreleased Track",
                "artist": "Custom Artist",
                "spotify_url": "https://open.spotify.com/track/7eqoqGkKwgOaWNNHx90uEZ",
            },
        )
        self.assertEqual(ov.status_code, 200)
        cached = storage.get_spotify_cache(["norm:custom artist::unreleased track"])
        self.assertEqual(cached, ("7eqoqGkKwgOaWNNHx90uEZ", "spotify:track:7eqoqGkKwgOaWNNHx90uEZ"))

        pause_res = client.post("/api/control/pause", json={"paused": True}, headers={"X-CSRF-Token": "tok"})
        self.assertTrue(pause_res.json["paused"])
        self.assertEqual(client.get("/api/logs").status_code, 200)
        self.assertGreater(len(backups.create()), 1000)

    def test_encryption_at_rest_and_multi_user_auth(self):
        import security
        security.reset_key_cache()
        storage.set_config("spotify_sp_dc", "super_secret_cookie_value")
        with storage.connect_db() as conn:
            raw = conn.execute("SELECT value FROM config WHERE key = 'spotify_sp_dc'").fetchone()["value"]
        self.assertTrue(raw.startswith(security.ENC_PREFIX))
        self.assertNotIn("super_secret_cookie_value", raw)
        self.assertEqual(storage.get_config("spotify_sp_dc"), "super_secret_cookie_value")

        storage.ensure_default_admin("boss", "InitialPass123!")
        authed = storage.authenticate_user("boss", "InitialPass123!")
        self.assertIsNotNone(authed)
        self.assertEqual(authed["role"], "admin")
        self.assertIsNone(storage.authenticate_user("boss", "WrongPassword"))

        u2 = storage.create_user("friend", "FriendPass123!", role="user")
        self.assertEqual(u2["role"], "user")
        with self.assertRaises(ValueError):
            storage.delete_user(authed["id"])

        new_ver = storage.update_password(u2["id"], "NewFriendPass456!")
        self.assertEqual(new_ver, 2)
        self.assertIsNotNone(storage.authenticate_user("friend", "NewFriendPass456!"))

        limiter = security.LoginRateLimiter(max_attempts=2, window_seconds=60)
        limiter.record_failure("1.2.3.4")
        self.assertFalse(limiter.is_blocked("1.2.3.4")[0])
        limiter.record_failure("1.2.3.4")
        self.assertTrue(limiter.is_blocked("1.2.3.4")[0])

    def test_spotify_scoring_and_parsers(self):
        good = {"name": "Nights", "artists": [{"name": "Frank Ocean"}]}
        bad = {"name": "Nights (Karaoke Tribute)", "artists": [{"name": "Cover Band"}]}
        self.assertGreater(
            spotify_worker.score_track_candidate("Nights", "Frank Ocean", good),
            spotify_worker.score_track_candidate("Nights", "Frank Ocean", bad),
        )
        self.assertEqual(
            spotify_worker.parse_playlist_id("https://open.spotify.com/playlist/37i9dQZF1EJabc12345678?si=xyz"),
            "37i9dQZF1EJabc12345678",
        )
        self.assertEqual(spotify_worker.parse_mmss("1:05"), 65)

    def test_flask_api_and_webhook(self):
        storage.set_config("spotify_sp_dc", "test")
        client = app.app.test_client()
        self.assertEqual(client.get("/api/status").status_code, 401)
        self.assertEqual(client.post("/api/scrobble", json={"track": "A", "artist": "B"}).status_code, 401)

        token = storage.get_config("webhook_token")
        res = client.post(
            "/api/scrobble",
            headers={"Authorization": f"Bearer {token}"},
            json={"track": "Ivy", "artist": "Frank Ocean"},
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json["queued"])

        with client.session_transaction() as sess:
            sess["authed"] = True
        status = client.get("/api/status")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json["stats"]["pending"], 1)
        self.assertEqual(len(client.get("/api/queue").json["items"]), 1)

    def test_pipeline_transformers_webhooks_and_dlq(self):
        import pipeline

        storage.set_config("tf_strip_video_tags", "1")
        storage.set_config("tf_strip_remaster", "1")
        storage.add_transformer("Drop Live", "track", r"\s*\(Live\)", "")
        t, a, al = pipeline.apply_transformers(
            "Nights (2016 Remastered) (Official Video) (Live)",
            "Frank Ocean",
            "Blonde (Deluxe Edition)",
        )
        self.assertEqual(t, "Nights")
        self.assertEqual(a, "Frank Ocean")
        self.assertEqual(al, "Blonde")

        ws = sources.parse_webscrobbler_webhook(
            {
                "eventName": "scrobble",
                "data": {
                    "song": {
                        "parsed": {"track": "Pink + White", "artist": "Frank Ocean", "album": "Blonde"},
                        "connector": {"label": "SoundCloud"},
                    }
                },
            }
        )
        self.assertIsNotNone(ws)
        self.assertEqual(ws.source, "webscrobbler:soundcloud")

        dlq_id = storage.dlq_enqueue("maloja", "plex", "Ivy", "Frank Ocean", error="timeout")
        self.assertGreater(dlq_id, 0)
        self.assertEqual(storage.dlq_count(), 1)
        storage.dlq_remove(dlq_id)
        self.assertEqual(storage.dlq_count(), 0)


if __name__ == "__main__":
    unittest.main()
