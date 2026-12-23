#!/usr/bin/env python3
"""Offline tests for export_quickview.py's phase strip (build_stages / stages)."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import export_quickview as qv  # noqa: E402
import store  # noqa: E402


def T(seq, title, status="pending"):
    return {"id": seq, "stage_seq": seq, "title": title, "status": status, "priority": "high"}


class BuildStages(unittest.TestCase):
    def test_grouping_status_and_current(self):
        out = qv.build_stages([
            T(1, "Dispatcher", "done"),
            T(2, "Dashboard 1: config", "done"),
            T(3, "Dashboard 2: runners", "done"),
            T(4, "Dashboard 3: prompts", "in_progress"),
            T(5, "Dashboard 8b: deploy"),
            T(6, "Dashboard 8a: review", "done"),
            T(7, "Dashboard 8: deploy", "cancelled"),     # superseded: dropped
            T(8, "Dashboard 9: retire", "cancelled"),     # only cancelled: phase disappears
            T(9, "Dashboard 10: later", "blocked"),
            T(10, "Dashboard", "cancelled"),              # no number: an "other" stage
        ])
        ph = {p["n"]: p for p in out["phases"]}
        self.assertEqual(list(ph), [1, 2, 3, 8, 10])       # numeric order, 9 gone
        self.assertEqual(ph[1]["status"], "done")
        self.assertEqual(ph[3]["status"], "in_progress")
        self.assertEqual(ph[8]["status"], "in_progress")   # partly done
        self.assertEqual((ph[8]["done"], ph[8]["total"]), (1, 2))
        self.assertEqual([s["key"] for s in ph[8]["steps"]], ["8a", "8b"])
        self.assertEqual(ph[8]["steps"][0]["title"], "review")
        self.assertEqual(ph[10]["status"], "blocked")
        self.assertEqual([p["n"] for p in out["phases"] if p["current"]], [3])
        self.assertEqual([o["title"] for o in out["others"]], ["Dispatcher", "Dashboard"])

    def test_all_done_has_no_current(self):
        out = qv.build_stages([T(1, "Dashboard 1: a", "done")])
        self.assertFalse(any(p["current"] for p in out["phases"]))

    def test_stages_from_db_and_unknown_project(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "t.db")
            old_path, old_proj = store.DB_PATH, qv.STAGES_PROJECT
            try:
                store.DB_PATH = db
                conn = store.connect(db, create=True)
                store.add_project(conn, "P")
                store.add_task(conn, "Dashboard 1: a", project="P")
                store.add_task(conn, "Other", project="P")
                conn.close()
                qv.STAGES_PROJECT = "P"
                out = qv.stages()
                self.assertIsNone(out["error"])
                self.assertEqual([p["n"] for p in out["phases"]], [1])
                self.assertEqual(out["project"], "P")
                qv.STAGES_PROJECT = "nope"
                self.assertTrue(qv.stages()["error"])      # reported, not raised
            finally:
                store.DB_PATH, qv.STAGES_PROJECT = old_path, old_proj


class NeedsInput(unittest.TestCase):
    """Phase 4b Q3/Q5: the quickview no longer reads OPEN_QUESTIONS.md: the questions are the DB's (the page
    lists them live from the inbox API, so a blocked question is not a blocked task); needs_input() carries
    the blocked tasks and the error only."""

    def setUp(self):
        # needs_input() counts the DB's blocked tasks and runs stalled.scan over the transcripts: a DB of its
        # own (no blocked task another test module left in the shared one) and an empty projects dir (not the
        # real ~/.claude/projects)
        testenv.fresh_db(self)
        projects = tempfile.TemporaryDirectory()
        self.addCleanup(projects.cleanup)
        patcher = mock.patch.object(qv.ka, "PROJECTS_DIR", projects.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        patcher = mock.patch.object(qv, "HERE", self.dir.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(qv.host, "repo_dir", lambda: self.dir.name)   # the project of "this checkout"
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_question_file_is_not_read(self):
        with open(os.path.join(self.dir.name, "OPEN_QUESTIONS.md"), "w") as fh:
            fh.write("- A question in the old file?\n")
        out = qv.needs_input()
        self.assertEqual(out, {"blocked_tasks": [], "error": None, "count": 0})
        json.dumps(out)   # what status.json carries

    def test_a_db_error_shows_the_error(self):
        with mock.patch.object(qv.store, "connect", side_effect=RuntimeError("db is gone")):
            out = qv.needs_input()
        self.assertEqual((out["blocked_tasks"], out["error"], out["count"]), ([], "db is gone", 0))

    def test_the_retired_files_are_not_published(self):
        for name in ("OPEN_QUESTIONS.md", "DECISIONS.md"):
            with open(os.path.join(self.dir.name, name), "w") as fh:
                fh.write("# retired\n")
        with open(os.path.join(self.dir.name, "NOTES.md"), "w") as fh:
            fh.write("# notes\n")
        names = [n for n, _src, _title in qv.all_docs()]
        self.assertIn("NOTES.md", names)
        self.assertNotIn("OPEN_QUESTIONS.md", names)
        self.assertNotIn("DECISIONS.md", names)

    def test_page_no_longer_renders_file_questions(self):
        with open(PAGE_FILE, encoding="utf-8") as fh:
            page = fh.read()
        self.assertNotIn("open_questions", page)

    def test_blocked_tasks_stay_but_a_question_is_not_one(self):
        conn = store.connect()
        try:
            t = store.add_task(conn, "A blocked task", None, None, "medium", "task", None)
            store.block_task(conn, t["id"], "which way?")
            store.ask_question(conn, "A question for the owner?", None, None, "Asked", ["yes", "no"])
            conn.commit()
        finally:
            conn.close()
        out = qv.needs_input()
        self.assertEqual([(b["title"], b["question"]) for b in out["blocked_tasks"]],
                         [("A blocked task", "which way?")])

    def test_page_renders_one_bubble_per_reply(self):
        """D-387: the thread card draws each reply of a message as its own bubble."""
        with open(PAGE_FILE, encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn('(m.replies || []).map(function (r) { return \'<div class="m-ai">\' + md(r.text)', page)
        self.assertNotIn("md(m.answer)", page)

    def test_page_has_the_question_controls_on_the_new_endpoints(self):
        with open(PAGE_FILE, encoding="utf-8") as fh:
            page = fh.read()
        for part in ('BASE + "api/questions"', 'data-qact="answer"', 'data-qact="option"', "Decisions waiting for you",
                     "box.questions", 'version: q.decision.version', 'path = "decide"', 'path = "answer"'):
            self.assertIn(part, page)


class DocsFromTheDb(unittest.TestCase):
    """PROGRESS/GOALS/ALERTS/EXCEPTIONS come from the project docs in the DB (design §7.7: the
    runners' notes and the alerts are only there); the file only when the DB has no such doc."""
    def test_db_text_wins_file_is_the_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            old_here = qv.HERE
            qv.HERE = d
            patcher = mock.patch.object(qv.host, "repo_dir", lambda: d)
            patcher.start()
            self.addCleanup(patcher.stop)
            try:
                testenv.notes_project(d)
                src = os.path.join(d, "PROGRESS.md")
                with open(src, "w") as fh:
                    fh.write("- from the file\n")
                text, at = qv.doc_source("PROGRESS.md", src)
                self.assertEqual(text, "- from the file\n")                 # no doc yet: the file
                conn = store.connect()
                try:
                    actions.perform(conn, "doc.append", {"project": "notes-" + os.path.basename(d), "name": "alerts",
                                                         "text": "- **x** alert\n"}, actor="runner:notify", via="runner")
                finally:
                    conn.close()
                text, at = qv.doc_source("ALERTS.md", os.path.join(d, "ALERTS.md"))
                self.assertEqual(text, "- **x** alert\n")                    # no file at all: the DB
                self.assertIsNotNone(at)
                self.assertEqual(qv.doc_source("README.md", os.path.join(d, "README.md")), (None, None))
            finally:
                qv.HERE = old_here


class GoalsFreshness(unittest.TestCase):
    """The page says when the goal list last changed (the DB doc's content, not the export's time) and can show a cut
    line in full."""
    def test_a_cut_line_keeps_the_full_text(self):
        long = "word " * 40
        short, cut = qv.parse_goals(f"1. [x] short one\n2. [~] {long}\n")
        self.assertNotIn("full", short)
        self.assertTrue(cut["text"].endswith("..."))
        self.assertEqual(cut["full"], long.strip())

    def test_changed_at_is_the_last_content_change(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(qv.host, "repo_dir", lambda: d):
            testenv.notes_project(d)
            self.assertIsNone(qv.goals_changed_at())
            conn = store.connect()
            try:
                def put(text, at):
                    with mock.patch.object(store, "now_iso", return_value=at):
                        actions.perform(conn, "doc.set", {"project": "notes-" + os.path.basename(d), "name": "goals",
                                                          "text": text}, actor="cli", via="cli")
                put("1. [~] a\n", "2026-03-01T10:00:00+00:00")
                put("1. [~] a\n", "2026-03-02T10:00:00+00:00")      # the same text again: not a change
                self.assertEqual(qv.goals_changed_at(), "2026-03-01T10:00:00+00:00")
                put("1. [x] a\n", "2026-03-03T10:00:00+00:00")
                self.assertEqual(qv.goals_changed_at(), "2026-03-03T10:00:00+00:00")
            finally:
                conn.close()

    def test_a_long_phase_step_name_warns(self):
        self.assertIsNone(store.stage_name_warning("Dashboard 6a: " + "x" * 25))
        self.assertIn("26 characters", store.stage_name_warning("Dashboard 6a: " + "x" * 26))
        self.assertIsNone(store.stage_name_warning("A task that is no phase step, however long its title"))

    def test_the_page_shows_both(self):
        with open(PAGE_FILE, encoding="utf-8") as fh:
            page = fh.read()
        for part in ('id="goals-at"', "goalsAge(s.goals_changed_at)", "g.full"):
            self.assertIn(part, page)


class NoProgressLogOnThePage(unittest.TestCase):
    """D-347: the task-manager's own log stays off the website: no progress_log in status.json, no
    log list on the page."""
    def test_export_and_page_have_no_progress_log(self):
        self.assertFalse(hasattr(qv, "progress_log"))
        with open(PAGE_FILE, encoding="utf-8") as fh:
            page = fh.read()
        for part in ('id="plog"', "renderProgressLog", "progress_log", "Latest log entries"):
            self.assertNotIn(part, page)


class FinishingStages(unittest.TestCase):
    """D-394 / D-395: a finishing stage shows its own state and what it waits for, counts as done in x/y."""

    @staticmethod
    def F(seq, title, waits="three nights"):
        return dict(T(seq, title, "finishing"), waits_for=waits)

    def test_phase_counts_and_status(self):
        out = qv.build_stages([
            T(1, "Dashboard 1: a", "done"),
            T(2, "Dashboard 2: b", "done"), self.F(3, "Dashboard 2b: c"),
            T(4, "Dashboard 3: d", "done"), self.F(5, "Dashboard 3b: e"), T(6, "Dashboard 3c: f", "in_progress"),
            self.F(7, "Dashboard 4: g"),
            T(8, "Dashboard 5: h"),
            self.F(9, "Dashboard 6: i"), T(10, "Dashboard 6b: j"),
        ])
        ph = {p["n"]: p for p in out["phases"]}
        self.assertEqual(ph[2]["status"], "finishing")                      # all done or finishing
        self.assertEqual((ph[2]["done"], ph[2]["total"]), (2, 2))           # D-395
        self.assertEqual(ph[3]["status"], "in_progress")
        self.assertEqual((ph[3]["done"], ph[3]["total"]), (2, 3))
        self.assertEqual(ph[4]["status"], "finishing")
        self.assertEqual(ph[6]["status"], "in_progress")                    # a finishing step and a pending one
        fin = next(s for s in ph[2]["steps"] if s["status"] == "finishing")
        self.assertEqual(fin["waits_for"], "three nights")
        self.assertNotIn("waits_for", ph[2]["steps"][0])
        self.assertEqual([p["n"] for p in out["phases"] if p["current"]], [3])   # first one still being built

    def test_current_skips_finishing_phases_and_none_when_all_done_or_finishing(self):
        out = qv.build_stages([T(1, "Dashboard 1: a", "done"), self.F(2, "Dashboard 2: b")])
        self.assertEqual([p["current"] for p in out["phases"]], [False, False])
        out = qv.build_stages([self.F(1, "Dashboard 1: a"), T(2, "Dashboard 2: b")])
        self.assertEqual([p["current"] for p in out["phases"]], [False, True])

    def test_other_stage_carries_waits_for_and_page_shows_it(self):
        out = qv.build_stages([self.F(1, "A plain stage", waits="your helper reinstall")])
        self.assertEqual((out["others"][0]["status"], out["others"][0]["waits_for"]),
                         ("finishing", "your helper reinstall"))
        with open(qv.PAGE, encoding="utf-8") as fh:
            page = fh.read()
        for needle in ("button.chip.finishing", '"finishing": "finishing"', "waits for: ",
                       'p.status === "done" || p.status === "finishing"'):
            self.assertIn(needle, page)


class PreviewMarker(unittest.TestCase):
    """D-211: status.json carries preview_from (the step key from which a non-blocking owner
    preview build is possible); the page outlines the chip of the phase containing that step."""

    def test_preview_from_key_matches_a_real_phase_step(self):
        out = qv.build_stages([
            T(1, "Dashboard 5e: migration", "done"),
            T(2, "Dashboard 6a: skeleton + local auth"),
            T(3, "Dashboard 6b: passkeys + oidc"),
            T(4, "Dashboard 6c: read views"),
            T(5, "Dashboard 7a: work writes"),
        ])
        ph = {p["n"]: p for p in out["phases"]}
        keys = [s["key"] for s in ph[6]["steps"]]
        self.assertIn(qv.PREVIEW_FROM, keys)   # the configured marker is an actual 6-step

    def test_env_override(self):
        old = os.environ.get("QUICKVIEW_PREVIEW_FROM")
        try:
            os.environ["QUICKVIEW_PREVIEW_FROM"] = "7a"
            import importlib
            reloaded = importlib.reload(qv)
            self.assertEqual(reloaded.PREVIEW_FROM, "7a")
        finally:
            if old is None:
                os.environ.pop("QUICKVIEW_PREVIEW_FROM", None)
            else:
                os.environ["QUICKVIEW_PREVIEW_FROM"] = old
            importlib.reload(qv)   # restore the module-level default for later tests

    def test_page_has_the_preview_outline_and_marker(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        self.assertIn("s.preview_from", page)
        self.assertIn("chip.preview", page)
        self.assertIn("owner preview possible from here (D-211)", page)
        self.assertIn("#ec4899", page)   # the pink outline color, distinct from the purple "cur" ring


class NoticeReplyPage(unittest.TestCase):
    """D-409: the notice card of the page has the reply field, shows its thread and waits in yellow."""

    def test_the_notice_card(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        card = page[page.index("function noticeItem(n)"):page.index("function threadBody(t)")]
        for part in ('draft("r" + n.id', 'data-reply-notice="', "t.rows.map(msgItem)", '(wait ? " wait" : "")',
                     "esc(n.title)", "md(n.text)"):
            self.assertIn(part, card)
        self.assertIn('api("", { text: text, notice: id })', page)      # the message box's endpoint, with its key
        self.assertIn('data-seen="\' + seen + \'"', card)              # Dismiss says how many replies it showed
        self.assertIn("api(path(id), seen === null ? {} : { seen: Number(seen) })", page)
        thread = page[page.index("function threadBody(t)"):page.index("function cardItem(t)")]
        self.assertIn('data-seen="\' + replyCount(t.rows) + \'"', thread)     # a thread card sends it too
        self.assertIn("if (r.kept) b.disabled = false;", page)                # not dismissed: the card stays
        self.assertIn(".item.ntc.wait { border-left-color: #f59e0b; }", page)
        self.assertIn('notice: "Notice"', page)


class RefusedCard(unittest.TestCase):
    """D-425: the refused permission requests on the page: by cause, collapsed, without the command itself."""

    def test_the_block_and_the_card(self):
        conn = store.connect(testenv.fresh_db(self))
        self.addCleanup(conn.close)
        self.assertEqual(qv.refused_block(), {"open": 0, "total": 0, "causes": []})
        project = store.add_project(conn, "Notes")["id"]
        for i, cause in enumerate(("read a file in /x", "read a file in /x", "search the web")):
            store.add_refusal(conn, {"uid": str(i), "at": f"2026-12-23T0{i}:00:00+00:00", "cause": cause, "tool": "Read",
                                     "wanted": "/x/private.png"}, project, "cli")
        solved = next(c for c in store.list_refusal_causes(conn) if c["cause"] == "search the web")
        store.set_refusal_cause(conn, solved["id"], "solved", "a rule allows it now", "cli")
        conn.commit()
        got = qv.refused_block()
        self.assertEqual((got["open"], got["total"]), (1, 2))
        self.assertEqual([(c["cause"], c["project"], c["count"], c["solved"], c["note"]) for c in got["causes"]],
                         [("read a file in /x", "Notes", 2, False, None), ("search the web", "Notes", 1, True, "a rule allows it now")])
        self.assertNotIn("private.png", json.dumps(got))
        with mock.patch.object(store, "list_refusal_causes", side_effect=RuntimeError("locked")):
            self.assertEqual(qv.refused_block(), {"error": "RuntimeError: locked"})
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        section = page[page.index('<section id="s-refused">'):page.index('<section id="s-past">')]
        self.assertIn("<details>", section)                                  # collapsed
        card = page[page.index("function renderRefused(s)"):page.index("function renderCron(s)")]
        for part in ("esc(c.cause)", "esc(c.note)", "esc(c.project)", "not solved yet"):
            self.assertIn(part, card)
        self.assertIn("renderRefused(s);", page)


class PreviewBlock(unittest.TestCase):
    """D-211/D-306: the preview build's publish state (tools/build_preview.py), read-only and
    never raising -- the function export_quickview.py's main() shows in status.json."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_out = qv.OUT
        self.addCleanup(lambda: setattr(qv, "OUT", self.old_out))
        qv.OUT = self.tmp.name
        self.addCleanup(testenv.set_setting, "preview_publish_enabled", None)

    def test_disabled_by_default_no_file_access(self):
        self.assertEqual(qv.preview_block(), {"enabled": False})

    def test_enabled_but_nothing_published_yet(self):
        testenv.set_setting("preview_publish_enabled", True)
        out = qv.preview_block()
        self.assertEqual(out["enabled"], True)
        self.assertFalse(out["available"])
        self.assertIn("reason", out)

    def test_enabled_and_published(self):
        testenv.set_setting("preview_publish_enabled", True)
        meta_dir = os.path.join(self.tmp.name, qv.PREVIEW_SUBDIR)
        os.makedirs(meta_dir)
        with open(os.path.join(meta_dir, "preview_meta.json"), "w") as fh:
            json.dump({"version": "abc123", "built_at_berlin": "Thu 29.10. 12:00 CET"}, fh)
        out = qv.preview_block()
        self.assertEqual(out, {"enabled": True, "available": True, "version": "abc123",
                              "built_at_berlin": "Thu 29.10. 12:00 CET",
                              "url_path": f"/private/{qv.PREVIEW_SUBDIR}/"})

    def test_corrupt_meta_is_shown_not_raised(self):
        testenv.set_setting("preview_publish_enabled", True)
        meta_dir = os.path.join(self.tmp.name, qv.PREVIEW_SUBDIR)
        os.makedirs(meta_dir)
        with open(os.path.join(meta_dir, "preview_meta.json"), "w") as fh:
            fh.write("not json")
        out = qv.preview_block()
        self.assertEqual(out["enabled"], True)
        self.assertFalse(out["available"])
        self.assertIn("error", out)


class AutomationPaused(unittest.TestCase):
    """D-234/D-235: the page shows a paused automation with its reason up front, and how to clear it."""
    def test_block(self):
        self.addCleanup(testenv.unpause)
        testenv.unpause()
        self.assertFalse(qv.automation_block()["paused"])
        conn = store.connect()
        try:
            actions.perform(conn, "automation.set", {"paused": True, "reason": "keepalive: start aborted"},
                            actor="runner:keepalive", via="runner")
        finally:
            conn.close()
        b = qv.automation_block()
        self.assertEqual((b["paused"], b["reason"], b["by"], b["resume"]),
                         (True, "keepalive: start aborted", "runner:keepalive", "python3 tasks.py automation resume"))
        self.assertTrue(b["since_berlin"])
        # D-345/D-347: the banner's words; a reason without a rule gets the generic sentence, never itself
        import owner_text
        self.assertEqual(b["owner"], [owner_text.GENERIC])

    def test_block_says_a_failstop_reason_in_plain_words(self):
        """D-345/D-347: a reason failstop.fail stored (two causes) is shown as one plain sentence per cause."""
        import owner_text
        self.addCleanup(testenv.unpause)
        testenv.unpause()
        reason = ("21.10. 23:45 keepalive: usage reading failed: /usage did not refresh the usage cache"
                  " | also: 22.10. 05:39 keepalive: compaction of f2897285 failed: no fresh hand-off")
        conn = store.connect()
        try:
            actions.perform(conn, "automation.set", {"paused": True, "reason": reason},
                            actor="runner:keepalive", via="runner")
        finally:
            conn.close()
        b = qv.automation_block()
        self.assertEqual(b["owner"], [owner_text.USAGE, owner_text.matched("compaction of f2897285 failed: x")])
        self.assertEqual(b["reason"], reason)          # the technical reason stays in the data for the task-manager

    def test_block_names_the_paused_project(self):
        """D-244: a project's pause (an inbox error) is shown by the project's name, with its reason
        and its own resume command; the install-wide part stays unpaused."""
        self.addCleanup(testenv.unpause)
        testenv.unpause()
        self.addCleanup(testenv.managed_project("PQ", "dddddddd-1111-4222-8333-444444444444"))
        conn = store.connect()
        try:
            actions.perform(conn, "automation.set_project", {"project": "PQ", "paused": True,
                                                             "reason": "inbox: triage failed"},
                            actor="runner:inbox", via="runner")
        finally:
            conn.close()
        b = qv.automation_block()
        self.assertEqual((b["paused"], b["install"]), (True, False))
        (p,) = b["projects"]
        self.assertEqual((p["name"], p["reason"], p["by"], p["resume"]),
                         ("PQ", "inbox: triage failed", "runner:inbox", "python3 tasks.py automation resume --project PQ"))
        self.assertTrue(p["since_berlin"])
        import owner_text
        self.assertEqual(p["owner"], [owner_text.GENERIC])
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        self.assertIn('id="paused-projects"', page)
        self.assertIn("Automation PAUSED for ", page)

    def test_budget_model_error_is_shown_never_paused(self):
        """Task-manager decision on D-234/D-235: the quickview is a display path; a budget-model
        failure there is shown on the page, it never pauses automation."""
        from unittest import mock
        import keepalive as ka
        import pacing
        self.addCleanup(testenv.unpause)
        testenv.unpause()
        testenv.setcfg(usage_model="pacing")
        self.addCleanup(testenv.clear_settings)
        now = datetime.now(qv.UTC)
        cache = {"fetched_at": now, "session": {"percent": 5.0, "resets_at": None},
                 "weekly": {"percent": 20.0, "resets_at": None}}
        alerts = []
        with mock.patch.object(ka, "read_usage_cache", return_value=cache), \
                mock.patch.object(pacing, "decide", side_effect=RuntimeError("broken model")), \
                mock.patch.object(ka, "alert", lambda s, b="": alerts.append(s)):
            out = qv.keepalive_and_usage(now)
        self.assertIn("budget model failed (RuntimeError: broken model)", out["budget_error"])
        self.assertEqual(alerts, [])
        self.assertFalse(qv.automation_block()["paused"])
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        self.assertIn('id="budget-error"', page)
        self.assertIn("budget_error", page)
        self.assertNotIn("Budget model error: \" + be", page)      # D-345: the raw model error is not shown

    def test_page_renders_the_banner_first(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        for part in ('id="paused"', "Automation is PAUSED", "s.automation", "renderPaused(s); renderUsage(s)",
                     'id="paused-reason"', "Open a chat with the task-manager"):
            self.assertIn(part, page)
        # D-345/D-347: the banner shows the plain words, not the stored reason, its setter or the resume command
        for gone in ('id="paused-cmd"', "a.reason ||", "p.reason ||", "x.by", "tasks.py automation resume"):
            self.assertNotIn(gone, page)
        self.assertLess(page.index('id="paused"'), page.index('id="s-input"'))


class BackupBanner(unittest.TestCase):
    """D-350: a failed DB backup is a big red banner at the very top of the page, from one DB state (backup_problems),
    not a pause."""

    def setUp(self):
        self.addCleanup(testenv.unpause)
        testenv.unpause()
        conn = store.connect()
        try:
            conn.execute("DELETE FROM backup_problems")
            conn.commit()
        finally:
            conn.close()

    def set_problem(self, **kw):
        import backup
        a = dict(source="backup", kind="scheduled", cause="disk", subject=backup.FAIL_SUBJECT, detail="ENOSPC raw detail")
        a.update(kw)
        backup.set_problem(a.pop("source"), a.pop("kind"), a.pop("cause"), a.pop("subject"), a.pop("detail"),
                           actor="runner:backup", via="runner")

    def test_no_banner_without_a_problem(self):
        b = qv.backup_block()
        self.assertEqual((b["failing"], b["problems"], b["error"]), (False, [], None))

    def test_the_block_has_plain_words_what_to_do_since_when_and_no_technical_detail(self):
        self.set_problem()
        b = qv.backup_block()
        self.assertTrue(b["failing"])
        (p,) = b["problems"]
        self.assertEqual((p["source"], p["cause"], p["failures"]), ("backup", "disk", 1))
        self.assertIn("free some disk space", p["owner"]["text"])
        self.assertIn("goes away by itself", p["owner"]["text"])
        self.assertTrue(p["since_berlin"])
        self.assertIsNone(p["last_ok_berlin"])
        self.assertNotIn("ENOSPC", json.dumps(b))                        # D-345: the raw error stays with the task-manager
        self.assertFalse(qv.automation_block()["paused"])                # no pause
        self.set_problem(cause="other", kind="prune")
        (p,) = qv.backup_block()["problems"]
        self.assertEqual((p["owner"]["title"], p["failures"]), ("Cleaning up old database backups failed", 2))
        self.assertNotIn("disk space", p["owner"]["text"])

    def test_a_success_removes_the_banner(self):
        import backup
        self.set_problem()
        self.assertTrue(backup.clear_problem("backup", actor="runner:backup", via="runner"))
        self.assertFalse(qv.backup_block()["failing"])

    def test_an_unreadable_state_is_its_own_banner_never_fine(self):
        import backup
        with mock.patch.object(backup, "problems", side_effect=RuntimeError("db locked")):
            b = qv.backup_block()
        self.assertTrue(b["failing"])
        self.assertIn("RuntimeError", b["error"])
        self.assertIn("can't tell", b["owner"]["title"])

    def test_the_export_carries_it_and_the_page_renders_it_above_everything(self):
        import inspect
        self.assertIn('"backup": backup_block()', inspect.getsource(qv.main))
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        for part in ('id="backup-failed"', "function renderBackup(s)", "s.backup", "renderBackup(s); renderPaused(s)",
                     "section.backup-failed", "#b91c1c"):
            self.assertIn(part, page)
        self.assertLess(page.index('id="backup-failed"'), page.index("<header>"))    # the very top
        self.assertLess(page.index('id="backup-failed"'), page.index('id="paused"'))
        self.assertNotIn("detail", page[page.index("function renderBackup"):page.index("function renderPaused")])


class ScheduleSection(unittest.TestCase):
    """The page's schedule ("cron") section: the resident runner's jobs from runner_jobs while it
    runs (AFCLAUDE_SCHEDULER=runner; phase 3a S9 removed the crontabs and the `on` alias)."""

    def entries(self, mode):
        from unittest import mock
        with mock.patch.dict(os.environ, {"AFCLAUDE_SCHEDULER": mode}):
            return qv.cron_entries()

    def test_runner_mode_lists_the_runners_jobs_with_their_rows(self):
        import runner
        conn = store.connect()
        try:
            actions.runner_job_set(conn, "runner", actor="runner", via="runner", heartbeat_at="2026-10-21T10:00:00Z")
            actions.runner_job_set(conn, "sampler", actor="runner", via="runner", next_due="2026-10-21T10:15:00Z",
                                   last_status="timeout", consecutive_failures=2)
        finally:
            conn.close()
        out = self.entries("runner")
        self.assertEqual(self.entries("on"), [])                                # S9: no `on` alias any more
        self.assertEqual(self.entries("off"), [])
        self.assertEqual({e["owner"] for e in out}, {"runner"})                 # no cron line at all
        mine = {e.get("job"): e for e in out}
        self.assertEqual(mine["window_start"]["what"], "window-start")
        self.assertEqual(set(mine) - {None}, set(runner.RUNNER_OWNS))
        self.assertIsNotNone(mine[None]["heartbeat_berlin"])
        s = mine["sampler"]
        self.assertEqual((s["schedule_utc"], s["what"], s["last_status"], s["consecutive_failures"]),
                         ("every 15 min", "usage sampler", "timeout", 2))
        self.assertIn("21.10. 12:15", s["next_due_berlin"])
        self.assertEqual(mine["prune_logs"]["schedule_utc"], "daily 03:17 UTC")
        self.assertEqual(mine["stall_scan"]["schedule_utc"], "every 3 min (+90 s)")
        self.assertEqual(mine["at"]["schedule_utc"], "each at-job's minute")      # S4


    def test_a_runner_read_that_fails_is_shown(self):
        from unittest import mock
        with mock.patch.object(qv.store, "runner_job_rows", side_effect=RuntimeError("db gone")):
            out = qv.runner_entries()
        self.assertEqual(len(out), 1)
        self.assertIn("RuntimeError: db gone", out[0]["error"])


class WindowInfo(unittest.TestCase):
    """The 23:00-09:00 window spans midnight: inside it, the next window is the following
    evening's; outside, this evening's."""

    def Z(self, s):
        return datetime.fromisoformat(s.replace("Z", "+00:00"))

    def test_window_info(self):
        out = qv.window_info(self.Z("2026-09-29T22:30:00Z"))        # Wed 00:30 CEST: inside
        self.assertEqual(out["window_berlin"], "23:00–09:00")
        self.assertTrue(out["in_window"])
        self.assertEqual(out["window_end_berlin"], "Wed 30.09. 09:00 CEST")
        self.assertEqual(out["next_window_berlin"], "Wed 30.09. 23:00 CEST")
        out = qv.window_info(self.Z("2026-09-29T21:30:00Z"))        # Tue 23:30 CEST: inside
        self.assertEqual(out["window_end_berlin"], "Wed 30.09. 09:00 CEST")
        self.assertEqual(out["next_window_berlin"], "Wed 30.09. 23:00 CEST")
        out = qv.window_info(self.Z("2026-09-30T10:00:00Z"))        # Wed 12:00 CEST: outside
        self.assertFalse(out["in_window"])
        self.assertIsNone(out["window_end_berlin"])
        self.assertEqual(out["next_window_berlin"], "Wed 30.09. 23:00 CEST")
        out = qv.window_info(self.Z("2026-10-25T12:00:00Z"))        # first CET evening
        self.assertEqual(out["next_window_berlin"], "Sun 25.10. 23:00 CET")
        out = qv.window_info(self.Z("2026-10-24T23:00:00Z"))        # the DST-end night: 10 h absolute (D-148)
        self.assertEqual(out["window_berlin"], "23:00–08:00")
        self.assertEqual(out["window_end_berlin"], "Sun 25.10. 08:00 CET")



class LimitsBlock(unittest.TestCase):
    OLD = {"generated_at": "x", "ratio": {"status": "ok", "median": 0.13333, "trimmed_mean": 0.1, "n": 55},
           "windows_per_week": 7.5, "windows_left_this_week": 6.2,
           "attribution": {"week_share": {"status": "ok", "own_share": 1.0, "other_share": 0.0}}}

    def test_old_snapshot_still_renders(self):
        b = qv.limits_from_snapshot(self.OLD)
        self.assertEqual((b["ratio_status"], b["ratio_median"], b["ratio_n"]), ("ok", 0.1333, 55))
        self.assertIsNone(b["ratio_pref"])
        self.assertIsNone(qv.limits_from_snapshot(None))

    def test_per_window_fields(self):
        snap = dict(self.OLD,
                    ratio_windows={"status": "ok", "n": 11, "n_total": 17, "weighted": 0.15368, "weighted_stdev": 0.01834,
                                   "p25": 0.1125, "p75": 0.16273, "se": 0.0045, "vs_15min": {"median_15min": 0.1381}},
                    preferred_ratio={"value": 0.15368, "source": "windows", "flagged": False,
                                     "windows_per_week": 6.507, "windows_left_this_week": 5.21})
        b = qv.limits_from_snapshot(snap)
        self.assertEqual((b["ratio_pref"], b["ratio_spread"], b["ratio_windows_n"]), (0.1537, 0.0183, 11))
        self.assertEqual(b["ratio_iqr"], [0.1125, 0.1627])
        self.assertEqual((b["ratio_pref_source"], b["ratio_15min_median"]), ("windows", 0.1381))
        self.assertEqual((b["windows_per_week_pref"], b["windows_left_pref"]), (6.5, 5.2))
        self.assertEqual(b["ratio_median"], 0.1333)   # old field unchanged

    def test_share_method(self):
        b = qv.limits_from_snapshot(self.OLD)                # older snapshot: the token split by session
        self.assertEqual((b["share_method"], b["own_share_week"]), ("tokens", 1.0))
        self.assertIsNone(b["own_pct_week"])
        snap = dict(self.OLD, attribution={
            "week_share": {"status": "ok", "method": "time", "own_share": 0.12, "other_share": 0.88,
                           "own_pct": 9.0, "user_pct": 66.04, "user_unseen_pct": 12.0,
                           "runs_in_cycle": 1, "run_hours": 2.5},
            "week_share_tokens": {"status": "ok", "own_share": 0.94376, "other_share": 0.05624}})
        b = qv.limits_from_snapshot(snap)
        self.assertEqual((b["share_method"], b["own_share_week"], b["user_share_week"]), ("time", 0.12, 0.88))
        self.assertEqual((b["own_pct_week"], b["user_pct_week"], b["user_unseen_pct_week"]), (9.0, 66.0, 12.0))
        self.assertEqual((b["runs_week"], b["run_hours_week"]), (1, 2.5))
        self.assertEqual(b["afc_session_token_share_week"], 0.944)
        # pacing's three-way split wins (D-266): the design chats are on AFClaude's side
        snap["attribution"]["week_split"] = {
            "status": "ok", "method": "pacing", "run_pct": 40.0, "design_pct": 64.54, "other_pct": 26.46,
            "other_unseen_pct": 15.0, "total_pct": 131.0, "uncovered_pct": 0.0,
            "own_share": 104.54 / 131.0, "other_share": 26.46 / 131.0}
        b = qv.limits_from_snapshot(snap)
        self.assertEqual((b["share_method"], b["own_share_week"], b["user_share_week"]), ("pacing", 0.798, 0.202))
        self.assertEqual((b["run_pct_week"], b["design_pct_week"], b["other_pct_week"]), (40.0, 64.5, 26.5))
        self.assertEqual((b["total_pct_week"], b["other_unseen_pct_week"]), (131.0, 15.0))
        self.assertEqual(b["afc_session_token_share_week"], 0.944)


class ThresholdBlock(unittest.TestCase):
    """The keep-alive + usage section carries pacing.threshold_info() (the reserve threshold,
    the ratio's variance and the model's inaccuracy); a failure is shown, not raised."""

    def test_threshold_block(self):
        import pacing
        old = pacing.threshold_info
        seen = {}
        try:
            pacing.threshold_info = lambda now=None, decision=None: seen.update(d=decision) or {"threshold": {"active": 84.6}}
            self.assertEqual(qv.threshold_block(datetime(2026, 10, 4), {"mode": "night"})["threshold"]["active"], 84.6)
            self.assertEqual(seen["d"], {"mode": "night"})
            qv.threshold_block(datetime(2026, 10, 4), {"mode": "linear"})       # not a pacing decision
            self.assertIsNone(seen["d"])

            def boom(**kw):
                raise RuntimeError("x")
            pacing.threshold_info = boom
            self.assertIn("RuntimeError", qv.threshold_block(datetime(2026, 10, 4))["error"])
        finally:
            pacing.threshold_info = old

    def test_page_renders_the_tile(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        for needle in ("k.threshold", "Reserve threshold", "model error", "dynamic default"):
            self.assertIn(needle, page)



class NextRunBlock(unittest.TestCase):
    """D-166: the keep-alive + usage section shows when the next run takes place
    (pacing.next_run), not the budget rule; a failure is shown, not raised."""

    def test_block(self):
        import pacing
        from datetime import timezone
        old = pacing.next_run
        at = datetime(2026, 10, 8, 12, 0, tzinfo=timezone.utc)
        try:
            seen = {}
            pacing.next_run = lambda u, now, decision=None, **kw: seen.update(kw) or {
                "at": at, "kind": "last_stretch", "label": "last stretch", "reason": "predicted 98.6% > 84.6%",
                "predicted_end": 98.6123, "threshold": 84.58, "last_stretch_at": at,
                "expected": {"at": at, "kind": "last_stretch", "label": "last stretch", "reason": "r",
                             "predicted_end": 101.04, "last_stretch_at": at}}
            b = qv.next_run_block({}, datetime(2026, 10, 4, tzinfo=timezone.utc))
            self.assertEqual((b["kind"], b["label"], b["predicted_end"], b["threshold"]),
                             ("last_stretch", "last stretch", 98.6, 84.6))
            self.assertTrue(b["at_berlin"].startswith("Thu 08.10. 14:00"))
            self.assertEqual((b["expected"]["kind"], b["expected"]["predicted_end"]), ("last_stretch", 101.0))
            self.assertTrue(b["expected"]["at_berlin"].startswith("Thu 08.10. 14:00"))
            self.assertEqual(set(seen), {"active", "deferred", "slot_next", "topup_at", "sprint"})  # D-202/D-204/D-368/D-403

            def boom(*a, **kw):
                raise RuntimeError("x")
            pacing.next_run = boom
            self.assertIn("RuntimeError", qv.next_run_block({}, datetime(2026, 10, 4))["error"])
        finally:
            pacing.next_run = old

    def test_runner_state(self):
        from datetime import timezone
        now = datetime(2026, 10, 5, 6, 18, tzinfo=timezone.utc)
        olds = (qv.ka.run_active, qv.ka.pending_deferral, qv.ka.last_mile_next_slot, qv.ka.last_stretch_topup_at)
        try:
            qv.ka.run_active, qv.ka.pending_deferral = (lambda sid, n: None), (lambda sid, n: None)
            qv.ka.last_mile_next_slot = lambda n: None
            qv.ka.last_stretch_topup_at = lambda n: None
            self.assertEqual(qv.runner_state(now),
                             {"active": None, "deferred": False, "slot_next": None, "topup_at": None, "sprint": None})
            t = datetime(2026, 10, 5, 2, 0, tzinfo=timezone.utc)
            qv.ka.run_active, qv.ka.pending_deferral = (lambda sid, n: t), (lambda sid, n: t)
            qv.ka.last_mile_next_slot = qv.ka.last_stretch_topup_at = lambda n: t
            self.assertEqual(qv.runner_state(now), {"active": t, "deferred": t, "slot_next": t, "topup_at": t, "sprint": None})

            def boom(*a):
                raise OSError("x")
            qv.ka.run_active, qv.ka.pending_deferral, qv.ka.last_mile_next_slot = boom, boom, boom
            qv.ka.last_stretch_topup_at = boom
            self.assertEqual(qv.runner_state(now),
                             {"active": None, "deferred": None, "slot_next": None, "topup_at": None, "sprint": None})
        finally:
            qv.ka.run_active, qv.ka.pending_deferral, qv.ka.last_mile_next_slot, qv.ka.last_stretch_topup_at = olds

    def test_no_running_between_session_window_starts(self):
        """D-202: Mon 08:18 Berlin with a passing gate and nothing running -> 'Holding until' the
        next session-window start (Mon 23:00), not 'Running now'; at 04:05 (a due start) -> now."""
        import pacing
        import schedule
        from datetime import timedelta, timezone
        Z = timezone.utc
        reset = datetime(2026, 10, 8, 17, 0, tzinfo=Z)
        win = schedule.Config.every_day()
        tmp = tempfile.TemporaryDirectory()
        olds = (pacing.SAMPLES_FILE, pacing.FIRE_FILES, qv.runner_state)
        pacing.SAMPLES_FILE = os.path.join(tmp.name, "samples.jsonl")
        pacing.FIRE_FILES = []
        qv.runner_state = lambda now: {"active": None, "deferred": False}
        try:
            u = {"weekly": {"percent": 10.0, "resets_at": reset}, "session": {"percent": 0.0, "resets_at": None}}
            for now, kind, at in ((datetime(2026, 10, 5, 6, 18, tzinfo=Z), "night", "Mon 05.10. 23:00"),
                                  (datetime(2026, 10, 5, 2, 5, tzinfo=Z), "now", None)):
                d = pacing.decide_core(10.0, reset, now, 600.0, None, None, None, True, 0.2, "auto", win)
                self.assertTrue(d["go"], d["reason"])                      # the gate passes at that moment
                b = qv.next_run_block(u, now, d)
                self.assertEqual(b["kind"], kind, b)
                if at:
                    self.assertTrue(b["at_berlin"].startswith(at), b)
            qv.runner_state = lambda now: {"active": now - timedelta(hours=1), "deferred": False}
            now = datetime(2026, 10, 5, 3, 0, tzinfo=Z)
            d = pacing.decide_core(10.0, reset, now, 600.0, None, None, None, True, 0.2, "auto", win)
            self.assertEqual(qv.next_run_block(u, now, d)["kind"], "now")   # a run is going
        finally:
            pacing.SAMPLES_FILE, pacing.FIRE_FILES, qv.runner_state = olds
            tmp.cleanup()

    def test_page_shows_the_next_run_not_the_rule(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        self.assertIn("k.next_run", page)
        self.assertIn("Holding until", page)   # D-200, D-201
        self.assertIn("With your forecast usage", page)
        self.assertIn("nr.expected", page)
        self.assertNotIn("budget_rule_now", page)
        self.assertNotIn("Budget rule", page)


class FillupBlock(unittest.TestCase):
    """D-212: the page shows the next planned fill-up (Berlin time, remaining %, weekly cost) or
    "none: <reason>", from the watcher's plan in keepalive_fillup.json."""

    def setUp(self):
        import json
        from datetime import timezone
        self.json, self.UTC = json, timezone.utc
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (qv.ka.FILLUP_FILE, qv.self_session)
        qv.ka.FILLUP_FILE = os.path.join(self.tmp.name, "fillup.json")
        qv.self_session = lambda: ("s" * 36, None)
        self.now = datetime(2026, 10, 9, 23, 0, tzinfo=self.UTC)

    def tearDown(self):
        qv.ka.FILLUP_FILE, qv.self_session = self.old
        self.tmp.cleanup()

    def write(self, d):
        with open(qv.ka.FILLUP_FILE, "w") as fh:
            self.json.dump(d, fh)

    def plan(self, **kw):
        p = {"key": "fillup-2026-10-10T02:00:00+00:00", "reset": "2026-10-10T02:00:00.341664+00:00",
             "remaining": 5.0, "rate": 66.3, "factor": 1.1, "start": "2026-10-10T01:55:01.400000+00:00",
             "cost": 0.7704, "status": "wait", "reason": "planned", "recheck_at": "2026-10-10T01:55:01.400000+00:00"}
        p.update(kw)
        return p

    def test_planned(self):
        self.write({"plans": {"s" * 36: self.plan()}})
        b = qv.fillup_block(self.now)
        self.assertTrue(b["planned"])
        self.assertEqual(b["at_berlin"], "Sat 10.10. 03:55 CEST")
        self.assertEqual((b["remaining"], b["cost"], b["test"]), (5.0, 0.8, False))
        self.assertEqual(b["reset_berlin"], "Sat 10.10. 04:00 CEST")
        self.json.dumps(b)                                         # status.json-safe

    def test_none_with_reason(self):
        self.assertEqual(qv.fillup_block(self.now)["planned"], False)            # no file yet
        self.write({"plans": {"s" * 36: self.plan(status="skip", reason="the session-window start at 04:00 continues "
                                                            "this window anyway")}})
        b = qv.fillup_block(self.now)
        self.assertEqual(b, {"planned": False, "reason": "the session-window start at 04:00 continues this "
                                                         "window anyway"})
        self.write({"plans": {"s" * 36: {"status": "none", "reason": "no live session window"}}})
        self.assertEqual(qv.fillup_block(self.now)["reason"], "no live session window")
        self.write({"plans": {"s" * 36: self.plan()}})                           # a stale plan
        self.assertIn("ended", qv.fillup_block(datetime(2026, 10, 10, 3, 0, tzinfo=self.UTC))["reason"])

    def test_another_sessions_plan_is_not_shown(self):
        self.write({"plans": {"o" * 36: self.plan()}})                          # 3c S1: one plan per session
        self.assertEqual(qv.fillup_block(self.now)["planned"], False)
        self.write({"plan": self.plan()})                                        # the global one before 3c S1
        self.assertEqual(qv.fillup_block(self.now)["planned"], False)

    def test_disabled(self):
        self.write({"plans": {"s" * 36: self.plan()}})
        testenv.set_setting("fillup_enabled", False)
        try:
            self.assertEqual(qv.fillup_block(self.now), {"planned": False, "reason": "fillup_enabled is off"})
        finally:
            testenv.set_setting("fillup_enabled", None)

    def test_test_entry_of_this_session(self):
        t = {"session": "s" * 36, "key": "fillup-test-x", "reset": "2026-10-10T02:00:00+00:00",
             "start": "2026-10-10T01:57:01+00:00", "remaining": 3.0, "cost": 0.46}
        self.write({"plans": {"s" * 36: self.plan(status="none", reason="no AFClaude run in this session window")},
                    "test": t})
        b = qv.fillup_block(self.now)
        self.assertTrue(b["planned"] and b["test"])
        self.assertEqual(b["at_berlin"], "Sat 10.10. 03:57 CEST")
        self.write({"test": dict(t, session="o" * 36)})                         # another session's: ignored
        self.assertFalse(qv.fillup_block(self.now)["planned"])

    def test_broken_file(self):
        with open(qv.ka.FILLUP_FILE, "w") as fh:
            fh.write("{not json")
        self.assertFalse(qv.fillup_block(self.now)["planned"])
        self.write({"plans": {"s" * 36: self.plan(start="garbage")}})
        self.assertFalse(qv.fillup_block(self.now)["planned"])

    def test_page_renders_the_tile(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        for needle in ("fillupTile(k.fillup", "Next fill-up", "weekly cost", "f.reason"):
            self.assertIn(needle, page)


class NextUsageReview(unittest.TestCase):
    """Owner bug report: the dashboard's "next usage review" tile showed only the monthly
    schedule (usage_review_state.json's next_run_at), ignoring a one-off review (owner's
    `usage_review.py --only ... --at ...`) spooled as a pending at-shim job that lands earlier."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (qv.USAGE_REVIEW_STATE_FILE, qv.AT_SPOOL_DIR)
        qv.USAGE_REVIEW_STATE_FILE = os.path.join(self.tmp.name, "usage_review_state.json")
        qv.AT_SPOOL_DIR = os.path.join(self.tmp.name, "at_spool")

    def tearDown(self):
        qv.USAGE_REVIEW_STATE_FILE, qv.AT_SPOOL_DIR = self.old
        self.tmp.cleanup()
        # scheduled_jobs rows are marked started, never deleted (store.py's no-delete trigger);
        # mark every pending row started so the next test starts with none pending.
        conn = store.connect()
        try:
            for row in store.list_jobs(conn, "pending"):
                actions.job_started(conn, row["id"], actor="runner:at", via="runner")
        finally:
            conn.close()

    def write_state(self, next_run_at):
        with open(qv.USAGE_REVIEW_STATE_FILE, "w") as fh:
            json.dump({"next_run_at": next_run_at, "runs": []}, fh)

    def put_job(self, job_id, at, which):
        cmd = f"cd x && python3 usage_review.py --only {which} --now >> keepalive.log 2>&1\n"
        conn = store.connect()
        try:
            actions.job_put(conn, {"id": job_id, "at": at, "cmd": cmd, "cwd": "/"},
                            actor="runner:at", via="runner")
        finally:
            conn.close()

    def spool_job(self, job_id, at, which):
        os.makedirs(qv.AT_SPOOL_DIR, exist_ok=True)
        cmd = f"cd x && python3 usage_review.py --only {which} --now >> keepalive.log 2>&1\n"
        with open(os.path.join(qv.AT_SPOOL_DIR, f"{job_id}.json"), "w") as fh:
            json.dump({"id": job_id, "at": at, "cmd": cmd, "cwd": "/"}, fh)

    def test_monthly_only(self):
        self.write_state("2026-10-29T08:00:00Z")
        out = qv.next_review_block()
        self.assertEqual(out["which"], "monthly")
        self.assertTrue(out["at_berlin"].startswith("Thu 29.10."))
        self.assertIsNone(out["label"])
        self.assertIsNone(out["secondary"])

    def test_one_off_before_monthly_wins_and_shows_monthly_as_secondary(self):
        """The owner's example: a one-off usage+ETA review on 15.10., monthly review on 29.10."""
        self.write_state("2026-10-29T08:00:00Z")
        self.put_job("44dc54fd2635", "2026-10-15T14:00:00Z", "usage,stage-eta")
        out = qv.next_review_block()
        self.assertEqual(out["which"], "one-off")
        self.assertTrue(out["at_berlin"].startswith("Thu 15.10."))
        self.assertEqual(out["label"], "usage + ETA")
        self.assertEqual(out["secondary"]["which"], "monthly")
        self.assertTrue(out["secondary"]["at_berlin"].startswith("Thu 29.10."))

    def test_one_off_after_monthly_shows_monthly_as_primary(self):
        self.write_state("2026-10-15T08:00:00Z")
        self.put_job("abc123", "2026-10-29T14:00:00Z", "stage-eta")
        out = qv.next_review_block()
        self.assertEqual(out["which"], "monthly")
        self.assertEqual(out["secondary"], {"at_berlin": out["secondary"]["at_berlin"], "which": "one-off",
                                            "label": "ETA"})
        self.assertTrue(out["secondary"]["at_berlin"].startswith("Thu 29.10."))

    def test_solo_one_off_label(self):
        self.put_job("x1", "2026-10-15T14:00:00Z", "usage")
        out = qv.one_off_reviews()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["label"], "usage")
        self.assertEqual(out[0]["which"], "usage")

    def test_earliest_of_several_one_offs(self):
        self.put_job("later", "2026-10-20T10:00:00Z", "usage")
        self.put_job("earlier", "2026-10-16T10:00:00Z", "stage-eta")
        out = qv.one_off_reviews()
        self.assertEqual([o["label"] for o in out], ["ETA", "usage"])

    def test_non_review_jobs_ignored(self):
        conn = store.connect()
        try:
            actions.job_put(conn, {"id": "weekly-reset", "at": "2026-10-14T00:00:00Z",
                                   "cmd": "cd x && python3 usage_sampler.py --now\n", "cwd": "/"},
                            actor="runner:at", via="runner")
        finally:
            conn.close()
        self.assertEqual(qv.one_off_reviews(), [])

    def test_legacy_spool_job_the_db_doesnt_know_is_shown(self):
        """A legacy spool file (frozen, D-161) whose job the DB doesn't know: the at-shim adopts
        it as pending on its next run, so it is shown already."""
        self.spool_job("spooled1", "2026-10-15T14:00:00Z", "usage,stage-eta")
        out = qv.one_off_reviews()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["label"], "usage + ETA")

    def test_legacy_spool_job_known_to_the_db_follows_the_db(self):
        """The spool dir is never written or cleaned any more: a job the DB knows (here: already
        started) is the DB's, its frozen spool file never shows it again."""
        self.put_job("db-job", "2026-10-16T10:00:00Z", "usage")
        self.put_job("ran-job", "2026-10-14T10:00:00Z", "stage-eta")
        conn = store.connect()
        try:
            actions.job_started(conn, "ran-job", actor="runner:at", via="runner")
        finally:
            conn.close()
        self.spool_job("ran-job", "2026-10-14T10:00:00Z", "stage-eta")
        self.spool_job("db-job", "2026-10-13T10:00:00Z", "stage-eta")       # the DB's row wins
        out = qv.one_off_reviews()
        self.assertEqual([(o["which"], o["at"].day) for o in out], [("usage", 16)])

    def test_a_pending_nightly_task_is_shown(self):
        """D-254/D-261: a nightly task (here the ETA review's re-run) shows with its due time."""
        import nightly_tasks
        conn = store.connect()
        try:
            with store.transaction(conn):
                conn.execute("DELETE FROM runner_state WHERE component=?", (nightly_tasks.COMPONENT,))
        finally:
            conn.close()
        self.write_state("2026-10-29T08:00:00Z")
        nightly_tasks.add("eta-rerun", datetime(2026, 10, 23, 20, 0, tzinfo=timezone.utc), "the ETA review re-run",
                          ["stage_eta_review_once"], "review:eta-rerun", {"date": "2026-10-23"})
        nightly_tasks.add("gone", datetime(2026, 10, 20, 20, 0, tzinfo=timezone.utc), "cancelled one",
                          ["stage_eta_review_once"], "review:gone", {"date": "2026-10-20"})
        nightly_tasks.cancel("gone", "test")
        out = qv.next_review_block()
        self.assertEqual((out["which"], out["label"]), ("nightly", "the ETA review re-run (nightly run)"))
        self.assertTrue(out["at_berlin"].startswith("Fri 23.10."))
        self.assertEqual(out["secondary"]["which"], "monthly")
        nightly_tasks.cancel("eta-rerun", "test")
        self.assertEqual(qv.next_review_block()["which"], "monthly")

    def test_nothing_scheduled(self):
        self.assertEqual(qv.next_review_block(),
                         {"at_berlin": None, "which": None, "label": None, "secondary": None})

    def test_page_renders_the_one_off_tagging(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        for needle in ("next_usage_review_label", "next_usage_review_secondary", "Next usage review"):
            self.assertIn(needle, page)


class SprintTile(unittest.TestCase):
    """Sprint S5 (D-403/D-404, sprint plan §3.7): while a sprint is open the tile reads Sprint with the next act the
    runner's plan stored, the mode and the end condition, in plain words."""

    SID = "5555aaaa-1111-4222-8333-444444444444"
    NOW = datetime(2026, 10, 5, 10, 0, tzinfo=timezone.utc)          # Mon 12:00 Berlin

    def setUp(self):
        testenv.fresh_db(self)
        testenv.unpause()
        self.addCleanup(testenv.managed_project("Sprinter", self.SID))
        conn = store.connect()
        self.addCleanup(conn.close)
        self.conn = conn
        self.addCleanup(qv.ka.save_watch, {"acts": {}, "memo": {}, "sprint": {}})
        qv.ka.save_watch({"acts": {}, "memo": {}, "sprint": {}})

    def sprint(self, mode="week_full"):
        pid = store.get_project(self.conn, "Sprinter")["id"]
        row = store.add_sprint(self.conn, pid, mode, "owner", self.SID, weekly_reset_at="2026-10-08T07:00:00+00:00")
        self.conn.commit()
        return row

    def plan(self, key, at):
        qv.ka.save_watch({"acts": {qv.ka.act_name("sprint", self.SID): {"key": key, "at": at}}, "memo": {}, "sprint": {}})

    def test_no_sprint(self):
        self.assertIsNone(qv.sprint_view(self.NOW))

    def test_next_act_per_state(self):
        i = self.sprint()["id"]
        later, past = "2026-10-05T12:42:00+00:00", "2026-10-05T09:59:00+00:00"
        for key, at, text in ((f"sprint:{i}:p:1", later, "keep-warm 14:42"), (f"sprint:{i}:r:1", later, "resume 14:42"),
                              (f"sprint:{i}:r:1", past, "resume now"), (f"sprint:{i}", past, "start now"),
                              (f"sprint:{i}:s:1", "2026-10-06T07:01:00+00:00", "start Tue 09:01"),
                              (f"sprint:{i}:c:1", later, "usage check 14:42"),
                              (f"sprint:{i}:w", later, "week-full message 14:42"), (f"sprint:{i}:e", later, "end message 14:42"),
                              (f"sprint:{i}:zz:1", later, "a step this page doesn't know 14:42"),
                              (f"sprint:{i}:p:1", "2026-10-05T07:00:00+00:00", "keep-warm overdue since 09:00"),
                              (f"sprint:{i + 1}:p:1", later, "working or about to plan its next step")):  # an earlier sprint's
            self.plan(key, at)
            v = qv.sprint_view(self.NOW)
            self.assertEqual((v["next"], v["project"], v["mode"]), (text, "Sprinter", "until your week is full"), key)
        self.assertEqual(v["end"], "ends when your week is 99% full, or at the weekly reset Thu 09:00")

    def test_waiting_and_extra_reset(self):
        i = self.sprint("extra_reset")["id"]
        self.assertIn("after your extra reset and a second full week", qv.sprint_view(self.NOW)["end"])
        self.conn.execute("UPDATE sprints SET status='waiting_extra_reset' WHERE id=?", (i,))
        self.conn.commit()
        for tag, text in (("c", "waiting for your extra reset"), ("p", "waiting for your extra reset, keep-warm 14:42")):
            self.plan(f"sprint:{i}:{tag}:1", "2026-10-05T12:42:00+00:00")
            self.assertEqual(qv.sprint_view(self.NOW)["next"], text)
        self.conn.execute("UPDATE sprints SET status='open', extra_reset_at=? WHERE id=?",
                          ("2026-10-05T08:00:00+00:00", i))
        self.conn.commit()
        v = qv.sprint_view(self.NOW)
        self.assertEqual(v["mode"], "filling your week again after the extra reset")
        self.assertTrue(v["end"].startswith("ends when your week is 99% full"), v["end"])

    def test_times_that_would_read_as_another_day(self):
        """S5 review L3: a reset a week away has its date, a passed one says it was due."""
        self.sprint()
        self.conn.execute("UPDATE sprints SET weekly_reset_at='2026-10-12T07:00:00+00:00'")     # Mon, a week ahead
        self.conn.commit()
        self.assertIn("at the weekly reset Mon 12 Oct 09:00", qv.sprint_view(self.NOW)["end"])
        self.conn.execute("UPDATE sprints SET weekly_reset_at='2026-10-05T07:00:00+00:00'")
        self.conn.commit()
        self.assertIn("at the weekly reset, which was due 09:00", qv.sprint_view(self.NOW)["end"])

    def test_paused(self):
        i = self.sprint()["id"]
        self.plan(f"sprint:{i}:p:1", "2026-10-05T12:42:00+00:00")
        self.addCleanup(testenv.unpause)
        conn = store.connect()
        try:
            actions.perform(conn, "automation.set", {"paused": True, "reason": "test"}, actor="cli", via="cli")
        finally:
            conn.close()
        self.assertEqual(qv.sprint_view(self.NOW)["next"], "paused")

    def test_request_list(self):
        """A sprint request: its project's name (not the id) and the recorded outcome's note, on the page and in
        `tasks.py run-now list`."""
        import tasks
        conn = self.conn
        pid = store.get_project(conn, "Sprinter")["id"]
        r = actions.perform(conn, "request.add", {"kind": "sprint_start", "target": "Sprinter"},
                            actor="owner", via="cli")
        actions.perform(conn, "request.start", {"request_id": r["id"], "note": "sprint opened, until the week is full",
                                                "session_id": self.SID}, actor="runner:request", via="runner")
        q = next(q for q in qv.requests_block()["requests"] if q["id"] == r["id"])
        self.assertEqual((q["kind"], q["target"], q["reason"]),
                         ("sprint_start", "Sprinter", "sprint opened, until the week is full"))
        line = tasks.request_line(conn, next(x for x in store.list_requests(conn, None) if x["id"] == r["id"]))
        self.assertEqual(line.split()[2:4], ["sprint_start", "Sprinter"])
        self.assertIn("sprint opened, until the week is full", line)
        self.assertNotIn(f" {pid} ", line)
        with open(PAGE_FILE) as fh:
            self.assertIn('sprint_start: "start a sprint"', fh.read())

    def test_card(self):
        """The card's block: nothing to start while SPRINT_READY is off; then the managed projects, else the open sprint."""
        with mock.patch.object(actions, "SPRINT_READY", False):
            self.assertEqual(qv.sprint_block(self.NOW), {"open": None, "can_start": False})
        b = qv.sprint_block(self.NOW)
        self.assertEqual((b["can_start"], b["projects"], b["mode"]), (True, ["Sprinter"], "week-full"))
        self.sprint()
        b = qv.sprint_block(self.NOW)
        self.assertEqual((b["open"]["project"], b["open"]["next"]), ("Sprinter", "working or about to plan its next step"))
        self.assertNotIn("projects", b)
        json.dumps(b)
        with mock.patch.object(qv, "sprint_view", side_effect=RuntimeError("x")):
            self.assertIn("RuntimeError", qv.sprint_block(self.NOW)["error"])
        with open(PAGE_FILE) as fh:
            html = fh.read()
        for s in ('<section id="sprint-box" hidden>', 'api("/sprint", body)', "renderSprint(s);", 'data-sprint="stop"',
                  "id: r.id", "x.id === sprintNote.id", 'q.status === "refused"', 'id="sprint-note"'):   # S5 review M2
            self.assertIn(s, html)

    def test_tile(self):
        i = self.sprint()["id"]
        self.plan(f"sprint:{i}:p:1", "2026-10-05T12:42:00+00:00")
        b = qv.next_run_block({"weekly": {"percent": 10.0, "resets_at": None}}, self.NOW, {})
        self.assertEqual((b["kind"], b["label"], b["sprint"]["next"]), ("sprint", "sprint", "keep-warm 14:42"))
        self.assertIsNone(b["expected"])
        self.assertTrue(b["reason"].startswith("ends when"), b["reason"])
        self.assertNotIn("#", json.dumps(b))
        with open(PAGE_FILE) as fh:
            html = fh.read()
        self.assertIn('nr.kind === "sprint"', html)
        self.assertIn('tile("Sprint", esc(sp.next', html)


PAGE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")


class UsageTiles(unittest.TestCase):
    """The Session / Week tiles: the fields the page reads are the ones the export writes (the
    browser check is tools/quickview_render_check.py)."""
    def usage(self, cache):
        from unittest import mock
        import keepalive as ka
        now = datetime.now(qv.UTC)
        cache = dict(cache, fetched_at=now)
        with mock.patch.object(ka, "read_usage_cache", return_value=cache):
            return qv.keepalive_and_usage(now)

    def test_export_and_page_agree(self):
        out = self.usage({"session": {"percent": 40.0, "resets_at": datetime(2026, 10, 17, 3, 39, tzinfo=qv.UTC)},
                          "weekly": {"percent": 7.0, "resets_at": datetime(2026, 10, 22, 17, 0, tzinfo=qv.UTC)}})
        self.assertEqual(out["session"], {"percent": 40.0, "resets_at_berlin": "Sat 17.10. 05:39 CEST"})
        self.assertEqual(out["weekly"]["percent"], 7.0)
        self.assertNotIn("usage_error", out)
        self.assertEqual(out["age_minutes"], 0.0)
        self.assertTrue(out["fetched_at_berlin"])
        with open(PAGE_FILE, encoding="utf-8") as fh:
            page = fh.read()
        for read in ('pctTile("Session", k.session', 'pctTile("Week", k.weekly', "u.percent", "u.resets_at_berlin",
                     "k.usage_error", "k.fetched_at_berlin", "k.age_minutes"):
            self.assertIn(read, page)

    def test_no_window_open(self):
        """After a reset with nothing used, /usage has no reset time: 0%, shown as "no window open"."""
        out = self.usage({"session": {"percent": 0.0, "resets_at": None},
                          "weekly": {"percent": 0.0, "resets_at": None}})
        self.assertEqual(out["session"], {"percent": 0.0, "resets_at_berlin": None})
        with open(PAGE_FILE, encoding="utf-8") as fh:
            self.assertIn("no window open", fh.read())

    def test_no_cache(self):
        from unittest import mock
        import keepalive as ka
        with mock.patch.object(ka, "read_usage_cache", return_value=None):
            out = qv.keepalive_and_usage(datetime.now(qv.UTC))
        self.assertNotIn("session", out)
        self.assertIn("usage_error", out)


class CompactionRows(unittest.TestCase):
    """3c S1: the context block lists every task-manager's compaction attempts, each with its project
    (a record without a session is the quickview's own task-manager's)."""
    def setUp(self):
        testenv.fresh_db(self)
        self.addCleanup(setattr, qv, "self_session", qv.self_session)
        qv.self_session = lambda: (testenv.SID, None)

    def test_each_row_names_its_project(self):
        other = "b" * 36
        conn = store.connect()
        try:
            for name, sid in (("Alpha", testenv.SID), ("Beta", other)):
                store.add_project(conn, name)
                store.update_project(conn, name, manager_session=sid)
        finally:
            conn.close()
        comps = {"k1": {"at": "2026-10-29T10:00:00+00:00", "status": "compacted", "session": testenv.SID},
                 "k2": {"at": "2026-10-29T11:00:00+00:00", "status": "missed", "session": other},
                 "k0": {"at": "2026-10-01T10:00:00+00:00", "status": "failed"}}
        import compact_timing
        with mock.patch.object(compact_timing, "context_block", lambda *a, **kw: {}), \
                mock.patch.object(qv.ka, "transcript_path", lambda sid: None), \
                mock.patch.object(qv.ka, "load_state", lambda: {"compactions": comps}):
            out = qv.context_block(datetime.now(timezone.utc))
        self.assertEqual([(c["status"], c["project"]) for c in out["compactions"]],
                         [("missed", "Beta"), ("compacted", "Alpha"), ("failed", "Alpha")])


class TmuxTile(unittest.TestCase):
    """3b S2: the task-manager's tmux tile shows its stored name; none stored, or a failed tmux
    check, is shown as an error, never as a computed ka- name."""
    def setUp(self):
        testenv.fresh_db(self)
        self.old = qv.ka.tmux_has
        self.addCleanup(setattr, qv.ka, "tmux_has", self.old)
        self.real_self_session = qv.self_session
        self.addCleanup(setattr, qv, "self_session", qv.self_session)
        qv.self_session = lambda: (testenv.SID, None)

    def test_self_session_comes_from_the_registry(self):
        """3b S3: the quickview's own session is the task-manager of the stages project (the registry)."""
        conn = store.connect()
        try:
            store.add_project(conn, qv.STAGES_PROJECT)
            with self.assertRaisesRegex(ValueError, "no task-manager session yet"):
                qv.registry_self_session(qv.STAGES_PROJECT)
            store.update_project(conn, qv.STAGES_PROJECT, manager_session=testenv.SID)
        finally:
            conn.close()
        self.assertEqual(qv.registry_self_session(qv.STAGES_PROJECT), testenv.SID)
        with self.assertRaisesRegex(ValueError, "no project"):
            qv.registry_self_session("Nope")

    def test_self_session_follows_a_clear(self):
        """D-328 fix round 3: the resident runner imports this module once; after a /clear the own
        session is the new id (read per call, through the "cleared" chain even before the registry
        moved), so runner_state sees the run going on under it."""
        old, new = testenv.SID, "bbbbbbbb-0000-4000-8000-000000000002"
        qv.self_session = self.real_self_session                # the module's own, not setUp's stub
        conn = store.connect()
        try:
            store.add_project(conn, qv.STAGES_PROJECT)
            store.update_project(conn, qv.STAGES_PROJECT, manager_session=old)
            self.assertEqual(qv.self_session(), (old, None))
            store.state_set(conn, "keepalive", json.dumps(["cleared", old]), json.dumps({"to": new, "at": "t"}),
                            "keepalive", "runner")
            conn.commit()
            self.assertEqual(qv.self_session(), (new, None))   # the link alone (the DB move not yet done)
            store.update_project(conn, qv.STAGES_PROJECT, manager_session=new)    # session.cleared's effect
        finally:
            conn.close()
        self.assertEqual(qv.self_session(), (new, None))
        seen = []
        with mock.patch.object(qv.ka, "run_active", lambda sid, now: seen.append(sid) or "fire"), \
                mock.patch.object(qv.ka, "pending_deferral", lambda sid, now: seen.append(sid)), \
                mock.patch.object(qv.ka, "last_mile_next_slot", lambda now: None):
            self.assertEqual(qv.runner_state(datetime.now(timezone.utc))["active"], "fire")
        self.assertEqual(seen, [new, new])

    def test_tile(self):
        self.assertEqual(qv.tmux_block(), {"tmux_name": None, "tmux_ka_exists": None,
                                           "tmux_error": "no stored tmux name (driven_sessions)"})
        testenv.tmux_row(testenv.SID, "afc-afclaude-task-manager")
        qv.ka.tmux_has = lambda name: name == "afc-afclaude-task-manager"
        self.assertEqual(qv.tmux_block(), {"tmux_name": "afc-afclaude-task-manager", "tmux_ka_exists": True})

        def down(name):
            raise OSError("bridge down")
        qv.ka.tmux_has = down
        self.assertEqual(qv.tmux_block()["tmux_error"], "tmux check failed: bridge down")


class PublishPage(unittest.TestCase):
    """D-253: every export publishes the page next to status.json; nginx serves it as HTML."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old = (qv.OUT, qv.PAGE)
        self.addCleanup(lambda: setattr(qv, "OUT", self.old[0]) or setattr(qv, "PAGE", self.old[1]))
        qv.OUT = self.tmp.name

    def test_publish_copies_the_page_atomically(self):
        qv.PAGE = PAGE_FILE
        with open(os.path.join(self.tmp.name, "AFClaude.html"), "w") as fh:
            fh.write("old page")
        qv.publish_page()
        out = os.path.join(self.tmp.name, "AFClaude.html")
        stamped, version = qv.read_page()
        with open(PAGE_FILE, encoding="utf-8") as a, open(out, encoding="utf-8") as b:
            src, pub = a.read(), b.read()
        self.assertEqual(pub, stamped)
        self.assertEqual(pub, src.replace(qv.PAGE_VERSION_MARK, version))
        self.assertNotIn(qv.PAGE_VERSION_MARK, pub)
        self.assertIn('var PAGE_VERSION = "' + version + '"', pub)
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o644)
        self.assertEqual([f for f in os.listdir(self.tmp.name) if f.startswith(".tmp-")], [])

    def test_unreadable_or_wrong_page_raises_and_keeps_the_old_one(self):
        out = os.path.join(self.tmp.name, "AFClaude.html")
        with open(out, "w") as fh:
            fh.write("old page")
        qv.PAGE = os.path.join(self.tmp.name, "missing.html")
        with self.assertRaises(OSError):
            qv.publish_page()
        qv.PAGE = os.path.join(self.tmp.name, "empty.html")
        open(qv.PAGE, "w").close()
        with self.assertRaises(ValueError):
            qv.publish_page()
        with open(qv.PAGE, "w") as fh:
            fh.write("<script>get('status.json')</script>")   # no version mark: can't say it's current
        with self.assertRaises(ValueError):
            qv.publish_page()
        with open(out) as fh:
            self.assertEqual(fh.read(), "old page")

    def test_main_publishes_the_page_after_the_data(self):
        from unittest import mock
        qv.PAGE = PAGE_FILE
        written = []
        real = qv.write_atomic
        blocks = {n: mock.DEFAULT for n in ("automation_block", "keepalive_and_usage", "context_block", "parse_goals",
                                             "stages", "latest_decision", "needs_input", "inbox_block", "cron_entries")}
        with mock.patch.multiple(qv, all_docs=lambda: [], doc_source=lambda n, s: ("", None), **blocks), \
                mock.patch.object(qv.ka, "read_usage_cache", return_value=None), \
                mock.patch.object(qv.glob, "glob", return_value=[]), \
                mock.patch.object(qv, "write_atomic", lambda n, d: written.append(n) or real(n, d)):
            for n in blocks:
                getattr(qv, n).return_value = {}
            qv.main()
        self.assertEqual(written, ["status.json", "AFClaude.html"])
        with open(os.path.join(self.tmp.name, "status.json")) as a, \
                open(os.path.join(self.tmp.name, "AFClaude.html"), encoding="utf-8") as b:
            version = json.load(a)["page_version"]
            self.assertIn('var PAGE_VERSION = "' + version + '"', b.read())   # the page and the data agree
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "AFClaude.html")))

    def test_page_flags_an_old_copy(self):
        with open(PAGE_FILE, encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn('var PAGE_VERSION = "' + qv.PAGE_VERSION_MARK + '"', page)
        self.assertIn("s.page_version !== PAGE_VERSION", page)
        self.assertIn("renderPageVersion(s);", page[page.index("function load()"):])

    def test_nginx_serves_html_as_html(self):
        with open(os.path.join(os.path.dirname(PAGE_FILE), "nginx.conf"), encoding="utf-8") as fh:
            conf = fh.read()
        loc = conf[conf.index("location /afclaude/ {"):conf.index("location /afclaude/api/")]
        self.assertRegex(loc, r"types \{[^}]*text/html html;")
        self.assertRegex(loc, r"charset_types [^;]*text/html")


if __name__ == "__main__":
    unittest.main()
