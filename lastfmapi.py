from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
import urllib.parse
from typing import Any, Callable, Optional
from xml.sax.saxutils import escape, quoteattr

from flask import Blueprint, Response, g, jsonify, redirect, render_template, request, session

import people
import security
import sources
import storage

PATHS = ("/2.0", "/2.0/", "/nowplaying_1.2.1", "/protocol_1.2.1")
MAX_BATCH = 50
WAIT_SECONDS = 3600

Scrobble = Callable[[list[sources.SourceTrack], bool], list[dict[str, Any]]]

limiter = security.LoginRateLimiter(max_attempts=20, window_seconds=900)
_waiting: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()


class Refused(Exception):
    def __init__(self, code: int, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def to_xml(name: str, value: Any) -> str:
    if isinstance(value, list):
        return "".join(to_xml(name, v) for v in value)
    if not isinstance(value, dict):
        return f"<{name}>{escape(_clean(value))}</{name}>"
    inner = {k: v for k, v in value.items() if k not in ("@attr", "#text")}
    marks = dict(value.get("@attr") or {})
    body = ""
    if "#text" in value:
        marks.update(inner)
        body = escape(_clean(value["#text"]))
    else:
        body = "".join(to_xml(k, v) for k, v in inner.items())
    shown = "".join(f" {k}={quoteattr(_clean(v))}" for k, v in marks.items())
    return f"<{name}{shown}>{body}</{name}>"


def _clean(value: Any) -> str:
    return re.sub(r"[^\t\n\r\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]", "", str(value))


def _reply(data: dict[str, Any], status: int = 200) -> Response:
    if request.values.get("format", "").lower() == "json":
        return Response(jsonify(data).get_data(), status=status, mimetype="application/json")
    if "error" in data:
        body = f'<lfm status="failed"><error code="{data["error"]}">{escape(_clean(data["message"]))}</error></lfm>'
    else:
        body = '<lfm status="ok">' + "".join(to_xml(k, v) for k, v in data.items()) + "</lfm>"
    return Response('<?xml version="1.0" encoding="UTF-8"?>\n' + body, status=status, mimetype="text/xml")


def _number(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _app_name(hint: str = "") -> str:
    name = hint or re.split(r"[/\s(]", request.headers.get("User-Agent", "").strip())[0]
    name = re.sub(r"[^\w .-]", "", name).strip().lower()[:30]
    return "" if name in ("", "mozilla", "okhttp", "python-requests", "curl", "dalvik", "java") else name


def _rows(values: Any, names: tuple[str, ...]) -> list[dict[str, str]]:
    found: dict[int, dict[str, str]] = {}
    for key, value in values.items():
        m = re.fullmatch(r"(\w+)(?:\[(\d{1,3})\])?", key)
        if m and m.group(1) in names:
            found.setdefault(int(m.group(2) or 0), {})[m.group(1)] = str(value).strip()
    return [found[i] for i in sorted(found)][:MAX_BATCH]


def _song(track: str, artist: str, album: str, length: Any, start: int, app: str) -> Optional[sources.SourceTrack]:
    if not track or not artist:
        return None
    seconds = _number(length)
    return sources.SourceTrack(
        track=track[:500], artist=artist[:500], album=album[:500], source=f"endpoint:{app}" if app else "endpoint",
        dedupe_key=f"lfm:{start or int(time.time() // 30)}:{artist.lower()}:{track.lower()}",
        duration=seconds if 0 < seconds < 86400 else 0, played_at=start,
    )


def _plain(text: str, corrected: bool = False) -> dict[str, str]:
    return {"corrected": "1" if corrected else "0", "#text": text}


def _pages(total: int) -> tuple[int, int, int, dict[str, str]]:
    limit = min(200, max(1, _number(request.values.get("limit"), 50)))
    page = max(1, _number(request.values.get("page"), 1))
    attr = {"user": storage.username_here(), "page": str(page), "perPage": str(limit), "totalPages": str(-(-total // limit)), "total": str(total)}
    return limit, (page - 1) * limit, page, attr


def _cover(url: str) -> list[dict[str, str]]:
    return [{"size": size, "#text": url or ""} for size in ("small", "medium", "large", "extralarge")]


PERIODS = {"7day": 7, "1month": 30, "3month": 91, "6month": 182, "12month": 365}


class Methods:
    def __init__(self, scrobble: Scrobble, love: Callable[[str, str, bool], None], playing: Callable[[], Optional[dict]]) -> None:
        self._scrobble = scrobble
        self._love = love
        self._playing = playing

    def track_scrobble(self) -> dict[str, Any]:
        app = _app_name()
        now = int(time.time())
        rows = _rows(request.form, ("artist", "track", "album", "timestamp", "duration", "albumArtist"))
        if not rows:
            raise Refused(6, "Nothing to scrobble.")
        songs, out = [], []
        for row in rows:
            start = _number(row.get("timestamp"))
            song = _song(row.get("track", ""), row.get("artist", ""), row.get("album", ""), row.get("duration"), start, app)
            why = ("1", "Artist or track missing") if song is None else ("3", "Timestamp too old") if start < 946684800 else ("4", "Timestamp too new") if start > now + 86400 else None
            if why is None:
                songs.append(song)
            out.append({
                "track": _plain(row.get("track", "")), "artist": _plain(row.get("artist", "")), "album": _plain(row.get("album", "")),
                "albumArtist": _plain(row.get("albumArtist", "")), "timestamp": str(start),
                "ignoredMessage": {"code": why[0] if why else "0", "#text": why[1] if why else ""},
            })
        results = iter(self._scrobble(songs, False))
        for item in out:
            if item["ignoredMessage"]["code"] == "0" and next(results).get("ignored"):
                item["ignoredMessage"] = {"code": "1", "#text": "Left out by your filters"}
        accepted = sum(i["ignoredMessage"]["code"] == "0" for i in out)
        return {"scrobbles": {"@attr": {"accepted": accepted, "ignored": len(out) - accepted}, "scrobble": out if len(out) > 1 else out[0]}}

    def track_updatenowplaying(self) -> dict[str, Any]:
        form = request.form
        song = _song(form.get("track", "").strip(), form.get("artist", "").strip(), form.get("album", "").strip(), form.get("duration"), 0, _app_name())
        if song is None:
            raise Refused(6, "Artist and track are needed.")
        self._scrobble([song], True)
        return {"nowplaying": {
            "track": _plain(song.track), "artist": _plain(song.artist), "album": _plain(song.album), "albumArtist": _plain(""),
            "ignoredMessage": {"code": "0", "#text": ""},
        }}

    def _set_love(self, on: bool) -> dict[str, Any]:
        track, artist = request.values.get("track", "").strip(), request.values.get("artist", "").strip()
        if not track or not artist:
            raise Refused(6, "Artist and track are needed.")
        self._love(artist, track, on)
        return {}

    def track_love(self) -> dict[str, Any]:
        return self._set_love(True)

    def track_unlove(self) -> dict[str, Any]:
        return self._set_love(False)

    def track_getinfo(self) -> dict[str, Any]:
        track, artist = request.values.get("track", "").strip(), request.values.get("artist", "").strip()
        info = storage.music_item("song", artist, track)
        if not info:
            raise Refused(6, "Track not found", 404)
        return {"track": {
            "name": info["track"], "artist": {"name": info["artist"]}, "duration": str(info["duration"] * 1000),
            "userplaycount": str(info["plays"]), "userloved": "1" if info["loved"] else "0",
            "album": {"artist": info["artist"], "title": info["album"], "image": _cover(info["artwork"])},
        }}

    def user_getinfo(self) -> dict[str, Any]:
        return {"user": {
            "name": storage.username_here(), "realname": "", "url": request.host_url, "image": _cover(""), "country": "", "age": "0", "gender": "n",
            "subscriber": "0", "playcount": str(storage.plays_count()), "playlists": "0", "bootstrap": "0",
            "registered": {"unixtime": str(storage.first_play()), "#text": storage.first_play()},
        }}

    def user_getrecenttracks(self) -> dict[str, Any]:
        since, until = _number(request.values.get("from")), _number(request.values.get("to")) or 2**40
        total = storage.count_between(since, until)
        limit, offset, page, attr = _pages(total)
        rows = [self._recent(p) for p in storage.plays_page(since, until, limit, offset)]
        live = self._playing() if page == 1 else None
        if live and live.get("playing"):
            row = self._recent({**live, "played_at": 0})
            row.pop("date")
            rows.insert(0, {**row, "@attr": {"nowplaying": "true"}})
        return {"recenttracks": {"@attr": attr, "track": rows}}

    @staticmethod
    def _recent(play: dict[str, Any]) -> dict[str, Any]:
        at = int(play["played_at"])
        return {
            "artist": {"mbid": "", "#text": play["artist"]}, "name": play["track"], "mbid": "", "album": {"mbid": "", "#text": play.get("album") or ""},
            "url": "", "streamable": "0", "image": _cover(play.get("artwork") or ""),
            "date": {"uts": str(at), "#text": time.strftime("%d %b %Y, %H:%M", time.gmtime(at))},
        }

    def _top(self, kind: str, outer: str, inner: str) -> dict[str, Any]:
        days = PERIODS.get(request.values.get("period", "overall"), 0)
        since = int(time.time()) - days * 86400 if days else 0
        limit, offset, _, attr = _pages(storage.chart(kind, since, limit=1)["total"])
        rows = []
        for i, r in enumerate(storage.chart(kind, since, limit=limit, offset=offset)["items"]):
            row = {"name": r[{"artist": "artist", "album": "album", "song": "track"}[kind]], "playcount": str(r["plays"]), "mbid": "", "url": "", "@attr": {"rank": str(offset + i + 1)}}
            if kind != "artist":
                row["artist"] = {"name": r["artist"], "mbid": "", "url": ""}
                row["image"] = _cover(r["artwork"])
            rows.append(row)
        return {outer: {"@attr": attr, inner: rows}}

    def user_gettopartists(self) -> dict[str, Any]:
        return self._top("artist", "topartists", "artist")

    def user_gettopalbums(self) -> dict[str, Any]:
        return self._top("album", "topalbums", "album")

    def user_gettoptracks(self) -> dict[str, Any]:
        return self._top("song", "toptracks", "track")

    def user_getlovedtracks(self) -> dict[str, Any]:
        limit, offset, _, attr = _pages(storage.loved_songs(limit=1)["total"])
        return {"lovedtracks": {"@attr": attr, "track": [
            {"name": r["track"], "mbid": "", "url": "", "artist": {"name": r["artist"], "mbid": "", "url": ""}, "image": _cover(r["artwork"]),
             "date": {"uts": str(r["loved_at"]), "#text": time.strftime("%d %b %Y, %H:%M", time.gmtime(r["loved_at"]))}}
            for r in storage.loved_songs(limit=limit, offset=offset)["items"]
        ]}}


WRITES = {"track.scrobble", "track.updatenowplaying", "track.love", "track.unlove"}
READS = {
    "track.getinfo", "user.getinfo", "user.getrecenttracks", "user.gettopartists", "user.gettopalbums", "user.gettoptracks", "user.getlovedtracks",
}


def _key_for(space: str) -> str:
    with people.acting_as(space):
        return storage.get_config("webhook_token")


def _sign_in(username: str, password: str, auth: str) -> tuple[str, str]:
    ip = request.remote_addr or "unknown"
    if limiter.is_blocked(ip)[0]:
        raise Refused(29, "Too many tries. Wait a few minutes.", 429)
    user = next((u for u in storage.list_users() if u["username"].lower() == username.strip().lower() and not u["suspended"]), None)
    if user:
        key = _key_for(user["space"])
        if password and (_same(password, key) or storage.authenticate_user(user["username"], password)):
            return user["username"], key
        if auth and _same(auth.lower(), _md5(user["username"].lower() + _md5(key))):
            return user["username"], key
    limiter.record_failure(ip)
    raise Refused(4, "Wrong username or password.", 403)


def _session(username: str, key: str) -> dict[str, Any]:
    return {"session": {"name": username, "key": key, "subscriber": "0"}}


def _new_token() -> str:
    token = secrets.token_hex(16)
    _remember(token)
    return token


def _remember(token: str) -> None:
    now = time.time()
    with _lock:
        for old in [t for t, w in _waiting.items() if w["until"] < now]:
            del _waiting[old]
        while len(_waiting) >= 500:
            _waiting.pop(next(iter(_waiting)))
        _waiting.setdefault(token, {"until": now + WAIT_SECONDS, "space": None})


def _collect(token: str) -> dict[str, Any]:
    with _lock:
        found = _waiting.get(token)
        if not found or found["until"] < time.time():
            raise Refused(15, "This token has expired.", 403)
        if found["space"] is None:
            raise Refused(14, "This token has not been approved yet.", 403)
        del _waiting[token]
    with people.acting_as(found["space"]):
        return _session(storage.username_here(), storage.get_config("webhook_token"))


def _safe_callback(url: str) -> str:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return ""
    if not re.fullmatch(r"[a-z][a-z0-9+.-]*", parsed.scheme or "") or parsed.scheme in ("javascript", "data", "vbscript", "file", "blob", "about"):
        return ""
    return url


def build(let_in: Callable[[str], bool], methods: Methods) -> Blueprint:
    pages = Blueprint("lastfmapi", __name__)

    @pages.route("/2.0", methods=["GET", "POST"], strict_slashes=False)
    def two():
        values = request.values
        name = values.get("method", "").strip().lower()
        try:
            if name == "auth.getmobilesession":
                if request.method != "POST":
                    raise Refused(3, "Send this as POST.", 405)
                return _reply(_session(*_sign_in(values.get("username", ""), values.get("password", ""), values.get("authToken", ""))))
            if name == "auth.gettoken":
                return _reply({"token": _new_token()})
            if name == "auth.getsession":
                return _reply(_collect(values.get("token", "")))
            if name not in WRITES | READS:
                raise Refused(3, "Invalid method. Nowheard doesn't offer this one.")
            if name in WRITES and request.method != "POST":
                raise Refused(3, "Send this as POST.", 405)
            if not let_in(values.get("sk", "")):
                raise Refused(9, "Invalid session key. Sign in again.", 403)
            return _reply(getattr(methods, name.replace(".", "_"))())
        except Refused as exc:
            return _reply({"error": exc.code, "message": str(exc)}, exc.status)

    @pages.route("/api/auth", methods=["GET", "POST"], strict_slashes=False)
    def approve():
        if g.user is None:
            session["after_login"] = request.full_path
            return redirect("/login")
        token = request.values.get("token", "").strip()
        callback = _safe_callback(request.values.get("cb", "").strip())
        if not token and not callback:
            return render_template("approve.html", state="bad", where=""), 400
        if request.method == "GET":
            host = urllib.parse.urlparse(callback).netloc if callback.startswith("http") else callback.partition(":")[0]
            return render_template("approve.html", state="ask", token=token, callback=callback, where=host)
        if token:
            with _lock:
                known = token in _waiting
            if not known:
                return render_template("approve.html", state="bad", where=""), 400
        else:
            token = _new_token()
        with _lock:
            _waiting[token]["space"] = people.current()
        if callback:
            return redirect(callback + ("&" if "?" in callback else "?") + "token=" + token)
        return render_template("approve.html", state="done", where="")

    def lines(*parts: str) -> Response:
        return Response("\n".join(parts) + "\n", mimetype="text/plain")

    @pages.before_app_request
    def handshake():
        if request.path != "/" or request.args.get("hs") != "true":
            return None
        args = request.args
        if not args.get("p", "").startswith("1.2"):
            return lines("FAILED Use protocol 1.2.1")
        ip = request.remote_addr or "unknown"
        if limiter.is_blocked(ip)[0]:
            return lines("FAILED Too many tries. Wait a few minutes.")
        stamp = args.get("t", "")
        if abs(time.time() - _number(stamp)) > 3600:
            return lines("BADTIME")
        for user in storage.list_users():
            if user["username"].lower() == args.get("u", "").strip().lower() and not user["suspended"]:
                key = _key_for(user["space"])
                if _same(args.get("a", "").lower(), _md5(_md5(key) + stamp)):
                    base = request.host_url.rstrip("/")
                    return lines("OK", key, f"{base}/nowplaying_1.2.1", f"{base}/protocol_1.2.1")
        limiter.record_failure(ip)
        return lines("BADAUTH")

    @pages.route("/nowplaying_1.2.1", methods=["POST"])
    def old_now_playing():
        form = request.form
        if not let_in(form.get("s", "")):
            return lines("BADSESSION")
        song = _song(form.get("t", "").strip(), form.get("a", "").strip(), form.get("b", "").strip(), form.get("l"), 0, _app_name())
        if song:
            methods._scrobble([song], True)
        return lines("OK")

    @pages.route("/protocol_1.2.1", methods=["POST"])
    def old_submit():
        if not let_in(request.form.get("s", "")):
            return lines("BADSESSION")
        app, now, songs = _app_name(), time.time(), []
        for row in _rows(request.form, ("a", "t", "b", "l", "i")):
            start = _number(row.get("i"))
            song = _song(row.get("t", ""), row.get("a", ""), row.get("b", ""), row.get("l"), start, app)
            if song and 946684800 <= start <= now + 86400:
                songs.append(song)
        if not songs:
            return lines("FAILED No songs in the request")
        methods._scrobble(songs, False)
        return lines("OK")

    return pages
