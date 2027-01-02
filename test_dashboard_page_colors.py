"""Colours and what is kept per person (colors.py, dashboard/pages/colors.py, docs/phase7_plan.md §3.4b) per role:
the colours for everyone, one's own, what every page then shows, and the set-up guide's mark. Made-up names."""
from __future__ import annotations

import os
import re
import sqlite3
import unittest
import uuid
from unittest import mock

import test_dashboard_page_talk as talk
from test_dashboard import SKIP

if not SKIP:
    import actions
    import colors
    import store

HERE = os.path.dirname(os.path.abspath(__file__))


def _source(name):
    with open(os.path.join(HERE, "dashboard", "web", "src", name), encoding="utf-8") as f:
        return f.read()


class Ids(unittest.TestCase):
    """The server checks the ids the page has."""

    @unittest.skipIf(bool(SKIP), SKIP)
    def test_the_meaning_colours_and_the_checks_are_the_pages_own(self):
        roles = _source("palette.ts").split("export const ROLE_COLORS")[1].split("\n];")[0]
        self.assertEqual(tuple(re.findall(r'\{ id: "(\w+)"', roles)), colors.ROLE_IDS)
        checks = _source("colorMath.ts").split("export const CHECKS")[1].split("\n];")[0]
        self.assertEqual(tuple(re.findall(r'\{ id: "(\w+)"', checks)), colors.CHECK_IDS)


@unittest.skipIf(bool(SKIP), SKIP)
class Colors(talk.Talk):
    def colors(self, who):
        return self.read(who, "colors")

    def share(self, who="owner", version=None, projects=(), meanings=(), checks=None, **more):
        if version is None:
            version = colors.shared(self.conn)["version"]
        return self.press(who, "colors", {"version": version, "checks": checks,
                                          "projects": [{"id": i, "color": c} for i, c in projects],
                                          "meanings": [{"id": i, "color": c} for i, c in meanings]}, **more)

    def keep(self, who, key, value, **more):
        return self.press(who, "me/preferences", {"key": key, "value": value}, **more)

    def kept(self, who, key, value):
        response = self.keep(who, key, value)
        self.assertEqual(response.status_code, 200, response.text)

    def painted(self, who):
        """Each page's colour of each project, as this reader gets it."""
        return {p["id"]: p["color"] for p in self.read(who, "projects")["projects"]}

    def stored(self, number):
        return store.get_project(self.conn, number)["color"]

    # ---- for everyone --------------------------------------------------------------------------

    def test_an_owner_changes_them_for_everyone_and_takes_one_back(self):
        response = self.share(projects=[(self.a, "#112233")], meanings=[("done", "#445566")], checks=["mono", "others"])
        self.assertEqual((response.status_code, response.json()), (200, {"version": 1}), response.text)
        self.assertEqual(self.stored(self.a), "#112233")
        for who in ("owner", "editor a", talk.WRITER):
            found = self.colors(who)
            self.assertEqual((found["meanings"], found["checks"], found["version"]),
                             ([{"id": "done", "color": "#445566"}], ["others", "mono"], 1), who)
            self.assertEqual(self.painted(who)[self.a], "#112233", who)
        self.assertEqual(self.share(projects=[(self.a, None)], meanings=[("done", None)]).status_code, 200)
        self.assertIsNone(self.stored(self.a))
        found = self.colors("owner")
        self.assertEqual((found["meanings"], found["checks"]), ([], ["others", "mono"]))
        mine = next(p for p in found["projects"] if p["id"] == self.a)
        self.assertEqual(mine["color"], mine["default_color"])

    def test_nobody_but_an_owner_changes_them(self):
        for who in (talk.WRITER, "editor a", "no role", "nobody"):
            self.assertIn(self.share(who, projects=[(self.b, "#112233")]).status_code, (401, 403), who)
        self.assertIsNone(self.stored(self.b))
        self.assertEqual(colors.shared(self.conn)["version"], 0)

    def test_the_second_of_two_owners_is_told_and_nothing_of_theirs_is_written(self):
        self.assertEqual(self.share(version=0, meanings=[("done", "#111111")]).status_code, 200)
        self.refused(self.share(version=0, projects=[(self.a, "#222222")], meanings=[("app", "#222222")]), 409,
                     "Someone else changed the colours for everyone")
        self.assertIsNone(self.stored(self.a))
        self.assertEqual(colors.shared(self.conn)["roles"], {"done": "#111111"})

    def test_a_retry_changes_them_once(self):
        key = str(uuid.uuid4())
        for _ in range(2):
            response = self.share(version=0, meanings=[("done", "#111111")], key=key)
            self.assertEqual(response.json(), {"version": 1}, response.text)

    def test_what_is_no_colour_is_refused_and_writes_nothing(self):
        for bad in ("red", "#12345", "#1234567", "#12345g", "url(x)"):
            self.assertEqual(self.share(projects=[(self.a, bad)]).status_code, 422, bad)
            self.assertEqual(self.share(meanings=[("done", bad)]).status_code, 422, bad)
            self.assertEqual(self.keep("editor a", f"color:project:{self.a}", bad).status_code, 422, bad)
            self.assertEqual(self.keep("editor a", "color:role:done", bad).status_code, 422, bad)
        self.assertEqual(self.share(meanings=[("rainbow", "#111111")]).status_code, 422)
        self.assertEqual(self.share(checks=["all"]).status_code, 422)
        self.assertEqual(self.share(projects=[(self.a, "#111111"), (999999, "#111111")]).status_code, 404)
        self.assertIsNone(self.stored(self.a))
        self.assertEqual(colors.shared(self.conn), {"version": 0, "roles": {}, "checks": None})
        self.assertEqual(self.count("user_preferences"), 0)

    # ---- one's own -----------------------------------------------------------------------------

    def test_ones_own_are_seen_by_oneself_alone_and_only_while_on(self):
        self.kept("editor a", "own_colors", True)
        self.kept("editor a", f"color:project:{self.a}", "#abcdef")
        self.kept("editor a", "color:role:app", "#fedcba")
        self.kept("editor a", "checks", ["high"])
        self.assertEqual(self.painted("editor a")[self.a], "#abcdef")
        self.assertNotEqual(self.painted("owner")[self.a], "#abcdef")
        mine = self.colors("editor a")["mine"]
        self.assertEqual((mine["own_colors"], mine["meanings"], mine["projects"], mine["checks"]),
                         (True, [{"id": "app", "color": "#fedcba"}], [{"id": self.a, "color": "#abcdef"}], ["high"]))
        # the colour for everyone stays what it is, for the page that edits it
        self.assertNotEqual(self.colors("editor a")["projects"][0]["color"], "#abcdef")
        other = self.colors("owner")["mine"]
        self.assertEqual((other["own_colors"], other["meanings"], other["projects"], other["checks"]),
                         (False, [], [], None))
        # every page: one place decides
        for path in ("home", "priority", "postbox", "decisions"):
            found = self.read("editor a", path)["projects"]
            self.assertEqual({p["id"]: p["color"] for p in found}[self.a], "#abcdef", path)
        self.kept("editor a", "own_colors", False)
        self.assertNotEqual(self.painted("editor a")[self.a], "#abcdef")
        self.assertEqual(self.colors("editor a")["mine"]["projects"], [{"id": self.a, "color": "#abcdef"}])

    def test_they_stay_over_another_sign_in(self):
        self.kept("editor a", "own_colors", True)
        self.kept("editor a", f"color:project:{self.a}", "#abcdef")
        uid = self.users["editor a"]
        again = self.client()
        new = self.conn.execute("SELECT MAX(id) FROM users").fetchone()[0]
        self.row("UPDATE auth_sessions SET user_id=? WHERE user_id=?", uid, new)
        self.clients["another browser"] = again
        self.assertEqual(self.painted("another browser")[self.a], "#abcdef")

    def test_only_a_project_new_since_they_were_switched_on_is_asked_about(self):
        self.assertEqual(self.colors(talk.WRITER)["mine"]["ask"], [])
        self.kept(talk.WRITER, "own_colors", True)
        self.assertEqual(self.colors(talk.WRITER)["mine"]["ask"], [])
        self.row("DELETE FROM user_preferences WHERE key=?", f"color:project:{self.b}")     # as if it were new
        self.assertEqual(self.colors(talk.WRITER)["mine"]["ask"], [self.b])
        self.assertEqual(self.colors(talk.WRITER)["mine"]["ask"], [self.b])                 # until chosen
        self.kept(talk.WRITER, f"color:project:{self.b}", "shared")
        self.assertEqual(self.colors(talk.WRITER)["mine"]["ask"], [])
        self.assertEqual(self.colors(talk.WRITER)["mine"]["projects"], [])
        self.kept(talk.WRITER, "own_colors", False)
        self.assertEqual(self.colors(talk.WRITER)["mine"]["ask"], [])

    def test_a_project_not_theirs_to_see_is_neither_sent_nor_kept(self):
        self.refused(self.keep("editor a", f"color:project:{self.b}", "#abcdef"), 404)
        self.refused(self.keep("owner", "color:project:999999", "#abcdef"), 404)
        self.kept(talk.WRITER, "own_colors", True)
        self.kept(talk.WRITER, f"color:project:{self.b}", "#abcdef")
        self.row("DELETE FROM grants WHERE user_id=? AND project_id=?", self.users[talk.WRITER], self.b)
        found = self.colors(talk.WRITER)
        self.assertEqual([p["id"] for p in found["projects"]], [self.a])
        self.assertEqual((found["mine"]["projects"], found["mine"]["ask"]), ([], []))

    def test_without_a_role_or_signed_in_there_is_nothing(self):
        for who, status in (("no role", 403), ("nobody", 401)):
            self.assertEqual(self.clients[who].get("/api/v1/colors").status_code, status)
            self.assertIn(self.keep(who, "guide_done", True).status_code, (status, 403))
        self.assertEqual(self.count("user_preferences"), 0)

    def test_the_guide_is_marked_for_oneself(self):
        self.assertFalse(self.colors("editor a")["mine"]["guide_done"])
        self.kept("editor a", "guide_done", True)
        self.kept("editor a", "guide_done", True)
        self.assertTrue(self.colors("editor a")["mine"]["guide_done"])
        self.assertFalse(self.colors("owner")["mine"]["guide_done"])

    def test_a_setting_of_the_wrong_kind_is_refused(self):
        for key, value in (("own_colors", "yes"), ("guide_done", None), ("checks", ["all"]), ("theme", "x"),
                           ("color:role:rainbow", "#111111"), ("color:project:x", "#111111")):
            self.assertEqual(self.keep("editor a", key, value).status_code, 422, key)
        self.assertEqual(self.count("user_preferences"), 0)

    def test_the_audit_names_the_key_only_and_history_shows_it_to_nobody(self):
        self.kept("editor a", f"color:project:{self.a}", "#abcdef")
        row = self.conn.execute("SELECT * FROM audit_log WHERE action='user.set_preference'").fetchone()
        self.assertNotIn("abcdef", " ".join(str(v) for v in tuple(row)))
        for who in ("owner", "editor a"):
            self.assertNotIn("user.set_preference", str(self.read(who, "history")))

    def test_their_rows_go_with_the_person_and_agents_and_machines_have_none(self):
        self.kept("editor a", "guide_done", True)
        uid = self.users["editor a"]
        machine = store.add_user(self.conn, "machine", "made-up laptop", "test")["id"]
        self.conn.commit()
        with self.assertRaises(ValueError):
            actions.perform(self.conn, "user.set_preference", {"user_id": machine, "key": "guide_done",
                                                               "value": True}, actor=f"user:{machine}", via="cli")
        with self.assertRaises(actions.Forbidden):
            actions.perform(self.conn, "user.set_preference", {"user_id": uid, "key": "guide_done", "value": True},
                            actor=f"user:{self.users['owner']}", via="cli")
        actions.perform(self.conn, "user.revoke", {"user_id": uid}, actor=f"user:{self.users['owner']}", via="cli")
        self.assertEqual(self.count("user_preferences"), 0)

    def test_a_broken_database_is_an_error(self):
        with mock.patch.object(actions, "perform", side_effect=sqlite3.OperationalError("database is locked")):
            self.refused(self.keep("owner", "guide_done", True), 503)
            self.refused(self.share(meanings=[("done", "#111111")]), 503)
        with mock.patch.object(store, "preferences", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual(self.clients["owner"].get("/api/v1/colors").status_code, 503)


if not SKIP:
    for name in [n for n in dir(talk.Talk) if n.startswith("test_") and n not in vars(Colors)]:
        setattr(Colors, name, None)             # the talk tests run in their own module


if __name__ == "__main__":
    unittest.main()
