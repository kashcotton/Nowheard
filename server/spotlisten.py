from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import threading
import time
import urllib.parse
from datetime import datetime
from typing import Any, Callable, Optional

import requests

import pipeline
import sources
import storage

log = logging.getLogger("nowheard.spotify")

SOURCE = "spotify"
RELAY = "https://nowheard.pages.dev/spotify"
ACCOUNTS = "https://accounts.spotify.com"
API = "https://api.spotify.com/v1"
SCOPES = "user-read-currently-playing user-read-playback-state user-read-recently-played"
BLIND = 150
AGAIN = 90
LONGEST_WAIT = 6 * 3600


class Problem(RuntimeError):
    pass


class SignedOut(Problem):
    pass


class Busy(Problem):
    def __init__(self, seconds: float) -> None:
        super().__init__("Spotify asked Nowheard to slow down. It will try again by itself.")
        self.seconds = seconds


def song(track: dict[str, Any], start: int = 0, position: Optional[float] = None, playing: bool = True) -> Optional[sources.SourceTrack]:
    if not track or track.get("type", "track") != "track":
        return None
    title = str(track.get("name") or "").strip()
    names = [str(a.get("name") or "").strip() for a in track.get("artists") or []]
    names = [n for n in names if n]
    if not title or not names:
        return None
    album = track.get("album") or {}
    pictures = [p.get("url") or "" for p in album.get("images") or []]
    return sources.SourceTrack(
        track=title, artist=names[0], album=str(album.get("name") or ""), artwork=next((p for p in pictures if p.startswith("https://")), ""),
        source=SOURCE, dedupe_key=f"sp:{track.get('id') or track.get('uri') or title}:{start or int(time.time() // 30)}",
        isrc=str((track.get("external_ids") or {}).get("isrc") or "").upper(), duration=int(track.get("duration_ms") or 0) // 1000,
        played_at=start, session=SOURCE, position=position, playing=playing,
    )


def _stamp(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


class Listener:
    def __init__(self, http: Any = None, clock: Callable[[], float] = time.time) -> None:
        self.http = http or requests.Session()
        self._clock = clock
        self._lock = threading.RLock()
        self._next = 0.0
        self._failures = 0
        self._quiet_since = 0.0

    def wake(self) -> None:
        self._next = 0.0
        self._failures = 0

    def address(self, client_id: str, back: str, home: str) -> tuple[str, dict[str, str]]:
        verifier, nonce = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = nonce if back != RELAY else nonce + "." + base64.urlsafe_b64encode(home.encode()).rstrip(b"=").decode()
        query = {
            "response_type": "code", "client_id": client_id, "redirect_uri": back, "scope": SCOPES,
            "code_challenge_method": "S256", "code_challenge": challenge, "state": state,
        }
        return f"{ACCOUNTS}/authorize?" + urllib.parse.urlencode(query), {"verifier": verifier, "state": state, "back": back, "client": client_id}

    def finish(self, code: str, started: dict[str, str]) -> str:
        with self._lock:
            tokens = self._tokens({
                "grant_type": "authorization_code", "client_id": started["client"], "code": code,
                "redirect_uri": started["back"], "code_verifier": started["verifier"],
            })
            r = self.http.get(f"{API}/me", headers={"Authorization": f"Bearer {tokens['access']}"}, timeout=15)
            if r.status_code == 403:
                raise Problem("Spotify didn't allow this account. Add it under User Management in your Spotify app, and check that the app's owner has Premium.")
            if r.status_code != 200:
                raise Problem(f"Spotify answered with an error ({r.status_code}). Try again.")
            me = r.json()
            tokens["client"] = started["client"]
            storage.set_config("spotify_listen_tokens", json.dumps(tokens))
            storage.set_config("spotify_listen_account", str(me.get("display_name") or me.get("id") or "Spotify"))
            storage.set_config("spotify_listen", "1")
            storage.set_source_state(SOURCE, json.dumps({"ok_at": self._clock()}))
            self.wake()
            return storage.get_config("spotify_listen_account")

    def sign_out(self) -> None:
        with self._lock:
            for key in ("spotify_listen_tokens", "spotify_listen_account"):
                storage.set_config(key, "")
            storage.set_config("spotify_listen", "0")
            storage.set_source_state(SOURCE, "")

    def turn(self, on: bool) -> None:
        with self._lock:
            if on and storage.get_config("spotify_listen") != "1":
                storage.set_source_state(SOURCE, json.dumps({"ok_at": self._clock()}))
            storage.set_config("spotify_listen", "1" if on else "0")
            self.wake()

    def _tokens(self, data: dict[str, str]) -> dict[str, Any]:
        r = self.http.post(f"{ACCOUNTS}/api/token", data=data, timeout=15)
        if r.status_code == 429:
            raise Busy(self._retry_after(r))
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200:
            if body.get("error") == "invalid_grant":
                raise SignedOut("Spotify signed you out. Connect it again in the Setup Guide.")
            if body.get("error") == "invalid_client":
                raise Problem("Spotify doesn't know that Client ID. Check it in your Spotify app.")
            raise Problem(f"Spotify answered with an error ({r.status_code}). Try again.")
        return {"access": body["access_token"], "refresh": body.get("refresh_token") or data.get("refresh_token", ""), "until": self._clock() + int(body.get("expires_in") or 3600) - 120}

    def _access(self, force: bool = False) -> str:
        try:
            tokens = json.loads(storage.get_config("spotify_listen_tokens") or "{}")
        except ValueError:
            tokens = {}
        if not tokens.get("refresh"):
            raise SignedOut("Connect Spotify in the Setup Guide.")
        if force or self._clock() >= tokens.get("until", 0):
            fresh = self._tokens({"grant_type": "refresh_token", "refresh_token": tokens["refresh"], "client_id": tokens["client"]})
            tokens = {**fresh, "client": tokens["client"]}
            storage.set_config("spotify_listen_tokens", json.dumps(tokens))
        return tokens["access"]

    @staticmethod
    def _retry_after(r: Any) -> float:
        try:
            return min(LONGEST_WAIT, max(5, int(r.headers.get("Retry-After") or 30)))
        except ValueError:
            return 60

    def _get(self, path: str, params: dict[str, Any]) -> Optional[dict[str, Any]]:
        for attempt in (False, True):
            r = self.http.get(f"{API}{path}", params=params, headers={"Authorization": f"Bearer {self._access(force=attempt)}"}, timeout=12)
            if r.status_code != 401:
                break
        if r.status_code == 204:
            return None
        if r.status_code == 429:
            raise Busy(self._retry_after(r))
        if r.status_code == 401:
            raise SignedOut("Spotify signed you out. Connect it again in the Setup Guide.")
        if r.status_code == 403:
            raise Problem("Spotify didn't allow this. Check that your account is listed under User Management in the Spotify app, and that the app's owner has Premium.")
        if r.status_code != 200:
            raise Problem(f"Spotify answered with an error ({r.status_code}).")
        return r.json() if r.content else None

    def poll(self, cfg: dict[str, str], live: Callable[[list[sources.SourceTrack]], Any], late: Callable[[list[sources.SourceTrack]], Any]) -> bool:
        with self._lock:
            now = self._clock()
            if now < self._next and self._next - now <= LONGEST_WAIT:
                return False
            try:
                body = self._get("/me/player/currently-playing", {"additional_types": "track"}) or {}
                state = self._state()
                seen = float(state.get("ok_at") or now)
                if now - seen > BLIND:
                    state.update(missed=seen, look=now, tries=2)
                if state.get("tries") and now >= state.get("look", 0):
                    missed = self._missed(float(state["missed"]), now, cfg)
                    state.update(tries=state["tries"] - 1, look=now + AGAIN)
                    if not state["tries"]:
                        for key in ("missed", "look", "tries"):
                            state.pop(key)
                    late(missed)
            except Busy as busy:
                self._failures += 1
                self._next = now + busy.seconds
                raise
            except SignedOut:
                self._next = now + 1800
                raise
            except Exception:
                self._failures += 1
                self._next = now + min(900, 15 * 2 ** min(6, self._failures - 1))
                raise
            self._failures = 0
            current = song(body.get("item") or {}, position=float(body.get("progress_ms") or 0) / 1000, playing=bool(body.get("is_playing")))
            if current and storage.mirrored_around(current.track, current.artist, now, now):
                current = None
            live([current] if current else [])
            state["ok_at"] = now
            storage.set_source_state(SOURCE, json.dumps(state, separators=(",", ":")))
            self._next = now + self._pause(current, now, cfg)
            return True

    @staticmethod
    def _state() -> dict[str, Any]:
        try:
            return dict(json.loads(storage.get_source_state(SOURCE) or "{}"))
        except ValueError:
            return {}

    def _missed(self, since: float, now: float, cfg: dict[str, str]) -> list[sources.SourceTrack]:
        body = self._get("/me/player/recently-played", {"limit": 50}) or {}
        rows = sorted(((_stamp(i["played_at"]), i.get("track") or {}) for i in body.get("items") or [] if i.get("played_at")), key=lambda r: r[0])
        out = []
        before = 0.0
        for ended, track in rows:
            last, before = before, ended
            length = int(track.get("duration_ms") or 0) / 1000
            if ended <= since or ended > now + 60:
                continue
            start = max(ended - length, last)
            item = song(track, int(start))
            need = pipeline.scrobble_threshold(item.duration, cfg) if item else None
            if item is None or need is None or (last and ended - last + 5 < need):
                continue
            if storage.mirrored_around(item.track, item.artist, start, ended):
                continue
            if storage.song_played_near(sources.normalize_scrobble_key(item.artist, item.track), start, length + AGAIN):
                continue
            out.append(item)
        return out

    def _pause(self, current: Optional[sources.SourceTrack], now: float, cfg: dict[str, str]) -> float:
        if current and current.playing:
            self._quiet_since = 0.0
            at = current.position or 0.0
            need = pipeline.scrobble_threshold(current.duration, cfg) or 0
            targets = [t - at for t in (need + 1, current.duration - 2) if t - at > 4]
            return max(5, min([20, *targets]))
        self._quiet_since = self._quiet_since or now
        quiet = now - self._quiet_since
        return 15 if quiet < 600 else 30 if quiet < 3600 else 60
