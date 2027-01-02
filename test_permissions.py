#!/usr/bin/env python3
"""Tests for phase 5a A3/A8 (docs/phase5a_plan.md §3.4, §5): the permission matrix (permissions.py) as
actions.perform applies it. Temp DBs only.

  the matrix      every action x every principal (host owner, owner, manager, editor, viewer, none, machine with and
                  without a grant, task-manager of the project / of another / of AFClaude, agent, runner) gives
                  allowed / proposal / refused as the plan's classes say; an action with no entry fails
  rules           viewers read questions but can't answer; only managers and owners force; managers can't touch
                  global settings or the project rank; agents' direct writes and proposals; D-283's pause clear
  always          perform does what the matrix says; nothing an autonomous caller was refused before A8 opened up;
                  what an older DB still holds (the roles_enforce row, roles_shadow) changes nothing
  around          ways past the matrix: an unknown or oddly written target, another project's session named next to an
                  own project, a crashing check, a reused idempotency key
  reads           read_filter narrows a listing to what the caller may see

    python3 -m unittest test_permissions
"""
import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)
import actions  # noqa: E402
import failstop  # noqa: E402
import permissions  # noqa: E402
import store  # noqa: E402
import tasks  # noqa: E402

ORDER = ("host", "owner", "manager", "editor", "viewer", "none", "machine_granted", "machine_ungranted",
         "tm_own", "tm_other", "tm_afclaude", "agent", "runner")
WORD = {"A": "allowed", "P": "proposal", "R": "refused"}


def exp(string):
    """'AAARRR...' in ORDER -> {principal: outcome word}."""
    assert len(string) == len(ORDER), string
    return dict(zip(ORDER, (WORD[c] for c in string)))


#                 host owner mgr edit view none mach+ mach- tm-own tm-other tm-afc agent runner
OWNER_GLOBAL = exp("A A R R R R R R R R R R R".replace(" ", ""))
DEPLOY = exp("A A R R R R R R R R A R A".replace(" ", ""))
INTERNAL = exp("A R R R R R R R R R R R A".replace(" ", ""))
OWNER_RUNNER = exp("A A R R R R R R R R R R A".replace(" ", ""))
PROJECT_WRITE = exp("A A A A R R A R A R R P R".replace(" ", ""))        # an agent proposes
TASK_START = exp("A A A A R R A R A R R A R".replace(" ", ""))           # an agent starts a pending task directly
NO_AGENT_NO_TM = exp("A A A A R R A R R R R R R".replace(" ", ""))       # editors and up only (answers, the box)

CLASSES = [
    (("project.add project.move project.delete project.manager_launch session.decide session.clear rule.add "
      "rule.remove setting.set setting.reset window.set prompt.set prompt.reset user.rename user.revoke "
      "machine.rename machine.revoke machine.code auth.session_revoke setup.mint_code install.unfenced masterkey.rotate "
      "install.setup_step install.working_root install.path_map install.setup_setting goal.set file.compress"
      ).split(), OWNER_GLOBAL),
    (("question.import setting.import install.stamp install.legacy_root install.claude_config install.restored install.moved prompt.defaults_sync prompt_var.migrate "
      "decision.import decision.seed decision.activate_own").split(), DEPLOY),
    (["install.validation", "goal.clear"], OWNER_RUNNER),              # 5d X6, D-681: the owner and a runner
    (["writers.set", "start_insert.set", "models.forget", "usage.correct", "host.renew"], exp("AARRRRRRRRARR")),      # owner and AFClaude's task-manager; no runner
    (("request.start request.finish driven.set driven.launched driven.link session.cleared handoff.consume inbox.triage inbox.triage_hold "
      "inbox.hold inbox.redeliver inbox.defer inbox.deliver inbox.include inbox.fail typed.record log.prune runner.prune run.open run.close run.deliver health.tell "
      "proposal.alert request.wake masterkey.check backup.record backup.prune backup.problem_set backup.problem_clear file.prune refusal.import "
      "refusal.followed notice.post_once host.renew_claim start_insert.consume sprint.start sprint.update sprint.end goal.moved auth.mds_store "
      "auth.mds_retry docs.mirror").split(), INTERNAL),
    (("task.add task.ask task.edit task.priority task.move task.cancel task.reopen task.block task.finish "
      "task.finishing task.update question.close project.priority prompt_var.set prompt_var.reset notice.post doc.set "
      "decision.add decision.edit decision.delete decision.expire decision.keywords decision.topics "
      "decision.link decision.resolve decision.judge decision.ask decision.covered decision.move refusal.solve refusal.reopen").split(), PROJECT_WRITE),
    (["task.start"], TASK_START),
    (["task.answer", "task.forward"], exp("AAAARRARARRRR")),
    (["decision.confirm", "decision.undo", "question.answer", "question.decide", "inbox.post", "inbox.retry", "inbox.dismiss",
      "file.add"],
     NO_AGENT_NO_TM),
    (["file.remove"], exp("AAARRRRRARRPR")),                          # D-733: manager up and the project's task-manager
    (["inbox.reply", "notice.dismiss"], exp("AAAARRARARRRR")),
    (["proposal.review"], exp("AAAARRARARRRR")),                      # editors up and the project's task-manager
    (["project.edit"], exp("AAARRRRRARRRA")),
    (["request.add"], exp("AAARRRRRRRRRR")),                          # work_on_now: a forced run
    (["grant.set", "grant.remove"], exp("AAARRRRRRRRRR")),
    (["doc.append"], exp("AAAARRARARRPA")),
    (["doc.sync"], exp("AAAARRARARRRA")),
    (["decision.compact_add", "decision.compact_close", "decision.compact_duplicates"], exp("AARRRRRRAAAAR")),   # D-706: any agent proposes
    (["decision.compact_sentences", "decision.compact_by"], exp("AARRRRRRRRARR")),   # D-722, D-726
    (["decision.compact_approve", "decision.compact_reject", "decision.compact_undo"],   # D-735: who may write there
     NO_AGENT_NO_TM),
    (["decision.compact_confirm", "decision.compact_decline"], exp("AARRRRRRARRRR")),   # D-715: owner and task-manager
    (["user_model.set", "cost_model.set"], exp("AARRRRRRRRRRA")),
    (["automation.set"], exp("AARRRRRRRRARA")),                       # paused=False: a pause clear (D-283)
    (["automation.set_project"], exp("AAARRRRRARRRA")),               # D-335: the project's manager; tm: a clear only
    (["machine.register", "machine.seen"], exp("AAAAAAAAAAAAA")),
    (["auth.session_login", "auth.session_rotate", "auth.session_logout", "auth.challenge_begin",
      "auth.challenge_claim"], exp("AAAAAARRRRRRR")),
    # phase 6a S4, the local login (here without a user_id; acting on one's own account: test_dashboard_credentials)
    (["user.create_person", "auth.forget_devices", "auth.oidc_configure", "auth.reset_user", "colors.share"],
     OWNER_GLOBAL),
    (("user.set_display_tz auth.oidc_link auth.oidc_unlink auth.set_password auth.rehash_password auth.set_totp auth.use_totp_step "
      "auth.set_recovery_codes auth.use_recovery_code auth.remember_device auth.clear_factors auth.record_failure "
      "auth.clear_failures passkey.register passkey.confirm passkey.rename passkey.remove passkey.used passkey.disable "
      "auth.oidc_begin auth.oidc_claim_flow auth.oidc_identity auth.oidc_refused "
      "auth.oidc_backchannel_logout auth.sso_only_off user.set_preference"
      ).split(), exp("ARRRRRRRRRRRR")),
]
SEPARATE = {"handoff.write", "grant.sync_groups", "setup.claim_code",       # tested on their own below
            "notice.put_away", "postbox.put_away", "inbox.put_away"}                          # test_dashboard_page_postbox


class Base(unittest.TestCase):
    def setUp(self):
        actions._roles_logged.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "t.db")
        self.conn = store.connect(self.db, create=True)
        self.A = self.project("alpha", os.path.join(self.tmp.name, "a"))
        self.B = self.project("beta", os.path.join(self.tmp.name, "b"))
        self.OWN = self.project("afclaude", HERE)
        self.sess = {k: f"aaaaaaaa-0000-4000-8000-00000000000{i}" for i, k in enumerate(("A", "B", "OWN", "AG", "REV"), 1)}
        for name, pid in (("A", self.A), ("B", self.B), ("OWN", self.OWN)):
            self.cli("project.edit", project=pid, manager_session=self.sess[name])
        self.conn.execute("INSERT INTO driven_sessions(session_id, kind, started_at, project_id) "
                          "VALUES (?, 'request', '2026-11-01T00:00:00.000Z', ?)", (self.sess["AG"], self.A))
        self.conn.commit()
        u = {}
        for key, kind in (("owner", "person"), ("manager", "person"), ("editor", "person"), ("viewer", "person"),
                          ("none", "person"), ("machine_granted", "machine"), ("machine_ungranted", "machine")):
            u[key] = store.add_user(self.conn, kind, key, "test")["id"]
        self.conn.commit()
        self.cli("grant.set", user_id=u["owner"], scope="owner")
        for key, lvl in (("manager", "manager"), ("editor", "editor"), ("viewer", "viewer"),
                         ("machine_granted", "editor")):
            self.cli("grant.set", user_id=u[key], scope="project", project=self.A, level=lvl)
        self.users = u
        self.actor = {"host": "cli", "owner": f"user:{u['owner']}", "manager": f"user:{u['manager']}",
                      "editor": f"user:{u['editor']}", "viewer": f"user:{u['viewer']}", "none": f"user:{u['none']}",
                      "machine_granted": f"machine:{u['machine_granted']}",
                      "machine_ungranted": f"machine:{u['machine_ungranted']}",
                      "tm_own": f"task-manager:{self.sess['A']}", "tm_other": f"task-manager:{self.sess['B']}",
                      "tm_afclaude": f"task-manager:{self.sess['OWN']}", "agent": f"agent:{self.sess['AG']}",
                      "runner": "runner:keepalive"}
        self.task = self.cli("task.add", title="t", project="alpha")["id"]
        self.dec = self.cli("decision.add", title="d", topics=["x"], author="task-manager", project="alpha")["id"]
        self.notice = self.cli("notice.post", title="n", text="x", project=self.A)["id"]
        self.msg = self.cli("inbox.post", text="hi", project="alpha")["id"]
        self.prop = store.add_proposal(self.conn, self.A, None, self.actor["agent"], "doc.set", {"name": "x"}, None,
                                       "doc.set x")["id"]
        store.add_refusal(self.conn, {"uid": "u", "at": "2026-11-01T00:00:00+00:00", "tool": "Bash", "cause": "c"}, self.A, "test")
        self.refusal = store.list_refusal_causes(self.conn, self.A)[0]["id"]
        self.conn.commit()
        self.params = self.make_params()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def project(self, name, path):
        os.makedirs(path, exist_ok=True)
        return actions.perform(self.conn, "project.add", {"name": name, "path": path}, actor="cli", via="cli")["id"]

    def cli(self, _action, /, **params):
        return actions.perform(self.conn, _action, params, actor="cli", via="cli")

    def make_params(self):
        p = {}
        for n in actions.ACTIONS:
            fam = n.split(".")[0]
            p[n] = {"task": {"task_id": self.task}, "question": {"task_id": self.task},
                    "doc": {"project": "alpha", "name": "progress"}, "decision": {"decision": self.dec},
                    "project": {"project": "alpha"}, "grant": {"scope": "project", "project": "alpha"},
                    "prompt_var": {"project": "alpha"}, "proposal": {"proposal_id": self.prop},
                    "refusal": {"cause_id": self.refusal}}.get(fam, {})
        p["task.add"] = p["task.ask"] = {"project": "alpha"}
        p["decision.add"] = {"project": "alpha"}
        p["decision.move"] = {"ids": [self.dec], "project": "alpha"}
        sent = store.add_file(self.conn, "f", "text/plain", 1, "0" * 64, self.actor["owner"])
        store.attach_files(self.conn, [sent], self.msg, self.actor["owner"])
        p["file.remove"] = {"files": [sent]}
        p["notice.post"] = {"project": self.A}
        p["notice.dismiss"] = {"notice_id": self.notice}
        p["request.add"] = {"kind": "work_on_now", "target": "alpha"}
        tidy = store.add_decision_proposal(self.conn, store.open_compaction(self.conn, "cli"), {
            "kind": "remove", "entries": {}, "before": {self.dec: {"project_id": self.A}}, "after": {},
            "reason": "r"}, "cli")
        self.conn.commit()
        for n in ("confirm", "decline", "approve", "reject", "undo"):
            p[f"decision.compact_{n}"] = {"proposal": tidy}
        for n in ("inbox.post",):
            p[n] = {"project": "alpha"}
        for n in ("inbox.reply", "inbox.retry", "inbox.dismiss"):
            p[n] = {"message_id": self.msg}
        p["automation.set"] = {"paused": False}
        p["automation.set_project"] = {"project": "alpha", "paused": False}
        return p

    def check(self, _action, who, **over):
        return permissions.check(self.conn, _action, dict(self.params.get(_action, {}), **over), self.actor[who])

    def outcome(self, _action, who, **over):
        return self.check(_action, who, **over).outcome


class Matrix(Base):
    def test_every_action_has_an_entry_and_every_entry_an_action(self):
        self.assertEqual(permissions.mismatch(actions.ACTIONS), [])

    def test_a_new_action_without_a_perm_fails_and_is_refused(self):
        spec = actions.ACTIONS["task.add"]
        with mock.patch.dict(actions.ACTIONS, {"x.new": spec}):
            self.assertEqual(permissions.mismatch(actions.ACTIONS), ["x.new"])
        with mock.patch.dict(permissions.MATRIX, {"x.new": permissions.Perm()}, clear=False):
            self.assertEqual(permissions.mismatch(actions.ACTIONS), ["x.new"])      # an entry with no action
        v = permissions.check(self.conn, "x.new", {}, "user:1")
        self.assertEqual((v.outcome, "deny by default" in v.reason), ("refused", True))

    def test_every_action_is_in_exactly_one_class(self):
        named = [n for names, _ in CLASSES for n in names]
        self.assertEqual(len(named), len(set(named)))
        self.assertEqual(set(named) | SEPARATE, set(actions.ACTIONS))

    def test_action_by_principal(self):
        bad = []
        for names, want in CLASSES:
            for name in names:
                for who in ORDER:
                    got = self.outcome(name, who)
                    if got != want[who]:
                        bad.append(f"{name} by {who}: {got} (wanted {want[who]}): {self.check(name, who).reason}")
        self.assertEqual(bad, [], "\n".join(bad))

    def test_a_revoked_user_and_an_unknown_actor_are_refused(self):
        self.cli("user.revoke", user_id=self.users["editor"])
        self.assertEqual(self.outcome("task.add", "editor"), "refused")
        for actor in ("mcp:abc", "user:999", "agent:unknown"):
            self.assertEqual(permissions.check(self.conn, "task.add", {"project": "alpha"}, actor).outcome, "refused")

    def test_legacy_runner_actors_are_runners(self):
        for actor in ("keepalive", "dispatcher", "runner"):
            self.assertEqual(permissions.check(self.conn, "driven.set", {}, actor).outcome, "allowed")
        self.assertEqual(permissions.check(self.conn, "setting.set", {}, "keepalive").outcome, "refused")

    def test_the_web_process_stores_the_metadata_list_and_nothing_else(self):
        """6b P3: the actor "web" (the first fetch at a registration) takes auth.mds_store and its retry alone."""
        def allowed(actor):
            return {n for n in actions.ACTIONS
                    if permissions.check(self.conn, n, self.params.get(n, {}), actor).outcome == "allowed"}
        self.assertEqual(allowed("web") - allowed("nobody"), {"auth.mds_store", "auth.mds_retry"})


class Rules(Base):
    def test_viewers_see_questions_but_cannot_answer(self):
        q = self.cli("task.ask", question="which?", project="alpha")["id"]
        for name in ("task.answer", "question.answer", "question.decide"):
            self.assertEqual(self.outcome(name, "viewer", task_id=q), "refused")
            self.assertEqual(self.outcome(name, "editor", task_id=q), "allowed")
        seen = actions.read_filter(self.conn, self.actor["viewer"], None, "tasks",
                                   store.list_tasks(self.conn, kind=store.QUESTION_KIND), lambda t: t["project_id"])
        self.assertEqual([t["id"] for t in seen], [q])
        vis = permissions.visible_projects(self.conn, self.actor["viewer"])
        self.assertEqual(vis, frozenset({self.A}))

    def test_who_may_dismiss_a_notice_may_reply_to_it(self):
        """D-409: the reply is scoped by the notice's project, not by the parameters; install-wide: owners."""
        own = self.notice
        other = self.cli("notice.post", title="b", text="x", project=self.B)["id"]
        wide = self.cli("notice.post", title="w", text="x")["id"]
        for who in ORDER:
            if who.startswith("tm_"):                 # D-564: a task-manager dismisses its own, it replies to none
                continue
            for nid in (own, other, wide):
                self.assertEqual(permissions.check(self.conn, "inbox.post", {"notice": nid}, self.actor[who]).outcome,
                                 permissions.check(self.conn, "notice.dismiss", {"notice_id": nid},
                                                   self.actor[who]).outcome, f"{who} on notice {nid}")
        for nid, want in ((own, "allowed"), (other, "refused"), (wide, "refused")):
            got = permissions.check(self.conn, "inbox.post", {"notice": nid}, self.actor["editor"]).outcome
            self.assertEqual(got, want, nid)
        self.assertEqual(permissions.check(self.conn, "inbox.post", {"notice": wide}, self.actor["owner"]).outcome,
                         "allowed")

    def test_only_managers_and_owners_force(self):
        for who, want in (("owner", "allowed"), ("manager", "allowed"), ("editor", "refused"),
                          ("viewer", "refused"), ("machine_granted", "refused")):
            self.assertEqual(self.outcome("request.add", who), want, who)
        # continue_now (a stalled session) and review_now are global: a manager of the project is not enough
        for kind, target in (("continue_now", "abc"), ("review_now", None)):
            self.assertEqual(self.outcome("request.add", "manager", kind=kind, target=target), "refused")
            self.assertEqual(self.outcome("request.add", "owner", kind=kind, target=target), "allowed")
        # a manager of another project can't force this one
        self.cli("grant.set", user_id=self.users["none"], scope="project", project=self.B, level="manager")
        self.assertEqual(self.outcome("request.add", "none"), "refused")

    def test_managers_cannot_touch_global_settings_or_project_rank(self):
        for name in ("setting.set", "setting.reset", "window.set", "project.move", "project.add", "prompt.set",
                     "rule.add", "session.decide", "user.revoke", "machine.code", "automation.set",
                     "install.stamp", "project.delete"):
            self.assertEqual(self.outcome(name, "manager"), "refused", name)
        self.assertEqual(self.outcome("project.edit", "manager"), "allowed")        # a project's own fields
        self.assertEqual(self.outcome("project.priority", "editor"), "allowed")     # stage priorities: editors

    def test_managers_grant_editor_and_viewer_on_their_project_only(self):
        self.assertEqual(self.outcome("grant.set", "manager"), "allowed")
        self.assertEqual(self.outcome("grant.set", "manager", scope="owner", project=None), "refused")
        self.assertEqual(self.outcome("grant.set", "manager", project="beta"), "refused")
        self.assertEqual(self.outcome("grant.set", "editor"), "refused")

    def test_a_task_moved_to_another_project_needs_both(self):
        self.assertEqual(self.outcome("task.edit", "editor", project="alpha"), "allowed")
        self.assertEqual(self.outcome("task.edit", "editor", project="beta"), "refused")
        self.assertEqual(self.outcome("task.edit", "editor", project="brand-new"), "refused")   # creates a project

    def test_task_with_no_project_is_global(self):
        t = self.cli("task.add", title="loose")["id"]
        self.assertEqual(self.outcome("task.edit", "manager", task_id=t), "refused")
        self.assertEqual(self.outcome("task.edit", "owner", task_id=t), "allowed")
        self.assertEqual(self.outcome("task.edit", "agent", task_id=t), "refused")

    def test_install_wide_decisions_belong_to_afclaudes_project(self):
        d = self.cli("decision.add", project="none", title="wide", topics=["x"], author="task-manager")["id"]
        self.assertEqual(self.outcome("decision.edit", "tm_afclaude", decision=d), "allowed")
        self.assertEqual(self.outcome("decision.edit", "tm_own", decision=d), "refused")
        self.assertEqual(self.outcome("decision.edit", "editor", decision=d), "refused")
        self.assertEqual(self.outcome("decision.add", "tm_afclaude", project="none"), "allowed")
        self.assertEqual(self.outcome("decision.edit", "owner", decision=d), "allowed")
        self.assertEqual(self.outcome("decision.edit", "tm_other", decision=d), "refused")

    def test_install_wide_decisions_are_owner_only_for_humans(self):
        """D-184 / plan §0 "Global = owner only": a manager or editor of AFClaude's own project doesn't write
        install-wide decisions; AFClaude's task-manager does, and an agent of that project proposes."""
        mgr = store.add_user(self.conn, "person", "afc-manager", "test")["id"]
        self.cli("grant.set", user_id=mgr, scope="project", project=self.OWN, level="manager")
        ed = store.add_user(self.conn, "person", "afc-editor", "test")["id"]
        self.cli("grant.set", user_id=ed, scope="project", project=self.OWN, level="editor")
        d = self.cli("decision.add", project="none", title="wide", topics=["x"], author="task-manager")["id"]
        for who in (f"user:{mgr}", f"user:{ed}"):
            for act, over in (("decision.edit", {"decision": d}), ("decision.add", {"project": "none"})):
                v = permissions.check(self.conn, act, dict(self.params[act], **over), who)
                self.assertEqual(v.outcome, "refused", (who, act))
                self.assertIn("owner only", v.reason)
            # the same user still writes the project's own decisions
            own = self.cli("decision.add", title="own", topics=["x"], author="task-manager", project=self.OWN)["id"]
            self.assertEqual(permissions.check(self.conn, "decision.edit", {"decision": own}, who).outcome, "allowed")
        self.conn.execute("INSERT INTO driven_sessions(session_id, kind, started_at, project_id) "
                          "VALUES (?, 'request', '2026-11-01T00:00:00.000Z', ?)", (self.sess["REV"], self.OWN))
        self.conn.commit()
        self.assertEqual(permissions.check(self.conn, "decision.edit", {"decision": d},
                                           f"agent:{self.sess['REV']}").outcome, "proposal")
        self.assertEqual(self.outcome("decision.edit", "agent", decision=d), "refused")       # works in alpha

    def test_pause_clear_is_the_task_managers_one_owner_only_exception(self):
        self.assertEqual(self.outcome("automation.set", "tm_afclaude", paused=True), "refused")   # only a clear
        self.assertEqual(self.outcome("automation.set", "tm_own", paused=False), "refused")       # install-wide
        self.assertEqual(self.outcome("automation.set_project", "tm_own", paused=False), "allowed")
        self.assertEqual(self.outcome("automation.set_project", "tm_own", paused=True), "refused")
        self.assertEqual(self.outcome("automation.set_project", "tm_other", paused=False), "refused")

    def test_the_projects_manager_pauses_and_resumes_its_project_d335(self):
        for paused in (True, False):
            self.assertEqual(self.outcome("automation.set_project", "manager", paused=paused, reason="r"),
                             "allowed", paused)
            self.assertEqual(self.outcome("automation.set_project", "owner", paused=paused, reason="r"), "allowed")
            for who in ("editor", "viewer", "none", "machine_granted", "machine_ungranted"):
                self.assertEqual(self.outcome("automation.set_project", who, paused=paused, reason="r"), "refused",
                                 (who, paused))
        # only its own project: alpha's manager has nothing on beta
        self.assertEqual(self.outcome("automation.set_project", "manager", project="beta", paused=True), "refused")
        # the install-wide pause stays the owner's (the AFClaude task-manager's clear aside, D-283)
        self.assertEqual(self.outcome("automation.set", "manager", paused=True), "refused")
        self.assertEqual(self.outcome("automation.set", "manager", paused=False), "refused")

    def test_an_editor_cannot_edit_a_project_d334(self):
        """Name, path and the task-manager session stay manager-only: an editor is refused, a manager allowed."""
        for who in ("editor", "viewer", "none", "machine_granted", "agent"):
            self.assertNotEqual(self.outcome("project.edit", who, name="x", path="/x"), "allowed", who)
        self.assertEqual(self.outcome("project.edit", "editor"), "refused")
        self.assertEqual(self.outcome("project.edit", "manager"), "allowed")

    def test_agent_direct_writes_and_proposals(self):
        t = self.task
        self.assertEqual(self.outcome("task.finish", "agent"), "proposal")           # not assigned to it
        self.cli("task.start", task_id=t, session=self.sess["AG"])
        for name in ("task.update", "task.block", "task.finish"):
            self.assertEqual(self.outcome(name, "agent"), "allowed", name)           # its own task
        other = self.cli("task.add", title="o", project="beta")["id"]
        self.assertEqual(self.outcome("task.start", "agent", task_id=other), "refused")   # not its project
        self.assertEqual(self.outcome("task.add", "agent", project="beta"), "refused")
        self.assertEqual(self.outcome("doc.append", "agent", name="alerts"), "allowed")
        self.assertEqual(self.outcome("doc.append", "agent", name="progress"), "proposal")
        self.assertEqual(self.outcome("doc.append", "agent", name="alerts", project="beta"), "refused")
        self.assertEqual(self.outcome("decision.add", "agent"), "proposal")
        self.assertEqual(self.outcome("setting.set", "agent"), "refused")
        # a subagent of the task-manager works in the task-manager's project
        sub = permissions.check(self.conn, "task.edit", {"task_id": t}, f"agent:{self.sess['A']}:sub1")
        self.assertEqual(sub.outcome, "proposal")

    def test_handoff_is_the_agents_and_task_managers_own_only(self):
        for who, sid, want in (("agent", self.sess["AG"], "allowed"), ("agent", self.sess["A"], "refused"),
                               ("tm_own", self.sess["A"], "allowed"), ("tm_own", self.sess["B"], "refused"),
                               ("editor", self.sess["AG"], "allowed"), ("viewer", self.sess["AG"], "refused")):
            self.assertEqual(self.outcome("handoff.write", who, session_id=sid, project="alpha"), want, (who, sid))

    def test_usage_models_are_the_review_sessions_direct_write(self):                  # D-291
        self.conn.execute("INSERT INTO driven_sessions(session_id, kind, started_at) "
                          "VALUES (?, 'review', '2026-11-01T00:00:00.000Z')", (self.sess["REV"],))
        self.conn.commit()
        for name in ("user_model.set", "cost_model.set"):
            self.assertEqual(permissions.check(self.conn, name, {}, f"agent:{self.sess['REV']}").outcome, "allowed")
            self.assertEqual(self.outcome(name, "agent"), "refused")

    def put_nightly_task(self, name, status="pending", due=None, report="review:2026-11-01", actor="runner:usage_review",
                         prompts=("usage_review", "stage_eta_review"), night_start=True, run=True, run_agent="sub1",
                         by="runner:usage_review", night_ago=1):
        """A nightly task row (due since long), the night start that took it along and the worker's open run."""
        due = due or "2026-11-01T00:00:00+00:00"
        task = {"name": name, "status": status, "due_from": due, "report": report, "prompts": prompts, "by": by}
        store.state_set(self.conn, "nightly_tasks", json.dumps(["tasks", name]), json.dumps(task), actor, "test")
        if night_start:
            h = {"at": (datetime.now(timezone.utc) - timedelta(hours=night_ago)).isoformat(), "result": "continued-in-place",
                 "nightly_tasks": [name]}
            store.state_set(self.conn, "keepalive", json.dumps(["handled", f"ws-{name}"]), json.dumps(h), "test", "test")
        if run:
            store.start_agent_run(self.conn, self.OWN, self.sess["OWN"], run_agent, "subagent")
        self.conn.commit()

    def worker(self, agent="sub1"):
        return f"agent:{self.sess['OWN']}:{agent}"

    def models(self, who):
        return [permissions.check(self.conn, n, {}, who).outcome for n in ("user_model.set", "cost_model.set")]

    def doc_set(self, who, name="review:2026-11-01", project="afclaude"):
        return permissions.check(self.conn, "doc.set", {"project": project, "name": name}, who).outcome

    def test_usage_review_constants_are_the_runners_ones(self):
        import keepalive
        import usage_review
        self.assertEqual(permissions.USAGE_REVIEW_PROMPT, usage_review.MONTHLY_PROMPTS[0])
        self.assertEqual(permissions.NIGHT_RUN_RESULTS, tuple(keepalive.RUN_RESULTS))
        self.assertTrue(permissions.REVIEW_REPORT_RE.match(usage_review.report_doc(datetime.now(timezone.utc))))

    def test_monthly_review_worker_writes_the_review_directly(self):                 # D-291 under D-254
        worker = self.worker()                                       # a subagent of AFClaude's task-manager
        self.assertEqual(self.models(worker), ["refused", "refused"])                # nothing due
        self.assertEqual(self.doc_set(worker), "proposal")
        self.put_nightly_task("monthly-usage-review-1")
        self.assertEqual(self.models(worker), ["allowed", "allowed"])
        # not for the task-manager itself, a worker of another project's task-manager, or a bare agent
        self.assertEqual(self.models(self.actor["tm_afclaude"]), ["refused", "refused"])
        self.assertEqual(self.models(f"agent:{self.sess['A']}:sub1"), ["refused", "refused"])
        self.assertEqual(self.models(self.actor["agent"]), ["refused", "refused"])
        self.assertEqual(self.doc_set(worker), "allowed")
        # only the task's own report doc; any other doc stays a proposal
        for other in ("goals", "review:2026-12-01"):
            self.assertEqual(self.doc_set(worker, other), "proposal")
        self.assertEqual(self.doc_set(worker, project="alpha"), "refused")           # not alpha
        self.assertEqual(permissions.check(self.conn, "doc.set", {"project": "alpha", "name": "review:2026-11-01"},
                                           self.actor["agent"]).outcome, "proposal")
        self.assertEqual(permissions.check(self.conn, "task.edit", {"task_id": self.task}, worker).outcome,
                         "refused")                                # nothing else widened

    def test_monthly_review_worker_needs_a_pending_due_usage_review_task(self):
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        self.put_nightly_task("done-one", status="done")
        self.put_nightly_task("cancelled-one", status="cancelled")
        self.put_nightly_task("later-one", due=future)
        self.put_nightly_task("eta-review", prompts=("stage_eta_review_once",), report="review:2026-11-02")
        self.assertEqual(self.models(self.worker()), ["refused", "refused"])
        self.assertEqual(self.doc_set(self.worker(), "review:2026-11-02"), "proposal")

    def test_a_worker_cannot_open_the_window_itself(self):                           # H1
        # `nightly_tasks.py add` by the CLI an agent can run: the row's actor is cli, and the report is goals
        self.put_nightly_task("self-made", actor="cli", report="goals")
        self.assertEqual(self.models(self.worker()), ["refused", "refused"])
        self.assertEqual(self.doc_set(self.worker(), "goals"), "proposal")
        # the same with a review-named report, written by cli or by an agent actor
        for actor in ("cli", f"agent:{self.sess['OWN']}:sub1"):
            self.put_nightly_task("self-made-2", actor=actor)
            self.assertEqual(self.models(self.worker()), ["refused", "refused"], actor)
            self.assertEqual(self.doc_set(self.worker()), "proposal", actor)
        # a runner-made task with a report that is not a date-named review doc
        self.put_nightly_task("odd-report", report="review:anything")
        self.assertEqual(self.models(self.worker()), ["refused", "refused"])

    def test_the_window_is_one_night_run(self):                                      # M1, M2
        self.put_nightly_task("no-start", night_start=False, run=False)
        self.assertEqual(self.models(self.worker()), ["refused", "refused"])         # no night start took it along
        self.put_nightly_task("miss", run=False)
        self.assertEqual(self.models(self.worker()), ["refused", "refused"])         # no open run of the caller
        store.start_agent_run(self.conn, self.OWN, self.sess["OWN"], "other", "subagent")
        self.conn.commit()
        self.assertEqual(self.models(self.worker()), ["refused", "refused"])         # another worker's run
        self.assertEqual(self.models(self.worker("other")), ["allowed", "allowed"])
        self.assertEqual(self.doc_set(self.worker("other")), "allowed")
        run = store.open_run(self.conn, self.sess["OWN"], "other")
        store.end_agent_run(self.conn, run, "ended", {}, store.now_iso())
        self.conn.commit()
        self.assertEqual(self.models(self.worker("other")), ["refused", "refused"])  # the run is over
        # a run that began before the night start is a daytime worker's
        store.start_agent_run(self.conn, self.OWN, self.sess["OWN"], "early", "subagent")
        self.conn.execute("UPDATE agent_runs SET started_at='2026-11-01T00:00:00.000Z' WHERE agent_id='early'")
        self.conn.commit()
        self.assertEqual(self.models(self.worker("early")), ["refused", "refused"])
        self.assertEqual(self.doc_set(self.worker("early")), "proposal")

    def test_a_cli_task_stays_the_clis_after_a_runner_resave(self):                  # M-A
        # add by the CLI (by=cli), then track() re-saves the row as the runner after a miss
        self.put_nightly_task("forged", actor="runner:nightly_tasks", by="cli", report="review:2026-11-05")
        self.assertEqual(self.models(self.worker()), ["refused", "refused"])
        self.assertEqual(self.doc_set(self.worker(), "review:2026-11-05"), "proposal")

    def test_the_window_ends_with_the_night_run(self):                               # M-B
        span_h = permissions.NIGHT_RUN_SPAN.total_seconds() / 3600
        self.put_nightly_task("over", night_ago=span_h + 1)                          # a daytime worker, long after
        self.assertEqual(self.models(self.worker()), ["refused", "refused"])
        self.assertEqual(self.doc_set(self.worker()), "proposal")
        self.put_nightly_task("over", night_ago=span_h - 1)                          # inside the run
        self.assertEqual(self.models(self.worker()), ["allowed", "allowed"])

    def test_the_run_span_is_the_runners_one(self):
        import nightly_tasks
        self.assertEqual(permissions.NIGHT_RUN_SPAN, nightly_tasks.RUN_SPAN)

    def test_models_close_once_the_report_is_written(self):                          # M3
        self.put_nightly_task("monthly-usage-review-1")
        self.assertEqual(self.models(self.worker()), ["allowed", "allowed"])
        self.cli("doc.set", project=self.OWN, name="review:2026-11-01", text="the report")
        self.assertEqual(self.models(self.worker()), ["refused", "refused"])
        self.assertEqual(self.doc_set(self.worker()), "allowed")                     # saving the report again is fine

    def test_report_is_bound_to_afclaudes_project(self):                             # L1
        self.cli("project.edit", project=self.A, manager_session=self.sess["OWN"])    # it manages alpha too
        self.put_nightly_task("monthly-usage-review-1")
        self.assertEqual(self.doc_set(self.worker(), project="alpha"), "proposal")
        self.assertEqual(self.doc_set(self.worker()), "allowed")

    def test_malformed_tasks_grant_nothing_and_raise_nothing(self):                  # L2, L3
        self.put_nightly_task("str-prompts", prompts="usage_review")
        self.put_nightly_task("bad-due", due="not a time")
        self.put_nightly_task("naive-due", due="2026-11-01T00:00:00")                # L-a: no time zone
        store.state_set(self.conn, "nightly_tasks", json.dumps(["tasks", "junk"]), "{bad json", "runner:x", "test")
        store.state_set(self.conn, "nightly_tasks", json.dumps(["tasks", "list"]), "[1]", "runner:x", "test")
        self.conn.commit()
        self.assertEqual(self.models(self.worker()), ["refused", "refused"])
        self.assertEqual(self.doc_set(self.worker()), "proposal")
        self.put_nightly_task("good")                                                # a good one still works
        self.assertEqual(self.models(self.worker()), ["allowed", "allowed"])

    def test_login_flow_and_group_sync(self):
        own = self.users["editor"]
        self.assertEqual(self.outcome("grant.sync_groups", "editor", user_id=own), "allowed")
        self.assertEqual(self.outcome("grant.sync_groups", "editor", user_id=self.users["owner"]), "refused")
        self.assertEqual(self.outcome("grant.sync_groups", "host", user_id=own), "allowed")
        self.assertEqual(self.outcome("grant.sync_groups", "machine_granted", user_id=own), "refused")
        self.assertEqual(self.outcome("grant.sync_groups", "agent", user_id=own), "refused")
        self.assertEqual(permissions.check(self.conn, "setup.claim_code", {}, "setup").outcome, "allowed")
        self.assertEqual(permissions.check(self.conn, "setup.mint_code", {}, "setup").outcome, "refused")
        self.assertEqual(self.outcome("setup.claim_code", "editor"), "refused")

    def test_an_unfound_target_is_left_to_the_action(self):
        v = self.check("task.edit", "viewer", task_id=99999)
        self.assertEqual(v.outcome, "allowed")
        self.assertIn("target not found", v.reason)

    def test_afclaude_project_is_the_one_at_this_repository(self):
        self.assertEqual(permissions.afclaude_project_id(self.conn), self.OWN)

    def test_afclaude_project_in_the_container_is_the_host_checkout(self):
        """K1: the code runs from /app, projects.path holds the host path (AFCLAUDE_HOST_REPO)."""
        host_repo = os.path.join(self.tmp.name, "host-checkout", "AFClaude")
        pid = self.project("afclaude-host", host_repo)
        with mock.patch.dict(os.environ, {"AFCLAUDE_IN_CONTAINER": "1", "AFCLAUDE_HOST_REPO": host_repo}):
            self.assertEqual(permissions.afclaude_project_id(self.conn), pid)
        with mock.patch.dict(os.environ, {"AFCLAUDE_IN_CONTAINER": "1", "AFCLAUDE_HOST_REPO": host_repo + "-other"}):
            self.assertIsNone(permissions.afclaude_project_id(self.conn))


# The actions the pre-matrix rule kept from every autonomous caller (actions.py `owner_only`, removed in phase 5a
# A8): an agent may still do none of them (prompt variables: propose only), and a task-manager exactly these.
FORMER_OWNER_ONLY = (
    "project.delete project.manager_launch session.decide session.clear rule.add rule.remove setting.set "
    "setting.reset setting.import automation.set automation.set_project install.stamp install.legacy_root "
    "install.claude_config install.setup_step install.working_root install.setup_setting install.path_map "
    "install.validation writers.set models.forget install.restored install.moved install.unfenced window.set "
    "prompt.set prompt.reset prompt_var.set prompt_var.reset prompt_var.migrate request.add sprint.start "
    "sprint.update sprint.end start_insert.set inbox.post inbox.retry inbox.dismiss notice.dismiss "
    "question.answer question.decide grant.set grant.remove grant.sync_groups user.rename user.revoke "
    "machine.rename machine.revoke machine.code "
).split()
TASK_MANAGER_MAY = {
    "tm_own": {"automation.set_project", "prompt_var.set", "prompt_var.reset", "notice.dismiss"},  # D-335, D-197, D-564
    "tm_other": set(),
    "tm_afclaude": set(("automation.set install.stamp install.legacy_root install.claude_config install.restored "  # D-283
                        "install.moved models.forget prompt_var.migrate setting.import start_insert.set "
                        "writers.set").split()),
}


class Always(Base):
    """Phase 5a A8: the matrix always applies (no roles_enforce setting, no shadow mode, no older second rule)."""

    def test_perform_does_exactly_what_the_matrix_says_for_every_action_and_principal(self):
        ran = []

        def stub(c, ctx, **kw):
            ran.append(1)
            return actions.Result(None, None, None, None, changed=False)

        for spec in actions.ACTIONS.values():
            patch = mock.patch.object(spec, "fn", stub)
            patch.start()
            self.addCleanup(patch.stop)
        bad = []
        with mock.patch.object(actions, "_refusal_after"):          # the audit row and alert: tested elsewhere
            for name, spec in sorted(actions.ACTIONS.items()):
                allowed = spec.params | (set(spec.extra_names) if spec.extra else set())
                params = {k: v for k, v in self.params.get(name, {}).items() if k in allowed}
                params = {**{k: "x" for k in spec.required if k not in params}, **params}
                for who in ORDER:
                    want = permissions.check(self.conn, name, params, self.actor[who]).outcome
                    before = len(ran)
                    try:
                        actions.perform(self.conn, name, params, actor=self.actor[who], via="mcp",
                                        autonomous=who.startswith("tm_") or who == "agent")
                        got = "allowed" if len(ran) > before else "nothing ran"
                    except actions.Proposed:
                        got = "proposal"
                    except actions.RoleRefusal:
                        got = "refused"
                    if got != want or (got != "allowed" and len(ran) > before):
                        bad.append(f"{name} by {who}: {got} (matrix: {want})")
        self.assertEqual(bad, [], "\n".join(bad))

    def test_no_autonomous_caller_gained_anything_from_the_old_owner_only_rule_going(self):
        self.assertLessEqual(set(FORMER_OWNER_ONLY), set(actions.ACTIONS))
        for name in FORMER_OWNER_ONLY:
            over = [{}] + ([{"paused": True}] if name.startswith("automation.") else [])
            for params in over:                                         # a pause clear, then a pause
                got = self.outcome(name, "agent", **params)
                self.assertEqual(got, "proposal" if name in ("prompt_var.set", "prompt_var.reset") else "refused",
                                 name)
            for who, may in TASK_MANAGER_MAY.items():
                self.assertEqual(self.outcome(name, who), "allowed" if name in may else "refused", f"{name} {who}")
        for name in ("automation.set", "automation.set_project"):       # a task-manager never pauses past D-335
            self.assertEqual(self.outcome(name, "tm_other", paused=True), "refused", name)
        self.assertEqual(self.outcome("automation.set", "tm_afclaude", paused=True), "refused")

    def test_a_stored_roles_enforce_row_and_shadow_table_change_nothing(self):
        """An existing DB, backup or bundle from before A8 carries the setting's row and the roles_shadow table."""
        self.conn.execute("CREATE TABLE IF NOT EXISTS roles_shadow (id INTEGER PRIMARY KEY, actor TEXT)")
        self.conn.execute("INSERT INTO roles_shadow(actor) VALUES ('old')")
        for value in ("shadow", "on", "maybe"):
            with self.subTest(value):
                store.put_setting(self.conn, "roles_enforce", value, "cli")
                self.conn.commit()
                conn = store.connect(self.db)
                self.addCleanup(conn.close)
                self.assertNotIn("roles_enforce", actions.settings(conn))
                self.assertRaises(ValueError, actions.get_setting, conn, "roles_enforce")
                self.cli("setting.set", key="session_hours", value=4.0)
                self.cli("setting.reset", key="session_hours")
                with mock.patch.object(failstop, "fail"), self.assertRaises(actions.RoleRefusal):
                    actions.perform(conn, "setting.set", {"key": "session_hours", "value": 3.0},
                                    actor=self.actor["machine_ungranted"], via="mcp")
        self.assertEqual(self.conn.execute("SELECT actor FROM roles_shadow").fetchone()[0], "old")

    def test_roles_mode_still_answers_on(self):
        for argv, want in ((["roles", "mode"], "roles_enforce: on"),
                           (["roles", "mode", "--json"], '"roles_enforce": "on"')):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                tasks.main(["--db", self.db, *argv])
            self.assertIn(want, out.getvalue())


class Around(Base):
    """Ways around the matrix (5a A8 review): a target it can't find, a crashing check, a replayed key."""

    # required fields with a value their action takes, so that only the target can stop the write
    FILL = {"title": "pwned", "text": "pwned text", "answer": "yes", "question": "why?", "note": "n", "reason": "r",
            "body": "b", "content": "c", "words": "one two three", "name": "progress", "topics": ["x"], "add": ["x"],
            "keywords": ["x"], "priority": "low", "position": 1, "decision": "reject", "action": "dismiss",
            "author": "task-manager", "session": "aaaaaaaa-0000-4000-8000-0000000000ff", "status": "done",
            "direction": "up", "to": 1, "result": "r", "value": "v", "option": 0, "choice": 0}
    TARGETS = ("task_id", "decision", "notice_id", "notice", "message_id", "proposal_id", "project", "target")

    def content(self):
        """Every table but what a refusal itself writes (its audit row and alert)."""
        skip = {"audit_log", "app_log", "docs", "doc_versions", "idempotency_keys", "alerts", "sqlite_sequence", "meta"}
        names = [r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {n: [tuple(r) for r in self.conn.execute(f'SELECT * FROM "{n}"')] for n in names if n not in skip}

    def test_a_target_the_matrix_cannot_find_never_lets_a_write_through(self):
        """check() lets `target not found` pass because the action refuses it: it must, for every form SQLite or
        int() would still match to the real row ('5', 5.0, ' 5', '#5')."""
        ran, tried = [], 0
        base = self.content()
        for name, spec in sorted(actions.ACTIONS.items()):
            perm = permissions.MATRIX[name]
            if perm.credential or perm.scope == "global":
                continue
            allowed = spec.params | (set(spec.extra_names) if spec.extra else set())
            good = {**{k: self.FILL.get(k, "x") for k in spec.required}, **self.params.get(name, {})}
            for key in [k for k in self.TARGETS if k in good and k in allowed]:
                v = good[key]
                pid = {"alpha": self.A}.get(v, v)
                odd = [str(pid), f" {pid}", f"#{pid}", f"{pid}.0", [pid], {"id": pid}, True, b"5", 2**70, "%", "alpha ",
                       " alpha", "ALPHA"]
                if isinstance(pid, int):
                    odd += [float(pid), -pid]
                for bad in odd:
                    for who in ("none", "machine_ungranted", "viewer", "tm_other", "agent"):
                        params = {k: x for k, x in {**good, key: bad}.items() if k in allowed}
                        if self.verdict(name, params, who) == "proposal":
                            continue
                        tried += 1
                        with mock.patch.object(actions, "_refusal_after"), contextlib.suppress(
                                ValueError, TypeError, OverflowError, sqlite3.InterfaceError, sqlite3.ProgrammingError,
                                store.NotFound, actions.Forbidden, actions.Conflict, store.DBError):
                            actions.perform(self.conn, name, params, actor=self.actor[who], via="mcp")
                            ran.append(f"{name} {key}={bad!r} by {who}")
        self.assertGreater(tried, 500)
        self.assertEqual(ran, [], "\n".join(ran))
        self.assertEqual(self.content(), base)

    def verdict(self, name, params, who):
        try:
            return permissions.check(self.conn, name, params, self.actor[who]).outcome
        except Exception:                                            # noqa: BLE001 - perform makes it a refusal
            return "crash"

    def test_a_reference_is_read_as_the_action_reads_it(self):
        """The text "1" names a project, never project 1: it must not create one (or write to one called so)."""
        n = self.conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        for name, f in (("task.add", {"title": "x"}), ("task.ask", {"question": "x?"}), ("task.edit", {"task_id": self.task})):
            for who in ("manager", "editor", "machine_granted", "tm_own", "agent"):
                with self.subTest(name, who=who):
                    self.assertEqual(self.outcome(name, who, project=str(self.A), **f), "refused")
        # out of its project (None and "" are the same: a task of no project is global, §0)
        for who in ("manager", "editor", "tm_own", "agent"):
            for none in (None, "", " "):
                self.assertEqual(self.outcome("task.edit", who, project=none, title="x"), "refused", (who, none))
        self.assertEqual(self.outcome("task.edit", "owner", project=None), "allowed")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0], n)

    def test_another_projects_session_is_not_reached_through_a_project_of_ones_own(self):
        """A follow-up, a hand-off and a task-manager session are held to the project whose session they reach."""
        theirs = self.cli("inbox.post", text="hi", project="beta")["id"]
        for who in ("manager", "editor", "machine_granted"):
            self.assertEqual(permissions.check(self.conn, "inbox.post", {"text": "x", "parent": theirs},
                                               self.actor[who]).outcome, "refused", who)
            self.assertEqual(permissions.check(self.conn, "inbox.post", {"text": "x", "parent": self.msg},
                                               self.actor[who]).outcome, "allowed", who)
            for sid in (self.sess["B"], f" {self.sess['B']} "):
                self.assertEqual(self.outcome("handoff.write", who, project="alpha", session_id=sid, body={}), "refused", who)
            self.assertEqual(self.outcome("handoff.write", who, project="alpha", session_id=self.sess["A"], body={}),
                             "allowed", who)
        for who in ("manager", "tm_own"):
            self.assertEqual(self.outcome("project.edit", who, manager_session=self.sess["B"]), "refused", who)
            self.assertEqual(self.outcome("project.edit", who, manager_session=self.sess["AG"]), "allowed", who)
            self.assertEqual(self.outcome("project.edit", who, manager_session=""), "allowed", who)
        self.cli("project.edit", project="alpha", manager_session=self.sess["B"])    # the owner may share a session
        self.assertEqual(self.outcome("inbox.post", "editor", project=None, session_id=self.sess["B"]), "refused")
        self.assertEqual(permissions.check(self.conn, "inbox.dismiss", {"message_id": theirs},
                                           self.actor["editor"]).outcome, "refused")

    def test_a_crashing_check_refuses_and_is_alerted(self):
        for who in ("owner", "tm_own", "agent", "runner"):
            actions._roles_logged.clear()
            with self.subTest(who), mock.patch.object(permissions, "check", side_effect=RuntimeError("boom")), \
                    mock.patch.object(actions, "_refusal_after") as after, \
                    self.assertRaises(actions.RoleRefusal) as e:
                actions.perform(self.conn, "task.edit", {"task_id": self.task, "title": "no"}, actor=self.actor[who],
                                via="mcp")
            self.assertIn("the permission check itself failed (RuntimeError: boom)", str(e.exception))
            after.assert_called_once()
        self.assertEqual(store.get_task(self.conn, self.task)["title"], "t")
        self.assertEqual(store.list_proposals(self.conn, open_only=True), store.list_proposals(self.conn)[:1])

    def test_an_idempotency_key_never_hands_its_answer_to_another_actor(self):
        req = {"title": "keyed", "project": "alpha"}
        got = actions.perform(self.conn, "task.add", req, actor=self.actor["editor"], via="mcp", key="k" * 12)
        again = actions.perform(self.conn, "task.add", req, actor=self.actor["editor"], via="mcp", key="k" * 12)
        self.assertEqual(got["id"], again["id"])
        for who in ("host", "none", "machine_ungranted", "tm_own", "agent"):
            with self.subTest(who), self.assertRaises(actions.Conflict):
                actions.perform(self.conn, "task.add", req, actor=self.actor[who], via="mcp", key="k" * 12)


class TidyRoles(Base):
    def test_a_suggestion_for_all_projects_stays_the_owners(self):
        """D-708, D-735: an editor decides in their project, never what holds for all."""
        n = store.add_decision_proposal(self.conn, store.open_compaction(self.conn, "cli"), {
            "kind": "remove", "entries": {}, "before": {"D-900": {"project_id": None}}, "after": {},
            "reason": "r"}, "cli")
        self.conn.commit()
        for name in ("approve", "reject", "undo"):
            got = {who: self.outcome(f"decision.compact_{name}", who, proposal=n)
                   for who in ("owner", "manager", "editor", "viewer")}
            self.assertEqual(got, {"owner": "allowed", "manager": "refused", "editor": "refused", "viewer": "refused"})


class Reads(Base):
    def rows(self):
        return store.list_tasks(self.conn, status=None)

    def filtered(self, who, rows=None):
        return actions.read_filter(self.conn, self.actor[who], None, "tasks",
                                   self.rows() if rows is None else rows, lambda t: t["project_id"])

    def test_a_listing_is_narrowed_to_what_the_caller_may_see(self):
        self.cli("task.add", title="b-task", project="beta")
        self.cli("task.add", title="loose")
        ids = lambda who: {t["title"] for t in self.filtered(who)}  # noqa: E731
        self.assertEqual(ids("editor"), {"t"})
        self.assertEqual(ids("machine_ungranted"), set())
        self.assertEqual(ids("tm_other"), {"b-task"})
        self.assertEqual(ids("agent"), {"t"})
        self.assertEqual(ids("owner"), {"t", "b-task", "loose"})
        self.assertEqual(ids("host"), {"t", "b-task", "loose"})
        self.assertEqual(ids("runner"), {"t", "b-task", "loose"})

    def test_install_wide_decisions_stay_public(self):
        d = self.cli("decision.add", project="none", title="wide", topics=["x"], author="task-manager")["id"]
        rows = store.find_decision_entries(self.conn, ["x"], None)
        got = actions.read_filter(self.conn, self.actor["machine_ungranted"], None, "decisions", rows,
                                  lambda x: x.get("project_id"), public_global=True)
        self.assertEqual([x["id"] for x in got], [d])

    def test_a_failing_filter_is_an_error_and_an_alert_not_an_unfiltered_listing(self):
        rows = self.rows()
        actions._roles_logged.clear()
        with mock.patch.object(permissions, "visible_projects", side_effect=RuntimeError("boom")), \
                mock.patch.object(failstop, "fail") as fail:
            with self.assertRaises(actions.RolesFailure) as e:
                self.filtered("editor", rows)
            with self.assertRaises(actions.RolesFailure):
                self.filtered("editor", rows)
        self.assertIn("boom", str(e.exception))
        self.assertIn("not returned", str(e.exception))
        self.assertEqual(fail.call_count, 1)                               # once an hour per cause
        with mock.patch.object(permissions, "visible_projects", side_effect=sqlite3.OperationalError("locked")), \
                mock.patch.object(failstop, "fail") as fail:
            with self.assertRaises(sqlite3.OperationalError):             # the DB error path, not a roles failure
                self.filtered("editor", rows)
        fail.assert_not_called()

    def test_a_bad_project_of_raises_and_alerts(self):
        rows = self.rows()
        actions._roles_logged.clear()
        with mock.patch.object(failstop, "fail") as fail, self.assertRaises(actions.RolesFailure):
            actions.read_filter(self.conn, self.actor["editor"], None, "tasks", rows, lambda t: t["nope"])
        self.assertEqual(fail.call_args.args[:2], ("roles", "the read filter failed"))

    def test_a_revoked_user_sees_nothing(self):
        self.cli("user.revoke", user_id=self.users["editor"])
        self.assertEqual(permissions.visible_projects(self.conn, self.actor["editor"]), frozenset())


if __name__ == "__main__":
    unittest.main()
