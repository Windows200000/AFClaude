"""Every page endpoint against every kind of reader over one database (docs/phase6c_plan.md §5 S15; D-168, D-298,
D-620): each made-up text carries a marker of who may read it, and the whole raw answer is searched for the markers
the reader may not see. A page endpoint that isn't in PATHS fails. What each page does with its own data is in its
test_dashboard_page_*; who gets which field by name is there too.

Markers: QALPHA / QBETA (a project's own texts), QOWN (AFClaude's own project and its chat), QALL (readable by
anyone with a grant, as the decisions for all projects), QOWNER (owners alone)."""
import hashlib
import json
import os
import re
import struct
import unittest
import zlib

from test_dashboard import PUBLIC, SKIP
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist

if not SKIP:
    from starlette.testclient import TestClient

    import claude_auth
    import decision_compaction
    import files
    import store
    from dashboard import routes, sessions
    from dashboard.app import create_app
    from dashboard.pages import table

MARKERS = ("QALPHA", "QBETA", "QOWN_", "QALL", "QOWNER")
# who -> the markers their answers may hold (QOWN_ ends in "_" so that QOWNER is not one of it)
MAY = {"owner": set(MARKERS),
       "manager a": {"QALPHA", "QALL"},
       "editor a": {"QALPHA", "QALL"},
       "viewer a": {"QALPHA", "QALL"},
       "viewer a, manager b": {"QALPHA", "QBETA", "QALL"},
       "no grant": set(), "machine": set(), "nobody": set()}
# the reader's highest role, and the projects they read
ROLE = {"owner": "owner", "manager a": "manager", "editor a": "editor", "viewer a": "viewer",
        "viewer a, manager b": "manager"}
READS = {"owner": "ab", "manager a": "a", "editor a": "a", "viewer a": "a", "viewer a, manager b": "ab"}
AFTER = "2099-01-01T00:00:00.000Z"


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


# 2x3, a picture a browser draws (the marker bytes follow its end)
PNG = (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 3, 8, 2, 0, 0, 0))
       + _chunk(b"IDAT", zlib.compress((b"\x00" + b"\x80\x40\xc0" * 2) * 3)) + _chunk(b"IEND", b""))


class Fixture(Data):
    """One database with something of every kind and one signed-in person per reader (test_dashboard_web_pages
    draws its pages in a browser)."""

    def setUp(self):
        super().setUp()
        self.app = create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY), db_path=self.db)
        self.ids = {"own": self.own, "a": self.a, "b": self.b}
        self.users, self.clients, self.raws = {}, {}, {}
        self.person("owner", "QOWNER_boss", ("owner", None, None))
        self.person("manager a", "QALPHA_manager", ("project", self.a, "manager"))
        self.person("editor a", "QALPHA_editor", ("project", self.a, "editor"))
        self.person("viewer a", "QALPHA_viewer", ("project", self.a, "viewer"))
        self.person("viewer a, manager b", "QALPHA_both", ("project", self.a, "viewer"), ("project", self.b, "manager"))
        self.person("no grant", "QOWNER_newcomer")
        self.person("machine", "QOWNER_laptop", ("owner", None, None), kind="machine")
        self.person("beta only", "QBETA_person", ("project", self.b, "editor"))
        self.clients["nobody"] = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        self.made = self.fill()

    def person(self, who, label, *grants, kind="person"):
        uid = self.users[who] = store.add_user(self.conn, kind, label, "test")["id"]
        for grant in grants:
            store.add_grant(self.conn, uid, *grant, "manual", "test")
        if kind == "person":
            store.add_person_login(self.conn, uid, label.lower(), "UTC")
        raw = self.raws[who] = sessions.new_id()
        store.add_auth_session(self.conn, sessions.id_sha256(raw), uid, sessions.csrf_sha256(raw),
                               factors=["password", "totp"], user_agent=f"{label}_agent", authenticated_at=store.now_iso())
        self.conn.commit()
        client = self.clients[who] = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        client.cookies.set(sessions.COOKIE, raw)
        client.headers.update({"Origin": PUBLIC, "X-CSRF-Token": sessions.csrf_token(raw)})

    def add(self, table_name, **values):
        return self.row(f"INSERT INTO {table_name}({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                        *values.values())

    def decision(self, did, mark, project, **more):
        self.add("decisions", id=did, ord=int(did[2:]), date="2027-01-01 10:00", title=f"{mark}_title",
                 words=f"{mark}_words", summary=f"{mark}_summary", keywords=json.dumps([f"{mark}_kw"]), source=f"{mark}_source",
                 scope=f"{mark}_scope", interpretation=f"{mark}_reading", body=f"{mark}_body", body_sha256="h",
                 imported_at=AFTER, updated_at=AFTER, updated_by="cli", state="active", type="owner",
                 status="active", project_id=project, origin="db", **more)

    def fill(self):
        """One database with something of every kind, for alpha, beta, AFClaude's own project and no project."""
        made: dict[str, dict[str, int]] = {}
        now = store.now_iso()
        places = (("a", "QALPHA", self.a), ("b", "QBETA", self.b), ("own", "QOWN_", self.own))
        seq_of = {"a": 1, "b": 2, "own": 3}
        for key, mark, project in places:
            m = made[key] = {}
            self.row("UPDATE projects SET description=? WHERE id=?", f"{mark}_about", project)
            if key != "own":        # AFClaude's own keeps its name (the server finds it by its folder)
                self.row("UPDATE projects SET name=? WHERE id=?", f"{mark}_name", project)
            m["task"] = self.task(f"{mark}_phase", project, description=f"{mark}_description")
            self.task(f"{mark}_built", project, "done", seq=2, done_at=now, result_summary=f"{mark}_result")
            m["question"] = self.task(f"{mark}_ask", project, "blocked", "question", seq=3, blocked_at=now,
                                      blocked_question=f"{mark}_which?", options=json.dumps([f"A) {mark}_option"]))
            # a proposal to confirm is for the owners alone (§3.6)
            self.task("p", project, "blocked", "question", seq=4, blocked_question="QOWNER_proposal?",
                      decision_id=f"D-90{seq_of[key]}")
            self.task(f"{mark}_answered", project, "done", "question", seq=5, blocked_question=f"{mark}_asked?",
                      answer=f"{mark}_answer", answered_at=AFTER)
            m["notice"] = self.add("notices", created_at=AFTER, created_by="cli", project_id=project,
                                   title=f"{mark}_notice", text=f"{mark}_notice_text")
            self.add("notices", created_at=AFTER, created_by="cli", project_id=project, title=f"{mark}_old",
                     text=f"{mark}_old_text", dismissed_at=AFTER)
            content = f"{mark}_filebytes".encode()
            m["file"] = self.add("files", created_at=now, created_by="cli", name=f"{mark}_file", mime="text/plain",
                                 bytes=len(content), sha256=hashlib.sha256(content).hexdigest(),
                                 inbox_id=self.message(answered=AFTER, question_id=m["question"], text=f"{mark}_sent",
                                                       answer=f"{mark}_sent_back"))
            directory = files.folder(self.conn)
            os.makedirs(directory, exist_ok=True)
            with open(os.path.join(directory, files.blob_name({"mime": "text/plain",
                                                              "sha256": hashlib.sha256(content).hexdigest()})), "wb") as f:
                f.write(content)
            m["picture"] = self.add("pictures", task_id=m["question"], mime="image/png", bytes=20, sha256=mark,
                                    caption=f"{mark}_caption", data=PNG + f"{mark}_pixels".encode(), created_at=now,
                                    created_by="cli")
            self.message(answered=AFTER, notice_id=m["notice"], text=f"{mark}_reply", answer=f"{mark}_reply_back")
            doc = store.ensure_doc(self.conn, project, "progress", "test")
            store.add_doc_entry(self.conn, doc["id"], "append", f"## {mark}_heading\n\n{mark}_entry", "test", "cli")
            m["doc"] = doc["id"]
            m["file"] = self.add("project_files", project_id=project, path=f"docs/{mark}_file.md", size=9, mtime_ns=1,
                                 sha256=mark, body=f"# {mark}_file_text")
            self.add("driven_sessions", session_id=f"{key}-tm", kind="task-manager", project_id=project,
                     started_at=now, tmux=f"{mark}_tmux", rc_url=f"https://claude.ai/code/{mark}_link",
                     cwd=f"/home/{mark}_folder")
            self.add("handoffs", session_id=f"{key}-tm", project_id=project, created_at=now,
                     body=json.dumps({"summary": f"{mark}_handoff", "done": [f"{mark}_handed"],
                                      "owner_messages": ["QOWNER_said"]}))
            m["request"] = self.add("action_requests", ts=now, actor="cli", kind="work_on_now", target=str(project),
                                    status="done", result=json.dumps({"tmux": f"{mark}_run", "reason":
                                                                      "QOWNER_reason"}))
            store.put_prompt_var(self.conn, project, "progress_location", f"{mark}_value", "test")
        self.decision("D-001", "QALL", None)
        self.decision("D-002", "QALPHA", self.a)
        self.decision("D-003", "QBETA", self.b)
        self.decision("D-004", "QOWN_", self.own)
        # a link shows the other end's title: never one the reader can't open
        for other in ("D-003", "D-004"):
            self.add("decision_links", from_id="D-002", to_id=other, kind="refines")
            self.add("decision_links", from_id=other, to_id="D-001", kind="requires")
        # a tidy-up suggestion over each entry: it quotes the entry whole
        run = store.open_compaction(self.conn, "test")
        for did in ("D-001", "D-002", "D-003", "D-004"):
            store.add_decision_proposal(self.conn, run, {
                "kind": "remove", "entries": {}, "after": {}, "reason": "r",
                "before": {did: decision_compaction.view(store.get_decision_entry(self.conn, did))}}, "test")
        # about no project: the owners alone
        self.add("notices", created_at=AFTER, created_by="cli", title="QOWNER_notice", text="QOWNER_notice_text")
        self.question(None)
        self.row("UPDATE tasks SET blocked_question='QOWNER_open?' WHERE project_id IS NULL")
        self.add("driven_sessions", session_id="rev", kind="review", started_at=now, tmux="QOWNER_review_tmux")
        store.upsert_session(self.conn, "stalled", cwd="/home/QOWNER_cwd", stalled=1, stalled_since=now,
                             stall_uuid="u", stall_reset_at=AFTER, title="QOWNER_stalled", first_prompt="QOWNER_prompt",
                             stall_text="QOWNER_stall_text")
        store.add_rule(self.conn, "project", "QOWNER_rule", "ignore", note="QOWNER_rule_note")
        store.put_prompt_override(self.conn, "continue.md", "QOWNER_override {progress} {reason}", "old", "test")
        self.add("host_checks", name="disk", status="warn", detail="QOWNER_check", fix="QOWNER_fix", ran_at=now,
                 since=now)
        self.row("INSERT INTO settings(key, value, updated_at, updated_by) VALUES ('automation_paused', 'true', ?, "
                 "'runner:x')", now)
        self.add("identities", user_id=self.users["viewer a"], issuer="https://id.example.test", sub="s",
                 display_email="QOWNER_mail@example.test", display_name="QOWNER_display", created_at=now, last_login_at=now)
        self.add("machine_tokens", user_id=self.users["machine"], token_sha256="QOWNER_hash", label="QOWNER_token",
                 hostname_at_issue="QOWNER_host", created_at=now, last_hostname="QOWNER_lasthost")
        meter = {"percent": 42.0, "resets_at": AFTER}
        expected = {"at": AFTER, "kind": "window", "label": "QOWNER_next", "reason": "QOWNER_why", "predicted_end": 80.0}
        for name, payload in {
                "usage": {"age_minutes": 2.0, "session": meter, "weekly": meter,
                          "budget": {"mode": "night", "go": True, "reason": "QOWNER_budget"}},
                "next_run": dict(expected, expected=expected),
                "review": {"at": AFTER, "which": "monthly", "label": "QOWNER_label"},
                "login": {"text": "QOWNER_login"},
                "runner": {"automation": {"paused": True, "install": True, "owner": ["QALL_broke"]},
                           "running": [], "heartbeat_at": None},
                "host": {"disks": [], "database_bytes": 5, "app_version": "QOWNER_app", "claude_version": "QOWNER_cli"},
                "runtime": {"sessions": []}}.items():
            self.snapshot(name, payload)
        # an expired Claude login: every role is told, the owners alone get the instructions
        self.add("runner_state", component=claude_auth.COMPONENT, path='["auth"]', actor="test", via="test",
                 updated_at=now, payload='{"expired": true, "since": "2027-01-01T00:00:00Z"}')
        # History: a change of each project's thing, of a setting and of a person
        for key, mark, project in places:
            store.add_audit(self.conn, "cli", "cli", "task.edit", "task", made[key]["task"],
                            {"title": f"{mark}_before"}, {"title": f"{mark}_after", "project_id": project})
        store.add_audit(self.conn, f"user:{self.users['owner']}", "web", "setting.set", "setting", "window_tz",
                        {"value": "QOWNER_zone"}, {"value": "QOWNER_zone2"})
        store.add_audit(self.conn, "cli", "cli", "rule.add", "rule", 1, None, {"match": "QOWNER_match"})
        self.conn.commit()
        return made


@unittest.skipIf(bool(SKIP), SKIP)
class Matrix(Fixture):
    def paths(self):
        """Every page endpoint -> the (project it names, path) pairs asked for each reader; None: none named."""
        of = self.made
        either = (("a", "a"), ("b", "b"), ("own", "own"))
        return {
            "topbar": [(None, "topbar")],
            "home": [(None, "home")], "home_questions": [(None, "home/questions")],
            "home_notices": [(None, "home/notices")], "past": [(None, "past?limit=200")],
            "postbox": [(None, "postbox")], "tidy": [(None, "tidy")], "storage": [(None, "storage")],
            "picture": [(k, f"pictures/{of[k]['picture']}") for k, _ in either],
            "decisions": [(None, "decisions"), (None, "decisions?q=q"), ("a", f"decisions?project={self.a}"),
                          ("b", f"decisions?project={self.b}")],
            "decision": [(None, "decisions/D-001"), ("a", "decisions/D-002"), ("b", "decisions/D-003"),
                         ("own", "decisions/D-004")],
            "projects": [(None, "projects")],
            **{name: [(k, f"projects/{self.ids[k]}{tail}") for k, _ in either] for name, tail in
               (("project", ""), ("project_lately", "/lately"), ("project_threads", "/threads"))},
            "project_doc": [(k, f"projects/{self.ids[k]}/docs/{kind}{of[k][of_kind]}")
                            for k, _ in either for kind, of_kind in (("d", "doc"), ("f", "file"))],
            "file": [(k, f"files/{of[k]['file']}") for k, _ in either],
            "priority": [(None, "priority")], "colors": [(None, "colors")],
            "chats": [(None, "chats")], "chats_finished": [(None, "chats/finished")],
            "request": [(k, f"requests/{of[k]['request']}") for k, _ in either],
            "settings": [(None, "settings")], "hours": [(None, "hours")], "server": [(None, "server")],
            "people": [(None, "people")],
            "history": [(None, "history?limit=200"), (None, "history?q=q")],
            "prompts": [(None, "prompts?limit=100")],
        }

    def check(self, who, label, response):
        raw = response.content.decode("utf-8", "replace") + "".join(response.headers.values())
        leaked = {m for m in MARKERS if m not in MAY[who] and m in raw}
        found = sorted(set(re.findall(r"(?:%s)\w*" % "|".join(leaked), raw))) if leaked else []
        self.assertEqual(found, [], f"{who} reads what they may not in {label}")
        return {m for m in MARKERS if m in raw}

    def test_every_page_endpoint_is_in_the_matrix(self):
        reads = {e.name for e in table.ENDPOINTS if e.method == "GET"}
        self.assertEqual(reads, set(self.paths()))
        self.assertEqual({e.name for e in table.ENDPOINTS if e.method != "GET"},
                         {"postbox_put_away", "notice_put_away", "server_renew", "tidy_decide",
                          "storage_compress", "storage_remove",      # their roles: test_storage
                          # their roles: test_dashboard_page_talk
                          "question_answer", "question_decide", "project_message", "message_reply", "notice_reply",
                          "message_dismiss", "message_retry",
                          # its roles: test_files
                          "file_upload",
                          # per role: test_dashboard_page_project_writes
                          "project_add", "project_edit", "suggestion_review", "project_create_by",
                          # per role: test_decision_chat
                          "decision_new", "decision_talk", "decision_undo",
                          # per role: test_dashboard_page_colors
                          "colors_share", "preference"})

    def test_no_answer_holds_what_its_reader_may_not_see(self):
        endpoints = {e.name: e for e in table.ENDPOINTS}
        seen: dict[str, set] = {who: set() for who in MAY}
        for name, paths in self.paths().items():
            for project, path in paths:
                for who in MAY:
                    response = self.clients[who].get("/api/v1/" + path)
                    label = f"{name} ({path})"
                    status = response.status_code
                    if who == "nobody":
                        self.assertEqual(status, 401, label)
                    elif who in ("no grant", "machine"):
                        self.assertEqual(status, 403, f"{who} {label}")
                    elif not routes.role_allows(ROLE[who], endpoints[name].role):
                        self.assertEqual(status, 403, f"{who} {label}")
                    elif project is not None and project not in READS[who] and who != "owner":
                        self.assertEqual(status, 404, f"{who} {label}")
                    else:
                        self.assertEqual(status, 200, f"{who} {label}: {response.text[:300]}")
                    seen[who] |= self.check(who, label, response)
        # the search is not in vain: each reader is shown what is theirs
        for who in ROLE:
            self.assertEqual(seen[who], MAY[who], who)

    def test_what_the_page_of_someone_without_a_role_asks_is_answered(self):
        # the empty dashboard and the own account (dashboard/web/src/shell.ts NO_ROLE_PAGES, D-622)
        for path in ("me", "auth/oidc", "account", "account/passkeys"):
            response = self.clients["no grant"].get("/api/v1/" + path)
            self.assertEqual(response.status_code, 200, f"{path}: {response.text[:300]}")
            self.check("no grant", path, response)

    def test_a_put_away_of_an_item_that_is_not_the_readers_changes_and_says_nothing(self):
        notice = self.made["b"]["notice"]
        for who in ("editor a", "viewer a", "manager a", "no grant", "machine", "nobody"):
            for path, body in (("home/notices/put-away", {"id": notice, "seen_at": None}),
                               ("postbox/put-away", {"id": notice})):
                response = self.clients[who].post("/api/v1/" + path, json=body)
                self.assertIn(response.status_code, (401, 403, 404), (who, path, response.text))
                self.check(who, path, response)
        for who in MAY:
            if who != "owner":
                response = self.clients[who].post("/api/v1/server/renew", json={})
                self.assertIn(response.status_code, (401, 403), (who, response.text))
                self.check(who, "server/renew", response)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notice_put_away").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM postbox_put_away").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
