"""Sent files beyond the upload (D-733; docs/phase7_plan.md §3.4a): the backups hold each file once, restore and move
bring them back checked; making room (what is big, compress, remove); the row stays and says who removed it; nothing
goes by time."""
from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import tarfile
import unittest
import uuid
import zlib
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest import mock

import testenv  # noqa: F401  (sets the test's data dir before anything reads it)

import actions
import backup
import files
import pictures
import store
import test_files
from test_backup import Base as BackupBase


def big_png(side: int = 60, fill: int = 0) -> bytes:
    """A valid PNG stored with no compression at all, so compressing it saves much."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return len(body).to_bytes(4, "big") + kind + body + zlib.crc32(kind + body).to_bytes(4, "big")
    head = side.to_bytes(4, "big") * 2 + bytes([8, 0, 0, 0, 0])
    return (pictures.PNG_SIG + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress((b"\0" + bytes([fill]) * side) * side, 0))
            + chunk(b"IEND", b""))


class Pure(unittest.TestCase):
    def test_a_png_gets_smaller_with_the_same_pixels(self):
        data = big_png()
        small = files.smaller_png(data)
        assert small is not None
        self.assertLess(len(small), len(data) // 4)
        self.assertEqual(pictures.dimensions(small), (60, 60))
        at = small.index(b"IDAT")
        n = int.from_bytes(small[at - 4:at], "big")
        self.assertEqual(zlib.decompress(small[at + 4:at + 4 + n]), (b"\0" + b"\0" * 60) * 60)
        self.assertIsNone(files.smaller_png(small))
        self.assertIsNone(files.smaller_png(b"nonsense"))


@unittest.skipIf(bool(test_files.SKIP), test_files.SKIP)
class Web(test_files.Web):
    def attached(self, data, name="shot.png", who="editor a"):
        """A file sent with a message in project a -> its row."""
        number = self.uploaded(who, data=data, name=name)
        r = self.press(who, f"/api/v1/projects/{self.a}/messages", {"text": "see", "files": [number]})
        self.assertEqual(r.status_code, 200, r.text)
        return store.get_file(self.conn, number)

    def press(self, who, path, body, key=None):
        head = self.headers(who, "application/json")
        head["Idempotency-Key"] = key or str(uuid.uuid4())
        return self.clients[who].post(path, content=json.dumps(body), headers=head)

    def blob(self, row):
        return os.path.join(self.dir, files.blob_name(row))

    def remove(self, who, ids=(), pics=(), reason="fixed", **kw):
        return self.press(who, "/api/v1/storage/remove", {"files": list(ids), "pictures": list(pics), "reason": reason},
                         **kw)

    def test_removing_is_for_who_manages_the_project(self):
        row = self.attached(big_png())
        for who, status in (("viewer a", 403), ("editor a", 403), ("editor b", 403), ("no role", 403)):
            self.assertEqual(self.remove(who, [row["id"]]).status_code, status, who)
        anonymous = self.client()
        anonymous.cookies.clear()
        self.clients["nobody"] = anonymous
        self.assertEqual(self.remove("nobody", [row["id"]]).status_code, 401)
        self.assertTrue(os.path.isfile(self.blob(row)))
        self.conn.execute("UPDATE grants SET level='manager' WHERE user_id=?", (self.users["editor b"],))
        self.conn.commit()
        self.assertEqual(self.remove("editor b", [row["id"]]).status_code, 403)     # a manager, of another project
        self.conn.execute("UPDATE grants SET level='manager' WHERE user_id=?", (self.users["editor a"],))
        self.conn.commit()
        r = self.remove("editor a", [row["id"]], key="00000000-0000-4000-8000-000000000001")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("backups", r.json()["note"])
        self.assertEqual(self.remove("editor a", [row["id"]], key="00000000-0000-4000-8000-000000000001").json(), r.json())     # a retry
        self.assertFalse(os.path.exists(self.blob(row)))
        after = store.get_file(self.conn, row["id"])
        assert after is not None
        self.assertEqual((after["removed_by"], after["removed_reason"]), (f"user:{self.users['editor a']}", "fixed"))
        self.assertIn("was removed", files.note(self.conn, [after]))
        self.assertEqual(self.fetch("editor a", row["id"]).status_code, 404)
        self.assertEqual(self.remove("owner", [row["id"]]).status_code, 422)        # already gone
        self.assertEqual(self.remove("owner", [999]).status_code, 422)              # no such file

    def test_remove_refuses_and_never_takes_another_rows_bytes(self):
        one, two = self.attached(big_png()), self.attached(big_png(), name="again.png")
        for body in (([], "x"), ([one["id"], one["id"]], "x"), ([one["id"]], "  ")):
            self.assertEqual(self.remove("owner", body[0], reason=body[1]).status_code >= 400, True, body)
        self.assertEqual(self.remove("owner", [one["id"]]).status_code, 200)
        self.assertTrue(os.path.isfile(self.blob(two)))
        self.assertEqual(self.fetch("editor a", two["id"]).status_code, 200)

    def test_a_removed_picture_stays_and_says_so(self):
        notice = self.notice(self.a)
        number = store.add_pictures(self.conn, [{"mime": "image/png", "data": big_png(), "sha256": "s",
                                                 "caption": "A"}], "cli", notice_id=notice)[0]["id"]
        self.conn.commit()
        actions.perform(self.conn, "file.remove", {"pictures": [number], "reason": "the bug is fixed"},
                        actor="cli", via="cli")
        from dashboard import read_views
        ref = read_views.pictures_of(self.conn, "notice", notice)[0]
        self.assertIn("the bug is fixed", ref.removed)
        self.assertIsNone(store.get_picture(self.conn, number))
        self.assertIn("Removed by", store.picture_index(self.conn)[("notice", notice, None)][0]["caption"])

    def test_the_storage_read_and_compressing_are_the_owners(self):
        row = self.attached(big_png())
        other = self.attached(b"text " * 50, name="n.txt")
        for who, status in (("editor a", 403), ("viewer a", 403), ("no role", 403)):
            self.assertEqual(self.clients[who].get("/api/v1/storage").status_code, status)
            self.assertEqual(self.press(who, "/api/v1/storage/compress", {"files": [row["id"]]}).status_code, status)
        got = self.clients["owner"].get("/api/v1/storage").json()
        self.assertFalse(got["tight"])
        top = got["items"][0]
        self.assertEqual((top["id"], top["kind"], top["project_id"], top["project"], top["sent_in"]),
                         (row["id"], "file", self.a, "alpha", "message"))
        self.assertGreater(top["saves"], 1000)
        self.assertIsNone(got["items"][1]["saves"])
        self.free = files.floor_bytes(self.conn) + 1
        self.assertTrue(self.clients["owner"].get("/api/v1/storage").json()["tight"])
        self.free = 100 * test_files.GB
        self.assertEqual(self.press("owner", "/api/v1/storage/compress", {"files": [other["id"]]}).status_code, 409)
        self.assertEqual(self.press("owner", "/api/v1/storage/compress", {}).status_code >= 400, True)
        r = self.press("owner", "/api/v1/storage/compress", {"files": [row["id"]]})
        self.assertEqual(r.status_code, 200, r.text)
        after = store.get_file(self.conn, row["id"])
        assert after is not None
        self.assertEqual(r.json()["saved"], row["bytes"] - after["bytes"])
        self.assertFalse(os.path.exists(self.blob(row)))
        self.assertEqual(self.fetch("editor a", row["id"]).content, open(self.blob(after), "rb").read())
        self.assertEqual(os.listdir(os.path.join(self.dir, "tmp")), [])

    def test_a_failure_while_compressing_keeps_the_old_bytes(self):
        row = self.attached(big_png())
        with mock.patch.object(store, "add_audit", side_effect=sqlite3.OperationalError("disk I/O error")):
            r = self.press("owner", "/api/v1/storage/compress", {"files": [row["id"]]})
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(store.get_file(self.conn, row["id"]), row)
        self.assertTrue(os.path.isfile(self.blob(row)))
        files.sweep(self.conn)      # the new bytes, if they got their name, are no row's
        self.assertEqual(sorted(os.listdir(self.dir)), sorted(["tmp", files.blob_name(row)]))

    def test_an_agent_proposes_and_a_claude_manager_removes_with_a_reason(self):
        row = self.attached(big_png())
        self.assertEqual(actions.permissions.check(self.conn, "file.remove", {"files": [row["id"]]},
                                                   "agent:aaaaaaaa-0000-4000-8000-000000000009").outcome != "allowed",
                         True)
        from tasks import main
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--db", self.db, "file", "list"]), 0)
            self.assertEqual(main(["--db", self.db, "file", "remove", "--file", str(row["id"]), "--reason", "fixed"]), 0)
        self.assertIn(f"file {row['id']}:", out.getvalue())
        self.assertFalse(os.path.exists(self.blob(row)))

    def test_a_file_sent_twice_is_compressed_everywhere_and_listed_once(self):
        one, two = self.attached(big_png()), self.attached(big_png(), name="again.png")
        got = self.clients["owner"].get("/api/v1/storage").json()["items"]
        self.assertEqual([(i["ids"], i["times"]) for i in got], [([one["id"], two["id"]], 2)])
        r = self.press("owner", "/api/v1/storage/compress", {"files": [one["id"]]})
        self.assertEqual(r.status_code, 200, r.text)
        after = [store.get_file(self.conn, f["id"]) for f in (one, two)]
        self.assertEqual({(a["sha256"], a["bytes"]) for a in after}, {(after[0]["sha256"], after[0]["bytes"])})
        self.assertEqual(r.json()["saved"], one["bytes"] - after[0]["bytes"])
        self.assertEqual(sorted(os.listdir(self.dir)), sorted(["tmp", files.blob_name(after[0])]))

    def test_naming_both_rows_of_one_file_compresses_it_once(self):
        one, two = self.attached(big_png()), self.attached(big_png(), name="again.png")
        r = self.press("owner", "/api/v1/storage/compress", {"files": [one["id"], two["id"]]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["saved"], one["bytes"] - store.get_file(self.conn, two["id"])["bytes"])

    def test_removing_one_of_two_says_the_bytes_stay(self):
        one, two = self.attached(big_png()), self.attached(big_png(), name="again.png")
        first = self.remove("owner", [one["id"]]).json()
        self.assertEqual((first["kept"], first["note"]), ([one["id"]], actions.KEPT_NOTE))
        last = self.remove("owner", [two["id"]]).json()
        self.assertEqual((last["kept"], last["note"]), ([], actions.REMOVED_NOTE))

    def test_nothing_goes_by_time(self):
        row = self.attached(big_png())
        notice = self.notice(self.a)
        store.add_pictures(self.conn, [{"mime": "image/png", "data": big_png(), "sha256": "s", "caption": None}],
                           "cli", notice_id=notice)
        self.conn.execute("UPDATE notices SET dismissed_at='2001-01-01T00:00:00.000Z' WHERE id=?", (notice,))
        self.conn.execute("UPDATE files SET created_at='2001-01-01T00:00:00.000Z'")
        self.conn.execute("INSERT INTO settings(key, value, updated_at, updated_by) "
                          "VALUES ('picture_retention_days', '1', '2001-01-01T00:00:00.000Z', 'cli')")
        self.conn.commit()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(store.main(["prune-logs", "--db", self.db]), 0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM pictures WHERE length(data) > 0").fetchone()[0], 1)
        self.assertTrue(os.path.isfile(self.blob(row)))
        self.assertNotIn("picture_retention_days", actions.SETTINGS)


for _name in [n for n in vars(test_files.Web) if n.startswith("test_")]:
    setattr(Web, _name, None)       # test_files runs those; only its helpers are wanted here


class Backups(BackupBase):
    def setUp(self):
        super().setUp()
        self.data = os.path.dirname(self.src)
        self.dir = os.path.join(self.data, "files")
        self.store = os.path.join(self.out, "files")

    def add(self, data: bytes) -> dict:
        conn = store.connect(self.src)
        try:
            incoming = files.Incoming(files.folder(conn), 0, None)
            incoming.write(data)
            done = incoming.finish()
            row = actions.perform(conn, "file.add", {"name": "n", "mime": done.mime, "size": done.size,
                                                     "sha256": done.sha256, "staged": done.staged},
                                  actor="cli", via="cli")
            incoming.discard()
            conn.commit()
            return store.get_file(conn, row["id"])
        finally:
            conn.close()

    def make(self, **kw):
        with mock.patch.object(backup.store, "now_iso", return_value=f"2027-01-0{len(self.bundles()) + 1}T03:00:00.000Z"):
            return backup.create(self.out, self.src, **kw)["path"]

    def bundles(self):
        return sorted(n for n in os.listdir(self.out) if n.endswith(backup.SUFFIX)) if os.path.isdir(self.out) else []

    def restored(self, bundle, **kw):
        into = os.path.join(self.tmp, f"into-{len(os.listdir(self.tmp))}")
        return into, backup.restore(bundle, into, actor="cli", **kw)

    def test_without_a_file_nothing_is_different(self):
        bundle = self.make()
        self.assertEqual(backup.verify(bundle)["format_version"], 2)
        self.assertFalse(os.path.exists(self.store))
        into, out = self.restored(bundle)
        self.assertFalse(os.path.exists(os.path.join(into, "files")))
        self.assertNotIn("lost_files", out)

    def test_each_file_is_stored_once_and_comes_back(self):
        row, twin = self.add(b"hello " * 100), self.add(b"hello " * 100)
        name = files.blob_name(row)
        first = self.make()
        before = os.stat(os.path.join(self.store, name)).st_ino
        second = self.make()
        self.assertEqual(os.listdir(self.store).count(name), 1)
        self.assertEqual(os.stat(os.path.join(self.store, name)).st_ino, before)     # never written again
        self.assertEqual(backup.verify(second)["format_version"], 4)
        with tarfile.open(first) as tar:
            self.assertNotIn(f"files/{name}", tar.getnames())
        into, _ = self.restored(first)
        with open(os.path.join(into, "files", files.blob_name(twin)), "rb") as f:
            self.assertEqual(f.read(), b"hello " * 100)
        with mock.patch.object(backup, "READ_VERSIONS", (1, 2, 3)):         # code from before
            with self.assertRaisesRegex(backup.BackupError, "format 1 or 2 or 3 .*version 4"):
                backup.verify(first)

    def test_a_missing_or_damaged_file_is_named(self):
        row = self.add(b"abc" * 100)
        bundle = self.make()
        kept = os.path.join(self.store, files.blob_name(row))
        os.chmod(kept, 0o600)
        with open(kept, "wb") as f:
            f.write(b"x" * 300)
        for spoil in (None, os.remove):
            if spoil:
                spoil(kept)
            with self.assertRaisesRegex(backup.BackupError, f"#{row['id']} 'n'"):
                backup.verify(bundle, deep=True)
            with self.assertRaisesRegex(backup.BackupError, f"#{row['id']} 'n'"):
                self.restored(bundle)
            into, out = self.restored(bundle, without_lost_files=True)
            self.assertEqual(out["lost_files"], [f"#{row['id']} 'n'"])

    def test_a_lost_file_never_stops_the_database_backup(self):
        row, other = self.add(b"abc" * 100), self.add(b"there" * 100)
        os.remove(os.path.join(self.dir, files.blob_name(row)))
        label = f"#{row['id']} 'n'"
        made = backup.create(self.out, self.src)
        self.assertEqual(made["lost_files"], [label])
        bundle = made["path"]
        entries = made["manifest"]["files"]
        self.assertTrue(entries[f"files/{files.blob_name(row)}"]["missing"])
        self.assertNotIn("missing", entries[f"files/{files.blob_name(other)}"])
        self.assertEqual(os.listdir(self.store), [files.blob_name(other)])
        for deep in (False, True):
            self.assertEqual(backup.verify(bundle, deep=deep)["lost_files"], [label])
        with self.assertRaisesRegex(backup.BackupError, "--without-lost-files"):
            self.restored(bundle)
        into, out = self.restored(bundle, without_lost_files=True)
        self.assertEqual(out["lost_files"], [label])
        self.assertEqual(os.listdir(os.path.join(into, "files")), [files.blob_name(other)])
        with self.assertRaisesRegex(backup.BackupError, f"no backup of them: {label}"):
            self.make(kind="move", password=b"correct horse battery staple")
        self.assertEqual(len(self.bundles()), 1)
        self.assertEqual(self.leftovers(self.out), [])

    def test_the_daily_run_fails_loudly_and_keeps_the_last_complete_bundle(self):
        row = self.add(b"abc" * 100)
        days = [datetime(2027, 1, d, 3, 0, tzinfo=timezone.utc) for d in range(1, 21)]
        with mock.patch.object(backup, "backup_dir", return_value=self.out), \
                mock.patch.object(backup.store, "current_db", return_value=self.src), \
                mock.patch.object(actions, "backup_keep", return_value=0):
            def run(day):
                with mock.patch.object(backup.store, "now_iso", return_value=day.strftime("%Y-%m-%dT%H:%M:%S.000Z")):
                    return backup.run_scheduled(now=day)
            complete = run(days[0])["file"]
            os.remove(os.path.join(self.dir, files.blob_name(row)))
            os.remove(os.path.join(self.out, "files", files.blob_name(row)))
            for day in days[1:]:
                with self.assertRaisesRegex(backup.BackupError, f"database is backed up.*#{row['id']} 'n'"):
                    run(day)
            names = [r["file"] for r in backup.listing()]
        self.assertIn(complete, names)
        self.assertGreater(len(names), 1)
        self.assertLess(len(names), len(days))          # the retention still runs
        self.assertEqual(self.bundles(), sorted(names))

    def test_a_full_backup_disk_leaves_no_half_copy(self):
        self.add(b"abc" * 100)
        real = backup._open_private

        def full(path):
            f = real(path)
            if os.path.basename(path).startswith(backup.PART_PREFIX):
                f.write = mock.Mock(side_effect=OSError(28, "No space left on device"))
            return f

        with mock.patch.object(backup, "_open_private", full):
            with self.assertRaises(OSError):
                self.make()
        self.assertEqual((os.listdir(self.store), self.bundles()), ([], []))

    def test_a_file_leaves_the_backups_when_no_kept_bundle_names_it(self):
        row = self.add(b"abc" * 100)
        name = files.blob_name(row)
        first = self.make()
        self.do(self.src, "file.remove", files=[row["id"]], reason="done")
        other = self.add(b"other" * 10)
        second = self.make()
        self.assertEqual(backup.clean_store(self.out), [])
        self.assertTrue(os.path.isfile(os.path.join(self.store, name)))
        os.remove(first)
        with files.lock(self.store, shared=True):           # a backup is running: nothing goes
            self.assertEqual(backup.clean_store(self.out), [])
        self.assertEqual(backup.clean_store(self.out), [name])
        self.assertEqual(os.listdir(self.store).count(files.blob_name(other)), 1)
        backup.verify(second)

    def test_a_broken_bundle_stops_the_cleaning(self):
        self.add(b"abc")
        self.make()
        with open(os.path.join(self.out, "afclaude-backup-broken.tar.gz"), "wb") as f:
            f.write(b"junk")
        before = os.listdir(self.store)
        with self.assertRaisesRegex(backup.BackupError, "can't be read"):
            backup.clean_store(self.out)
        self.assertEqual(os.listdir(self.store), before)

    def test_no_bytes_are_removed_while_a_backup_copies(self):
        row = self.add(b"abc" * 100)
        real = backup.snapshot

        def remove_meanwhile(src, dst):
            real(src, dst)
            self.do(self.src, "file.remove", files=[row["id"]], reason="done")
            conn = store.connect(self.src)
            try:
                files.sweep(conn)
            finally:
                conn.close()

        with mock.patch.object(backup, "snapshot", remove_meanwhile):
            bundle = self.make()
        into, _ = self.restored(bundle)
        self.assertTrue(os.path.isfile(os.path.join(into, "files", files.blob_name(row))))
        conn = store.connect(self.src)
        try:
            self.assertEqual(files.sweep(conn)["files"], 1)
        finally:
            conn.close()

    def test_a_move_file_holds_the_files(self):
        row = self.add(b"abc" * 100)
        bundle = self.make(kind="move", password=b"correct horse battery staple")
        self.assertFalse(os.path.exists(self.store))
        elsewhere = os.path.join(self.tmp, "else")
        os.makedirs(elsewhere)
        moved = shutil.copy(bundle, elsewhere)
        into, _ = self.restored(moved, password=b"correct horse battery staple")
        self.assertEqual(os.listdir(os.path.join(into, "files")), [files.blob_name(row)])

    def test_a_restore_never_writes_over_files(self):
        bundle = self.make()
        into = os.path.join(self.tmp, "used")
        os.makedirs(os.path.join(into, "files"))
        open(os.path.join(into, "files", "keep"), "w").close()
        with self.assertRaisesRegex(backup.BackupError, "never writes over"):
            backup.restore(bundle, into, actor="cli")


if __name__ == "__main__":
    unittest.main()
