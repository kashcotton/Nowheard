from __future__ import annotations

import time
from functools import wraps
from typing import Any, Callable

from flask import Blueprint, abort, g, jsonify, render_template, request

import accounts
import hosted
import mailer
import netguard
import people
import storage
import watch


def build(admin_required: Callable, stop_work: Callable[[str], None], wake: Callable[[], None]) -> Blueprint:
    pages = Blueprint("admin", __name__)

    def only_admins(fn: Callable) -> Callable:
        inner = admin_required(fn)

        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if not hosted.on():
                abort(404)
            return inner(*args, **kwargs)

        return wrapper

    @pages.route("/admin")
    @only_admins
    def page():
        return render_template("admin.html", active_nav="admin")

    @pages.route("/api/admin/health")
    @only_admins
    def health():
        now = watch.health()
        return jsonify({"health": now, "warnings": [{"id": w["id"], "text": w["text"]} for w in watch.warnings(now)], "at": int(time.time())})

    @pages.route("/api/admin/people")
    @only_admins
    def everyone():
        rows = watch.everyone()
        for row in rows:
            row["you"] = row["id"] == g.user["id"]
        return jsonify({"items": rows, "totals": watch.totals(rows), "invites": storage.list_invites(), "signups": {"mode": accounts.mode(), "email": mailer.ready()}})

    @pages.route("/api/admin/problems", methods=["GET", "DELETE"])
    @only_admins
    def problems():
        if request.method == "DELETE":
            watch.clear_problems()
            return jsonify({"ok": True})
        return jsonify({"items": watch.problems()})

    @pages.route("/api/admin/people/<int:user_id>/suspend", methods=["POST"])
    @only_admins
    def suspend(user_id: int):
        on = (request.get_json(silent=True) or {}).get("on") is True
        user = storage.get_user_by_id(user_id)
        if not user:
            return jsonify({"ok": False, "error": "That person doesn't exist."}), 404
        if user["id"] == g.user["id"] or user["space"] == people.MAIN:
            return jsonify({"ok": False, "error": "You can't suspend this account."}), 400
        storage.set_suspended(user_id, on)
        if on:
            stop_work(user["space"])
        wake()
        return jsonify({"ok": True})

    @pages.route("/api/admin/alerts", methods=["GET", "POST"])
    @only_admins
    def alerts():
        if request.method == "GET":
            return jsonify({"on": bool(watch.alert_address())})
        address = str((request.get_json(silent=True) or {}).get("address") or "").strip()[:500]
        if address:
            if not address.startswith("https://"):
                return jsonify({"ok": False, "error": "Enter an address that starts with https://."}), 400
            if problem := netguard.problem(address):
                return jsonify({"ok": False, "error": problem}), 400
            try:
                watch.tell(address, "Alerts are on. You'll get a message here when the service needs attention.")
            except Exception:
                return jsonify({"ok": False, "error": "That address didn't accept a test message. Check it and try again."}), 400
        with people.acting_as(people.MAIN):
            storage.set_config("service_alert_url", address)
        return jsonify({"ok": True, "on": bool(address)})

    return pages
