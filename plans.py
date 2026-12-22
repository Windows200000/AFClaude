#!/usr/bin/env python3
"""plans.py: the per-plan defaults of the Claude subscription plan the setup asks for (phase 5d X3, D-229;
docs/dashboard_design/10_deployment.md §10.4).

Defaults only, every one also overridable; a value measured over the runs replaces the plan's (limit_ratio.py,
the usage samples) wherever one exists. The setup stores the plan (setting `claude_plan`) and shows these numbers;
nothing here is a promise of what Anthropic sells: a number that is not known for a plan is None, which means "no
plan default: the code's own default applies until runs are measured".
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

UNSET = "unset"


@dataclass(frozen=True)
class PlanDefaults:
    label: str
    weekly_limit: Optional[bool]        # does the plan have a weekly limit on top of the session limit (None: not known)
    session_hours: float                # length of one session-limit window
    models: tuple[str, ...]             # the models a task-manager / subagent may use, best first
    note: str = ""


PLANS: dict[str, PlanDefaults] = {
    "free": PlanDefaults("Free", None, 5.0, ("haiku", "sonnet"), "Claude Code is not part of the free plan; kept for completeness"),
    "pro": PlanDefaults("Pro", True, 5.0, ("sonnet", "haiku")),
    "max_5x": PlanDefaults("Max 5x", True, 5.0, ("opus", "sonnet", "haiku")),
    "max_20x": PlanDefaults("Max 20x", True, 5.0, ("opus", "sonnet", "haiku")),
    "team": PlanDefaults("Team (standard or premium seat)", True, 5.0, ("opus", "sonnet", "haiku"),
                         "the seat type (standard or premium) is not told apart yet"),
    "enterprise": PlanDefaults("Enterprise", None, 5.0, ("opus", "sonnet", "haiku")),
    "api": PlanDefaults("API (pay per use)", False, 5.0, ("opus", "sonnet", "haiku"),
                        "no subscription limits: the usage numbers AFClaude plans with do not exist"),
}
CHOICES = tuple(PLANS)


def defaults(plan: str) -> PlanDefaults:
    """The defaults of `plan`; ValueError for `unset` (not a plan) or an unknown name."""
    if plan == UNSET:
        raise ValueError("the plan is not answered yet: choose one of " + ", ".join(CHOICES))
    try:
        return PLANS[plan]
    except KeyError:
        raise ValueError(f"unknown Claude plan {plan!r}: one of {', '.join(CHOICES)}") from None


def describe(plan: str) -> str:
    d = defaults(plan)
    weekly = {True: "a weekly limit", False: "no weekly limit", None: "weekly limit not known"}[d.weekly_limit]
    return (f"{d.label}: {weekly}, {d.session_hours:g}-hour sessions, models {', '.join(d.models)}"
            + (f" ({d.note})" if d.note else "") + "; measured values replace these as runs come in")
