"""The hours endpoint (dashboard/pages/hours.py, docs/phase6c_plan.md §4.9) with real users and sessions: owners
only, the rows and the nights across midnight, the weekly reset and both clock changes, the snapshot's figures,
the past nights, unread parts, a failed read and the size."""
import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

from test_dashboard import SKIP
from test_dashboard_page_priority import Api

if not SKIP:
    import actions
    import pacing
    import schedule
    import store
    from dashboard import routes
    from dashboard.pages import hours

BERLIN = ZoneInfo("Europe/Berlin")


def at(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def window(start, n=2):
    return {"start": start, "n": n, "group": start}


@unittest.skipIf(bool(SKIP), SKIP)
class Hours(Api):
    def setting(self, key, value):
        store.put_setting(self.conn, key, value, "test")
        self.conn.commit()

    def week(self, **days):
        self.setting("window_days", {d: days.get(d) for d in schedule.DAYS})

    def build(self, now=None):
        return hours.build(self.conn, now or self.now)

    def sections(self, **more):
        reset = store.iso_ms(self.now + timedelta(days=3))
        self.snapshot("usage", {"age_minutes": 1.0, "weekly": {"percent": 20, "resets_at": reset},
                                "budget": {"mode": "night", "go": True, "reason": "x", "last_mile_auto_h": 10.0}})
        self.snapshot("threshold", {
            "ratio": {"value": 0.13}, "full_session_cost": {"value": 13.2, "sd": 1.0},
            "threshold": {"active": 86.8, "dynamic_default": 86.8, "override": None},
            "model_error": {"status": "ok", "rmse": 5.4, "n": 30, "bias": 1.0}})
        self.snapshot("usual", {"usual": {d: [[480, 720]] for d in schedule.DAYS}, "zone": "Europe/Berlin", "days": 40})

    def test_only_an_owner_may_ask(self):
        self.assertEqual([(e.name, e.access, e.role) for e in hours.ENDPOINTS], [("hours", "session", "owner")])
        self.assertEqual(self.api("nobody", "hours").status_code, 401)
        for who in ("viewer a, manager b", "editor a", "no grant"):
            reply = self.api(who, "hours")
            self.assertEqual(reply.status_code, 403, who)
            for key in ("week", "figures", "kept", "usual"):
                self.assertNotIn(key, reply.json())
        self.assertEqual(self.api("owner", "hours").status_code, 200)

    def test_the_defaults_are_the_settings_defaults(self):
        self.assertEqual(hours.DAYS, schedule.DAYS)
        for key, value in hours.DEFAULTS.items():
            self.assertEqual(actions.SETTINGS[key].default(), value, key)

    def test_an_empty_store_shows_the_default_hours_and_names_what_is_unread(self):
        body = self.api("owner", "hours").json()
        self.assertEqual(body["week"]["mon"], {"start": 23 * 60, "n": 2})
        self.assertEqual((body["kept"], body["last_hours"], body["usual"], body["past"], body["off_page"]),
                         ("auto", "auto", None, [], []))
        self.assertEqual(body["unread"], ["usage", "threshold", "usual"])
        self.assertEqual(body["figures"], {"kept": None, "last_hours": None, "full_session_pct": None, "error": None})
        self.assertEqual(len(body["nights"]), 7)

    def test_figures_come_from_the_snapshot_and_the_settings(self):
        self.sections()
        self.setting("reserve_threshold", 90)
        self.setting("last_mile_hours", 5)
        found = self.build()
        self.assertEqual((found.kept, found.last_hours, found.unread), (10.0, 5.0, ()))
        self.assertEqual((found.figures.kept, found.figures.last_hours, found.figures.full_session_pct,
                          found.figures.error.rmse), (13, 10.0, 13.2, 5.4))
        self.assertEqual([(s.begin, s.end) for s in found.usual.mon], [(480, 720)])
        self.assertEqual(found.week_resets_at, (self.now + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"))

    def test_old_and_failed_sections_are_unread(self):
        self.sections()
        self.snapshot("threshold", error="boom")
        self.snapshot("usage", {"age_minutes": 1.0, "budget": {"mode": None, "go": None, "reason": None}},
                      age=timedelta(hours=1))
        found = self.build()
        self.assertEqual(found.unread, ("usage", "threshold"))
        self.setting("window_tz", "Asia/Tokyo")     # usual hours counted in another zone can't be laid over it
        self.assertIn("usual", self.build().unread)

    def test_a_start_before_eight_is_on_the_row_of_the_day_before(self):
        self.week(sat=window("02:00", 1), mon=window("23:30", 2), tue=window("09:30", 1))
        found = self.build()
        self.assertEqual((found.week.fri.start, found.week.sat, found.week.mon.start, found.week.tue.start),
                         (26 * 60, None, 23 * 60 + 30, 9 * 60 + 30))
        # Monday's window carried back to Sunday's row, which Sunday's own has: named, not dropped
        self.week(sun=window("09:00", 1), mon=window("03:00", 1), fri=window("23:00", 4))
        found = self.build()
        self.assertEqual(found.week.sun.start, 9 * 60)
        self.assertEqual([(o.day, o.start, o.n) for o in found.off_page], [("mon", "03:00", 1), ("fri", "23:00", 4)])

    def nights(self, now, **days):
        self.week(**days)
        return self.build(at(now)).nights

    def local(self, text):
        return at(text).astimezone(BERLIN).strftime("%a %H:%M")

    def test_nights_across_midnight_and_the_weekly_reset(self):
        self.sections()
        self.week(**{d: window("23:00") for d in schedule.DAYS})
        found = self.build()
        first = found.nights[0]
        self.assertEqual(at(first.end) - at(first.start), timedelta(hours=10))
        self.assertEqual([at(s) - at(first.start) for s in first.session_starts],
                         [timedelta(0), timedelta(hours=5)])
        reset = at(found.week_resets_at)
        self.assertTrue(any(at(n.start) < reset for n in found.nights))
        self.assertTrue(any(at(n.end) > reset for n in found.nights))

    def test_the_night_the_clocks_go_forward(self):
        night = self.nights("2027-03-27T12:00:00Z", sat=window("23:00"))[0]
        self.assertEqual((night.start, night.end), ("2027-03-27T22:00:00Z", "2027-03-28T08:00:00Z"))
        self.assertEqual((self.local(night.start), self.local(night.end)), ("Sat 23:00", "Sun 10:00"))

    def test_the_night_the_clocks_go_back(self):
        night = self.nights("2027-10-30T12:00:00Z", sat=window("23:00"))[0]
        self.assertEqual((night.start, night.end), ("2027-10-30T21:00:00Z", "2027-10-31T07:00:00Z"))
        self.assertEqual((self.local(night.start), self.local(night.end)), ("Sat 23:00", "Sun 08:00"))

    def test_a_start_that_does_not_exist_on_the_clock(self):
        night = self.nights("2027-03-27T12:00:00Z", sun=window("02:30", 1))[0]
        self.assertEqual((night.start, self.local(night.start)), ("2027-03-28T01:30:00Z", "Sun 03:30"))

    def log(self, ts, decision, reason, component="keepalive"):
        store.add_run_log(self.conn, component, decision, reason, ts=ts)
        self.conn.commit()

    def test_past_nights(self):
        now = at("2027-01-08T15:00:00Z")            # a Friday
        self.week(**{d: window("23:00") for d in schedule.DAYS})
        key = "window start window-start-2027-01-0"
        self.log("2027-01-04T22:00:00Z", "GO", f"{key}5: CONTINUE")                  # Monday's night
        self.log("2027-01-04T22:00:01Z", "FIRE", f"{key}5: starts now")
        self.task("inside", self.a, "done", done_at="2027-01-05T01:00:00Z")
        self.task("later", self.b, "done", done_at="2027-01-05T14:00:00Z")
        self.log("2027-01-05T22:00:00Z", "HOLD", f"{key}6: HOLD: no run (the week would end above the threshold)")
        self.log("2027-01-06T22:00:00Z", "POSTPONE", f"{key}7: postponed to x, HOLD: user active 3 min ago")
        self.log("2027-01-07T03:00:00Z", "HOLD", f"{key}7-s2: HOLD: something the page has no word for")
        self.log("2027-01-07T22:00:00Z", "HOLD", "start by hand: paused")
        self.log("2026-12-20T22:00:00Z", "FIRE", "window start window-start-2026-12-21: starts now")
        found = self.build(now).past
        self.assertEqual([(p.day, p.started, p.why, p.steps, p.projects) for p in found],
                         [("mon", True, None, 1, ("alpha",)), ("tue", False, "week_room", None, ()),
                          ("wed", False, None, None, ())])
        # a night still going is not told
        self.log("2027-01-08T22:00:00Z", "FIRE", f"{key}9: starts now")
        self.assertNotIn("fri", [p.day for p in self.build(at("2027-01-08T23:00:00Z")).past])

    def test_the_reasons_are_the_gates_own_words(self):
        now = at("2027-01-04T22:00:00Z")
        reset = now + timedelta(days=3)
        cfg = schedule.Config.every_day()

        def why(weekly, **more):
            reason = pacing.decide_core(weekly, reset, now, 999, sched=cfg, **more)["reason"]
            return next((code for words, code in hours._WHY if words in reason), None)

        self.assertEqual(why(100), "week_full")
        self.assertEqual(why(95), "week_room")
        self.assertEqual(why(10, session_pct=90, session_resets_at=now + timedelta(hours=1)), "session")
        self.assertEqual(why(None), "usage")
        active = pacing.decide_core(10, reset, now, 1, sched=cfg)["reason"]
        self.assertIn("user active", active)

    def test_the_gate_says_what_automatic_gives_the_last_stretch(self):
        now = at("2027-01-04T22:00:00Z")
        d = pacing.decide_core(40, now + timedelta(days=3), now, 999, lm_setting=3.0,
                               sched=schedule.Config.every_day())
        self.assertEqual((d["last_mile_h"], d["last_mile_auto_h"]), (3.0, 10.0))

    def test_settings_that_cannot_be_used_and_a_failed_read_are_503(self):
        self.setting("window_days", {"mon": None})
        with self.assertRaises(hours.ApiError) as raised:
            self.build()
        self.assertEqual(raised.exception.status, 503)
        self.setting("window_days", None)
        with mock.patch.object(store, "run_log", side_effect=sqlite3.OperationalError("disk I/O error")):
            reply = self.api("owner", "hours")
        self.assertEqual((reply.status_code, reply.json()["error"]["code"]), (503, "unavailable"))

    def test_the_response_is_small(self):
        self.sections()
        for i in range(60):
            self.log(store.iso_ms(self.now - timedelta(hours=3 * i)), "HOLD",
                     f"window start window-start-2026-01-{i % 28 + 1:02d}: HOLD")
        reply = self.api("owner", "hours")
        self.assertLess(len(reply.content), 8 * 1024)
        self.assertLess(len(reply.content), routes.RESPONSE_MAX)


if __name__ == "__main__":
    unittest.main()
