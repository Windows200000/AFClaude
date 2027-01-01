"""Offline tests for decision.move and for where a new decision goes (temp DBs): the roles, dry run, all or
nothing, the audit rows, --from-file, a slug clash, the project inherited from superseded entries, and the
start list and CLI reads staying the same for moved entries."""

import contextlib
import io
import json
import os
import unittest
from unittest import mock

import testenv  # noqa: F401  (hermetic DB/config; before any AFClaude module)
import actions
import permissions
import store
import tasks
from test_permissions import Base


class MoveBase(Base):
    def setUp(self):
        testenv.no_decision_gate(self)
        super().setUp()
        self.wide = self.add("wide one")
        self.words = self.add("owner's one", author="owner", words="keep this exactly")

    def add(self, title, author="task-manager", **kw):
        kw.setdefault("project", "none")
        return self.cli("decision.add", title=title, topics=["x"], author=author, **kw)["id"]

    def entry(self, did):
        return store.get_decision_entry(self.conn, did)

    def move(self, who, ids, project):
        actions.perform(self.conn, "decision.move", {"ids": ids, "project": project},
                        actor=self.actor[who], via="cli")

    def audits(self):
        return self.conn.execute("SELECT target_id, before, after FROM audit_log WHERE action = 'decision.move' "
                                 "AND after NOT LIKE '%refused%' ORDER BY rowid").fetchall()

    def run_cli(self, *argv, rc=0):
        out = io.StringIO()
        tasks._WHO = None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                mock.patch.dict(os.environ, {"CLAUDE_GUARD_DISABLE": "", "CLAUDE_CODE_SESSION_ID": ""}), \
                mock.patch.object(tasks, "delivery_notice"):
            got = tasks.main(["--db", self.db, "decision", *argv])
        self.assertEqual(got or 0, rc, out.getvalue())
        return out.getvalue()


class Move(MoveBase):
    def test_move_keeps_the_text_and_audits_each_entry(self):
        before = self.entry(self.words)
        r = self.cli("decision.move", ids=[self.wide, self.words, self.words, self.dec], project="alpha")
        self.assertEqual((r["moved"], r["already"]), ([self.wide, self.words], [self.dec]))
        after = self.entry(self.words)
        self.assertEqual(after["project_id"], self.A)
        for k in ("body", "body_sha256", "words", "title", "slug"):
            self.assertEqual(after[k], before[k], k)
        rows = self.audits()
        self.assertEqual([x[0] for x in rows], [self.wide, self.words])
        self.assertEqual(json.loads(rows[0][1]), {"project_id": None, "project": None})
        self.assertEqual(json.loads(rows[0][2]), {"project_id": self.A, "project": "alpha"})
        self.cli("decision.move", ids=[self.wide, self.words], project=None)          # moving back undoes it
        self.assertIsNone(self.entry(self.words)["project_id"])
        r = self.cli("decision.move", ids=[self.words], project=None)
        self.assertEqual((r["moved"], r["already"]), ([], [self.words]))
        self.assertEqual(len(self.audits()), 4)

    def test_one_bad_id_or_project_moves_nothing(self):
        for ids, project, err in (([self.wide, "D-999"], "alpha", store.NotFound),
                                  ([self.wide], "nowhere", store.NotFound), ([], "alpha", ValueError)):
            with self.assertRaises(err):
                self.cli("decision.move", ids=ids, project=project)
        self.assertIsNone(self.entry(self.wide)["project_id"])
        self.assertEqual(self.audits(), [])

    def test_slug_clash_in_the_target(self):
        there = self.add("t", project="beta", slug="same")
        mine = self.add("m", slug="same")
        with self.assertRaisesRegex(ValueError, f"{mine} and {there} both have the slug 'same'"):
            self.cli("decision.move", ids=[self.wide, mine], project="beta")
        self.assertIsNone(self.entry(self.wide)["project_id"])
        other = self.add("o", project="alpha", slug="same")            # two that move together clash too
        with self.assertRaisesRegex(ValueError, "both have the slug"):
            self.cli("decision.move", ids=[mine, other], project="afclaude")

    def test_roles(self):
        own_wide, own_a = [self.wide], [self.dec]
        cases = (("host", own_wide, "alpha", "allowed"), ("owner", own_wide, "alpha", "allowed"),
                 ("tm_afclaude", own_wide, "afclaude", "allowed"), ("tm_afclaude", own_wide, "alpha", "refused"),
                 ("tm_afclaude", own_a, "afclaude", "refused"),
                 ("tm_own", own_a, None, "refused"), ("tm_own", own_wide, "alpha", "refused"),
                 ("tm_own", own_a, "beta", "refused"), ("tm_other", own_a, "beta", "refused"),
                 ("manager", own_wide, "alpha", "refused"), ("manager", own_a, "beta", "refused"),
                 ("editor", own_a, None, "refused"), ("editor", own_a, "alpha", "allowed"),
                 ("viewer", own_a, "alpha", "refused"), ("none", own_a, "alpha", "refused"),
                 ("agent", own_a, "alpha", "proposal"), ("agent", own_a, "beta", "refused"),
                 ("agent", own_wide, "alpha", "refused"), ("runner", own_a, "alpha", "refused"))
        for who, ids, project, want in cases:
            got = permissions.check(self.conn, "decision.move", {"ids": ids, "project": project},
                                    self.actor[who]).outcome
            self.assertEqual(got, want, (who, ids, project))
        with self.assertRaises(actions.Forbidden):
            self.move("tm_other", own_a, "beta")
        with self.assertRaises(actions.Proposed):
            self.move("agent", own_a, "alpha")
        self.assertEqual(self.entry(self.dec)["project_id"], self.A)


class Cli(MoveBase):
    def test_dry_run_writes_nothing(self):
        count = lambda: self.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
        n = count()
        out = self.run_cli("move", "--project", "alpha", "--dry-run", self.wide, self.dec)
        self.assertIn("would move 1 to project alpha; 1 already there", out)
        self.assertIn("permission for this caller: allowed", out)
        self.assertIsNone(self.entry(self.wide)["project_id"])
        self.assertEqual(count(), n)

    def test_from_file(self):
        path = os.path.join(self.tmp.name, "s.tsv")
        with open(path, "w") as f:
            f.write(f"id\ttarget\treason\n{self.wide}\tAlpha\tr\n{self.words}\tfor-all\tr\n"
                    f"{self.dec}\tother:thing\tr\n")
        out = self.run_cli("move", "--project", "alpha", "--from-file", path)
        self.assertIn("moved 1 to project alpha; 0 already there", out)
        self.assertIn("skipped 2 rows of the file, their target is another one: for-all 1, other:thing 1", out)
        self.assertIsNone(self.entry(self.words)["project_id"])
        self.assertIn("no row", self.run_cli("move", "--project", "beta", "--from-file", path, rc=1))
        self.assertIn("one of the two", self.run_cli("move", "--project", "alpha", "--from-file", path, self.wide, rc=1))

    def test_reads_stay_the_same(self):
        reads = lambda: [self.run_cli("tldr"), self.run_cli("show", self.words), self.run_cli("find", "x")]
        before = reads()
        self.run_cli("move", "--project", "alpha", self.words, self.wide)
        self.assertEqual(reads(), before)
        self.run_cli("move", "--project", "none", self.words, self.wide)
        self.assertEqual(reads(), before)

    def test_add_says_where_it_went(self):
        base = ("add", "--title", "n", "--topic", "x", "--author", "task-manager")
        self.assertIn("name the project (--project", self.run_cli(*base, rc=1))
        self.assertIn("went to: for all projects (change: tasks.py decision move",
                      self.run_cli(*base, "--project", "none"))
        self.assertIn("went to: alpha (", self.run_cli(*base, "--project", "alpha"))


class Inherit(MoveBase):
    def setUp(self):
        super().setUp()
        self.in_a = self.add("a", author="owner", words="alpha rule here", project="alpha")

    def test_supersedes_inherits_the_project(self):
        r = self.cli("decision.add", title="new", topics=["x"], author="task-manager", supersedes=[self.in_a])
        self.assertEqual(r["where"], "alpha")
        self.assertEqual(self.entry(r["id"])["project_id"], self.A)
        r = self.cli("decision.add", title="wide", topics=["x"], author="task-manager", supersedes=[self.words])
        self.assertEqual(r["where"], "for all projects")

    def test_mixed_projects_need_the_flag(self):
        both = [self.in_a, self.words]
        with self.assertRaisesRegex(ValueError, "NOT SAVED: the superseded decisions are in different projects"):
            self.cli("decision.add", title="n", topics=["x"], author="task-manager", supersedes=both)
        for project, pid in (("none", None), ("beta", self.B)):
            r = self.cli("decision.add", title="n " + project, topics=["x"], author="task-manager",
                         supersedes=both, project=project)
            self.assertEqual(self.entry(r["id"])["project_id"], pid)

    def test_a_new_entry_names_its_project(self):
        count = lambda: (len(store.list_decision_entries(self.conn)),
                         self.conn.execute("SELECT COUNT(*) FROM agent_proposals").fetchone()[0])
        before = count()
        for who in ("cli", "agent"):
            with self.assertRaisesRegex(ValueError, "name the project .* none only .*Projects: .*alpha, beta"):
                actions.perform(self.conn, "decision.add", {"title": "n", "topics": ["x"], "author": "task-manager"},
                                actor=self.actor.get(who, who), via="cli")
        self.assertEqual(count(), before)

    def test_the_matrix_reads_the_inherited_project(self):
        check = lambda who, **p: permissions.check(self.conn, "decision.add", p, self.actor[who]).outcome
        self.assertEqual(check("tm_own", supersedes=[self.in_a]), "allowed")
        self.assertEqual(check("tm_afclaude", supersedes=[self.in_a]), "refused")
        self.assertEqual(check("tm_own", supersedes=[self.in_a], project="none"), "refused")
        self.assertEqual(check("tm_afclaude", project="none"), "allowed")
        self.assertEqual(check("agent", supersedes=self.in_a), "proposal")


if __name__ == "__main__":
    unittest.main()
