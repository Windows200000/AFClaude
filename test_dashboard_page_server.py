"""The server endpoint (dashboard/pages/server.py, docs/phase6c_plan.md §3.6, §4.10) with real users, grants and
sessions: owners only, the stored results and what is named as old or unknown, computers, nothing of a host, and a
failed read."""
import json
import sqlite3
import unittest
from datetime import timedelta
from typing import get_args
from unittest import mock

from test_dashboard import SKIP
from test_dashboard_page_priority import Api

if not SKIP:
    import roles
    import store
    from dashboard import routes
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
        self.assertEqual([(e.name, e.access, e.role) for e in server.ENDPOINTS], [("server", "session", "owner")])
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


if __name__ == "__main__":
    unittest.main()
