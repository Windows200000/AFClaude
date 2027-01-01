"""week_goal.py: the week full by a set date, with a reserve (docs/full_by_date_design.md; D-681, D-682, D-683).

The pure parts: what the owner may set, when it ends, and what the pacing works toward because of it. One stored
settings row (`week_goal`, written only by the actions goal.set / goal.moved / goal.clear) says by when the week
should be full and how much of it stays free for the owner until the reset:

    at           the goal: the time by which the week should be full (UTC ISO)
    kind         how it was given: promo_ends (a day something ends: 00:00 of that day, i.e. midnight the day
                 before, since on the day itself it may no longer work) | full_by (that very time)
    reserve      what stays free until the reset, in `unit`: pct (weekly %) | sessions (full session windows)
    cycle_reset  the weekly reset of the week it was set in: it is for one week
    set_at       when it was set

resolve() turns the row into an Aim, the one value the budget code paces by: before the goal it aims at the goal,
after it at the real weekly reset, in both cases only up to `top` (the reserve stays free). Without a goal the Aim
is the reset and the week target setting, so nothing changes. The reset stays what it is wherever it describes the
usage counter; only the pacing reads the Aim.

    fate(goal, reset, now)     what a reading of the weekly reset means for a stored goal (the runner's
                               keepalive.week_goal_tick writes it): keep | moved | past_reset | ended
    check(...)                 the checks when it is set (ValueError with a plain sentence) -> the row, warnings
    promo_ends(...) / full_by(...)   the owner's day or time -> the goal

Nothing here reads a clock, the database or the usage meters.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any, Callable, Literal, Mapping, Optional, Union

from sprint import RESET_SLACK
from usage_stale import USAGE_STALE_AFTER

UTC = timezone.utc
WEEK = timedelta(days=7)
KINDS = ("promo_ends", "full_by")
UNITS = ("pct", "sessions")
FULL = 100.0

Phase = Literal["none", "before", "after"]
Fate = Literal["keep", "moved", "past_reset", "ended"]
Ratio = Union[float, Callable[[], float]]       # weekly % per session %, or what reads it (only asked for sessions)


@dataclass(frozen=True)
class Goal:
    """The stored row."""
    at: datetime
    kind: str
    reserve: float
    unit: str
    cycle_reset: datetime
    set_at: datetime


@dataclass(frozen=True)
class Aim:
    """What the pacing works toward. aim: the goal before it, else the weekly reset; top: the weekly % to fill to;
    reserve_pct: the weekly % kept free until the reset; phase: none (no goal) | before | after the goal; reset: the
    real weekly reset; goal: the goal's time (None without one)."""
    aim: datetime
    top: float
    reserve_pct: float
    phase: Phase
    reset: datetime
    goal: Optional[datetime] = None

    @property
    def active(self) -> bool:
        return self.phase != "none"

    @property
    def quota(self) -> float:
        """The weekly % the session windows left are counted to (100 without a reserve)."""
        return FULL - self.reserve_pct

    @property
    def held(self) -> float:
        """The reserve, when it is what ends the filling (the top is not the usual week target), else 0: the texts name
        it as the reason."""
        return self.reserve_pct if self.active and self.top >= self.quota else 0.0

    @property
    def limit(self) -> float:
        """The weekly % no run may pass: the top while a goal is stored, else the week itself."""
        return self.top if self.active else FULL

    @property
    def name(self) -> str:
        """What the aim is, for the decision texts."""
        return "goal" if self.phase == "before" else "weekly reset"

    def after(self) -> "Aim":
        """The same goal once its time has passed: on toward the reset, the reserve still kept (D-683)."""
        return replace(self, aim=self.reset, phase="after") if self.phase == "before" else self


# ---------------------------------------------------------------- its words

def time_words(at: datetime, tz: tzinfo) -> str:
    """The goal's time as the owner says it: "Sun 3.1. 24:00" (00:00 belongs to the day it ends), "Sun 3.1. 20:30"."""
    t = at.astimezone(tz)
    day_of, clock = (t.date() - timedelta(days=1), "24:00") if (t.hour, t.minute) == (0, 0) else (t.date(), f"{t:%H:%M}")
    return f"{day_of:%a} {day_of.day}.{day_of.month}. {clock}"


def finish_words(goal: Optional[datetime], tz: tzinfo) -> dict[str, str]:
    """What the last-stretch prompts call the time the week is filled by (prompts.SYSTEM_HELP): the weekly reset, or the
    goal while it is ahead (None: no goal, or it has passed)."""
    if goal is None:
        return {"finish": "the weekly reset", "finish_short": "the reset",
                "finish_why": "The weekly usage limit resets soon and the remaining quota would expire unused"}
    at = time_words(goal, tz)
    return {"finish": f"the date set for a full week ({at})", "finish_short": "that date",
            "finish_why": f"The owner wants this week's usage full by {at}, before the weekly reset, and that is soon"}


# ---------------------------------------------------------------- the stored row

def _ts(x: Any, what: str) -> datetime:
    try:
        t = x if isinstance(x, datetime) else datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{what} is not a time: {x!r}") from None
    if t.tzinfo is None:
        raise ValueError(f"{what} has no time zone: {x!r}")
    return t.astimezone(UTC)


def _minute(t: datetime) -> datetime:
    """A meter's reset time jitters by up to a second: to the nearest minute."""
    return (t.astimezone(UTC) + timedelta(seconds=30)).replace(second=0, microsecond=0)


def reset_time(x: Any) -> datetime:
    """A weekly reset as it is stored."""
    return _minute(_ts(x, "the weekly reset"))


def _num(x: Any, what: str) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or x != x or x in (float("inf"), float("-inf")):
        raise ValueError(f"{what} must be a number, got {x!r}")
    return float(x)


def parse(row: Optional[Mapping[str, Any]]) -> Optional[Goal]:
    """The stored row -> Goal, None without one. A damaged row is an error, never "no goal" (D-235: the reserve would
    be filled)."""
    if row is None:
        return None
    if not isinstance(row, Mapping) or row.get("kind") not in KINDS or row.get("unit") not in UNITS:
        raise ValueError(f"the stored week goal is damaged: {row!r}"[:300])
    return Goal(_ts(row.get("at"), "the stored goal"), str(row["kind"]), _num(row.get("reserve"), "the stored reserve"),
                str(row["unit"]), _ts(row.get("cycle_reset"), "the stored weekly reset"),
                _ts(row.get("set_at"), "the stored set time"))


def to_row(g: Goal) -> dict[str, Any]:
    return {"at": g.at.isoformat(), "kind": g.kind, "reserve": g.reserve, "unit": g.unit,
            "cycle_reset": g.cycle_reset.isoformat(), "set_at": g.set_at.isoformat()}


# ---------------------------------------------------------------- what it means now

def fate(goal: Goal, reset: Optional[datetime], now: datetime) -> Fate:
    """What the weekly reset read now (None: not known) means for the goal. keep: nothing changed; moved: the reset
    moved and the goal is still for this week (its new reset is to be stored); past_reset: the reset moved before the
    goal, which is then in the next week (cleared, with a notice); ended: its week is over. After the goal, a
    week that began since (an early reset) ends it too: the reserve was for the time until the reset."""
    if now >= goal.cycle_reset:
        return "ended"
    if reset is None or reset <= now or abs(_minute(reset) - goal.cycle_reset) <= RESET_SLACK:
        return "keep"
    if now >= goal.cycle_reset - RESET_SLACK:
        return "ended"                      # right at the stored reset: the next week's reading, not a move
    if goal.at >= _minute(reset):
        return "past_reset"
    return "ended" if goal.at <= min(now, _minute(reset) - WEEK) else "moved"


def reserve_pct(goal: Goal, ratio: Ratio) -> float:
    """The reserve in weekly %: a number of sessions follows the measured ratio at each decision (D-141), to a tenth."""
    if goal.unit == "pct" or not goal.reserve:
        return goal.reserve
    return min(round(goal.reserve * 100.0 * (ratio() if callable(ratio) else ratio), 1), FULL)


def resolve(goal: Optional[Goal], reset: datetime, now: datetime, ratio: Ratio, top: float) -> Aim:
    """The Aim at `now` in the week that resets at `reset`; top: the last_stretch_target_pct setting."""
    if goal is None or fate(goal, reset, now) not in ("keep", "moved"):
        return Aim(reset, float(top), 0.0, "none", reset)
    kept = reserve_pct(goal, ratio)
    before = now < goal.at < reset
    return Aim(goal.at if before else reset, min(float(top), FULL - kept), kept, "before" if before else "after",
               reset, goal.at)


# ---------------------------------------------------------------- setting it

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DAY_FORMS = "a date like 2027-01-04 or 4.1.2027, a weekday like Mon, today or tomorrow"


def day(text: str, today: date) -> date:
    """The owner's day: a date (2027-01-04, 4.1.2027, 4.1. = the next one), a weekday (the next one, today counts),
    today or tomorrow."""
    t = text.strip().lower()
    if t in ("today", "tomorrow"):
        return today + timedelta(days=int(t == "tomorrow"))
    if t in _DAYS or t in _DAY_NAMES:
        i = _DAYS.index(t[:3])
        return today + timedelta(days=(i - today.weekday()) % 7)
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
            return date.fromisoformat(t)
        m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})?", t)
        if m:
            d = date(int(m[3] or today.year), int(m[2]), int(m[1]))
            return d if m[3] or d >= today else d.replace(year=d.year + 1)
    except ValueError:
        raise ValueError(f"{text!r} is not a day in the calendar") from None
    raise ValueError(f"{text!r} is not a day: give {DAY_FORMS}")


def _local(d: date, t: time, tz: tzinfo) -> datetime:
    return datetime.combine(d, t, tz).astimezone(UTC)


def promo_ends(text: str, tz: tzinfo, now: datetime) -> datetime:
    """The day something ends (no time given) -> the goal: 00:00 of that day, midnight the day before."""
    return _local(day(text, now.astimezone(tz).date()), time(0), tz)


def full_by(text: str, tz: tzinfo, now: datetime) -> datetime:
    """"<day> <HH:MM>" -> the goal: that very time; 24:00 = 00:00 of the next day."""
    m = re.fullmatch(r"\s*(\S+)[ T]+(\d{1,2}):(\d{2})\s*", text)
    if m is None:
        raise ValueError(f"{text!r} is not a day and a time: give both, e.g. \"2027-01-03 24:00\" (the day: {DAY_FORMS})")
    d, h, mi = day(m[1], now.astimezone(tz).date()), int(m[2]), int(m[3])
    if (h, mi) == (24, 0):
        return _local(d + timedelta(days=1), time(0), tz)
    if h > 23 or mi > 59:
        raise ValueError(f"{m[2]}:{m[3]} is not a time of the day (00:00 to 24:00)")
    at = _local(d, time(h, mi), tz)
    if at.astimezone(tz).replace(tzinfo=None) != datetime.combine(d, time(h, mi)):
        raise ValueError(f"{m[2]}:{m[3]} doesn't exist on {d.isoformat()}: the clocks go forward then")
    return at


def check(*, at: Any, kind: Any, reserve: Any, unit: Any, weekly_reset: Any, week_pct: Any, read_at: Any, ratio: Any,
          top: float, now: datetime) -> tuple[Goal, list[str]]:
    """The checks at set time -> the goal to store and what the owner should know about it. week_pct, weekly_reset,
    read_at: the usage reading it is set on (never set blind, D-235); ratio: needed for a reserve in sessions."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if unit not in UNITS:
        raise ValueError(f"unit must be one of {', '.join(UNITS)}")
    kept = _num(0 if reserve is None else reserve, "the reserve")
    if kept < 0:
        raise ValueError("the reserve can't be below 0")
    if week_pct is None or weekly_reset is None or read_at is None:
        raise ValueError("the usage doesn't show how full the week is or when it resets, and a goal needs both")
    goal_at, reset, read = _ts(at, "the goal"), reset_time(weekly_reset), _ts(read_at, "the reading's time")
    pct = _num(week_pct, "the weekly usage")
    if now - read > USAGE_STALE_AFTER or reset <= now:
        raise ValueError("the usage reading is too old to set a goal on: read the usage again first")
    if goal_at <= now:
        raise ValueError("the week can't be full by a time that has already passed")
    if goal_at >= reset:
        raise ValueError("the week resets before that time: a goal can only be set for the running week")
    g = Goal(goal_at, str(kind), kept, str(unit), reset, now.astimezone(UTC).replace(microsecond=0))
    if unit == "sessions" and kept and ratio is None:
        raise ValueError("a reserve in sessions needs the measured cost of a session")
    held = kept if unit == "pct" else kept * 100.0 * _num(ratio if kept else 0, "the measured cost of a session")
    if held >= FULL:
        raise ValueError(f"the reserve must be less than the whole week (it is {held:.0f}%)")
    to = min(float(top), FULL - held)
    warn = []
    if pct >= to:
        warn.append(f"The week is already at {pct:.0f}%, and with this goal it is filled to {to:.0f}% at most: no run "
                    f"starts before the weekly reset" + (", so that the reserve stays free." if held else "."))
    return g, warn
