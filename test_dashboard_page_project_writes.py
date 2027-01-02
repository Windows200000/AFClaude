"""A new project, its name and description, suggestions and who may create one (dashboard/pages/projects.py and
settings.py, docs/phase7_plan.md §3.3a) per role, and what the first start makes of it. Names and texts are
made up."""
from __future__ import annotations

import os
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
        # the colour for everyone stays the owners' (D-473)
        self.refused(self.press(talk.WRITER, "projects", {"name": "y", "about": "", "color": "#000000"}), 403,
                     "Only owners choose")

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
            self.refused(self.press("owner", f"projects/{self.a}/edit", {"name": "y", "about": None}), 503)

    # ---- name and description ------------------------------------------------------------------

    def test_a_manager_renames_and_describes_and_others_are_refused(self):
        body = {"name": "Beta two", "about": None}
        self.sent(talk.WRITER, f"projects/{self.b}/edit", body)
        self.assertEqual(self.project(self.b)["name"], "Beta two")
        self.refused(self.press(talk.WRITER, f"projects/{self.a}/edit", body), 403)     # viewer on a
        self.refused(self.press("editor a", f"projects/{self.a}/edit", body), 403)
        self.refused(self.press("editor a", f"projects/{self.b}/edit", body), 403)
        self.refused(self.press("owner", "projects/999999/edit", body), 404)
        self.assertIn(self.press("nobody", f"projects/{self.a}/edit", body).status_code, (401, 403))
        self.refused(self.press("owner", f"projects/{self.own}/edit", body), 403, "AFClaude's own")
        self.refused(self.press("owner", f"projects/{self.a}/edit", {"name": None, "about": None}), 422)
        self.refused(self.press("owner", f"projects/{self.a}/edit", body), 422, "exists")

    def test_a_changed_description_leaves_one_unread_note_and_a_new_name_none(self):
        self.sent("owner", f"projects/{self.a}/edit", {"name": "Alpha two", "about": None})
        self.assertEqual(self.notes(self.a), [])
        self.sent("owner", f"projects/{self.a}/edit", {"name": None, "about": "First."})
        self.sent("owner", f"projects/{self.a}/edit", {"name": None, "about": "Second."})
        self.sent("owner", f"projects/{self.a}/edit", {"name": None, "about": "Second."})
        notes = self.notes(self.a)
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0]["text"].endswith("It now reads: Second."))
        text, ids = inbox.notes_insert(self.conn, self.project(self.a)["manager_session"])
        self.assertIn("It now reads: Second.", text)
        self.assertEqual(ids, [notes[0]["id"]])
        self.assertEqual(self.threads("owner"), [])                # not a conversation of anyone's

    def test_the_command_line_edits_as_before_and_leaves_no_note(self):
        actions.perform(self.conn, "project.edit", {"project": self.a, "description": "By hand."}, actor="cli",
                        via="cli")
        self.assertEqual(self.notes(self.a), [])
        made = actions.perform(self.conn, "project.add", {"name": "Hand made", "description": "x"}, actor="cli",
                               via="cli")
        self.assertEqual((made["folder"], made["color"], self.stages(made["id"])), (None, None, []))

    def test_before_the_first_start_the_description_is_not_noted_as_well(self):
        number = self.make()
        self.sent("owner", f"projects/{number}/edit", {"name": None, "about": "Changed."})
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
        root = tempfile.mkdtemp()
        os.mkdir(os.path.join(root, "garden-shed"))
        os.symlink("/", os.path.join(root, "garden-shed-2"))
        numbers = [self.make(name=name) for name in ("Garden shed", "Garden: shed!", "../..")]
        real = actions.get_setting
        with mock.patch.object(actions, "get_setting",
                               lambda conn, key: root if key == "working_root" else real(conn, key)):
            paths = [keepalive._project_folder(self.conn, self.project(n), True, "runner:keepalive")
                     for n in numbers]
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
