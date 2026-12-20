import io
import json
import smtplib
import socket
import sqlite3
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import requests
from werkzeug.datastructures import FileStorage

import app
import backups
import hosted
import mailer
import netguard
import people
import security
import storage
from songkeys import song_key as key
from test_people import PeopleCase

HOME = "https://music.example.org"
ENV = {
    "NOWHEARD_HOSTED": "1", "NOWHEARD_PUBLIC_URL": HOME, "NOWHEARD_SMTP_HOST": "mail.example.org", "NOWHEARD_SMTP_FROM": "Nowheard <hello@mail.example.org>",
}


class HostedCase(PeopleCase):
    def setUp(self):
        super().setUp()
        env = patch.dict("os.environ", ENV)
        env.start()
        self.addCleanup(env.stop)
        storage.reset_connections()
        self.addCleanup(storage.reset_connections)
        for name in ("anything", "sign_ins", "sign_ups", "mails", "mails_all", "downloads", "uploads", "checks"):
            old = getattr(hosted, name)
            p = patch.object(hosted, name, hosted.Allowance(old.most, old.seconds))
            p.start()
            self.addCleanup(p.stop)
        self.sent = []
        p = patch.object(mailer, "send", lambda to, subject, lines, button="", link="": self.sent.append((to, subject, link)))
        p.start()
        self.addCleanup(p.stop)

    def web(self, user=None):
        client = app.app.test_client()
        client.environ_base["HTTP_HOST"] = "music.example.org"
        client.environ_base["wsgi.url_scheme"] = "https"
        with client.session_transaction(base_url=HOME) as sess:
            sess["csrf_token"] = "tok"
            if user:
                sess.update(authed=True, user_id=user["id"], session_version=1)
        return client

    def mode(self, name):
        with people.acting_as(people.MAIN):
            storage.set_config("signups", name)

    def sign_up(self, client=None, path="/signup", **over):
        form = {"username": "cara", "email": "cara@example.com", "password": "longpassword1", "confirm": "longpassword1", "csrf_token": "tok", **over}
        return (client or self.web()).post(path, data=form, base_url=HOME)

    def follow(self, client, link, **form):
        path = link.removeprefix(HOME)
        self.assertTrue(link.startswith(HOME))
        client.get(path, base_url=HOME)
        return client.post(path, data={"csrf_token": "tok", **form}, base_url=HOME)


class SignUpTests(HostedCase):
    def test_invite_only_until_opened(self):
        self.assertIn(b"You need an invite", self.sign_up().data)
        self.mode("closed")
        self.assertIn(b"can&#39;t be created", self.sign_up().data.replace(b"can't", b"can&#39;t"))
        self.assertEqual((self.sent, storage.user_count()), ([], 2))

    def test_nothing_exists_until_the_email_is_confirmed(self):
        self.mode("open")
        client = self.web()
        self.assertIn(b"cara@example.com", self.sign_up(client).data)
        self.assertEqual(storage.user_count(), 2)
        to, subject, link = self.sent[0]
        self.assertEqual((to, subject), ("cara@example.com", "Confirm Your Email"))
        client.get(link.removeprefix(HOME), base_url=HOME)
        self.assertEqual(storage.user_count(), 2)
        self.assertEqual(self.follow(client, link).location, "/setup")
        self.assertEqual(client.get("/api/status", base_url=HOME).status_code, 200)
        user = storage.authenticate_user("CARA@example.com", "longpassword1")
        self.assertEqual((user["username"], user["role"], bool(user["space"])), ("cara", "user", True))
        self.assertEqual(client.get(link.removeprefix(HOME), base_url=HOME).status_code, 404)

    def test_an_invite_is_spent_only_on_confirming(self):
        code = storage.create_invite()["code"]
        self.sign_up(path=f"/join/{code}")
        self.assertIsNotNone(storage.get_invite(code))
        self.sign_up(path=f"/join/{code}", username="dee", email="dee@example.com")
        self.assertEqual(self.follow(self.web(), self.sent[0][2]).location, "/setup")
        self.assertIsNone(storage.get_invite(code))
        late = self.follow(self.web(), self.sent[1][2])
        self.assertIn(b"already used", late.data)
        self.assertEqual(storage.user_count(), 3)

    def test_a_taken_email_is_not_given_away(self):
        self.mode("open")
        storage.set_email(self.ben["id"], "ben@example.com")
        new, old = self.sign_up(), self.sign_up(username="dee", email="BEN@example.com")
        same = lambda r, mail: r.get_data(as_text=True).replace(mail, "X")
        self.assertEqual(same(new, "cara@example.com"), same(old, "BEN@example.com"))
        self.assertEqual(self.sent[1][1], "You Already Have an Account")

    def test_bad_details_are_explained(self):
        self.mode("open")
        for over, words in (
            ({"username": "a b"}, "letters"), ({"username": "Support"}, "taken"), ({"username": "BEN"}, "taken"), ({"email": "nope"}, "valid email"),
            ({"email": "a@b.co\r\nBcc: x@y.zz"}, "valid email"), ({"password": "short", "confirm": "short"}, "8 characters"), ({"confirm": "other"}, "match"), ({"csrf_token": "x"}, "open too long"),
        ):
            res = self.sign_up(**over)
            self.assertEqual(res.status_code, 400)
            self.assertIn(words, res.get_data(as_text=True))
        self.assertEqual(self.sent, [])

    def test_name_taken_while_waiting_can_be_changed(self):
        self.mode("open")
        self.sign_up()
        self.sign_up(email="other@example.com")
        self.follow(self.web(), self.sent[0][2])
        client = self.web()
        self.assertIn(b"That username is taken", self.follow(client, self.sent[1][2]).data)
        self.assertEqual(self.follow(client, self.sent[1][2], username="cara2").location, "/setup")

    def test_limits(self):
        self.mode("open")
        for i in range(7):
            self.sign_up(username=f"p{i}x")
        self.assertEqual(len(self.sent), 4)
        for i in range(8):
            last = self.sign_up(username=f"q{i}x", email=f"q{i}@example.com")
        self.assertIn(b"Too many tries", last.data)
        with patch.dict("os.environ", {"NOWHEARD_MAX_PEOPLE": "2"}):
            self.assertIn(b"no room", self.sign_up().data)

    def test_off_without_email(self):
        self.mode("open")
        with patch.dict("os.environ", {"NOWHEARD_SMTP_HOST": ""}):
            self.assertIn(b"Sign-Ups Are Closed", self.sign_up().data)


class AccountTests(HostedCase):
    def test_reset_by_email(self):
        storage.set_email(self.ben["id"], "ben@example.com")
        ask = lambda mail: self.web().post("/forgot", data={"email": mail, "csrf_token": "tok"}, base_url=HOME).get_data(as_text=True).replace(mail, "X")
        self.assertEqual(ask("ben@example.com"), ask("nobody@example.com"))
        self.assertEqual(len(self.sent), 1)
        res = self.web().post(self.sent[0][2].removeprefix(HOME), data={"password": "newpassword1", "confirm": "newpassword1", "csrf_token": "tok"}, base_url=HOME)
        self.assertEqual(res.location, "/")
        self.assertIsNone(storage.authenticate_user("ben", "longpassword1"))

    def test_admins_never_see_a_reset_link(self):
        anna = self.web(self.anna)
        url = f"/api/users/{self.ben['id']}/reset"
        self.assertEqual(anna.post(url, headers=self.h, base_url=HOME).status_code, 400)
        storage.set_email(self.ben["id"], "ben@example.com")
        self.assertEqual(anna.post(url, headers=self.h, base_url=HOME).get_json(), {"ok": True, "sent": True})

    def test_changing_email(self):
        storage.set_email(self.ben["id"], "old@example.com")
        ben = self.web(self.ben)
        post = lambda **b: ben.post("/api/account/email", json=b, headers=self.h, base_url=HOME).status_code
        self.assertEqual(post(email="new@example.com", password="wrong"), 403)
        self.assertEqual(post(email="new@example.com", password="longpassword1"), 200)
        self.assertEqual([m[0] for m in self.sent], ["new@example.com", "old@example.com"])
        self.assertEqual(storage.get_user_by_id(self.ben["id"])["email"], "old@example.com")
        self.assertIn(b"Email Changed", self.follow(self.web(), self.sent[0][2]).data)
        self.assertEqual(storage.get_user_by_id(self.ben["id"])["email"], "new@example.com")

    def test_download_has_everything_but_logins(self):
        with people.acting_as(self.ben["space"]):
            storage.set_config("plex_token", "SECRETPLEX")
            storage.set_config("ignore_keywords", "rain")
            storage.record_play("plex", "Jóga", "Björk", "Homogenic", "", key("Björk", "Jóga"), 1700000000, 300)
            storage.set_loved("Björk", "Jóga", True)
            token = storage.get_config("webhook_token")
        res = self.web(self.ben).get("/api/account/export", base_url=HOME)
        box = zipfile.ZipFile(io.BytesIO(res.data))
        self.assertEqual(sorted(box.namelist()), ["account.json", "loved.json", "nowheard-backup.db", "scrobbles.csv", "settings.json"])
        self.assertIn("Björk", box.read("scrobbles.csv").decode())
        self.assertEqual(json.loads(box.read("loved.json"))[0]["track"], "Jóga")
        everything = b"".join(box.read(n) for n in box.namelist())
        for secret in (b"SECRETPLEX", token.encode(), b"enc:v1:", b"scrypt$"):
            self.assertNotIn(secret, everything)

    def test_deleting_yourself_leaves_nothing(self):
        storage.set_email(self.ben["id"], "ben@example.com")
        ben, space = self.web(self.ben), self.ben["space"]
        with people.acting_as(space):
            storage.set_config("ignore_keywords", "x")
        path = storage.db_path(space)
        self.assertTrue(path.exists())
        self.assertEqual(ben.post("/api/account/delete", json={"password": "no"}, headers=self.h, base_url=HOME).status_code, 403)
        self.assertEqual(ben.post("/api/account/delete", json={"password": "longpassword1"}, headers=self.h, base_url=HOME).status_code, 200)
        self.assertEqual([p for p in self.folder.rglob(f"*{space}*") if "profiles" not in str(p)], [])
        self.assertFalse((self.folder / "removed").exists())
        self.assertIsNone(storage.user_by_email("ben@example.com"))
        self.assertEqual(ben.get("/api/status", base_url=HOME).status_code, 401)
        self.assertEqual(self.web(self.anna).post("/api/account/delete", json={"password": "longpassword1"}, headers=self.h, base_url=HOME).status_code, 400)


class LimitTests(HostedCase):
    def test_parts_for_self_hosting_are_closed(self):
        ben = self.web(self.ben)
        for path in ("/blends", "/api/blends", "/api/playlists", "/api/queue"):
            self.assertEqual(ben.get(path, base_url=HOME).status_code, 404, path)
        for path in ("/api/ytmusic/connect", "/api/transfer/connect/ytmusic", "/api/restore", "/api/override", "/api/control/pause"):
            self.assertEqual(ben.post(path, json={}, headers=self.h, base_url=HOME).status_code, 404, path)
        self.assertEqual(ben.get("/api/stream", base_url=HOME).status_code, 204)
        self.assertNotIn("ytmusic", {s["key"] for s in ben.get("/api/transfer", base_url=HOME).get_json()["services"]})

    def test_cookies_and_the_owners_spotify_app_are_never_used(self):
        with people.acting_as(people.MAIN):
            storage.set_config("spotify_client_id", "e" * 32)
        self.web(self.ben).post("/api/setup/save", json={"spotify_sp_dc": "cookie", "client_spotify_enabled": True}, headers=self.h, base_url=HOME)
        with people.acting_as(self.ben["space"]):
            storage.set_config("ytmusic_cookie", "cookie")
            cfg = storage.get_all_config()
            with storage.connect_db() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM config WHERE key IN ('spotify_sp_dc', 'ytmusic_cookie')").fetchone()[0], 0)
        self.assertEqual((cfg["spotify_sp_dc"], cfg["ytmusic_cookie"], cfg["client_spotify_enabled"], cfg["spotify_client_id"]), ("", "", "0", ""))

    def test_private_addresses_cannot_be_saved(self):
        ben = self.web(self.ben)
        for path, field in (("/api/setup/save", "plex_url"), ("/api/pipeline/sources", "jellyfin_url"), ("/api/settings", "notify_webhook_url"), ("/api/settings", "apple_auth_server")):
            res = ben.post(path, json={field: "http://169.254.169.254/latest"}, headers=self.h, base_url=HOME)
            self.assertEqual((res.status_code, "private network" in res.get_json()["error"]), (400, True), path)

    def test_too_many_requests(self):
        hosted.anything.most = 5
        client = self.web()
        self.assertEqual([client.get("/login", base_url=HOME).status_code for _ in range(7)], [200] * 5 + [429] * 2)
        self.assertEqual(client.get("/health", base_url=HOME).status_code, 200)

    def test_a_full_account_stops_growing_and_can_still_be_emptied(self):
        with patch.dict("os.environ", {"NOWHEARD_MAX_PERSON_MB": "1"}):
            storage.reset_connections()
            with people.acting_as(self.ben["space"]):
                with self.assertRaises(sqlite3.OperationalError):
                    for i in range(200):
                        storage.set_config(f"junk{i}", "x" * 20_000)
                self.assertLess(storage.db_path().stat().st_size, 1_400_000)
            ben = self.web(self.ben)
            self.assertEqual(ben.post("/api/love", json={"artist": "a", "track": "b"}, headers=self.h, base_url=HOME).status_code, 413)
            self.assertEqual(ben.get("/api/account/export", base_url=HOME).status_code, 200)
            self.assertEqual(ben.post("/api/account/delete", json={"password": "longpassword1"}, headers=self.h, base_url=HOME).status_code, 200)

    def test_big_bodies_and_other_addresses_are_refused(self):
        ben = self.web(self.ben)
        self.assertEqual(ben.post("/api/love", data=b"x" * (5 * 1024**2), content_type="application/json", headers=self.h, base_url=HOME).status_code, 413)
        self.assertEqual(app.app.test_client().get("/login", base_url="https://evil.example").status_code, 421)

    def test_session_cookie_headers(self):
        self.assertIn("frame-ancestors 'none'", self.web().get("/login", base_url=HOME).headers["Content-Security-Policy"])


class SelfHostedStaysTheSame(PeopleCase):
    def test_nothing_hosted_is_there(self):
        client = self.sign_in(self.ben)
        for path in ("/signup", "/forgot", "/confirm/x", "/api/account/export"):
            self.assertEqual(client.get(path).status_code, 404)
        self.assertEqual(client.get("/blends").status_code, 200)
        self.assertNotIn(b"Delete Account", client.get("/account").data)
        self.assertEqual(netguard.problem("") , "")


class BackupKeyTests(PeopleCase):
    def test_a_backup_never_carries_the_servers_own_key(self):
        with people.acting_as(self.ben["space"]):
            storage.set_config("plex_token", "SECRETPLEX")
            raw = backups.create("backup-password")
            path = self.folder / "copy.db"
            path.write_bytes(raw)
            with sqlite3.connect(path) as conn:
                wrapped = conn.execute("SELECT value FROM config WHERE key = ?", (backups.KEY_ROW,)).fetchone()[0]
                sealed = conn.execute("SELECT value FROM config WHERE key = 'plex_token'").fetchone()[0]
            inside, master = security.unwrap_key(wrapped, "backup-password"), security.get_master_key(storage.DB_PATH.parent)
            self.assertNotEqual(inside, master)
            self.assertEqual(security.open_value(sealed, inside), "SECRETPLEX")
            self.assertIsNone(security.open_value(sealed, master))
            storage.set_config("plex_token", "changed")
            self.assertEqual(backups.restore(FileStorage(io.BytesIO(raw))), [])
            self.assertEqual(storage.get_config("plex_token"), "SECRETPLEX")
        with people.acting_as(self.anna["space"]):
            with self.assertRaises(backups.PasswordNeeded):
                backups.restore(FileStorage(io.BytesIO(raw)))
        with people.acting_as(self.ben["space"]):
            storage.set_config("plex_token", "changed")
            self.assertEqual(backups.restore(FileStorage(io.BytesIO(raw)), "backup-password"), [])
            self.assertEqual(storage.get_config("plex_token"), "SECRETPLEX")


class Server(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/big":
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(40):
                    self.wfile.write(b"x" * 1024**2)
            except OSError:
                pass
        elif self.path == "/away":
            self.send_response(302)
            self.send_header("Location", "http://10.0.0.1/")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/slow":
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(60):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.2)
            except OSError:
                pass
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"hello")

    def log_message(self, *args):
        pass


class NetworkTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict("os.environ", ENV)
        env.start()
        self.addCleanup(env.stop)
        netguard._mine = (0.0, frozenset())
        self.addCleanup(setattr, netguard, "_mine", (0.0, frozenset()))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def test_which_addresses_count_as_public(self):
        for bad in ("127.0.0.1", "10.1.2.3", "172.17.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "fe80::1%en0",
                    "fd00::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", "::"):
            self.assertFalse(netguard.public(bad), bad)
        for good in ("1.1.1.1", "93.184.216.34", "2606:4700:4700::1111"):
            self.assertTrue(netguard.public(good), good)

    def test_private_addresses_are_never_contacted(self):
        for host in ("127.0.0.1", "localhost", "2130706433", "0x7f.1", "[::ffff:127.0.0.1]"):
            with self.assertRaises(requests.RequestException, msg=host):
                requests.get(f"http://{host}:{self.server.server_port}/", timeout=3)
        with patch.dict("os.environ", {"NOWHEARD_HOSTED": ""}):
            self.assertEqual(requests.get(self.url, timeout=3).text, "hello")

    def test_a_name_that_changes_its_answer_is_still_blocked(self):
        answers = iter(["93.184.216.34", "127.0.0.1"])
        real = socket.getaddrinfo
        fake = lambda host, port, *a, **k: [(2, 1, 6, "", (next(answers), port))] if host == "rebind.example" else real(host, port, *a, **k)
        netguard._mine = (time.monotonic() + 60, frozenset())
        with patch.object(socket, "getaddrinfo", fake):
            self.assertEqual(netguard.problem("http://rebind.example/"), "")
            with self.assertRaises(requests.ConnectionError):
                requests.get(f"http://rebind.example:{self.server.server_port}/", timeout=3)

    def test_redirects_size_and_slow_servers(self):
        here = lambda ip: ip == "127.0.0.1"
        netguard._mine = (time.monotonic() + 60, frozenset())
        with patch.object(netguard, "public", here):
            self.assertEqual(requests.get(self.url, timeout=3).text, "hello")
            with self.assertRaises(requests.ConnectionError):
                requests.get(self.url + "/away", timeout=3)
            with self.assertRaises(netguard.TooBig):
                requests.get(self.url + "/big", timeout=3)
            real = netguard._Call
            with patch.object(netguard, "_Call", lambda until: real(time.monotonic() + 1)):
                began = time.monotonic()
                try:
                    requests.get(self.url + "/slow", timeout=3)
                except requests.RequestException:
                    pass
                self.assertLess(time.monotonic() - began, 5)

    def test_own_address_is_blocked(self):
        with patch.dict("os.environ", {"NOWHEARD_OWN_ADDRESSES": "93.184.216.34", "NOWHEARD_PUBLIC_URL": ""}):
            self.assertIn("private network", netguard.problem("http://93.184.216.34/"))


class MailTests(unittest.TestCase):
    def test_a_real_message(self):
        got, ready = [], threading.Event()
        box = socket.create_server(("127.0.0.1", 0))

        def serve():
            conn, _ = box.accept()
            with conn, conn.makefile("rb") as lines:
                say = lambda t: conn.sendall(t + b"\r\n")
                say(b"220 hi")
                body = False
                for line in lines:
                    got.append(line)
                    word = line[:4].upper()
                    if body:
                        if line == b".\r\n":
                            body = False
                            say(b"250 ok")
                    elif word == b"DATA":
                        body = True
                        say(b"354 go")
                    elif word == b"QUIT":
                        say(b"221 bye")
                        break
                    else:
                        say(b"250 ok")
            ready.set()

        threading.Thread(target=serve, daemon=True).start()
        env = {**ENV, "NOWHEARD_SMTP_HOST": "127.0.0.1", "NOWHEARD_SMTP_PORT": str(box.getsockname()[1]), "NOWHEARD_SMTP_SECURITY": "none"}
        with patch.dict("os.environ", env):
            mailer.send("a@example.com", "Confirm Your Email", ["Hi <b>", "Bye"], "Confirm", HOME + "/confirm/abc")
            mailer.wait()
        self.assertTrue(ready.wait(5))
        box.close()
        text = b"".join(got).decode()
        self.assertIn("From: Nowheard <hello@mail.example.org>", text)
        self.assertIn(HOME + "/confirm/abc", text)
        self.assertIn("Hi &lt;b&gt;", text)

    def test_passwords_need_a_secure_connection(self):
        with patch.dict("os.environ", {**ENV, "NOWHEARD_SMTP_USER": "u", "NOWHEARD_SMTP_PASSWORD": "p"}):
            with patch.object(smtplib, "SMTP") as box:
                mailer.deliver(mailer.build("a@example.com", "x", ["y"]))
        calls = [c[0] for c in box.return_value.method_calls]
        self.assertLess(calls.index("starttls"), calls.index("login"))


class TokenTests(PeopleCase):
    def test_tokens_follow_changes(self):
        find = lambda t: storage.space_for_token(t, "webhook_token")
        with people.acting_as(self.ben["space"]):
            old = storage.get_config("webhook_token")
        self.assertEqual(find(old), self.ben["space"])
        with people.acting_as(self.ben["space"]):
            storage.set_config("webhook_token", "new-token")
        self.assertEqual((find(old), find("new-token"), find("")), (None, self.ben["space"], None))
        cara = storage.create_user("cara", "longpassword1")
        with people.acting_as(cara["space"]):
            hers = storage.get_config("webhook_token")
        self.assertEqual(find(hers), cara["space"])
        storage.delete_user(cara["id"])
        self.assertIsNone(find(hers))


if __name__ == "__main__":
    unittest.main()
