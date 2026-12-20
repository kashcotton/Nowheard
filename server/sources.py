from __future__ import annotations

import hashlib
import logging
import re
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Optional

import jwt
import requests

import people
import songkeys
import storage

log = logging.getLogger("nowheard.sources")

APPLE_API_BASE = "https://api.music.apple.com/v1"
APPLE_WEB_BASE = "https://music.apple.com"
LASTFM_API_BASE = "https://ws.audioscrobbler.com/2.0/"

_ALERT_COOLDOWN: dict[str, float] = people.each(dict)


@dataclass
class SourceTrack:
    track: str
    artist: str
    album: str = ""
    artwork: str = ""
    source: str = "apple_music"
    dedupe_key: str = ""
    isrc: str = ""
    played_at: int = 0
    duration: int = 0
    session: str = ""
    position: Optional[float] = None
    playing: bool = True
    event: str = ""


class TokenExpiredError(RuntimeError):
    pass


SubmitResult = tuple[bool, str, bool]

LASTFM_RETRYABLE_CODES = {8, 9, 11, 16, 29}
LASTFM_AUTH_CODES = {4, 9, 14, 26}


def dedupe_window(duration: int = 0) -> int:
    if duration and duration > 0:
        return max(30, min(90, int(duration) // 2))
    return 90


def _format_apple_artwork(artwork_obj: Optional[dict[str, Any]], size: int = 300) -> str:
    if not artwork_obj:
        return ""
    url = artwork_obj.get("url", "")
    if not url:
        return ""
    return url.replace("{w}", str(size)).replace("{h}", str(size))


def normalize_scrobble_key(artist: str, track: str) -> str:
    return songkeys.song_key(artist or "", track or "")


def sign_lastfm_params(params: dict[str, str], api_secret: str) -> str:
    parts = [
        f"{k}{params[k]}"
        for k in sorted(params.keys())
        if k not in ("format", "callback")
    ]
    raw = "".join(parts) + api_secret.strip()
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


class AppleMusicClient:
    def __init__(self, http: Optional[requests.Session] = None) -> None:
        self._http = http or requests.Session()
        self._cached_dev_token: Optional[str] = None
        self._cached_dev_exp: float = 0.0
        self._cached_storefront: Optional[str] = None
        self._last_head_key: Optional[str] = None
        self._last_window_keys: list[str] = []

    def generate_musickit_jwt(
        self,
        team_id: str,
        key_id: str,
        private_key: str,
        ttl_seconds: int = 12 * 3600,
    ) -> str:
        now = int(time.time())
        key_text = private_key.strip().replace("\\n", "\n")
        payload = {
            "iss": team_id.strip(),
            "iat": now,
            "exp": now + ttl_seconds,
        }
        headers = {
            "alg": "ES256",
            "kid": key_id.strip(),
        }
        token = jwt.encode(payload, key_text, algorithm="ES256", headers=headers)
        if isinstance(token, bytes):
            return token.decode("utf-8")
        return token

    def fetch_web_developer_token(self) -> str:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
        home = self._http.get(f"{APPLE_WEB_BASE}/us/browse", headers=headers, timeout=15)
        home.raise_for_status()
        js_paths = re.findall(r'src="(/assets/index[^"]+\.js)"', home.text)
        if not js_paths:
            js_paths = re.findall(r'src="([^"]+\.js)"', home.text)
        for path in js_paths[:6]:
            js_url = path if path.startswith("http") else f"{APPLE_WEB_BASE}{path}"
            try:
                js_res = self._http.get(js_url, headers=headers, timeout=15)
                if js_res.status_code != 200:
                    continue
                match = re.search(r"eyJh[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+", js_res.text)
                if match:
                    return match.group(0)
            except requests.RequestException:
                continue
        raise RuntimeError("Could not extract Apple Music web developer token.")

    def fetch_portal_developer_token(self, auth_server: str) -> str:
        base = auth_server.strip().rstrip("/")
        if not base:
            raise RuntimeError("Apple Music Auth Server URL is required.")
        res = self._http.get(f"{base}/api/token", timeout=12)
        res.raise_for_status()
        body = res.json()
        token = body.get("token", "")
        if not body.get("ok") or not token:
            raise RuntimeError(body.get("error", "Auth server did not return a MusicKit token."))
        return token

    def get_developer_token(self, cfg: dict[str, str], force_refresh: bool = False) -> str:
        if not force_refresh and self._cached_dev_token and time.time() < self._cached_dev_exp:
            return self._cached_dev_token

        mode = cfg.get("apple_mode", "portal")
        auth_server = cfg.get("apple_auth_server", "").strip()
        team_id = cfg.get("apple_team_id", "").strip()
        key_id = cfg.get("apple_key_id", "").strip()
        private_key = cfg.get("apple_private_key", "").strip()
        manual_dev = cfg.get("apple_dev_token", "").strip()

        if mode == "portal" and auth_server:
            token = self.fetch_portal_developer_token(auth_server)
            self._cached_dev_token = token
            self._cached_dev_exp = time.time() + 6 * 3600
            return token

        if team_id and key_id and private_key:
            token = self.generate_musickit_jwt(team_id, key_id, private_key)
            self._cached_dev_token = token
            self._cached_dev_exp = time.time() + 11 * 3600
            return token

        if manual_dev:
            self._cached_dev_token = manual_dev
            self._cached_dev_exp = time.time() + 3600
            return manual_dev

        token = self.fetch_web_developer_token()
        self._cached_dev_token = token
        self._cached_dev_exp = time.time() + 6 * 3600
        return token

    def fetch_recent_tracks(
        self,
        cfg: dict[str, str],
        limit: int = 15,
    ) -> list[SourceTrack]:
        user_token = cfg.get("apple_user_token", "").strip()
        if not user_token:
            return []

        dev_token = self.get_developer_token(cfg)
        res = self._request_recent(dev_token, user_token, limit)

        if res.status_code == 401:
            dev_token = self.get_developer_token(cfg, force_refresh=True)
            res = self._request_recent(dev_token, user_token, limit)

        if res.status_code in (401, 403):
            raise TokenExpiredError("Apple Music token expired or unauthorized.")

        res.raise_for_status()
        items = res.json().get("data", [])
        tracks: list[SourceTrack] = []
        for item in items:
            attrs = item.get("attributes") or {}
            name = (attrs.get("name") or "").strip()
            artist = (attrs.get("artistName") or "").strip()
            if not name or not artist:
                continue
            item_id = str(item.get("id") or f"{artist}:{name}")
            tracks.append(
                SourceTrack(
                    track=name,
                    artist=artist,
                    album=(attrs.get("albumName") or "").strip(),
                    artwork=_format_apple_artwork(attrs.get("artwork")),
                    source="apple_music",
                    dedupe_key=f"am:{item_id}",
                    isrc=(attrs.get("isrc") or "").strip().upper(),
                    duration=int((attrs.get("durationInMillis") or 0) // 1000),
                )
            )
        return tracks

    def _request_recent(self, dev_token: str, user_token: str, limit: int) -> requests.Response:
        return self._http.get(
            f"{APPLE_API_BASE}/me/recent/played/tracks",
            params={"limit": limit, "types": "songs,library-songs"},
            headers={
                "Authorization": f"Bearer {dev_token}",
                "Music-User-Token": user_token,
                "Origin": APPLE_WEB_BASE,
                "Referer": f"{APPLE_WEB_BASE}/",
            },
            timeout=15,
        )

    def poll_new_tracks(self, cfg: dict[str, str]) -> list[SourceTrack]:
        recent = self.fetch_recent_tracks(cfg, limit=15)
        if not recent:
            return []

        current_keys = [t.dedupe_key for t in recent]

        if not self._last_window_keys and storage.seen_count("apple_music") == 0:
            storage.mark_seen("apple_music", current_keys)
            self._last_window_keys = current_keys
            self._last_head_key = current_keys[0]
            return []

        new_tracks: list[SourceTrack] = []
        if self._last_head_key and self._last_head_key in current_keys:
            cut_idx = current_keys.index(self._last_head_key)
            new_tracks = recent[:cut_idx]
        else:
            for track in recent:
                if not storage.is_seen("apple_music", track.dedupe_key):
                    new_tracks.append(track)

        self._last_window_keys = current_keys
        self._last_head_key = current_keys[0]
        if new_tracks:
            storage.mark_seen("apple_music", [t.dedupe_key for t in new_tracks])
            now_ts = int(time.time())
            for idx, tr in enumerate(new_tracks):
                tr.dedupe_key = f"{tr.dedupe_key}:{now_ts}:{idx}"
            new_tracks.reverse()
        return new_tracks

    def test_connection(self, cfg: dict[str, str]) -> dict[str, Any]:
        if not cfg.get("apple_user_token", "").strip():
            return {"ok": False, "error": "Apple Music user token is required."}
        try:
            tracks = self.fetch_recent_tracks(cfg, limit=3)
            if tracks:
                latest = tracks[0]
                return {
                    "ok": True,
                    "latest": f"{latest.track} — {latest.artist}",
                    "count": len(tracks),
                }
            return {"ok": True, "latest": "No recent tracks yet", "count": 0}
        except TokenExpiredError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _apple_headers(self, dev_token: str, user_token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {dev_token}",
            "Music-User-Token": user_token,
            "Origin": APPLE_WEB_BASE,
            "Referer": f"{APPLE_WEB_BASE}/",
            "Content-Type": "application/json",
        }

    def get_storefront(self, cfg: dict[str, str]) -> str:
        if self._cached_storefront:
            return self._cached_storefront
        user_token = cfg.get("apple_user_token", "").strip()
        if not user_token:
            return "us"
        dev_token = self.get_developer_token(cfg)
        try:
            r = self._http.get(
                f"{APPLE_API_BASE}/me/storefront",
                headers=self._apple_headers(dev_token, user_token),
                timeout=10,
            )
            if r.status_code == 200:
                items = r.json().get("data", [])
                if items and items[0].get("id"):
                    self._cached_storefront = str(items[0]["id"]).lower()
                    return self._cached_storefront
        except Exception:
            pass
        return "us"

    def lookup_isrc_batch(
        self,
        cfg: dict[str, str],
        storefront: str,
        isrcs: list[str],
    ) -> dict[str, str]:
        user_token = cfg.get("apple_user_token", "").strip()
        dev_token = self.get_developer_token(cfg)
        headers = self._apple_headers(dev_token, user_token)
        found: dict[str, str] = {}
        unique = [i for i in dict.fromkeys(isrcs) if i]
        for start in range(0, len(unique), 25):
            chunk = unique[start : start + 25]
            try:
                r = self._http.get(
                    f"{APPLE_API_BASE}/catalog/{storefront}/songs",
                    params={"filter[isrc]": ",".join(chunk)},
                    headers=headers,
                    timeout=15,
                )
                if r.status_code != 200:
                    continue
                for item in r.json().get("data", []):
                    isrc = ((item.get("attributes") or {}).get("isrc") or "").strip().upper()
                    song_id = str(item.get("id") or "")
                    if isrc and song_id and isrc not in found:
                        found[isrc] = song_id
            except Exception as exc:
                log.warning("Apple ISRC lookup failed: %s", exc)
        return found

    def search_catalog_song(
        self,
        cfg: dict[str, str],
        storefront: str,
        title: str,
        artist: str,
    ) -> Optional[str]:
        target_norm = normalize_scrobble_key(artist, title)
        try:
            ir = self._http.get(
                "https://itunes.apple.com/search",
                params={
                    "media": "music",
                    "entity": "song",
                    "country": (storefront or "us").lower(),
                    "limit": 5,
                    "term": f"{artist} {title}",
                },
                timeout=8,
            )
            if ir.status_code == 200:
                results = ir.json().get("results") or []
                for item in results:
                    cand_norm = normalize_scrobble_key(item.get("artistName", ""), item.get("trackName", ""))
                    if cand_norm == target_norm and item.get("trackId"):
                        return str(item["trackId"])
                if results and results[0].get("trackId"):
                    return str(results[0]["trackId"])
        except Exception:
            pass

        user_token = cfg.get("apple_user_token", "").strip()
        dev_token = self.get_developer_token(cfg)
        for attempt in range(2):
            try:
                r = self._http.get(
                    f"{APPLE_API_BASE}/catalog/{storefront}/search",
                    params={"types": "songs", "term": f"{artist} {title}", "limit": 5},
                    headers=self._apple_headers(dev_token, user_token),
                    timeout=12,
                )
                if r.status_code == 429:
                    time.sleep(2 * (attempt + 1))
                    continue
                if r.status_code != 200:
                    return None
                songs = (r.json().get("results") or {}).get("songs", {}).get("data", [])
                for item in songs:
                    attrs = item.get("attributes") or {}
                    cand_norm = normalize_scrobble_key(attrs.get("artistName", ""), attrs.get("name", ""))
                    if cand_norm == target_norm:
                        return str(item.get("id"))
                if songs:
                    return str(songs[0].get("id"))
                return None
            except Exception as exc:
                log.warning("Apple catalog search failed: %s", exc)
                return None
        return None

    def resolve_spotify_tracks(
        self,
        cfg: dict[str, str],
        spotify_tracks: list[dict[str, str]],
    ) -> list[str]:
        from concurrent.futures import ThreadPoolExecutor

        storefront = self.get_storefront(cfg)
        cached = storage.get_cached_apple_ids([t.get("spotify_id", "") for t in spotify_tracks])
        missing_isrcs = [
            t.get("isrc", "")
            for t in spotify_tracks
            if t.get("spotify_id", "") not in cached and t.get("isrc")
        ]
        isrc_map = self.lookup_isrc_batch(cfg, storefront, missing_isrcs) if missing_isrcs else {}

        unresolved_indices: list[int] = []
        pre_map: dict[int, str] = {}
        for idx, tr in enumerate(spotify_tracks):
            sp_id = tr.get("spotify_id", "")
            isrc = tr.get("isrc", "")
            apple_id = cached.get(sp_id) or (isrc_map.get(isrc) if isrc else None)
            if apple_id:
                pre_map[idx] = apple_id
            else:
                unresolved_indices.append(idx)

        if unresolved_indices:
            def _lookup(idx: int) -> tuple[int, Optional[str]]:
                tr = spotify_tracks[idx]
                return idx, self.search_catalog_song(cfg, storefront, tr.get("track", ""), tr.get("artist", ""))

            with ThreadPoolExecutor(max_workers=4) as pool:
                for idx, apple_id in pool.map(people.bound(_lookup), unresolved_indices):
                    if apple_id:
                        pre_map[idx] = apple_id

        resolved: list[str] = []
        seen_ids: set[str] = set()
        new_cache: dict[str, str] = {}
        for idx, tr in enumerate(spotify_tracks):
            apple_id = pre_map.get(idx)
            if not apple_id:
                continue
            sp_id = tr.get("spotify_id", "")
            if sp_id and sp_id not in cached:
                new_cache[sp_id] = apple_id
            if apple_id not in seen_ids:
                seen_ids.add(apple_id)
                resolved.append(apple_id)

        if new_cache:
            storage.save_cached_apple_ids(new_cache)
        return resolved

    def get_library_playlist_catalog_ids(
        self,
        cfg: dict[str, str],
        apple_playlist_id: str,
    ) -> set[str]:
        user_token = cfg.get("apple_user_token", "").strip()
        dev_token = self.get_developer_token(cfg)
        headers = self._apple_headers(dev_token, user_token)
        existing: set[str] = set()
        offset = 0
        for _ in range(10):
            r = self._http.get(
                f"{APPLE_API_BASE}/me/library/playlists/{apple_playlist_id}/tracks",
                params={"limit": 100, "offset": offset},
                headers=headers,
                timeout=15,
            )
            if r.status_code in (401, 403):
                raise TokenExpiredError("Apple Music token expired or unauthorized.")
            if r.status_code == 404:
                return set()
            if r.status_code != 200:
                break
            body = r.json()
            items = body.get("data", [])
            for it in items:
                play_params = (it.get("attributes") or {}).get("playParams") or {}
                cid = str(play_params.get("catalogId") or play_params.get("id") or "")
                if cid:
                    existing.add(cid)
            if not body.get("next") or not items:
                break
            offset += len(items)
        return existing

    def create_library_playlist(
        self,
        cfg: dict[str, str],
        name: str,
        description: str,
        song_ids: list[str],
    ) -> str:
        user_token = cfg.get("apple_user_token", "").strip()
        dev_token = self.get_developer_token(cfg)
        payload: dict[str, Any] = {
            "attributes": {
                "name": name.strip() or "Spotify Sync",
                "description": (description or "").strip(),
            }
        }
        if song_ids:
            payload["relationships"] = {
                "tracks": {
                    "data": [{"id": sid, "type": "songs"} for sid in song_ids[:100]]
                }
            }
        r = None
        for attempt in range(4):
            r = self._http.post(
                f"{APPLE_API_BASE}/me/library/playlists",
                headers=self._apple_headers(dev_token, user_token),
                json=payload,
                timeout=20,
            )
            if r.status_code == 429:
                wait_sec = min(15, int(r.headers.get("Retry-After") or (2 ** (attempt + 1))))
                time.sleep(wait_sec)
                continue
            break
        if r.status_code in (401, 403):
            raise TokenExpiredError("Apple Music token expired or unauthorized.")
        r.raise_for_status()
        items = r.json().get("data", [])
        if not items or not items[0].get("id"):
            raise RuntimeError("Apple Music did not return a playlist ID.")
        playlist_id = str(items[0]["id"])
        if len(song_ids) > 100:
            self.add_tracks_to_library_playlist(cfg, playlist_id, song_ids[100:])
        return playlist_id

    def add_tracks_to_library_playlist(
        self,
        cfg: dict[str, str],
        apple_playlist_id: str,
        song_ids: list[str],
    ) -> int:
        if not song_ids:
            return 0
        user_token = cfg.get("apple_user_token", "").strip()
        dev_token = self.get_developer_token(cfg)
        headers = self._apple_headers(dev_token, user_token)
        added = 0
        for start in range(0, len(song_ids), 100):
            chunk = song_ids[start : start + 100]
            r = None
            for attempt in range(4):
                r = self._http.post(
                    f"{APPLE_API_BASE}/me/library/playlists/{apple_playlist_id}/tracks",
                    headers=headers,
                    json={"data": [{"id": sid, "type": "songs"} for sid in chunk]},
                    timeout=20,
                )
                if r.status_code == 429:
                    wait_sec = min(15, int(r.headers.get("Retry-After") or (2 ** (attempt + 1))))
                    time.sleep(wait_sec)
                    continue
                break
            if r.status_code in (401, 403):
                raise TokenExpiredError("Apple Music token expired or unauthorized.")
            r.raise_for_status()
            added += len(chunk)
            if start + 100 < len(song_ids):
                time.sleep(0.5)
        return added

    def sync_spotify_playlist(
        self,
        cfg: dict[str, str],
        playlist_data: dict[str, Any],
        existing_apple_id: str = "",
    ) -> dict[str, Any]:
        if not cfg.get("apple_user_token", "").strip():
            raise RuntimeError("Connect Apple Music in Settings before syncing playlists.")
        song_ids = self.resolve_spotify_tracks(cfg, playlist_data.get("tracks", []))
        if not song_ids:
            raise RuntimeError("No tracks from this Spotify playlist matched in Apple Music.")

        if not existing_apple_id:
            new_id = self.create_library_playlist(
                cfg,
                name=playlist_data.get("name", "Spotify Playlist"),
                description=playlist_data.get("description", ""),
                song_ids=song_ids,
            )
            return {
                "apple_playlist_id": new_id,
                "matched_count": len(song_ids),
                "added_count": len(song_ids),
            }

        existing_ids = self.get_library_playlist_catalog_ids(cfg, existing_apple_id)
        to_add = [sid for sid in song_ids if sid not in existing_ids]
        added = self.add_tracks_to_library_playlist(cfg, existing_apple_id, to_add)
        return {
            "apple_playlist_id": existing_apple_id,
            "matched_count": len(song_ids),
            "added_count": added,
        }

    def fetch_library_songs(self, cfg: dict[str, str], max_pages: int = 10) -> list[dict[str, str]]:
        user_token = cfg.get("apple_user_token", "").strip()
        if not user_token:
            return []
        dev_token = self.get_developer_token(cfg)
        headers = self._apple_headers(dev_token, user_token)
        out: list[dict[str, str]] = []
        offset = 0
        for _ in range(max_pages):
            r = self._http.get(
                f"{APPLE_API_BASE}/me/library/songs",
                params={"limit": 100, "offset": offset},
                headers=headers,
                timeout=20,
            )
            if r.status_code in (401, 403):
                raise TokenExpiredError("Apple Music token expired or unauthorized.")
            if r.status_code != 200:
                break
            body = r.json()
            items = body.get("data", [])
            for item in items:
                attrs = item.get("attributes") or {}
                name = (attrs.get("name") or "").strip()
                artist = (attrs.get("artistName") or "").strip()
                if not name or not artist:
                    continue
                play_params = attrs.get("playParams") or {}
                catalog_id = str(play_params.get("catalogId") or item.get("id") or "")
                out.append(
                    {
                        "norm_key": normalize_scrobble_key(artist, name),
                        "track": name,
                        "artist": artist,
                        "album": (attrs.get("albumName") or "").strip(),
                        "artwork": _format_apple_artwork(attrs.get("artwork"), size=600),
                        "isrc": (attrs.get("isrc") or "").strip().upper(),
                        "apple_id": catalog_id,
                    }
                )
            if not body.get("next") or not items:
                break
            offset += len(items)
        return out

    def add_songs_to_library(self, cfg: dict[str, str], song_ids: list[str]) -> int:
        if not song_ids:
            return 0
        user_token = cfg.get("apple_user_token", "").strip()
        if not user_token:
            raise RuntimeError("Connect Apple Music in Settings first.")
        dev_token = self.get_developer_token(cfg)
        headers = self._apple_headers(dev_token, user_token)
        added = 0
        for start in range(0, len(song_ids), 25):
            chunk = song_ids[start : start + 25]
            r = self._http.post(
                f"{APPLE_API_BASE}/me/library",
                params={"ids[songs]": ",".join(chunk)},
                headers=headers,
                timeout=20,
            )
            if r.status_code in (401, 403):
                raise TokenExpiredError("Apple Music token expired or unauthorized.")
            r.raise_for_status()
            added += len(chunk)
        return added


class LastFmClient:
    def __init__(self, http: Optional[requests.Session] = None) -> None:
        self._http = http or requests.Session()
        self._last_now_playing_key: Optional[str] = None

    def _extract_artwork(self, item: dict[str, Any]) -> str:
        for img in reversed(item.get("image", [])):
            url = img.get("#text", "")
            if url:
                return url
        return ""

    def _fetch_recent_json(
        self,
        api_key: str,
        username: str,
        limit: int = 10,
        auth_server: str = "",
    ) -> dict[str, Any]:
        key = (api_key or "").strip()
        if key:
            r = self._http.get(
                LASTFM_API_BASE,
                params={
                    "method": "user.getRecentTracks",
                    "user": username,
                    "api_key": key,
                    "format": "json",
                    "limit": limit,
                },
                timeout=12,
            )
        else:
            portal = (auth_server or storage.get_config("apple_auth_server") or "").strip().rstrip("/")
            if not portal:
                raise RuntimeError("Enter a Last.fm Pro API key or use ListenBrainz (free, no API key needed).")
            r = self._http.get(
                f"{portal}/api/lastfm",
                params={"user": username, "limit": limit},
                timeout=12,
            )

        body: dict[str, Any] = {}
        try:
            body = r.json()
        except Exception:
            body = {}

        if body.get("error") == 33 or (r.status_code == 403 and "pro" in str(body.get("message", "")).lower()):
            return {
                "error": 33,
                "message": "Last.fm requires an active Last.fm Pro subscription for API keys. Enter your own Last.fm Pro API key or use ListenBrainz (100% free, no API key needed).",
            }
        if "error" in body:
            return body
        r.raise_for_status()
        return body

    def poll_state(
        self,
        api_key: str,
        username: str,
        catchup: bool = True,
        auth_server: str = "",
    ) -> tuple[Optional[SourceTrack], list[SourceTrack]]:
        if not username:
            return None, []

        body = self._fetch_recent_json(
            api_key=api_key,
            username=username,
            limit=10 if catchup else 1,
            auth_server=auth_server,
        )
        if "error" in body:
            raise RuntimeError(body.get("message", "Last.fm API error"))

        raw = body.get("recenttracks", {}).get("track", [])
        items = raw if isinstance(raw, list) else ([raw] if raw else [])
        if not items:
            return None, []

        now_item: Optional[SourceTrack] = None
        first = items[0]
        if first.get("@attr", {}).get("nowplaying") == "true":
            track_name = (first.get("name") or "").strip()
            artist_name = (first.get("artist", {}).get("#text") or "").strip()
            norm_key = normalize_scrobble_key(artist_name, track_name)
            if (
                track_name
                and artist_name
                and not storage.was_recently_scrobbled(norm_key, window_seconds=900)
            ):
                now_item = SourceTrack(
                    track=track_name,
                    artist=artist_name,
                    album=(first.get("album", {}).get("#text") or "").strip(),
                    artwork=self._extract_artwork(first),
                    source="lastfm",
                    dedupe_key=f"lfm:np:{int(time.time() // 60)}:{artist_name.lower()}:{track_name.lower()}",
                    session="np",
                )

        caught_up: list[SourceTrack] = []
        if catchup:
            scrobbles = [it for it in items if it.get("@attr", {}).get("nowplaying") != "true"]
            seeded = storage.seen_count("lastfm") == 0
            keys_to_mark: list[str] = []
            for it in scrobbles:
                uts = (it.get("date") or {}).get("uts", "")
                track_name = (it.get("name") or "").strip()
                artist_name = (it.get("artist", {}).get("#text") or "").strip()
                if not track_name or not artist_name or not uts:
                    continue
                dkey = f"lfm:{uts}:{artist_name.lower()}:{track_name.lower()}"
                keys_to_mark.append(dkey)
                norm_key = normalize_scrobble_key(artist_name, track_name)
                if (
                    not seeded
                    and not storage.is_seen("lastfm", dkey)
                    and not storage.was_recently_scrobbled(norm_key, window_seconds=900)
                ):
                    caught_up.append(
                        SourceTrack(
                            track=track_name,
                            artist=artist_name,
                            album=(it.get("album", {}).get("#text") or "").strip(),
                            artwork=self._extract_artwork(it),
                            source="lastfm",
                            dedupe_key=dkey,
                            played_at=int(uts) if str(uts).isdigit() else 0,
                        )
                    )
            if keys_to_mark:
                storage.mark_seen("lastfm", keys_to_mark)
            caught_up.reverse()

        return now_item, caught_up

    def poll_tracks(
        self,
        api_key: str,
        username: str,
        catchup: bool = True,
        auth_server: str = "",
    ) -> list[SourceTrack]:
        now_item, history = self.poll_state(api_key, username, catchup=catchup, auth_server=auth_server)
        results = list(history)
        if now_item is None:
            self._last_now_playing_key = None
        else:
            np_key = f"lfm:np:{now_item.artist.lower()}:{now_item.track.lower()}"
            if np_key != self._last_now_playing_key:
                self._last_now_playing_key = np_key
                results.append(now_item)
        return results

    def get_auth_url(self, api_key: str, callback_url: str) -> str:
        qs = urllib.parse.urlencode({"api_key": api_key.strip(), "cb": callback_url})
        return f"https://www.last.fm/api/auth/?{qs}"

    def exchange_token(self, api_key: str, api_secret: str, token: str) -> dict[str, str]:
        params = {
            "method": "auth.getSession",
            "api_key": api_key.strip(),
            "token": token.strip(),
        }
        params["api_sig"] = sign_lastfm_params(params, api_secret)
        params["format"] = "json"
        r = self._http.get(LASTFM_API_BASE, params=params, timeout=12)
        r.raise_for_status()
        body = r.json()
        if "error" in body:
            raise RuntimeError(body.get("message", "Last.fm auth failed"))
        sess = body.get("session") or {}
        sk = sess.get("key", "")
        name = sess.get("name", "")
        if not sk:
            raise RuntimeError("Last.fm did not return a session key")
        return {"session_key": sk, "username": name}

    def already_on_lastfm(
        self,
        api_key: str,
        username: str,
        artist: str,
        track: str,
        window_seconds: int = 900,
        played_at: Optional[int] = None,
    ) -> bool:
        if not api_key or not username:
            return False
        now_uts = int(time.time())
        ref_ts = int(played_at or now_uts)
        if now_uts - ref_ts > 3 * 3600:
            return False
        target_norm = normalize_scrobble_key(artist, track)
        try:
            r = self._http.get(
                LASTFM_API_BASE,
                params={
                    "method": "user.getRecentTracks",
                    "user": username,
                    "api_key": api_key,
                    "format": "json",
                    "limit": 5,
                },
                timeout=10,
            )
            r.raise_for_status()
            body = r.json()
            raw = body.get("recenttracks", {}).get("track", [])
            items = raw if isinstance(raw, list) else ([raw] if raw else [])
            for item in items:
                item_track = (item.get("name") or "").strip()
                item_artist = (item.get("artist", {}).get("#text") or "").strip()
                if normalize_scrobble_key(item_artist, item_track) != target_norm:
                    continue
                if item.get("@attr", {}).get("nowplaying") == "true":
                    if now_uts - ref_ts <= window_seconds:
                        return True
                    continue
                uts_raw = (item.get("date") or {}).get("uts", "")
                try:
                    if uts_raw and abs(ref_ts - int(uts_raw)) <= window_seconds:
                        return True
                except ValueError:
                    continue
        except Exception as exc:
            log.warning("Last.fm duplicate check failed: %s", exc)
        return False

    def _signed_post(self, api_secret: str, params: dict[str, str]) -> dict[str, Any]:
        params["api_sig"] = sign_lastfm_params(params, api_secret)
        params["format"] = "json"
        r = self._http.post(LASTFM_API_BASE, data=params, timeout=12)
        try:
            body = r.json()
        except ValueError:
            body = {}
        if not body:
            r.raise_for_status()
        return body

    def love(self, cfg: dict[str, str], artist: str, track: str, on: bool) -> None:
        body = self._signed_post(cfg["lastfm_api_secret"], {
            "method": "track.love" if on else "track.unlove", "api_key": cfg["lastfm_api_key"], "sk": cfg["lastfm_session_key"], "artist": artist, "track": track,
        })
        if "error" in body:
            raise RuntimeError(body.get("message") or "Last.fm didn't accept that.")

    def update_now_playing(
        self,
        api_key: str,
        api_secret: str,
        session_key: str,
        artist: str,
        track: str,
        album: str = "",
        duration: int = 0,
    ) -> bool:
        if not api_key or not api_secret or not session_key:
            return False
        params: dict[str, str] = {
            "method": "track.updateNowPlaying",
            "api_key": api_key.strip(),
            "sk": session_key.strip(),
            "artist": artist.strip(),
            "track": track.strip(),
        }
        if album.strip():
            params["album"] = album.strip()
        if duration and duration > 0:
            params["duration"] = str(int(duration))
        try:
            body = self._signed_post(api_secret, params)
            return "error" not in body
        except Exception as exc:
            log.debug("Last.fm now playing failed: %s", exc)
            return False

    def submit_scrobble(
        self,
        api_key: str,
        api_secret: str,
        session_key: str,
        username: str,
        artist: str,
        track: str,
        album: str = "",
        dedupe_key: str = "",
        timestamp: Optional[int] = None,
        duration: int = 0,
    ) -> SubmitResult:
        if not api_key or not api_secret or not session_key:
            return False, "Last.fm scrobbler is not authorized", False

        ts = int(timestamp) if timestamp else int(time.time())
        norm_key = normalize_scrobble_key(artist, track)
        if dedupe_key and storage.has_scrobbled_dedupe_key(dedupe_key, "lastfm"):
            return False, "Already scrobbled", False
        if storage.client_has_scrobble("lastfm", norm_key, ts, dedupe_window(duration)):
            return False, "Already scrobbled", False
        if self.already_on_lastfm(api_key, username, artist, track, window_seconds=dedupe_window(duration) * 2, played_at=ts):
            storage.record_scrobble(
                dedupe_key=dedupe_key,
                norm_key=norm_key,
                track=track,
                artist=artist,
                status="duplicate",
                detail="Already scrobbled on Last.fm",
                scrobbled_at=ts,
                client="lastfm",
            )
            return False, "Already on Last.fm", False

        params: dict[str, str] = {
            "method": "track.scrobble",
            "api_key": api_key.strip(),
            "sk": session_key.strip(),
            "artist": artist.strip(),
            "track": track.strip(),
            "timestamp": str(ts),
        }
        if album.strip():
            params["album"] = album.strip()
        if duration and duration > 0:
            params["duration"] = str(int(duration))

        try:
            body = self._signed_post(api_secret, params)
        except Exception as exc:
            storage.record_scrobble(dedupe_key, norm_key, track, artist, "failed", str(exc), ts, client="lastfm")
            return False, str(exc), True

        if "error" in body:
            err_code = body.get("error")
            msg = body.get("message", "Last.fm scrobble error")
            if err_code in LASTFM_AUTH_CODES:
                storage.set_token_health("lastfm", False, msg)
            storage.record_scrobble(dedupe_key, norm_key, track, artist, "failed", msg, ts, client="lastfm")
            return False, msg, err_code in LASTFM_RETRYABLE_CODES

        attr = (body.get("scrobbles") or {}).get("@attr") or {}
        if str(attr.get("ignored", "0")) not in ("0", ""):
            scrob = (body.get("scrobbles") or {}).get("scrobble") or {}
            if isinstance(scrob, list):
                scrob = scrob[0] if scrob else {}
            ignored = scrob.get("ignoredMessage") or {}
            msg = f"Ignored by Last.fm: {ignored.get('#text') or ignored.get('code') or 'filtered'}"
            storage.record_scrobble(dedupe_key, norm_key, track, artist, "failed", msg, ts, client="lastfm")
            return False, msg, False

        storage.set_token_health("lastfm", True, "Connected")
        storage.record_scrobble(dedupe_key, norm_key, track, artist, "scrobbled", "", ts, client="lastfm")
        return True, "Scrobbled", False

    def scrobble_track(
        self,
        api_key: str,
        api_secret: str,
        session_key: str,
        username: str,
        artist: str,
        track: str,
        album: str = "",
        dedupe_key: str = "",
        timestamp: Optional[int] = None,
        duration: int = 0,
    ) -> tuple[bool, str]:
        ok, msg, _ = self.submit_scrobble(
            api_key, api_secret, session_key, username, artist, track,
            album=album, dedupe_key=dedupe_key, timestamp=timestamp, duration=duration,
        )
        return ok, msg

    def test_connection(self, api_key: str, username: str, auth_server: str = "") -> dict[str, Any]:
        if not username:
            return {"ok": False, "error": "Username is required."}
        try:
            body = self._fetch_recent_json(
                api_key=api_key,
                username=username,
                limit=1,
                auth_server=auth_server,
            )
            if "error" in body:
                return {"ok": False, "error": body.get("message", "API error")}
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def is_ignored_track(artist: str, track: str, keywords_csv: str) -> bool:
    raw = (keywords_csv or "").strip()
    if not raw:
        return False
    haystack = f"{artist} {track}".lower()
    for part in raw.split(","):
        kw = part.strip().lower()
        if kw and kw in haystack:
            return True
    return False


def in_quiet_hours(start_str: str, end_str: str, current_hour: Optional[int] = None) -> bool:
    s = (start_str or "").strip()
    e = (end_str or "").strip()
    if not s or not e:
        return False
    try:
        start_h = int(s.split(":")[0]) % 24
        end_h = int(e.split(":")[0]) % 24
    except ValueError:
        return False
    if start_h == end_h:
        return False
    now_h = current_hour if current_hour is not None else time.localtime().tm_hour
    if start_h < end_h:
        return start_h <= now_h < end_h
    return now_h >= start_h or now_h < end_h


def parse_apple_song_url(url: str) -> Optional[tuple[str, str]]:
    parsed = urllib.parse.urlparse((url or "").strip())
    if "music.apple.com" not in (parsed.netloc or "").lower():
        return None
    parts = [p for p in parsed.path.split("/") if p]
    storefront = parts[0].lower() if parts and len(parts[0]) == 2 else "us"
    qs = urllib.parse.parse_qs(parsed.query)
    if "i" in qs and qs["i"] and qs["i"][0].isdigit():
        return storefront, qs["i"][0]
    if parts and parts[-1].isdigit():
        return storefront, parts[-1]
    return None


def fetch_apple_song_by_id(
    apple_client: AppleMusicClient,
    cfg: dict[str, str],
    storefront: str,
    song_id: str,
) -> Optional[dict[str, str]]:
    dev_token = apple_client.get_developer_token(cfg)
    r = apple_client._http.get(
        f"{APPLE_API_BASE}/catalog/{storefront}/songs/{song_id}",
        headers={
            "Authorization": f"Bearer {dev_token}",
            "Origin": APPLE_WEB_BASE,
            "Referer": f"{APPLE_WEB_BASE}/",
        },
        timeout=12,
    )
    if r.status_code != 200:
        return None
    items = r.json().get("data", [])
    if not items:
        return None
    attrs = items[0].get("attributes") or {}
    return {
        "apple_id": str(items[0].get("id") or song_id),
        "track": (attrs.get("name") or "").strip(),
        "artist": (attrs.get("artistName") or "").strip(),
        "album": (attrs.get("albumName") or "").strip(),
        "isrc": (attrs.get("isrc") or "").strip().upper(),
        "artwork": _format_apple_artwork(attrs.get("artwork")),
        "apple_url": attrs.get("url") or f"https://music.apple.com/{storefront}/song/{song_id}",
    }


class ListenBrainzClient:
    BASE = "https://api.listenbrainz.org/1"

    def __init__(self, http: Optional[requests.Session] = None) -> None:
        self._http = http or requests.Session()
        self._last_now_playing_key: Optional[str] = None

    def resolve_base(self, base_url: str = "") -> str:
        raw = (base_url or "").strip().rstrip("/")
        if not raw:
            return self.BASE
        if raw.endswith("api.listenbrainz.org"):
            return f"{raw}/1"
        return raw

    def _headers(self, token: str = "") -> dict[str, str]:
        tok = (token or "").strip()
        return {"Authorization": f"Token {tok}"} if tok else {}

    def poll_state(
        self,
        username: str,
        catchup: bool = True,
        base_url: str = "",
        token: str = "",
    ) -> tuple[Optional[SourceTrack], list[SourceTrack]]:
        user = (username or "").strip()
        if not user:
            return None, []

        base = self.resolve_base(base_url)
        headers = self._headers(token)
        now_item: Optional[SourceTrack] = None
        caught_up: list[SourceTrack] = []
        try:
            r = self._http.get(
                f"{base}/user/{urllib.parse.quote(user)}/playing-now",
                headers=headers,
                timeout=10,
            )
            if r.status_code == 200:
                listens = (r.json().get("payload") or {}).get("listens") or []
                if listens:
                    meta = listens[0].get("track_metadata") or {}
                    track_name = (meta.get("track_name") or "").strip()
                    artist_name = (meta.get("artist_name") or "").strip()
                    norm_key = normalize_scrobble_key(artist_name, track_name)
                    if (
                        track_name
                        and artist_name
                        and not storage.was_recently_scrobbled(norm_key, window_seconds=900)
                    ):
                        add_info = meta.get("additional_info") or {}
                        try:
                            np_duration = int(add_info.get("duration_ms") or 0) // 1000 or int(add_info.get("duration") or 0)
                        except (TypeError, ValueError):
                            np_duration = 0
                        now_item = SourceTrack(
                            track=track_name,
                            artist=artist_name,
                            album=(meta.get("release_name") or "").strip(),
                            source="listenbrainz",
                            dedupe_key=f"lb:np:{int(time.time() // 60)}:{artist_name.lower()}:{track_name.lower()}",
                            isrc=(add_info.get("isrc") or "").strip().upper(),
                            duration=np_duration,
                            session="np",
                        )
        except Exception as exc:
            log.warning("ListenBrainz playing-now poll failed: %s", exc)

        if catchup:
            try:
                r = self._http.get(
                    f"{base}/user/{urllib.parse.quote(user)}/listens",
                    params={"count": 10},
                    headers=headers,
                    timeout=10,
                )
                if r.status_code == 200:
                    listens = (r.json().get("payload") or {}).get("listens") or []
                    seeded = storage.seen_count("listenbrainz") == 0
                    keys_to_mark: list[str] = []
                    for item in listens:
                        ts = str(item.get("listened_at") or "")
                        meta = item.get("track_metadata") or {}
                        track_name = (meta.get("track_name") or "").strip()
                        artist_name = (meta.get("artist_name") or "").strip()
                        if not track_name or not artist_name or not ts:
                            continue
                        dkey = f"lb:{ts}:{artist_name.lower()}:{track_name.lower()}"
                        keys_to_mark.append(dkey)
                        norm_key = normalize_scrobble_key(artist_name, track_name)
                        if (
                            not seeded
                            and not storage.is_seen("listenbrainz", dkey)
                            and not storage.was_recently_scrobbled(norm_key, window_seconds=900)
                        ):
                            add_info = meta.get("additional_info") or {}
                            caught_up.append(
                                SourceTrack(
                                    track=track_name,
                                    artist=artist_name,
                                    album=(meta.get("release_name") or "").strip(),
                                    source="listenbrainz",
                                    dedupe_key=dkey,
                                    isrc=(add_info.get("isrc") or "").strip().upper(),
                                    played_at=int(ts) if ts.isdigit() else 0,
                                    duration=int((add_info.get("duration_ms") or 0) // 1000) if str(add_info.get("duration_ms") or "").isdigit() else 0,
                                )
                            )
                    if keys_to_mark:
                        storage.mark_seen("listenbrainz", keys_to_mark)
                    caught_up.reverse()
            except Exception as exc:
                log.warning("ListenBrainz listens poll failed: %s", exc)

        return now_item, caught_up

    def poll_tracks(
        self,
        username: str,
        catchup: bool = True,
        base_url: str = "",
        token: str = "",
    ) -> list[SourceTrack]:
        now_item, history = self.poll_state(username, catchup=catchup, base_url=base_url, token=token)
        results = list(history)
        if now_item is None:
            self._last_now_playing_key = None
        else:
            np_key = f"lb:np:{now_item.artist.lower()}:{now_item.track.lower()}"
            if np_key != self._last_now_playing_key:
                self._last_now_playing_key = np_key
                results.append(now_item)
        return results

    def _listen_meta(
        self,
        artist: str,
        track: str,
        album: str = "",
        duration: int = 0,
        isrc: str = "",
        source: str = "",
    ) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "artist_name": artist.strip(),
            "track_name": track.strip(),
        }
        if album.strip():
            meta["release_name"] = album.strip()
        info: dict[str, Any] = {"submission_client": "Nowheard"}
        if duration and duration > 0:
            info["duration_ms"] = int(duration) * 1000
        if isrc:
            info["isrc"] = isrc
        if source:
            info["music_service_name"] = source.split(":")[0]
        meta["additional_info"] = info
        return meta

    def playing_now(
        self,
        token: str,
        artist: str,
        track: str,
        album: str = "",
        duration: int = 0,
        base_url: str = "",
    ) -> bool:
        tok = (token or "").strip()
        if not tok:
            return False
        payload = {
            "listen_type": "playing_now",
            "payload": [{"track_metadata": self._listen_meta(artist, track, album, duration)}],
        }
        try:
            r = self._http.post(
                f"{self.resolve_base(base_url)}/submit-listens",
                headers={"Authorization": f"Token {tok}"},
                json=payload,
                timeout=10,
            )
            return r.status_code in (200, 201, 204)
        except Exception as exc:
            log.debug("ListenBrainz playing_now failed: %s", exc)
            return False

    def submit(
        self,
        token: str,
        artist: str,
        track: str,
        album: str = "",
        timestamp: Optional[int] = None,
        base_url: str = "",
        duration: int = 0,
        isrc: str = "",
        source: str = "",
    ) -> SubmitResult:
        tok = (token or "").strip()
        if not tok:
            return False, "ListenBrainz token is required", False
        base = self.resolve_base(base_url)
        ts = int(timestamp) if timestamp else int(time.time())
        norm_key = normalize_scrobble_key(artist, track)
        if storage.client_has_scrobble("listenbrainz", norm_key, ts, dedupe_window(duration)):
            return False, "Already scrobbled", False
        payload = {
            "listen_type": "single",
            "payload": [{"listened_at": ts, "track_metadata": self._listen_meta(artist, track, album, duration, isrc, source)}],
        }
        try:
            r = self._http.post(
                f"{base}/submit-listens",
                headers={"Authorization": f"Token {tok}"},
                json=payload,
                timeout=10,
            )
        except Exception as exc:
            return False, str(exc), True
        if r.status_code in (200, 201, 204):
            storage.record_scrobble(
                dedupe_key=f"lb_out:{ts}:{artist.lower()}:{track.lower()}",
                norm_key=norm_key,
                track=track,
                artist=artist,
                status="scrobbled",
                scrobbled_at=ts,
                client="listenbrainz",
            )
            storage.set_token_health("listenbrainz", True, "Connected")
            return True, "Submitted", False
        detail = ""
        try:
            detail = str((r.json() or {}).get("error") or "")
        except Exception:
            detail = (r.text or "")[:120]
        msg = f"HTTP {r.status_code}" + (f": {detail}" if detail else "")
        if r.status_code == 401:
            storage.set_token_health("listenbrainz", False, msg)
        retry = r.status_code in (401, 408, 429) or r.status_code >= 500
        return False, msg, retry

    def submit_listen(
        self,
        token: str,
        artist: str,
        track: str,
        album: str = "",
        timestamp: Optional[int] = None,
        base_url: str = "",
        duration: int = 0,
    ) -> tuple[bool, str]:
        ok, msg, _ = self.submit(token, artist, track, album, timestamp, base_url, duration)
        return ok, msg

    def test_connection(
        self,
        username: str = "",
        token: str = "",
        base_url: str = "",
    ) -> dict[str, Any]:
        tok = (token or "").strip()
        user = (username or "").strip()
        base = self.resolve_base(base_url)
        headers = self._headers(tok)
        if tok:
            try:
                r = self._http.get(
                    f"{base}/validate-token",
                    headers=headers,
                    timeout=10,
                )
                if r.status_code == 200:
                    body = r.json()
                    if body.get("valid"):
                        return {"ok": True, "username": body.get("user_name", user) or "Token valid"}
                    return {"ok": False, "error": body.get("message", "Invalid token.")}
                if r.status_code not in (404, 405):
                    r.raise_for_status()
            except Exception as exc:
                if not user:
                    return {"ok": False, "error": str(exc)}
        if user:
            try:
                r = self._http.get(
                    f"{base}/user/{urllib.parse.quote(user)}/listens",
                    params={"count": 1},
                    headers=headers,
                    timeout=10,
                )
                if r.status_code == 404:
                    return {"ok": False, "error": "User not found on this ListenBrainz server."}
                r.raise_for_status()
                listens = (r.json().get("payload") or {}).get("listens") or []
                return {"ok": True, "username": f"{user} ({len(listens)} recent fetched)"}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": "Enter a username or user token."}


class SoundCloudClient:
    API_BASE = "https://api-v2.soundcloud.com"

    def __init__(self, http: Optional[requests.Session] = None) -> None:
        self._http = http or requests.Session()
        self._client_id: Optional[str] = None
        self._client_id_exp: float = 0.0

    def get_client_id(self) -> str:
        if self._client_id and time.time() < self._client_id_exp:
            return self._client_id
        headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
        home = self._http.get("https://soundcloud.com", headers=headers, timeout=12)
        home.raise_for_status()
        scripts = re.findall(r'src="(https://a-v2\.sndcdn\.com/assets/[^"]+\.js)"', home.text)
        for js_url in reversed(scripts[-8:]):
            try:
                js = self._http.get(js_url, headers=headers, timeout=12)
                if js.status_code != 200:
                    continue
                m = re.search(r'client_id:"([A-Za-z0-9]{24,40})"', js.text)
                if m:
                    self._client_id = m.group(1)
                    self._client_id_exp = time.time() + 12 * 3600
                    return self._client_id
            except Exception:
                continue
        raise RuntimeError("Could not obtain SoundCloud client ID.")

    def resolve_url(self, raw_url: str) -> Optional[dict[str, Any]]:
        cid = self.get_client_id()
        r = self._http.get(
            f"{self.API_BASE}/resolve",
            params={"url": raw_url.strip(), "client_id": cid},
            timeout=12,
        )
        if r.status_code != 200:
            return None
        return r.json()

    def fetch_user_likes(self, username_or_url: str, limit: int = 200) -> list[dict[str, str]]:
        val = (username_or_url or "").strip()
        if not val:
            return []
        profile_url = val if val.startswith("http") else f"https://soundcloud.com/{val.lstrip('@')}"
        user_obj = self.resolve_url(profile_url)
        if not user_obj or not user_obj.get("id"):
            raise RuntimeError("SoundCloud profile not found.")
        cid = self.get_client_id()
        r = self._http.get(
            f"{self.API_BASE}/users/{user_obj['id']}/track_likes",
            params={"client_id": cid, "limit": min(200, limit)},
            timeout=15,
        )
        r.raise_for_status()
        out: list[dict[str, str]] = []
        for item in r.json().get("collection", []):
            tr = item.get("track") or {}
            title = (tr.get("title") or "").strip()
            artist = ((tr.get("user") or {}).get("username") or "").strip()
            if not title or not artist:
                continue
            if " - " in title:
                parts = title.split(" - ", 1)
                artist = parts[0].strip() or artist
                title = parts[1].strip() or title
            art = (tr.get("artwork_url") or "").replace("-large", "-t500x500")
            out.append(
                {
                    "norm_key": normalize_scrobble_key(artist, title),
                    "track": title,
                    "artist": artist,
                    "album": "",
                    "artwork": art,
                    "isrc": ((tr.get("publisher_metadata") or {}).get("isrc") or "").strip().upper(),
                    "soundcloud_url": tr.get("permalink_url") or "",
                }
            )
        return out


class YouTubeMusicClient:
    def __init__(self, http: Optional[requests.Session] = None) -> None:
        self._http = http or requests.Session()

    def parse_video_id(self, raw_url: str) -> Optional[str]:
        parsed = urllib.parse.urlparse((raw_url or "").strip())
        host = (parsed.netloc or "").lower()
        if "youtube.com" not in host and "youtu.be" not in host:
            return None
        if "youtu.be" in host:
            vid = parsed.path.strip("/").split("/")[0]
            return vid if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else None
        qs = urllib.parse.parse_qs(parsed.query)
        vid = (qs.get("v") or [""])[0]
        return vid if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else None

    def parse_playlist_id(self, raw_url: str) -> Optional[str]:
        parsed = urllib.parse.urlparse((raw_url or "").strip())
        host = (parsed.netloc or "").lower()
        if "youtube.com" not in host:
            return None
        qs = urllib.parse.parse_qs(parsed.query)
        lid = (qs.get("list") or [""])[0]
        return lid if lid else None

    def fetch_track_metadata(self, raw_url: str) -> Optional[dict[str, str]]:
        vid = self.parse_video_id(raw_url)
        if not vid:
            return None
        watch_url = f"https://www.youtube.com/watch?v={vid}"
        r = self._http.get(
            "https://www.youtube.com/oembed",
            params={"url": watch_url, "format": "json"},
            timeout=10,
        )
        if r.status_code != 200:
            return None
        body = r.json()
        title = (body.get("title") or "").strip()
        author = (body.get("author_name") or "").strip()
        author = re.sub(r"\s*-\s*Topic$", "", author, flags=re.IGNORECASE).strip()
        if " - " in title and (not author or author.lower() in title.lower()):
            parts = title.split(" - ", 1)
            author = parts[0].strip()
            title = parts[1].strip()
        title = re.sub(r"\s*[\(\[](Official\s+(Music\s+)?Video|Official\s+Audio|Lyric\s+Video|HD|4K)[\)\]]", "", title, flags=re.IGNORECASE).strip()
        return {
            "ytmusic_id": vid,
            "track": title,
            "artist": author,
            "album": "",
            "artwork": body.get("thumbnail_url") or "",
            "ytmusic_url": f"https://music.youtube.com/watch?v={vid}",
        }

    def fetch_public_playlist(self, playlist_url: str) -> list[dict[str, str]]:
        lid = self.parse_playlist_id(playlist_url)
        if not lid:
            raise RuntimeError("Enter a valid YouTube Music or YouTube playlist URL.")
        r = self._http.get(
            f"https://www.youtube.com/playlist?list={urllib.parse.quote(lid)}",
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"},
            timeout=15,
        )
        r.raise_for_status()
        m = re.search(r"var ytInitialData = (\{.*?\});</script>", r.text)
        if not m:
            raise RuntimeError("Could not read playlist tracks. Make sure the playlist is Public or Unlisted.")
        import json as _json
        data = _json.loads(m.group(1))
        out: list[dict[str, str]] = []

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                if "playlistVideoRenderer" in node:
                    v = node["playlistVideoRenderer"]
                    vid = v.get("videoId") or ""
                    runs = (v.get("title") or {}).get("runs") or []
                    title = runs[0].get("text", "").strip() if runs else ""
                    by_runs = (v.get("shortBylineText") or {}).get("runs") or []
                    artist = by_runs[0].get("text", "").strip() if by_runs else ""
                    artist = re.sub(r"\s*-\s*Topic$", "", artist, flags=re.IGNORECASE).strip()
                    if " - " in title and (not artist or artist.lower() in title.lower()):
                        parts = title.split(" - ", 1)
                        artist = parts[0].strip()
                        title = parts[1].strip()
                    title = re.sub(r"\s*[\(\[](Official\s+(Music\s+)?Video|Official\s+Audio|Lyric\s+Video)[\)\]]", "", title, flags=re.IGNORECASE).strip()
                    thumbs = (v.get("thumbnail") or {}).get("thumbnails") or []
                    art = thumbs[-1].get("url", "") if thumbs else ""
                    if title and artist:
                        out.append(
                            {
                                "norm_key": normalize_scrobble_key(artist, title),
                                "track": title,
                                "artist": artist,
                                "album": "",
                                "artwork": art,
                                "isrc": "",
                                "ytmusic_id": vid,
                            }
                        )
                for val in node.values():
                    walk(val)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(data)
        return out


class PlexSourceClient:
    def __init__(self, http: Optional[requests.Session] = None) -> None:
        self._http = http or requests.Session()

    def test_connection(self, url: str, token: str) -> tuple[bool, str]:
        base = (url or "").strip().rstrip("/")
        if not base or not token:
            return False, "Plex URL and token are required."
        r = self._http.get(
            f"{base}/status/sessions",
            headers={"X-Plex-Token": token.strip(), "Accept": "application/json"},
            timeout=10,
        )
        if r.status_code == 401:
            return False, "Invalid Plex token."
        r.raise_for_status()
        size = r.json().get("MediaContainer", {}).get("size", 0)
        return True, f"Connected to Plex ({size} active session(s))."

    def poll_tracks(self, url: str, token: str, user_filter: str = "") -> list[SourceTrack]:
        base = (url or "").strip().rstrip("/")
        if not base or not token:
            return []
        r = self._http.get(
            f"{base}/status/sessions",
            headers={"X-Plex-Token": token.strip(), "Accept": "application/json"},
            timeout=10,
        )
        r.raise_for_status()
        items = r.json().get("MediaContainer", {}).get("Metadata") or []
        allowed = {u.strip().lower() for u in (user_filter or "").split(",") if u.strip()}
        out: list[SourceTrack] = []
        for m in items:
            if (m.get("type") or "").lower() != "track":
                continue
            player = m.get("Player") or {}
            state = (player.get("state") or "").lower()
            user_title = ((m.get("User") or {}).get("title") or "").strip().lower()
            if allowed and user_title not in allowed:
                continue
            track = (m.get("title") or "").strip()
            artist = (m.get("originalTitle") or m.get("grandparentTitle") or "").strip()
            album = (m.get("parentTitle") or "").strip()
            if not track or not artist:
                continue
            rating_key = str(m.get("ratingKey") or normalize_scrobble_key(artist, track))
            session_id = str((m.get("Session") or {}).get("id") or player.get("machineIdentifier") or m.get("sessionKey") or "plex")
            out.append(
                SourceTrack(
                    track=track,
                    artist=artist,
                    album=album,
                    source="plex",
                    dedupe_key=f"plex:{rating_key}",
                    duration=int((m.get("duration") or 0) // 1000),
                    position=float(m.get("viewOffset") or 0) / 1000.0,
                    session=session_id,
                    playing=state == "playing",
                )
            )
        return out

    def parse_webhook(self, payload: dict[str, Any], user_filter: str = "") -> Optional[SourceTrack]:
        event = (payload.get("event") or "").lower()
        kinds = {
            "media.play": "play",
            "media.resume": "play",
            "media.scrobble": "scrobble",
            "media.pause": "pause",
            "media.stop": "stop",
        }
        if event not in kinds:
            return None
        meta = payload.get("Metadata") or {}
        if (meta.get("type") or "").lower() != "track":
            return None
        allowed = {u.strip().lower() for u in (user_filter or "").split(",") if u.strip()}
        acct = ((payload.get("Account") or {}).get("title") or "").strip().lower()
        if allowed and acct not in allowed:
            return None
        track = (meta.get("title") or "").strip()
        artist = (meta.get("originalTitle") or meta.get("grandparentTitle") or "").strip()
        album = (meta.get("parentTitle") or "").strip()
        if not track or not artist:
            return None
        key = str(meta.get("ratingKey") or normalize_scrobble_key(artist, track))
        duration = int((meta.get("duration") or 0) // 1000)
        offset = float(meta.get("viewOffset") or 0) / 1000.0
        played_at = 0
        if kinds[event] == "scrobble":
            played_at = int(time.time() - (offset if offset > 0 else duration * 0.9))
        return SourceTrack(
            track=track,
            artist=artist,
            album=album,
            source="plex",
            dedupe_key=f"plex-wh:{key}",
            duration=duration,
            position=offset if offset > 0 else None,
            session=str((payload.get("Player") or {}).get("uuid") or "plex-wh"),
            playing=kinds[event] == "play",
            event=kinds[event],
            played_at=played_at,
        )


class JellyfinSourceClient:
    def __init__(self, http: Optional[requests.Session] = None) -> None:
        self._http = http or requests.Session()

    def test_connection(self, url: str, api_key: str) -> tuple[bool, str]:
        base = (url or "").strip().rstrip("/")
        if not base or not api_key:
            return False, "Jellyfin URL and API key are required."
        r = self._http.get(
            f"{base}/System/Info",
            headers={"X-Emby-Token": api_key.strip()},
            timeout=10,
        )
        if r.status_code in (401, 403):
            return False, "Invalid Jellyfin API key."
        r.raise_for_status()
        name = r.json().get("ServerName") or "Jellyfin"
        return True, f"Connected to {name}."

    def poll_tracks(self, url: str, api_key: str, user_filter: str = "") -> list[SourceTrack]:
        base = (url or "").strip().rstrip("/")
        if not base or not api_key:
            return []
        r = self._http.get(
            f"{base}/Sessions",
            params={"ActiveWithinSeconds": 960},
            headers={"X-Emby-Token": api_key.strip()},
            timeout=10,
        )
        r.raise_for_status()
        sessions = r.json() or []
        allowed = {u.strip().lower() for u in (user_filter or "").split(",") if u.strip()}
        out: list[SourceTrack] = []
        for s in sessions:
            item = s.get("NowPlayingItem") or {}
            if (item.get("Type") or "").lower() != "audio":
                continue
            pstate = s.get("PlayState") or {}
            uname = (s.get("UserName") or "").strip().lower()
            if allowed and uname not in allowed:
                continue
            track = (item.get("Name") or "").strip()
            artists = item.get("Artists") or []
            artist = (artists[0] if artists else item.get("AlbumArtist") or "").strip()
            album = (item.get("Album") or "").strip()
            if not track or not artist:
                continue
            item_id = str(item.get("Id") or normalize_scrobble_key(artist, track))
            out.append(
                SourceTrack(
                    track=track,
                    artist=artist,
                    album=album,
                    source="jellyfin",
                    dedupe_key=f"jellyfin:{item_id}",
                    duration=int((item.get("RunTimeTicks") or 0) // 10_000_000),
                    position=float(pstate.get("PositionTicks") or 0) / 10_000_000.0,
                    session=str(s.get("Id") or s.get("DeviceId") or "jellyfin"),
                    playing=not pstate.get("IsPaused"),
                )
            )
        return out

    def parse_webhook(self, payload: dict[str, Any], user_filter: str = "") -> Optional[SourceTrack]:
        notif = (payload.get("NotificationType") or "").lower()
        kinds = {"playbackstart": "play", "playbackprogress": "progress", "playbackstop": "stop", "": "scrobble"}
        if notif not in kinds:
            return None
        item_type = (payload.get("ItemType") or "").lower()
        if item_type and item_type != "audio":
            return None
        allowed = {u.strip().lower() for u in (user_filter or "").split(",") if u.strip()}
        uname = (payload.get("NotificationUsername") or payload.get("Username") or "").strip().lower()
        if allowed and uname not in allowed:
            return None
        track, artist, album = (
            str(value or "").replace('\\"', '"').strip()
            for value in (payload.get("Name") or payload.get("Track"), payload.get("Artist") or payload.get("AlbumArtist"), payload.get("Album"))
        )
        if not track or not artist:
            return None
        item_id = str(payload.get("ItemId") or normalize_scrobble_key(artist, track))

        def _ticks(name: str) -> float:
            try:
                return float(payload.get(name) or 0) / 10_000_000.0
            except (TypeError, ValueError):
                return 0.0

        duration = int(_ticks("RunTimeTicks"))
        position = _ticks("PlaybackPositionTicks")
        kind = kinds[notif]
        completed = str(payload.get("PlayedToCompletion") or "").lower() == "true"
        if kind == "stop" and completed and duration:
            position = max(position, float(duration))
        paused = str(payload.get("IsPaused") or "").lower() == "true"
        return SourceTrack(
            track=track,
            artist=artist,
            album=album,
            source="jellyfin",
            dedupe_key=f"jellyfin-wh:{item_id}",
            duration=duration,
            position=position if position > 0 or kind != "scrobble" else None,
            session=str(payload.get("DeviceId") or payload.get("UserId") or "jellyfin-wh"),
            playing=kind in ("play", "progress") and not paused,
            event=kind,
        )


class SubsonicSourceClient:
    def __init__(self, http: Optional[requests.Session] = None) -> None:
        self._http = http or requests.Session()

    def _auth_params(self, username: str, password: str) -> dict[str, str]:
        import secrets as _sec

        salt = _sec.token_hex(6)
        token = hashlib.md5(f"{password}{salt}".encode("utf-8")).hexdigest()
        return {
            "u": username.strip(),
            "t": token,
            "s": salt,
            "v": "1.16.1",
            "c": "Nowheard",
            "f": "json",
        }

    def test_connection(self, url: str, username: str, password: str) -> tuple[bool, str]:
        base = (url or "").strip().rstrip("/")
        if not base or not username or not password:
            return False, "Subsonic/Navidrome URL, username, and password are required."
        r = self._http.get(
            f"{base}/rest/ping.view",
            params=self._auth_params(username, password),
            timeout=10,
        )
        r.raise_for_status()
        sub = r.json().get("subsonic-response") or {}
        if sub.get("status") != "ok":
            err = (sub.get("error") or {}).get("message") or "Authentication failed."
            return False, err
        server = sub.get("type") or "Subsonic"
        return True, f"Connected to {server} (API {sub.get('version', '')})."

    def poll_tracks(self, url: str, username: str, password: str) -> list[SourceTrack]:
        base = (url or "").strip().rstrip("/")
        if not base or not username or not password:
            return []
        r = self._http.get(
            f"{base}/rest/getNowPlaying.view",
            params=self._auth_params(username, password),
            timeout=10,
        )
        r.raise_for_status()
        sub = r.json().get("subsonic-response") or {}
        if sub.get("status") != "ok":
            return []
        entries = (sub.get("nowPlaying") or {}).get("entry") or []
        if isinstance(entries, dict):
            entries = [entries]
        out: list[SourceTrack] = []
        target_user = username.strip().lower()
        for e in entries:
            if (e.get("username") or "").strip().lower() != target_user:
                continue
            track = (e.get("title") or "").strip()
            artist = (e.get("artist") or "").strip()
            album = (e.get("album") or "").strip()
            if not track or not artist:
                continue
            tid = str(e.get("id") or normalize_scrobble_key(artist, track))
            try:
                minutes_ago = int(e.get("minutesAgo") or 0)
            except (TypeError, ValueError):
                minutes_ago = 0
            duration = int(e.get("duration") or 0)
            if duration and minutes_ago * 60 > duration + 60:
                continue
            out.append(
                SourceTrack(
                    track=track,
                    artist=artist,
                    album=album,
                    source="subsonic",
                    dedupe_key=f"subsonic:{tid}",
                    duration=duration,
                    session=str(e.get("playerId") or e.get("playerName") or "subsonic"),
                )
            )
        return out


class MalojaClient:
    def __init__(self, http: Optional[requests.Session] = None) -> None:
        self._http = http or requests.Session()

    def test_connection(self, url: str, api_key: str) -> tuple[bool, str]:
        base = (url or "").strip().rstrip("/")
        if not base or not api_key:
            return False, "Maloja URL and API key are required."
        r = self._http.get(
            f"{base}/apis/mlj_1/test",
            params={"key": api_key.strip()},
            timeout=10,
        )
        if r.status_code == 200:
            return True, "Connected to Maloja."
        return False, f"Maloja returned HTTP {r.status_code}."

    def submit(
        self,
        url: str,
        api_key: str,
        artist: str,
        track: str,
        album: str = "",
        timestamp: Optional[int] = None,
        duration: int = 0,
    ) -> SubmitResult:
        base = (url or "").strip().rstrip("/")
        if not base or not api_key:
            return False, "Maloja not configured", False
        ts = int(timestamp) if timestamp else int(time.time())
        norm_key = normalize_scrobble_key(artist, track)
        if storage.client_has_scrobble("maloja", norm_key, ts, dedupe_window(duration)):
            return False, "Already scrobbled", False
        payload: dict[str, Any] = {
            "key": api_key.strip(),
            "artist": artist,
            "title": track,
            "time": ts,
        }
        if album:
            payload["album"] = album
        if duration and duration > 0:
            payload["length"] = int(duration)
        try:
            r = self._http.post(f"{base}/apis/mlj_1/newscrobble", json=payload, timeout=12)
        except Exception as exc:
            return False, str(exc), True
        if r.status_code in (200, 201):
            storage.record_scrobble(
                dedupe_key=f"mlj:{ts}:{artist.lower()}:{track.lower()}",
                norm_key=norm_key,
                track=track,
                artist=artist,
                status="scrobbled",
                scrobbled_at=ts,
                client="maloja",
            )
            return True, "Scrobbled to Maloja", False
        retry = r.status_code in (401, 403, 408, 429) or r.status_code >= 500
        return False, f"Maloja HTTP {r.status_code}: {r.text[:120]}", retry

    def submit_scrobble(
        self,
        url: str,
        api_key: str,
        artist: str,
        track: str,
        album: str = "",
        timestamp: Optional[int] = None,
    ) -> tuple[bool, str]:
        ok, msg, _ = self.submit(url, api_key, artist, track, album, timestamp)
        return ok, msg


def parse_webscrobbler_webhook(payload: dict[str, Any]) -> Optional[SourceTrack]:
    event = (payload.get("eventName") or "").lower()
    kinds = {"scrobble": "scrobble", "nowplaying": "play", "": "scrobble"}
    if event not in kinds:
        return None
    data = payload.get("data") or payload
    song = data.get("song") or data
    parsed = song.get("parsed") or song
    processed = song.get("processed") or {}
    meta = song.get("metadata") or {}
    track = (processed.get("track") or parsed.get("track") or "").strip()
    artist = (processed.get("artist") or parsed.get("artist") or "").strip()
    album = (processed.get("album") or parsed.get("album") or "").strip()
    artwork = (meta.get("trackArtUrl") or parsed.get("trackArt") or "").strip()
    if not track or not artist:
        return None
    try:
        duration = int(float(processed.get("duration") or parsed.get("duration") or 0))
    except (TypeError, ValueError):
        duration = 0
    try:
        started = int(float(meta.get("startTimestamp") or 0))
    except (TypeError, ValueError):
        started = 0
    connector = ((song.get("connector") or {}).get("label") or "webscrobbler").strip().lower()
    src_name = f"webscrobbler:{connector}" if connector != "webscrobbler" else "webscrobbler"
    key = normalize_scrobble_key(artist, track)
    return SourceTrack(
        track=track,
        artist=artist,
        album=album,
        artwork=artwork,
        source=src_name,
        dedupe_key=f"ws:{key}:{started or int(time.time()) // 180}",
        duration=duration,
        played_at=started if kinds[event] == "scrobble" else 0,
        event=kinds[event],
    )


def lookup_itunes_track(artist: str, track: str) -> dict[str, Any]:
    try:
        r = requests.get(
            "https://itunes.apple.com/search",
            params={"media": "music", "entity": "song", "limit": 10, "term": f"{artist} {track}"},
            timeout=6,
        )
        if r.status_code != 200:
            return {}
        results = r.json().get("results") or []
        want = normalize_scrobble_key(artist, track)
        want_artist, _, want_track = want.partition("::")
        keys = [normalize_scrobble_key(x.get("artistName", ""), x.get("trackName", "")).partition("::") for x in results]
        pick = next((x for x, k in zip(results, keys) if k[0] == want_artist and k[2] == want_track), None)
        if pick is None:
            pick = next((x for x, k in zip(results, keys) if k[0] == want_artist and want_track and want_track in k[2]), None)
        if pick is None:
            pick = next((x for x, k in zip(results, keys) if k[0] == want_artist), results[0] if results else None)
        if not pick:
            return {}
        art = str(pick.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
        return {
            "artwork": art,
            "duration": int((pick.get("trackTimeMillis") or 0) // 1000),
            "album": str(pick.get("collectionName") or ""),
            "url": str(pick.get("trackViewUrl") or ""),
            "preview": str(pick.get("previewUrl") or ""),
        }
    except Exception:
        return {}


def _artist_fold(name: str) -> str:
    import matching

    key = matching.fold(name)
    return key[4:] if key.startswith("the ") else key


def lookup_artist_image(name: str, http: Any = None) -> str:
    want = _artist_fold(name)
    if not want:
        return ""
    client = http or requests
    try:
        r = client.get("https://api.deezer.com/search/artist", params={"q": name, "limit": 10}, timeout=6)
        if r.status_code != 200:
            return ""
        items = r.json().get("data") or []
    except Exception:
        return ""
    exact = [a for a in items if _artist_fold(a.get("name", "")) == want]
    exact.sort(key=lambda a: int(a.get("nb_fan") or 0), reverse=True)
    for a in exact:
        url = str(a.get("picture_xl") or a.get("picture_big") or "")
        if url and "/artist//" not in url:
            return url
    return ""


def lookup_itunes_artwork(artist: str, track: str) -> str:
    return lookup_itunes_track(artist, track).get("artwork", "")


def post_alert(url: str, service: str, message: str, text: str) -> None:
    if "discord.com/api/webhooks" in url:
        r = requests.post(url, json={"content": text}, timeout=8)
    elif "ntfy.sh" in url or "/ntfy" in url:
        r = requests.post(url, data=text.encode("utf-8"), headers={"Title": "Nowheard Alert"}, timeout=8)
    else:
        r = requests.post(url, json={"service": service, "message": message, "text": text}, timeout=8)
    r.raise_for_status()


def send_expiry_alert(webhook_url: str, service: str, message: str) -> None:
    url = (webhook_url or "").strip()
    if not url:
        return
    now = time.monotonic()
    last = _ALERT_COOLDOWN.get((people.current(), service), float("-inf"))
    if (now - last) < 12 * 3600:
        return
    _ALERT_COOLDOWN[(people.current(), service)] = now
    text = f"Nowheard: {service} token needs attention — {message}"
    try:
        post_alert(url, service, message, text)
    except Exception as exc:
        log.warning("Alert webhook failed: %s", exc)
