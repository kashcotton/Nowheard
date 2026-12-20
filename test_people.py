import io
import json
import re
import sqlite3
import threading
import time
import unittest
from unittest.mock import patch

import requests

import app
import importer
import people
import pipeline
import security
import spotify_worker
import storage
import transfer
from test_import import T0, StorageCase, key

SKIP = {"/api/stream", "/logout", "/static/<path:filename>", "/join/<code>"}


class Offline(requests.exceptions.ConnectionError):
    pass


class PeopleCase(StorageCase):
    def setUp(self):
        super().setUp()
        security.reset_key_cache()
        self.addCleanup(security.reset_key_cache)
        self.addCleanup(app._login_limiter.reset) if hasattr(app._login_limiter, "reset") else None
        app._login_limiter = type(app._login_limiter)()
        block = patch.object(requests.Session, "request", side_effect=Offline("offline"))
        block.start()
        self.addCleanup(block.stop)
        profiles = patch.object(spotify_worker, "profile_folder", lambda space: self.folder / "profiles" / (space or "main"))
        profiles.start()
        self.addCleanup(profiles.stop)
        self.anna = storage.create_user("anna", "longpassword1", role="admin")
        self.ben = storage.create_user("ben", "longpassword1")
        self.addCleanup(self.finish)
        self.h = {"X-CSRF-Token": "tok"}

    def finish(self):
        for space in storage.spaces():
            with people.acting_as(space):
                importer.wait()
                transfer.wait()

    def sign_in(self, user):
        client = app.app.test_client()
        with client.session_transaction() as sess:
            sess.update(authed=True, user_id=user["id"], session_version=user.get("session_version", 1), csrf_token="tok")
        return client

    def space(self, user):
        return user["space"]

    def dump(self, space):
        with people.acting_as(space):
            with storage.connect_db() as conn:
                tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
                return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in tables if t != "artist_images"}


class ApartTests(PeopleCase):
    def fill(self, user, mark):
        with people.acting_as(self.space(user)):
            with storage.connect_db() as conn:
                tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
                for table in tables:
                    if table in ("users", "invites", "config", "artist_images"):
                        continue
                    cols = list(conn.execute(f"PRAGMA table_info({table})"))
                    for n in range(1, 2 if table == "status" else 4):
                        names, values = [], []
                        for c in cols:
                            name, kind = c["name"], c["type"].upper()
                            if kind.startswith("INT") or kind == "REAL":
                                value = n if (c["pk"] or name in ("id", "transfer_id", "import_id", "list_id", "enabled")) else T0 + n * 300 if name.endswith("_at") else n
                            elif name.endswith("_at"):
                                value = "2026-01-01T00:00:00+00:00"
                            elif name in ("status", "state"):
                                value = "review" if table == "transfers" else "done" if name == "status" else "check"
                            elif str(c["dflt_value"]).strip("'")[:1] in ("{", "["):
                                value = c["dflt_value"].strip("'")
                            elif name in ("match", "picked"):
                                value = "null"
                            else:
                                value = f"{mark}{name}{n}"
                            names.append(name)
                            values.append(value)
                        conn.execute(f"INSERT OR REPLACE INTO {table} ({','.join(names)}) VALUES ({','.join('?' * len(names))})", values)
            for k in ("lastfm_username", "listenbrainz_username", "ignore_keywords", "plex_token", "plex_user", "lastfm_session_key",
                      "apple_user_token", "spotify_sp_dc", "subsonic_user", "maloja_api_key", "jellyfin_api_key", "apple_private_key",
                      "lastfm_api_secret", "lastfm_api_key", "notify_webhook_url"):
                storage.set_config(k, f"{mark}{k}")
            storage.record_play("plex", f"{mark}song", f"{mark}artist", f"{mark}album", "", key(f"{mark}artist", f"{mark}song"), int(time.time()) - 900, 200)
            pipeline.set_listening(app.sources.SourceTrack(source="plex", track=f"{mark}live", artist=f"{mark}liveartist"))
            storage.db_set_status("syncing", track=f"{mark}status", artist=f"{mark}status", target=42)

    def address(self, rule):
        return re.sub(r"<(\w+:)?\w+>", lambda m: "2" if m.group(1) == "int:" else "x", rule.rule)

    def routes(self, method):
        for rule in app.app.url_map.iter_rules():
            if method in rule.methods and rule.rule not in SKIP:
                yield rule, self.address(rule)

    def test_no_page_or_address_shows_the_other_person(self):
        self.fill(self.anna, "ANNAZ")
        self.fill(self.ben, "BENZ")
        app.app.config["PROPAGATE_EXCEPTIONS"] = False
        tested = 0
        for user, mine, theirs in ((self.anna, "ANNAZ", "BENZ"), (self.ben, "BENZ", "ANNAZ")):
            client, seen = self.sign_in(user), 0
            for rule, url in self.routes("GET"):
                res = client.get(url)
                body = res.get_data().decode("utf-8", "replace")
                self.assertNotEqual(res.status_code, 500, (url, body[:300]))
                self.assertNotIn(theirs, body, url)
                seen += mine in body
                tested += 1
            self.assertGreater(seen, 8)
        self.assertGreater(tested, 100)

    def test_no_change_reaches_the_other_person(self):
        self.fill(self.anna, "ANNAZ")
        self.fill(self.ben, "BENZ")
        admin_only = ("/api/users", "/api/invites", "/api/players")
        for user, other in ((self.ben, self.anna), (self.anna, self.ben)):
            client = self.sign_in(user)
            before = self.dump(self.space(other))
            for method in ("POST", "PATCH", "DELETE", "PUT"):
                for rule, url in self.routes(method):
                    if rule.rule.startswith(admin_only) or rule.rule in ("/login", "/api/restore"):
                        continue
                    for body in ({}, {"ids": [1, 2, 3], "all": True, "enabled": True, "id": 1, "name": "x", "track": "T", "artist": "A", "played_at": T0}):
                        client.open(url, method=method, json=body, headers=self.h)
            self.finish()
            after = self.dump(self.space(other))
            for table in before:
                if table == "users":
                    continue
                self.assertEqual(before[table], after[table], (user["username"], table))

    def test_only_admins_manage_people(self):
        client = self.sign_in(self.ben)
        for method in ("GET", "POST", "DELETE"):
            for rule, url in self.routes(method):
                if rule.rule.startswith(("/api/users", "/api/invites", "/api/players")):
                    self.assertEqual(client.open(url, method=method, json={}, headers=self.h).status_code, 403, url)

    def test_signed_out_people_see_nothing(self):
        self.fill(self.anna, "ANNAZ")
        client = app.app.test_client()
        for rule, url in self.routes("GET"):
            self.assertNotIn("ANNAZ", client.get(url).get_data().decode("utf-8", "replace"), url)

    def test_tokens_open_only_their_owner(self):
        tokens = {}
        for user in (self.anna, self.ben):
            with people.acting_as(self.space(user)):
                tokens[user["username"]] = (storage.get_config("webhook_token"), storage.get_config("badge_token"))
        self.assertEqual(len({t for pair in tokens.values() for t in pair}), 4)
        client = app.app.test_client()
        with patch.object(app.sources, "lookup_itunes_track", return_value=None):
            res = client.post("/1/submit-listens", json={"listen_type": "single", "payload": [{"listened_at": int(time.time()) - 60, "track_metadata": {"artist_name": "Queen", "track_name": "Innuendo"}}]}, headers={"Authorization": f"Token {tokens['ben'][0]}"})
        self.assertEqual(res.status_code, 200)
        with people.acting_as(self.space(self.ben)):
            for _ in range(40):
                if storage.plays_count():
                    break
                time.sleep(0.05)
            self.assertEqual(storage.plays_count(), 1)
        self.assertEqual(storage.plays_count(), 0)
        self.assertIn("Innuendo", client.get(f"/badge.svg?token={tokens['ben'][1]}").get_data().decode("utf-8", "replace"))
        self.assertNotIn("Innuendo", client.get(f"/badge.svg?token={tokens['anna'][1]}").get_data().decode("utf-8", "replace"))
        for bad in ("", "x", tokens["ben"][1]):
            self.assertIn(client.post("/1/submit-listens", json={}, headers={"Authorization": f"Token {bad}"}).status_code, (401, 403))

    def test_live_updates_are_personal(self):
        self.fill(self.anna, "ANNAZ")
        self.fill(self.ben, "BENZ")
        res = self.sign_in(self.ben).get("/api/stream", buffered=False)
        first = b"".join(next(res.response) if i == 0 else b"" for i in range(1))
        first = first if isinstance(first, bytes) else first.encode()
        with people.acting_as(self.space(self.ben)):
            self.assertEqual(len(app._open_streams), 1)
        res.close()
        with people.acting_as(self.space(self.ben)):
            self.assertEqual(len(app._open_streams), 0)
        self.assertIn(b"BENZ", first)
        self.assertNotIn(b"ANNAZ", first)

    def test_unknown_person_never_falls_back_to_the_main_account(self):
        with self.assertRaises(people.NotSignedIn), people.acting_as("0" * 15 + "g"):
            pass
        people.switch(people.NOBODY)
        self.addCleanup(people.switch, people.MAIN)
        with self.assertRaises(people.NotSignedIn):
            storage.get_config("lastfm_username")
        with self.assertRaises(people.NotSignedIn):
            people.thread(lambda: None, "x")
        people.switch(people.MAIN)
        seen = []
        plain = threading.Thread(target=lambda: seen.append(people.whoever()))
        plain.start()
        plain.join()
        self.assertEqual(seen, [people.NOBODY])

    def test_shared_keys_stay_hidden(self):
        storage.set_config("lastfm_api_key", "SHAREDKEY")
        storage.set_config("lastfm_api_secret", "SHAREDSECRET")
        storage.set_config("plex_url", "http://plex.private:32400")
        storage.set_config("plex_token", "SHAREDTOKEN")
        storage.set_config("plex_enabled", "1")
        storage.set_config("plex_user", "anna-plex")
        storage.set_shared_account("plex", self.space(self.ben), "ben-plex")
        client = self.sign_in(self.ben)
        for rule, url in self.routes("GET"):
            body = client.get(url).get_data().decode("utf-8", "replace")
            for secret in ("SHAREDKEY", "SHAREDSECRET", "SHAREDTOKEN", "plex.private"):
                if (secret, url) != ("SHAREDKEY", "/api/lastfm/auth-url"):
                    self.assertNotIn(secret, body, url)
        with people.acting_as(self.space(self.ben)):
            cfg = storage.get_all_config()
            self.assertEqual((cfg["lastfm_api_key"], cfg["plex_user"], cfg["plex_token"]), ("SHAREDKEY", "ben-plex", "SHAREDTOKEN"))
        state = client.get("/api/setup/state").json
        self.assertEqual((state["shared"]["plex"], state["values"]["lastfm_shared"]), ({"ready": True, "account": "ben-plex"}, True))


class JoiningTests(PeopleCase):
    def join(self, link, **form):
        client = app.app.test_client()
        client.get(link)
        with client.session_transaction() as sess:
            token = sess["csrf_token"]
        return client, client.post(link, data={"csrf_token": token, **form})

    def test_invite_works_once(self):
        admin = self.sign_in(self.anna)
        link = admin.post("/api/invites", json={}, headers=self.h).json["link"]
        good = {"username": "cara", "password": "longpassword1", "confirm": "longpassword1"}
        self.assertEqual(self.join(link, **{**good, "confirm": "different1"})[1].status_code, 400)
        self.assertEqual(self.join(link, **{**good, "username": "ben"})[1].status_code, 400)
        client, res = self.join(link, **good)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(client.get("/api/summary").json["total"], 0)
        self.assertEqual(client.get("/api/users").status_code, 403)
        self.assertEqual(app.app.test_client().get(link).status_code, 404)
        self.assertNotIn("cara", [u["username"] for u in storage.list_users() if u["role"] == "admin"])
        self.assertNotIn("space", json.dumps(admin.get("/api/users").json))

    def test_two_people_cannot_use_one_invite(self):
        code = storage.create_invite()["code"]
        results = []

        def go(n):
            try:
                storage.join(code, f"racer{n}", "longpassword1")
                results.append("in")
            except ValueError:
                results.append("out")

        threads = [threading.Thread(target=go, args=(n,)) for n in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(results.count("in"), 1)

    def test_old_and_cancelled_invites_fail(self):
        admin = self.sign_in(self.anna)
        link = admin.post("/api/invites", json={}, headers=self.h).json["link"]
        waiting = admin.get("/api/users").json["invites"]
        self.assertNotIn(waiting[0]["id"], link)
        admin.delete(f"/api/invites/{waiting[0]['id']}", headers=self.h)
        self.assertEqual(app.app.test_client().get(link).status_code, 404)
        code = storage.create_invite()["code"]
        with patch.object(storage.time, "time", return_value=time.time() + 8 * 86400):
            self.assertIsNone(storage.get_invite(code))

    def test_reset_link_changes_only_that_password_and_signs_out_elsewhere(self):
        old = self.sign_in(self.ben)
        link = self.sign_in(self.anna).post(f"/api/users/{self.ben['id']}/reset", headers=self.h).json["link"]
        client, res = self.join(link, username="anna", password="brandnew123", confirm="brandnew123")
        self.assertEqual(res.status_code, 302)
        self.assertTrue(storage.authenticate_user("ben", "brandnew123"))
        self.assertTrue(storage.authenticate_user("anna", "longpassword1"))
        self.assertIn(old.get("/api/summary").status_code, (302, 401))

    def test_shared_server_needs_distinct_accounts(self):
        admin = self.sign_in(self.anna)
        url = f"/api/users/{self.ben['id']}/shared"
        body = {"server": "plex", "name": "ben-plex"}
        self.assertEqual(admin.post(url, json=body, headers=self.h).status_code, 400)
        for k, v in (("plex_url", "http://p:1"), ("plex_token", "t"), ("plex_enabled", "1")):
            storage.set_config(k, v)
        self.assertEqual(admin.post(url, json=body, headers=self.h).status_code, 400)
        storage.set_config("plex_user", "Anna")
        self.assertEqual(admin.post(url, json={**body, "name": "anna"}, headers=self.h).status_code, 400)
        self.assertTrue(admin.post(url, json=body, headers=self.h).json["ok"])
        cara = storage.create_user("cara", "longpassword1")
        self.assertEqual(admin.post(f"/api/users/{cara['id']}/shared", json=body, headers=self.h).status_code, 400)
        self.assertEqual(admin.post("/api/pipeline/sources", json={"plex_user": " "}, headers=self.h).status_code, 400)
        self.assertEqual(storage.get_config("plex_user"), "Anna")
        ben = self.sign_in(self.ben)
        self.assertTrue(ben.post("/api/pipeline/sources", json={"plex_user": "Anna", "plex_enabled": False}, headers=self.h).json["ok"])
        ben.post("/api/setup/save", json={"plex_user": "Anna"}, headers=self.h)
        with people.acting_as(self.space(self.ben)):
            self.assertEqual(storage.get_all_config()["plex_user"], "ben-plex")
        self.assertTrue(admin.post(url, json={**body, "name": ""}, headers=self.h).json["ok"])
        self.assertEqual(storage.shared_accounts("plex"), {})


class LeavingTests(PeopleCase):
    def test_removal_deletes_everything_and_can_keep_a_copy(self):
        space = self.space(self.ben)
        with people.acting_as(space):
            storage.record_play("plex", "Keep Me", "Queen", "", "", key("Queen", "Keep Me"), T0, 200)
            token = storage.get_config("webhook_token")
            files = storage.files_folder()
            files.mkdir(parents=True, exist_ok=True)
            (files / "x").write_text("x")
        ben = self.sign_in(self.ben)
        admin = self.sign_in(self.anna)
        self.assertEqual(admin.delete(f"/api/users/{self.anna['id']}", headers=self.h).status_code, 400)
        self.assertTrue(admin.delete(f"/api/users/{self.ben['id']}?keep=1", headers=self.h).json["ok"])
        self.assertFalse(storage.db_path(space).exists() if space not in people._gone else (self.folder / "people" / f"{space}.db").exists())
        self.assertFalse(files.exists())
        kept = list((self.folder / "removed").glob("ben-*.db"))
        self.assertEqual(len(kept), 1)
        conn = sqlite3.connect(kept[0])
        self.assertEqual(conn.execute("SELECT track FROM plays").fetchall(), [("Keep Me",)])
        conn.close()
        self.assertIn(ben.get("/api/summary").status_code, (302, 401))
        res = app.app.test_client().post("/1/submit-listens", json={}, headers={"Authorization": f"Token {token}"})
        self.assertIn(res.status_code, (401, 403))

    def test_open_tab_of_a_removed_person_ends_quietly(self):
        stream = self.sign_in(self.ben).get("/api/stream", buffered=False)
        items = iter(stream.response)
        next(items)
        storage.delete_user(self.ben["id"])
        self.assertEqual(list(items), [])
        stream.close()

    def test_main_account_stays(self):
        cara = storage.create_user("cara", "longpassword1", role="admin")
        admin = self.sign_in(cara)
        self.assertEqual(admin.delete(f"/api/users/{self.anna['id']}", headers=self.h).status_code, 400)
        self.assertEqual(admin.post(f"/api/users/{self.anna['id']}/role", json={"role": "user"}, headers=self.h).status_code, 400)


class PersonalBackupTests(PeopleCase):
    def play(self, name):
        storage.record_play("plex", name, "Queen", "", "", key("Queen", name), T0, 200)

    def backup(self, client):
        return client.post("/api/backup", json={}, headers=self.h).get_data()

    def restore(self, client, raw):
        return client.post("/api/restore", data={"file": (io.BytesIO(raw), "b.db")}, headers=self.h).json

    def test_backups_hold_one_person_and_restores_touch_one_person(self):
        space = self.space(self.ben)
        self.play("Anna Song")
        with people.acting_as(space):
            self.play("Ben Song")
        anna, ben = self.sign_in(self.anna), self.sign_in(self.ben)
        ann_file, ben_file = self.backup(anna), self.backup(ben)
        for raw, name in ((ann_file, b"ben"), (ben_file, b"anna")):
            path = self.folder / "look.db"
            path.write_bytes(raw)
            conn = sqlite3.connect(path)
            has_users = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'users'").fetchone()
            names = [r[0] for r in conn.execute("SELECT username FROM users")] if has_users else []
            conn.close()
            path.unlink()
            self.assertNotIn(name.decode(), names)
        with people.acting_as(space):
            self.play("Later")
        self.assertTrue(self.restore(ben, ben_file)["ok"])
        with people.acting_as(space):
            self.assertEqual([p["track"] for p in storage.list_plays()], ["Ben Song"])
            with storage.connect_db() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0)
        self.assertEqual([p["track"] for p in storage.list_plays()], ["Anna Song"])
        self.assertTrue(self.restore(anna, ann_file)["ok"])
        self.assertEqual(sorted(u["username"] for u in storage.list_users()), ["anna", "ben"])
        self.assertEqual(ben.get("/api/scrobbles").json["items"][0]["track"], "Ben Song")

    def test_restoring_someone_elses_file_never_shares_tokens(self):
        raw = self.backup(self.sign_in(self.anna))
        self.assertTrue(self.restore(self.sign_in(self.ben), raw)["ok"])
        with people.acting_as(self.space(self.ben)):
            theirs = (storage.get_config("webhook_token"), storage.get_config("badge_token"))
        self.assertTrue(set(theirs).isdisjoint({storage.get_config("webhook_token"), storage.get_config("badge_token")}))
        self.assertEqual(sorted(u["username"] for u in storage.list_users()), ["anna", "ben"])


class RuleTests(PeopleCase):
    def test_slow_rules_are_refused_and_cannot_hang(self):
        client = self.sign_in(self.ben)
        for pattern in ("(a|aa)+$", "(", "a" * 400):
            res = client.post("/api/pipeline/transformers", json={"pattern": pattern}, headers=self.h)
            self.assertEqual(res.status_code, 400, pattern[:20])
        self.assertTrue(client.post("/api/pipeline/transformers", json={"pattern": r"\s*\(live\)", "replacement": ""}, headers=self.h).json["ok"])
        started = time.monotonic()
        rules = [{"pattern": r"(x|xx)+$", "replacement": "", "field": "track"}, {"pattern": "b", "replacement": r"\7", "field": "track"}]
        self.assertEqual(pipeline.apply_transformers("x" * 80 + "b", "A", "", {}, rules)[0], "x" * 80 + "b")
        self.assertLess(time.monotonic() - started, 2)


class UpgradeTests(StorageCase):
    def test_old_server_with_several_accounts(self):
        storage.create_user("owner", "longpassword1", role="admin")
        storage.record_play("plex", "Old", "Queen", "", "", key("Queen", "Old"), T0, 200)
        with storage.connect_main() as conn:
            conn.execute("DROP INDEX IF EXISTS idx_users_space")
            conn.execute("ALTER TABLE users DROP COLUMN space")
            conn.execute("INSERT INTO users (username, password_hash, role, created_at) SELECT 'guest', password_hash, 'user', created_at FROM users")
        storage.reset_connections()
        storage._prepared.clear()
        storage.db_init()
        users = {u["username"]: u["space"] for u in storage.list_users()}
        self.assertEqual(users["owner"], "")
        self.assertRegex(users["guest"], "^[0-9a-f]{16}$")
        self.assertEqual(storage.plays_count(), 1)
        with people.acting_as(users["guest"]):
            self.assertEqual(storage.plays_count(), 0)
        self.assertTrue(list(self.folder.rglob("*separate-accounts*")))
        storage.db_init()
        self.assertEqual({u["username"]: u["space"] for u in storage.list_users()}, users)


class SharingTests(PeopleCase):
    def test_players_take_turns_and_everyone_gets_one(self):
        cara = storage.create_user("cara", "longpassword1")
        spaces = [self.space(u) for u in (self.anna, self.ben, cara)]
        for space in spaces:
            with people.acting_as(space):
                storage.set_config("spotify_sp_dc", "x")
        storage.set_config("spotify_players", "1")
        left, order, most = {s: 2 for s in spaces}, [], [0]

        def play(desk, space):
            self.assertEqual(people.current(), space)
            most[0] = max(most[0], desk.playing())
            order.append(space)
            time.sleep(0.02)
            left[space] -= 1
            return True

        desk = app.PlayerDesk(play)
        with patch.object(app, "_wants_player", lambda: left[people.current()] > 0):
            for _ in range(200):
                desk.check()
                if not any(left.values()):
                    break
                time.sleep(0.01)
        self.assertEqual(most[0], 1)
        self.assertEqual(len(order), 6)
        self.assertEqual(set(order[:3]), set(spaces))
        self.assertTrue(desk.behind(spaces[1]))

    def test_one_stuck_person_does_not_hold_up_others(self):
        stuck, done = threading.Event(), threading.Event()
        ben = self.space(self.ben)
        schedule = app.PollSchedule()

        def slow(_cfg):
            stuck.wait(5) if people.current() == ben else done.set()

        with patch.object(app, "_active_pollers", lambda cfg: [(f"job{i}", slow) for i in range(8)]), patch.object(app, "_poll_once", lambda name, fn, cfg: fn(cfg)), patch.object(app, "_retry_failed_scrobbles", lambda cfg: None), patch.object(storage, "spaces", lambda: [ben, people.MAIN]):
            schedule.check()
            self.assertTrue(done.wait(2))
            stuck.set()
            schedule.finish()


if __name__ == "__main__":
    unittest.main()
