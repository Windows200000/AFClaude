"""A new project, its name and description, suggestions and who may create one (dashboard/pages/projects.py and
settings.py, docs/phase7_plan.md §3.3a) per role, and what the first start makes of it. Names and texts are
made up."""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

import test_dashboard_page_talk as talk
from test_dashboard import SKIP

if not SKIP:
    import actions
    import inbox
    import keepalive
    import store
    from dashboard import stepup

@unittest.skipIf(bool(SKIP), SKIP)
class ProjectWrites(talk.Talk):
    def setUp(self):
        super().setUp()
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        store.put_setting(self.conn, "working_root", self.root, "cli")
        self.conn.commit()

    def edit(self, who, number, name=None, about=None, version=None):
        """The body a page sends: `version` of what it shows (by default what is there now)."""
        if version is None:
            p = self.project(number)
            version = store.text_version(p["name"], p["description"]) if p else "0" * 16
        return self.press(who, f"projects/{number}/edit", {"name": name, "about": about, "version": version})

    def edited(self, who, number, **what):
        response = self.edit(who, number, **what)
        self.assertEqual(response.status_code, 200, response.text)

    def make(self, who="owner", name="Garden shed", about="Keep it dry.", color=None):
        return self.sent(who, "projects", {"name": name, "about": about, "color": color})

    def project(self, number):
        return store.get_project(self.conn, number)

    def stages(self, number):
        return [t["title"] for t in store.list_tasks(self.conn, project=number)]

    def allow_managers(self):
        actions.perform(self.conn, "setting.set", {"key": "project_create_by", "value": "managers"}, actor="cli",
                        via="cli")

    def notes(self, number):
        session = self.project(number)["manager_session"] or store.new_project_session(number)
        return [m for m in store.list_inbox(self.conn, "noted", session)]

    # ---- a new project -------------------------------------------------------------------------

    def test_an_owner_makes_one_at_the_bottom_with_a_colour_a_folder_name_and_a_first_stage(self):
        number = self.make(color="#123456")
        p = self.project(number)
        self.assertEqual((p["name"], p["description"], p["color"], p["folder"], p["path"]),
                         ("Garden shed", "Keep it dry.", "#123456", "garden-shed", None))
        self.assertEqual(p["rank"], max(r["rank"] for r in store.list_projects(self.conn)))
        self.assertEqual(self.stages(number), [actions.FIRST_STAGE])
        self.assertEqual(store.list_grants(self.conn, project_id=number), [])
        self.wake.assert_called()

    def test_without_a_description_it_stays_empty(self):
        number = self.make(about="")
        self.assertEqual(self.stages(number), [])
        self.assertIsNone(self.project(number)["description"])

    def test_only_owners_by_default_and_a_manager_reads_why(self):
        before = len(store.list_projects(self.conn))
        body = {"name": "x", "about": "", "color": None}
        self.refused(self.press(talk.WRITER, "projects", body), 403, "Only owners can create projects")
        for who in ("editor a", "no role", "nobody"):
            self.assertIn(self.press(who, "projects", body).status_code, (401, 403))
        self.assertEqual(len(store.list_projects(self.conn)), before)
        self.assertFalse(self.read(talk.WRITER, "projects")["can_create"])
        self.assertTrue(self.read("owner", "projects")["can_create"])

    def test_a_manager_may_by_the_setting_and_is_its_manager(self):
        self.allow_managers()
        self.assertTrue(self.read(talk.WRITER, "projects")["can_create"])
        self.assertFalse(self.read("editor a", "projects")["can_create"])
        number = self.make(talk.WRITER)
        self.assertEqual([(g["level"], g["source"], g["user_id"]) for g in
                          store.list_grants(self.conn, project_id=number)],
                         [("manager", "manual", self.users[talk.WRITER])])
        self.assertIn(number, [c["id"] for c in self.read(talk.WRITER, "projects")["projects"]])
        self.refused(self.press("editor a", "projects", {"name": "y", "about": "", "color": None}), 403)

    def test_a_manager_chooses_the_new_projects_colour_for_everyone_and_no_other(self):
        """D-496; D-473: the other projects' colours stay as they are."""
        self.allow_managers()
        others = {r["id"]: r["color"] for r in store.list_projects(self.conn)}
        number = self.make(talk.WRITER, color="#000000")
        self.assertEqual(self.project(number)["color"], "#000000")
        self.assertEqual({r["id"]: r["color"] for r in store.list_projects(self.conn) if r["id"] != number}, others)
        self.refused(self.press("editor a", "projects", {"name": "y", "about": "", "color": "#000000"}), 403)

    def test_without_a_working_folder_none_is_made_here(self):
        """Its first start would fail every time."""
        before = len(store.list_projects(self.conn))
        self.conn.execute("DELETE FROM settings WHERE key='working_root'")
        self.conn.commit()
        body = {"name": "Garden shed", "about": "Keep it dry.", "color": None}
        self.refused(self.press("owner", "projects", body), 409, "No working folder")
        self.assertEqual(len(store.list_projects(self.conn)), before)
        # by hand as before, and a start that meets it all the same writes nothing and says why (D-235)
        made = actions.perform(self.conn, "project.add", {"name": "By hand"}, actor="cli", via="cli")
        self.conn.execute("UPDATE projects SET folder='by-hand' WHERE id=?", (made["id"],))
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, "no working root"):
            keepalive._project_folder(self.conn, self.project(made["id"]), True, "runner:keepalive")
        self.assertIsNone(self.project(made["id"])["path"])

    def test_a_managers_new_project_names_no_folder_and_agents_make_none(self):
        self.allow_managers()
        actor = f"user:{self.users[talk.WRITER]}"
        for extra in ({"path": "/somewhere", "setup": True}, {}, {"setup": True, "rank": 1}):
            with self.subTest(extra), self.assertRaises(actions.Forbidden):
                actions.perform(self.conn, "project.add", {"name": "x", **extra}, actor=actor, via="dashboard")

    def test_a_name_that_exists_and_a_retry(self):
        key = "11111111-2222-4333-8444-555555555555"
        first = self.make_keyed(key)
        self.assertEqual(self.make_keyed(key), first)
        self.refused(self.press("owner", "projects", {"name": "Twice", "about": "", "color": None}), 422, "exists")
        self.assertEqual(self.press("owner", "projects", {"name": "", "about": "", "color": None}).status_code, 422)
        self.assertEqual(self.press("owner", "projects", {"name": "z", "about": "", "color": "red"}).status_code, 422)

    def make_keyed(self, key):
        return self.sent("owner", "projects", {"name": "Twice", "about": "", "color": None}, key=key)

    def test_a_broken_database_writes_nothing(self):
        with mock.patch.object(actions, "perform", side_effect=sqlite3.OperationalError("database is locked")):
            self.refused(self.press("owner", "projects", {"name": "x", "about": "", "color": None}), 503)
            self.refused(self.edit("owner", self.a, name="y"), 503)

    # ---- name and description ------------------------------------------------------------------

    def test_a_manager_renames_and_describes_and_others_are_refused(self):
        self.edited(talk.WRITER, self.b, name="Beta two")
        self.assertEqual(self.project(self.b)["name"], "Beta two")
        self.refused(self.edit(talk.WRITER, self.a, name="Beta two"), 403)     # viewer on a
        self.refused(self.edit("editor a", self.a, name="Beta two"), 403)
        self.refused(self.edit("editor a", self.b, name="Beta two"), 403)
        self.refused(self.edit("owner", 999999, name="Beta two"), 404)
        self.assertIn(self.edit("nobody", self.a, name="Beta two").status_code, (401, 403))
        self.refused(self.edit("owner", self.own, name="Beta two"), 403, "AFClaude's own")
        self.refused(self.edit("owner", self.a), 422)
        self.refused(self.edit("owner", self.a, name="Beta two"), 422, "exists")
        self.refused(self.press("owner", f"projects/{self.a}/edit", {"name": "x", "about": None}), 422)

    def test_a_change_made_meanwhile_saves_nothing(self):
        def shown():
            return next(c for c in self.read("owner", "projects")["projects"] if c["id"] == self.a)["version"]
        seen = shown()
        self.edited("owner", self.a, about="Someone else's.", version=seen)
        self.refused(self.edit("owner", self.a, about="Mine.", version=seen), 409, "meanwhile, so nothing was saved")
        self.refused(self.edit("owner", self.a, name="Mine", version=seen), 409)
        self.assertEqual(self.project(self.a)["description"], "Someone else's.")
        # its rank or chat changing is no change of what the page showed
        seen = shown()
        actions.perform(self.conn, "project.move", {"project": self.a, "rank": 3}, actor="cli", via="cli")
        actions.perform(self.conn, "project.edit",
                        {"project": self.a, "manager_session": "00000000-0000-4000-8000-0000000000bb"},
                        actor="cli", via="cli")
        self.edited("owner", self.a, name="Renamed", version=seen)
        self.assertEqual(self.project(self.a)["name"], "Renamed")

    def test_a_changed_description_leaves_one_unread_note_and_a_new_name_none(self):
        self.edited("owner", self.a, name="Alpha two")
        self.assertEqual(self.notes(self.a), [])
        self.edited("owner", self.a, about="First.")
        self.edited("owner", self.a, about="Second.")
        self.edited("owner", self.a, about="Second.")
        notes = self.notes(self.a)
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0]["text"].endswith("It now reads: Second."))
        text, ids = inbox.notes_insert(self.conn, self.project(self.a)["manager_session"])
        self.assertIn("It now reads: Second.", text)
        self.assertEqual(ids, [notes[0]["id"]])
        self.assertEqual(self.threads("owner"), [])                # not a conversation of anyone's

    def test_every_edit_leaves_the_note_but_the_task_managers_own(self):
        """D-301: CLI and MCP too; the project's task-manager knows what it wrote."""
        session = self.project(self.a)["manager_session"]

        def describe(text, actor, via):
            actions.perform(self.conn, "project.edit", {"project": self.a, "description": text}, actor=actor, via=via)
        describe("Its own.", f"task-manager:{session}", "cli")
        describe("Its own, by MCP.", f"task-manager:{session}", "mcp")
        self.assertEqual(self.notes(self.a), [])
        describe("By hand.", "cli", "cli")
        describe("By MCP.", "cli", "mcp")
        notes = self.notes(self.a)
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0]["text"].endswith("It now reads: By MCP."))
        # a note from before a /clear is rewritten, not joined by a second one
        after = "00000000-0000-4000-8000-0000000000cc"
        with mock.patch.object(store, "cleared_links", return_value={session: after}):
            actions.perform(self.conn, "project.edit", {"project": self.a, "manager_session": after}, actor="cli",
                            via="cli")
            describe("Later.", "cli", "cli")
        self.assertEqual([m["text"][-6:] for m in self.notes(self.a)], ["Later."])
        self.assertEqual(store.list_inbox(self.conn, "noted", session), [])

    def test_by_hand_a_project_is_made_as_before(self):
        made = actions.perform(self.conn, "project.add", {"name": "Hand made", "description": "x"}, actor="cli",
                               via="cli")
        self.assertEqual((made["folder"], made["color"], self.stages(made["id"])), (None, None, []))

    def test_before_the_first_start_the_description_is_not_noted_as_well(self):
        number = self.make()
        self.edited("owner", number, about="Changed.")
        self.assertEqual(self.notes(number), [])

    # ---- suggestions ---------------------------------------------------------------------------

    def propose(self, project):
        row = store.add_proposal(self.conn, project, None, "agent:00000000-0000-4000-8000-0000000000aa", "task.add",
                                 {"title": "Sweep", "project": store.get_project(self.conn, project)["name"]}, None,
                                 "Add a stage: Sweep")
        self.conn.commit()
        return row["id"]

    def test_an_editor_takes_or_drops_a_suggestion_of_their_project(self):
        taken, dropped, other = self.propose(self.a), self.propose(self.a), self.propose(self.b)
        self.sent("editor a", f"suggestions/{taken}/review", {"take": True})
        self.sent("editor a", f"suggestions/{dropped}/review", {"take": False})
        self.assertEqual((store.get_proposal(self.conn, taken)["status"],
                          store.get_proposal(self.conn, dropped)["status"]), ("approved", "rejected"))
        self.assertEqual(self.stages(self.a).count("Sweep"), 1)
        self.refused(self.press("editor a", f"suggestions/{taken}/review", {"take": True}), 409, "already")
        self.refused(self.press("editor a", f"suggestions/{other}/review", {"take": True}), 404)
        self.refused(self.press("owner", "suggestions/999999/review", {"take": True}), 404)
        here = self.propose(self.a)
        self.refused(self.press(talk.WRITER, f"suggestions/{here}/review", {"take": True}), 403)    # viewer on a
        self.assertIn(self.press("no role", f"suggestions/{here}/review", {"take": True}).status_code, (403, 404))
        self.sent(talk.WRITER, f"suggestions/{other}/review", {"take": False})

    # ---- who may create ------------------------------------------------------------------------

    def test_only_an_owner_sets_who_may_create_and_must_prove_it_again_when_old(self):
        path, body = "settings/project_create_by", {"value": "managers"}
        for who in ("editor a", talk.WRITER, "no role", "nobody"):
            self.assertIn(self.press(who, path, body).status_code, (401, 403))
        with mock.patch.object(stepup, "require_fresh", mock.AsyncMock()) as fresh:
            self.assertEqual(self.press("owner", path, body).status_code, 200)
        fresh.assert_awaited()
        self.assertEqual(actions.get_setting(self.conn, "project_create_by"), "managers")
        self.assertEqual(self.press("owner", path, {"value": "all"}).status_code, 422)

    # ---- the first start -----------------------------------------------------------------------

    def candidates(self):
        return [c["project_id"] for c in store.pick_project(self.conn)["candidates"]]

    def test_a_waiting_message_counts_as_something_to_start_with_and_an_empty_one_stays(self):
        number = self.make(about="")
        self.assertNotIn(number, self.candidates())
        self.sent("owner", f"projects/{number}/messages", {"text": "Start, please."})
        self.assertIn(number, self.candidates())
        bare = actions.perform(self.conn, "project.add", {"name": "Bare"}, actor="cli", via="cli")["id"]
        self.sent("owner", f"projects/{bare}/messages", {"text": "x"})
        self.assertNotIn(bare, self.candidates())            # no folder to start in: as before

    def test_the_folder_is_made_at_the_first_start_and_never_an_existing_one(self):
        root = self.root
        os.mkdir(os.path.join(root, "garden-shed"))
        os.symlink("/", os.path.join(root, "garden-shed-2"))
        numbers = [self.make(name=name) for name in ("Garden shed", "Garden: shed!", "../..")]
        paths = [keepalive._project_folder(self.conn, self.project(n), True, "runner:keepalive") for n in numbers]
        self.assertEqual(paths, [os.path.join(root, n) for n in ("garden-shed-3", "garden-shed-4", "project")])
        self.assertEqual([self.project(n)["path"] for n in numbers], paths)
        self.assertTrue(all(os.path.isdir(p) and not os.path.islink(p) for p in paths))

    def test_a_folder_name_is_never_a_path(self):
        for name, folder in (("Été  2!", "ete-2"), ("/x", "x"), ("..", "project"), ("日本", "project"),
                             ("a" * 80, "a" * 40)):
            self.assertEqual(store.folder_name(name), folder)


for _name in [n for n in dir(talk.Talk) if n.startswith("test_") and n not in ProjectWrites.__dict__]:
    setattr(ProjectWrites, _name, None)     # the harness only: its tests stay in their own module


if __name__ == "__main__":
    unittest.main()
