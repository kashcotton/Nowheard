from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import threading
import time
import urllib.parse
from typing import Any, Iterator, Optional

import requests

import matching
import sources
import spotify_worker
import storage
from transferfiles import song

log = logging.getLogger("nowheard.transfer")

LONG_WAIT = 120


class ServiceProblem(RuntimeError):
    pass


class SlowDown(RuntimeError):
    def __init__(self, service: str, seconds: float) -> None:
        super().__init__(f"{service} asked for a break.")
        self.service = service
        self.seconds = max(1.0, float(seconds))


def retry_after(r: Any, default: float = 5) -> float:
    try:
        return float(r.headers.get("Retry-After") or default)
    except (TypeError, ValueError):
        return default


def candidate(ref: Any, title: str, artist: str, album: str = "", artwork: str = "", duration: int = 0, isrc: str = "", url: str = "") -> dict[str, Any]:
    item = song(title, artist, album, isrc, duration, artwork)
    return {
        "id": str(ref or ""), "title": item["title"], "artist": item["artist"], "album": item["album"],
        "artwork": item["artwork"], "duration": item["duration"], "isrc": item["isrc"], "url": url,
    }


def rank(want: dict[str, Any], found: list[dict[str, Any]]) -> list[tuple[float, dict[str, Any]]]:
    best: dict[str, tuple[float, dict[str, Any]]] = {}
    for c in found:
        if not c["id"]:
            continue
        points = matching.score(
            want["title"], want["artist"], {**c, "artists": [c["artist"]]},
            duration=want["duration"], album=want["album"], isrc=want["isrc"], clamp=False,
        )
        if c["id"] not in best or points > best[c["id"]][0]:
            best[c["id"]] = (points, c)
    return sorted(best.values(), key=lambda pair: -pair[0])


class Service:
    key = ""
    name = ""
    reads = False
    writes = False
    likes = ""
    batch = 100
    workers = 4
    signs_in = False
    syncs = True

    def connected(self) -> bool:
        return False

    def lists(self) -> list[dict[str, Any]]:
        return []

    def link(self, url: str) -> Optional[str]:
        return None

    def read(self, ref: str) -> dict[str, Any]:
        raise ServiceProblem(f"{self.name} can't be read from.")

    def by_code(self, codes: list[str]) -> dict[str, dict[str, Any]]:
        return {}

    def search(self, want: dict[str, Any]) -> list[dict[str, Any]]:
        return []

    def find(self, text: str) -> list[dict[str, Any]]:
        return []

    def create(self, name: str, description: str) -> tuple[str, str]:
        raise ServiceProblem(f"{self.name} can't be added to.")

    def existing(self, ref: str) -> set[str]:
        return set()

    def add(self, ref: str, ids: list[str]) -> None:
        raise ServiceProblem(f"{self.name} can't be added to.")

    def like(self, ids: list[str]) -> None:
        raise ServiceProblem(f"{self.name} can't be added to.")


class Spotify(Service):
    key = "spotify"
    name = "Spotify"
    reads = writes = True
    likes = "Liked Songs"
    batch = 50

    def __init__(self, player: Any) -> None:
        self.player = player
        self.slow_until = 0.0

    def connected(self) -> bool:
        return bool(storage.get_config("spotify_sp_dc"))

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        url = path if path.startswith("https://api.spotify.com/") else f"https://api.spotify.com/v1{path}"
        refreshed = False
        for attempt in range(5):
            token = self.player.user_token(refresh=refreshed)
            if not token:
                raise ServiceProblem("Spotify isn't ready. Check that it's connected in Settings, then try again.")
            try:
                r = self.player._http.request(method, url, headers=self.player._api_headers(token), timeout=20, **kwargs)
            except requests.RequestException:
                if method == "POST":
                    raise
                time.sleep(1 + attempt)
                continue
            if r.status_code == 401 and not refreshed:
                refreshed = True
                continue
            if r.status_code == 429:
                wait = retry_after(r)
                self.slow_until = time.monotonic() + wait
                raise SlowDown(self.name, wait)
            if r.status_code >= 500 and method != "POST":
                time.sleep(1 + attempt)
                continue
            return r
        raise ServiceProblem("Spotify isn't responding. Your progress is saved, so try again in a few minutes.")

    def _first(self, *calls: tuple[str, str, dict[str, Any]]) -> Any:
        r = None
        for method, path, kwargs in calls:
            r = self._call(method, path, **kwargs)
            if r.status_code < 300:
                return r
            if r.status_code not in (400, 403, 404, 405, 410):
                break
        code = r.status_code if r is not None else 0
        raise ServiceProblem(f"Spotify refused the request (error {code}). Sign in again in Settings, then try again.")

    def _pages(self, *paths: str) -> Iterator[dict[str, Any]]:
        body = self._first(*[("GET", p, {}) for p in paths]).json()
        while True:
            yield body
            if not body.get("next"):
                return
            r = self._call("GET", body["next"])
            if r.status_code != 200:
                raise ServiceProblem("Spotify stopped partway through the list. Try again in a few minutes.")
            body = r.json()

    @staticmethod
    def _track(t: dict[str, Any]) -> dict[str, Any]:
        album = t.get("album") or {}
        images = album.get("images") or []
        return candidate(
            t.get("id"), t.get("name") or "", ", ".join(a["name"] for a in t.get("artists") or [] if a.get("name")),
            album.get("name") or "", images[min(1, len(images) - 1)]["url"] if images else "",
            int(t.get("duration_ms") or 0) // 1000, (t.get("external_ids") or {}).get("isrc") or "",
            f"https://open.spotify.com/track/{t.get('id')}" if t.get("id") else "",
        )

    def lists(self) -> list[dict[str, Any]]:
        out = [{"id": "likes", "kind": "likes", "name": "Liked Songs", "count": None, "cover": ""}]
        for page in self._pages("/me/playlists?limit=50"):
            for p in page.get("items") or []:
                if not p or not p.get("id"):
                    continue
                images = p.get("images") or []
                total = (p.get("items") or p.get("tracks") or {}).get("total")
                out.append({"id": p["id"], "kind": "playlist", "name": p.get("name") or "Playlist", "count": total, "cover": images[0]["url"] if images else ""})
        return out

    def link(self, url: str) -> Optional[str]:
        if "spotify" not in url.lower():
            return None
        parsed = spotify_worker.parse_spotify_collection(url)
        if not parsed or parsed[0] not in ("playlist", "album"):
            return None
        return parsed[1] if parsed[0] == "playlist" else f"album:{parsed[2]}"

    def read(self, ref: str) -> dict[str, Any]:
        if ref.startswith("album:"):
            return self._from_page(self.player.fetch_collection(ref[6:]), 0)
        if ref != "likes" and not self.connected():
            return self._from_page(self.player.fetch_playlist(ref), 100)
        if ref == "likes":
            head = {"name": "Liked Songs", "description": ""}
            paths = ("/me/tracks?limit=50",)
        else:
            safe = urllib.parse.quote(ref, safe="")
            r = self._call("GET", f"/playlists/{safe}")
            if r.status_code != 200:
                return self._from_page(self.player.fetch_playlist(ref), 100)
            head = r.json()
            paths = (f"/playlists/{safe}/tracks?limit=100", f"/playlists/{safe}/items?limit=100")
        songs, total = [], 0
        for page in self._pages(*paths):
            total = int(page.get("total") or total)
            for row in page.get("items") or []:
                t = row.get("track") or row.get("item") or {}
                if not t.get("name") or t.get("type") == "episode":
                    continue
                c = self._track(t)
                songs.append(song(c["title"], c["artist"], c["album"], c["isrc"], c["duration"], c["artwork"], c["id"]))
        images = head.get("images") or []
        notice = f"{total - len(songs)} items were left out because they aren't songs or are no longer available." if total > len(songs) else ""
        return {"name": head.get("name") or "Playlist", "description": head.get("description") or "", "cover": images[0]["url"] if images else "", "songs": songs, "notice": notice}

    @staticmethod
    def _from_page(data: dict[str, Any], limit: int) -> dict[str, Any]:
        songs = [song(t["track"], t["artist"], t.get("album"), t.get("isrc"), 0, t.get("artwork"), t.get("spotify_id")) for t in data["tracks"]]
        notice = ""
        if limit and len(songs) == limit:
            notice = f"Spotify only shared the first {limit} songs of this link. Connect Spotify in Settings to read all of it."
        return {"name": data["name"], "description": data.get("description") or "", "cover": data.get("cover_url") or "", "songs": songs, "notice": notice}

    def _query(self, q: str) -> list[dict[str, Any]]:
        r = self._call("GET", "/search", params={"q": q, "type": "track", "limit": 10})
        if r.status_code != 200:
            return []
        return [self._track(t) for t in (r.json().get("tracks") or {}).get("items") or [] if t and t.get("id")]

    def search(self, want: dict[str, Any]) -> list[dict[str, Any]]:
        if time.monotonic() + LONG_WAIT < self.slow_until:
            return self._page_search(want)
        try:
            found: list[dict[str, Any]] = []
            if want["isrc"]:
                found = self._query(f"isrc:{want['isrc']}")
                if any(c["isrc"] == want["isrc"] for c in found):
                    return found
            for q in matching.search_queries(want["title"], want["artist"]):
                found += self._query(q)
                ranked = rank(want, found)
                if ranked and ranked[0][0] >= 0.9:
                    break
            return found
        except SlowDown as slow:
            if slow.seconds > LONG_WAIT:
                return self._page_search(want)
            raise

    def _page_search(self, want: dict[str, Any]) -> list[dict[str, Any]]:
        found = self.player.search_in_tab(want["title"], want["artist"], want["duration"], want["album"], want["isrc"])
        return [
            candidate(
                c["id"], c.get("name") or "", ", ".join(matching.candidate_artists(c)), matching.candidate_album(c), "",
                matching.candidate_duration(c), matching.candidate_isrc(c), f"https://open.spotify.com/track/{c['id']}",
            )
            for c in found if c.get("id")
        ]

    def find(self, text: str) -> list[dict[str, Any]]:
        track = spotify_worker.parse_track_id(text) if "spotify" in text.lower() else None
        if track:
            r = self._call("GET", f"/tracks/{track}")
            return [self._track(r.json())] if r.status_code == 200 else []
        return self._query(text)

    def create(self, name: str, description: str) -> tuple[str, str]:
        body = {"name": name, "description": description[:300], "public": False}
        r = self._call("POST", "/me/playlists", json=body)
        if r.status_code in (403, 404, 405):
            me = self._first(("GET", "/me", {})).json()
            r = self._first(("POST", f"/users/{urllib.parse.quote(me['id'], safe='')}/playlists", {"json": body}))
        elif r.status_code >= 300:
            raise ServiceProblem(f"Spotify couldn't create the playlist (error {r.status_code}). Sign in again in Settings, then try again.")
        ref = r.json()["id"]
        return ref, f"https://open.spotify.com/playlist/{ref}"

    def existing(self, ref: str) -> set[str]:
        out = set()
        for page in self._pages(f"/playlists/{ref}/tracks?limit=100", f"/playlists/{ref}/items?limit=100"):
            for row in page.get("items") or []:
                t = row.get("track") or row.get("item") or {}
                out.update(x for x in (t.get("id"), (t.get("linked_from") or {}).get("id")) if x)
        return out

    def add(self, ref: str, ids: list[str]) -> None:
        body = {"json": {"uris": [f"spotify:track:{i}" for i in ids]}}
        self._first(("POST", f"/playlists/{ref}/tracks", body), ("POST", f"/playlists/{ref}/items", body))

    def like(self, ids: list[str]) -> None:
        r = self._call("PUT", "/me/tracks", json={"ids": ids})
        if r.status_code >= 300:
            for start in range(0, len(ids), 40):
                uris = ",".join(f"spotify:track:{i}" for i in ids[start : start + 40])
                self._first(("PUT", "/me/library", {"params": {"uris": uris}}))


class AppleMusic(Service):
    key = "apple_music"
    name = "Apple Music"
    reads = writes = True
    likes = "Library"

    def __init__(self, client: sources.AppleMusicClient) -> None:
        self.client = client

    def connected(self) -> bool:
        return bool(storage.get_config("apple_user_token"))

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        cfg = storage.get_all_config()
        user = cfg.get("apple_user_token", "").strip()
        refreshed = False
        for attempt in range(5):
            headers = self.client._apple_headers(self.client.get_developer_token(cfg, force_refresh=refreshed and attempt == 1), user)
            if not user:
                headers.pop("Music-User-Token")
            try:
                r = self.client._http.request(method, f"{sources.APPLE_API_BASE}{path}", headers=headers, timeout=20, **kwargs)
            except requests.RequestException:
                if method == "POST":
                    raise
                time.sleep(1 + attempt)
                continue
            if r.status_code == 401 and not refreshed:
                refreshed = True
                continue
            if r.status_code in (401, 403):
                raise ServiceProblem("Apple Music signed you out. Connect it again in Settings, then try again.")
            if r.status_code == 429:
                raise SlowDown(self.name, retry_after(r))
            if r.status_code >= 500 and method != "POST":
                time.sleep(1 + attempt)
                continue
            return r
        raise ServiceProblem("Apple Music isn't responding. Your progress is saved, so try again in a few minutes.")

    def _pages(self, path: str, size: int = 100) -> Iterator[list[dict[str, Any]]]:
        offset = 0
        while True:
            r = self._call("GET", path, params={"limit": size, "offset": offset})
            if r.status_code == 404:
                return
            if r.status_code != 200:
                raise ServiceProblem(f"Apple Music couldn't share that list (error {r.status_code}).")
            body = r.json()
            items = body.get("data") or []
            if items:
                yield items
            if not body.get("next") or not items:
                return
            offset += len(items)

    @staticmethod
    def _song(item: dict[str, Any]) -> dict[str, Any]:
        a = item.get("attributes") or {}
        params = a.get("playParams") or {}
        ref = params.get("catalogId") or ("" if str(item.get("id", "")).startswith("i.") else item.get("id"))
        return candidate(
            ref, a.get("name") or "", a.get("artistName") or "", a.get("albumName") or "", sources._format_apple_artwork(a.get("artwork")),
            int(a.get("durationInMillis") or 0) // 1000, a.get("isrc") or "", a.get("url") or "",
        )

    def _store(self) -> str:
        return self.client.get_storefront(storage.get_all_config())

    def lists(self) -> list[dict[str, Any]]:
        out = [{"id": "likes", "kind": "likes", "name": "Library Songs", "count": None, "cover": ""}]
        for page in self._pages("/me/library/playlists"):
            for p in page:
                a = p.get("attributes") or {}
                cover = sources._format_apple_artwork(a.get("artwork"))
                out.append({"id": p["id"], "kind": "playlist", "name": a.get("name") or "Playlist", "count": None, "cover": cover if cover.startswith("https://") else ""})
        return out

    def link(self, url: str) -> Optional[str]:
        parsed = urllib.parse.urlparse(url)
        if (parsed.hostname or "").lower() not in ("music.apple.com", "itunes.apple.com"):
            return None
        m = re.search(r"^/([a-z]{2})/(playlist|album)/(?:[^/]+/)?(pl\.[A-Za-z0-9-]+|\d+)", parsed.path)
        return f"catalog:{m.group(1)}:{m.group(2)}s:{m.group(3)}" if m else None

    def read(self, ref: str) -> dict[str, Any]:
        head: dict[str, Any] = {}
        if ref == "likes":
            head, path = {"name": "Library Songs"}, "/me/library/songs"
        elif ref.startswith("catalog:"):
            _, store, kind, catalog_id = ref.split(":", 3)
            path = f"/catalog/{store}/{kind}/{catalog_id}"
            r = self._call("GET", path)
            if r.status_code != 200 or not r.json().get("data"):
                raise ServiceProblem("That Apple Music link couldn't be opened. Check that it's shared publicly.")
            head = r.json()["data"][0].get("attributes") or {}
            path += "/tracks"
        else:
            path = f"/me/library/playlists/{urllib.parse.quote(ref, safe='')}"
            r = self._call("GET", path)
            head = ((r.json().get("data") or [{}])[0].get("attributes") or {}) if r.status_code == 200 else {}
            path += "/tracks"
        found = [self._song(i) for page in self._pages(path) for i in page if i.get("type") not in ("music-videos", "library-music-videos")]
        codes = self._codes([c["id"] for c in found if c["id"] and not c["isrc"]])
        songs = [song(c["title"], c["artist"], c["album"], c["isrc"] or codes.get(c["id"], ""), c["duration"], c["artwork"], c["id"]) for c in found]
        text = head.get("description")
        description = (text.get("standard") or text.get("short") or "") if isinstance(text, dict) else str(text or "")
        return {"name": head.get("name") or "Playlist", "description": description, "cover": sources._format_apple_artwork(head.get("artwork")), "songs": songs, "notice": ""}

    def _codes(self, ids: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        unique = [i for i in dict.fromkeys(ids) if i.isdigit()]
        for start in range(0, len(unique), 100):
            r = self._call("GET", f"/catalog/{self._store()}/songs", params={"ids": ",".join(unique[start : start + 100])})
            if r.status_code == 200:
                for item in r.json().get("data") or []:
                    out[str(item.get("id"))] = (item.get("attributes") or {}).get("isrc") or ""
        return out

    def by_code(self, codes: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        unique = list(dict.fromkeys(c for c in codes if c))
        for start in range(0, len(unique), 25):
            r = self._call("GET", f"/catalog/{self._store()}/songs", params={"filter[isrc]": ",".join(unique[start : start + 25])})
            if r.status_code == 200:
                for item in r.json().get("data") or []:
                    c = self._song(item)
                    if c["isrc"] and c["id"] and (item.get("attributes") or {}).get("playParams"):
                        out.setdefault(c["isrc"], c)
        return out

    def _query(self, text: str) -> list[dict[str, Any]]:
        r = self._call("GET", f"/catalog/{self._store()}/search", params={"types": "songs", "term": text[:200], "limit": 15})
        if r.status_code != 200:
            return []
        return [self._song(i) for i in ((r.json().get("results") or {}).get("songs") or {}).get("data") or [] if (i.get("attributes") or {}).get("playParams")]

    def search(self, want: dict[str, Any]) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for q in matching.search_queries(want["title"], want["artist"])[1:] or [want["title"]]:
            found += self._query(q)
            ranked = rank(want, found)
            if ranked and ranked[0][0] >= 0.9:
                break
        return found

    def find(self, text: str) -> list[dict[str, Any]]:
        parsed = sources.parse_apple_song_url(text) if "apple.com" in text.lower() else None
        if parsed:
            r = self._call("GET", f"/catalog/{self._store()}/songs/{parsed[1]}")
            return [self._song(i) for i in r.json().get("data") or []] if r.status_code == 200 else []
        return self._query(text)

    def create(self, name: str, description: str) -> tuple[str, str]:
        r = self._call("POST", "/me/library/playlists", json={"attributes": {"name": name, "description": description[:300]}})
        items = (r.json().get("data") or []) if r.status_code < 300 else []
        if not items:
            raise ServiceProblem(f"Apple Music couldn't create the playlist (error {r.status_code}).")
        return str(items[0]["id"]), f"https://music.apple.com/library/playlist/{items[0]['id']}"

    def existing(self, ref: str) -> set[str]:
        return {self._song(i)["id"] for page in self._pages(f"/me/library/playlists/{ref}/tracks") for i in page} - {""}

    def add(self, ref: str, ids: list[str]) -> None:
        r = self._call("POST", f"/me/library/playlists/{ref}/tracks", json={"data": [{"id": i, "type": "songs"} for i in ids]})
        if r.status_code >= 300:
            raise ServiceProblem(f"Apple Music couldn't add the songs (error {r.status_code}).")

    def like(self, ids: list[str]) -> None:
        for start in range(0, len(ids), 25):
            r = self._call("POST", "/me/library", params={"ids[songs]": ",".join(ids[start : start + 25])})
            if r.status_code >= 300:
                raise ServiceProblem(f"Apple Music couldn't add the songs (error {r.status_code}).")


YT_ACCOUNTS = "https://accounts.youtube.com"
YT_SHORT_LIVED = ("__Secure-1PSIDTS", "__Secure-3PSIDTS", "SIDCC", "__Secure-1PSIDCC", "__Secure-3PSIDCC")


class YouTubeMusic(Service):
    key = "ytmusic"
    name = "YouTube Music"
    reads = writes = True
    likes = "Liked Music"
    signs_in = True

    def __init__(self) -> None:
        self._client: Any = None
        self._using: tuple[str, str, str, str] = ("", "", "", "")
        self._renewed = float("-inf")
        self._renew_next = float("-inf")
        self._renewing = threading.Lock()
        self._lock = threading.Lock()

    @staticmethod
    def read_sign_in(raw: str) -> tuple[str, str, str]:
        text = raw.strip()
        if '^"' in text:
            text = re.sub(r"\^(.)", r"\1", text)
        m = re.search(r"(?:^|\n|-H \$?['\"]|-b \$?['\"])\s*(?:cookie\s*:\s*)?((?:[^\n'\"]*;\s*)?(?:__Secure-3PAPISID|SAPISID)=[^\n'\"]+)", text, re.IGNORECASE)
        cookie = m.group(1).strip() if m else ""
        if "__Secure-3PAPISID=" not in cookie:
            raise ServiceProblem("That doesn't include a YouTube Music sign-in. Copy the whole request, then paste it again.")
        user = re.search(r"x-goog-authuser['\"]?\s*:\s*['\"]?(\d+)", text, re.IGNORECASE)
        brand = re.search(r"x-goog-pageid['\"]?\s*:\s*['\"]?(\d{5,40})", text, re.IGNORECASE) or re.search(r"onBehalfOfUser\W+(\d{5,40})", text)
        return cookie, user.group(1) if user else "0", brand.group(1) if brand else ""

    @staticmethod
    def _open(cookie: str, user: str, brand: str = "") -> Any:
        from ytmusicapi import YTMusic

        if not cookie:
            return YTMusic()
        headers = {"cookie": cookie, "x-goog-authuser": user or "0", "authorization": "SAPISIDHASH", "origin": "https://music.youtube.com", "content-type": "application/json"}
        if brand:
            headers["x-goog-pageid"] = brand
        return YTMusic(headers, user=brand or None)

    def sign_in(self, raw: str) -> str:
        cookie, user, brand = self.read_sign_in(raw)
        info = self._ask(self._open(cookie, user, brand).get_account_info)
        name = str(info.get("accountName") or "YouTube Music")
        handle = str(info.get("channelHandle") or "")
        with self._lock:
            storage.set_config("ytmusic_account", " ".join(x for x in (name, handle, brand) if x))
            storage.set_config("ytmusic_user", user)
            storage.set_config("ytmusic_brand", brand)
            storage.set_config("ytmusic_cookie", cookie)
        self._renew_next = float("-inf")
        self.renew()
        return f"{name} ({handle})" if handle else name

    @staticmethod
    def _merged(cookie: str, fresh: dict[str, str]) -> str:
        parts = [p.strip().partition("=") for p in cookie.split(";") if p.strip()]
        names = {name for name, _, _ in parts}
        kept = [f"{name}={fresh.get(name, value)}" for name, _, value in parts]
        return "; ".join(kept + [f"{name}={fresh[name]}" for name in YT_SHORT_LIVED if name in fresh and name not in names])

    def renew(self) -> bool:
        if time.monotonic() < self._renew_next or not self._renewing.acquire(blocking=False):
            return False
        try:
            before = self._saved()
            if "__Secure-1PSIDTS=" not in before[0]:
                return False
            self._renew_next = time.monotonic() + 600
            fresh: dict[str, str] = {}
            try:
                wait = self._ask_for_new(before[0], fresh)
                self._renew_next = time.monotonic() + wait
            except (requests.RequestException, ServiceProblem, ValueError) as exc:
                log.info("YouTube Music didn't renew the sign-in: %s", exc if isinstance(exc, ServiceProblem) else type(exc).__name__)
            if not fresh:
                return False
            with self._lock:
                saved, user, brand, account = self._saved()
                if (user, brand, account) != before[1:] or self._lasting(saved) != self._lasting(before[0]):
                    return False
                renewed = self._merged(saved, fresh)
                if renewed != saved:
                    storage.set_config("ytmusic_cookie", renewed)
                    self._client, self._using = self._open(renewed, user, brand), (renewed, user, brand, account)
            return "__Secure-1PSIDTS" in fresh
        finally:
            self._renewing.release()

    @staticmethod
    def _lasting(cookie: str) -> set[str]:
        return {p.strip() for p in cookie.split(";") if p.strip().partition("=")[0] in ("SID", "__Secure-1PSID", "__Secure-3PSID", "__Secure-3PAPISID")}

    def _ask_for_new(self, cookie: str, fresh: dict[str, str]) -> float:
        from ytmusicapi.constants import USER_AGENT

        def ask(method: str, path: str, **more: Any) -> Any:
            headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9", "Cookie": self._merged(cookie, fresh), **more.pop("headers", {})}
            r = requests.request(method, YT_ACCOUNTS + path, headers=headers, timeout=10, allow_redirects=False, **more)
            for c in r.cookies:
                if c.value and c.value != "EXPIRED" and c.domain.lstrip(".") == "youtube.com":
                    fresh[c.name] = c.value
            if r.status_code != 200:
                raise ServiceProblem(f"Google answered {r.status_code}")
            return r

        page = ask("GET", "/RotateCookiesPage", params={"origin": "https://www.youtube.com", "yt_pid": "1"}).text
        found = re.search(r"init\('(-?\d+)'(?:\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+))?", page)
        if not found:
            raise ServiceProblem("Google's page has changed")
        first, third, fourth = (int(float(found[i] or 0)) or None for i in (2, 3, 4))
        answer = ask(
            "POST", "/RotateCookies", data=json.dumps([first, found[1], third, fourth]),
            headers={"Content-Type": "application/json", "Origin": YT_ACCOUNTS, "Referer": f"{YT_ACCOUNTS}/RotateCookiesPage"},
        ).text
        wait = re.search(r"\[\[\s*\"[^\"]*\"\s*,\s*(\d+)", answer)
        return min(1800, max(240, int(wait[1]))) if wait else 600

    def sign_out(self) -> None:
        with self._lock:
            for key in ("ytmusic_cookie", "ytmusic_user", "ytmusic_brand", "ytmusic_account"):
                storage.set_config(key, "")
        storage.set_config("ytmusic_scrobble", "0")
        storage.set_source_state("ytmusic", "")

    def history(self) -> tuple[str, list[dict[str, Any]]]:
        yt, account = self._session()
        return account, self._history(yt)

    def _history(self, yt: Any) -> list[dict[str, Any]]:
        from ytmusicapi.exceptions import YTMusicServerError

        try:
            rows = yt.get_history()
        except YTMusicServerError as exc:
            if "HTTP" in str(exc):
                return self._ask(self._again, exc)
            rows = []
        except (KeyError, TypeError, IndexError, AttributeError) as exc:
            return self._ask(self._again, exc)
        if not rows:
            try:
                self._ask(yt.get_account_info)
            except ServiceProblem:
                raise ServiceProblem("YouTube Music signed you out. Connect it again in the Setup Guide.") from None
        self._keep_signed_in(yt)
        return rows

    @staticmethod
    def _again(exc: Exception) -> Any:
        raise exc

    def length(self, ref: str) -> int:
        try:
            details = (self._yt().get_song(ref) or {}).get("videoDetails") or {}
            return max(0, int(details.get("lengthSeconds") or 0))
        except Exception as exc:
            log.info("YouTube Music didn't give a song length: %s", type(exc).__name__)
            return 0

    def _keep_signed_in(self, yt: Any) -> None:
        if time.monotonic() - self._renewed < 1800:
            return
        fresh = {c.name: c.value for c in yt._session.cookies if c.value and c.value != "EXPIRED"}
        with self._lock:
            saved, user, brand, account = self._saved()
            if not saved or yt is not self._client or (saved, user, brand, account) != self._using:
                return
            renewed = self._merged(saved, fresh)
            if renewed != saved:
                storage.set_config("ytmusic_cookie", renewed)
                self._client, self._using = self._open(renewed, user, brand), (renewed, user, brand, account)
        self._renewed = time.monotonic()

    def connected(self) -> bool:
        return bool(storage.get_config("ytmusic_cookie"))

    def _yt(self) -> Any:
        return self._session()[0]

    @staticmethod
    def _saved() -> tuple[str, str, str, str]:
        return tuple(storage.get_config(key) for key in ("ytmusic_cookie", "ytmusic_user", "ytmusic_brand", "ytmusic_account"))

    def _session(self) -> tuple[Any, str]:
        with self._lock:
            now = self._saved()
            if self._client is None or self._using != now:
                self._client, self._using = self._open(*now[:3]), now
            return self._client, now[3]

    def _ask(self, work: Any, *args: Any, **kwargs: Any) -> Any:
        from ytmusicapi.exceptions import YTMusicError

        try:
            return work(*args, **kwargs)
        except YTMusicError as exc:
            text = str(exc)
            if "429" in text:
                raise SlowDown(self.name, 60) from None
            if "401" in text or "403" in text:
                raise ServiceProblem("YouTube Music signed you out. Connect it again, then try again.") from None
            log.warning("YouTube Music: %s", text[:200])
            raise ServiceProblem("YouTube Music refused the request. Connect it again if this keeps happening.") from None
        except (KeyError, TypeError, IndexError, AttributeError) as exc:
            log.warning("YouTube Music sent something unexpected: %s", repr(exc)[:200])
            raise ServiceProblem("YouTube Music couldn't be read. You may be signed out, so connect it again and retry.") from None

    @staticmethod
    def _track(t: dict[str, Any]) -> dict[str, Any]:
        ref = t.get("videoId") or ""
        pictures = t.get("thumbnails") or []
        return candidate(
            ref, t.get("title") or "", ", ".join(a["name"] for a in t.get("artists") or [] if a.get("name")), (t.get("album") or {}).get("name") or "",
            pictures[-1]["url"] if pictures else "", t.get("duration_seconds") or 0, "", f"https://music.youtube.com/watch?v={ref}" if ref else "",
        )

    def lists(self) -> list[dict[str, Any]]:
        out = [{"id": "likes", "kind": "likes", "name": "Liked Music", "count": None, "cover": ""}]
        for p in self._ask(self._yt().get_library_playlists, limit=None):
            if p.get("playlistId") in (None, "LM", "SE"):
                continue
            pictures = p.get("thumbnails") or []
            count = re.sub(r"\D", "", str(p.get("count") or ""))
            out.append({"id": p["playlistId"], "kind": "playlist", "name": p.get("title") or "Playlist", "count": int(count) if count else None, "cover": pictures[-1]["url"] if pictures else ""})
        return out

    def link(self, url: str) -> Optional[str]:
        parsed = urllib.parse.urlparse(url)
        if (parsed.hostname or "").lower() not in ("music.youtube.com", "www.youtube.com", "youtube.com", "m.youtube.com"):
            return None
        ref = (urllib.parse.parse_qs(parsed.query).get("list") or [""])[0]
        return ref if re.fullmatch(r"[A-Za-z0-9_-]{10,80}", ref) and not ref.startswith("RD") else None

    def read(self, ref: str) -> dict[str, Any]:
        data = self._ask(self._yt().get_playlist, "LM" if ref == "likes" else ref, limit=None)
        rows = [self._track(t) for t in data.get("tracks") or [] if t.get("videoId") and t.get("title")]
        songs = [song(c["title"], c["artist"], c["album"], "", c["duration"], c["artwork"], c["id"]) for c in rows]
        lost = len(data.get("tracks") or []) - len(rows)
        pictures = data.get("thumbnails") or []
        return {
            "name": data.get("title") or "Playlist", "description": data.get("description") or "", "cover": pictures[-1]["url"] if pictures else "",
            "songs": songs, "notice": f"{lost} songs were left out because they are no longer available." if lost > 0 else "",
        }

    def _query(self, text: str, kind: str = "songs") -> list[dict[str, Any]]:
        return [self._track(t) for t in self._ask(self._yt().search, text, filter=kind, limit=10)[:10] if t.get("videoId")]

    def search(self, want: dict[str, Any]) -> list[dict[str, Any]]:
        text = (matching.search_queries(want["title"], want["artist"])[1:] or [want["title"]])[0]
        found = self._query(text)
        ranked = rank(want, found)
        if not ranked or ranked[0][0] < matching.ACCEPT:
            found += self._query(text, "videos")
        return found

    def find(self, text: str) -> list[dict[str, Any]]:
        return self._query(text) + self._query(text, "videos")[:4]

    def create(self, name: str, description: str) -> tuple[str, str]:
        plain = str.maketrans("", "", "<>")
        ref = self._ask(self._yt().create_playlist, name.translate(plain) or "Playlist", description.translate(plain))
        if not isinstance(ref, str):
            raise ServiceProblem("YouTube Music couldn't create the playlist. Connect it again, then try again.")
        return ref, f"https://music.youtube.com/playlist?list={ref}"

    def existing(self, ref: str) -> set[str]:
        return {t.get("videoId") for t in self._ask(self._yt().get_playlist, ref, limit=None).get("tracks") or []} - {None}

    def add(self, ref: str, ids: list[str]) -> None:
        r = self._ask(self._yt().add_playlist_items, ref, ids, duplicates=True)
        if "SUCCEEDED" not in str(r.get("status") if isinstance(r, dict) else r):
            raise ServiceProblem("YouTube Music couldn't add the songs. Your progress is saved, so try again in a few minutes.")

    def like(self, ids: list[str]) -> None:
        from ytmusicapi import LikeStatus

        for i in ids:
            self._ask(self._yt().rate_song, i, LikeStatus.LIKE)


class Tidal(Service):
    key = "tidal"
    name = "TIDAL"
    reads = writes = True
    likes = "My Tracks"
    batch = 50
    workers = 2
    signs_in = True
    API = "https://openapi.tidal.com/v2"
    TOKENS = "https://auth.tidal.com/v1/oauth2/token"
    SCOPES = "user.read playlists.read playlists.write collection.read collection.write search.read"

    def __init__(self, http: Any = None) -> None:
        self.http = http or requests.Session()
        self._lock = threading.Lock()

    def _saved(self) -> dict[str, Any]:
        try:
            return json.loads(storage.get_config("tidal_tokens") or "{}")
        except ValueError:
            return {}

    def connected(self) -> bool:
        return bool(self._saved().get("refresh"))

    def sign_in_address(self, back: str) -> tuple[str, str, str]:
        verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = {
            "response_type": "code", "client_id": storage.get_config("tidal_client_id"), "redirect_uri": back, "scope": self.SCOPES,
            "code_challenge_method": "S256", "code_challenge": challenge, "state": state,
        }
        return "https://login.tidal.com/authorize?" + urllib.parse.urlencode(query), verifier, state

    def _save_tokens(self, r: Any, refresh: str = "", country: str = "") -> None:
        if r.status_code != 200:
            raise ServiceProblem("TIDAL didn't accept the sign-in. Check your Client ID and redirect address, then try again.")
        body = r.json()
        storage.set_config("tidal_tokens", json.dumps({
            "access": body["access_token"], "refresh": body.get("refresh_token") or refresh,
            "until": time.time() + int(body.get("expires_in") or 3600) - 120, "country": country,
        }))

    def finish_sign_in(self, code: str, verifier: str, back: str) -> None:
        self._save_tokens(self.http.post(self.TOKENS, data={
            "grant_type": "authorization_code", "client_id": storage.get_config("tidal_client_id"), "code": code, "redirect_uri": back, "code_verifier": verifier,
        }, timeout=20))
        me = self._call("GET", "/users/me").json()
        country = str(((me.get("data") or {}).get("attributes") or {}).get("country") or "US")
        storage.set_config("tidal_tokens", json.dumps({**self._saved(), "country": country}))

    def sign_out(self) -> None:
        storage.set_config("tidal_tokens", "")

    def _token(self, old: str = "") -> str:
        with self._lock:
            saved = self._saved()
            if not saved.get("refresh"):
                raise ServiceProblem("Connect TIDAL first.")
            if saved["access"] != old and time.time() < saved["until"]:
                return saved["access"]
            r = self.http.post(self.TOKENS, data={"grant_type": "refresh_token", "refresh_token": saved["refresh"], "client_id": storage.get_config("tidal_client_id")}, timeout=20)
            if r.status_code in (400, 401):
                self.sign_out()
                raise ServiceProblem("TIDAL signed you out. Connect it again, then try again.")
            if r.status_code != 200:
                raise ServiceProblem("TIDAL isn't responding. Try again in a few minutes.")
            self._save_tokens(r, saved["refresh"], saved.get("country") or "US")
            return self._saved()["access"]

    def _call(self, method: str, path: str, params: Optional[dict[str, Any]] = None, body: Any = None) -> Any:
        params = dict(params or {})
        if method == "GET" and path != "/users/me":
            params["countryCode"] = self._saved().get("country") or "US"
        headers = {"Accept": "application/vnd.api+json"}
        if body is not None:
            headers.update({"Content-Type": "application/vnd.api+json", "Idempotency-Key": secrets.token_hex(16)})
        token = ""
        for attempt in range(5):
            if not token:
                token = self._token()
            headers["Authorization"] = f"Bearer {token}"
            try:
                r = self.http.request(method, self.API + path, params=params, json=body, headers=headers, timeout=20)
            except requests.RequestException:
                time.sleep(1 + attempt)
                continue
            if r.status_code == 401 and attempt == 0:
                token = self._token(token)
                continue
            if r.status_code == 429:
                raise SlowDown(self.name, retry_after(r))
            if r.status_code >= 500:
                time.sleep(1 + attempt)
                continue
            if r.status_code in (401, 403):
                raise ServiceProblem("TIDAL didn't allow that. Connect it again and accept every permission it asks for.")
            return r
        raise ServiceProblem("TIDAL isn't responding. Your progress is saved, so try again in a few minutes.")

    def _pages(self, path: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        params = dict(params)
        while True:
            r = self._call("GET", path, params)
            if r.status_code != 200:
                raise ServiceProblem(f"TIDAL couldn't share that list (error {r.status_code}).")
            body = r.json()
            yield body
            links = body.get("links") or {}
            cursor = (links.get("meta") or {}).get("nextCursor") or (urllib.parse.parse_qs(urllib.parse.urlparse(links.get("next") or "").query).get("page[cursor]") or [""])[0]
            if not cursor or cursor == params.get("page[cursor]"):
                return
            params["page[cursor]"] = cursor

    @staticmethod
    def _seconds(value: str) -> int:
        m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)(?:\.\d+)?S)?", value or "")
        return sum(int(n or 0) * k for n, k in zip(m.groups(), (3600, 60, 1))) if m else 0

    def _tracks(self, body: dict[str, Any], wanted: list[str]) -> list[dict[str, Any]]:
        known = {(i.get("type"), i.get("id")): i for i in (body.get("included") or []) + (body["data"] if isinstance(body.get("data"), list) else []) if i.get("attributes")}

        def linked(item: dict[str, Any], name: str) -> list[dict[str, Any]]:
            refs = ((item.get("relationships") or {}).get(name) or {}).get("data") or []
            return [known[(x["type"], x["id"])] for x in (refs if isinstance(refs, list) else [refs]) if (x.get("type"), x.get("id")) in known]

        out = []
        for ref in wanted:
            t = known.get(("tracks", ref))
            if not t:
                continue
            a = t["attributes"]
            title = a.get("title") or ""
            if a.get("version") and a["version"].lower() not in title.lower():
                title = f"{title} ({a['version']})"
            albums = linked(t, "albums")
            covers = linked(albums[0], "coverArt") if albums else []
            files = sorted((covers[0]["attributes"].get("files") or []) if covers else [], key=lambda f: abs(int((f.get("meta") or {}).get("width") or 0) - 320))
            out.append(candidate(
                ref, title, ", ".join(x["attributes"].get("name") or "" for x in linked(t, "artists")), albums[0]["attributes"].get("title") or "" if albums else "",
                files[0]["href"] if files else "", self._seconds(a.get("duration") or ""), a.get("isrc") or "", f"https://tidal.com/track/{ref}",
            ))
        return out

    def _complete(self, body: dict[str, Any], wanted: list[str]) -> list[dict[str, Any]]:
        found = {c["id"]: c for c in self._tracks(body, wanted)}
        bare = [i for i in wanted if not found.get(i, {}).get("artist")]
        for start in range(0, len(bare), 20):
            part = bare[start : start + 20]
            r = self._call("GET", "/tracks", {"filter[id]": ",".join(part), "include": "artists,albums,albums.coverArt"})
            if r.status_code == 200:
                found.update({c["id"]: c for c in self._tracks(r.json(), part)})
        return [found[i] for i in wanted if i in found]

    def lists(self) -> list[dict[str, Any]]:
        out = [{"id": "likes", "kind": "likes", "name": "My Tracks", "count": None, "cover": ""}]
        for body in self._pages("/playlists", {"filter[owners.id]": "me"}):
            for p in body.get("data") or []:
                a = p.get("attributes") or {}
                out.append({"id": p["id"], "kind": "playlist", "name": a.get("name") or "Playlist", "count": a.get("numberOfTrackItems", a.get("numberOfItems")), "cover": ""})
        return out

    def link(self, url: str) -> Optional[str]:
        parsed = urllib.parse.urlparse(url)
        if (parsed.hostname or "").lower() not in ("tidal.com", "www.tidal.com", "listen.tidal.com"):
            return None
        m = re.search(r"/(playlist|album)/([0-9a-f-]{36}|\d+)", parsed.path)
        return (m.group(2) if m.group(1) == "playlist" else f"album:{m.group(2)}") if m else None

    def read(self, ref: str) -> dict[str, Any]:
        head: dict[str, Any] = {"name": "My Tracks"}
        params = {"include": "items,items.artists,items.albums,items.albums.coverArt"}
        if ref == "likes":
            path, params["sort"] = "/userCollectionTracks/me/relationships/items", "-addedAt"
        else:
            base = f"/albums/{ref[6:]}" if ref.startswith("album:") else f"/playlists/{urllib.parse.quote(ref, safe='')}"
            r = self._call("GET", base)
            if r.status_code != 200:
                raise ServiceProblem("That TIDAL link couldn't be opened. Check that it's shared publicly.")
            head = (r.json().get("data") or {}).get("attributes") or {}
            path = f"{base}/relationships/items"
        songs: list[dict[str, Any]] = []
        lost = 0
        for body in self._pages(path, params):
            wanted = [i["id"] for i in body.get("data") or [] if i.get("type") == "tracks"]
            rows = self._complete(body, wanted)
            lost += len(wanted) - len(rows)
            songs += [song(c["title"], c["artist"], c["album"], c["isrc"], c["duration"], c["artwork"], c["id"]) for c in rows]
        notice = f"{lost} songs were left out because they are no longer available." if lost else ""
        return {"name": head.get("name") or head.get("title") or "Playlist", "description": head.get("description") or "", "cover": "", "songs": songs, "notice": notice}

    def by_code(self, codes: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        unique = list(dict.fromkeys(c for c in codes if c))
        for start in range(0, len(unique), 20):
            r = self._call("GET", "/tracks", {"filter[isrc]": ",".join(unique[start : start + 20]), "include": "artists,albums,albums.coverArt"})
            if r.status_code == 200:
                body = r.json()
                for c in self._tracks(body, [t["id"] for t in body.get("data") or []]):
                    out.setdefault(c["isrc"], c)
        return out

    def _query(self, text: str) -> list[dict[str, Any]]:
        r = self._call("GET", "/searchResults", {"filter[query]": text[:200], "include": "tracks,tracks.artists,tracks.albums,tracks.albums.coverArt"})
        if r.status_code != 200:
            return []
        body = r.json()
        data = body.get("data") or []
        head = data[0] if isinstance(data, list) and data else data
        refs = (((head or {}).get("relationships") or {}).get("tracks") or {}).get("data") or []
        return self._complete(body, [x["id"] for x in refs[:12]])

    def search(self, want: dict[str, Any]) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for q in matching.search_queries(want["title"], want["artist"])[1:3] or [want["title"]]:
            found += self._query(q)
            ranked = rank(want, found)
            if ranked and ranked[0][0] >= 0.9:
                break
        return found

    def find(self, text: str) -> list[dict[str, Any]]:
        return self._query(text)

    def create(self, name: str, description: str) -> tuple[str, str]:
        r = self._call("POST", "/playlists", body={"data": {"type": "playlists", "attributes": {"name": name, "accessType": "UNLISTED"}}})
        if r.status_code >= 300:
            raise ServiceProblem(f"TIDAL couldn't create the playlist (error {r.status_code}).")
        ref = r.json()["data"]["id"]
        return ref, f"https://tidal.com/playlist/{ref}"

    def existing(self, ref: str) -> set[str]:
        return {i["id"] for body in self._pages(f"/playlists/{ref}/relationships/items", {}) for i in body.get("data") or []}

    def _send(self, path: str, ids: list[str]) -> None:
        r = self._call("POST", path, body={"data": [{"id": i, "type": "tracks"} for i in ids]})
        if r.status_code >= 300:
            raise ServiceProblem(f"TIDAL couldn't add the songs (error {r.status_code}).")

    def add(self, ref: str, ids: list[str]) -> None:
        self._send(f"/playlists/{ref}/relationships/items", ids)

    def like(self, ids: list[str]) -> None:
        self._send("/userCollectionTracks/me/relationships/items", ids)


class Deezer(Service):
    key = "deezer"
    name = "Deezer"
    reads = True
    API = "https://api.deezer.com"

    def __init__(self, http: Any = None) -> None:
        self.http = http or requests.Session()

    def connected(self) -> bool:
        return True

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        for attempt in range(4):
            r = self.http.get(f"{self.API}{path}", params=params, timeout=15)
            body = r.json() if r.status_code == 200 else {}
            problem = body.get("error") or {}
            if problem.get("code") == 4:
                raise SlowDown(self.name, 5)
            if problem or r.status_code == 404:
                raise ServiceProblem("That Deezer link couldn't be opened. Check that it's public.")
            if r.status_code == 200:
                return body
            time.sleep(1 + attempt)
        raise ServiceProblem("Deezer isn't responding. Try again in a few minutes.")

    def link(self, url: str) -> Optional[str]:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
        if host in ("link.deezer.com", "deezer.page.link"):
            try:
                parsed = urllib.parse.urlparse(self.http.get(f"https://{host}{parsed.path}", timeout=15).url)
            except requests.RequestException:
                return None
            host = (parsed.hostname or "").lower()
        if host not in ("deezer.com", "www.deezer.com"):
            return None
        m = re.search(r"/(playlist|album)/(\d+)", parsed.path)
        return f"{m.group(1)}:{m.group(2)}" if m else None

    def read(self, ref: str) -> dict[str, Any]:
        kind, number = ref.split(":", 1)
        head = self._get(f"/{kind}/{int(number)}")
        album = head.get("title") if kind == "album" else ""
        songs: list[dict[str, Any]] = []
        while True:
            body = self._get(f"/{kind}/{int(number)}/tracks", limit=100, index=len(songs))
            rows = body.get("data") or []
            for t in rows:
                disc = t.get("album") or {}
                songs.append(song(t.get("title"), (t.get("artist") or {}).get("name"), disc.get("title") or album, t.get("isrc"), t.get("duration"), disc.get("cover_medium") or head.get("cover_medium"), t.get("id")))
            if not rows or not body.get("next"):
                break
        return {"name": head.get("title") or "Playlist", "description": head.get("description") or "", "cover": head.get("picture_medium") or head.get("cover_medium") or "", "songs": songs, "notice": ""}


class SoundCloud(Service):
    key = "soundcloud"
    name = "SoundCloud"
    reads = True
    syncs = False

    def connected(self) -> bool:
        return True

    @staticmethod
    def about(url: str) -> dict[str, str]:
        if not re.match(r"https://soundcloud\.com/[^/]+/[^/]", url):
            return {"name": "", "cover": ""}
        try:
            r = requests.get("https://soundcloud.com/oembed", params={"format": "json", "url": url}, timeout=8)
            data = r.json() if r.ok else {}
        except (requests.RequestException, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        return {
            "name": str(data.get("title") or "").removesuffix(f" by {data.get('author_name')}"),
            "cover": str(data.get("thumbnail_url") or ""),
        }


class File(Service):
    key = "file"
    name = "File"
    reads = writes = True
    syncs = False

    def connected(self) -> bool:
        return True


def build(player: Any, apple: sources.AppleMusicClient) -> dict[str, Service]:
    return {s.key: s for s in (Spotify(player), AppleMusic(apple), YouTubeMusic(), Tidal(), Deezer(), SoundCloud(), File())}

