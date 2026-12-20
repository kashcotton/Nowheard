import logging
import time
import unittest
from unittest.mock import patch

import requests

import app
import mailer
import netguard
import people
import sources
import storage
import watch
from test_hosted import HOME, HostedCase


class AdminCase(HostedCase):
    def setUp(self):
        super().setUp()
        watch._fresh.clear()
        watch._facts.update(at=0.0, people={})
        watch._told.clear()
        watch._warned_before = set()
        self.boss, self.member = self.web(self.anna), self.web(self.ben)

    def call(self, client, method, path, body=None):
        return getattr(client, method)(path, json=body, base_url=HOME, headers=self.h)

    def suspend(self, user, on=True):
        return self.call(self.boss, "post", f"/api/admin/people/{user['id']}/suspend", {"on": on})

    def play(self, user, title="Secret Song", artist="Hidden Artist", ago=0):
        with people.acting_as(user["space"]):
            storage.record_play("plex", title, artist, "", "", title.lower(), int(time.time()) - ago, 200)


class DoorTests(AdminCase):
    PATHS = ("/admin", "/api/admin/health", "/api/admin/people", "/api/admin/problems", "/api/admin/alerts")

    def test_only_admins_on_a_hosted_server(self):
        for path in self.PATHS:
            self.assertEqual(self.call(self.boss, "get", path).status_code, 200, path)
            self.assertIn(self.call(self.member, "get", path).status_code, (302, 403), path)
            self.assertIn(self.call(self.web(), "get", path).status_code, (302, 401), path)
        for path in ("/api/admin/alerts", f"/api/admin/people/{self.anna['id']}/suspend"):
            self.assertEqual(self.call(self.member, "post", path, {"on": True}).status_code, 403)
        self.assertEqual(self.call(self.member, "delete", "/api/admin/problems").status_code, 403)
        self.assertIn(b'href="/admin"', self.boss.get("/account", base_url=HOME).data)
        self.assertNotIn(b'href="/admin"', self.member.get("/account", base_url=HOME).data)

    def test_absent_when_self_hosted(self):
        with patch.dict("os.environ", {"NOWHEARD_HOSTED": ""}):
            client = self.sign_in(self.anna)
            for path in self.PATHS:
                self.assertEqual(client.get(path).status_code, 404)
            page = client.get("/account").data
            self.assertNotIn(b'href="/admin"', page)
            self.assertIn(b"Invite Someone", page)


class SuspendTests(AdminCase):
    def test_a_suspended_person_is_locked_out_and_keeps_their_history(self):
        self.play(self.ben)
        with people.acting_as(self.ben["space"]):
            token = storage.get_config("webhook_token")
            storage.set_config("extension_token", "e" * 48)
        listen = {"track": "New", "artist": "One"}
        head = {"Authorization": f"Bearer {token}"}
        outside = self.web()
        self.assertEqual(outside.post("/api/scrobble", json=listen, headers=head, base_url=HOME).status_code, 200)
        self.assertEqual(self.member.get("/api/status", base_url=HOME).status_code, 200)
        self.assertTrue(self.suspend(self.ben).get_json()["ok"])
        self.assertEqual(self.member.get("/api/status", base_url=HOME).status_code, 401)
        for path, body, auth in (
            ("/api/scrobble", listen, head), ("/1/submit-listens", {"listen_type": "single", "payload": []}, {"Authorization": f"Token {token}"}),
            (f"/api/webhook/jellyfin?token={token}", {}, {}), ("/api/extension/web", {"plays": []}, {"Authorization": f"Bearer {'e' * 48}"}),
        ):
            self.assertEqual(outside.post(path, json=body, headers=auth, base_url=HOME).status_code, 401, path)
        got = outside.post("/login", data={"username": "ben", "password": "longpassword1"}, base_url=HOME)
        self.assertEqual(got.status_code, 403)
        self.assertIn(b"suspended", got.data)
        wrong = outside.post("/login", data={"username": "ben", "password": "nope-nope"}, base_url=HOME)
        self.assertNotIn(b"suspended", wrong.data)
        for password in ("longpassword1", token):
            self.assertNotIn(token, outside.post("/2.0/", data={"method": "auth.getMobileSession", "username": "ben", "password": password, "api_key": "x" * 32}, base_url=HOME).get_data(as_text=True))
        self.assertNotIn(self.ben["space"], storage.working_spaces())
        self.assertTrue(self.suspend(self.ben, False).get_json()["ok"])
        self.assertEqual(outside.post("/api/scrobble", json={"track": "Back", "artist": "One"}, headers=head, base_url=HOME).status_code, 200)
        self.assertIsNotNone(storage.authenticate_user("ben", "longpassword1"))
        with people.acting_as(self.ben["space"]):
            self.assertEqual(storage.plays_count(), 3)

    def test_nothing_is_checked_for_them(self):
        seen = []
        with patch.object(app, "_active_pollers", lambda cfg: [("plex", lambda c: seen.append(people.current()) or 0)]):
            self.suspend(self.ben)
            schedule = app.PollSchedule()
            schedule.check()
            schedule.finish()
        self.assertEqual(seen, [people.MAIN])
        self.assertEqual((schedule.pace()["ran"] >= 1, schedule.pace()["waiting"]), (True, 0))

    def test_old_links_and_resets_stop_working(self):
        storage.set_email(self.ben["id"], "ben@example.com")
        code = storage.create_invite(user_id=self.ben["id"])["code"]
        self.suspend(self.ben)
        self.assertEqual(self.web().get(f"/join/{code}", base_url=HOME).status_code, 404)
        self.assertEqual(self.call(self.boss, "post", f"/api/users/{self.ben['id']}/reset").status_code, 400)
        self.web().post("/forgot", data={"email": "ben@example.com", "csrf_token": "tok"}, base_url=HOME)
        self.assertEqual(self.sent, [])

    def test_the_main_account_and_yourself_are_safe(self):
        self.assertEqual(self.suspend(self.anna).status_code, 400)
        storage.update_user_role(self.ben["id"], "admin")
        other = self.web(storage.get_user_by_id(self.ben["id"]))
        with other.session_transaction(base_url=HOME) as sess:
            sess["session_version"] = storage.get_user_by_id(self.ben["id"])["session_version"]
        for user in (self.anna, self.ben):
            self.assertEqual(self.call(other, "post", f"/api/admin/people/{user['id']}/suspend", {"on": True}).status_code, 400)
        self.assertEqual(self.call(self.boss, "post", "/api/admin/people/999/suspend", {"on": True}).status_code, 404)


class PrivacyTests(AdminCase):
    def test_no_music_anywhere_on_the_page(self):
        self.play(self.ben, ago=3 * 86400)
        with people.acting_as(self.ben["space"]):
            storage.set_config("plex_url", "https://bens-house.example.net")
            logger = logging.getLogger("nowheard.pipeline")
            logger.warning("Queued to DLQ (%s): %s — %s (%s)", "lastfm", "Secret Song", "Hidden Artist", "HTTP 500 at https://bens-house.example.net")
            logging.getLogger("nowheard").warning("%s poll failed: %s", "plex", requests.exceptions.ConnectionError("https://bens-house.example.net refused"))
            logging.getLogger("nowheard").warning("Something new about %s at %s", "Secret Song", "https://bens-house.example.net")
            logging.getLogger("somelibrary").error("https://bens-house.example.net?token=abc Secret Song")
        handler = watch.ProblemHandler()
        for record in (logging.makeLogRecord({"name": "nowheard", "levelno": 30, "levelname": "WARNING", "msg": "Broken %s %d", "args": ("only one",)}),):
            handler.emit(record)
        text = "".join(self.call(self.boss, "get", path).get_data(as_text=True) for path in DoorTests.PATHS)
        for secret in ("Secret", "Hidden", "bens-house", "token=abc", self.ben["space"]):
            self.assertNotIn(secret, text)
        self.assertNotIn(b"Secret", (storage.DB_PATH.parent / "service.db").read_bytes())
        what = {p["what"]: p for p in self.call(self.boss, "get", "/api/admin/problems").get_json()["items"]}
        self.assertEqual(what["Plex check failed: couldn't connect"]["people"], 1)
        self.assertIn("Last.fm didn't take a scrobble. It will be sent again.", what)
        self.assertIn("Message from somelibrary", what)

    def test_people_show_days_and_sizes_only(self):
        self.play(self.ben, ago=3 * 86400)
        rows = self.call(self.boss, "get", "/api/admin/people").get_json()
        ben = next(r for r in rows["items"] if r["username"] == "ben")
        self.assertEqual(set(ben), {"id", "username", "email", "role", "main", "suspended", "joined", "signed_in", "heard_days", "size", "you"})
        self.assertEqual((ben["heard_days"], ben["you"], ben["size"] > 0), (3, False, True))
        self.assertEqual((rows["totals"]["accounts"], rows["totals"]["active"], rows["totals"]["new"]), (2, 1, 2))


class ProblemTests(AdminCase):
    def test_grouped_kept_and_forgotten(self):
        for user in (self.anna, self.ben):
            with people.acting_as(user["space"]):
                for _ in range(3):
                    logging.getLogger("nowheard").warning("%s poll failed: %s", "jellyfin", requests.exceptions.ReadTimeout("x"))
        watch.write_down()
        with people.acting_as(self.ben["space"]):
            logging.getLogger("nowheard").warning("%s poll failed: %s", "jellyfin", requests.exceptions.ReadTimeout("x"))
        found = watch.problems()
        self.assertEqual([(p["what"], p["count"], p["people"], p["bad"]) for p in found], [("Jellyfin check failed: it took too long", 7, 2, 0)])
        watch.forget(self.ben["space"])
        self.assertEqual(watch.problems()[0]["people"], 1)
        with patch.object(watch.time, "time", lambda now=time.time(): now + 8 * 86400):
            self.assertEqual(watch.problems(), [])

    def test_page_errors_say_where_but_not_what(self):
        app.app.config["PROPAGATE_EXCEPTIONS"] = False
        self.addCleanup(app.app.config.__setitem__, "PROPAGATE_EXCEPTIONS", None)
        with patch.object(storage, "plays_count", side_effect=RuntimeError("Secret Song")), patch.object(app, "_db_snapshot", side_effect=RuntimeError("Secret Song")):
            self.assertEqual(self.member.get("/api/status", base_url=HOME).status_code, 500)
        what = watch.problems()[0]
        self.assertRegex(what["what"], r"^Page error in \w+: RuntimeError in app\.py, line \d+$")
        self.assertEqual((what["bad"], what["people"]), (1, 1))

    def test_blocked_addresses_and_floods(self):
        inner = netguard.Blocked("10.0.0.1")
        outer = requests.exceptions.ConnectionError("x")
        outer.__cause__ = inner
        self.assertEqual(watch._why(outer), "the address isn't allowed")
        for i in range(watch.MOST_KINDS + 50):
            logging.getLogger("nowheard").warning("Kind %d of problem" if i < 0 else f"Kind {'x' * (i % 190)}{i} happened")
        self.assertLessEqual(len(watch._fresh), watch.MOST_KINDS)

    def test_clearing_and_self_hosted_quiet(self):
        logging.getLogger("nowheard").error("Trouble")
        self.assertEqual(len(watch.problems()), 1)
        self.call(self.boss, "delete", "/api/admin/problems")
        self.assertEqual(watch.problems(), [])
        with patch.dict("os.environ", {"NOWHEARD_HOSTED": ""}):
            logging.getLogger("nowheard").error("Trouble")
        self.assertEqual(watch._fresh, {})


class HealthTests(AdminCase):
    GOOD = {"memory": {"used": 1, "total": 10}, "load": 0.1, "cores": 4, "disk": {"free": 50 * 1024**3, "total": 100 * 1024**3}, "up": 5, "checks": {"ran": 5, "slowest": 1, "waiting": 0}, "mail": {"ready": True, "failing": False}}

    def ids(self, **over):
        return [w["id"] for w in watch.warnings(self.GOOD | over)]

    def test_warnings(self):
        self.assertEqual(self.ids(), [])
        self.assertEqual(self.ids(disk={"free": 1024**3, "total": 100 * 1024**3}), ["disk"])
        self.assertEqual(self.ids(memory={"used": 95, "total": 100}, load=9), ["memory", "load"])
        self.assertEqual(self.ids(memory=None, checks={}), [])
        self.assertEqual(self.ids(checks={"slowest": 90}, mail={"ready": True, "failing": True}), ["checks", "mail"])
        with patch.dict("os.environ", {"NOWHEARD_MAX_PEOPLE": "2"}):
            self.assertEqual(self.ids(), ["full"])

    def test_reads_container_memory(self):
        files = {"/sys/fs/cgroup/memory.max": "1000\n", "/sys/fs/cgroup/memory.current": "700\n", "/sys/fs/cgroup/memory.stat": "anon 5\ninactive_file 200\n"}
        with patch.object(watch, "_read", lambda p: files.get(p, "")):
            self.assertEqual(watch.memory(), {"used": 500, "total": 1000})
        with patch.object(watch, "_read", lambda p: "MemTotal: 100 kB\nMemAvailable: 40 kB\n" if p == "/proc/meminfo" else "max\n" if p.endswith("max") else ""):
            self.assertEqual(watch.memory(), {"used": 60 * 1024, "total": 100 * 1024})

    def test_late_checks_are_noticed_even_when_stuck(self):
        schedule = app.PollSchedule()
        schedule._queued[("a", "plex")] = time.monotonic() - 100
        self.assertGreater(schedule.pace()["slowest"], 99)
        schedule.forget("a")
        self.assertEqual(schedule.pace()["slowest"], 0)
        schedule.finish()

    def test_mail_state(self):
        with patch.dict(mailer._last, {"sent": 5.0, "failed": 9.0}):
            self.assertTrue(mailer.state()["failing"])
        with patch.dict(mailer._last, {"sent": 9.0, "failed": 5.0}):
            self.assertFalse(mailer.state()["failing"])


class AlertTests(AdminCase):
    def setUp(self):
        super().setUp()
        self.told = []
        p = patch.object(sources, "post_alert", lambda url, service, message, text: self.told.append(message))
        p.start()
        self.addCleanup(p.stop)

    def test_saving_checks_the_address(self):
        ok = patch.object(netguard, "problem", lambda url: "Private." if "192.168" in url else "")
        with ok:
            for bad in ("http://ntfy.sh/x", "ntfy", "https://192.168.1.4/x"):
                self.assertEqual(self.call(self.boss, "post", "/api/admin/alerts", {"address": bad}).status_code, 400)
            self.assertTrue(self.call(self.boss, "post", "/api/admin/alerts", {"address": "https://ntfy.sh/mine"}).get_json()["on"])
            self.assertEqual(len(self.told), 1)
            with patch.object(sources, "post_alert", side_effect=requests.exceptions.HTTPError("no")):
                self.assertEqual(self.call(self.boss, "post", "/api/admin/alerts", {"address": "https://ntfy.sh/other"}).status_code, 400)
        self.assertEqual(watch.alert_address(), "https://ntfy.sh/mine")
        self.assertNotIn("ntfy", self.call(self.boss, "get", "/api/admin/alerts").get_data(as_text=True))
        with storage.connect_main() as conn:
            self.assertNotIn("ntfy", conn.execute("SELECT value FROM config WHERE key = 'service_alert_url'").fetchone()[0])
        self.assertFalse(self.call(self.boss, "post", "/api/admin/alerts", {"address": ""}).get_json()["on"])

    def test_tells_once_and_only_when_it_lasts(self):
        storage.set_config("service_alert_url", "https://ntfy.sh/mine")
        bad = HealthTests.GOOD | {"disk": {"free": 1, "total": 100 * 1024**3}}
        with patch.object(watch, "health", lambda: bad):
            watch.look()
            self.assertEqual(self.told, [])
            watch.look()
            watch.look()
            self.assertEqual(len(self.told), 1)
            watch._told.clear()
            watch.look()
            self.assertEqual(len(self.told), 1)
            with patch.object(watch.time, "time", lambda now=time.time(): now + 13 * 3600):
                watch.look()
            self.assertEqual(len(self.told), 2)


if __name__ == "__main__":
    unittest.main()
