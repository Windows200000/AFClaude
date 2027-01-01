"""The chats and requests endpoints (dashboard/pages/chats.py, docs/phase6c_plan.md §3.6, §4.6) with real users,
grants and sessions: owner-only parts, whose chats each reader gets, unread states, paging, empty data, a failed
read and the size."""
import json
import sqlite3
import unittest
from datetime import timedelta
from unittest import mock

from test_dashboard import SKIP
from test_dashboard_page_priority import Api

if not SKIP:
    import dispatcher
    import names
    import runner_state
    import store
    from dashboard import routes
    from dashboard.pages import chats


@unittest.skipIf(bool(SKIP), SKIP)
class Chats(Api):
    def driven(self, sid, kind, project=None, ended=None, **more):
        values = {"session_id": sid, "kind": kind, "project_id": project, "started_at": "2027-01-01T01:00:00Z",
                  "ended_at": ended, "tmux": f"afc-{sid}", **more}
        self.row(f"INSERT INTO driven_sessions({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                 *values.values())

    def stall(self, sid, **more):
        values = {"cwd": "/home/made-up/notes", "stalled": 1, "stalled_since": "2027-01-01T02:00:00Z",
                  "stall_uuid": f"u-{sid}", "stall_reset_at": "2027-01-01T05:00:00Z", **more}
        store.upsert_session(self.conn, sid, **values)
        self.conn.commit()

    def runtime(self, states, **more):
        self.snapshot("runtime", {"sessions": [{"session_id": sid, "state": state} for sid, state in states.items()]},
                      **more)

    def get(self, who):
        return self.api(who, "chats").json()

    def test_every_kind_of_session_afclaude_starts_is_known(self):
        self.assertEqual(sorted(chats._KINDS), sorted(names.KINDS))

    def test_the_endpoints_and_who_may_ask(self):
        self.assertEqual([(e.name, e.access, e.role) for e in chats.ENDPOINTS],
                         [(n, "session", "viewer") for n in ("chats", "chats_finished", "request")])
        for path in ("chats", "chats/finished", "requests/1"):
            self.assertEqual((self.api("nobody", path).status_code, self.api("no grant", path).status_code),
                             (401, 403), path)

    def test_stopped_chats_and_rules_are_the_owners_alone(self):
        self.stall("one", title="Sort the shelf")
        self.stall("two", first_prompt="Why is the sky blue?", stall_uuid="u-held")
        self.stall("mine", own=1)
        store.add_rule(self.conn, "session", "one", "ignore")
        runner_state.save("dispatcher", {"sessions": {}, "handled": {}, "starts": {}, "alerted": {},
                                         "rc_held": {"u-held": {"at": "2027-01-01T02:00:00Z", "state": "app-only"}}},
                          dispatcher.STATE_FILE, conn=self.conn)
        self.conn.commit()
        found = self.get("owner")["owner"]
        by_id = {chat["id"]: chat for chat in found["stopped"]}
        self.assertEqual(sorted(by_id), ["one", "two"])
        self.assertEqual((by_id["one"]["title"], by_id["one"]["decision"], by_id["one"]["remote"]),
                         ("Sort the shelf", None, False))
        self.assertEqual((by_id["two"]["title"], by_id["two"]["remote"]), ("Why is the sky blue?", True))
        self.assertEqual([(r["match"], r["decision"]) for r in found["rules"]], [("one", "ignore")])
        for who in ("viewer a, manager b", "editor a"):
            body = self.get(who)
            self.assertIsNone(body["owner"])
            for text in ("Sort the shelf", "sky blue", "made-up"):
                self.assertNotIn(text, json.dumps(body))

    def test_each_reader_gets_the_chats_of_their_projects(self):
        self.driven("ta", "task-manager", self.a)
        self.driven("tb", "task-manager", self.b)
        self.driven("to", "task-manager", self.own)
        self.driven("rev", "review")
        self.driven("st", "stall", self.a)
        self.driven("typed", "own", self.a)
        self.stall("st", title="A private title", stalled=0)
        ids = {who: sorted(s["id"] for s in self.get(who)["sessions"])
               for who in ("owner", "viewer a, manager b", "editor a")}
        self.assertEqual(ids, {"owner": ["rev", "st", "ta", "tb", "to"], "viewer a, manager b": ["ta", "tb"],
                               "editor a": ["ta"]})
        one = self.get("editor a")["sessions"][0]
        self.assertEqual((one["name"], one["claude_name"], one["kind"], one["project"]["name"], one["url"]),
                         ("alpha task-manager", "afc-ta", "manager", "alpha", None))
        named = {s["id"]: s["name"] for s in self.get("owner")["sessions"]}
        self.assertEqual((named["st"], named["rev"]), ("A private title", "Usage review"))

    def test_the_link_goes_only_to_who_sees_the_chat(self):
        link = "https://claude.ai/code/session_madeUp"
        self.driven("ta", "task-manager", self.a, rc_url=link + "ta")
        self.driven("tb", "task-manager", self.b, rc_url=link + "tb")
        self.driven("st", "stall", self.a, rc_url=link + "st")
        self.driven("old", "task-manager", self.b, ended="2027-01-01T02:00:00Z", rc_url=link + "old")
        for who, seen in (("owner", ["old", "st", "ta", "tb"]), ("viewer a, manager b", ["old", "ta", "tb"]),
                          ("editor a", ["ta"])):
            body = json.dumps([self.get(who), self.api(who, "chats/finished").json()])
            self.assertEqual([s for s in ("old", "st", "ta", "tb") if link + s in body], seen, who)
        for who in ("nobody", "no grant"):
            self.assertNotIn(link, self.api(who, "chats").text + self.api(who, "chats/finished").text, who)

    def test_the_states_and_the_handoff(self):
        self.driven("ta", "task-manager", self.a)
        self.driven("tb", "task-manager", self.b)
        self.runtime({"ta": "saving", "tb": None})
        self.row("INSERT INTO handoffs(session_id, project_id, created_at, body) VALUES ('ta', ?, ?, ?)", self.a,
                 store.now_iso(), json.dumps({"summary": "Half way", "done": ["x"], "in_progress": ["y"],
                                              "next_steps": [str(i) for i in range(30)],
                                              "owner_messages": ["not for the page"]}))
        body = self.get("owner")
        found = {s["id"]: s for s in body["sessions"]}
        self.assertEqual((found["ta"]["state"], found["tb"]["state"], body["unread"]),
                         ("saving", "unknown", ["running"]))
        notes = found["ta"]["handoff"]
        self.assertEqual((notes["summary"], notes["done"], notes["doing"], len(notes["next"])),
                         ("Half way", ["x"], ["y"], chats.LINES_MAX + 1))
        self.assertNotIn("not for the page", json.dumps(body))
        self.runtime({"ta": "working"}, age=timedelta(hours=1))
        self.assertEqual({s["state"] for s in self.get("owner")["sessions"]}, {"unknown"})
        self.snapshot("runtime", error="tmux is gone")
        self.assertEqual({s["state"] for s in self.get("owner")["sessions"]}, {"unknown"})

    def test_finished_chats_page(self):
        for i in range(5):
            self.driven(f"f{i}", "task-manager", self.a, ended="2027-01-01T03:00:00Z")
        self.driven("other", "task-manager", self.own, ended="2027-01-01T03:00:00Z")
        seen, before = [], None
        while True:
            page = self.api("editor a", "chats/finished?limit=2" + (f"&before={before}" if before else "")).json()
            seen += [s["id"] for s in page["sessions"]]
            self.assertEqual({s["state"] for s in page["sessions"]}, {"done"})
            before = page["next_before"]
            if before is None:
                break
        self.assertEqual(seen, ["f4", "f3", "f2", "f1", "f0"])
        self.assertEqual(self.get("editor a")["sessions"], [])

    def test_a_page_of_long_handoffs_stays_below_the_cap(self):
        lines = ["word " * 100] * 20
        for i in range(12):
            self.driven(f"f{i}", "task-manager", self.a, ended="2027-01-01T03:00:00Z")
            self.row("INSERT INTO handoffs(session_id, project_id, created_at, body) VALUES (?, ?, ?, ?)", f"f{i}",
                     self.a, store.now_iso(),
                     json.dumps({"summary": "s", "done": lines, "in_progress": lines, "next_steps": lines}))
        reply = self.api("owner", "chats/finished?limit=50")
        self.assertEqual(reply.status_code, 200)
        print("chats/finished, long hand-offs:", len(reply.content), "bytes a page")
        self.assertLess(len(reply.content), routes.RESPONSE_MAX)
        self.assertIsNotNone(reply.json()["next_before"])

    def test_nothing_at_all(self):
        self.assertEqual(self.get("owner"), {"owner": {"stopped": [], "more_stopped": 0, "rules": []},
                                             "sessions": [], "paused": False, "unread": []})
        self.assertEqual(self.api("owner", "chats/finished").json(), {"sessions": [], "next_before": None})

    def test_a_failed_read_is_unavailable(self):
        broken = sqlite3.OperationalError("disk I/O error")
        for module, name, path in ((chats, "_sessions", "chats"), (chats, "_sessions", "chats/finished"),
                                   (store, "get_request", "requests/1")):
            with mock.patch.object(module, name, side_effect=broken):
                reply = self.api("owner", path)
            self.assertEqual((reply.status_code, reply.json()["error"]["code"]), (503, "unavailable"), path)

    def test_a_request_is_for_who_asked_and_the_readers_of_its_project(self):
        editor = f"user:{self.users['editor a']}"
        work = store.add_request(self.conn, "owner", "work_on_now", str(self.b))["id"]
        stalled = store.add_request(self.conn, editor, "continue_now", "some-session")["id"]
        review = store.add_request(self.conn, "owner", "review_now")["id"]
        store.set_request_state(self.conn, work, "refused", json.dumps({"reason": "no usage left"}), None)
        self.conn.commit()

        def codes(who):
            return [self.api(who, f"requests/{i}").status_code for i in (work, stalled, review, 999)]
        self.assertEqual(codes("owner"), [200, 200, 200, 404])
        self.assertEqual(codes("viewer a, manager b"), [200, 404, 404, 404])
        self.assertEqual(codes("editor a"), [404, 200, 404, 404])
        self.assertEqual(self.api("owner", f"requests/{work}").json()["reason"], "no usage left")
        seen = self.api("viewer a, manager b", f"requests/{work}").json()
        self.assertEqual((seen["status"], seen["reason"]), ("refused", None))


if __name__ == "__main__":
    unittest.main()
