from __future__ import annotations

import csv
import hmac
import io
import json
import logging
import tempfile
import zipfile
from datetime import datetime, timezone
from functools import wraps
from typing import Any, Callable

from flask import Blueprint, Response, abort, g, jsonify, redirect, render_template, request, send_file, session, url_for

import backups
import hosted
import mailer
import people
import security
import storage

log = logging.getLogger("nowheard.accounts")
MODES = ("closed", "invite", "open")


def mode() -> str:
    with people.acting_as(people.MAIN):
        found = storage.get_config("signups")
    return found if found in MODES else "invite"


def full() -> bool:
    return storage.user_count() >= hosted.most_people()


def _link(path: str) -> str:
    return hosted.address() + path


def _may_mail(to: str) -> bool:
    return hosted.mails.take(to.lower()) and hosted.mails_all.take("all")


def send_reset(user: dict[str, Any]) -> bool:
    if user.get("suspended") or not user.get("email") or not mailer.ready() or not _may_mail(user["email"]):
        return False
    code = storage.create_invite(user_id=user["id"], hours=1)["code"]
    mailer.send(
        user["email"], "Choose a New Password",
        [f"Someone asked to reset the password for {user['username']} on Nowheard. This link works once, for one hour.", "If that wasn't you, you can ignore this email. Your password stays the same."],
        "Choose Password", _link(url_for("join_page", code=code)),
    )
    return True


def begin_sign_up(username: str, email: str, password: str, confirm: str, invite: str = "") -> None:
    if problem := hosted.name_problem(username):
        raise ValueError(problem)
    email = mailer.clean(email)
    if password != confirm:
        raise ValueError("Passwords don't match.")
    storage.check_password(password)
    if storage.name_taken(username):
        raise ValueError("That username is taken.")
    sealed = security.hash_password(password)
    if not _may_mail(email):
        return
    if storage.user_by_email(email):
        mailer.send(
            email, "You Already Have an Account",
            ["Someone tried to create a Nowheard account with this email, but you already have one. You can sign in, or reset your password from the sign-in page.", "If that wasn't you, you can ignore this email."],
            "Sign In", _link("/login"),
        )
        return
    code = storage.save_email_link(email, 24, username=username, password_hash=sealed, invite=invite)
    mailer.send(
        email, "Confirm Your Email",
        [f"Confirm this is your email to finish creating your Nowheard account, {username}. The link works for 24 hours.", "If you didn't sign up, you can ignore this email and nothing will be created."],
        "Confirm Email", _link(url_for("accounts.confirm", code=code)),
    )


def export_file() -> Any:
    out = tempfile.SpooledTemporaryFile(max_size=8 * 1024**2)
    user = storage.get_user_by_id(g.user["id"]) or {}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as box:
        about = {k: user.get(k) for k in ("username", "email", "created_at", "last_login")}
        box.writestr("account.json", json.dumps(about, indent=2))
        settings = {k: v for k, v in sorted(storage.get_all_config().items()) if v and k not in security.SENSITIVE_KEYS and storage.own_value(k)}
        box.writestr("settings.json", json.dumps(settings, indent=2))
        with box.open("scrobbles.csv", "w", force_zip64=True) as raw, io.TextIOWrapper(raw, "utf-8", newline="") as text:
            rows = csv.writer(text)
            rows.writerow(["date", "played_at", "track", "artist", "album", "duration", "source"])
            for p in storage.iter_plays():
                when = datetime.fromtimestamp(p["played_at"], tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                rows.writerow([when, *(p[k] for k in ("played_at", "track", "artist", "album", "duration", "source"))])
        box.writestr("loved.json", json.dumps(storage.loved_songs(limit=1_000_000)["items"], ensure_ascii=False, indent=2))
        box.writestr("nowheard-backup.db", backups.create())
    out.seek(0)
    return out


def build(start_session: Callable[[dict], None], remove: Callable[[dict], None], error_page: Callable[[int, str, str], Any]) -> Blueprint:
    pages = Blueprint("accounts", __name__)

    def only_hosted(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if not hosted.on():
                abort(404)
            return fn(*args, **kwargs)

        return wrapper

    def signed_in(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if g.user is None or not g.user.get("id"):
                return jsonify({"error": "unauthorized"}), 401
            return fn(*args, **kwargs)

        return only_hosted(wrapper)

    def same_form() -> bool:
        return hmac.compare_digest(request.form.get("csrf_token", "").encode(), (session.get("csrf_token") or "-").encode())

    def who() -> str:
        return request.remote_addr or "unknown"

    def private(page: str, status: int = 200) -> Response:
        resp = Response(page, status=status)
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @pages.route("/signup", methods=["GET", "POST"])
    @only_hosted
    def sign_up():
        if g.user is not None:
            return redirect(url_for("index"))
        why = "closed" if not mailer.ready() or mode() == "closed" else "full" if full() else "invite" if mode() == "invite" else ""
        if why:
            return render_template("signup.html", state=why)
        form, error = {"username": "", "email": ""}, None
        if request.method == "POST":
            form = {k: request.form.get(k, "").strip() for k in form}
            if not same_form():
                error = "That page was open too long. Try again."
            elif not hosted.sign_ups.take(who()):
                error = "Too many tries. Wait a while and try again."
            else:
                try:
                    begin_sign_up(form["username"], form["email"], request.form.get("password", ""), request.form.get("confirm", ""))
                except ValueError as exc:
                    error = str(exc)
                else:
                    return render_template("signup.html", state="sent", email=form["email"])
        return render_template("signup.html", state="form", error=error, **form), 400 if error else 200

    @pages.route("/confirm/<code>", methods=["GET", "POST"])
    @only_hosted
    def confirm(code: str):
        found = storage.email_link(code)
        if not found:
            if not hosted.sign_ins.take(who()):
                return error_page(429, "Too Many Tries", "Wait a few minutes and try again.")
            return error_page(404, "This Link Has Expired", "It was already used, or it's too old. Sign in, or start again.")
        error, name = None, found["username"]
        if request.method == "POST":
            if not same_form():
                error = "That page was open too long. Try again."
            elif found["user_id"]:
                try:
                    storage.finish_email_change(code)
                except ValueError as exc:
                    error = str(exc)
                else:
                    return private(render_template("signup.html", state="email-done", email=found["email"]))
            elif full():
                error = "Nowheard is full right now. Try again later."
            else:
                name = request.form.get("username", "").strip() or name
                try:
                    user = storage.finish_sign_up(code, name, mode() != "open")
                except ValueError as exc:
                    error = str(exc)
                else:
                    start_session(user)
                    return redirect(url_for("setup_page"))
        taken = not found["user_id"] and storage.name_taken(name)
        page = render_template("signup.html", state="email" if found["user_id"] else "confirm", error=error, email=found["email"], username=name, pick=taken or bool(error))
        return private(page, 400 if error else 200)

    @pages.route("/forgot", methods=["GET", "POST"])
    @only_hosted
    def forgot():
        error = None
        if request.method == "POST":
            if not same_form():
                error = "That page was open too long. Try again."
            elif not hosted.sign_ups.take(who()):
                error = "Too many tries. Wait a while and try again."
            else:
                try:
                    email = mailer.clean(request.form.get("email", ""))
                except ValueError as exc:
                    error = str(exc)
                else:
                    user = storage.user_by_email(email)
                    if user:
                        send_reset(user)
                    return render_template("signup.html", state="reset-sent", email=email)
        return render_template("signup.html", state="forgot", error=error, email=request.form.get("email", "")), 400 if error else 200

    @pages.route("/api/account/email", methods=["POST"])
    @signed_in
    def change_email():
        data = request.get_json(silent=True) or {}
        if not hosted.sign_ins.take(f"user:{g.user['id']}"):
            return jsonify({"ok": False, "error": "Too many tries. Wait a few minutes."}), 429
        if not storage.verify_user_password(g.user["id"], str(data.get("password") or "")):
            return jsonify({"ok": False, "error": "That password isn't right."}), 403
        if not mailer.ready():
            return jsonify({"ok": False, "error": "This server can't send email yet."}), 400
        try:
            email = mailer.clean(str(data.get("email") or ""))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        if not _may_mail(email):
            return jsonify({"ok": False, "error": "Too many emails were sent there. Wait an hour."}), 429
        if not storage.user_by_email(email):
            code = storage.save_email_link(email, 24, user_id=g.user["id"])
            mailer.send(
                email, "Confirm Your New Email", [f"Confirm that {g.user['username']} on Nowheard should use this email. The link works for 24 hours.", "If you didn't ask for this, you can ignore it."],
                "Confirm Email", _link(url_for("accounts.confirm", code=code)),
            )
        old = g.user.get("email")
        if old and old.lower() != email.lower():
            mailer.send(old, "Your Email Is Being Changed", [f"Someone signed in as {g.user['username']} asked to change the email on your Nowheard account. It changes once they confirm the new one.", "If that wasn't you, change your password now."], "Open Account", _link("/account"))
        return jsonify({"ok": True})

    @pages.route("/api/account/export")
    @signed_in
    def export():
        if not hosted.downloads.take(str(g.user["id"])):
            return jsonify({"ok": False, "error": "You've downloaded this several times. Try again in an hour."}), 429
        resp = send_file(export_file(), mimetype="application/zip", as_attachment=True, download_name=f"nowheard-{g.user['username']}-{datetime.now():%Y-%m-%d}.zip")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @pages.route("/api/account/delete", methods=["POST"])
    @signed_in
    def delete_me():
        if not hosted.sign_ins.take(f"user:{g.user['id']}"):
            return jsonify({"ok": False, "error": "Too many tries. Wait a few minutes."}), 429
        if g.user["space"] == people.MAIN:
            return jsonify({"ok": False, "error": "The main account can't be deleted."}), 400
        if not storage.verify_user_password(g.user["id"], str((request.get_json(silent=True) or {}).get("password") or "")):
            return jsonify({"ok": False, "error": "That password isn't right."}), 403
        email, name = g.user.get("email"), g.user["username"]
        try:
            remove(g.user)
        except (ValueError, OSError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        session.clear()
        if email and mailer.ready():
            mailer.send(email, "Your Account Was Deleted", [f"{name}, your Nowheard account and everything in it has been deleted. Thanks for trying it."])
        return jsonify({"ok": True})

    @pages.route("/api/hosted/signups", methods=["POST"])
    @signed_in
    def set_mode():
        if g.user.get("role") != "admin":
            return jsonify({"error": "admin access required"}), 403
        wanted = str((request.get_json(silent=True) or {}).get("mode") or "")
        if wanted not in MODES:
            return jsonify({"ok": False, "error": "Choose an option."}), 400
        with people.acting_as(people.MAIN):
            storage.set_config("signups", wanted)
        return jsonify({"ok": True, "mode": wanted})

    return pages
