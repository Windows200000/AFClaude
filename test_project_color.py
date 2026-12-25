"""projects.color (D-457, docs/phase6c_plan.md §5 S1): an additive column an existing database gains on connect,
"#rrggbb" or NULL, and nothing an older running copy can't live with."""
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

import testenv  # noqa: F401  (temp DB first)

import actions
import store


class Color(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp(prefix="afc-color-")
        self.addCleanup(shutil.rmtree, tmp, True)
        self.path = os.path.join(tmp, "afclaude.db")
        old = {t: [c for c in cols if (t, c[0]) != ("projects", "color")] for t, cols in store.COLUMNS.items()}
        with mock.patch.object(store, "COLUMNS", old):
            conn = store.connect(self.path, create=True)       # a database as the older code left it
            actions.perform(conn, "project.add", {"name": "alpha"}, actor="cli", via="cli")
            conn.close()

    def test_an_existing_database_gains_the_empty_column(self):
        raw = sqlite3.connect(self.path)
        self.assertNotIn("color", {r[1] for r in raw.execute("PRAGMA table_info(projects)")})
        version = raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        conn = store.connect(self.path)
        self.addCleanup(conn.close)
        self.assertEqual([(p["name"], p["color"]) for p in store.list_projects(conn)], [("alpha", None)])
        self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone(), version)
        raw.close()

    def test_only_a_colour_is_written(self):
        conn = store.connect(self.path)
        self.addCleanup(conn.close)
        for value in ("#8a2be2", "#FFFFFF", None):
            conn.execute("UPDATE projects SET color=?", (value,))
        for value in ("", "red", "#fff", "#12345g", "#1234567", "8a2be2a", " #8a2be2"):
            with self.subTest(value=value), self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE projects SET color=?", (value,))
        conn.rollback()

    def test_an_older_copy_still_writes(self):
        store.connect(self.path).close()                        # the newer code has added the column
        old = {t: [c for c in cols if (t, c[0]) != ("projects", "color")] for t, cols in store.COLUMNS.items()}
        with mock.patch.object(store, "COLUMNS", old):
            conn = store.connect(self.path)
            self.addCleanup(conn.close)
            actions.perform(conn, "project.add", {"name": "beta"}, actor="cli", via="cli")
            actions.perform(conn, "project.edit", {"project": "beta", "description": "d"}, actor="cli", via="cli")
            self.assertEqual(store.get_project(conn, "beta")["description"], "d")


if __name__ == "__main__":
    unittest.main()
