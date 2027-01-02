"""The settings endpoint (dashboard/pages/settings.py, docs/phase6c_plan.md §3.6, §4.8): owners only, no secret in any
form, who counts as having changed a value, every registered setting explained and placed on the page, and a failed
read. The board has no endpoint of its own (web/src/data/settings.ts)."""
import json
import re
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

from test_dashboard import SKIP
from test_dashboard_page_priority import Api

if not SKIP:
    import actions
    import store
    from dashboard import routes
    from dashboard.pages import settings

VIEWS = Path(__file__).parent / "dashboard" / "web" / "src"
MARKER = "not-to-leave-the-server-7d1f"


def _between(text: str, start: str, end: str) -> str:
    return text[text.index(start):text.index(end, text.index(start))]


@unittest.skipIf(bool(SKIP), SKIP)
class Settings(Api):
    def read(self):
        reply = self.api("owner", "settings")
        self.assertEqual(reply.status_code, 200, reply.text)
        return {one["key"]: one for one in reply.json()["settings"]}, reply.text

    def test_for_owners_only(self):
        self.assertEqual([(e.name, e.access, e.role) for e in settings.ENDPOINTS], [("project_create_by", "session", "owner"), ("settings", "session", "owner")])
        for who in ("viewer a, manager b", "editor a", "no grant"):
            reply = self.api(who, "settings")
            self.assertEqual(reply.status_code, 403, who)
            self.assertNotIn("session_stop_pct", reply.text, who)
        self.assertEqual(self.api("nobody", "settings").status_code, 401)

    def test_every_setting_is_sent_from_the_registry_and_fits(self):
        found, text = self.read()
        self.assertEqual(list(found), list(actions.SETTINGS))
        one = found["session_stop_pct"]
        spec = actions.SETTINGS["session_stop_pct"]
        self.assertEqual((one["value"], one["default"], (one["min"], one["max"]), one["by_you"]),
                         (spec.default(), spec.default(), spec.bounds, False))
        self.assertLess(len(text.encode()), routes.RESPONSE_MAX)

    def test_no_secret_leaves_whatever_is_stored(self):
        secrets = [key for key, spec in actions.SETTINGS.items() if spec.kind == "secret"]
        self.assertIn(actions.OIDC_SECRET_KEY, secrets)
        # a setting named like one is declared one
        named = re.compile(r"secret|password|passphrase|api_key|_token$|_key$")
        self.assertEqual([key for key in actions.SETTINGS if named.search(key) and key not in secrets], [])
        with store.transaction(self.conn):
            for key in secrets:                                  # written around actions.py
                store.put_setting(self.conn, key, MARKER, "user:1")
        found, text = self.read()
        self.assertNotIn(MARKER, text)
        self.assertEqual({(found[k]["value"], found[k]["default"]) for k in secrets}, {(True, False)})
        # a secret the registry gets later is covered by its kind alone
        added = actions.Setting(MARKER, lambda v, conn=None: v, "A later secret.", section="auth", kind="secret")
        with mock.patch.dict(actions.SETTINGS, {"later_thing": added}):
            found, text = self.read()
        self.assertEqual((found["later_thing"]["value"], found["later_thing"]["default"]), (True, True))
        self.assertNotIn(MARKER, text)

    def test_only_a_signed_in_person_counts_as_you(self):
        writers = {"session_stop_pct": f"user:{self.users['owner']}", "last_stretch_target_pct": "cli",
                   "stage_share": "runner:deploy", "pacing_idle_min": "setup", "projection_threshold": "machine:3",
                   "fillup_factor": None}
        with store.transaction(self.conn):
            for key, actor in writers.items():
                store.put_setting(self.conn, key, 91, actor)
            store.put_setting(self.conn, "run_start_factor", None, "user:1")        # reset: nothing saved
        found, _ = self.read()
        self.assertEqual([key for key, one in found.items() if one["by_you"]], ["session_stop_pct"])

    def test_every_registered_setting_has_a_group_and_an_explanation(self):
        texts = (VIEWS / "views" / "generalTexts.ts").read_text()
        model = (VIEWS / "views" / "generalModel.ts").read_text()
        gone = set(re.findall(r'"(\w+)"', _between(model, "export const GONE", ";")))
        explained = set(re.findall(r"^  (\w+): ", _between(texts, "export const SETTING_TEXTS", "\n};"), re.M))
        grouped = set(re.findall(r'"(\w+)"', _between(model, "export const CATEGORIES", "export function groupOf")))
        keys = set(actions.SETTINGS) - gone
        self.assertEqual(sorted(keys - explained), [], "no text in views/generalTexts.ts")
        self.assertEqual(sorted(k for k in keys - grouped if not k.startswith("runner_timeout_")), [],
                         "in no category of views/generalModel.ts")

    def test_the_previews_stand_in_matches_the_registry(self):
        listed = (VIEWS / "preview" / "settingsRegistry.ts").read_text()
        entries = {e["key"]: e for e in map(json.loads, re.findall(r"^  (\{.*\}),$", listed, re.M))}
        model = (VIEWS / "views" / "generalModel.ts").read_text()
        gone = set(re.findall(r'"(\w+)"', _between(model, "export const GONE", ";")))
        # the preview may show a setting ahead of the server (where chats run, #131), never one less
        self.assertEqual(sorted(set(actions.SETTINGS) - set(entries) - gone), [])

    def test_a_failed_read_says_so(self):
        with mock.patch.object(settings, "build", side_effect=sqlite3.OperationalError("disk I/O error")):
            reply = self.api("owner", "settings")
        self.assertEqual((reply.status_code, reply.json()["error"]["code"]), (503, "unavailable"))


if __name__ == "__main__":
    unittest.main()
