"""The server endpoint (dashboard/pages/server.py, docs/phase6c_plan.md §3.6, §4.10) with real users, grants and
sessions: owners only, the stored results and what is named as old or unknown, computers, nothing of a host, and a
failed read."""
import json
import os
import sqlite3
import unittest
from datetime import timedelta
from typing import get_args
from unittest import mock

from test_dashboard import PUBLIC, SKIP
from test_dashboard_page_priority import Api

if not SKIP:
    import actions
    import host
    import host_renew
    import memory_watch
    import roles
    import store
    from dashboard import routes, sessions
    from dashboard.pages import server


@unittest.skipIf(bool(SKIP), SKIP)
class Server(Api):
    def ago(self, **kw):
        return store.iso_ms(self.now - timedelta(**kw))

    def check(self, name, status="ok", **age):
        store.put_host_check(self.conn, name, status=status, detail="secret /home/x host.example.test", fix="f",
                             ran_at=self.ago(**age), duration_ms=1, kit_version=None, blocking=True)
        self.conn.commit()

    def backup(self, file, tier="daily", **age):
        store.add_backup(self.conn, file=file, created_at=self.ago(**age), tier=tier, size=7, sha256="e" * 64,
                         verified_at=self.ago(**age), install_id="install-secret", install_epoch=1,
                         schema_version=1, manifest="{}")
        self.conn.commit()

    def job(self, name, **age):
        self.row("INSERT OR REPLACE INTO runner_jobs(name, last_ok_at, heartbeat_at, updated_at) VALUES (?, ?, ?, ?)",
                 name, self.ago(**age), self.ago(**age), store.now_iso())

    def all_well(self):
        self.check("bridge", minutes=5)
        self.check("disk", minutes=5)
        self.backup("one.bundle", hours=2)
        self.backup("by-hand.bundle", "manual", hours=1)
        self.job("wal_check", minutes=1)
        self.job("runner", seconds=5)
        self.snapshot("host", {"disks": [{"place": "data", "free_bytes": 9, "total_bytes": 10}], "database_bytes": 5,
                               "app_version": "abc", "claude_version": "2.0.0"})
        self.snapshot("history", {"oldest": self.ago(days=3), "newest": self.ago(minutes=1), "unreadable": 0,
                                  "gaps": [{"start": self.ago(days=2), "end": self.ago(days=1)}]})

    def get(self):
        response = self.api("owner", "server")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def kinds(self):
        return [d["kind"] for d in self.get()["doubts"]]

    def test_the_endpoint_is_for_owners_alone(self):
        self.assertEqual([(e.name, e.method, e.access, e.role, e.step_up) for e in server.ENDPOINTS],
                         [("server", "GET", "session", "owner", False),
                          ("server_renew", "POST", "session", "owner", True)])
        self.assertEqual([self.api(who, "server").status_code for who in
                          ("nobody", "no grant", "editor a", "viewer a, manager b")], [401, 403, 403, 403])

    def test_the_check_names_are_the_scheduled_host_checks(self):
        import hostcheck
        self.assertEqual(set(get_args(server.CheckName)), {c.name for c in hostcheck.CHECKS if c.scheduled})

    def test_what_is_stored_and_no_doubt(self):
        self.all_well()
        found = self.get()
        self.assertEqual(found["doubts"], [])
        self.assertEqual(found["checks"], [{"name": "bridge", "status": "ok"}, {"name": "disk", "status": "ok"}])
        self.assertEqual((found["backup"]["kept"], found["backup"]["at"] is not None), (1, True))
        self.assertEqual([c["id"] for c in found["copies"]],
                         ["data/backups/by-hand.bundle", "data/backups/one.bundle"])
        self.assertEqual((found["disks"], found["database_bytes"], found["version"]),
                         ([{"place": "data", "free_bytes": 9}], 5, "abc"))
        self.assertEqual((len(found["gaps"]), found["history_from"] is not None), (1, True))
        self.assertEqual([j["name"] for j in found["jobs"]], ["wal_check"])

    def test_an_empty_store_names_everything_as_unknown(self):
        found = self.get()
        self.assertEqual([d["kind"] for d in found["doubts"]],
                         ["checks_never", "backup_none", "continuous_unchecked", "disk_unknown", "history_unknown"])
        self.assertEqual((found["checked_at"], found["disks"], found["database_bytes"], found["history_from"],
                          found["heartbeat_at"]), (None, [], None, None, None))

    def test_old_results_count_as_unknown_with_since_when(self):
        self.all_well()
        self.check("tmux", hours=4)
        self.assertEqual(self.kinds(), ["checks_old"])
        self.assertIsNotNone(self.get()["doubts"][0]["since"])
        self.check("tmux", "skip", minutes=1)
        self.assertEqual(self.kinds(), ["checks_skipped"])
        self.check("tmux", "fail", minutes=1)
        self.check("usage", "skip", minutes=1)
        self.assertEqual(self.kinds(), [])                      # the failure speaks for itself
        self.row("UPDATE runner_jobs SET last_ok_at=? WHERE name='wal_check'", self.ago(hours=1))
        self.snapshot("host", {"disks": [], "database_bytes": 1, "app_version": None, "claude_version": None},
                      age=timedelta(hours=1))
        self.snapshot("history", error="OSError: gone")
        self.assertEqual(self.kinds(), ["continuous_unchecked", "disk_unknown", "history_unknown"])
        self.snapshot("history", {"oldest": None, "newest": None, "unreadable": 1, "gaps": []})
        self.assertIn("history_unread", self.kinds())

    def test_an_old_copy_and_a_failing_one(self):
        self.all_well()
        with mock.patch.object(store, "backup_rows", return_value=[
                {"file": "x", "created_at": self.ago(days=3), "tier": "daily", "size": 1, "verified_at": self.ago()}]):
            self.assertEqual(self.kinds(), ["backup_old"])
        store.put_backup_problem(self.conn, source="backup", kind="daily", cause="disk", subject="s",
                                 detail="/var/secret", at=self.ago(hours=1))
        self.conn.commit()
        found = self.get()
        self.assertEqual((found["backup_problem"]["cause"], found["wal_problem"], found["doubts"]), ("disk", None, []))
        self.assertNotIn("/var/secret", json.dumps(found))

    def test_computers_are_those_that_still_get_in_and_nothing_of_a_host_or_a_key_leaves(self):
        self.all_well()
        gone = store.add_user(self.conn, "machine", "gone", "test")["id"]
        store.add_machine_token(self.conn, gone, "a" * 64, "gone", "gone.example.test")
        store.revoke_machine_tokens(self.conn, gone)
        box = store.add_user(self.conn, "machine", "box", "test")["id"]
        store.add_machine_token(self.conn, box, "f" * 64, "box", "box.example.test")
        store.add_user(self.conn, "machine", "never", "test")
        self.conn.commit()
        found = self.get()
        self.assertEqual(found["computers"], [{"id": box, "name": "box", "last_seen_at": None}])
        text = json.dumps(found)
        for secret in ("example.test", "f" * 64, "e" * 64, "install-secret", "/home/x", self.db):
            self.assertNotIn(secret, text)

    def test_this_servers_own_entry_is_not_listed(self):
        self.all_well()

        def machine(label, issued, seen=None, owner=True):
            user = store.add_user(self.conn, "machine", label, "test")["id"]
            token = store.add_machine_token(self.conn, user, label[0] * 64, label, issued)
            if seen is not None:
                store.record_machine_seen(self.conn, token, seen, "stdio")
            if owner:
                store.add_grant(self.conn, user, "owner", None, None, roles.MANUAL, "test")
            return user

        machine("self", "Server-A.test", "server-a.test")
        kept = [machine("claims-the-name", "server-a.test", owner=False),
                machine("moved-elsewhere", "server-a.test", "laptop.test"),
                machine("other", "laptop.test")]
        self.conn.commit()
        with mock.patch.object(server.identity, "host_name", return_value="server-a.test"):
            self.assertEqual([c["id"] for c in self.get()["computers"]], kept)

    def test_many_copies_stay_under_the_cap(self):
        rows = [{"file": f"afclaude-2027-01-01T00-00-00Z-{i:05d}.afcbackup", "created_at": self.ago(minutes=i),
                 "tier": "manual", "size": 10 ** 9, "verified_at": self.ago()} for i in range(1500)]
        with mock.patch.object(store, "backup_rows", return_value=rows):
            response = self.api("owner", "server")
        self.assertEqual((response.status_code, len(response.json()["copies"])), (200, server.COPIES_MAX))
        self.assertLess(len(response.content), routes.RESPONSE_MAX)

    def test_a_failed_read_is_unavailable(self):
        with mock.patch.object(server, "build", side_effect=sqlite3.OperationalError("disk I/O error")):
            response = self.api("owner", "server")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (503, "unavailable"))



@unittest.skipIf(bool(SKIP), SKIP)
class PartOnServer(Api):
    """The section "Part on the server" and its button (host part plan step 5): stored state only, never a bridge call."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"AFCLAUDE_HOST_REPO": "/srv/example/afclaude"})
        env.start()
        self.addCleanup(env.stop)
        for name in ("KUBERNETES_SERVICE_HOST", "COOLIFY_RESOURCE_UUID"):
            os.environ.pop(name, None)
        self.beat = {}
        for target, attribute, value in ((memory_watch, "read_beat", lambda: self.beat),
                                         (host, "run_on_host", mock.Mock(side_effect=AssertionError("a bridge call")))):
            patch = mock.patch.object(target, attribute, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.old = next(v for v in host.OLD_KITS if int(v) >= host_renew.RENEW_KIT - 1)

    def put(self, key, value):
        actions.runner_state_put(self.conn, {key: value}, actor="cli", via="cli")

    def seen(self, version=None, renew="idle", error=None, age=timedelta(minutes=5), known=True):
        version = version or self.old
        info = None if version == "none" else {
            "kit_version": version, "files": host.OLD_KITS.get(version) if known else {"x": "y"},
            **({"renew": {"state": renew}} if renew else {})}
        at = store.iso(self.now - age)
        self.put(host_renew.SEEN, {"at": at, "info": info, "error": error, "last_at": at})

    def rec(self, outcome, reason=None):
        at = store.iso(self.now - timedelta(minutes=1))
        self.put(host_renew.STATE, {"version": host.HOST_KIT_VERSION, "outcome": outcome, "reason": reason,
                                    "at": at, "ended": at if outcome != "asked" else None})

    def check(self, name, status):
        store.put_host_check(self.conn, name, status=status, detail="d", fix="f", ran_at=store.iso_ms(self.now),
                             duration_ms=1, kit_version=self.old if name == "kit" else None, blocking=True)
        self.conn.commit()

    def get(self):
        response = self.api("owner", "server")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def part(self):
        return self.get()["host"]["part"]

    def statuses(self):
        return {c["name"]: c["status"] for c in self.get()["checks"]}

    def press(self, who="owner", token=True):
        client = self.clients[who]
        headers = {"Origin": PUBLIC, "Content-Type": "application/json"}
        if token and who != "nobody":
            headers["X-CSRF-Token"] = sessions.csrf_token(client.cookies.get(sessions.COOKIE))
        return client.post("/api/v1/server/renew", headers=headers)

    def test_nothing_heard_yet_is_not_known(self):
        on = self.get()["host"]
        self.assertEqual((on["platform"], on["part"]["state"], on["guard"]["state"]), ("docker", "unknown", "unknown"))

    def test_an_update_that_waits_has_the_button_and_is_no_fault(self):
        self.seen()
        self.check("kit", "warn")
        part = self.part()
        self.assertEqual((part["state"], part["press"], part["installed"]), ("ready", True, int(self.old)))
        self.assertEqual(self.statuses()["kit"], "ok")

    def test_up_to_date_installing_failed_too_old_newer_and_cannot(self):
        self.check("kit", "ok")
        self.seen(host.HOST_KIT_VERSION)
        self.assertEqual(self.part()["state"], "current")
        self.seen(host.HOST_KIT_VERSION, error="other files")
        self.assertEqual((self.part()["state"], self.statuses()["kit"]), ("broken", "warn"))
        self.seen()
        self.rec("asked")
        self.assertEqual((self.part()["state"], self.part()["press"]), ("installing", False))
        self.rec("failed", "not enough free disk space in /home/someone/kit on 10.0.0.9")
        part = self.part()
        self.assertEqual((part["state"], part["press"], part["command"]), ("failed", True, None))
        self.assertEqual(part["reason"], "not enough free disk space in … on …")
        self.assertEqual(self.statuses()["kit"], "warn")
        self.rec("done")
        self.seen("3", known=False)
        self.assertEqual((self.part()["state"], self.statuses()["kit"]), ("old", "fail"))
        self.seen(str(int(host.HOST_KIT_VERSION) + 1))
        self.assertEqual((self.part()["state"], self.statuses()["kit"]), ("newer", "fail"))
        self.seen(renew=None)
        part = self.part()
        self.assertEqual((part["state"], part["press"]), ("cannot", False))
        self.assertIn("--renew", part["command"])

    def test_old_is_never_shown_as_new_and_a_silent_server_is_said(self):
        self.seen(host.HOST_KIT_VERSION, age=timedelta(hours=4))
        self.assertEqual(self.part()["state"], "unknown")
        self.check("bridge", "ok")
        self.seen("none", error="ssh: connect to host box.example.test port 22: Connection refused")
        part = self.part()
        self.assertEqual(part["state"], "silent")
        self.assertNotIn("box.example", part["reason"])
        self.assertEqual(self.statuses()["bridge"], "fail")

    def test_where_afclaude_cant_update_itself_an_update_is_only_available(self):
        self.seen()
        self.check("kit", "warn")
        with mock.patch.dict(os.environ, {"COOLIFY_RESOURCE_UUID": "x"}):
            part = self.part()
            self.assertEqual((part["state"], part["environment"], part["press"]), ("available", "coolify", False))
            self.assertIn("--renew", part["command"])
            self.assertEqual(self.statuses()["kit"], "ok")
        with mock.patch.dict(os.environ, {"KUBERNETES_SERVICE_HOST": "x"}):
            part = self.part()
            self.assertEqual((part["state"], part["environment"], part["command"]), ("available", "kubernetes", None))
            self.seen("none", error="no bridge")
            on = self.get()["host"]
            self.assertEqual((on["part"]["state"], on["guard"]["state"]), ("unmanaged", "unmanaged"))
        self.seen()
        self.rec("failed", "git rev-parse failed")
        self.assertEqual((self.part()["state"], self.part()["environment"]), ("available", "other"))

    def test_the_protection_and_its_card_say_the_same(self):
        self.seen(host.HOST_KIT_VERSION)
        self.check("memory", "warn")
        self.beat = {"at": store.iso(self.now), "limits": {"total_mb": 12288}}
        on = self.get()
        self.assertEqual((on["host"]["guard"]["state"], on["host"]["guard"]["limit_mb"]), ("on", 12288))
        self.assertEqual(self.statuses()["memory"], "ok")
        self.beat = {}
        self.job_doc({"guard": "down", "trouble": {"why": "it ended (see /home/someone/x.log)"}})
        self.check("memory", "ok")
        guard = self.get()["host"]["guard"]
        self.assertEqual((guard["state"], guard["reason"]), ("down", "it ended (see …)"))
        self.assertEqual(self.statuses()["memory"], "warn")
        self.job_doc({"guard": "idle"})
        self.assertEqual(self.get()["host"]["guard"]["state"], "unknown")       # the runner doesn't report
        self.row("INSERT OR REPLACE INTO runner_jobs(name, last_ok_at, heartbeat_at, updated_at) VALUES "
                 "('runner', ?, ?, ?)", store.iso_ms(self.now), store.iso_ms(self.now), store.now_iso())
        self.assertEqual(self.get()["host"]["guard"]["state"], "idle")
        self.seen("15", known=False)
        self.assertEqual(self.get()["host"]["guard"]["state"], "needsUpdate")

    def job_doc(self, doc):
        actions.state_save(self.conn, "memory_watch", doc, base=store.state_rows(self.conn, "memory_watch"), actor="cli", via="cli")

    def test_only_an_owner_with_a_fresh_sign_in_can_press(self):
        self.seen()
        self.assertEqual([self.press(who).status_code for who in
                          ("nobody", "no grant", "editor a", "viewer a, manager b")], [401, 403, 403, 403])
        self.assertEqual(self.press(token=False).status_code, 403)
        self.row("UPDATE auth_sessions SET authenticated_at=?", "2026-01-01T00:00:00Z")
        refused = self.press()
        self.assertEqual((refused.status_code, refused.json()["error"]["code"]), (403, "step_up_required"))
        self.assertIsNone(actions.runner_state_get(self.conn).get(host_renew.PRESS))

    def test_a_press_is_noted_with_its_audit_row_and_a_refusal_is_said(self):
        self.seen()
        self.assertEqual(self.press().json(), {"asked": True})
        press = actions.runner_state_get(self.conn)[host_renew.PRESS]
        self.assertEqual((press["actor"], press["answer"]), (f"user:{self.users['owner']}", None))
        self.assertEqual(self.conn.execute("SELECT actor FROM audit_log WHERE action='host.renew'").fetchone()[0],
                         f"user:{self.users['owner']}")
        press = dict(press, at=store.iso(self.now))         # the store's clock stands still in tests
        self.put(host_renew.PRESS, press)
        self.assertTrue(self.get()["host"]["asked"])
        self.put(host_renew.PRESS, dict(press, answer="not now: a deploy is under way"))
        self.assertEqual(self.get()["host"]["said"], "not now: a deploy is under way")
        self.rec("asked")
        refused = self.press()
        self.assertEqual(refused.status_code, 409)
        self.assertIn("being installed", refused.json()["error"]["message"])

    def test_the_kit_check_s_answer_is_kept_for_the_page(self):
        import hostcheck
        info = {"kit_version": self.old, "files": {}, "renew": {"state": "idle"}, "commands": ["x"]}
        hostcheck.record(self.conn, [hostcheck.Outcome("kit", True, "warn", "d", "", 1, self.old, None, info)])
        kept = actions.runner_state_get(self.conn)[host_renew.SEEN]
        self.assertEqual((kept["info"]["kit_version"], "commands" in kept["info"], kept["error"]), (self.old, False, None))
        hostcheck.record(self.conn, [hostcheck.Outcome("bridge", True, "fail", "no answer", "", 1, None)])
        gone = actions.runner_state_get(self.conn)[host_renew.SEEN]
        self.assertEqual((gone["info"], gone["error"], gone["last_at"] is not None), (None, "no answer", True))


if __name__ == "__main__":
    unittest.main()
