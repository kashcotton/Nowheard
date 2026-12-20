from __future__ import annotations

import json
import os
import random
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
DEMO = WEB / "demo"
HOST = "https://your-nowheard.example"
CSRF = "demo-csrf-token"

PAGES = {
    "index": "/",
    "scrobbles": "/scrobbles",
    "move": "/move",
    "replay": "/replay",
    "insights": "/insights",
    "library": "/library",
    "charts": "/charts",
    "music/artist": "/music/artist",
    "music/album": "/music/album",
    "music/song": "/music/song",
    "blends": "/blends",
    "transfer": "/transfer",
    "pipeline": "/pipeline",
    "setup": "/setup",
    "settings": "/settings",
    "logs": "/logs",
    "account": "/account",
}

ROUTES = ["/scrobbles", "/move", "/replay", "/insights", "/library", "/charts", "/blends", "/transfer", "/pipeline", "/setup", "/settings", "/logs", "/account", "/logout"]

SONGS = [
    ("Nights", "Frank Ocean", "Blonde", 307, 9),
    ("Ivy", "Frank Ocean", "Blonde", 249, 7),
    ("Pink + White", "Frank Ocean", "Blonde", 184, 5),
    ("Redbone", "Childish Gambino", "Awaken, My Love!", 326, 6),
    ("Snooze", "SZA", "SOS", 201, 6),
    ("Kill Bill", "SZA", "SOS", 153, 4),
    ("The Less I Know The Better", "Tame Impala", "Currents", 216, 5),
    ("Let It Happen", "Tame Impala", "Currents", 467, 3),
    ("Weird Fishes / Arpeggi", "Radiohead", "In Rainbows", 318, 4),
    ("Instant Crush", "Daft Punk", "Random Access Memories", 337, 3),
    ("See You Again", "Tyler, The Creator", "Flower Boy", 180, 2),
    ("Chasing Cars", "Snow Patrol", "Eyes Open", 267, 2),
]
SOURCES = ["apple_music", "apple_music", "plex", "endpoint:navidrome", "jellyfin", "webscrobbler:youtube"]


def seed(storage, sources) -> None:
    rng = random.Random(7)
    art = {}
    for track, artist, *_ in SONGS:
        meta = sources.lookup_itunes_track(artist, track) or {}
        art[(artist, track)] = meta.get("artwork", "")
    now = int(time.time())
    rows = []
    for _ in range(1200):
        t = rng.choices(SONGS, weights=[s[4] for s in SONGS])[0]
        rows.append(
            {
                "track": t[0], "artist": t[1], "album": t[2], "artwork": art[(t[1], t[0])],
                "played_at": now - rng.randint(900, 420 * 86400), "duration": t[3],
                "norm_key": sources.normalize_scrobble_key(t[1], t[0]), "source": rng.choice(SOURCES),
            }
        )
    storage.import_plays(rows)
    for j, t in enumerate(SONGS[:8]):
        pid = storage.record_play(
            SOURCES[j % len(SOURCES)], t[0], t[1], t[2], art[(t[1], t[0])],
            sources.normalize_scrobble_key(t[1], t[0]), now - 420 - j * 290, t[3],
        )
        storage.set_play_clients(pid, {"lastfm": "scrobbled", "listenbrainz": ["scrobbled", "scrobbled", "queued"][j % 3]})
    storage.set_config("setup_completed", "1")
    storage.set_config("lastfm_username", "demo")
    storage.set_config("lastfm_session_key", "demo")
    storage.set_config("lastfm_api_key", "demo")
    storage.set_config("lastfm_api_secret", "demo")
    storage.set_config("client_lastfm_enabled", "1")
    storage.set_config("listenbrainz_token", "demo")
    storage.set_config("client_listenbrainz_enabled", "1")
    storage.set_config("apple_user_token", "demo")
    storage.set_config("discord_rpc_enabled", "1")


def rewrite(html: str, token: str) -> str:
    html = html.replace(token, CSRF)
    html = html.replace("http://localhost", HOST)
    html = re.sub(r'<link rel="manifest"[^>]*>\s*', "", html)
    html = html.replace('href="/static/', 'href="/').replace('src="/static/', 'src="/').replace("'/static/", "'/")
    html = html.replace('<script src="/app.js"></script>', '<script src="/app.js"></script>\n  <script src="/demo/mock-api.js"></script>', 1)
    html = html.replace('href="/"', 'href="/demo/"')
    for r in ROUTES:
        html = re.sub(r'(href|action)="' + re.escape(r) + r'(["?#])', r'\1="/demo' + r + r'\2', html)
    html = html.replace('action="/login"', 'action="/demo/login"')
    return html


def main() -> None:
    work = Path(tempfile.mkdtemp(prefix="nowheard-demo-"))
    os.chdir(work)
    os.environ["NOWHEARD_START_WORKERS"] = "0"
    os.environ.pop("AIRSCROBBLE_START_WORKERS", None)
    os.environ["DASHBOARD_PASS"] = ""
    sys.path.insert(0, str(ROOT / "server"))
    import dotenv

    dotenv.load_dotenv = lambda *a, **k: False
    import app as server
    import sources
    import storage

    storage.db_init()
    seed(storage, sources)
    user = storage.create_user("demo", "nowheard-demo", role="admin")
    client = server.app.test_client()

    login = client.get("/login").get_data(as_text=True)
    with client.session_transaction() as s:
        s["authed"] = True
        s["user_id"] = user["id"]
        s["session_version"] = user.get("session_version", 1)
        s["csrf_token"] = CSRF

    DEMO.mkdir(parents=True, exist_ok=True)
    (DEMO / "login.html").write_text(rewrite(login, CSRF))
    for name, path in PAGES.items():
        res = client.get(path)
        if res.status_code != 200:
            raise SystemExit(f"{path} returned {res.status_code}")
        (DEMO / f"{name}.html").parent.mkdir(parents=True, exist_ok=True)
        (DEMO / f"{name}.html").write_text(rewrite(res.get_data(as_text=True), CSRF))

    with storage.connect_db() as conn:
        names = sorted({r[0] for r in conn.execute("SELECT DISTINCT artist FROM plays").fetchall() if r[0]})
    for name in names:
        server._artist_image(name)

    snap = {"generated_at": int(time.time())}
    for key, url in {
        "summary": "/api/summary",
        "scrobbles": "/api/scrobbles?limit=300",
        "setup": "/api/setup/state",
        "replay_30d": "/api/replay?period=30d",
        "replay_7d": "/api/replay?period=7d",
        "replay_all": "/api/replay?period=all",
    }.items():
        snap[key] = client.get(url).get_json()
    for y in snap["replay_all"].get("periods", {}).get("years", []):
        snap[f"replay_{y}"] = client.get(f"/api/replay?period={y}").get_json()
    for m in snap["replay_all"].get("periods", {}).get("months", [])[:12]:
        m = m.get("month") if isinstance(m, dict) else m
        snap[f"replay_{m}"] = client.get(f"/api/replay?period={m}").get_json()
    snap["charts"] = {k: {r: client.get(f"/api/charts/{k}?range={r}&limit=200").get_json() for r in ("7d", "30d", "365d", "all")} for k in ("artist", "album", "song")}
    snap["music"] = {}
    for kind, field in (("artist", ""), ("album", "album"), ("song", "track")):
        for row in snap["charts"][kind]["all"]["items"]:
            name = row[field] if field else ""
            got = client.get(f"/api/music/{kind}", query_string={"artist": row["artist"], "name": name}).get_json()
            snap["music"][f"{kind}::{row['artist']}::{name}"] = got["item"]
    previews: dict[str, str] = {}
    images: dict[str, str] = {}
    for key, val in snap.items():
        if not key.startswith("replay_") or not isinstance(val, dict):
            continue
        for a in val.get("top_artists") or []:
            if a.get("image"):
                images[a["artist"].lower()] = a["image"]
        wanted = list((val.get("top_tracks") or [])[:6])
        if val.get("top_artists") and val["top_artists"][0].get("track"):
            wanted.append(val["top_artists"][0])
        for item in wanted:
            pk = f'{item["artist"]}::{item["track"]}'
            if pk not in previews:
                previews[pk] = (sources.lookup_itunes_track(item["artist"], item["track"]) or {}).get("preview") or ""
            item["preview"] = previews[pk]
    snap["artist_images"] = images
    text = json.dumps(snap, separators=(",", ":")).replace("http://localhost", HOST)
    (DEMO / "data.json").write_text(text)

    shutil.copy(ROOT / "server" / "static" / "app.js", WEB / "app.js")
    shutil.copy(ROOT / "server" / "static" / "replay-video.js", WEB / "replay-video.js")
    shutil.copytree(ROOT / "server" / "static" / "encoder", WEB / "encoder", dirs_exist_ok=True)
    shutil.copy(ROOT / "server" / "static" / "app.css", WEB / "app.css")
    shutil.copy(ROOT / "server" / "static" / "logo.svg", WEB / "logo.svg")
    shutil.rmtree(work, ignore_errors=True)
    print(f"demo built: {len(PAGES) + 1} pages, data.json {len(text) // 1024} KB")


if __name__ == "__main__":
    main()
