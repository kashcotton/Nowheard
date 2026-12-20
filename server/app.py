from __future__ import annotations

import base64
import collections
import csv
import hmac
import html
import io
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import sys
import threading
import time
import urllib.parse
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from typing import Optional

import requests
from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.middleware.proxy_fix import ProxyFix

import accounts
import admin
import discord_rpc
import backups
import hosted
import importer
import lastfmapi
import mailer
import netguard
import people
import services
import transfer
import transferfiles
import watch
import pipeline
import security
import sources
import spotify_worker
import spotlisten
import storage
import ytlisten

load_dotenv()

DASHBOARD_USER = os.getenv("DASHBOARD_USERNAME") or "admin"
DASHBOARD_PASS = os.getenv("DASHBOARD_PASSWORD", "")
APP_NAME = "Nowheard"
_PLACEHOLDER_SECRETS = {"", "change-me-to-something-random", "replace-with-a-long-random-string"}


def _load_secret_key() -> str:
    env_val = os.getenv("FLASK_SECRET_KEY", "").strip()
    if env_val not in _PLACEHOLDER_SECRETS:
        return env_val
    path = storage.DB_PATH.parent / ".flask_secret"
    try:
        if path.exists():
            existing = path.read_text().strip()
            if len(existing) >= 32:
                return existing
        path.parent.mkdir(parents=True, exist_ok=True)
        val = secrets.token_hex(32)
        path.write_text(val)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return val
    except OSError:
        return secrets.token_hex(32)


FLASK_SECRET = _load_secret_key()

_log_buffer: collections.deque = collections.deque(maxlen=600)


class MemoryLogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        _log_buffer.append(
            {
                "time": time.strftime("%H:%M:%S", time.localtime(record.created)),
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
                "space": people.whoever(),
            }
        )


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-5s  %(message)s",
    datefmt="%H:%M:%S",
)
logging.getLogger().addHandler(MemoryLogHandler())
logging.getLogger().addHandler(watch.ProblemHandler())
log = logging.getLogger("nowheard")

app = Flask(__name__)
_proxies = max(1, int(os.getenv("NOWHEARD_PROXIES", "1") or 1))
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=_proxies, x_proto=1, x_host=1, x_prefix=0 if hosted.on() else 1)
app.secret_key = FLASK_SECRET
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = hosted.on() and hosted.address().startswith("https://")
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)
app.config["MAX_CONTENT_LENGTH"] = 1024**3

netguard.install()
_setup_code_lock = threading.Lock()
_login_limiter = security.LoginRateLimiter(max_attempts=5, window_seconds=900)

_restart_event = people.each(threading.Event)
_skip_event = people.each(threading.Event)
_poll_wakeup = threading.Event()
_queue_wakeup = threading.Event()
_state_cond = threading.Condition()
_state_version = people.each(lambda: [0])
_workers_started = False
_workers_lock = threading.Lock()
_apple_client = people.each(sources.AppleMusicClient)
_lastfm_client = people.each(sources.LastFmClient)
_listenbrainz_client = people.each(sources.ListenBrainzClient)
_soundcloud_client = sources.SoundCloudClient()
_ytmusic_client = sources.YouTubeMusicClient()
_plex_client = sources.PlexSourceClient()
_jellyfin_client = sources.JellyfinSourceClient()
_subsonic_client = sources.SubsonicSourceClient()
_maloja_client = sources.MalojaClient()
_discord_ipc = discord_rpc.DiscordIPCClient()


def _new_player() -> spotify_worker.SpotifyPlayer:
    player = spotify_worker.SpotifyPlayer(people.current())
    player.wake = _queue_wakeup.set
    return player


_spotify_player = people.each(_new_player)
transfer.setup(lambda: services.build(_spotify_player._get_current_object(), _apple_client._get_current_object()))
_ytmusic_listener = people.each(lambda: ytlisten.Listener(None if hosted.on() else transfer.service("ytmusic")))
_spotify_listener = people.each(spotlisten.Listener)
_play_tracker = people.each(pipeline.PlayTracker)


def _current_listening() -> Optional[dict]:
    pipeline.sync_tracker_listening(_play_tracker)
    cur = pipeline.get_listening()
    st = storage.db_get_status()
    if cur is None and st.get("state") == "syncing" and st.get("track"):
        cur = {
            "track": st.get("track"),
            "artist": st.get("artist"),
            "album": st.get("album") or "",
            "artwork": st.get("artwork") or "",
            "duration": 0,
            "started_at": time.time() - int(st.get("elapsed") or 0),
            "source": st.get("source") or "spotify",
            "playing": True,
            "elapsed": int(st.get("elapsed") or 0),
        }
    if cur is not None and st.get("spotify_uri") and (st.get("track") or "").lower() == (cur.get("track") or "").lower():
        cur["spotify_uri"] = st.get("spotify_uri")
    if cur is not None:
        cur["loved"] = bool(storage.loved_among([sources.normalize_scrobble_key(cur.get("artist") or "", cur.get("track") or "")]))
    return cur


_discord_state: dict = people.each(lambda: {"ok": False, "error": "", "user": "", "activity": None})


def _sync_local_discord_rpc() -> None:
    try:
        cfg = storage.get_all_config()
        cid = discord_rpc.effective_client_id(cfg)
        if cfg.get("discord_rpc_enabled") == "1" and cid:
            act = discord_rpc.build_activity_payload(_current_listening(), cfg)
            ok = _discord_ipc.set_activity(cid, act)
            _discord_state.update(ok=ok, error=_discord_ipc.last_error, user=_discord_ipc.user, activity=act)
        else:
            _discord_ipc.close()
            _discord_state.update(ok=False, error="", activity=None)
    except Exception as exc:
        _discord_state.update(ok=False, error=str(exc))


_discord_wakeup = threading.Event()
_discord_thread: Optional[threading.Thread] = None
_discord_lock = threading.Lock()


def _discord_worker() -> None:
    while True:
        _discord_wakeup.wait(timeout=15)
        _discord_wakeup.clear()
        _sync_local_discord_rpc()
        time.sleep(1.0)


def _kick_discord() -> None:
    global _discord_thread
    if not people.is_main() or hosted.on():
        return
    if _discord_thread is None:
        if storage.get_config("discord_rpc_enabled") != "1":
            return
        with _discord_lock:
            if _discord_thread is None:
                _discord_thread = people.thread(_discord_worker, "discord-rpc")
                _discord_thread.start()
    _discord_wakeup.set()


def notify_state_change() -> None:
    with _state_cond:
        _state_version[0] += 1
        _state_cond.notify_all()
    _kick_discord()


def _release_memory() -> None:
    import gc

    gc.collect()
    if sys.platform.startswith("linux"):
        try:
            import ctypes

            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass


def _pre_resolve_async(track: str, artist: str, isrc: str = "", duration: int = 0, album: str = "") -> None:
    if hosted.on():
        return

    def _run() -> None:
        try:
            _spotify_player.pre_resolve_track(track, artist, isrc=isrc, duration=duration, album=album)
        except Exception:
            pass

    people.thread(_run, "preresolve").start()


def signal_restart() -> None:
    _restart_event.set()
    _poll_wakeup.set()
    _queue_wakeup.set()
    notify_state_change()


def _ensure_csrf_token() -> str:
    tok = session.get("csrf_token")
    if not tok:
        tok = secrets.token_hex(24)
        session["csrf_token"] = tok
    return tok


@app.context_processor
def inject_security_context():
    return {
        "csrf_token": _ensure_csrf_token(),
        "current_user": getattr(g, "user", None),
        "app_name": APP_NAME,
        "hosted": hosted.on(),
        "terms_link": hosted.link("TERMS"),
        "privacy_link": hosted.link("PRIVACY"),
    }


_TOKEN_INGEST_PATHS = frozenset({"/api/extension/ytmusic", "/api/extension/web", "/api/extension/leave", "/1/submit-listens", "/apis/listenbrainz/1/submit-listens", *lastfmapi.PATHS})


def _too_busy():
    return _error_page(429, "Slow Down", "That's a lot of requests. Wait a minute and try again.")


@app.before_request
def keep_to_limits():
    if not hosted.on():
        return None
    g.user = None
    if request.path.startswith("/static/") or request.path == "/health":
        return None
    home = urllib.parse.urlsplit(hosted.address())
    if home.netloc and request.host != home.netloc:
        return _error_page(421, "Wrong Address", f"Open {home.netloc} instead.")
    request.max_content_length = hosted.upload_bytes() if request.path in hosted.UPLOAD_PATHS else hosted.JSON_BYTES
    if not hosted.anything.take(request.remote_addr or "unknown"):
        return _too_busy()
    if hosted.closed(request.path):
        return _error_page(404, "Not Available Here", "This part of Nowheard only works when you host it yourself.")
    return None


def _over_limits():
    if not hosted.on() or request.method == "GET" or people.whoever() == people.NOBODY:
        return None
    path = request.path
    if re.match(r"/api/(test-|pipeline/test/|discord/test)", path) and not hosted.checks.take(people.current()):
        return _too_busy()
    if people.is_main() or request.method == "DELETE" or path.startswith(("/api/account/", "/confirm/", "/login", "/join/", "/forgot")):
        return None
    if path in hosted.UPLOAD_PATHS:
        if not hosted.uploads.take(people.current()):
            return _too_busy()
        if storage.files_size() > hosted.upload_bytes():
            return _error_page(413, "No Room Left", "Finish or remove your other import first.")
    if storage.person_size() > hosted.person_bytes():
        return _error_page(413, "No Room Left", "Your account has reached its storage limit. Download your data, then remove what you don't need.")
    return None


@app.before_request
def load_user_and_check_csrf():
    g.user = None
    uid = session.get("user_id")
    if uid is not None:
        user = storage.get_user_by_id(int(uid))
        if user and user["session_version"] == session.get("session_version") and not user["suspended"]:
            g.user = user
        else:
            session.clear()
    elif session.get("authed"):
        g.user = {"id": 0, "username": DASHBOARD_USER, "role": "admin", "session_version": 1, "space": people.MAIN}

    g.came_from = people.switch((g.user.get("space") or people.MAIN) if g.user else people.NOBODY)

    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        if request.path.startswith("/api/webhook/") or request.path in _TOKEN_INGEST_PATHS or (
            request.path in ("/api/scrobble", "/api/convert") and request.headers.get("Authorization", "").startswith("Bearer ")
        ):
            return None
        if request.path in ("/login", "/signup", "/forgot") or request.path.startswith(("/join/", "/confirm/")):
            return None
        if g.user is not None:
            expected = session.get("csrf_token", "")
            provided = request.headers.get("X-CSRF-Token", "") or request.form.get("csrf_token", "")
            if not expected or not provided or not hmac.compare_digest(provided, expected):
                return jsonify({"error": "invalid csrf token"}), 403
    return _over_limits()


@app.teardown_request
def _put_person_back(_exc):
    if "came_from" in g:
        people.switch(g.pop("came_from"))


@app.after_request
def apply_security_headers(resp: Response) -> Response:
    if resp.is_streamed and not resp.direct_passthrough and people.whoever() != people.NOBODY:
        resp.response = people.stream(resp.response)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Content-Security-Policy"] = "frame-ancestors 'none'; base-uri 'self'; object-src 'none'"
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.is_secure or request.headers.get("X-Forwarded-Proto") == "https":
        resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return resp


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if g.user is None:
            if request.path.startswith("/api/"):
                return jsonify({"error": "unauthorized"}), 401
            return redirect(url_for("login"))
        return fn(*args, **kwargs)

    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if g.user is None:
            if request.path.startswith("/api/"):
                return jsonify({"error": "unauthorized"}), 401
            return redirect(url_for("login"))
        if g.user.get("role") != "admin":
            if request.path.startswith("/api/"):
                return jsonify({"error": "admin access required"}), 403
            return redirect(url_for("index"))
        return fn(*args, **kwargs)

    return wrapper


def _start_session(user: dict) -> None:
    session.clear()
    session["authed"] = True
    session["user_id"] = user["id"]
    session["session_version"] = user["session_version"]
    session["csrf_token"] = secrets.token_hex(24)
    session.permanent = True


_CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _setup_code_path() -> Path:
    return storage.DB_PATH.parent / ".setup-code"


def _setup_code() -> str:
    path = _setup_code_path()
    with _setup_code_lock:
        try:
            saved = path.read_text().strip()
        except OSError:
            saved = ""
        if saved:
            return saved
        letters = "".join(secrets.choice(_CODE_LETTERS) for _ in range(8))
        code = f"{letters[:4]}-{letters[4:]}"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(code)
    return code


def _setup_code_matches(given: str) -> bool:
    clean = re.sub(r"[^A-Z0-9]", "", given.upper())
    return hmac.compare_digest(clean, _setup_code().replace("-", ""))


def _needs_first_account() -> bool:
    if DASHBOARD_PASS:
        storage.ensure_default_admin(DASHBOARD_USER, DASHBOARD_PASS)
        return False
    return storage.user_count() == 0


def _error_page(status: int, heading: str, message: str):
    if request.path.startswith(("/api/", "/1/", "/apis/")):
        return jsonify({"ok": False, "error": message}), status
    g.setdefault("user", None)
    return render_template("error.html", heading=heading, message=message), status


@app.errorhandler(404)
def page_not_found(_exc):
    return _error_page(404, "Page Not Found", "That page doesn't exist, or it moved.")


@app.errorhandler(405)
def method_not_allowed(_exc):
    return _error_page(405, "That Didn't Work", "That page can't be opened this way.")


@app.errorhandler(413)
def upload_too_large(_exc):
    return _error_page(413, "File Too Large", "That file is too large to upload.")


@app.errorhandler(sqlite3.OperationalError)
def database_trouble(exc):
    if "full" not in str(exc):
        log.error("Database problem on %s: %s", request.path, exc)
        return server_error(exc)
    return _error_page(413, "No Room Left", "Your account has reached its storage limit. Download your data, then remove what you don't need.")


@app.errorhandler(500)
def server_error(_exc):
    return _error_page(500, "Something Went Wrong", "Nowheard hit a problem. Your history is safe. Try again, and check Logs if it keeps happening.")


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(url_for("index"))
    first_run = _needs_first_account()
    error = None
    client_ip = request.remote_addr or "unknown"
    if request.method == "POST":
        blocked, retry_after = _login_limiter.is_blocked(client_ip)
        if blocked:
            error = f"Too many failed attempts. Try again in {max(1, retry_after // 60)} minute(s)."
            return render_template("login.html", error=error, first_run=first_run, setup_code=""), 429
        u = request.form.get("username", "")
        p = request.form.get("password", "")
        if first_run:
            confirm = request.form.get("confirm", "")
            setup_code = request.form.get("setup_code", "").strip()
            if not _setup_code_matches(setup_code):
                _login_limiter.record_failure(client_ip)
                error = "That setup code isn't right. Check the installer, or run: docker logs nowheard"
                setup_code = ""
            elif len(u.strip()) < 2:
                error = "Choose a username with at least 2 characters."
            elif len(p) < 8:
                error = "Use a password with at least 8 characters."
            elif p != confirm:
                error = "Passwords don't match."
            else:
                try:
                    storage.create_user(u.strip(), p, role="admin")
                except Exception as exc:
                    error = str(exc)
                else:
                    _setup_code_path().unlink(missing_ok=True)
                    _login_limiter.clear(client_ip)
                    user = storage.authenticate_user(u, p)
                    if user:
                        _start_session(user)
                        return redirect(url_for("setup_page"))
            return render_template("login.html", error=error, first_run=True, setup_code=setup_code, username=u.strip()), 400
        if hosted.on() and not hosted.sign_ins.take(f"name:{u.strip().lower()[:100]}"):
            return render_template("login.html", error="Too many failed attempts. Try again in 15 minutes.", first_run=False, setup_code=""), 429
        try:
            user = storage.authenticate_user(u, p)
        except storage.Suspended:
            return render_template("login.html", error="This account is suspended. Contact the person who runs this server.", first_run=False, setup_code=""), 403
        if user:
            _login_limiter.clear(client_ip)
            after = str(session.get("after_login") or "")
            _start_session(user)
            return redirect(after if after.startswith(("/api/auth?", "/api/auth/?")) else url_for("index"))
        _login_limiter.record_failure(client_ip)
        error = "Incorrect username or password."
    code = request.args.get("code", "").strip() if first_run else ""
    return render_template("login.html", error=error, first_run=first_run, setup_code=code[:12])


@app.route("/join/<code>", methods=["GET", "POST"])
def join_page(code: str):
    ip = request.remote_addr or "unknown"
    blocked, retry_after = _login_limiter.is_blocked(ip)
    if blocked:
        return _error_page(429, "Too Many Tries", f"Try again in {max(1, retry_after // 60)} minute(s).")
    invite = storage.get_invite(code)
    if not invite:
        _login_limiter.record_failure(ip)
        return _error_page(404, "This Link Has Expired", "It was already used, or it's too old. Ask for a new one.")
    account = storage.get_user_by_id(invite["user_id"]) if invite["user_id"] else None
    if account and account["suspended"]:
        return _error_page(403, "Account Suspended", "Contact the person who runs this server.")
    name, email, error = (account or {}).get("username", ""), "", None
    if request.method == "POST":
        password = request.form.get("password", "")
        name = name or request.form.get("username", "").strip()
        if not hmac.compare_digest(request.form.get("csrf_token", ""), session.get("csrf_token", "") or "-"):
            error = "That page was open too long. Try again."
        elif password != request.form.get("confirm", ""):
            error = "Passwords don't match."
        elif hosted.on() and not account:
            email = request.form.get("email", "").strip()
            if not mailer.ready():
                error = "This server can't send email yet. Try again later."
            elif accounts.full():
                error = "Nowheard is full right now. Try again later."
            elif not hosted.sign_ups.take(ip):
                error = "Too many tries. Wait a while and try again."
            else:
                try:
                    accounts.begin_sign_up(name, email, password, request.form.get("confirm", ""), code)
                except ValueError as exc:
                    error = str(exc)
                else:
                    return render_template("signup.html", state="sent", email=email)
        else:
            try:
                storage.join(code, name, password)
            except ValueError as exc:
                error = str(exc)
            else:
                _start_session(storage.authenticate_user(name, password))
                return redirect(url_for("index"))
    page = render_template("join.html", error=error, username=name, email=email, returning=bool(account))
    resp = Response(page, status=400 if error else 200)
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    if (
        g.user
        and storage.get_config("setup_completed") != "1"
        and not _active_pollers(storage.get_all_config())
        and storage.plays_count() == 0
    ):
        return redirect(url_for("setup_page"))
    return render_template("index.html", active_nav="dashboard")


@app.route("/library")
@login_required
def library_page():
    return render_template("library.html", active_nav="library")


@app.route("/blends")
@login_required
def blends_page():
    return render_template("blends.html", active_nav="blends")


@app.route("/insights")
@login_required
def insights_page():
    return render_template("insights.html", active_nav="insights")


@app.route("/pipeline")
@login_required
def pipeline_page():
    return render_template("pipeline.html", active_nav="pipeline")


@app.route("/logs")
@login_required
def logs_page():
    return render_template("logs.html", active_nav="logs")


@app.route("/account")
@login_required
def account_page():
    return render_template("account.html", active_nav="account")


@app.route("/settings")
@login_required
def settings_page():
    cfg = storage.get_all_config()
    if not people.is_main():
        for key in security.SENSITIVE_KEYS | {"spotify_client_id"}:
            cfg[key] = storage.own_value(key)
    return render_template(
        "settings.html",
        active_nav="settings",
        config=cfg,
        has_private_key=bool(cfg.get("apple_private_key")),
        has_spotify_secret=bool(cfg.get("spotify_client_secret")),
        has_lastfm_secret=bool(cfg.get("lastfm_api_secret")),
        has_lastfm_session=bool(cfg.get("lastfm_session_key")),
        has_listenbrainz_token=bool(cfg.get("listenbrainz_token")),
        shared_lastfm=bool(not people.is_main() and not cfg.get("lastfm_api_key") and storage.get_config("lastfm_api_key")),
    )


@app.route("/health")
def health():
    return "ok", 200


_snapshot_lock = threading.Lock()
_snapshot_cache: dict = people.each(dict)


def _db_snapshot() -> dict:
    gen = (str(storage.db_path()), storage.write_generation())
    with _snapshot_lock:
        if _snapshot_cache.get("gen") == gen:
            return _snapshot_cache["data"]
    stats = storage.queue_stats()
    stats["scrobbled_lastfm"] = storage.scrobble_count()
    stats["scrobbles_total"] = storage.plays_count()
    stats["dlq_count"] = storage.dlq_count()
    data = {
        "stats": stats,
        "token_health": storage.get_token_health(),
        "queue": storage.list_queue(limit=50),
        "history": storage.list_history(limit=50),
    }
    with _snapshot_lock:
        _snapshot_cache["gen"] = gen
        _snapshot_cache["data"] = data
    return data


def _build_status_payload(snap: Optional[dict] = None) -> dict:
    snap = snap or _db_snapshot()
    st = storage.db_get_status()
    cfg = storage.get_all_config()
    st["configured"] = storage.is_configured(cfg)
    st["source_mode"] = cfg.get("source_mode", "apple_music")
    st["spotify_mode"] = cfg.get("spotify_mode", "free_web")
    st["sync_paused"] = cfg.get("sync_paused") == "1"
    st["stats"] = dict(snap["stats"])
    st["token_health"] = snap["token_health"]
    st["adblock_extensions"] = len(spotify_worker.discover_extensions())
    st["now_playing"] = _play_tracker.active()
    return st


_stream_lock = threading.Lock()
STREAMS_PER_PERSON = 6
_open_streams: list = people.each(list)
_stream_cache: dict = people.each(dict)


def _stream_event(ver: int) -> str:
    snap = _db_snapshot()
    key = (ver, id(snap))
    with _stream_lock:
        if _stream_cache.get("key") == key:
            return _stream_cache["data"]
    payload = {
        "status": _build_status_payload(snap),
        "queue": snap["queue"],
        "history": snap["history"],
    }
    data = f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"
    with _stream_lock:
        _stream_cache["key"] = key
        _stream_cache["data"] = data
    return data


@app.route("/api/status")
@login_required
def api_status():
    return jsonify(_build_status_payload())


@app.route("/api/stream")
@login_required
def api_stream():
    if hosted.on():
        return Response(status=204)
    mine = object()
    with _state_cond:
        _open_streams.append(mine)
        while len(_open_streams) > STREAMS_PER_PERSON:
            _open_streams.pop(0)

    def generate():
        last_ver = -1
        try:
            while True:
                with _state_cond:
                    _state_cond.wait_for(lambda: _state_version[0] != last_ver or mine not in _open_streams, timeout=15)
                    ver = _state_version[0]
                    if mine not in _open_streams:
                        return
                if ver != last_ver:
                    last_ver = ver
                    yield _stream_event(ver)
                else:
                    yield ": keepalive\n\n"
        finally:
            with _state_cond:
                if mine in _open_streams:
                    _open_streams.remove(mine)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/api/logs")
@login_required
def api_logs():
    level = request.args.get("level", "ALL").upper()
    mine = people.current()
    entries = [{k: v for k, v in e.items() if k != "space"} for e in list(_log_buffer) if e["space"] == mine]
    if level != "ALL":
        entries = [e for e in entries if e["level"] == level]
    return jsonify({"items": entries[-200:]})


@app.route("/api/control/pause", methods=["POST"])
@login_required
def api_control_pause():
    data = request.json or {}
    paused = bool(data.get("paused", storage.get_config("sync_paused") != "1"))
    storage.set_config("sync_paused", "1" if paused else "0")
    if paused:
        _skip_event.set()
        _spotify_player.pause()
        storage.db_set_status("paused", detail="Syncing paused by user")
    else:
        _queue_wakeup.set()
        storage.db_set_status("idle", detail="Listening for new tracks")
    notify_state_change()
    return jsonify({"ok": True, "paused": paused})


@app.route("/api/control/skip", methods=["POST"])
@login_required
def api_control_skip():
    _skip_event.set()
    _queue_wakeup.set()
    notify_state_change()
    return jsonify({"ok": True})


@app.route("/api/override", methods=["POST"])
@login_required
def api_override_track():
    data = request.json or {}
    track = str(data.get("track", "")).strip()
    artist = str(data.get("artist", "")).strip()
    sp_url = str(data.get("spotify_url", "")).strip()
    item_id = data.get("item_id")
    sp_id = spotify_worker.parse_track_id(sp_url)
    if not track or not artist or not sp_id:
        return jsonify({"ok": False, "error": "Provide a valid Spotify track URL."}), 400
    norm_key = f"norm:{spotify_worker.normalize_text(artist)}::{spotify_worker.normalize_text(track)}"
    uri = f"spotify:track:{sp_id}"
    storage.save_spotify_cache(norm_key, sp_id, uri, is_manual=True)
    if item_id:
        storage.retry_queue_item(int(item_id))
        _queue_wakeup.set()
    notify_state_change()
    return jsonify({"ok": True, "spotify_id": sp_id, "spotify_uri": uri})


@app.route("/api/backup", methods=["GET", "POST"])
@login_required
def api_backup():
    password = str((request.get_json(silent=True) or {}).get("password") or "") if request.method == "POST" else ""
    try:
        raw = backups.create(password)
    except backups.BackupError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    name = f"nowheard-backup-{datetime.now():%Y-%m-%d}.db"
    return Response(
        raw,
        mimetype="application/x-sqlite3",
        headers={"Content-Disposition": f"attachment; filename={name}", "Cache-Control": "no-store"},
    )


@app.route("/api/restore", methods=["POST"])
@login_required
def api_restore():
    upload = request.files.get("file")
    if not upload:
        return jsonify({"ok": False, "error": "Choose a backup file first."}), 400
    try:
        reconnect = backups.restore(upload, request.form.get("password", ""), request.form.get("skip_logins") == "1")
    except backups.BackupError as exc:
        return jsonify({"ok": False, "error": str(exc), "needs_password": exc.needs_password}), 400
    except Exception:
        log.exception("Restore failed")
        return jsonify({"ok": False, "error": "The restore didn't finish. Check the logs for details."}), 500
    signal_restart()
    return jsonify({"ok": True, "reconnect": reconnect})


@app.route("/api/seek", methods=["POST"])
@login_required
def api_seek():
    data = request.json or {}
    try:
        sec = max(0, int(data.get("seconds", 0)))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid seconds"}), 400
    ok = _spotify_player.seek_to(sec)
    notify_state_change()
    return jsonify({"ok": ok, "seconds": sec})


@app.route("/api/account/profile", methods=["POST"])
@login_required
def api_account_profile():
    if not g.user or not g.user.get("id"):
        return jsonify({"ok": False, "error": "Sign in again to update account."}), 400
    data = request.json or {}
    current_pw = str(data.get("current_password", ""))
    new_user = str(data.get("username", "")).strip()
    new_pw = str(data.get("new_password", ""))

    if not storage.verify_user_password(g.user["id"], current_pw):
        return jsonify({"ok": False, "error": "Current password is incorrect."}), 403

    try:
        updated_name = g.user["username"]
        if new_user and new_user != g.user["username"]:
            updated_name = storage.update_username(g.user["id"], new_user)
        if new_pw:
            new_ver = storage.update_password(g.user["id"], new_pw)
            session["session_version"] = new_ver
        return jsonify({"ok": True, "username": updated_name})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/users", methods=["GET", "POST"])
@admin_required
def api_users():
    if request.method == "GET":
        return jsonify(_people_list())
    if hosted.on():
        return jsonify({"ok": False, "error": "Send an invite instead."}), 400
    data = request.json or {}
    try:
        created = storage.create_user(
            username=str(data.get("username", "")),
            password=str(data.get("password", "")),
            role=str(data.get("role", "user")),
        )
        created.pop("space", None)
        return jsonify({"ok": True, "user": created})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


SHARED_NAMES = {"plex": "Plex", "jellyfin": "Jellyfin"}


def _shared_ready(kind: str) -> bool:
    with people.acting_as(people.MAIN):
        cfg = storage.get_all_config()
    return bool(cfg.get(f"{kind}_enabled") == "1" and all(cfg.get(k) for k in storage.SHARED_SERVERS[kind]))


def _remove_person(user: dict, keep: bool = False) -> None:
    try:
        if user["space"] != people.MAIN:
            _stop_work(user["space"])
        _forget_person(storage.delete_user(user["id"], keep_file=keep))
    except (ValueError, OSError, sqlite3.Error):
        if _player_desk:
            _player_desk.reopen(user["space"])
        raise


app.register_blueprint(accounts.build(_start_session, _remove_person, _error_page))


def _people_list() -> dict:
    names = {kind: storage.shared_accounts(kind) for kind in SHARED_NAMES}
    items = []
    for user in storage.list_users():
        space = user.pop("space")
        user["main"] = space == people.MAIN
        user["you"] = user["id"] == g.user["id"]
        user["shared"] = {kind: names[kind].get(space, "") for kind in SHARED_NAMES}
        items.append(user)
    return {
        "items": items,
        "invites": storage.list_invites(),
        "servers": [kind for kind in SHARED_NAMES if _shared_ready(kind)],
        "players": {"limit": _player_limit(), "most": MOST_PLAYERS, "suggested": _suggested_players()},
        "signups": {"mode": accounts.mode(), "email": mailer.ready(), "most": hosted.most_people()} if hosted.on() else None,
    }


def _join_link(code: str) -> str:
    return url_for("join_page", code=code)


@app.route("/api/invites", methods=["POST"])
@admin_required
def api_invite():
    role = str((request.get_json(silent=True) or {}).get("role") or "user")
    invite = storage.create_invite(role=role)
    return jsonify({"ok": True, "link": _join_link(invite["code"]), "expires_at": invite["expires_at"]})


@app.route("/api/invites/<invite_id>", methods=["DELETE"])
@admin_required
def api_invite_cancel(invite_id: str):
    storage.cancel_invite(invite_id)
    return jsonify({"ok": True})


@app.route("/api/users/<int:user_id>/reset", methods=["POST"])
@admin_required
def api_user_reset_link(user_id: int):
    user = storage.get_user_by_id(user_id)
    if not user:
        return jsonify({"ok": False, "error": "That person doesn't exist."}), 404
    if user["suspended"]:
        return jsonify({"ok": False, "error": "This account is suspended. Unsuspend it first."}), 400
    if hosted.on():
        if accounts.send_reset(user):
            return jsonify({"ok": True, "sent": True})
        return jsonify({"ok": False, "error": "Couldn't send a reset email. They may have no email saved, or too many were sent."}), 400
    invite = storage.create_invite(user_id=user_id)
    return jsonify({"ok": True, "link": _join_link(invite["code"]), "expires_at": invite["expires_at"]})


@app.route("/api/users/<int:user_id>/shared", methods=["POST"])
@admin_required
def api_user_shared(user_id: int):
    data = request.get_json(silent=True) or {}
    kind, name = str(data.get("server") or ""), str(data.get("name") or "").strip()[:100]
    user = storage.get_user_by_id(user_id)
    if not user or kind not in SHARED_NAMES or user["space"] == people.MAIN:
        return jsonify({"ok": False, "error": "Choose a person and a server."}), 400
    if "," in name:
        return jsonify({"ok": False, "error": "Enter one account name."}), 400
    if name:
        if not _shared_ready(kind):
            return jsonify({"ok": False, "error": f"Connect {SHARED_NAMES[kind]} on the main account first."}), 400
        with people.acting_as(people.MAIN):
            mine = {n.strip().lower() for n in storage.get_config(f"{kind}_user").split(",") if n.strip()}
        if not mine:
            return jsonify({"ok": False, "error": f"First add the main account's own {SHARED_NAMES[kind]} username in Connections, so nobody else's plays end up there."}), 400
        taken = mine | {n.lower() for s, n in storage.shared_accounts(kind).items() if s != user["space"]}
        if name.lower() in taken:
            return jsonify({"ok": False, "error": "Someone else already uses that account."}), 400
    storage.set_shared_account(kind, user["space"], name)
    _poll_wakeup.set()
    return jsonify({"ok": True})


@app.route("/api/players", methods=["POST"])
@admin_required
def api_players():
    try:
        limit = min(MOST_PLAYERS, max(1, int((request.get_json(silent=True) or {}).get("limit"))))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Choose a number."}), 400
    with people.acting_as(people.MAIN):
        storage.set_config("spotify_players", str(limit))
    _queue_wakeup.set()
    return jsonify({"ok": True, "limit": limit})


@app.route("/api/users/<int:user_id>/role", methods=["POST"])
@admin_required
def api_user_role(user_id: int):
    data = request.json or {}
    try:
        storage.update_user_role(user_id, str(data.get("role", "user")))
        return jsonify({"ok": True})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


def _stop_work(space: str) -> None:
    with people.acting_as(space):
        importer.stop()
        transfer.stop()
        _skip_event.set()
        _restart_event.set()
        if _player_desk:
            _player_desk.close(space)
        importer.wait(20)
        transfer.wait(20)


def _forget_person(space: str) -> None:
    if not space:
        return
    if _schedule:
        _schedule.forget(space)
    if hosted.on():
        watch.forget(space)
    if _player_desk:
        _player_desk.forget(space)
    shutil.rmtree(spotify_worker.profile_folder(space), ignore_errors=True)
    with _state_cond:
        _state_cond.notify_all()


app.register_blueprint(admin.build(admin_required, _stop_work, _poll_wakeup.set))


@app.route("/api/users/<int:user_id>", methods=["DELETE"])
@admin_required
def api_user_delete(user_id: int):
    if g.user and g.user.get("id") == user_id:
        return jsonify({"ok": False, "error": "Cannot delete your own active account."}), 400
    user = storage.get_user_by_id(user_id)
    if not user:
        return jsonify({"ok": False, "error": "User not found."}), 400
    try:
        _remove_person(user, request.args.get("keep") == "1" and not hosted.on())
    except (ValueError, OSError, sqlite3.Error) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True})


_badge_art_cache: collections.OrderedDict[str, str] = collections.OrderedDict()
_badge_art_lock = threading.Lock()


def _format_mmss(seconds: int) -> str:
    sec = max(0, int(seconds))
    return f"{sec // 60}:{sec % 60:02d}"


def _format_relative_time(iso_ts: str) -> str:
    if not iso_ts:
        return "Recently"
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
        if delta < 60:
            return "Just now"
        if delta < 3600:
            return f"{delta // 60}m ago"
        if delta < 86400:
            return f"{delta // 3600}h ago"
        return f"{delta // 86400}d ago"
    except Exception:
        return "Recently"


def _fetch_badge_art_data_uri(artwork_url: str, artist: str, track: str) -> str:
    url = (artwork_url or "").strip()
    if not url and artist and track:
        url = sources.lookup_itunes_artwork(artist, track)
    if not url:
        return ""
    url = url.replace("600x600bb", "300x300bb").replace("100x100bb", "300x300bb")
    with _badge_art_lock:
        cached = _badge_art_cache.get(url)
        if cached is not None:
            _badge_art_cache.move_to_end(url)
            return cached
    try:
        import requests as _req

        r = _req.get(url, timeout=6, headers={"User-Agent": f"{APP_NAME}/1.0"})
        if r.status_code != 200 or not r.content or len(r.content) > 600_000:
            return ""
        ctype = (r.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip().lower()
        if ctype not in ("image/jpeg", "image/png", "image/webp", "image/jpg"):
            ctype = "image/jpeg"
        if ctype == "image/jpg":
            ctype = "image/jpeg"
        encoded = f"data:{ctype};base64,{base64.b64encode(r.content).decode('ascii')}"
        with _badge_art_lock:
            _badge_art_cache[url] = encoded
            while len(_badge_art_cache) > 6:
                _badge_art_cache.popitem(last=False)
        return encoded
    except Exception:
        return ""


_SOURCE_LABELS = {
    "apple_music": "Apple Music",
    "lastfm": "Last.fm",
    "listenbrainz": "ListenBrainz",
    "plex": "Plex",
    "jellyfin": "Jellyfin",
    "subsonic": "Navidrome",
    "webscrobbler": "Web Scrobbler",
    "ytmusic": "YouTube Music",
    "web": "Web Players",
    "spotify": "Spotify",
    "maloja": "Maloja",
}


def _source_label(source: str) -> str:
    base, _, sub = (source or "").lower().partition(":")
    if base == "web":
        return _WEB_SITES.get(sub, "Web Players")
    if base in ("import", "endpoint"):
        return _SOURCE_LABELS.get(sub) or sub.capitalize() or APP_NAME
    return _SOURCE_LABELS.get(base, APP_NAME)


@app.route("/badge.svg")
def badge_svg():
    if not _let_in(request.args.get("token", "").strip(), "badge_token"):
        return Response("unauthorized", status=401)

    st = storage.db_get_status()
    is_syncing = st.get("state") == "syncing" and bool(st.get("track"))

    raw_track = ""
    raw_artist = ""
    raw_album = ""
    raw_art = ""
    raw_source = ""
    played_ts = ""
    elapsed = int(st.get("elapsed") or 0)
    target = max(1, int(st.get("target") or 42))

    if is_syncing:
        raw_track = str(st.get("track") or "")
        raw_artist = str(st.get("artist") or "")
        raw_album = str(st.get("album") or "")
        raw_art = str(st.get("artwork") or "")
        raw_source = str(st.get("source") or "")
    else:
        last = next(iter(storage.list_plays(limit=1)), None)
        if last:
            raw_track, raw_artist, raw_album = last["track"], last["artist"], last["album"]
            raw_art, raw_source = last["artwork"], last["source"]
            played_ts = datetime.fromtimestamp(last["played_at"], timezone.utc).isoformat()

    source_label = _source_label(raw_source)

    if raw_track:
        track = html.escape(raw_track[:34] + ("…" if len(raw_track) > 34 else ""))
        sub_raw = f"{raw_artist} — {raw_album}" if raw_album else raw_artist
        subtitle = html.escape(sub_raw[:42] + ("…" if len(sub_raw) > 42 else ""))
    else:
        track = "Nothing playing"
        subtitle = APP_NAME

    art_uri = _fetch_badge_art_data_uri(raw_art, raw_artist, raw_track) if raw_track else ""

    if art_uri:
        bg_layer = (
            f'<image href="{art_uri}" xlink:href="{art_uri}" x="-40" y="-120" width="520" height="360" '
            'preserveAspectRatio="xMidYMid slice" filter="url(#bgBlur)" opacity="0.64"/>'
            '<rect width="440" height="104" fill="rgba(18,18,20,0.68)"/>'
        )
        art_layer = (
            '<g filter="url(#artShadow)">'
            '<g clip-path="url(#artClip)">'
            f'<image href="{art_uri}" xlink:href="{art_uri}" x="16" y="16" width="72" height="72" preserveAspectRatio="xMidYMid slice"/>'
            '</g>'
            '<rect x="16.5" y="16.5" width="71" height="71" rx="11.5" fill="none" stroke="rgba(255,255,255,0.16)" stroke-width="1"/>'
            '</g>'
        )
    else:
        bg_layer = '<rect width="440" height="104" fill="#161618"/>'
        art_layer = (
            '<g filter="url(#artShadow)">'
            '<rect x="16" y="16" width="72" height="72" rx="12" fill="#2C2C2E"/>'
            '<path transform="translate(28,28) scale(0.09375)" fill="rgba(255,255,255,0.85)" d="M64 112H424L334 352C319 392 278 422 234 422C197 422 172 401 172 373C172 335 227 296 276 296C291 296 304 299 315 305L333 257C324 254 313 252 300 252H211C175 252 145 234 124 205H352C348 189 337 179 320 179H178C130 179 93 152 64 112Z"/>'
            '<rect x="16.5" y="16.5" width="71" height="71" rx="11.5" fill="none" stroke="rgba(255,255,255,0.12)" stroke-width="1"/>'
            '</g>'
        )

    if is_syncing:
        bar_w = 316
        ratio = max(0.04, min(1.0, elapsed / float(target)))
        fill_w = max(4, int(round(bar_w * ratio)))
        rem = max(1, target - elapsed)
        title_y = 36
        sub_y = 56
        anim = (
            f'<animate attributeName="width" from="{fill_w}" to="{bar_w}" dur="{rem}s" fill="freeze"/>'
            if fill_w < bar_w
            else ""
        )
        footer_layer = (
            f'<rect x="104" y="74" width="{bar_w}" height="3" rx="1.5" fill="rgba(255,255,255,0.22)"/>'
            f'<rect x="104" y="74" width="{fill_w}" height="3" rx="1.5" fill="rgba(255,255,255,0.88)">{anim}</rect>'
            f'<text x="104" y="90" fill="rgba(255,255,255,0.52)" font-family="-apple-system,BlinkMacSystemFont,Helvetica Neue,Arial,sans-serif" font-size="10.5" font-weight="500">{_format_mmss(elapsed)}</text>'
            f'<text x="420" y="90" text-anchor="end" fill="rgba(255,255,255,0.52)" font-family="-apple-system,BlinkMacSystemFont,Helvetica Neue,Arial,sans-serif" font-size="10.5" font-weight="500">-{_format_mmss(rem)}</text>'
        )
    else:
        title_y = 41
        sub_y = 61
        meta_text = f"Played {_format_relative_time(played_ts)} · {source_label}" if raw_track else f"Idle · {APP_NAME}"
        footer_layer = (
            f'<text x="104" y="83" fill="rgba(255,255,255,0.46)" font-family="-apple-system,BlinkMacSystemFont,Helvetica Neue,Arial,sans-serif" font-size="12" font-weight="500">{html.escape(meta_text)}</text>'
        )

    aria_desc = html.escape(
        f"{'Now playing' if is_syncing else 'Last played'} {raw_track} by {raw_artist}"
        if raw_track
        else f"{APP_NAME} idle"
    )
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="440" height="104" viewBox="0 0 440 104" role="img" aria-label="{aria_desc}">'
        f'<title>{aria_desc}</title>'
        '<defs>'
        '<clipPath id="cardClip"><rect width="440" height="104" rx="22"/></clipPath>'
        '<clipPath id="artClip"><rect x="16" y="16" width="72" height="72" rx="12"/></clipPath>'
        '<filter id="bgBlur" x="-25%" y="-25%" width="150%" height="150%"><feGaussianBlur stdDeviation="28"/></filter>'
        '<filter id="artShadow" x="-15%" y="-15%" width="130%" height="140%"><feDropShadow dx="0" dy="4" stdDeviation="6" flood-color="#000000" flood-opacity="0.38"/></filter>'
        '</defs>'
        '<g clip-path="url(#cardClip)">'
        '<rect width="440" height="104" fill="#1C1C1E"/>'
        f'{bg_layer}'
        '</g>'
        '<rect x="0.5" y="0.5" width="439" height="103" rx="21.5" fill="none" stroke="rgba(255,255,255,0.14)" stroke-width="1"/>'
        f'{art_layer}'
        '<g transform="translate(406, 20)" opacity="0.48">'
        '<path transform="scale(0.03125)" fill="#FFFFFF" d="M64 112H424L334 352C319 392 278 422 234 422C197 422 172 401 172 373C172 335 227 296 276 296C291 296 304 299 315 305L333 257C324 254 313 252 300 252H211C175 252 145 234 124 205H352C348 189 337 179 320 179H178C130 179 93 152 64 112Z"/>'
        '</g>'
        f'<text x="104" y="{title_y}" fill="#FFFFFF" font-family="-apple-system,BlinkMacSystemFont,Helvetica Neue,Arial,sans-serif" font-size="16" font-weight="600" letter-spacing="-0.25">{track}</text>'
        f'<text x="104" y="{sub_y}" fill="rgba(255,255,255,0.68)" font-family="-apple-system,BlinkMacSystemFont,Helvetica Neue,Arial,sans-serif" font-size="13.5" font-weight="400">{subtitle}</text>'
        f'{footer_layer}'
        '</svg>'
    )
    return Response(svg, mimetype="image/svg+xml", headers={"Cache-Control": "no-cache, max-age=0"})


@app.route("/api/queue")
@login_required
def api_queue():
    return jsonify({"items": storage.list_queue(limit=50)})


@app.route("/api/history")
@login_required
def api_history():
    return jsonify({"items": storage.list_history(limit=50)})


@app.route("/api/queue/<int:item_id>/retry", methods=["POST"])
@login_required
def api_retry_queue(item_id: int):
    ok = storage.retry_queue_item(item_id)
    if ok:
        _queue_wakeup.set()
    return jsonify({"ok": ok})


@app.route("/api/queue/<int:item_id>", methods=["DELETE"])
@login_required
def api_delete_queue(item_id: int):
    ok = storage.delete_queue_item(item_id)
    return jsonify({"ok": ok})


@app.route("/api/queue/clear", methods=["POST"])
@login_required
def api_clear_queue():
    removed = storage.clear_pending_queue()
    return jsonify({"ok": True, "removed": removed})


def _save_own(key: str, value: str) -> None:
    if not people.is_main() and key in storage.SHARED_KEYS and not storage.own_value(key) and value == storage.get_config(key):
        return
    storage.set_config(key, value)


ADDRESS_KEYS = ("apple_auth_server", "listenbrainz_url", "notify_webhook_url", "plex_url", "jellyfin_url", "subsonic_url", "maloja_url")


def _address_problem(data: dict) -> str:
    if not hosted.on():
        return ""
    return next((p for k in ADDRESS_KEYS if data.get(k) and (p := netguard.problem(str(data[k])))), "")


@app.route("/api/settings", methods=["POST"])
@login_required
def api_save_settings():
    data = request.json or {}
    if problem := _address_problem(data):
        return jsonify({"ok": False, "error": problem}), 400
    editable = (
        "source_mode",
        "apple_mode",
        "apple_auth_server",
        "apple_team_id",
        "apple_key_id",
        "apple_dev_token",
        "apple_user_token",
        "lastfm_api_key",
        "lastfm_username",
        "lastfm_catchup",
        "apple_to_lastfm",
        "listenbrainz_url",
        "listenbrainz_username",
        "listenbrainz_catchup",
        "apple_to_listenbrainz",
        "ignore_keywords",
        "quiet_hours_start",
        "quiet_hours_end",
        "spotify_sp_dc",
        "spotify_mode",
        "spotify_client_id",
        "playback_length",
        "min_stream_seconds",
        "poll_interval",
        "idle_sleep_minutes",
        "notify_webhook_url",
    )
    for key in editable:
        if key in data:
            _save_own(key, str(data[key]).strip())

    if data.get("apple_private_key"):
        _save_own("apple_private_key", str(data["apple_private_key"]).strip())
    if data.get("spotify_client_secret"):
        _save_own("spotify_client_secret", str(data["spotify_client_secret"]).strip())
    if data.get("lastfm_api_secret"):
        _save_own("lastfm_api_secret", str(data["lastfm_api_secret"]).strip())
    if data.get("listenbrainz_token"):
        _save_own("listenbrainz_token", str(data["listenbrainz_token"]).strip())
    if data.get("regenerate_webhook_token"):
        _save_own("webhook_token", secrets.token_hex(20))

    signal_restart()
    return jsonify(
        {
            "ok": True,
            "configured": storage.is_configured(),
            "webhook_token": storage.get_config("webhook_token"),
        }
    )


@app.route("/api/apple/dev-token")
@login_required
def api_apple_dev_token():
    cfg = storage.get_all_config()
    try:
        token = _apple_client.get_developer_token(cfg)
        return jsonify({"ok": True, "token": token})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/test-apple", methods=["POST"])
@login_required
def api_test_apple():
    data = request.json or {}
    cfg = storage.get_all_config()
    for key in ("apple_mode", "apple_auth_server", "apple_team_id", "apple_key_id", "apple_private_key", "apple_dev_token", "apple_user_token"):
        if data.get(key):
            cfg[key] = str(data[key]).strip()
    result = _apple_client.test_connection(cfg)
    storage.set_token_health(
        "apple_music",
        bool(result.get("ok")),
        result.get("latest") if result.get("ok") else result.get("error", "Connection failed"),
    )
    return jsonify(result)


@app.route("/api/test-lastfm", methods=["POST"])
@login_required
def api_test_lastfm():
    data = request.json or {}
    api_key = str(data.get("api_key", "")).strip() or storage.get_config("lastfm_api_key")
    username = str(data.get("username", "")).strip() or storage.get_config("lastfm_username")
    auth_server = storage.get_config("apple_auth_server")
    return jsonify(_lastfm_client.test_connection(api_key, username, auth_server=auth_server))


@app.route("/api/lastfm/auth-url")
@login_required
def api_lastfm_auth_url():
    api_key = storage.get_config("lastfm_api_key")
    api_secret = storage.get_config("lastfm_api_secret")
    if not api_key or not api_secret:
        return jsonify({"ok": False, "error": "Save your Last.fm API Key and Shared Secret first."}), 400
    cb_url = url_for("api_lastfm_callback", _external=True)
    session["lastfm_return"] = "setup" if request.args.get("next") == "setup" else "settings"
    return jsonify({"ok": True, "url": _lastfm_client.get_auth_url(api_key, cb_url)})


@app.route("/api/lastfm/callback")
@login_required
def api_lastfm_callback():
    token = request.args.get("token", "").strip()
    api_key = storage.get_config("lastfm_api_key")
    api_secret = storage.get_config("lastfm_api_secret")
    if not token or not api_key or not api_secret:
        return redirect(url_for("settings_page", lastfm_error="Missing Last.fm token or credentials."))
    try:
        res = _lastfm_client.exchange_token(api_key, api_secret, token)
        storage.set_config("lastfm_session_key", res["session_key"])
        if res.get("username"):
            storage.set_config("lastfm_username", res["username"])
        storage.set_config("apple_to_lastfm", "1")
        storage.set_config("client_lastfm_enabled", "1")
        storage.set_token_health("lastfm", True, "Connected")
        signal_restart()
        if session.pop("lastfm_return", "") == "setup":
            return redirect(url_for("setup_page", lastfm_connected="1") + "#send")
        return redirect(url_for("settings_page", lastfm_connected="1"))
    except Exception as exc:
        if session.pop("lastfm_return", "") == "setup":
            return redirect(url_for("setup_page", lastfm_error=str(exc)) + "#send")
        return redirect(url_for("settings_page", lastfm_error=str(exc)))


@app.route("/api/lastfm/disconnect", methods=["POST"])
@login_required
def api_lastfm_disconnect():
    storage.set_config("lastfm_session_key", "")
    storage.set_config("apple_to_lastfm", "0")
    signal_restart()
    return jsonify({"ok": True})


@app.route("/api/test-listenbrainz", methods=["POST"])
@login_required
def api_test_listenbrainz():
    data = request.json or {}
    base_url = str(data.get("listenbrainz_url", "")).strip() or storage.get_config("listenbrainz_url")
    user = str(data.get("listenbrainz_username", "")).strip() or storage.get_config("listenbrainz_username")
    tok = str(data.get("listenbrainz_token", "")).strip() or storage.get_config("listenbrainz_token")
    return jsonify(_listenbrainz_client.test_connection(username=user, token=tok, base_url=base_url))


@app.route("/api/insights")
@login_required
def api_insights():
    try:
        days = int(request.args.get("days", "30"))
    except ValueError:
        days = 30
    data = storage.get_insights(days=days)
    cfg = storage.get_all_config()
    if not cfg.get("spotify_sp_dc") or cfg.get("client_spotify_enabled", "1") == "0":
        data["match_rate"] = None
    _attach_artist_images(data.get("top_artists") or [])
    return jsonify(data)


_EXPORT_FIELDS = ("played_at", "date", "track", "artist", "album", "duration", "source", "artwork")


def _export_play(p: dict) -> dict:
    when = datetime.fromtimestamp(p["played_at"], tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"date": when, **{k: p[k] for k in _EXPORT_FIELDS if k != "date"}}


def _export_csv():
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(_EXPORT_FIELDS)
    for p in storage.iter_plays():
        row = _export_play(p)
        writer.writerow([row[k] for k in _EXPORT_FIELDS])
        if buf.tell() > 65536:
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate()
    yield buf.getvalue()


def _export_lines(rows, separator: str):
    chunk: list[str] = []
    first = True
    for row in rows:
        chunk.append(("" if first else separator) + json.dumps(row, ensure_ascii=False))
        first = False
        if len(chunk) >= 500:
            yield "".join(chunk)
            chunk = []
    yield "".join(chunk)


def _export_json():
    head = {"format": "nowheard", "version": 1, "exported_at": int(time.time())}
    yield json.dumps(head)[:-1] + ', "plays": [\n'
    yield from _export_lines((_export_play(p) for p in storage.iter_plays()), ",\n")
    yield "\n]}\n"


def _listenbrainz_listen(p: dict) -> dict:
    info = {"submission_client": APP_NAME, "original_source": p["source"]}
    if p["duration"]:
        info["duration_ms"] = p["duration"] * 1000
    meta = {"track_name": p["track"], "artist_name": p["artist"], "additional_info": info}
    if p["album"]:
        meta["release_name"] = p["album"]
    return {"listened_at": p["played_at"], "track_metadata": meta}


def _export_listenbrainz():
    yield from _export_lines((_listenbrainz_listen(p) for p in storage.iter_plays()), "\n")
    yield "\n"


_EXPORTS = {
    "csv": (_export_csv, "text/csv; charset=utf-8", "nowheard-scrobbles-{}.csv"),
    "json": (_export_json, "application/json", "nowheard-scrobbles-{}.json"),
    "listenbrainz": (_export_listenbrainz, "application/x-ndjson", "nowheard-listenbrainz-{}.jsonl"),
}


@app.route("/api/export")
@login_required
def api_export():
    chosen = _EXPORTS.get(request.args.get("format", "json").lower())
    if not chosen:
        return jsonify({"ok": False, "error": "Choose csv, json, or listenbrainz."}), 400
    build, mimetype, name = chosen
    filename = name.format(datetime.now().strftime("%Y-%m-%d"))
    return Response(
        build(),
        content_type=mimetype,
        headers={"Content-Disposition": f"attachment; filename={filename}", "Cache-Control": "no-store"},
    )


@app.route("/api/convert", methods=["POST"])
def api_convert():
    if g.user is None and not _verify_webhook_token():
        return jsonify({"error": "unauthorized"}), 401

    data = request.json or {}
    raw_url = str(data.get("url", "")).strip()
    if not raw_url:
        return jsonify({"ok": False, "error": "Paste a Spotify or Apple Music track URL."}), 400

    cfg = storage.get_all_config()
    sp_track_id = spotify_worker.parse_track_id(raw_url)
    if sp_track_id:
        sp = _spotify_player.fetch_track_by_id(sp_track_id)
        if not sp:
            return jsonify({"ok": False, "error": "Could not load track from Spotify."}), 404
        storefront = _apple_client.get_storefront(cfg)
        apple_id = None
        if sp.get("isrc"):
            try:
                isrc_res = _apple_client.lookup_isrc_batch(cfg, storefront, [sp["isrc"]])
                apple_id = isrc_res.get(sp["isrc"])
            except Exception:
                apple_id = None
        if not apple_id:
            try:
                apple_id = _apple_client.search_catalog_song(cfg, storefront, sp["track"], sp["artist"])
            except Exception:
                apple_id = None
        apple_url = (
            f"https://music.apple.com/{storefront}/song/{apple_id}"
            if apple_id
            else f"https://music.apple.com/search?term={sp['artist']} {sp['track']}"
        )
        return jsonify(
            {
                "ok": True,
                "from": "spotify",
                "track": sp["track"],
                "artist": sp["artist"],
                "album": sp["album"],
                "artwork": sp["artwork"],
                "spotify_url": sp["spotify_url"],
                "apple_url": apple_url,
                "ytmusic_url": f"https://music.youtube.com/search?q={urllib.parse.quote(sp['artist'] + ' ' + sp['track'])}",
                "soundcloud_url": f"https://soundcloud.com/search/sounds?q={urllib.parse.quote(sp['artist'] + ' ' + sp['track'])}",
                "exact": bool(apple_id),
            }
        )

    apple_parsed = sources.parse_apple_song_url(raw_url)
    if apple_parsed:
        storefront, song_id = apple_parsed
        try:
            am = sources.fetch_apple_song_by_id(_apple_client, cfg, storefront, song_id)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        if not am:
            return jsonify({"ok": False, "error": "Could not load track from Apple Music."}), 404
        match = None
        if am.get("isrc"):
            match = _spotify_player.search_by_isrc(am["isrc"])
        if not match:
            match = _spotify_player.search_track(am["track"], am["artist"])
        spotify_url = f"https://open.spotify.com/track/{match[0]}" if match else ""
    return jsonify(
        {
            "ok": True,
            "from": "apple_music",
            "track": am["track"],
            "artist": am["artist"],
            "album": am["album"],
            "artwork": am["artwork"],
            "apple_url": am["apple_url"],
            "spotify_url": spotify_url,
            "ytmusic_url": f"https://music.youtube.com/search?q={urllib.parse.quote(am['artist'] + ' ' + am['track'])}",
            "soundcloud_url": f"https://soundcloud.com/search/sounds?q={urllib.parse.quote(am['artist'] + ' ' + am['track'])}",
            "exact": bool(match),
        }
    )

    if "youtube.com" in raw_url.lower() or "youtu.be" in raw_url.lower():
        yt = _ytmusic_client.fetch_track_metadata(raw_url)
        if not yt:
            return jsonify({"ok": False, "error": "Could not load track from YouTube Music."}), 404
        sp_match = _spotify_player.search_track(yt["track"], yt["artist"])
        storefront = _apple_client.get_storefront(cfg)
        try:
            am_id = _apple_client.search_catalog_song(cfg, storefront, yt["track"], yt["artist"])
        except Exception:
            am_id = None
        return jsonify(
            {
                "ok": True,
                "from": "ytmusic",
                "track": yt["track"],
                "artist": yt["artist"],
                "album": "",
                "artwork": yt["artwork"],
                "ytmusic_url": yt["ytmusic_url"],
                "spotify_url": f"https://open.spotify.com/track/{sp_match[0]}" if sp_match else "",
                "apple_url": f"https://music.apple.com/{storefront}/song/{am_id}" if am_id else f"https://music.apple.com/search?term={urllib.parse.quote(yt['artist'] + ' ' + yt['track'])}",
                "soundcloud_url": f"https://soundcloud.com/search/sounds?q={urllib.parse.quote(yt['artist'] + ' ' + yt['track'])}",
                "exact": bool(sp_match or am_id),
            }
        )

    if "soundcloud.com" in raw_url.lower():
        try:
            sc = _soundcloud_client.resolve_url(raw_url)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        if not sc or not sc.get("title"):
            return jsonify({"ok": False, "error": "Could not load track from SoundCloud."}), 404
        title = (sc.get("title") or "").strip()
        artist = ((sc.get("user") or {}).get("username") or "").strip()
        if " - " in title:
            parts = title.split(" - ", 1)
            artist = parts[0].strip() or artist
            title = parts[1].strip() or title
        sp_match = _spotify_player.search_track(title, artist)
        storefront = _apple_client.get_storefront(cfg)
        try:
            am_id = _apple_client.search_catalog_song(cfg, storefront, title, artist)
        except Exception:
            am_id = None
        return jsonify(
            {
                "ok": True,
                "from": "soundcloud",
                "track": title,
                "artist": artist,
                "album": "",
                "artwork": (sc.get("artwork_url") or "").replace("-large", "-t500x500"),
                "soundcloud_url": sc.get("permalink_url") or raw_url,
                "spotify_url": f"https://open.spotify.com/track/{sp_match[0]}" if sp_match else "",
                "apple_url": f"https://music.apple.com/{storefront}/song/{am_id}" if am_id else f"https://music.apple.com/search?term={urllib.parse.quote(artist + ' ' + title)}",
                "ytmusic_url": f"https://music.youtube.com/search?q={urllib.parse.quote(artist + ' ' + title)}",
                "exact": bool(sp_match or am_id),
            }
        )

    return jsonify({"ok": False, "error": "Unsupported link. Paste a Spotify, Apple Music, YouTube Music, or SoundCloud track URL."}), 400


@app.route("/api/test-spotify", methods=["POST"])
@login_required
def api_test_spotify():
    data = request.json or {}
    sp_dc = str(data.get("spotify_sp_dc", "")).strip() or storage.get_config("spotify_sp_dc")
    return jsonify(_spotify_player.test_session(sp_dc))


@app.route("/api/blends", methods=["GET", "POST"])
@login_required
def api_blends():
    if request.method == "GET":
        return jsonify({"items": storage.list_blends()})

    data = request.json or {}
    raw_url = str(data.get("url", "")).strip()
    blend_id = spotify_worker.parse_playlist_id(raw_url)
    if not blend_id:
        return jsonify({"ok": False, "error": "Enter a valid Spotify Blend URL, URI, or 22-character ID."}), 400

    canonical_url = f"https://open.spotify.com/playlist/{blend_id}"
    try:
        fetched = _spotify_player.fetch_playlist(blend_id)
        storage.upsert_blend(blend_id, canonical_url, fetched["name"], fetched["tracks"], error=None)
        return jsonify({"ok": True, "id": blend_id, "name": fetched["name"], "track_count": len(fetched["tracks"])})
    except Exception as exc:
        storage.upsert_blend(blend_id, canonical_url, "Spotify Blend", [], error=str(exc))
        return jsonify({"ok": True, "id": blend_id, "warning": str(exc)})


@app.route("/api/blends/<blend_id>/refresh", methods=["POST"])
@login_required
def api_refresh_blend(blend_id: str):
    clean_id = spotify_worker.parse_playlist_id(blend_id)
    if not clean_id:
        return jsonify({"ok": False, "error": "Invalid playlist ID."}), 400
    canonical_url = f"https://open.spotify.com/playlist/{clean_id}"
    try:
        fetched = _spotify_player.fetch_playlist(clean_id)
        storage.upsert_blend(clean_id, canonical_url, fetched["name"], fetched["tracks"], error=None)
        return jsonify({"ok": True, "name": fetched["name"], "track_count": len(fetched["tracks"])})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/blends/<blend_id>", methods=["DELETE"])
@login_required
def api_delete_blend(blend_id: str):
    return jsonify({"ok": storage.delete_blend(blend_id)})


def _run_playlist_sync(playlist_id: str, force: bool = False) -> dict:
    parsed = spotify_worker.parse_spotify_collection(playlist_id)
    if not parsed:
        raise RuntimeError("Enter a valid Spotify playlist, Blend, album, artist URL, or 'liked'.")
    kind, clean_id, canonical_url = parsed
    cfg = storage.get_all_config()
    if not storage.has_apple_configured(cfg):
        raise RuntimeError("Connect Apple Music in Settings before syncing playlists.")

    existing = storage.get_playlist_sync(clean_id)
    auto_sync = existing["auto_sync"] if existing else True
    existing_apple_id = existing["apple_playlist_id"] if existing else ""

    if not force and kind == "playlist" and existing and existing.get("spotify_snapshot_id") and existing_apple_id:
        snap = _spotify_player.fetch_playlist_snapshot(clean_id)
        if snap["snapshot_id"] and snap["snapshot_id"] == existing["spotify_snapshot_id"]:
            return {
                "ok": True,
                "id": clean_id,
                "name": snap["name"],
                "unchanged": True,
                "matched_count": existing["matched_count"],
                "total_count": existing["total_count"],
            }

    fetched = _spotify_player.fetch_collection(clean_id)
    result = _apple_client.sync_spotify_playlist(cfg, fetched, existing_apple_id=existing_apple_id)
    storage.upsert_playlist_sync(
        clean_id,
        canonical_url,
        name=fetched["name"],
        description=fetched["description"],
        cover_url=fetched["cover_url"],
        spotify_snapshot_id=fetched["snapshot_id"],
        apple_playlist_id=result["apple_playlist_id"],
        auto_sync=auto_sync,
        matched_count=result["matched_count"],
        total_count=len(fetched["tracks"]),
        error=None,
    )
    return {
        "ok": True,
        "id": clean_id,
        "name": fetched["name"],
        "apple_playlist_id": result["apple_playlist_id"],
        "matched_count": result["matched_count"],
        "added_count": result["added_count"],
        "total_count": len(fetched["tracks"]),
    }


@app.route("/api/playlists", methods=["GET", "POST"])
@login_required
def api_playlists():
    if request.method == "GET":
        return jsonify({"items": storage.list_playlist_syncs()})

    data = request.json or {}
    raw_url = str(data.get("url", "")).strip()
    parsed = spotify_worker.parse_spotify_collection(raw_url)
    if not parsed:
        return jsonify({"ok": False, "error": "Enter a valid Spotify playlist, Blend, album, artist URL, or 'liked'."}), 400

    _, clean_id, canonical_url = parsed
    try:
        return jsonify(_run_playlist_sync(clean_id, force=True))
    except Exception as exc:
        storage.upsert_playlist_sync(clean_id, canonical_url, error=str(exc))
        return jsonify({"ok": False, "id": clean_id, "error": str(exc)}), 400


@app.route("/api/playlists/<playlist_id>/sync", methods=["POST"])
@login_required
def api_sync_playlist(playlist_id: str):
    try:
        return jsonify(_run_playlist_sync(playlist_id, force=True))
    except Exception as exc:
        existing = storage.get_playlist_sync(playlist_id)
        if existing:
            storage.upsert_playlist_sync(
                playlist_id,
                existing["spotify_url"],
                name=existing["name"],
                description=existing["description"],
                cover_url=existing["cover_url"],
                spotify_snapshot_id=existing["spotify_snapshot_id"],
                apple_playlist_id=existing["apple_playlist_id"],
                auto_sync=existing["auto_sync"],
                matched_count=existing["matched_count"],
                total_count=existing["total_count"],
                error=str(exc),
            )
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/playlists/<playlist_id>/rebuild", methods=["POST"])
@login_required
def api_rebuild_playlist(playlist_id: str):
    storage.clear_playlist_apple_id(playlist_id)
    try:
        return jsonify(_run_playlist_sync(playlist_id, force=True))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/playlists/<playlist_id>/toggle", methods=["POST"])
@login_required
def api_toggle_playlist(playlist_id: str):
    data = request.json or {}
    enabled = bool(data.get("auto_sync", True))
    return jsonify({"ok": storage.set_playlist_auto_sync(playlist_id, enabled), "auto_sync": enabled})


@app.route("/api/playlists/<playlist_id>", methods=["DELETE"])
@login_required
def api_delete_playlist(playlist_id: str):
    return jsonify({"ok": storage.delete_playlist_sync(playlist_id)})


@app.route("/api/library")
@login_required
def api_library():
    flt = request.args.get("filter", "all")
    q = request.args.get("q", "")
    sort = request.args.get("sort", "recent")
    try:
        limit = min(1000, max(10, int(request.args.get("limit", "300"))))
    except ValueError:
        limit = 300
    return jsonify(
        {
            "stats": storage.library_stats(),
            "items": storage.list_library_tracks(platform_filter=flt, query=q, sort=sort, limit=limit),
        }
    )


@app.route("/api/library/queue", methods=["POST"])
@login_required
def api_library_queue():
    data = request.json or {}
    nkey = str(data.get("norm_key", "")).strip()
    row = storage.get_library_track(nkey)
    if not row:
        return jsonify({"ok": False, "error": "Track not found."}), 404
    item_id = storage.enqueue_track(
        source="apple_music" if row["in_apple"] else "webhook",
        track=row["track"],
        artist=row["artist"],
        album=row["album"],
        artwork=row["artwork"],
        dedupe_key=f"lib:{int(time.time() // 30)}:{nkey}",
    )
    if item_id:
        _queue_wakeup.set()
    return jsonify({"ok": True, "queued": bool(item_id)})


@app.route("/api/library/enrich-art", methods=["POST"])
@login_required
def api_library_enrich_art():
    rows = storage.list_library_tracks(platform_filter="all", limit=500)
    missing = [r for r in rows if not r.get("artwork")][:25]
    updated = 0
    for r in missing:
        art = sources.lookup_itunes_artwork(r["artist"], r["track"])
        if art:
            storage.update_library_artwork(r["norm_key"], art)
            updated += 1
    return jsonify({"ok": True, "updated": updated})


@app.route("/api/library/import", methods=["POST"])
@login_required
def api_library_import():
    cfg = storage.get_all_config()
    imported_apple = 0
    imported_spotify = 0
    warnings: list[str] = []

    if storage.has_apple_configured(cfg):
        try:
            am_songs = _apple_client.fetch_library_songs(cfg, max_pages=10)
            imported_apple = storage.upsert_library_tracks(am_songs, "apple_music")
        except Exception as exc:
            warnings.append(f"Apple Music: {exc}")
    else:
        warnings.append("Apple Music not connected")

    if cfg.get("spotify_sp_dc"):
        try:
            sp_songs = _spotify_player.fetch_liked_tracks(max_pages=10)
            for s in sp_songs:
                s["norm_key"] = sources.normalize_scrobble_key(s["artist"], s["track"])
            imported_spotify = storage.upsert_library_tracks(sp_songs, "spotify")
        except Exception as exc:
            warnings.append(f"Spotify: {exc}")
    else:
        warnings.append("Spotify not connected")

    return jsonify(
        {
            "ok": True,
            "imported_apple": imported_apple,
            "imported_spotify": imported_spotify,
            "warnings": warnings,
            "stats": storage.library_stats(),
        }
    )


@app.route("/api/library/import-external", methods=["POST"])
@login_required
def api_library_import_external():
    data = request.json or {}
    platform = str(data.get("platform", "")).strip()
    target = str(data.get("target", "")).strip()
    try:
        if platform == "soundcloud":
            tracks = _soundcloud_client.fetch_user_likes(target)
            count = storage.upsert_library_tracks(tracks, "soundcloud")
            return jsonify({"ok": True, "imported": count, "stats": storage.library_stats()})
        if platform == "ytmusic":
            tracks = _ytmusic_client.fetch_public_playlist(target)
            count = storage.upsert_library_tracks(tracks, "ytmusic")
            return jsonify({"ok": True, "imported": count, "stats": storage.library_stats()})
        return jsonify({"ok": False, "error": "Unsupported platform."}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/library/sync", methods=["POST"])
@login_required
def api_library_sync():
    data = request.json or {}
    direction = str(data.get("direction", "")).strip()
    single_key = str(data.get("norm_key", "")).strip()
    cfg = storage.get_all_config()

    if direction == "to_apple":
        if not storage.has_apple_configured(cfg):
            return jsonify({"ok": False, "error": "Connect Apple Music in Settings first."}), 400
        if single_key:
            row = storage.get_library_track(single_key)
            candidates = [row] if row and not row["in_apple"] else []
        else:
            candidates = storage.list_library_tracks(platform_filter="spotify_only", limit=50)
        if not candidates:
            return jsonify({"ok": True, "synced": 0, "stats": storage.library_stats()})
        try:
            storefront = _apple_client.get_storefront(cfg)
            isrcs = [c["isrc"] for c in candidates if c.get("isrc")]
            isrc_map = _apple_client.lookup_isrc_batch(cfg, storefront, isrcs) if isrcs else {}
            to_add_ids: list[str] = []
            matched_rows: list[tuple[str, str]] = []
            for c in candidates:
                aid = (isrc_map.get(c["isrc"]) if c.get("isrc") else None) or _apple_client.search_catalog_song(
                    cfg, storefront, c["track"], c["artist"]
                )
                if aid:
                    to_add_ids.append(aid)
                    matched_rows.append((c["norm_key"], aid))
            if to_add_ids:
                _apple_client.add_songs_to_library(cfg, to_add_ids)
                for nkey, aid in matched_rows:
                    storage.mark_library_track_platform(nkey, "apple_music", aid)
            return jsonify({"ok": True, "synced": len(matched_rows), "stats": storage.library_stats()})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    if direction == "to_spotify":
        if single_key:
            row = storage.get_library_track(single_key)
            candidates = [row] if row and not row["in_spotify"] else []
        else:
            candidates = storage.list_library_tracks(platform_filter="apple_only", limit=50)
        if not candidates:
            return jsonify({"ok": True, "synced": 0, "stats": storage.library_stats()})
        try:
            to_save_ids: list[str] = []
            matched_rows: list[tuple[str, str]] = []
            for c in candidates:
                match = (_spotify_player.search_by_isrc(c["isrc"]) if c.get("isrc") else None) or _spotify_player.search_track(
                    c["track"], c["artist"]
                )
                if match:
                    to_save_ids.append(match[0])
                    matched_rows.append((c["norm_key"], match[0]))
            if to_save_ids:
                _spotify_player.save_tracks_to_library(to_save_ids)
                for nkey, sid in matched_rows:
                    storage.mark_library_track_platform(nkey, "spotify", sid)
            return jsonify({"ok": True, "synced": len(matched_rows), "stats": storage.library_stats()})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    return jsonify({"ok": False, "error": "direction must be 'to_apple' or 'to_spotify'"}), 400


@app.route("/api/library/export")
@login_required
def api_library_export():
    fmt = request.args.get("format", "json").lower()
    rows = storage.list_library_tracks(platform_filter="all", limit=5000)
    if fmt == "csv":
        buf = io.StringIO()
        fields = ["track", "artist", "album", "isrc", "in_apple", "in_spotify", "apple_id", "spotify_id"]
        writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        return Response(
            buf.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=nowheard-library.csv"},
        )
    return jsonify({"count": len(rows), "items": rows})


def _provided_token() -> str:
    auth_header = request.headers.get("Authorization", "").strip()
    for prefix in ("Bearer ", "Token "):
        if auth_header.startswith(prefix):
            return auth_header[len(prefix):].strip()
    provided = request.args.get("token", "").strip()
    if not provided and request.is_json:
        body = request.get_json(silent=True)
        provided = str(body.get("token", "")).strip() if isinstance(body, dict) else ""
    return provided or str(request.form.get("token", "")).strip()


def _let_in(provided: str, key: str) -> bool:
    space = storage.space_for_token(provided, key)
    if space is None:
        return False
    people.switch(space)
    return True


def _verify_webhook_token() -> bool:
    return _let_in(_provided_token(), "webhook_token")


def _after_dispatch(results: list[dict]) -> None:
    if _handle_results(results):
        _queue_wakeup.set()
    notify_state_change()


def _route_event(st: sources.SourceTrack, source_key: str, cfg: dict) -> list[dict]:
    if st.event == "scrobble":
        return [pipeline.scrobble(st, cfg, _lastfm_client, _listenbrainz_client, _maloja_client)]
    actions = _play_tracker.update(
        source_key,
        [st],
        cfg,
        authoritative=False,
        allow_scrobble=source_key != "plex-webhook",
    )
    return pipeline.run_actions(actions, cfg, _lastfm_client, _listenbrainz_client, _maloja_client)


def _int_field(value, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


@app.route("/api/scrobble", methods=["POST"])
def api_scrobble():
    if not _verify_webhook_token():
        return jsonify({"error": "unauthorized"}), 401

    data = request.get_json(silent=True) or request.form.to_dict() or {}
    track = str(data.get("track", "")).strip()
    artist = str(data.get("artist", "")).strip()
    if not track or not artist:
        return jsonify({"ok": False, "error": "track and artist are required"}), 400

    album = str(data.get("album", "")).strip()
    artwork = str(data.get("artwork", "")).strip()
    source_name = str(data.get("source", "webhook")).strip() or "webhook"
    played_at = _int_field(data.get("timestamp") or data.get("played_at"))
    st = sources.SourceTrack(
        track=track,
        artist=artist,
        album=album,
        artwork=artwork,
        source=source_name,
        dedupe_key=f"wh:{played_at or int(time.time() // 30)}:{artist.lower()}:{track.lower()}",
        duration=_int_field(data.get("duration")),
        played_at=played_at,
    )
    cfg = storage.get_all_config()
    if str(data.get("now_playing", "")).lower() in ("1", "true", "yes"):
        res = pipeline.now_playing(st, cfg, _lastfm_client, _listenbrainz_client, _maloja_client)
    else:
        res = pipeline.scrobble(st, cfg, _lastfm_client, _listenbrainz_client, _maloja_client)
    _after_dispatch([res])
    return jsonify(
        {
            "ok": True,
            "queued": bool(res.get("queued_spotify")),
            "duplicate": bool(res.get("duplicate")),
            "ignored": bool(res.get("ignored")),
            "clients": res.get("clients", {}),
        }
    )


@app.route("/api/webhook/plex", methods=["POST"])
def api_webhook_plex():
    if not _verify_webhook_token():
        return jsonify({"error": "unauthorized"}), 401
    raw = request.form.get("payload")
    try:
        payload = json.loads(raw) if raw else (request.get_json(silent=True) or {})
    except ValueError:
        return jsonify({"ok": False, "error": "invalid payload"}), 400
    cfg = storage.get_all_config()
    st = _plex_client.parse_webhook(payload, user_filter=cfg.get("plex_user", ""))
    if not st:
        return jsonify({"ok": True, "ignored": True})
    results = _route_event(st, "plex-webhook", cfg)
    _after_dispatch(results)
    return jsonify({"ok": True, "event": st.event, "dispatched": len(results)})


@app.route("/api/webhook/jellyfin", methods=["POST"])
def api_webhook_jellyfin():
    if not _verify_webhook_token():
        return jsonify({"error": "unauthorized"}), 401
    payload = request.get_json(silent=True, force=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "invalid payload"}), 400
    cfg = storage.get_all_config()
    st = _jellyfin_client.parse_webhook(payload, user_filter=cfg.get("jellyfin_user", ""))
    if not st:
        return jsonify({"ok": True, "ignored": True})
    results = _route_event(st, "jellyfin-webhook", cfg)
    _after_dispatch(results)
    return jsonify({"ok": True, "event": st.event, "dispatched": len(results)})


@app.route("/api/webhook/webscrobbler", methods=["POST"])
def api_webhook_webscrobbler():
    if not _verify_webhook_token():
        return jsonify({"error": "unauthorized"}), 401
    payload = request.get_json(silent=True) or {}
    st = sources.parse_webscrobbler_webhook(payload)
    if not st:
        return jsonify({"ok": True, "ignored": True})
    cfg = storage.get_all_config()
    if st.event == "play":
        results = [pipeline.now_playing(st, cfg, _lastfm_client, _listenbrainz_client, _maloja_client)]
    else:
        results = [pipeline.scrobble(st, cfg, _lastfm_client, _listenbrainz_client, _maloja_client)]
    _after_dispatch(results)
    return jsonify({"ok": True, "event": st.event, "dispatched": len(results)})


def _lb_listen_to_track(listen: dict, now_playing: bool) -> Optional[sources.SourceTrack]:
    meta = listen.get("track_metadata") or {}
    info = meta.get("additional_info") or {}
    track = str(meta.get("track_name") or "").strip()
    artist = str(meta.get("artist_name") or "").strip()
    if not track or not artist:
        return None
    duration = _int_field(info.get("duration_ms")) // 1000 or _int_field(info.get("duration"))
    played_at = 0 if now_playing else _int_field(listen.get("listened_at"))
    client_name = str(info.get("submission_client") or info.get("media_player") or "").strip().lower()
    source = f"endpoint:{client_name}" if client_name else "endpoint"
    return sources.SourceTrack(
        track=track,
        artist=artist,
        album=str(meta.get("release_name") or "").strip(),
        source=source,
        dedupe_key=f"lbep:{played_at or int(time.time() // 30)}:{artist.lower()}:{track.lower()}",
        isrc=str(info.get("isrc") or "").strip().upper(),
        duration=duration,
        played_at=played_at,
    )


@app.route("/1/validate-token", methods=["GET"])
@app.route("/apis/listenbrainz/1/validate-token", methods=["GET"])
def lb_validate_token():
    if not _verify_webhook_token():
        return jsonify({"code": 200, "message": "Token invalid.", "valid": False}), 200
    return jsonify({"code": 200, "message": "Token valid.", "valid": True, "user_name": storage.username_here() or "nowheard"})


@app.route("/1/submit-listens", methods=["POST"])
@app.route("/apis/listenbrainz/1/submit-listens", methods=["POST"])
def lb_submit_listens():
    if not _verify_webhook_token():
        return jsonify({"code": 401, "error": "Invalid authorization token."}), 401
    body = request.get_json(silent=True, force=True) or {}
    listen_type = str(body.get("listen_type") or "single")
    listens = body.get("payload") or []
    if listen_type not in ("single", "import", "playing_now") or not isinstance(listens, list):
        return jsonify({"code": 400, "error": "Invalid listen_type or payload."}), 400
    if len(listens) > 1000:
        return jsonify({"code": 400, "error": "Too many listens."}), 400
    cfg = storage.get_all_config()
    results: list[dict] = []
    for listen in listens:
        if not isinstance(listen, dict):
            continue
        st = _lb_listen_to_track(listen, listen_type == "playing_now")
        if st is None:
            continue
        if listen_type == "playing_now":
            results.append(pipeline.now_playing(st, cfg, _lastfm_client, _listenbrainz_client, _maloja_client))
        else:
            results.append(
                pipeline.scrobble(
                    st, cfg, _lastfm_client, _listenbrainz_client, _maloja_client,
                    spotify=listen_type == "single",
                )
            )
    _after_dispatch(results)
    return jsonify({"status": "ok"})


def _take_songs(songs: list[sources.SourceTrack], live: bool) -> list[dict]:
    cfg = storage.get_all_config()
    send = pipeline.now_playing if live else pipeline.scrobble
    results = [send(st, cfg, _lastfm_client, _listenbrainz_client, _maloja_client) for st in songs]
    _after_dispatch(results)
    return results


def _love(artist: str, track: str, on: bool, album: str = "", artwork: str = "") -> bool:
    changed = storage.set_loved(artist, track, on, album, artwork)
    cfg = storage.get_all_config()
    if changed and storage.has_lastfm_scrobbler_configured(cfg) and (cfg.get("client_lastfm_enabled") == "1" or cfg.get("apple_to_lastfm") == "1"):
        def tell() -> None:
            try:
                _lastfm_client.love(cfg, artist, track, on)
            except Exception as exc:
                log.warning("Couldn't update loved songs on Last.fm: %s", exc)

        people.thread(tell, "love").start()
    return changed


app.register_blueprint(lastfmapi.build(lambda key: _let_in(key, "webhook_token"), lastfmapi.Methods(_take_songs, _love, _current_listening)))


@app.route("/charts")
@login_required
def charts_page():
    return render_template("charts.html", active_nav="charts")


@app.route("/music/<kind>")
@login_required
def music_page(kind: str):
    if kind not in ("artist", "album", "song"):
        return _error_page(404, "Page Not Found", "There's nothing at this address.")
    return render_template("music.html", active_nav="charts", kind=kind)


CHART_DAYS = {"7d": 7, "30d": 30, "365d": 365}


@app.route("/api/charts/<kind>")
@login_required
def api_charts(kind: str):
    if kind not in ("artist", "album", "song", "loved"):
        return jsonify({"ok": False, "error": "Not found."}), 404
    args = request.args
    limit = max(1, min(200, args.get("limit", 50, type=int)))
    offset = max(0, args.get("offset", 0, type=int))
    query = args.get("q", "")[:200]
    if kind == "loved":
        return jsonify(storage.loved_songs(query, limit, offset))
    days = CHART_DAYS.get(args.get("range", ""), 0)
    data = storage.chart(kind, int(time.time()) - days * 86400 if days else 0, query, limit, offset)
    if kind == "artist":
        _attach_artist_images(data["items"])
    return jsonify(data)


@app.route("/api/music/<kind>")
@login_required
def api_music(kind: str):
    artist, name = request.args.get("artist", "").strip(), request.args.get("name", "").strip()
    found = storage.music_item(kind, artist, name) if kind in ("artist", "album", "song") else None
    if not found:
        return jsonify({"ok": False, "error": "You haven't played this yet."}), 404
    if kind == "artist":
        _attach_artist_images([found])
    return jsonify({"ok": True, "item": found})


@app.route("/api/love", methods=["POST"])
@login_required
def api_love():
    data = request.get_json(silent=True) or {}
    artist, track = (str(data.get(k) or "").strip()[:500] for k in ("artist", "track"))
    if not artist or not track:
        return jsonify({"ok": False, "error": "Choose a song."}), 400
    on = data.get("on") is not False
    _love(artist, track, on, str(data.get("album") or "").strip()[:500], _safe_art_url(str(data.get("artwork") or "")))
    return jsonify({"ok": True, "loved": on})


@app.route("/api/scrobbles")
@login_required
def api_scrobbles():
    try:
        limit = max(1, min(500, int(request.args.get("limit", "100"))))
        offset = max(0, int(request.args.get("offset", "0")))
    except ValueError:
        limit, offset = 100, 0
    return jsonify(
        {
            "items": storage.list_plays(limit=limit, offset=offset),
            "total": storage.plays_count(),
            "active": _play_tracker.active(),
        }
    )


def _period_range(period: str) -> tuple[int, int, str]:
    now = datetime.now().astimezone()
    p = (period or "").strip().lower()
    if p in ("", "30d"):
        return int(time.time()) - 30 * 86400, int(time.time()) + 60, "Last 30 Days"
    if p == "7d":
        return int(time.time()) - 7 * 86400, int(time.time()) + 60, "Last 7 Days"
    if p == "all":
        return 0, int(time.time()) + 60, "All Time"
    try:
        if len(p) == 4:
            y = int(p)
            start = datetime(y, 1, 1, tzinfo=now.tzinfo)
            end = datetime(y + 1, 1, 1, tzinfo=now.tzinfo)
            return int(start.timestamp()), int(end.timestamp()), f"Replay {y}"
        if len(p) == 7:
            y, m = int(p[:4]), int(p[5:7])
            start = datetime(y, m, 1, tzinfo=now.tzinfo)
            end = datetime(y + (m // 12), (m % 12) + 1, 1, tzinfo=now.tzinfo)
            return int(start.timestamp()), int(end.timestamp()), start.strftime("%B %Y")
    except ValueError:
        pass
    return int(time.time()) - 30 * 86400, int(time.time()) + 60, "Last 30 Days"


_ART_PLACEHOLDER = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" fill="#8E8E93" fill-opacity="0.18"/>'
    '<path d="M27 42V24l14-3v16" fill="none" stroke="#8E8E93" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>'
    '<circle cx="23.5" cy="42" r="3.5" fill="#8E8E93"/><circle cx="37.5" cy="37" r="3.5" fill="#8E8E93"/></svg>'
)


@app.route("/api/artwork")
@login_required
def api_artwork():
    artist = request.args.get("artist", "").strip()[:200]
    track = request.args.get("track", "").strip()[:200]
    url = ""
    if artist and track:
        url = discord_rpc.lookup_track_meta(artist, track).get("artwork", "")
        if url:
            storage.backfill_artwork(sources.normalize_scrobble_key(artist, track), url)
    if url:
        resp = redirect(url, code=302)
    else:
        resp = Response(_ART_PLACEHOLDER, mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


_ARTIST_RECHECK_SECONDS = 14 * 86400
_artist_lock = threading.Lock()
_artist_inflight: set[str] = set()
_ALLOWED_ART_HOSTS = ("mzstatic.com", "dzcdn.net", "scdn.co", "lastfm.freetls.fastly.net", "coverartarchive.org")


def _artist_image(name: str) -> str:
    key = storage.artist_key(name)
    if not key:
        return ""
    rec = storage.get_artist_images([name]).get(key)
    if rec and (rec["url"] or time.time() - rec["checked_at"] < _ARTIST_RECHECK_SECONDS):
        return rec["url"]
    with _artist_lock:
        if key in _artist_inflight:
            return ""
        _artist_inflight.add(key)
    try:
        url = sources.lookup_artist_image(name)
        storage.save_artist_image(name, url)
        return url
    finally:
        with _artist_lock:
            _artist_inflight.discard(key)


def _attach_artist_images(items: list[dict]) -> None:
    names = [str(i.get("artist") or "") for i in items if i.get("artist")]
    cached = storage.get_artist_images(names)
    missing = []
    for item in items:
        rec = cached.get(storage.artist_key(str(item.get("artist") or "")))
        item["image"] = (rec or {}).get("url", "")
        if not rec or (not rec["url"] and time.time() - rec["checked_at"] >= _ARTIST_RECHECK_SECONDS):
            missing.append(str(item.get("artist") or ""))
    if missing:
        def _run() -> None:
            for n in missing[:20]:
                _artist_image(n)

        people.thread(_run, "artist-images").start()


def _safe_art_url(url: str) -> str:
    try:
        parsed = urllib.parse.urlparse(url or "")
    except ValueError:
        return ""
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and any(host == h or host.endswith("." + h) for h in _ALLOWED_ART_HOSTS):
        return url
    return ""


def _monogram_svg(name: str) -> str:
    words = [w for w in re.split(r"\s+", re.sub(r"[^\w\s]", " ", name or "")) if w]
    if words and words[0].lower() == "the" and len(words) > 1:
        words = words[1:]
    letters = "".join(w[0] for w in words[:2]).upper() or "♪"
    if words and not words[0][0].isascii():
        letters = words[0][0]
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">'
        '<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#A5ABB8"/>'
        '<stop offset="1" stop-color="#858994"/></linearGradient></defs><rect width="200" height="200" fill="url(#g)"/>'
        '<text x="100" y="100" dy=".35em" text-anchor="middle" fill="#fff" font-size="82" font-weight="600" '
        'font-family="-apple-system,BlinkMacSystemFont,Helvetica Neue,sans-serif">' + html.escape(letters) + "</text></svg>"
    )


@app.route("/api/artist-image")
@login_required
def api_artist_image():
    name = request.args.get("name", "").strip()[:200]
    url = _artist_image(name) if name else ""
    if not url:
        url = _safe_art_url(request.args.get("fallback", "").strip())
    if url:
        resp = redirect(url, code=302)
        resp.headers["Cache-Control"] = "private, max-age=86400"
        return resp
    resp = Response(_monogram_svg(name), mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


@app.route("/api/preview")
@login_required
def api_preview():
    artist = request.args.get("artist", "").strip()[:200]
    track = request.args.get("track", "").strip()[:200]
    if not artist or not track:
        return jsonify({"ok": False, "url": ""}), 400
    meta = discord_rpc.lookup_track_meta(artist, track)
    url = str(meta.get("preview") or "")
    host = (urllib.parse.urlparse(url).hostname or "").lower() if url.startswith("https://") else ""
    if not (host == "itunes.apple.com" or host.endswith(".itunes.apple.com") or host.endswith(".mzstatic.com")):
        url = ""
    return jsonify({"ok": bool(url), "url": url, "artwork": meta.get("artwork", "")})


@app.route("/api/summary")
@login_required
def api_summary():
    now = int(time.time())
    midnight = int(datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    today = storage.replay_stats(midnight, now + 60, limit=1)
    week = storage.replay_stats(now - 7 * 86400, now + 60, limit=1)
    cfg = storage.get_all_config()
    return jsonify(
        {
            "today_plays": today["plays"],
            "today_minutes": today["minutes"],
            "week_minutes": week["minutes"],
            "week_plays": week["plays"],
            "total": storage.plays_count(),
            "dlq": storage.dlq_count(),
            "recent": storage.recent_plays(12),
            "clients": _enabled_clients(cfg),
            "spotify_enabled": bool(cfg.get("spotify_sp_dc")) and cfg.get("client_spotify_enabled", "1") != "0",
            "setup_completed": storage.get_config("setup_completed") == "1",
            "sources_active": [name for name, _ in _active_pollers(cfg)],
        }
    )


@app.route("/replay")
@login_required
def replay_page():
    return render_template("replay.html", active_nav="replay")


@app.route("/api/replay")
@login_required
def api_replay():
    start, end, label = _period_range(request.args.get("period", "30d"))
    data = storage.replay_stats(start, end, limit=10)
    _attach_artist_images(data.get("top_artists") or [])
    data["label"] = label
    data["period"] = request.args.get("period", "30d")
    data["periods"] = storage.replay_periods()
    return jsonify(data)


@app.route("/scrobbles")
@login_required
def scrobbles_page():
    return render_template("scrobbles.html", active_nav="scrobbles")


@app.route("/api/scrobbles/search")
@login_required
def api_scrobbles_search():
    try:
        limit = max(1, min(200, int(request.args.get("limit", "50"))))
        offset = max(0, int(request.args.get("offset", "0")))
    except ValueError:
        limit, offset = 50, 0
    items, total = storage.search_plays(request.args.get("q", ""), limit=limit, offset=offset)
    return jsonify({"items": items, "total": total, "clients": _enabled_clients(storage.get_all_config())})


def _enabled_clients(cfg: dict) -> list[str]:
    return [c for c in pipeline.SCROBBLE_CLIENTS if c in pipeline._targets("", cfg)]


@app.route("/api/scrobbles/<int:play_id>", methods=["PATCH"])
@login_required
def api_scrobble_edit(play_id: int):
    play = storage.get_play(play_id)
    if not play:
        return jsonify({"ok": False, "error": "Scrobble not found."}), 404
    data = request.get_json(silent=True) or {}
    track = str(data.get("track", play["track"])).strip()
    artist = str(data.get("artist", play["artist"])).strip()
    album = str(data.get("album", play.get("album") or "")).strip()
    played_at = _int_field(data.get("played_at"), int(play["played_at"]))
    if not track or not artist or played_at <= 0:
        return jsonify({"ok": False, "error": "Track, artist, and time are required."}), 400
    storage.update_play(play_id, track, artist, album, played_at, sources.normalize_scrobble_key(artist, track))
    notify_state_change()
    return jsonify({"ok": True, "item": storage.get_play(play_id)})


@app.route("/api/scrobbles/<int:play_id>", methods=["DELETE"])
@login_required
def api_scrobble_delete(play_id: int):
    ok = storage.delete_play(play_id)
    notify_state_change()
    return jsonify({"ok": ok})


@app.route("/api/scrobbles/<int:play_id>/resend", methods=["POST"])
@login_required
def api_scrobble_resend(play_id: int):
    play = storage.get_play(play_id)
    if not play:
        return jsonify({"ok": False, "error": "Scrobble not found."}), 404
    cfg = storage.get_all_config()
    wanted = (request.get_json(silent=True) or {}).get("clients") or _enabled_clients(cfg)
    if not wanted:
        return jsonify({"ok": False, "error": "No scrobble services are connected."}), 400
    statuses = pipeline.resend_play(play, list(wanted), cfg, _lastfm_client, _listenbrainz_client, _maloja_client)
    notify_state_change()
    return jsonify({"ok": True, "clients": statuses})


@app.route("/move")
@login_required
def move_page():
    return render_template("move.html", active_nav="scrobbles")


def _import_reply(work):
    try:
        out = work() or {}
    except importer.Busy as exc:
        return jsonify({"ok": False, "error": str(exc)}), 409
    except (importer.ImportProblem, importer.importfiles.ImportFileError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except requests.RequestException:
        return jsonify({"ok": False, "error": "Couldn't reach that service. Check your connection and try again."}), 502
    notify_state_change()
    return jsonify({"ok": True, **out})


@app.route("/api/import", methods=["GET"])
@login_required
def api_import_status():
    jobs = [importer.public(j) for j in storage.list_imports()]
    return jsonify({"items": jobs, "plays": storage.plays_count()})


@app.route("/api/import", methods=["POST"])
@login_required
def api_import_start():
    data = request.get_json(silent=True) or {}
    kind = str(data.get("source", "")).strip().lower()
    cfg = storage.get_all_config()
    if kind not in importer.ONLINE:
        return jsonify({"ok": False, "error": "Choose Last.fm or ListenBrainz."}), 400
    user = str(data.get("username") or cfg.get(f"{kind}_username") or "").strip()
    if not user:
        return jsonify({"ok": False, "error": "Enter your username first."}), 400
    base_url = ""
    if kind == "lastfm":
        secret = str(data.get("api_key") or cfg.get("lastfm_api_key") or "").strip()
        if not secret:
            return jsonify({"ok": False, "error": "Enter a Last.fm API key, or choose a file instead."}), 400
    else:
        secret = cfg.get("listenbrainz_token", "")
        base_url = cfg.get("listenbrainz_url", "")
    if data.get("preview"):
        return _import_reply(lambda: {"plays": importer.preview_online(kind, user, secret, base_url)})
    return _import_reply(lambda: {"id": importer.start_online(kind, user, secret, base_url)})


@app.route("/api/import/upload", methods=["POST"])
@login_required
def api_import_upload():
    try:
        files = request.files.getlist("files")
    except RequestEntityTooLarge:
        return jsonify({"ok": False, "error": "That file is over 1 GB, which is too large to import."}), 413
    return _import_reply(lambda: {"id": importer.add_files(files)["id"]})


@app.route("/api/import/stop", methods=["POST"])
@login_required
def api_import_stop():
    importer.stop()
    return jsonify({"ok": True})


@app.route("/api/import/<int:import_id>/start", methods=["POST"])
@login_required
def api_import_resume(import_id: int):
    return _import_reply(lambda: importer.start(import_id))


@app.route("/api/import/<int:import_id>/columns", methods=["POST"])
@login_required
def api_import_columns(import_id: int):
    data = request.get_json(silent=True) or {}
    raw = data.get("columns")
    columns = None
    if isinstance(raw, dict):
        columns = {k: v for k, v in raw.items() if k in importer.importfiles.COLUMN_NAMES and type(v) is int and 0 <= v < 200}
        if not all(k in columns for k in ("track", "artist", "time")):
            return jsonify({"ok": False, "error": "Choose the song, artist, and date columns."}), 400
    zone = str(data.get("zone") or "")[:60]
    return _import_reply(lambda: importer.rescan(import_id, columns, bool(data.get("header")), zone))


@app.route("/api/import/<int:import_id>/undo", methods=["POST"])
@login_required
def api_import_undo(import_id: int):
    return _import_reply(lambda: {"removed": importer.undo(import_id)})


@app.route("/api/import/<int:import_id>", methods=["DELETE"])
@login_required
def api_import_discard(import_id: int):
    return _import_reply(lambda: importer.discard(import_id))


def _transfer_reply(work):
    try:
        out = work()
    except transfer.Busy as exc:
        return jsonify({"ok": False, "error": str(exc)}), 409
    except (transfer.Problem, transfer.ServiceProblem, transfer.transferfiles.ListProblem) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except transfer.SlowDown as slow:
        return jsonify({"ok": False, "error": f"{slow.service} asked for a short break. Try again in a few minutes."}), 429
    except requests.RequestException:
        return jsonify({"ok": False, "error": "Couldn't reach that service. Check your connection and try again."}), 502
    return jsonify({"ok": True, **(out or {})})


@app.route("/transfer")
@login_required
def transfer_page():
    return render_template("transfer.html", active_nav="transfer", tidal_back=_tidal_back(), tidal_client_id=storage.get_config("tidal_client_id"))


@app.route("/api/transfer", methods=["GET"])
@login_required
def api_transfer_home():
    return _transfer_reply(lambda: {"services": transfer.catalog(), "items": transfer.recent()})


@app.route("/api/transfer", methods=["POST"])
@login_required
def api_transfer_create():
    data = request.get_json(silent=True) or {}
    dest = str(data.get("dest") or "")

    def work():
        if data.get("link"):
            source, ref = transfer.find_link(str(data["link"])[:500])
            return {"id": transfer.create(source, dest, [{"id": ref, "name": "Playlist"}])}
        if data.get("text") is not None:
            return {"id": transfer.create_from_text(dest, str(data["text"]), str(data.get("name") or ""))}
        if isinstance(data.get("soundcloud"), dict):
            return {"id": transfer.create_from_soundcloud(dest, data["soundcloud"], str(data.get("likes_to") or "playlist"))}
        raw = data.get("lists")
        lists = [x for x in raw if isinstance(x, dict) and x.get("id")][:500] if isinstance(raw, list) else []
        return {"id": transfer.create(str(data.get("source") or ""), dest, lists, str(data.get("likes_to") or "likes"))}

    return _transfer_reply(work)


@app.route("/api/transfer/connect/ytmusic", methods=["POST"])
@login_required
def api_transfer_connect_youtube():
    raw = str((request.get_json(silent=True) or {}).get("sign_in") or "")[:50_000]
    return _transfer_reply(lambda: {"account": transfer.service("ytmusic").sign_in(raw)})


@app.route("/api/transfer/connect/tidal", methods=["POST"])
@login_required
def api_transfer_connect_tidal():
    client_id = str((request.get_json(silent=True) or {}).get("client_id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", client_id):
        return jsonify({"ok": False, "error": "Paste the Client ID from your TIDAL app."}), 400
    storage.set_config("tidal_client_id", client_id)
    address, verifier, state = transfer.service("tidal").sign_in_address(_tidal_back())
    session["tidal"] = [verifier, state]
    return jsonify({"ok": True, "address": address})


def _tidal_back() -> str:
    return f"{request.host_url.rstrip('/')}/api/tidal/callback"


@app.route("/api/tidal/callback")
@login_required
def api_tidal_callback():
    verifier, state = session.pop("tidal", None) or ("", "")
    code = request.args.get("code", "")
    if not code or not state or not hmac.compare_digest(state.encode(), request.args.get("state", "").encode()):
        return redirect(url_for("transfer_page", problem="tidal"))
    try:
        transfer.service("tidal").finish_sign_in(code, verifier, _tidal_back())
    except (transfer.ServiceProblem, transfer.SlowDown, requests.RequestException) as exc:
        log.warning("TIDAL sign-in failed: %s", exc)
        return redirect(url_for("transfer_page", problem="tidal"))
    return redirect(url_for("transfer_page", connected="tidal"))


@app.route("/api/transfer/connect/<key>", methods=["DELETE"])
@login_required
def api_transfer_disconnect(key: str):
    if key not in ("ytmusic", "tidal"):
        return jsonify({"ok": False, "error": "Not found."}), 404
    transfer.service(key).sign_out()
    return jsonify({"ok": True})


@app.route("/api/transfer/<int:transfer_id>/sync", methods=["POST"])
@login_required
def api_transfer_sync(transfer_id: int):
    data = request.get_json(silent=True) or {}
    if "on" in data:
        return _transfer_reply(lambda: transfer.set_sync(transfer_id, bool(data["on"])))
    return _transfer_reply(lambda: transfer.sync_now(transfer_id))


@app.route("/api/transfer/lists/<key>")
@login_required
def api_transfer_lists(key: str):
    return _transfer_reply(lambda: {"items": transfer.source_lists(key)})


@app.route("/api/transfer/<int:transfer_id>", methods=["GET", "DELETE"])
@login_required
def api_transfer_one(transfer_id: int):
    if request.method == "DELETE":
        return _transfer_reply(lambda: transfer.delete(transfer_id))
    return _transfer_reply(lambda: {"item": transfer.public(transfer_id)})


@app.route("/api/transfer/<int:transfer_id>/songs")
@login_required
def api_transfer_songs(transfer_id: int):
    args = request.args
    return _transfer_reply(lambda: transfer.songs(transfer_id, args.get("state", ""), args.get("offset", 0, type=int), args.get("limit", 50, type=int)))


@app.route("/api/transfer/<int:transfer_id>/songs/<int:song_id>", methods=["POST"])
@login_required
def api_transfer_decide(transfer_id: int, song_id: int):
    data = request.get_json(silent=True) or {}
    return _transfer_reply(lambda: {"counts": transfer.decide(transfer_id, song_id, str(data.get("action") or ""), data.get("choice"))})


@app.route("/api/transfer/<int:transfer_id>/all", methods=["POST"])
@login_required
def api_transfer_decide_all(transfer_id: int):
    data = request.get_json(silent=True) or {}
    return _transfer_reply(lambda: {"counts": transfer.decide_all(transfer_id, str(data.get("action") or ""), str(data.get("state") or ""))})


@app.route("/api/transfer/<int:transfer_id>/search")
@login_required
def api_transfer_search(transfer_id: int):
    return _transfer_reply(lambda: {"items": transfer.search(transfer_id, request.args.get("q", ""))})


@app.route("/api/transfer/<int:transfer_id>/lists/<int:list_id>", methods=["POST"])
@login_required
def api_transfer_rename(transfer_id: int, list_id: int):
    data = request.get_json(silent=True) or {}
    return _transfer_reply(lambda: transfer.rename(transfer_id, list_id, str(data.get("name") or "")))


@app.route("/api/transfer/<int:transfer_id>/<action>", methods=["POST"])
@login_required
def api_transfer_action(transfer_id: int, action: str):
    if action == "stop":
        transfer.stop()
        return jsonify({"ok": True})
    work = {"add": transfer.start_adding, "resume": transfer.resume}.get(action)
    if not work:
        return jsonify({"ok": False, "error": "Not found."}), 404
    return _transfer_reply(lambda: work(transfer_id))


@app.route("/api/transfer/<int:transfer_id>/file")
@login_required
def api_transfer_file(transfer_id: int):
    left_out = request.args.get("only") == "left-out"
    try:
        body = transfer.export(transfer_id, left_out)
    except transfer.Problem as exc:
        return jsonify({"ok": False, "error": str(exc)}), 404
    name = "nowheard-songs-left-out.csv" if left_out else "nowheard-songs.csv"
    return Response(body, content_type="text/csv; charset=utf-8", headers={"Content-Disposition": f"attachment; filename={name}", "Cache-Control": "no-store"})


@app.route("/setup")
@login_required
def setup_page():
    return render_template("setup.html", active_nav="setup")


def _shared_state() -> dict:
    if people.is_main():
        return {}
    return {
        kind: {"ready": _shared_ready(kind), "account": storage.shared_server(kind).get(f"{kind}_user", "")}
        for kind in SHARED_NAMES
    }


def _last_received() -> dict[str, str]:
    stats = storage.list_endpoint_stats()
    return {name: str(stats.get(f"source:{source}", {}).get("last_event") or "") for name, source in (("plex", "plex"), ("jellyfin", "jellyfin"), ("apps", "endpoint"))}


@app.route("/api/setup/state")
@login_required
def api_setup_state():
    cfg = storage.get_all_config()
    health = storage.get_token_health()
    base_url = request.host_url.rstrip("/")
    return jsonify(
        {
            "sources": {
                "apple_music": storage.has_apple_configured(cfg),
                "lastfm": storage.has_lastfm_configured(cfg),
                "listenbrainz": storage.has_listenbrainz_configured(cfg),
                "plex": storage.has_plex_configured(cfg),
                "jellyfin": storage.has_jellyfin_configured(cfg),
                "subsonic": storage.has_subsonic_configured(cfg),
                "ytmusic": storage.has_ytmusic_configured(cfg) or _reads_in_browser(),
                "spotify": storage.has_spotify_listen_configured(cfg),
            },
            "clients": {
                "lastfm": storage.has_lastfm_scrobbler_configured(cfg) and cfg.get("client_lastfm_enabled") == "1",
                "listenbrainz": bool(cfg.get("listenbrainz_token")) and cfg.get("client_listenbrainz_enabled") == "1",
                "maloja": storage.has_maloja_configured(cfg) and cfg.get("client_maloja_enabled") == "1",
                "spotify": bool(cfg.get("spotify_sp_dc")) and cfg.get("client_spotify_enabled", "1") != "0",
            },
            "discord": {
                "enabled": cfg.get("discord_rpc_enabled") == "1",
                "client_id": cfg.get("discord_client_id", ""),
                "has_default": bool(discord_rpc.DEFAULT_CLIENT_ID),
            },
            "values": {
                "lastfm_username": cfg.get("lastfm_username", ""),
                "lastfm_api_key_set": bool(cfg.get("lastfm_api_key")),
                "lastfm_shared": not people.is_main() and not storage.own_value("lastfm_api_key") and bool(cfg.get("lastfm_api_key") and cfg.get("lastfm_api_secret")),
                "listenbrainz_username": cfg.get("listenbrainz_username", ""),
                "listenbrainz_url": cfg.get("listenbrainz_url", ""),
                "plex_url": storage.own_value("plex_url") if not people.is_main() else cfg.get("plex_url", ""),
                "jellyfin_url": storage.own_value("jellyfin_url") if not people.is_main() else cfg.get("jellyfin_url", ""),
                "subsonic_url": cfg.get("subsonic_url", ""),
                "subsonic_user": cfg.get("subsonic_user", ""),
                "maloja_url": cfg.get("maloja_url", ""),
                "apple_auth_server": cfg.get("apple_auth_server", ""),
                "source_mode": cfg.get("source_mode", "apple_music"),
            },
            "health": health,
            "shared": _shared_state(),
            "hosted": hosted.on(),
            "youtube_browser": _reads_in_browser(),
            "received": _last_received(),
            "spotify_listen": {
                "back": _spotify_back(),
                "account": storage.get_config("spotify_listen_account"),
                "shared_app": not people.is_main() and not storage.own_value("spotify_client_id") and bool(cfg.get("spotify_client_id")),
                "has_app": bool(cfg.get("spotify_client_id")),
            },
            "endpoint": {"url": base_url, "token": cfg.get("webhook_token", ""), "username": storage.username_here()},
            "lastfm_callback": f"{base_url}/api/lastfm/callback",
            "completed": storage.get_config("setup_completed") == "1",
        }
    )


@app.route("/api/setup/save", methods=["POST"])
@login_required
def api_setup_save():
    data = request.get_json(silent=True) or {}
    if problem := _address_problem(data):
        return jsonify({"ok": False, "error": problem}), 400
    allowed = {
        "source_mode", "apple_mode", "apple_auth_server", "apple_user_token",
        "lastfm_username", "lastfm_api_key", "lastfm_api_secret",
        "listenbrainz_username", "listenbrainz_token", "listenbrainz_url",
        "plex_url", "plex_token", "plex_user", "jellyfin_url", "jellyfin_api_key", "jellyfin_user",
        "subsonic_url", "subsonic_user", "subsonic_password", "maloja_url", "maloja_api_key",
        "spotify_sp_dc", "discord_client_id",
    }
    flags = {
        "client_lastfm_enabled", "client_listenbrainz_enabled", "client_maloja_enabled",
        "client_spotify_enabled", "discord_rpc_enabled", "setup_completed",
        "plex_enabled", "jellyfin_enabled", "subsonic_enabled", "maloja_enabled",
    }
    for key, value in data.items():
        if key in allowed:
            val = str(value or "").strip()
            if val or key in ("discord_client_id", "listenbrainz_url"):
                _save_own(key, val)
        elif key in flags:
            _save_own(key, "1" if value in (True, "1", 1, "true", "on") else "0")
    signal_restart()
    return jsonify({"ok": True})


def _spotify_back() -> str:
    own = f"{request.host_url.rstrip('/')}/api/spotify/callback"
    return own if request.is_secure or request.host.startswith(("127.0.0.1:", "[::1]:")) else spotlisten.RELAY


@app.route("/api/spotify/connect", methods=["POST"])
@login_required
def api_spotify_connect():
    client = str((request.get_json(silent=True) or {}).get("client_id") or "").strip()
    if client and not re.fullmatch(r"[0-9a-f]{32}", client):
        return jsonify({"ok": False, "error": "That doesn't look like a Client ID. It's 32 letters and numbers, from your Spotify app's settings."}), 400
    if client and client != storage.get_config("spotify_client_id"):
        _save_own("spotify_client_id", client)
        storage.set_config("spotify_client_secret", "")
    client = storage.get_config("spotify_client_id")
    if not client:
        return jsonify({"ok": False, "error": "Paste your Client ID first."}), 400
    home = f"{request.host_url.rstrip('/')}/api/spotify/callback"
    address, session["spotify"] = _spotify_listener.address(client, _spotify_back(), home)
    return jsonify({"ok": True, "url": address})


@app.route("/api/spotify/callback")
@login_required
def api_spotify_callback():
    started = session.pop("spotify", None) or {}
    if not started or not hmac.compare_digest(str(started.get("state")).encode(), request.args.get("state", "").encode()):
        problem = "That sign-in was interrupted. Try again."
    elif not request.args.get("code"):
        problem = "Spotify sign-in was cancelled."
    else:
        try:
            _spotify_listener.finish(request.args["code"], started)
        except (spotlisten.Problem, requests.RequestException, KeyError, ValueError) as exc:
            log.warning("Spotify sign-in failed: %s", exc)
            problem = str(exc) if isinstance(exc, spotlisten.Problem) else "Couldn't reach Spotify. Try again."
        else:
            storage.set_token_health("spotify_listen", True, "Connected")
            signal_restart()
            return redirect(url_for("setup_page", spotify="connected") + "#connect")
    return redirect(url_for("setup_page", spotify_problem=problem) + "#connect")


@app.route("/api/spotify/listening", methods=["POST", "DELETE"])
@login_required
def api_spotify_listening():
    if request.method == "DELETE":
        _spotify_listener.sign_out()
        signal_restart()
        return jsonify({"ok": True})
    on = (request.get_json(silent=True) or {}).get("on") is True
    if on and not storage.get_config("spotify_listen_tokens"):
        return jsonify({"ok": False, "error": "Connect Spotify in the Setup Guide first."}), 400
    _spotify_listener.turn(on)
    signal_restart()
    return jsonify({"ok": True})


@app.route("/api/ytmusic/connect", methods=["POST"])
@login_required
def api_ytmusic_connect():
    raw = str((request.get_json(silent=True) or {}).get("sign_in") or "")[:50_000]
    youtube = transfer.service("ytmusic")

    def work():
        account = youtube.sign_in(raw)
        recent = [ytlisten.entry(r) for r in youtube.history()[1][:1]]
        _ytmusic_scrobbling(True)
        return {"account": account, "latest": f"{recent[0]['title']} by {recent[0]['artist']}" if recent else ""}

    return _transfer_reply(work)


@app.route("/api/ytmusic/scrobbling", methods=["POST"])
@login_required
def api_ytmusic_scrobbling():
    on = (request.get_json(silent=True) or {}).get("on") is True
    if on and not transfer.service("ytmusic").connected():
        return jsonify({"ok": False, "error": "Connect YouTube Music in the Setup Guide first."}), 400
    _ytmusic_scrobbling(on)
    return jsonify({"ok": True})


def _reads_in_browser() -> bool:
    return storage.get_config("ytmusic_reader") == "1"


def _quiet_browser() -> str:
    quiet = time.time() - _ytmusic_listener.last_read()
    if quiet < 86400:
        return ""
    days = int(quiet // 86400)
    return f"Your browser last checked in {days} {'day' if days == 1 else 'days'} ago. Open it to catch up."


def _stop_reading_in_browser() -> None:
    if _reads_in_browser():
        _ytmusic_listener.forget()
    storage.set_config("ytmusic_reader", "0")


def _drop_extension() -> None:
    _stop_reading_in_browser()
    storage.set_config("extension_token", "")


@app.route("/api/extension/connect", methods=["POST"])
@login_required
def api_extension_connect():
    token = storage.get_config("extension_token")
    if not token:
        token = secrets.token_hex(24)
        storage.set_config("extension_token", token)
    return jsonify({"ok": True, "token": token, "address": request.host_url.rstrip("/"), "name": storage.username_here()})


@app.route("/api/extension/disconnect", methods=["POST"])
@login_required
def api_extension_disconnect():
    if (request.get_json(silent=True) or {}).get("only") == "ytmusic":
        _stop_reading_in_browser()
    else:
        _drop_extension()
    return jsonify({"ok": True})


@app.route("/api/extension/leave", methods=["POST"])
def api_extension_leave():
    if not _let_in(_provided_token(), "extension_token"):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    if (request.get_json(silent=True) or {}).get("only") == "ytmusic":
        _stop_reading_in_browser()
    else:
        _drop_extension()
    return jsonify({"ok": True})


@app.route("/api/extension/ytmusic", methods=["POST"])
def api_extension_ytmusic():
    if not _let_in(_provided_token(), "extension_token"):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    account = str(data.get("account") or "")
    same = data.get("same") is True
    if not re.fullmatch(r"[0-9a-f]{64}", account) or not (same or isinstance(data.get("songs"), list)):
        return jsonify({"ok": False, "error": "account and songs are required"}), 400
    if not _reads_in_browser():
        if data.get("start") is not True:
            return jsonify({"ok": False, "error": "off"}), 410
        _ytmusic_listener.forget()
        storage.set_config("ytmusic_scrobble", "0")
        storage.set_config("ytmusic_reader", "1")
        storage.record_endpoint_stat("source", "ytmusic", status="active", detail="Connected")
        signal_restart()
    cfg = storage.get_all_config()
    results, play, show = _ytmusic_outlets(cfg)
    midnight = data.get("midnight")
    try:
        kept, wait = _ytmusic_listener.receive(
            f"browser:{account}", None if same else ytlisten.from_browser(data["songs"]), midnight if isinstance(midnight, int) else None,
            data.get("switch") is True, cfg, play, show,
        )
    except ytlisten.OtherAccount:
        return jsonify({"ok": False, "error": "other account"}), 409
    storage.set_token_health("ytmusic", True, "Connected")
    if results:
        _after_dispatch(results)
    return jsonify({"ok": True, "kept": kept, "next": round(wait), "added": sum(1 for r in results if r.get("play_id"))})


_WEB_SITES = {"spotify": "Spotify", "soundcloud": "SoundCloud", "apple": "Apple Music", "tidal": "TIDAL", "deezer": "Deezer", "bandcamp": "Bandcamp", "youtube": "YouTube"}
_SHORTEST_WEB_SONG = 35


def _web_song(play: dict) -> Optional[sources.SourceTrack]:
    def text(key: str, most: int = 300) -> str:
        value = play.get(key)
        return value.strip()[:most] if isinstance(value, str) else ""

    def number(key: str) -> int:
        value = play.get(key)
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 2**40 else 0

    site, track, artist, cover = text("site"), text("title"), text("artist"), text("cover", 600)
    if site in ("youtube", "soundcloud"):
        uploader = re.sub(r"(?:VEVO|\s+-\s+Topic)$", "", artist).strip()
        artist, track = transferfiles.tidy(track, "", uploader)
    seconds, now = number("seconds"), int(time.time())
    if site not in _WEB_SITES or not track or not artist or 0 < seconds < _SHORTEST_WEB_SONG or seconds > 86400:
        return None
    started = number("started")
    if not now - 14 * 86400 < started <= now + 60:
        started = now
    started = min(started, now)
    return sources.SourceTrack(
        track=track, artist=artist, album=text("album"), artwork=cover if cover.startswith("https://") else "", source=f"web:{site}",
        dedupe_key=f"web:{started}:{artist.lower()}:{track.lower()}", duration=seconds, played_at=started,
    )


@app.route("/api/extension/web", methods=["POST"])
def api_extension_web():
    if not _let_in(_provided_token(), "extension_token"):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data = request.get_json(silent=True)
    plays = data.get("plays") if isinstance(data, dict) else None
    if not isinstance(plays, list) or len(plays) > 50:
        return jsonify({"ok": False, "error": "plays are required"}), 400
    cfg = storage.get_all_config()
    results = []
    for play in plays:
        st = _web_song(play) if isinstance(play, dict) else None
        if st is None:
            continue
        send = pipeline.now_playing if play.get("event") == "playing" else pipeline.scrobble
        if send is pipeline.now_playing:
            st = replace(st, position=float(max(0, time.time() - st.played_at)))
        results.append(send(st, cfg, _lastfm_client, _listenbrainz_client, _maloja_client))
    if results:
        _after_dispatch(results)
    return jsonify({"ok": True, "added": sum(1 for r in results if r.get("play_id")), "rule": pipeline.listen_rule(cfg)})


def _ytmusic_scrobbling(on: bool) -> None:
    if on:
        _stop_reading_in_browser()
    if on and storage.get_config("ytmusic_scrobble") != "1":
        _ytmusic_listener.forget()
    _ytmusic_listener.wake()
    storage.set_token_health("ytmusic", True, "Connected")
    storage.set_config("ytmusic_scrobble", "1" if on else "0")
    signal_restart()


@app.route("/api/pipeline/overview")
@login_required
def api_pipeline_overview():
    cfg = storage.get_all_config()
    stats = storage.list_endpoint_stats()
    base_url = request.host_url.rstrip("/")
    wh_tok = cfg.get("webhook_token", "")
    youtube_health = storage.get_token_health().get("ytmusic", {})
    spotify_health = storage.get_token_health().get("spotify_listen", {})

    def _stat(kind: str, name: str) -> dict:
        return stats.get(f"{kind}:{name}", {})

    sources_list = [
        {
            "id": "apple_music",
            "name": "Apple Music",
            "mode": "poll",
            "configured": storage.has_apple_configured(cfg),
            "enabled": cfg.get("source_mode", "apple_music") in ("apple_music", "both", "all"),
            "stat": _stat("source", "apple_music"),
        },
        {
            "id": "spotify",
            "name": "Spotify",
            "mode": "poll",
            "configured": bool(cfg.get("spotify_listen_tokens")),
            "enabled": cfg.get("spotify_listen") == "1",
            "stat": _stat("source", "spotify"),
            "note": "" if spotify_health.get("ok", True) or not storage.has_spotify_listen_configured(cfg) else spotify_health.get("message", ""),
        },
        {
            "id": "ytmusic",
            "name": "YouTube Music",
            "mode": "poll",
            "configured": bool(cfg.get("ytmusic_cookie")) or _reads_in_browser(),
            "enabled": cfg.get("ytmusic_scrobble") == "1" or _reads_in_browser(),
            "browser": _reads_in_browser(),
            "stat": _stat("source", "ytmusic"),
            "note": _quiet_browser() if _reads_in_browser() else "" if youtube_health.get("ok", True) or not storage.has_ytmusic_configured(cfg) else youtube_health.get("message", ""),
        },
        {
            "id": "plex",
            "name": "Plex",
            "mode": "poll + webhook",
            "configured": bool(cfg.get("plex_url") and cfg.get("plex_token")),
            "enabled": cfg.get("plex_enabled") == "1",
            "stat": _stat("source", "plex"),
        },
        {
            "id": "jellyfin",
            "name": "Jellyfin",
            "mode": "poll + webhook",
            "configured": bool(cfg.get("jellyfin_url") and cfg.get("jellyfin_api_key")),
            "enabled": cfg.get("jellyfin_enabled") == "1",
            "stat": _stat("source", "jellyfin"),
        },
        {
            "id": "subsonic",
            "name": "Navidrome",
            "mode": "poll",
            "configured": bool(cfg.get("subsonic_url") and cfg.get("subsonic_user") and cfg.get("subsonic_password")),
            "enabled": cfg.get("subsonic_enabled") == "1",
            "stat": _stat("source", "subsonic"),
        },
        {
            "id": "lastfm",
            "name": "Last.fm",
            "mode": "poll",
            "configured": storage.has_lastfm_configured(cfg),
            "enabled": cfg.get("source_mode", "apple_music") in ("lastfm", "both", "all"),
            "stat": _stat("source", "lastfm"),
        },
        {
            "id": "listenbrainz",
            "name": "ListenBrainz",
            "mode": "poll",
            "configured": storage.has_listenbrainz_configured(cfg),
            "enabled": cfg.get("source_mode", "apple_music") in ("listenbrainz", "both", "all"),
            "stat": _stat("source", "listenbrainz"),
        },
        {
            "id": "web",
            "name": "Web Players",
            "mode": "webhook",
            "configured": bool(storage.get_config("extension_token") and _stat("source", "web")),
            "enabled": True,
            "stat": _stat("source", "web"),
        },
        {
            "id": "webscrobbler",
            "name": "Web Scrobbler",
            "mode": "webhook",
            "configured": bool(wh_tok),
            "enabled": True,
            "stat": _stat("source", "webscrobbler"),
        },
        {
            "id": "webhook",
            "name": "Shortcuts & Scripts",
            "mode": "webhook",
            "configured": bool(wh_tok),
            "enabled": True,
            "stat": _stat("source", "webhook"),
        },
    ]

    clients_list = [
        {
            "id": "spotify",
            "name": "Spotify",
            "configured": bool(cfg.get("spotify_sp_dc")),
            "enabled": cfg.get("client_spotify_enabled", "1") != "0",
            "stat": _stat("client", "spotify"),
        },
        {
            "id": "lastfm",
            "name": "Last.fm",
            "configured": storage.has_lastfm_scrobbler_configured(cfg),
            "enabled": cfg.get("client_lastfm_enabled") == "1" or cfg.get("apple_to_lastfm") == "1",
            "stat": _stat("client", "lastfm"),
        },
        {
            "id": "listenbrainz",
            "name": "ListenBrainz",
            "configured": bool(cfg.get("listenbrainz_token")),
            "enabled": cfg.get("client_listenbrainz_enabled") == "1" or cfg.get("apple_to_listenbrainz") == "1",
            "stat": _stat("client", "listenbrainz"),
        },
        {
            "id": "maloja",
            "name": "Maloja",
            "configured": storage.has_maloja_configured(cfg),
            "enabled": cfg.get("client_maloja_enabled") == "1" or cfg.get("maloja_enabled") == "1",
            "stat": _stat("client", "maloja"),
        },
    ]

    return jsonify(
        {
            "sources": sources_list,
            "clients": [x for x in clients_list if not (hosted.on() and x["id"] == "spotify")],
            "config": {
                "plex_url": storage.own_value("plex_url") if not people.is_main() else cfg.get("plex_url", ""),
                "plex_shared": bool(storage.shared_server("plex")),
                "plex_user": cfg.get("plex_user", ""),
                "plex_enabled": cfg.get("plex_enabled") == "1",
                "has_plex_token": bool(cfg.get("plex_token")),
                "jellyfin_url": storage.own_value("jellyfin_url") if not people.is_main() else cfg.get("jellyfin_url", ""),
                "jellyfin_shared": bool(storage.shared_server("jellyfin")),
                "jellyfin_user": cfg.get("jellyfin_user", ""),
                "jellyfin_enabled": cfg.get("jellyfin_enabled") == "1",
                "has_jellyfin_key": bool(cfg.get("jellyfin_api_key")),
                "subsonic_url": cfg.get("subsonic_url", ""),
                "subsonic_user": cfg.get("subsonic_user", ""),
                "subsonic_enabled": cfg.get("subsonic_enabled") == "1",
                "has_subsonic_password": bool(cfg.get("subsonic_password")),
                "maloja_url": cfg.get("maloja_url", ""),
                "maloja_enabled": cfg.get("maloja_enabled") == "1",
                "has_maloja_key": bool(cfg.get("maloja_api_key")),
            },
            "webhooks": {
                "plex": f"{base_url}/api/webhook/plex?token={wh_tok}",
                "jellyfin": f"{base_url}/api/webhook/jellyfin?token={wh_tok}",
                "webscrobbler": f"{base_url}/api/webhook/webscrobbler?token={wh_tok}",
                "generic": f"{base_url}/api/scrobble?token={wh_tok}",
                "listenbrainz_url": base_url,
                "listenbrainz_token": wh_tok,
            },
            "presets": {
                "tf_strip_video_tags": cfg.get("tf_strip_video_tags", "1") == "1",
                "tf_strip_remaster": cfg.get("tf_strip_remaster", "0") == "1",
                "tf_strip_feat": cfg.get("tf_strip_feat", "0") == "1",
            },
            "transformers": storage.list_transformers(),
            "dlq": storage.dlq_list(limit=100),
            "discord": {
                "enabled": cfg.get("discord_rpc_enabled") == "1",
                "client_id": cfg.get("discord_client_id", ""),
                "display_mode": cfg.get("discord_display_mode", "artist"),
                "button1_enabled": cfg.get("discord_button1_enabled", "1") == "1",
                "button1_label": cfg.get("discord_button1_label", "Listen to Track"),
                "button1_platform": cfg.get("discord_button1_platform", "spotify"),
                "button2_enabled": cfg.get("discord_button2_enabled", "1") == "1",
                "button2_label": cfg.get("discord_button2_label", "Nowheard on GitHub"),
                "button2_url": cfg.get("discord_button2_url", "https://github.com/kashcotton/Nowheard"),
                "presence_url": f"{base_url}/api/discord/presence?token={cfg.get('badge_token', '')}",
            },
        }
    )


@app.route("/api/discord/presence")
def api_discord_presence():
    provided = request.args.get("token", "").strip()
    if not (_let_in(provided, "badge_token") if provided or g.user is None else True):
        return jsonify({"error": "unauthorized"}), 401
    cfg = storage.get_all_config()
    enabled = cfg.get("discord_rpc_enabled") == "1"
    cid = discord_rpc.effective_client_id(cfg)
    activity = discord_rpc.build_activity_payload(_current_listening(), cfg) if enabled else None
    return jsonify({"enabled": enabled, "client_id": cid, "activity": activity})


@app.route("/api/discord/test", methods=["POST"])
@login_required
def api_discord_test():
    cfg = storage.get_all_config()
    cid = discord_rpc.effective_client_id(cfg)
    if not cid:
        return jsonify({"ok": False, "error": "Add a Discord Application ID first."})
    listen = _current_listening() or {
        "track": "Test from Nowheard",
        "artist": "Discord is connected",
        "album": "",
        "duration": 30,
        "started_at": time.time(),
        "playing": True,
    }
    act = discord_rpc.build_activity_payload(listen, cfg)
    if not people.is_main():
        return jsonify({"ok": False, "error": "", "local_available": False, "hint": "Download the companion script and run it on the computer where Discord is open."})
    ok = _discord_ipc.set_activity(cid, act)
    if ok:
        _discord_state.update(ok=True, error="", user=_discord_ipc.user, activity=act)
        if cfg.get("discord_rpc_enabled") != "1":
            threading.Timer(30, people.bound(_sync_local_discord_rpc)).start()
        return jsonify({"ok": True, "user": _discord_ipc.user, "mode": "local"})
    return jsonify(
        {
            "ok": False,
            "error": _discord_ipc.last_error,
            "local_available": _discord_ipc.available(),
            "hint": "If Nowheard runs on a server or in Docker, download the companion script and run it on the computer where Discord is open.",
        }
    )


@app.route("/api/now")
@login_required
def api_now():
    cfg = storage.get_all_config()
    return jsonify(
        {
            "listening": _current_listening(),
            "discord": {
                "enabled": cfg.get("discord_rpc_enabled") == "1",
                "has_client_id": bool(discord_rpc.effective_client_id(cfg)),
                "connected": bool(_discord_state.get("ok")),
                "error": _discord_state.get("error", ""),
                "user": _discord_state.get("user", ""),
            },
        }
    )


@app.route("/api/discord/companion.py")
@login_required
def api_discord_companion():
    cfg = storage.get_all_config()
    base_url = request.host_url.rstrip("/")
    script = discord_rpc.generate_companion_script(
        server_url=base_url,
        token=cfg.get("badge_token", ""),
        client_id=discord_rpc.effective_client_id(cfg),
    )
    return Response(
        script,
        mimetype="text/x-python",
        headers={"Content-Disposition": "attachment; filename=nowheard-discord.py"},
    )


@app.route("/api/pipeline/discord", methods=["POST"])
@login_required
def api_pipeline_discord():
    data = request.json or {}
    for k in ("discord_client_id", "discord_display_mode", "discord_button1_label", "discord_button1_platform", "discord_button2_label", "discord_button2_url"):
        if k in data:
            _save_own(k, str(data.get(k, "")).strip())
    for k in ("discord_rpc_enabled", "discord_button1_enabled", "discord_button2_enabled"):
        if k in data:
            _save_own(k, "1" if data.get(k) else "0")
    notify_state_change()
    return jsonify({"ok": True})


@app.route("/api/pipeline/sources", methods=["POST"])
@login_required
def api_pipeline_save_sources():
    data = request.json or {}
    if problem := _address_problem(data):
        return jsonify({"ok": False, "error": problem}), 400
    for kind, name in SHARED_NAMES.items():
        if storage.shared_server(kind):
            data = {k: v for k, v in data.items() if not k.startswith(f"{kind}_")}
        elif people.is_main() and storage.shared_accounts(kind) and not str(data.get(f"{kind}_user", "x")).strip():
            return jsonify({"ok": False, "error": f"Keep your own {name} username filled in. Other people share this server, and their plays would end up in your history."}), 400
    plain_keys = (
        "plex_url",
        "plex_user",
        "jellyfin_url",
        "jellyfin_user",
        "subsonic_url",
        "subsonic_user",
        "maloja_url",
    )
    bool_keys = ("plex_enabled", "jellyfin_enabled", "subsonic_enabled", "maloja_enabled")
    secret_keys = ("plex_token", "jellyfin_api_key", "subsonic_password", "maloja_api_key")
    for k in plain_keys:
        if k in data:
            storage.set_config(k, str(data.get(k, "")).strip())
    for k in bool_keys:
        if k in data:
            storage.set_config(k, "1" if data.get(k) else "0")
    for k in secret_keys:
        val = str(data.get(k, "")).strip()
        if val:
            storage.set_config(k, val)
    if "maloja_enabled" in data:
        storage.set_config("client_maloja_enabled", "1" if data.get("maloja_enabled") else "0")
    signal_restart()
    return jsonify({"ok": True})


@app.route("/api/pipeline/test/<service>", methods=["POST"])
@login_required
def api_pipeline_test(service: str):
    cfg = storage.get_all_config()
    try:
        if service == "plex":
            ok, msg = _plex_client.test_connection(cfg.get("plex_url", ""), cfg.get("plex_token", ""))
        elif service == "jellyfin":
            ok, msg = _jellyfin_client.test_connection(cfg.get("jellyfin_url", ""), cfg.get("jellyfin_api_key", ""))
        elif service == "subsonic":
            ok, msg = _subsonic_client.test_connection(
                cfg.get("subsonic_url", ""), cfg.get("subsonic_user", ""), cfg.get("subsonic_password", "")
            )
        elif service == "maloja":
            ok, msg = _maloja_client.test_connection(cfg.get("maloja_url", ""), cfg.get("maloja_api_key", ""))
        else:
            return jsonify({"ok": False, "error": "Unknown service"}), 404
        return jsonify({"ok": ok, "message": msg})
    except requests.exceptions.ConnectionError:
        return jsonify({"ok": False, "message": "Couldn't reach the server at that address. Check the URL and that it's running."})
    except requests.exceptions.Timeout:
        return jsonify({"ok": False, "message": "The server took too long to answer."})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)[:200]})


@app.route("/api/pipeline/clients", methods=["POST"])
@login_required
def api_pipeline_clients():
    data = request.json or {}
    mapping = {
        "spotify": "client_spotify_enabled",
        "lastfm": "client_lastfm_enabled",
        "listenbrainz": "client_listenbrainz_enabled",
        "maloja": "client_maloja_enabled",
    }
    cid = str(data.get("id", ""))
    if cid not in mapping:
        return jsonify({"ok": False, "error": "Invalid client"}), 400
    val = "1" if data.get("enabled") else "0"
    storage.set_config(mapping[cid], val)
    if cid == "lastfm":
        storage.set_config("apple_to_lastfm", val)
    elif cid == "listenbrainz":
        storage.set_config("apple_to_listenbrainz", val)
    elif cid == "maloja":
        storage.set_config("maloja_enabled", val)
    signal_restart()
    return jsonify({"ok": True})


@app.route("/api/pipeline/transformers/presets", methods=["POST"])
@login_required
def api_pipeline_tf_presets():
    data = request.json or {}
    for k in ("tf_strip_video_tags", "tf_strip_remaster", "tf_strip_feat"):
        if k in data:
            storage.set_config(k, "1" if data.get(k) else "0")
    return jsonify({"ok": True})


@app.route("/api/pipeline/transformers", methods=["POST"])
@login_required
def api_pipeline_tf_add():
    data = request.json or {}
    pattern = str(data.get("pattern", "")).strip()
    problem = pipeline.check_rule(pattern, str(data.get("replacement", ""))) if pattern else "Enter something to find."
    if problem:
        return jsonify({"ok": False, "error": problem}), 400
    rid = storage.add_transformer(
        name=str(data.get("name", "Custom Rule")),
        field=str(data.get("field", "track")),
        pattern=pattern,
        replacement=str(data.get("replacement", "")),
        priority=int(data.get("priority", 100) or 100),
    )
    return jsonify({"ok": True, "id": rid})


@app.route("/api/pipeline/transformers/<int:rule_id>/toggle", methods=["POST"])
@login_required
def api_pipeline_tf_toggle(rule_id: int):
    data = request.json or {}
    storage.toggle_transformer(rule_id, bool(data.get("enabled")))
    return jsonify({"ok": True})


@app.route("/api/pipeline/transformers/<int:rule_id>", methods=["DELETE"])
@login_required
def api_pipeline_tf_delete(rule_id: int):
    storage.delete_transformer(rule_id)
    return jsonify({"ok": True})


@app.route("/api/pipeline/transformers/test", methods=["POST"])
@login_required
def api_pipeline_tf_test():
    data = request.json or {}
    t, a, al = pipeline.apply_transformers(
        str(data.get("track", "")),
        str(data.get("artist", "")),
        str(data.get("album", "")),
    )
    return jsonify({"track": t, "artist": a, "album": al})


@app.route("/api/pipeline/dlq/<int:item_id>/retry", methods=["POST"])
@login_required
def api_pipeline_dlq_retry(item_id: int):
    entry = storage.dlq_get(item_id)
    if not entry:
        return jsonify({"ok": False, "error": "Item not found"}), 404
    cfg = storage.get_all_config()
    ok, msg = pipeline.retry_dlq_item(entry, cfg, _lastfm_client, _listenbrainz_client, _maloja_client)
    if ok and entry["client"] == "spotify":
        _queue_wakeup.set()
    notify_state_change()
    return jsonify({"ok": ok, "message": msg})


@app.route("/api/pipeline/dlq/retry-all", methods=["POST"])
@login_required
def api_pipeline_dlq_retry_all():
    cfg = storage.get_all_config()
    items = storage.dlq_list(limit=100)
    recovered = 0
    for entry in items:
        ok, _ = pipeline.retry_dlq_item(entry, cfg, _lastfm_client, _listenbrainz_client, _maloja_client)
        if ok:
            recovered += 1
    _queue_wakeup.set()
    notify_state_change()
    return jsonify({"ok": True, "recovered": recovered, "remaining": storage.dlq_count()})


@app.route("/api/pipeline/dlq/<int:item_id>", methods=["DELETE"])
@login_required
def api_pipeline_dlq_delete(item_id: int):
    storage.dlq_remove(item_id)
    notify_state_change()
    return jsonify({"ok": True})


@app.route("/api/pipeline/dlq", methods=["DELETE"])
@login_required
def api_pipeline_dlq_clear():
    storage.dlq_clear()
    notify_state_change()
    return jsonify({"ok": True})


def _handle_results(results: list[dict]) -> int:
    added = 0
    for res in results:
        if res.get("queued_spotify"):
            _pre_resolve_async(res.get("track", ""), res.get("artist", ""))
            added += 1
    return added


def _feed_tracker(
    source_key: str,
    items: list[sources.SourceTrack],
    cfg: dict,
    authoritative: bool = True,
    allow_scrobble: bool = True,
) -> int:
    actions = _play_tracker.update(source_key, items, cfg, authoritative=authoritative, allow_scrobble=allow_scrobble)
    if not actions:
        return 0
    results = pipeline.run_actions(actions, cfg, _lastfm_client, _listenbrainz_client, _maloja_client)
    return _handle_results(results)


def _scrobble_items(items: list[sources.SourceTrack], cfg: dict, spotify: bool = True) -> int:
    added = 0
    for t in items:
        res = pipeline.scrobble(t, cfg, _lastfm_client, _listenbrainz_client, _maloja_client, spotify=spotify)
        if res.get("queued_spotify"):
            _pre_resolve_async(res.get("track", t.track), res.get("artist", t.artist), t.isrc, int(t.duration or 0), t.album or "")
            added += 1
    return added


def _poll_apple(cfg: dict) -> int:
    notify_url = cfg.get("notify_webhook_url", "")
    try:
        tracks = _apple_client.poll_new_tracks(cfg)
        storage.set_token_health("apple_music", True, "Connected")
        now = int(time.time())
        added = 0
        for idx, t in enumerate(tracks):
            ts = now - max(0, (len(tracks) - 1 - idx) * 60)
            res = pipeline.scrobble(t, cfg, _lastfm_client, _listenbrainz_client, _maloja_client, timestamp=ts)
            if res.get("queued_spotify"):
                _pre_resolve_async(res.get("track", t.track), res.get("artist", t.artist), t.isrc, int(t.duration or 0), t.album or "")
                added += 1
        return added
    except sources.TokenExpiredError as exc:
        log.warning("Apple Music auth error: %s", exc)
        storage.set_token_health("apple_music", False, str(exc))
        storage.record_endpoint_stat("source", "apple_music", status="error", detail=str(exc))
        sources.send_expiry_alert(notify_url, "Apple Music", str(exc))
    return 0


def _poll_lastfm(cfg: dict) -> int:
    catchup = cfg.get("lastfm_catchup", "1") != "0"
    now_item, history = _lastfm_client.poll_state(
        cfg["lastfm_api_key"],
        cfg["lastfm_username"],
        catchup=catchup,
        auth_server=cfg.get("apple_auth_server", ""),
    )
    storage.set_token_health("lastfm", True, "Connected")
    if now_item and pipeline.is_echo("lastfm", now_item.artist, now_item.track):
        now_item = None
    added = _feed_tracker("lastfm", [now_item] if now_item else [], cfg, allow_scrobble=not catchup)
    return added + _scrobble_items(history, cfg)


def _poll_listenbrainz(cfg: dict) -> int:
    catchup = cfg.get("listenbrainz_catchup", "1") != "0"
    now_item, history = _listenbrainz_client.poll_state(
        cfg["listenbrainz_username"],
        catchup=catchup,
        base_url=cfg.get("listenbrainz_url", ""),
        token=cfg.get("listenbrainz_token", ""),
    )
    storage.set_token_health("listenbrainz", True, "Connected")
    if now_item and pipeline.is_echo("listenbrainz", now_item.artist, now_item.track):
        now_item = None
    added = _feed_tracker("listenbrainz", [now_item] if now_item else [], cfg, allow_scrobble=not catchup)
    return added + _scrobble_items(history, cfg)


def _poll_plex(cfg: dict) -> int:
    items = _plex_client.poll_tracks(cfg["plex_url"], cfg["plex_token"], user_filter=cfg.get("plex_user", ""))
    return _feed_tracker("plex", items, cfg)


def _poll_jellyfin(cfg: dict) -> int:
    items = _jellyfin_client.poll_tracks(
        cfg["jellyfin_url"], cfg["jellyfin_api_key"], user_filter=cfg.get("jellyfin_user", "")
    )
    return _feed_tracker("jellyfin", items, cfg)


def _poll_subsonic(cfg: dict) -> int:
    items = _subsonic_client.poll_tracks(cfg["subsonic_url"], cfg["subsonic_user"], cfg["subsonic_password"])
    return _feed_tracker("subsonic", items, cfg)


def _ytmusic_outlets(cfg: dict):
    results: list[dict] = []

    def play(item: dict, start: int) -> None:
        results.append(pipeline.scrobble(ytlisten.track(item, start), cfg, _lastfm_client, _listenbrainz_client, _maloja_client))

    def show(item: dict, start: int) -> None:
        heard = pipeline.get_listening()
        if heard and heard.get("source", "").split(":")[0] != "ytmusic" and pipeline.same_song(item["title"], item["artist"], heard.get("track", ""), heard.get("artist", "")):
            return
        results.append(pipeline.now_playing(ytlisten.track(item, start), cfg, _lastfm_client, _listenbrainz_client, _maloja_client))

    return results, play, show


def _poll_ytmusic(cfg: dict) -> int:
    results, play, show = _ytmusic_outlets(cfg)
    try:
        checked = _ytmusic_listener.poll(cfg, play, show)
    except services.ServiceProblem as exc:
        storage.set_token_health("ytmusic", False, str(exc))
        if "signed you out" in str(exc):
            sources.send_expiry_alert(cfg.get("notify_webhook_url", ""), "YouTube Music", str(exc))
        raise
    if checked and not storage.get_token_health().get("ytmusic", {}).get("ok"):
        storage.set_token_health("ytmusic", True, "Connected")
        storage.record_endpoint_stat("source", "ytmusic", status="active", detail="Connected")
    if results:
        notify_state_change()
    return _handle_results(results)


def _poll_spotify(cfg: dict) -> int:
    added: list[int] = []
    try:
        checked = _spotify_listener.poll(
            cfg, lambda items: added.append(_feed_tracker("spotify", items, cfg)), lambda items: added.append(_scrobble_items(items, cfg, spotify=False))
        )
    except spotlisten.Busy as exc:
        log.info("%s", exc)
        return 0
    except spotlisten.Problem as exc:
        storage.set_token_health("spotify_listen", False, str(exc))
        if isinstance(exc, spotlisten.SignedOut):
            sources.send_expiry_alert(cfg.get("notify_webhook_url", ""), "Spotify listening", str(exc))
        raise
    if checked and not storage.get_token_health().get("spotify_listen", {}).get("ok"):
        storage.set_token_health("spotify_listen", True, "Connected")
        storage.record_endpoint_stat("source", "spotify", status="active", detail="Connected")
    return sum(added)


def _active_pollers(cfg: dict) -> list[tuple[str, object]]:
    mode = cfg.get("source_mode", "apple_music")
    jobs: list[tuple[str, object]] = []
    if mode in ("apple_music", "both", "all") and storage.has_apple_configured(cfg):
        jobs.append(("apple_music", _poll_apple))
    if mode in ("lastfm", "both", "all") and storage.has_lastfm_configured(cfg):
        jobs.append(("lastfm", _poll_lastfm))
    if mode in ("listenbrainz", "both", "all") and storage.has_listenbrainz_configured(cfg):
        jobs.append(("listenbrainz", _poll_listenbrainz))
    if storage.has_plex_configured(cfg):
        jobs.append(("plex", _poll_plex))
    if storage.has_jellyfin_configured(cfg):
        jobs.append(("jellyfin", _poll_jellyfin))
    if storage.has_ytmusic_configured(cfg):
        jobs.append(("ytmusic", _poll_ytmusic))
    if storage.has_spotify_listen_configured(cfg):
        jobs.append(("spotify", _poll_spotify))
    if storage.has_subsonic_configured(cfg):
        jobs.append(("subsonic", _poll_subsonic))
    return jobs


def _run_poller(name: str, fn, cfg: dict) -> int:
    try:
        return int(fn(cfg) or 0)
    except Exception as exc:
        log.warning("%s poll failed: %s", name, exc)
        storage.record_endpoint_stat("source", name, status="error", detail=str(exc)[:200])
        return 0


def _retry_failed_scrobbles(cfg: dict[str, str]) -> None:
    try:
        recovered = pipeline.process_due_dlq(cfg, _lastfm_client, _listenbrainz_client, _maloja_client)
    except Exception as exc:
        log.warning("Retrying failed scrobbles didn't work: %s", exc)
        return
    if recovered > 0:
        log.info("Recovered %d failed scrobble(s).", recovered)
        notify_state_change()


def _poll_once(name: str, fn, cfg: dict) -> None:
    added = _run_poller(name, fn, cfg)
    if added > 0:
        log.info("Queued %d new track(s).", added)
        _queue_wakeup.set()
        notify_state_change()


class PollSchedule:
    WORKERS = 6
    AT_ONCE = 3

    def __init__(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        self._pool = ThreadPoolExecutor(max_workers=self.WORKERS * (4 if hosted.on() else 1), thread_name_prefix="poll")
        self._busy: dict[str, set[str]] = {}
        self._due: dict[tuple[str, str], float] = {}
        self._queued: dict[tuple[str, str], float] = {}
        self._minutes: dict[int, list[float]] = {}
        self._lock = threading.Lock()

    def _start(self, space: str, name: str, every: float, work, *args) -> None:
        with self._lock:
            busy = self._busy.setdefault(space, set())
            if name in busy or len(busy) >= self.AT_ONCE or time.monotonic() < self._due.get((space, name), 0.0):
                return
            busy.add(name)
            self._due[(space, name)] = time.monotonic() + every
            self._queued[(space, name)] = time.monotonic()
        inner = people.bound(work)

        def run() -> None:
            began = time.monotonic()
            self._note(space, name, began)
            try:
                inner(*args)
            except people.NotSignedIn:
                pass
            except Exception:
                log.exception("Background check %s failed", name)
            finally:
                took = time.monotonic() - began
                with self._lock:
                    busy.discard(name)
                    if hosted.on() and took > 8 and name not in ("retry", "tidy"):
                        self._due[(space, name)] = time.monotonic() + min(1800, took * 20)

        self._pool.submit(run)

    def _note(self, space: str, name: str, began: float) -> None:
        with self._lock:
            waited = began - self._queued.pop((space, name), began)
            minute = self._minutes.setdefault(int(began // 60), [0, 0.0])
            minute[0] += 1
            minute[1] = max(minute[1], waited)
            for old in [m for m in self._minutes if m < began // 60 - 10]:
                self._minutes.pop(old)

    def pace(self) -> dict:
        now = time.monotonic()
        with self._lock:
            recent = [v for m, v in self._minutes.items() if m >= now // 60 - 10]
            waiting = [now - t for t in self._queued.values()]
        return {"ran": int(sum(v[0] for v in recent)), "slowest": round(max([v[1] for v in recent] + waiting, default=0.0), 1), "waiting": len(waiting)}

    def check(self) -> float:
        soonest = 10.0
        for space in storage.working_spaces():
            try:
                with people.acting_as(space):
                    cfg = storage.get_all_config()
                    self._start(space, "retry", 60, _retry_failed_scrobbles, cfg)
                    self._start(space, "tidy", 86400, storage.prune_old_records)
                    jobs = _active_pollers(cfg)
                    if not jobs:
                        continue
                    try:
                        interval = min(300, max(5, int(cfg.get("poll_interval", "5"))))
                    except ValueError:
                        interval = 5
                    if hosted.on():
                        interval = max(hosted.SLOWEST_CHECK, interval)
                    for name, fn in jobs:
                        self._start(space, name, interval - 0.5, _poll_once, name, fn, cfg)
                    soonest = min(soonest, interval)
            except people.NotSignedIn:
                continue
            except Exception as exc:
                log.warning("Couldn't check for new plays: %s", exc)
        return soonest

    def forget(self, space: str) -> None:
        with self._lock:
            self._busy.pop(space, None)
            for key in [k for k in self._due if k[0] == space]:
                self._due.pop(key)
            for key in [k for k in self._queued if k[0] == space]:
                self._queued.pop(key)

    def finish(self) -> None:
        self._pool.shutdown(wait=True)


_schedule: Optional[PollSchedule] = None


def source_poller_loop() -> None:
    global _schedule
    _schedule = PollSchedule()
    while True:
        wait = _schedule.check()
        _poll_wakeup.wait(timeout=wait)
        _poll_wakeup.clear()


def _total_memory_gb() -> float:
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
            try:
                total = min(total, int(Path(path).read_text().strip()))
            except (OSError, ValueError):
                continue
        return total / 1024**3
    except (ValueError, OSError, AttributeError):
        return 0.0


MOST_PLAYERS = 6


def _suggested_players() -> int:
    memory = _total_memory_gb()
    return 1 if memory < 6 else 2 if memory < 12 else 3


def _player_limit() -> int:
    with people.acting_as(people.MAIN):
        chosen = storage.get_config("spotify_players")
    try:
        return min(MOST_PLAYERS, max(1, int(chosen)))
    except ValueError:
        return _suggested_players()


def _browser_needed() -> bool:
    return storage.has_pending_tracks() or _spotify_player.wanted()


def _wants_player() -> bool:
    cfg = storage.get_all_config()
    if not cfg.get("spotify_sp_dc"):
        return False
    if _spotify_player.wanted():
        return True
    if sources.in_quiet_hours(cfg.get("quiet_hours_start", ""), cfg.get("quiet_hours_end", "")) or cfg.get("sync_paused") == "1":
        return False
    return cfg.get("idle_sleep_minutes") == "0" and people.is_main() or storage.has_pending_tracks()


class PlayerDesk:
    TURN = 600
    SPARE = 20

    def __init__(self, play=None) -> None:
        self._play = play or _play_for_person
        self._lock = threading.Lock()
        self._playing: dict[str, float] = {}
        self._waiting: dict[str, float] = {}
        self._not_before: dict[str, float] = {}
        self._failures: dict[str, int] = {}
        self._behind: set[str] = set()

    def others_waiting(self) -> bool:
        return bool(self._waiting)

    def turn_is_over(self, space: str, busy: bool, idle_for: float) -> bool:
        if not self._waiting:
            return False
        if not busy:
            return idle_for >= self.SPARE
        return time.monotonic() - self._playing.get(space, 0.0) >= self.TURN

    def behind(self, space: str) -> bool:
        return space in self._behind

    def caught_up(self, space: str) -> None:
        self._behind.discard(space)

    def playing(self) -> int:
        return len(self._playing)

    def close(self, space: str, seconds: float = 20) -> None:
        self._not_before[space] = float("inf")
        end = time.monotonic() + seconds
        while space in self._playing and time.monotonic() < end:
            time.sleep(0.1)

    def reopen(self, space: str) -> None:
        self._not_before.pop(space, None)

    def forget(self, space: str) -> None:
        with self._lock:
            for kept in (self._waiting, self._not_before, self._failures):
                kept.pop(space, None)
            self._behind.discard(space)

    def check(self) -> None:
        limit = _player_limit()
        everyone = storage.working_spaces()
        now = time.monotonic()
        wanting = []
        for space in everyone:
            if space in self._playing or now < self._not_before.get(space, 0.0):
                continue
            try:
                with people.acting_as(space):
                    if _wants_player():
                        wanting.append(space)
                    else:
                        self._rest(storage.db_get_status())
            except people.NotSignedIn:
                continue
        with self._lock:
            self._waiting = {space: self._waiting.get(space, now) for space in wanting}
            while self._waiting and len(self._playing) < limit:
                space = min(self._waiting, key=self._waiting.get)
                self._waiting.pop(space)
                self._playing[space] = now
                with people.acting_as(space):
                    _restart_event.clear()
                    people.thread(self._run, f"player-{len(self._playing)}", (space,)).start()
            left = list(self._waiting)
            self._behind.update(left)
        for space in left:
            with people.acting_as(space):
                status = storage.db_get_status()
                if status.get("state") != "waiting":
                    storage.db_set_status("waiting", detail="Waiting for a free Spotify player")
                    notify_state_change()

    def _rest(self, status: dict) -> None:
        cfg = storage.get_all_config()
        if not storage.is_configured(cfg):
            want = ("not_configured", "Configure a music source and Spotify in Settings.")
        elif cfg.get("sync_paused") == "1":
            want = ("paused", "Syncing paused by user")
        else:
            want = ("sleeping", "Browser sleeping to save RAM until next track")
        if status.get("state") != want[0] and not (status.get("state") == "error" and want[0] == "sleeping"):
            storage.db_set_status(want[0], detail=want[1])
            notify_state_change()

    def _run(self, space: str) -> None:
        worked = False
        try:
            worked = self._play(self, space)
        except people.NotSignedIn:
            worked = True
        except Exception as exc:
            log.error("Playback worker error: %s", exc)
        finally:
            _release_memory()
            with self._lock:
                self._playing.pop(space, None)
                self._failures[space] = 0 if worked else self._failures.get(space, 0) + 1
                if self._not_before.get(space) != float("inf"):
                    self._not_before[space] = time.monotonic() + (0 if worked else min(120, 5 * 2 ** min(5, self._failures[space] - 1)))
            _queue_wakeup.set()


_player_desk: Optional[PlayerDesk] = None


def player_desk_loop() -> None:
    global _player_desk
    _player_desk = PlayerDesk()
    while True:
        try:
            _player_desk.check()
        except Exception as exc:
            log.error("Couldn't check who needs Spotify: %s", exc)
        _queue_wakeup.wait(timeout=5)
        _queue_wakeup.clear()


def _play_for_person(desk: PlayerDesk, space: str) -> bool:
    cfg = storage.get_all_config()
    storage.reset_stale_playing()
    spotify_mode = cfg.get("spotify_mode", "free_web")
    full_track = cfg.get("playback_length", "full") != "fast"
    try:
        target_sec = min(180, max(30, int(cfg.get("min_stream_seconds", "42"))))
    except ValueError:
        target_sec = 42
    try:
        idle_sleep_min = max(0, int(cfg.get("idle_sleep_minutes", "20")))
    except ValueError:
        idle_sleep_min = 20
    if not people.is_main() and idle_sleep_min == 0:
        idle_sleep_min = 20

    def say(state: str, detail: str) -> None:
        storage.db_set_status(state, detail=detail, target=target_sec)
        notify_state_change()

    player = _spotify_player._get_current_object()
    restart = _restart_event._get_current_object()
    skip = _skip_event._get_current_object()
    try:
        say("starting", "Launching Spotify web session...")
        player.launch()
        if not player.is_alive():
            msg = "Spotify session is logged out. Refresh sp_dc in Settings."
            storage.db_set_status("error", error=msg)
            notify_state_change()
            sources.send_expiry_alert(cfg.get("notify_webhook_url", ""), "Spotify", msg)
            return False

        last_activity = time.monotonic()
        say("idle", "Listening for new tracks")
        while not restart.is_set():
            player.process_pending_browser_tasks()
            if not player.is_alive():
                storage.db_set_status("error", error="Spotify browser session closed. Restarting...")
                notify_state_change()
                return False
            if player.wanted():
                last_activity = time.monotonic()
            idle_for = time.monotonic() - last_activity

            if storage.get_config("sync_paused") == "1":
                player.pause()
                say("paused", "Syncing paused by user")
                if desk.turn_is_over(space, False, idle_for) or (idle_sleep_min and idle_for >= idle_sleep_min * 60):
                    return True
                restart.wait(timeout=1.5)
                continue

            if sources.in_quiet_hours(cfg.get("quiet_hours_start", ""), cfg.get("quiet_hours_end", "")):
                player.pause()
                say("idle", "Paused during quiet hours")
                if desk.turn_is_over(space, False, idle_for) or (idle_sleep_min and idle_for >= idle_sleep_min * 60):
                    return True
                restart.wait(timeout=5)
                continue

            if desk.turn_is_over(space, storage.has_pending_tracks(), idle_for):
                return True

            catching_up = desk.behind(space)
            item = storage.claim_next_heard() if catching_up else storage.claim_latest_pending()
            if not item:
                desk.caught_up(space)
                if idle_sleep_min > 0 and idle_for >= idle_sleep_min * 60:
                    log.info("No playback for %dm. Sleeping browser to save RAM.", idle_sleep_min)
                    return True
                restart.wait(timeout=1.0)
                continue

            last_activity = time.monotonic()
            skip.clear()
            _play_item(desk, player, item, spotify_mode, full_track, target_sec, catching_up, restart, skip)
            last_activity = time.monotonic()
            if not storage.has_pending_tracks():
                player.pause()
                storage.db_set_status("idle", detail="Listening for new tracks", target=target_sec)
            notify_state_change()
        return True
    except people.NotSignedIn:
        raise
    except Exception as exc:
        log.error("Playback worker error: %s", exc)
        storage.db_set_status("error", error=str(exc))
        notify_state_change()
        return False
    finally:
        player.shutdown()


def _play_item(desk, player, item: dict, spotify_mode: str, full_track: bool, target_sec: int, catching_up: bool, restart, skip) -> None:
    about = {key: item.get(key) for key in ("source", "track", "artist", "album", "artwork")}

    def show(detail: str, elapsed: int = 0, target: int = target_sec, uri: Optional[str] = None) -> None:
        storage.db_set_status("syncing", **about, spotify_uri=uri, detail=detail, elapsed=elapsed, target=target)
        notify_state_change()

    show("Matching on Spotify...")
    match = player.search_track(
        item["track"], item["artist"], isrc=item.get("isrc", ""), duration=int(item.get("duration") or 0), album=item.get("album") or ""
    )
    if not match:
        log.info("Not on Spotify (unreleased/local): %s — %s", item["track"], item["artist"])
        storage.finish_queue_item(item["id"], "unreleased", error="Not found on Spotify — click Map URL to override")
        return

    track_id, track_uri = match
    ok = False
    if spotify_mode == "premium_api":
        ok = player.play_track_premium_api(track_uri)
        if ok:
            show("Playing on Spotify Premium", target_sec, target_sec, track_uri)
            restart.wait(timeout=target_sec)

    if not ok:
        hurry = catching_up or desk.others_waiting()
        for attempt in range(2):
            ok = player.play_track_free(
                track_id=track_id,
                target_seconds=target_sec,
                stop_event=restart,
                on_progress=lambda sec, goal, detail: show(detail, sec, goal, track_uri),
                full_track=full_track and not hurry,
                has_next_fn=storage.has_pending_tracks,
                skip_event=skip,
                instant_switch=not hurry,
            )
            if ok or restart.is_set() or skip.is_set():
                break
            log.warning("Playback attempt %d failed for %s — retrying.", attempt + 1, item["track"])

    if ok:
        storage.finish_queue_item(item["id"], "synced", spotify_uri=track_uri)
        log.info("Synced: %s — %s (%s)", item["track"], item["artist"], track_uri)
    else:
        storage.finish_queue_item(item["id"], "failed", spotify_uri=track_uri, error="Playback did not reach minimum stream duration")


def _for_everyone(work, what: str) -> None:
    for space in storage.working_spaces():
        try:
            with people.acting_as(space):
                work()
        except people.NotSignedIn:
            continue
        except Exception as exc:
            log.warning("%s: %s", what, exc)


def stay_signed_in_loop() -> None:
    while True:
        _for_everyone(transfer.keep_signed_in, "Couldn't renew a YouTube Music sign-in")
        time.sleep(60)


def transfer_sync_loop() -> None:
    while True:
        time.sleep(300)
        _for_everyone(transfer.sync_due, "Couldn't check transfers for new songs")


def _sync_playlists() -> None:
    cfg = storage.get_all_config()
    if not storage.has_apple_configured(cfg) or not cfg.get("spotify_sp_dc"):
        return
    for item in storage.list_playlist_syncs():
        if not item.get("auto_sync"):
            continue
        try:
            res = _run_playlist_sync(item["id"], force=False)
            if not res.get("unchanged"):
                log.info("Auto-synced playlist %s (%d/%d tracks).", res.get("name"), res.get("matched_count", 0), res.get("total_count", 0))
        except Exception as exc:
            log.warning("Auto playlist sync failed for %s: %s", item["id"], exc)


def playlist_sync_loop() -> None:
    while True:
        time.sleep(1800)
        _for_everyone(_sync_playlists, "Couldn't sync playlists")


def start_background_workers() -> None:
    global _workers_started
    with _workers_lock:
        if _workers_started:
            return
        _workers_started = True
        storage.db_init()
        if DASHBOARD_PASS:
            storage.ensure_default_admin(DASHBOARD_USER, DASHBOARD_PASS)
        elif storage.user_count() == 0:
            log.info("Setup code: %s. Open Nowheard in your browser and enter it to create your account.", _setup_code())
        threading.Thread(target=source_poller_loop, daemon=True, name="poller").start()
        if hosted.on():
            watch.start(lambda: _schedule.pace() if _schedule else {})
        else:
            threading.Thread(target=player_desk_loop, daemon=True, name="players").start()
            threading.Thread(target=playlist_sync_loop, daemon=True, name="playlists").start()
            threading.Thread(target=stay_signed_in_loop, daemon=True, name="stay-signed-in").start()
        threading.Thread(target=transfer_sync_loop, daemon=True, name="transfer-sync").start()
        _for_everyone(importer.continue_after_restart, "Couldn't continue an import")
        _for_everyone(transfer.continue_after_restart, "Couldn't continue a transfer")


if os.getenv("NOWHEARD_START_WORKERS") == "1" or os.getenv("AIRSCROBBLE_START_WORKERS") == "1":
    start_background_workers()


def main() -> None:
    start_background_workers()
    log.info("Nowheard listening on http://0.0.0.0:5000")
    app.run(host="0.0.0.0", port=5000, debug=False)


if __name__ == "__main__":
    main()
