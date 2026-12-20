from __future__ import annotations

import functools
import logging
import queue
import re
import threading
import time
import unicodedata
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

import requests

import hosted
import matching
import people
import storage

log = logging.getLogger("nowheard.spotify")

BROWSER_DATA_DIR = Path("browser_data")
EXTENSIONS_DIR = Path("/app/extensions")

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

AD_BLOCK_PATTERNS = (
    "spclient.wg.spotify.com/ad-logic",
    "spclient.wg.spotify.com/ads",
    "spclient.wg.spotify.com/gabo-receiver-service",
    "adeventtracker.spotify.com",
    "audio-ak-spotify-com.akamaized.net/audio/",
    "audio4-fa.scdn.co/audio/ad",
    "heads-fa.spotify.com/ads",
    "doubleclick.net",
    "googlesyndication.com",
    "googletagmanager.com",
    "google-analytics.com",
    "pubads.g.doubleclick.net",
    "adservice.google.com",
    "/ad-logic/",
    "/ads/",
    "ads-api",
)

HEAVY_MEDIA_PATTERNS = (
    r"i\.scdn\.co/image",
    r"mosaic\.scdn\.co",
    r"image-cdn-[a-z0-9-]+\.spotifycdn\.com",
    r"canvaz\.scdn\.co",
    r"video[a-z0-9-]*\.scdn\.co",
    r"video[a-z0-9-]*\.akamaized\.net",
)

BLOCK_ROUTE_RE = re.compile(
    "|".join([re.escape(p).replace("\\-", "-") for p in AD_BLOCK_PATTERNS] + list(HEAVY_MEDIA_PATTERNS)),
    re.IGNORECASE,
)

AD_SUPPRESS_INIT_SCRIPT = """
(() => {
  const style = document.createElement('style');
  style.textContent = `
    [data-testid="upgrade-button"],
    [data-testid="billboard-ad"],
    [data-testid="ad-slot-container"],
    [data-testid="hpto-parent-container"],
    aside[aria-label*="Upgrade"] { display: none !important; }
  `;
  if (document.head) document.head.appendChild(style);
  else document.addEventListener('DOMContentLoaded', () => document.head && document.head.appendChild(style));
})();
"""


def normalize_text(value: str) -> str:
    text = re.sub(r"\s*[\(\[].*?(feat\.?|ft\.?|remaster|deluxe|bonus|version|edit|explicit).*?[\)\]]", "", value or "", flags=re.IGNORECASE)
    text = re.sub(r"\b(feat\.?|ft\.?)\s+.*$", "", text, flags=re.IGNORECASE)
    text = unicodedata.normalize("NFKD", text)
    text = unicodedata.normalize("NFKC", "".join(ch for ch in text if unicodedata.category(ch) != "Mn")).lower()
    text = re.sub(r"[^\w\s]|_", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _clean_search_terms(title: str, artist: str) -> tuple[str, str]:
    clean_t = re.sub(r"\s*[\(\[].*?[\)\]]", "", title or "").replace('"', "").strip() or (title or "").strip()
    return clean_t, matching.primary_artist(artist)


def score_track_candidate(title: str, artist: str, candidate: dict[str, Any], duration: int = 0, album: str = "", isrc: str = "") -> float:
    return matching.score(title, artist, candidate, duration=duration, album=album, isrc=isrc)


JS_SEARCH_ROWS = """() => {
                            const out = [];
                            const seen = new Set();
                            const scope = document.querySelector('main') || document;
                            for (const row of scope.querySelectorAll('[data-testid="tracklist-row"]')) {
                                const link = row.querySelector('a[href*="/track/"]');
                                if (!link) continue;
                                const m = (link.getAttribute('href') || '').match(/\\/track\\/([A-Za-z0-9]{22})/);
                                if (!m || seen.has(m[1])) continue;
                                seen.add(m[1]);
                                const artists = Array.from(row.querySelectorAll('a[href*="/artist/"]')).map(a => (a.textContent || '').trim()).filter(Boolean);
                                const album = row.querySelector('a[href*="/album/"]');
                                const time = Array.from(row.querySelectorAll('div, span')).map(e => (e.childElementCount === 0 ? (e.textContent || '').trim() : '')).find(t => /^\\d{1,2}:\\d{2}$/.test(t)) || '';
                                out.push({ id: m[1], name: (link.textContent || '').trim(), artists, album: album ? (album.textContent || '').trim() : '', time });
                                if (out.length >= 10) break;
                            }
                            return out;
                        }"""


def parse_search_tracks(body: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    data = (body or {}).get("data") if isinstance(body, dict) else None
    items = ((((data or {}).get("searchV2") or {}).get("tracksV2") or {}).get("items")) or []
    for it in items:
        d = ((it or {}).get("item") or {}).get("data") or {}
        uri = d.get("uri") or ""
        if not uri.startswith("spotify:track:"):
            continue
        if (d.get("playability") or {}).get("playable") is False:
            continue
        out.append(
            {
                "id": uri.rsplit(":", 1)[-1],
                "uri": uri,
                "name": d.get("name") or "",
                "artists": [{"name": ((a or {}).get("profile") or {}).get("name", "")} for a in (d.get("artists") or {}).get("items") or []],
                "duration_ms": int((d.get("duration") or {}).get("totalMilliseconds") or 0),
                "album": (d.get("albumOfTrack") or {}).get("name") or "",
            }
        )
    return out


def parse_track_id(raw: str) -> Optional[str]:
    value = (raw or "").strip()
    if value.startswith("spotify:track:"):
        value = value.split("spotify:track:", 1)[1]
    elif "open.spotify.com" in value:
        parsed = urllib.parse.urlparse(value)
        parts = [p for p in parsed.path.split("/") if p]
        if "track" in parts:
            idx = parts.index("track")
            if idx + 1 < len(parts):
                value = parts[idx + 1]
    if re.fullmatch(r"[A-Za-z0-9]{22}", value):
        return value
    return None


def parse_playlist_id(raw: str) -> Optional[str]:
    value = (raw or "").strip()
    if value.startswith("spotify:playlist:"):
        value = value.split("spotify:playlist:", 1)[1]
    elif "open.spotify.com" in value:
        parsed = urllib.parse.urlparse(value)
        parts = [p for p in parsed.path.split("/") if p]
        if "playlist" in parts:
            idx = parts.index("playlist")
            if idx + 1 < len(parts):
                value = parts[idx + 1]
    if re.fullmatch(r"[A-Za-z0-9]{22}", value):
        return value
    return None


def parse_spotify_collection(raw: str) -> Optional[tuple[str, str, str]]:
    val = (raw or "").strip()
    if not val:
        return None
    low = val.lower()
    if low in ("liked", "liked songs", "spotify:collection:tracks") or "/collection/tracks" in low:
        return ("liked", "liked", "https://open.spotify.com/collection/tracks")
    for kind in ("playlist", "album", "artist"):
        if val.startswith(f"{kind}:") and re.fullmatch(r"[A-Za-z0-9]{22}", val.split(":", 1)[1]):
            cid = val.split(":", 1)[1]
            key = cid if kind == "playlist" else f"{kind}:{cid}"
            return (kind, key, f"https://open.spotify.com/{kind}/{cid}")
        if val.startswith(f"spotify:{kind}:"):
            cid = val.split(f"spotify:{kind}:", 1)[1].strip()
            if re.fullmatch(r"[A-Za-z0-9]{22}", cid):
                key = cid if kind == "playlist" else f"{kind}:{cid}"
                return (kind, key, f"https://open.spotify.com/{kind}/{cid}")
        if "open.spotify.com" in val:
            parsed = urllib.parse.urlparse(val)
            parts = [p for p in parsed.path.split("/") if p]
            if kind in parts:
                idx = parts.index(kind)
                if idx + 1 < len(parts) and re.fullmatch(r"[A-Za-z0-9]{22}", parts[idx + 1]):
                    cid = parts[idx + 1]
                    key = cid if kind == "playlist" else f"{kind}:{cid}"
                    return (kind, key, f"https://open.spotify.com/{kind}/{cid}")
    if re.fullmatch(r"[A-Za-z0-9]{22}", val):
        return ("playlist", val, f"https://open.spotify.com/playlist/{val}")
    return None


def parse_mmss(text: str) -> int:
    cleaned = (text or "").strip()
    parts = cleaned.split(":")
    try:
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    except ValueError:
        return 0
    return 0


@functools.lru_cache(maxsize=1)
def discover_extensions() -> list[str]:
    if not EXTENSIONS_DIR.exists():
        return []
    found: list[str] = []
    for child in sorted(EXTENSIONS_DIR.iterdir()):
        if child.is_dir() and (child / "manifest.json").exists():
            found.append(str(child))
    return found


def profile_folder(space: str) -> Path:
    return BROWSER_DATA_DIR / f"person-{space}" if space else BROWSER_DATA_DIR


class SpotifyPlayer:
    BASE_URL = "https://open.spotify.com"

    def __init__(self, space: str = people.MAIN) -> None:
        self.profile = profile_folder(space)
        self._pw = None
        self._ctx = None
        self._page = None
        self._access_token: Optional[str] = None
        self._web_client_token: Optional[str] = None
        self._token_at: float = 0.0
        self._api_search_blocked_until: float = 0.0
        self._client_token: Optional[str] = None
        self._client_token_exp: float = 0.0
        self._device_id: Optional[str] = None
        self._track_cache: dict[tuple[str, str], tuple[str, str]] = {}
        self._miss_cache: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._browser_tasks: queue.Queue = queue.Queue()
        self._browser_thread_id: Optional[int] = None
        self._http = requests.Session()
        self._session_expired = False
        self.wanted_until: float = 0.0
        self.wake: Callable[[], None] = lambda: None

    def wanted(self) -> bool:
        return time.monotonic() < self.wanted_until

    def user_token(self, refresh: bool = False, timeout: float = 75) -> Optional[str]:
        self.wanted_until = time.monotonic() + 300
        token = self._access_token
        fresh = token and time.monotonic() - self._token_at < 3000
        if fresh and not refresh:
            return token
        with self._refresh_lock:
            if self._access_token and self._access_token != token:
                return self._access_token
            started = time.monotonic()
            if self._ctx:
                try:
                    self._run_on_browser_thread(self._refresh_token_in_tab, timeout=timeout)
                except Exception as exc:
                    log.warning("Couldn't refresh the Spotify session: %s", type(exc).__name__)
            else:
                self.wake()
            while time.monotonic() - started < timeout:
                if self._token_at > started and self._access_token:
                    return self._access_token
                if self._session_expired:
                    return None
                time.sleep(0.5)
            return None

    def _refresh_token_in_tab(self) -> None:
        self._access_token = None
        tab = self._ctx.new_page()
        try:
            tab.goto(self.BASE_URL, wait_until="domcontentloaded", timeout=25_000)
            for _ in range(30):
                if self._access_token:
                    return
                tab.wait_for_timeout(500)
        finally:
            tab.close()

    def search_in_tab(self, title: str, artist: str, duration: int = 0, album: str = "", isrc: str = "") -> list[dict[str, Any]]:
        self.user_token()

        def work() -> list[dict[str, Any]]:
            tab = self._ctx.new_page()
            try:
                return self._search_via_browser_ui(title, artist, duration, album, [isrc] if isrc else [], page=tab)
            finally:
                tab.close()

        return self._run_on_browser_thread(work, timeout=120) or []

    def _on_route(self, route) -> None:
        try:
            route.abort()
        except Exception:
            pass

    def _on_request(self, req) -> None:
        url = req.url
        if "api.spotify.com" in url or "api-partner.spotify.com" in url:
            auth = req.headers.get("authorization", "")
            if auth.startswith("Bearer ") and len(auth) > 40:
                self._access_token = auth
                self._token_at = time.monotonic()
            ct = req.headers.get("client-token", "")
            if ct and len(ct) > 20:
                self._web_client_token = ct

    def _api_headers(self, token: str) -> dict[str, str]:
        headers = {
            "Authorization": token,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if self._web_client_token and token == self._access_token:
            headers["client-token"] = self._web_client_token
        return headers

    def launch(self) -> None:
        if hosted.on():
            raise RuntimeError("Spotify playback isn't available on this server.")
        from playwright.sync_api import sync_playwright

        self._session_expired = False
        self._browser_thread_id = threading.get_ident()
        self.profile.mkdir(parents=True, exist_ok=True)
        for lock_file in self.profile.glob("Singleton*"):
            try:
                lock_file.unlink()
            except OSError:
                pass

        extensions = discover_extensions()
        args = [
            "--autoplay-policy=no-user-gesture-required",
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--renderer-process-limit=2",
            "--disable-background-networking",
            "--disable-sync",
            "--disable-default-apps",
            "--disable-translate",
            "--metrics-recording-only",
            "--js-flags=--max-old-space-size=256",
            "--disable-site-isolation-trials",
            "--process-per-site",
            "--disable-component-update",
            "--disable-domain-reliability",
            "--disable-breakpad",
            "--disable-hang-monitor",
            "--no-first-run",
            "--disk-cache-size=33554432",
            "--window-size=1280,800",
        ]
        if extensions:
            joined = ",".join(extensions)
            args.append(f"--disable-extensions-except={joined}")
            args.append(f"--load-extension={joined}")
            log.info("Loaded Chromium extensions: %s", joined)

        self._pw = sync_playwright().start()
        launch_kwargs = {
            "user_data_dir": str(self.profile),
            "headless": False,
            "user_agent": USER_AGENT,
            "args": args,
            "viewport": {"width": 1280, "height": 800},
            "ignore_default_args": ["--enable-automation"],
        }
        chrome_bin = next(
            (p for p in ("/usr/bin/google-chrome-stable", "/usr/bin/google-chrome") if Path(p).exists()),
            None,
        )
        if chrome_bin:
            self._ctx = self._pw.chromium.launch_persistent_context(
                executable_path=chrome_bin, **launch_kwargs
            )
        else:
            try:
                self._ctx = self._pw.chromium.launch_persistent_context(channel="chrome", **launch_kwargs)
            except Exception:
                self._ctx = self._pw.chromium.launch_persistent_context(**launch_kwargs)
        self._ctx.add_init_script(AD_SUPPRESS_INIT_SCRIPT)
        self._ctx.route(BLOCK_ROUTE_RE, self._on_route)
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        self._page.on("request", self._on_request)

        sp_dc = storage.get_config("spotify_sp_dc")
        if sp_dc:
            self._ctx.add_cookies(
                [
                    {
                        "name": "sp_dc",
                        "value": sp_dc,
                        "domain": ".spotify.com",
                        "path": "/",
                        "secure": True,
                        "httpOnly": True,
                    }
                ]
            )

        self._page.goto(self.BASE_URL, wait_until="domcontentloaded", timeout=60_000)
        self._wait_for_session_ready()
        self._sync_rotated_sp_dc()

    def _wait_for_session_ready(self) -> None:
        if not self._page:
            return
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self._access_token:
                storage.set_token_health("spotify", True, "Connected")
                return
            try:
                login_btn = self._page.locator('[data-testid="login-button"]').first
                if login_btn.is_visible(timeout=500):
                    self._session_expired = True
                    storage.set_token_health(
                        "spotify",
                        False,
                        "sp_dc cookie expired or invalid. Paste a fresh sp_dc in Settings.",
                    )
                    log.warning("Spotify web player shows logged-out state.")
                    return
            except Exception:
                pass
            time.sleep(1)

        if self._access_token:
            storage.set_token_health("spotify", True, "Connected")

    def _sync_rotated_sp_dc(self) -> None:
        if not self._ctx:
            return
        try:
            cookies = self._ctx.cookies(["https://open.spotify.com"])
            for c in cookies:
                if c.get("name") == "sp_dc" and c.get("value"):
                    current = storage.get_config("spotify_sp_dc")
                    if c["value"] != current:
                        storage.set_config("spotify_sp_dc", c["value"])
                        log.info("Persisted rotated sp_dc cookie.")
                    return
        except Exception:
            pass

    def shutdown(self) -> None:
        for obj, method in (
            (self._page, "close"),
            (self._ctx, "close"),
            (self._pw, "stop"),
        ):
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception:
                    pass
        self._page = None
        self._ctx = None
        self._pw = None
        self._access_token = None
        self._device_id = None
        self._browser_thread_id = None

    def process_pending_browser_tasks(self) -> None:
        if threading.get_ident() != self._browser_thread_id or not self._ctx:
            return
        while True:
            try:
                fn, box, done = self._browser_tasks.get_nowait()
            except queue.Empty:
                break
            try:
                box["result"] = fn()
            except Exception as exc:
                box["error"] = exc
            finally:
                done.set()

    def _run_on_browser_thread(self, fn: Callable[[], Any], timeout: float = 40.0) -> Any:
        if not self._ctx or self._browser_thread_id is None:
            return None
        if threading.get_ident() == self._browser_thread_id:
            return fn()
        box: dict[str, Any] = {}
        done = threading.Event()
        self._browser_tasks.put((fn, box, done))
        if not done.wait(timeout=timeout):
            raise RuntimeError("Timed out waiting for Spotify browser session.")
        if "error" in box:
            raise box["error"]
        return box.get("result")

    def is_alive(self) -> bool:
        if self._session_expired:
            return False
        if not self._page:
            return False
        try:
            return self._page.evaluate("() => document.readyState") in ("complete", "interactive")
        except Exception:
            return False

    def _get_client_credentials_token(self) -> Optional[str]:
        cid = storage.get_config("spotify_client_id")
        secret = storage.get_config("spotify_client_secret")
        if not cid or not secret:
            return None
        if self._client_token and time.monotonic() < self._client_token_exp:
            return self._client_token
        try:
            r = self._http.post(
                "https://accounts.spotify.com/api/token",
                data={"grant_type": "client_credentials"},
                auth=(cid, secret),
                timeout=10,
            )
            if r.status_code == 200:
                payload = r.json()
                token = payload.get("access_token")
                if token:
                    self._client_token = f"Bearer {token}"
                    self._client_token_exp = time.monotonic() + max(60, int(payload.get("expires_in", 3600)) - 120)
                    return self._client_token
        except Exception as exc:
            log.warning("Spotify client credentials error: %s", exc)
        return None

    def get_search_token(self) -> Optional[str]:
        if self._access_token and (time.monotonic() - self._token_at) < 2400:
            return self._access_token
        return self._get_client_credentials_token() or self._access_token

    def _api_get(self, params: dict[str, Any]) -> Optional[list[dict[str, Any]]]:
        if time.monotonic() < self._api_search_blocked_until:
            return None
        token = self.get_search_token()
        if not token:
            return None
        for attempt in range(2):
            try:
                r = self._http.get(
                    "https://api.spotify.com/v1/search",
                    headers=self._api_headers(token),
                    params={**params, "type": "track"},
                    timeout=6,
                )
            except Exception as exc:
                log.debug("Spotify search error: %s", exc)
                return None
            if r.status_code == 429:
                self._api_search_blocked_until = time.monotonic() + 900
                log.warning("Spotify search rate-limited (429). Pausing API search for 15 minutes.")
                return None
            if r.status_code == 401 and attempt == 0:
                self._access_token = None
                token = self._get_client_credentials_token()
                if not token:
                    return None
                continue
            if r.status_code != 200:
                return None
            return (r.json().get("tracks") or {}).get("items") or []
        return None

    def _api_candidates(self, title: str, artist: str, isrc: str, duration: int, album: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        if isrc:
            items = self._api_get({"q": f"isrc:{isrc}", "limit": 5})
            if items is None:
                return found
            found.extend(items)
            if any(matching.candidate_isrc(i) == isrc for i in items):
                return found
        for q in matching.search_queries(title, artist):
            items = self._api_get({"q": q, "limit": 8})
            if items is None:
                break
            found.extend(items)
            _, sc = matching.best_candidate(title, artist, found, duration=duration, album=album, isrc=isrc)
            if sc >= 0.9:
                break
        return found

    def _deezer_track(self, title: str, artist: str, duration: int, album: str) -> Optional[dict[str, Any]]:
        core = matching.core_title(title)
        primary = matching.primary_artist(artist)
        queries = [f'artist:"{primary}" track:"{core}"', f"{primary} {core}"]
        pool: list[dict[str, Any]] = []
        for q in queries:
            try:
                r = self._http.get("https://api.deezer.com/search", params={"q": q, "limit": 8}, timeout=6)
                if r.status_code != 200:
                    continue
                for it in r.json().get("data") or []:
                    pool.append(
                        {
                            "id": str(it.get("id") or ""),
                            "name": it.get("title") or "",
                            "artists": [{"name": (it.get("artist") or {}).get("name", "")}],
                            "duration": int(it.get("duration") or 0),
                            "album": (it.get("album") or {}).get("title", ""),
                            "link": it.get("link") or "",
                        }
                    )
            except Exception as exc:
                log.debug("Deezer search failed: %s", exc)
            best, sc = matching.best_candidate(title, artist, pool, duration=duration, album=album)
            if best and sc >= matching.ACCEPT:
                break
        best, sc = matching.best_candidate(title, artist, pool, duration=duration, album=album)
        if not best or sc < matching.ACCEPT:
            return None
        try:
            r = self._http.get(f"https://api.deezer.com/track/{best['id']}", timeout=6)
            if r.status_code == 200:
                best["isrc"] = str(r.json().get("isrc") or "").strip().upper()
        except Exception:
            pass
        return best

    def _search_via_browser_ui(
        self, title: str, artist: str, duration: int = 0, album: str = "", isrcs: Optional[list[str]] = None, page: Any = None
    ) -> list[dict[str, Any]]:
        page = page or self._page
        if not page:
            return []
        found: list[dict[str, Any]] = []
        queries = [f"isrc:{x}" for x in dict.fromkeys(isrcs or []) if x]
        queries += matching.search_queries(title, artist)[1:3] or [f"{title} {artist}"]
        for query in queries:
            before = len(found)
            search_url = f"{self.BASE_URL}/search/{urllib.parse.quote(query)}/tracks"
            rows: list[dict[str, Any]] = []
            with self._lock:
                try:
                    graph: Optional[dict[str, Any]] = None
                    try:
                        with page.expect_response(
                            lambda r: "pathfinder" in r.url and "searchTracks" in ((r.request.post_data or "") + r.url),
                            timeout=15_000,
                        ) as info:
                            page.goto(search_url, wait_until="domcontentloaded", timeout=25_000)
                        graph = info.value.json()
                    except Exception:
                        graph = None
                    parsed = parse_search_tracks(graph) if graph else []
                    if parsed and query.startswith("isrc:"):
                        parsed = [{**c, "isrc": query[5:], "_trust": 0.0} for c in parsed]
                    if parsed:
                        found.extend(parsed)
                    else:
                        try:
                            page.locator('main [data-testid="tracklist-row"]').first.wait_for(state="visible", timeout=8_000)
                            time.sleep(0.35)
                        except Exception:
                            continue
                        rows = page.evaluate(JS_SEARCH_ROWS)
                except Exception as exc:
                    log.warning("Spotify Web UI search failed for %s — %s: %s", title, artist, exc)
                    continue
            if query.startswith("isrc:") and len(found) > before:
                break
            for row in rows or []:
                found.append(
                    {
                        "id": row.get("id"),
                        "uri": f"spotify:track:{row.get('id')}",
                        "name": row.get("name", ""),
                        "artists": [{"name": a} for a in row.get("artists") or []],
                        "album": row.get("album", ""),
                        "duration": parse_mmss(row.get("time", "")) if row.get("time") else 0,
                    }
                )
            _, sc = matching.best_candidate(title, artist, found, duration=duration, album=album)
            if sc >= matching.ACCEPT:
                break
        return found

    def pre_resolve_track(self, title: str, artist: str, isrc: str = "", duration: int = 0, album: str = "") -> Optional[tuple[str, str]]:
        return self.search_track(title, artist, isrc=isrc, duration=duration, album=album, allow_browser=False)

    def search_track(
        self,
        title: str,
        artist: str,
        isrc: str = "",
        allow_browser: bool = True,
        duration: int = 0,
        album: str = "",
    ) -> Optional[tuple[str, str]]:
        norm_title = normalize_text(title)
        norm_artist = normalize_text(artist)
        norm_key = f"norm:{norm_artist}::{norm_title}"
        clean_isrc = (isrc or "").strip().upper()
        isrc_key = f"isrc:{clean_isrc}" if clean_isrc else ""
        duration = int(duration or 0)

        cached = storage.get_spotify_cache([norm_key, isrc_key])
        if cached:
            return cached

        key = (norm_title, norm_artist)
        if key in self._track_cache:
            return self._track_cache[key]
        miss_until = self._miss_cache.get(key, 0.0)
        if miss_until > time.monotonic() and not allow_browser:
            return None

        def _remember(cand: dict[str, Any], sc: float, how: str) -> tuple[str, str]:
            tid = cand["id"]
            result = (tid, cand.get("uri") or f"spotify:track:{tid}")
            if len(self._track_cache) >= 500:
                self._track_cache.clear()
            self._track_cache[key] = result
            self._miss_cache.pop(key, None)
            storage.save_spotify_cache(norm_key, result[0], result[1])
            found_isrc = matching.candidate_isrc(cand)
            for k in {isrc_key, f"isrc:{found_isrc}" if found_isrc else ""} - {""}:
                storage.save_spotify_cache(k, result[0], result[1])
            log.info("Matched on Spotify via %s: %s — %s → %s (score %.2f)", how, title, artist, tid, sc)
            return result

        pool: list[dict[str, Any]] = []
        sources_used: dict[str, str] = {}

        def _collect(items: list[dict[str, Any]], how: str) -> None:
            for it in items or []:
                if it and it.get("id"):
                    pool.append(it)
                    sources_used.setdefault(it["id"], how)

        def _best() -> tuple[Optional[dict[str, Any]], float]:
            return matching.best_candidate(title, artist, pool, duration=duration, album=album, isrc=clean_isrc)

        with ThreadPoolExecutor(max_workers=2) as ex:
            api_f = ex.submit(people.bound(self._api_candidates), title, artist, clean_isrc, duration, album)
            dz_f = ex.submit(people.bound(self._deezer_track), title, artist, duration, album)
            try:
                _collect(api_f.result(timeout=30), "Spotify search")
            except Exception:
                pass
            try:
                deezer = dz_f.result(timeout=20)
            except Exception:
                deezer = None

        best, sc = _best()
        if best and sc >= matching.ACCEPT:
            return _remember(best, sc, sources_used.get(best["id"], "Spotify search"))

        if deezer and deezer.get("isrc") and deezer["isrc"] != clean_isrc:
            items = self._api_get({"q": f"isrc:{deezer['isrc']}", "limit": 5}) or []
            for it in items:
                if matching.candidate_isrc(it) == deezer["isrc"]:
                    it = {**it, "_trust": 0.12}
                _collect([it], "Deezer ISRC")
            best, sc = _best()
            if best and sc >= matching.ACCEPT:
                return _remember(best, sc, sources_used.get(best["id"], "Deezer ISRC"))

        if allow_browser:
            isrcs = [x for x in (clean_isrc, (deezer or {}).get("isrc", "")) if x]
            _collect(self._search_via_browser_ui(title, artist, duration=duration, album=album, isrcs=isrcs), "Spotify app search")
            best, sc = _best()

        if best and sc >= matching.FALLBACK:
            return _remember(best, sc, sources_used.get(best["id"], "search"))

        if len(self._miss_cache) > 2000:
            self._miss_cache.clear()
        self._miss_cache[key] = time.monotonic() + 6 * 3600
        log.info("No confident Spotify match for %s — %s (best score %.2f)", title, artist, sc)
        return None

    def _is_playing_ad(self) -> bool:
        if not self._page:
            return False
        try:
            return bool(
                self._page.evaluate(
                    """() => {
                        const widget = document.querySelector('[data-testid="now-playing-widget"]');
                        if (!widget) return false;
                        const label = (widget.getAttribute('aria-label') || '').toLowerCase();
                        const text = (widget.textContent || '').toLowerCase();
                        return label.includes('advertisement') || text.includes('advertisement') || text.includes('spotify ad');
                    }"""
                )
            )
        except Exception:
            return False

    def _playback_seconds(self) -> int:
        if not self._page:
            return 0
        try:
            pos = self._page.locator('[data-testid="playback-position"]').first
            if pos.is_visible(timeout=500):
                return parse_mmss(pos.inner_text(timeout=500))
        except Exception:
            pass
        return 0

    def _playback_duration(self) -> int:
        if not self._page:
            return 0
        try:
            dur = self._page.locator('[data-testid="playback-duration"]').first
            if dur.is_visible(timeout=500):
                return parse_mmss(dur.inner_text(timeout=500))
        except Exception:
            pass
        return 0

    def _ensure_unmuted(self) -> None:
        if not self._page:
            return
        try:
            mute_btn = self._page.locator('[data-testid="volume-bar-toggle-mute-button"]').first
            if mute_btn.is_visible(timeout=1000):
                label = (mute_btn.get_attribute("aria-label") or "").lower()
                if "unmute" in label:
                    mute_btn.click(timeout=2000)
        except Exception:
            pass

    def _dismiss_banners(self) -> None:
        if not self._page:
            return
        for sel in ("#onetrust-accept-btn-handler", 'button[aria-label="Close"]'):
            try:
                el = self._page.locator(sel).first
                if el.is_visible(timeout=250):
                    el.click(timeout=1000)
            except Exception:
                pass

    def _is_player_playing(self) -> bool:
        if not self._page:
            return False
        try:
            btn = self._page.locator('[data-testid="control-button-playpause"]').first
            if btn.is_visible(timeout=300):
                label = (btn.get_attribute("aria-label") or "").lower()
                return "pause" in label
        except Exception:
            pass
        return False

    def _click_track_play(self) -> bool:
        if not self._page:
            return False
        self._dismiss_banners()
        selectors = [
            '[data-testid="action-bar-row"] [data-testid="play-button"]',
            'main [data-testid="play-button"]',
            'main button[aria-label^="Play"]',
            '[data-testid="tracklist-row"] button[aria-label^="Play"]',
        ]
        for sel in selectors:
            try:
                btn = self._page.locator(sel).first
                btn.wait_for(state="visible", timeout=5000)
                label = (btn.get_attribute("aria-label") or "").lower()
                if "pause" in label:
                    return True
                btn.scroll_into_view_if_needed(timeout=2000)
                btn.click(timeout=2500)
                return True
            except Exception:
                continue
        try:
            ctrl = self._page.locator('[data-testid="control-button-playpause"]').first
            if ctrl.is_visible(timeout=1500):
                label = (ctrl.get_attribute("aria-label") or "").lower()
                if "pause" in label:
                    return True
                ctrl.click(timeout=2000)
                return True
        except Exception:
            pass
        return False

    def seek_to(self, seconds: int) -> bool:
        if not self._page or seconds < 0:
            return False
        try:
            dur = self._playback_duration()
            if dur <= 0:
                return False
            ratio = max(0.0, min(0.98, seconds / float(dur)))
            bar = self._page.locator('[data-testid="playback-progressbar"]').first
            box = bar.bounding_box(timeout=2000)
            if not box or box["width"] <= 0:
                return False
            self._page.mouse.click(box["x"] + box["width"] * ratio, box["y"] + box["height"] / 2.0)
            return True
        except Exception:
            return False

    def play_track_free(
        self,
        track_id: str,
        target_seconds: int,
        stop_event: threading.Event,
        on_progress: Optional[Callable[[int, int, str], None]] = None,
        full_track: bool = True,
        has_next_fn: Optional[Callable[[], bool]] = None,
        skip_event: Optional[threading.Event] = None,
        instant_switch: bool = True,
        start_seconds: int = 0,
    ) -> bool:
        if not self._page:
            return False

        with self._lock:
            target_url = f"{self.BASE_URL}/track/{track_id}"
            navigated_spa = False
            try:
                spa_link = self._page.locator(f'a[href*="/track/{track_id}"]').first
                if spa_link.is_visible(timeout=400):
                    spa_link.click(timeout=2000)
                    self._page.wait_for_url(f"**/track/{track_id}*", timeout=6000)
                    navigated_spa = True
            except Exception:
                navigated_spa = False

            if not navigated_spa:
                try:
                    self._page.goto(target_url, wait_until="domcontentloaded", timeout=25_000)
                except Exception as exc:
                    log.warning("Failed loading track page %s: %s", track_id, exc)
                    return False

            if not self._click_track_play():
                log.warning("Could not trigger play button on %s", target_url)
                return False

            self._ensure_unmuted()
            self._sync_rotated_sp_dc()
            if start_seconds > 3:
                time.sleep(0.8)
                self.seek_to(start_seconds)

            started = time.monotonic()
            track_duration = 0
            played_seconds = 0
            last_pos = -1
            stalled_ticks = 0

            while not stop_event.is_set():
                if skip_event and skip_event.is_set():
                    skip_event.clear()
                    return True
                if self._is_playing_ad():
                    if on_progress:
                        on_progress(played_seconds, track_duration or target_seconds, "Waiting for ad")
                    time.sleep(2)
                    continue

                if track_duration == 0:
                    dur = self._playback_duration()
                    if dur >= 30:
                        track_duration = min(dur, 600)

                has_backlog = bool(has_next_fn and has_next_fn())
                if has_backlog and instant_switch:
                    return True

                if full_track and not has_backlog and track_duration > target_seconds:
                    effective_target = max(target_seconds, track_duration - 2)
                else:
                    effective_target = target_seconds

                max_wait = max(effective_target + 90, 120)
                if (time.monotonic() - started) >= max_wait:
                    break

                pos = self._playback_seconds()
                if played_seconds >= target_seconds and 0 < pos < 5 and last_pos >= target_seconds:
                    return True

                if pos > last_pos and pos > 0:
                    played_seconds = max(played_seconds, pos)
                    stalled_ticks = 0
                elif pos == last_pos and pos > 0:
                    stalled_ticks += 1
                    if stalled_ticks in (3, 7) and not self._is_player_playing():
                        self._click_track_play()
                else:
                    stalled_ticks += 1
                    if stalled_ticks in (3, 7) and not self._is_player_playing():
                        self._click_track_play()

                last_pos = pos
                mode_label = "Streaming full track on Spotify Free" if (full_track and not has_backlog) else "Streaming on Spotify Free"
                if on_progress:
                    on_progress(played_seconds, effective_target, mode_label)

                if played_seconds >= effective_target:
                    return True

                if has_backlog and played_seconds >= target_seconds:
                    return True

                if stalled_ticks >= 16 and played_seconds == 0:
                    return False

                stop_event.wait(timeout=1.0)
                self.process_pending_browser_tasks()

            return played_seconds >= min(target_seconds, 30)

    def play_track_premium_api(self, track_uri: str) -> bool:
        token = self._access_token
        if not token:
            return False
        try:
            if not self._device_id:
                r = self._http.get(
                    "https://api.spotify.com/v1/me/player/devices",
                    headers={"Authorization": token},
                    timeout=8,
                )
                if r.status_code == 200:
                    devices = r.json().get("devices", [])
                    active = next((d for d in devices if d.get("is_active")), None)
                    chosen = active or (devices[0] if devices else None)
                    if chosen:
                        self._device_id = chosen["id"]
            params = {"device_id": self._device_id} if self._device_id else {}
            res = self._http.put(
                "https://api.spotify.com/v1/me/player/play",
                headers={"Authorization": token},
                params=params,
                json={"uris": [track_uri]},
                timeout=8,
            )
            return res.status_code in (200, 202, 204)
        except Exception as exc:
            log.warning("Premium play API failed: %s", exc)
            return False

    def pause(self) -> None:
        if not self._page:
            return
        with self._lock:
            try:
                btn = self._page.locator(
                    'button[data-testid="control-button-playpause"][aria-label="Pause"], '
                    'button[data-testid="control-button-pause"]'
                ).first
                if btn.is_visible(timeout=1500):
                    btn.click(timeout=2000)
            except Exception:
                pass

    def fetch_track_by_id(self, track_id: str) -> Optional[dict[str, str]]:
        token = self.get_search_token()
        if not token:
            return None
        try:
            r = self._http.get(
                f"https://api.spotify.com/v1/tracks/{track_id}",
                headers={"Authorization": token},
                timeout=10,
            )
            if r.status_code != 200:
                return None
            tr = r.json()
            artists = tr.get("artists") or []
            artist_name = ", ".join(a.get("name", "") for a in artists if a.get("name"))
            imgs = (tr.get("album") or {}).get("images") or []
            return {
                "spotify_id": tr.get("id") or track_id,
                "spotify_url": f"https://open.spotify.com/track/{tr.get('id') or track_id}",
                "track": tr.get("name") or "",
                "artist": artist_name,
                "album": (tr.get("album") or {}).get("name") or "",
                "isrc": ((tr.get("external_ids") or {}).get("isrc") or "").strip().upper(),
                "artwork": imgs[0]["url"] if imgs else "",
            }
        except Exception:
            return None

    def search_by_isrc(self, isrc: str) -> Optional[tuple[str, str]]:
        clean = (isrc or "").strip().upper()
        if not clean:
            return None
        items = self._api_get({"q": f"isrc:{clean}", "limit": 5}) or []
        exact = [i for i in items if matching.candidate_isrc(i) == clean] or items
        exact.sort(key=lambda i: ((i.get("album") or {}).get("album_type") == "compilation", -int(i.get("popularity") or 0)))
        if exact and exact[0].get("id"):
            return exact[0]["id"], exact[0].get("uri", f"spotify:track:{exact[0]['id']}")
        return None

    def _fetch_playlist_via_embed(self, playlist_id: str) -> Optional[dict[str, Any]]:
        import hashlib as _hl
        import json as _json

        try:
            r = self._http.get(
                f"https://open.spotify.com/embed/playlist/{playlist_id}",
                headers={"User-Agent": USER_AGENT},
                timeout=12,
            )
            if r.status_code != 200:
                return None
            m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', r.text, re.DOTALL)
            if not m:
                return None
            entity = (
                _json.loads(m.group(1))
                .get("props", {})
                .get("pageProps", {})
                .get("state", {})
                .get("data", {})
                .get("entity", {})
            )
            tlist = entity.get("trackList") or []
            if not tlist:
                return None
            tracks: list[dict[str, str]] = []
            for item in tlist:
                uri = item.get("uri") or ""
                tid = parse_track_id(uri) or ""
                title = (item.get("title") or "").strip()
                artist = (item.get("subtitle") or "").strip()
                if title and artist:
                    tracks.append(
                        {
                            "spotify_id": tid,
                            "isrc": "",
                            "track": title,
                            "artist": artist,
                            "album": "",
                            "artwork": "",
                            "apple_url": "https://music.apple.com/search?"
                            + urllib.parse.urlencode({"term": f"{artist} {title}"}),
                        }
                    )
            if not tracks:
                return None
            cover_sources = (entity.get("coverArt") or {}).get("sources") or []
            cover_url = cover_sources[0].get("url", "") if cover_sources else ""
            snap = _hl.md5("|".join(t["spotify_id"] or t["track"] for t in tracks).encode("utf-8")).hexdigest()
            return {
                "name": entity.get("name") or "Spotify Playlist",
                "description": entity.get("subtitle") or "",
                "cover_url": cover_url,
                "snapshot_id": snap,
                "tracks": tracks,
            }
        except Exception:
            return None

    def _scrape_collection_in_tab(
        self, target_url: str, default_name: str = "Spotify Playlist", max_passes: int = 120
    ) -> Optional[dict[str, Any]]:
        import hashlib as _hl

        if not self._ctx:
            return None
        tab = None
        try:
            tab = self._ctx.new_page()
            tab.goto(
                target_url,
                wait_until="domcontentloaded",
                timeout=30_000,
            )
            tab.locator('main [data-testid="tracklist-row"]').first.wait_for(
                state="visible", timeout=15_000
            )
            time.sleep(0.6)
            seen_map: dict[str, dict[str, str]] = {}
            meta = tab.evaluate(
                """(fallbackName) => {
                    const main = document.querySelector('main') || document;
                    const h1 = main.querySelector('h1');
                    const img = main.querySelector('img[data-testid="playlist-image"], img[src*="blend-playlist-covers"], img[src*="i.scdn.co"], img[src*="mosaic.scdn.co"]');
                    const ogImg = document.querySelector('meta[property="og:image"]');
                    const ogDesc = document.querySelector('meta[name="description"], meta[property="og:description"]');
                    let desc = '';
                    if (h1 && h1.parentElement) {
                        const sibs = Array.from(h1.parentElement.querySelectorAll('span, p, div'));
                        for (const el of sibs) {
                            const txt = (el.textContent || '').trim();
                            if (txt && txt !== (h1.textContent || '').trim() && txt.length > 12 && txt.length < 240 && !txt.includes('•')) {
                                desc = txt;
                                break;
                            }
                        }
                    }
                    if (!desc && ogDesc) desc = (ogDesc.getAttribute('content') || '').trim();
                    return {
                        name: h1 ? h1.textContent.trim() : fallbackName,
                        description: desc,
                        cover_url: (img ? (img.getAttribute('src') || '') : '') || (ogImg ? (ogImg.getAttribute('content') || '') : ''),
                    };
                }""",
                default_name,
            )
            stale_passes = 0
            tab.mouse.move(640, 460)
            for _ in range(max_passes):
                batch = tab.evaluate(
                    """() => {
                        const out = [];
                        const rows = (document.querySelector('main') || document).querySelectorAll('[data-testid="tracklist-row"]');
                        for (const row of rows) {
                            const link = row.querySelector('a[href*="/track/"]');
                            if (!link) continue;
                            const m = (link.getAttribute('href') || '').match(/\\/track\\/([A-Za-z0-9]{22})/);
                            if (!m) continue;
                            let artists = Array.from(row.querySelectorAll('a[href*="/artist/"]'))
                                .map(a => (a.textContent || '').trim())
                                .filter(Boolean);
                            if (!artists.length) {
                                const sub = link.parentElement ? link.parentElement.querySelector('span:last-child') : null;
                                if (sub && sub.textContent) artists = [sub.textContent.trim()];
                            }
                            const img = row.querySelector('img');
                            out.push({
                                spotify_id: m[1],
                                track: (link.textContent || '').trim(),
                                artist: artists.join(', '),
                                artwork: img ? (img.getAttribute('src') || '') : '',
                            });
                        }
                        if (rows.length) {
                            const stepIdx = Math.min(rows.length - 1, Math.max(0, Math.floor(rows.length * 0.65)));
                            rows[stepIdx].scrollIntoView({ block: 'start' });
                        }
                        return out;
                    }"""
                )
                prev_count = len(seen_map)
                for row in batch or []:
                    if row.get("spotify_id") and row.get("track") and row.get("artist"):
                        seen_map.setdefault(
                            row["spotify_id"],
                            {
                                "spotify_id": row["spotify_id"],
                                "isrc": "",
                                "track": row["track"],
                                "artist": row["artist"],
                                "album": "",
                                "artwork": row.get("artwork") or "",
                                "apple_url": "https://music.apple.com/search?"
                                + urllib.parse.urlencode({"term": f"{row['artist']} {row['track']}"}),
                            },
                        )
                tab.mouse.wheel(0, 460)
                time.sleep(0.32)
                if len(seen_map) == prev_count:
                    stale_passes += 1
                    if stale_passes >= 5:
                        break
                else:
                    stale_passes = 0
            tracks = list(seen_map.values())
            if not tracks:
                return None
            snap = _hl.md5("|".join(t["spotify_id"] for t in tracks).encode("utf-8")).hexdigest()
            log.info("Fetched %s via Spotify Web UI (%d tracks).", target_url, len(tracks))
            return {
                "name": (meta or {}).get("name") or default_name,
                "description": (meta or {}).get("description") or "",
                "cover_url": (meta or {}).get("cover_url") or "",
                "snapshot_id": snap,
                "tracks": tracks,
            }
        except Exception as exc:
            log.warning("Browser collection scrape failed for %s: %s", target_url, exc)
            return None
        finally:
            if tab is not None:
                try:
                    tab.close()
                except Exception:
                    pass

    def _fetch_playlist_via_browser(self, playlist_id: str) -> Optional[dict[str, Any]]:
        try:
            return self._run_on_browser_thread(
                lambda: self._scrape_collection_in_tab(f"{self.BASE_URL}/playlist/{playlist_id}", "Spotify Playlist"),
                timeout=90.0,
            )
        except Exception as exc:
            log.warning("Browser playlist scrape failed for %s: %s", playlist_id, exc)
            return None

    def fetch_collection(self, collection_key: str) -> dict[str, Any]:
        parsed = parse_spotify_collection(collection_key)
        if not parsed:
            raise RuntimeError("Enter a valid Spotify playlist, Blend, album, artist URL, or 'liked'.")
        kind, _, canonical_url = parsed
        if kind == "playlist":
            pid = parse_playlist_id(canonical_url) or collection_key
            return self.fetch_playlist(pid)
        default_name = "Spotify Liked Songs" if kind == "liked" else f"Spotify {kind.title()}"
        if kind in ("album", "artist"):
            embed_url = canonical_url.replace("open.spotify.com/", "open.spotify.com/embed/")
            try:
                import hashlib as _hl
                import json as _json

                r = self._http.get(embed_url, headers={"User-Agent": USER_AGENT}, timeout=12)
                if r.status_code == 200:
                    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', r.text, re.DOTALL)
                    if m:
                        entity = (
                            _json.loads(m.group(1))
                            .get("props", {})
                            .get("pageProps", {})
                            .get("state", {})
                            .get("data", {})
                            .get("entity", {})
                        )
                        tlist = entity.get("trackList") or []
                        tracks: list[dict[str, str]] = []
                        for item in tlist:
                            tid = parse_track_id(item.get("uri") or "") or ""
                            title = (item.get("title") or "").strip()
                            artist = (item.get("subtitle") or entity.get("name") or "").strip()
                            if title and artist:
                                tracks.append(
                                    {
                                        "spotify_id": tid,
                                        "isrc": "",
                                        "track": title,
                                        "artist": artist,
                                        "album": entity.get("name") or "" if kind == "album" else "",
                                        "artwork": "",
                                        "apple_url": "https://music.apple.com/search?"
                                        + urllib.parse.urlencode({"term": f"{artist} {title}"}),
                                    }
                                )
                        if tracks:
                            cover_sources = (entity.get("coverArt") or {}).get("sources") or []
                            cover_url = cover_sources[0].get("url", "") if cover_sources else ""
                            snap = _hl.md5("|".join(t["spotify_id"] or t["track"] for t in tracks).encode("utf-8")).hexdigest()
                            return {
                                "name": entity.get("name") or default_name,
                                "description": entity.get("subtitle") or "",
                                "cover_url": cover_url,
                                "snapshot_id": snap,
                                "tracks": tracks,
                            }
            except Exception:
                pass
        scraped = self._run_on_browser_thread(
            lambda: self._scrape_collection_in_tab(canonical_url, default_name),
            timeout=90.0,
        )
        if scraped:
            return scraped
        raise RuntimeError(f"Could not load Spotify {kind}. Make sure Spotify is connected in Nowheard and try again.")

    def fetch_playlist_snapshot(self, playlist_id: str) -> dict[str, str]:
        token = self.get_search_token()
        if token and time.monotonic() >= self._api_search_blocked_until:
            try:
                r = self._http.get(
                    f"https://api.spotify.com/v1/playlists/{playlist_id}",
                    headers=self._api_headers(token),
                    params={"fields": "name,description,snapshot_id,images"},
                    timeout=12,
                )
                if r.status_code == 429:
                    self._api_search_blocked_until = time.monotonic() + 900
                elif r.status_code == 200:
                    data = r.json()
                    images = data.get("images") or []
                    return {
                        "name": data.get("name") or "Spotify Playlist",
                        "description": data.get("description") or "",
                        "snapshot_id": data.get("snapshot_id") or "",
                        "cover_url": images[0]["url"] if images else "",
                    }
            except Exception:
                pass
        fallback = self._fetch_playlist_via_embed(playlist_id) or self._fetch_playlist_via_browser(playlist_id)
        if fallback:
            return {
                "name": fallback["name"],
                "description": fallback["description"],
                "snapshot_id": fallback["snapshot_id"],
                "cover_url": fallback["cover_url"],
            }
        raise RuntimeError("Could not read Spotify playlist. Make sure Spotify is connected in Nowheard.")

    def fetch_playlist(self, playlist_id: str) -> dict[str, Any]:
        token = self.get_search_token()
        if token and time.monotonic() >= self._api_search_blocked_until:
            try:
                r = self._http.get(
                    f"https://api.spotify.com/v1/playlists/{playlist_id}",
                    headers=self._api_headers(token),
                    params={
                        "fields": (
                            "name,description,snapshot_id,images,"
                            "tracks.next,tracks.items(track(id,name,external_ids,artists(name),album(name,images)))"
                        )
                    },
                    timeout=15,
                )
                if r.status_code == 429:
                    self._api_search_blocked_until = time.monotonic() + 900
                elif r.status_code == 200:
                    data = r.json()
                    images = data.get("images") or []
                    cover_url = images[0]["url"] if images else ""
                    tracks: list[dict[str, str]] = []

                    def collect(rows: list[dict[str, Any]]) -> None:
                        for row in rows:
                            tr = row.get("track") or {}
                            name = tr.get("name")
                            artists = tr.get("artists") or []
                            if not name or not artists:
                                continue
                            artist_name = ", ".join(a.get("name", "") for a in artists if a.get("name"))
                            album_imgs = (tr.get("album") or {}).get("images") or []
                            art = album_imgs[-1]["url"] if album_imgs else ""
                            isrc = ((tr.get("external_ids") or {}).get("isrc") or "").strip().upper()
                            tracks.append(
                                {
                                    "spotify_id": tr.get("id") or "",
                                    "isrc": isrc,
                                    "track": name,
                                    "artist": artist_name,
                                    "album": (tr.get("album") or {}).get("name", ""),
                                    "artwork": art,
                                    "apple_url": "https://music.apple.com/search?"
                                    + urllib.parse.urlencode({"term": f"{artist_name} {name}"}),
                                }
                            )

                    tracks_obj = data.get("tracks") or {}
                    collect(tracks_obj.get("items", []))
                    next_url = tracks_obj.get("next")
                    pages = 1
                    while next_url and pages < 20:
                        pr = self._http.get(next_url, headers=self._api_headers(token), timeout=15)
                        if pr.status_code != 200:
                            break
                        pdata = pr.json()
                        collect(pdata.get("items", []))
                        next_url = pdata.get("next")
                        pages += 1

                    return {
                        "name": data.get("name", "Spotify Playlist"),
                        "description": data.get("description") or "",
                        "cover_url": cover_url,
                        "snapshot_id": data.get("snapshot_id") or "",
                        "tracks": tracks,
                    }
            except Exception as exc:
                log.warning("Spotify playlist API error for %s: %s", playlist_id, exc)

        fallback = self._fetch_playlist_via_embed(playlist_id) or self._fetch_playlist_via_browser(playlist_id)
        if fallback:
            return fallback
        raise RuntimeError("Could not load Spotify playlist. Make sure Spotify is connected in Nowheard and try again.")

    def fetch_liked_tracks(self, max_pages: int = 10) -> list[dict[str, str]]:
        token = self._access_token
        if not token:
            raise RuntimeError("Spotify web session is not ready yet.")
        out: list[dict[str, str]] = []
        offset = 0
        for _ in range(max_pages):
            r = self._http.get(
                "https://api.spotify.com/v1/me/tracks",
                headers={"Authorization": token},
                params={"limit": 50, "offset": offset},
                timeout=15,
            )
            if r.status_code == 401:
                raise RuntimeError("Spotify session token expired.")
            if r.status_code != 200:
                break
            body = r.json()
            items = body.get("items", [])
            for row in items:
                tr = row.get("track") or {}
                name = (tr.get("name") or "").strip()
                artists = tr.get("artists") or []
                if not name or not artists:
                    continue
                artist_name = ", ".join(a.get("name", "") for a in artists if a.get("name"))
                imgs = (tr.get("album") or {}).get("images") or []
                art = imgs[0]["url"] if imgs else ""
                isrc = ((tr.get("external_ids") or {}).get("isrc") or "").strip().upper()
                out.append(
                    {
                        "spotify_id": tr.get("id") or "",
                        "track": name,
                        "artist": artist_name,
                        "album": (tr.get("album") or {}).get("name", ""),
                        "artwork": art,
                        "isrc": isrc,
                    }
                )
            if not body.get("next") or not items:
                break
            offset += len(items)
        if not out:
            scraped = self._run_on_browser_thread(
                lambda: self._scrape_collection_in_tab(f"{self.BASE_URL}/collection/tracks", "Liked Songs"),
                timeout=90.0,
            )
            if scraped:
                return scraped.get("tracks") or []
        return out

    def save_tracks_to_library(self, track_ids: list[str]) -> int:
        token = self._access_token
        if not token:
            raise RuntimeError("Spotify web session is not ready yet.")
        clean = [tid for tid in dict.fromkeys(track_ids) if tid]
        saved = 0
        for start in range(0, len(clean), 50):
            chunk = clean[start : start + 50]
            r = self._http.put(
                "https://api.spotify.com/v1/me/tracks",
                headers={"Authorization": token},
                json={"ids": chunk},
                timeout=15,
            )
            if r.status_code == 401:
                raise RuntimeError("Spotify session token expired.")
            r.raise_for_status()
            saved += len(chunk)
        return saved

    def test_session(self, sp_dc: str) -> dict[str, Any]:
        if not sp_dc:
            return {"ok": False, "error": "sp_dc cookie is required."}
        token = self.get_search_token()
        if token and self._access_token:
            try:
                r = self._http.get(
                    "https://api.spotify.com/v1/me",
                    headers={"Authorization": self._access_token},
                    timeout=8,
                )
                if r.status_code == 200:
                    me = r.json()
                    return {
                        "ok": True,
                        "account": me.get("display_name") or me.get("id") or "Spotify user",
                        "product": me.get("product", "free"),
                    }
            except Exception:
                pass
        return {
            "ok": True,
            "account": "Saved (will verify on next worker cycle)",
            "product": "free",
        }
