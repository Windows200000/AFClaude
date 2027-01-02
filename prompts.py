#!/usr/bin/env python3
"""
prompts.py: the prompt registry (design §7.6, phase 4a; docs/phase4_plan.md P1 + P2).

Every prompt AFClaude sends is a file prompts/<name>.md (the defaults ship with the code, D-169;
`store.py import-prompts` copies them into prompt_defaults at each deploy, D-227). This module
knows each of them:

  - PROMPTS: one entry per file: the variables the sender fills (`system`: the session, the
    reason, the date, ...), the per-project variables it uses (`project`), who sends it. test_prompts
    pins the registry to the files (every file registered, the placeholder sets equal).
  - default(name): the file's text, the one loader every sender uses (keepalive.load_prompt,
    nightly_tasks, inbox, usage_sampler). An unregistered name is UnknownPrompt.
  - render(name, project_values, **system): strict str.format: exactly the declared system
    variables (a missing or an unknown one is a ValueError, D-235), the project ones from
    project_values or their declared default.

Project scope (D-193, D-197): prompts are system-wide (an override is keyed by name only, owner
only); a project only fills the variables PROJECT_VARS declares. Its values are rows of
store.prompt_vars, written through actions.py (prompt_var.set / prompt_var.reset, audited; owner
only until the roles of phase 5a give it to the project's managers and editors). Two prompts use
them: manager.md (P5: where the progress notes are) and manager_project.md (P3), the task-manager rules
of every project: a few words (the goal list's,
the progress notes' and the questions' place) and whole lines (the public-repo rule, the worktree rule, a note, the docs
rule, the deploy rule; an empty one leaves no line). A session's text is built from its project's
values: keepalive.session_message(repo=...) reads them (project_values_at), the SessionStart hook
reads AFClaude's own.

Migrate step: `prompts.py migrate` writes the seed values (CHECKOUT_SEED: the lines AFClaude's own
rules had before P3) for the project at this checkout's path, each only where that project has
never had a row for it, and moves a value that still equals the previous seed (OLD_CHECKOUT_SEED:
the questions moved into the DB, phase 4b Q3) to the new one (a value someone set or reset is never
overwritten). Idempotent and audited (prompt_var.migrate); a project-less checkout has nothing to seed.

Bundles (P2, §3.2): one session kind of message is more than one prompt -- a head prompt, the
sender's own free-text insert (a hand-off, a pacing line, held/noted inbox messages, the due
nightly tasks -- whichever the kind carries), and, for a session message, the standing-rule tail
(the SessionStart hook's one-line pointer if the session already has the rules, D-225; otherwise
the rules themselves; just guard_respect for a neutral, non-manager message). BUNDLES names every
kind once (F8's view, D-111); `bundle(kind, ...)` renders it -- flat (one tmux line) or not, per
the bundle, not per prompt (a prompt like manager.md is sent both ways in different bundles, so
P1's per-prompt `flat` was the wrong place for it and is gone). `session_message`, `standing_rules`,
`usage_review.run_once` and `nightly_tasks.brief` are calls into it now.

    python3 prompts.py list                         # every prompt, its variables and senders
    python3 prompts.py show NAME                    # the default text
    python3 prompts.py render NAME [--project P] [--set KEY=VALUE ...]
    python3 prompts.py bundles                       # every bundle kind and its parts
    python3 prompts.py bundle KIND [--project P] [--set KEY=VALUE ...] [--insert TEXT]
                                   [--hooked] [--no-manager]
    python3 prompts.py vars [--project P]           # the project variables and their values
    python3 prompts.py set-var PROJECT NAME VALUE | reset-var PROJECT NAME
    python3 prompts.py override list | diff NAME | set NAME FILE | reset NAME   # the owner's edits (P4)
    python3 prompts.py migrate [--dry-run] [--deploy]

Overrides (P4, D-193, D-169): the DB's prompt_overrides holds the owner's edit of a prompt (one per
prompt, system-wide; the default stays the file). text(name) = override > default is what every
sender sends: render / bundle / keepalive.load_prompt / nightly_tasks / inbox / usage_sampler all go
through it, and read the DB on every send, so a DB error fails the send (D-235) and a reset takes
effect at once. prompt.set (actions.py) validates the body against the registry (the prompt's
system + project variables) and test-renders it in the prompt and every bundle that uses it
(try_render) before it writes. An override that no longer fits (the default changed its variables:
base_outdated) is a StaleOverride error at the send, never a text with missing variables; one whose
default only changed in wording is used and flagged (override_status, `override list|diff`, MCP
afclaude_prompts). The SessionStart hook still never fails a session start: its fallback text applies.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import re
import sqlite3
import string
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import timezone
from typing import TYPE_CHECKING, Any, Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import host  # noqa: E402  (repo_dir: the host path of this checkout)
if TYPE_CHECKING:
    import store   # the DB parts import it when called: the senders' import stays file-only

PROMPTS_DIR = os.path.join(HERE, "prompts")


@dataclass(frozen=True)
class Prompt:
    system: tuple[str, ...] = ()     # filled by the sender
    project: tuple[str, ...] = ()    # PROJECT_VARS names: the project's values
    used_by: str = ""                # who sends it (F8 shows it, D-111)
    derived: tuple[str, ...] = ()    # DERIVED names: filled by code from the settings when the prompt is rendered, never by a sender
    optional: tuple[str, ...] = ()   # those of `system` an override may leave out: they came later, an older edit goes on (D-227)
    # what the Prompts page shows, in plain words (LABELS fills them; never part of what is sent)
    moment: str = ""                 # one of MOMENTS
    name: str = ""
    what: str = ""
    gets: tuple[str, ...] = ()       # who is given the text


@dataclass(frozen=True)
class ProjectVar:
    help: str
    default: str = ""                # a project without a value gets this (part of the registry)
    max_len: int = 500


PROMPTS: dict[str, Prompt] = {
    "continue": Prompt(("progress", "reason"), used_by="keepalive start / slot; dispatcher stall continue"),
    "fillup": Prompt(("progress", "reason", "remaining", "reset"), used_by="keepalive fill-up run"),
    "last_mile": Prompt(("finish_short", "finish_why", "last_stretch_target_pct", "progress", "reason"),
                        used_by="keepalive last-stretch slot", optional=("finish_short", "finish_why")),
    "run_sprint": Prompt(("progress", "reason"), used_by="keepalive sprint job: a sprint's start (D-403)"),
    "sprint_resume": Prompt(("progress", "reason"), used_by="keepalive sprint job: after a session reset (D-403)"),
    "prompt_refused": Prompt((), used_by="permission_prompt.watch_pane: a permission prompt was refused from outside (D-424)"),
    "sprint_ping": Prompt(("line",), used_by="keepalive sprint job: the keep-warm ping (D-309/D-403)"),
    "sprint_week_full": Prompt(("line",), used_by="keepalive sprint job: waiting for the owner's extra reset (D-404)"),
    "sprint_end": Prompt(("line",), used_by="keepalive sprint job: the sprint is over (D-404)"),
    "run_pace": Prompt(("end", "last_hour"), used_by="keepalive.run_pace_text, inserted in every start"),
    "run_chain": Prompt(("next", "until"), used_by="keepalive.run_pace_text, a chained start"),
    "run_last_stretch": Prompt(("aim_min", "finish", "finish_short", "pace", "target"), optional=("finish", "finish_short"),
                               used_by="keepalive.run_pace_text, a start in the last stretch"),
    # D-698: the pace watch's line (keepalive.pace_watch_tick); a hook adds it to the session's turn, once, or it wakes it
    "pace_early": Prompt(("numbers",), used_by="keepalive.pace_watch_tick: a run on track to fill too early (D-698)"),
    "pace_short": Prompt(("numbers",), used_by="keepalive.pace_watch_tick: a run on track not to fill (D-698)"),
    "pace_near": Prompt(("fill", "numbers"), used_by="keepalive.pace_watch_tick: a run near its target (D-698, D-478)"),
    "pace_reached": Prompt(("fill", "numbers", "over"), used_by="keepalive.pace_watch_tick: a run at its target (D-698)"),
    "pace_fill": Prompt(("end", "final", "numbers"), used_by="keepalive.pace_watch_tick: the fill-up before the reset (D-412)"),
    "chat_run_pace": Prompt(("pace", "reason", "started"), used_by="keepalive.note_chat_run: a chat has become a run (D-417); "
                            "the UserPromptSubmit hook adds it to the session's next prompt, once"),
    "report_progress": Prompt(("goals", "last_progress", "stages"), used_by="the UserPromptSubmit hook: a subagent's report "
                              "reached the task-manager (D-441)"),
    "session_end_save": Prompt(("categories", "session", "tasks", "why"), used_by="keepalive save prompt before the /clear (D-328)"),
    "session_end_save_categories": Prompt(used_by="keepalive, inside session_end_save for a project whose sessions get "
                                                  "the start list of decisions (D-705)"),
    "session_end_save_retry": Prompt(("newest", "session", "tasks"),
                                     used_by="keepalive: the save prompt re-sent once after a reply without a hand-off"),
    "session_end_save_refresh": Prompt(("handoff", "session", "tasks", "what"),
                                       used_by="keepalive: the hand-off asked for again when new input reached the "
                                               "session after it, before /clear (D-307)"),
    "compact": Prompt(used_by="unused since D-328 (hand-off + /clear, no /compact): kept as the override tests' "
                                "example prompt; remove it with them"),
    "compact_resume": Prompt(("compaction", "handoff", "progress", "tasks", "when"),
                             used_by="keepalive, inside compact_after(_run): the hand-off after the /clear"),
    "compact_after": Prompt(("resume",), used_by="keepalive message after a hand-off + /clear (D-328)"),
    "compact_after_waiting": Prompt(("resume",), used_by="the same while something set for later is open and no run is going (D-417)"),
    "compact_after_run": Prompt(("budget", "pace", "reason", "resume", "started", "threshold"),
                                used_by="keepalive message after a mid-run hand-off + /clear (D-307/D-328): the run goes on"),
    "compact_after_chat_run": Prompt(("pace", "reason", "resume", "started", "threshold"),
                                     used_by="keepalive message after a mid-run hand-off + /clear of a run started in "
                                             "chat (D-417): the run goes on, no budget"),
    "project_start": Prompt(("desc", "slug", "title"), used_by="unused since keepalive --work-on was retired (3b S5); S6 removes it"),
    "manager_first_start": Prompt(("desc", "path", "progress", "project"),
                                  used_by="keepalive.create_task_manager: a project's first start (3b S4, D-281)"),
    "first_start_desc_ref": Prompt(("command", "size"),
                                   used_by="keepalive.first_start_message: a first start whose project description does not fit the line (D-374)"),
    "run_project": Prompt(("project",), used_by="keepalive start / slot / fill-up: the project's name (D-301)"),
    "continue_foreign": Prompt(("context", "reason"), used_by="dispatcher: the user's own stalled session"),
    "task_start": Prompt(("description", "id", "project", "qa", "title"), used_by="unused since D-205"),
    "guard_respect": Prompt(used_by="standing rule: every session message, the hook part afclaude"),
    "manager": Prompt((), ("progress_location",),
                      used_by="standing rule: task-manager sessions, the hook part manager"),
    "manager_project": Prompt(("afclaude_dir", "session_stop_pct", "tools"),
                              ("goals_location", "progress_location", "questions_location", "public_repo_rule", "worktree_rule",
                               "project_notes", "docs_rule", "deploy_rule"),
                              used_by="standing rule: the project's own rules after manager.md (D-197); the "
                                      "hook part afclaude for AFClaude itself"),
    "afk_rules": Prompt(used_by="standing rule: unattended runs, the hook part afclaude"),
    "session_rules": Prompt(("part", "what"), used_by="SessionStart hook header (keepalive --session-rules)"),
    "rules_pointer": Prompt(used_by="session messages to a hooked session (D-225)"),
    "rules_command": Prompt(("rules_command",), used_by="session messages to a session outside the repo root: the "
                            "command that prints its standing rules (D-225, tmux line budget)"),
    "usage_review": Prompt(("date", "since"), derived=("memo_dir",), used_by="monthly nightly task brief; one-off usage review"),
    "stage_eta_review": Prompt(("date",), used_by="monthly nightly task brief"),
    "stage_eta_review_once": Prompt(("date", "report"), used_by="one-off ETA review; nightly task brief"),
    "stage_eta_review_once_after_usage": Prompt(("report",), used_by="the chained one-off ETA review"),
    "stage_eta_review_rerun": Prompt(used_by="nightly task brief (the ETA review re-run)"),
    "compaction_handoff_review": Prompt(("date", "report"), used_by="one-off compaction vs. hand-off review "
                                        "(D-305); nightly task brief"),
    "inbox_triage": Prompt(("text",), used_by="inbox_worker Haiku triage"),
    "inbox_now": Prompt(("at", "id", "notes", "reader", "text", "writer"), optional=("reader", "writer"),
                        used_by="inbox_worker: a 'now' message"),
    "inbox_decision_change": Prompt(("decision", "id", "title", "writer"), optional=("title", "writer"),
                                    used_by="inbox.decision_about: a message written under a decision"),
    "inbox_decision_new": Prompt(("id", "project", "where", "writer"), optional=("where", "writer"),
                                 used_by="inbox.decision_about: a new decision written on the Decisions page"),
    "inbox_notes": Prompt(("notes", "writers"), optional=("writers",), used_by="inbox notes inserted in the next message"),
    "inbox_held": Prompt(("held", "reader", "writers"), optional=("reader", "writers"),
                         used_by="held inbox messages inserted in a start"),
    "proposal_notice": Prompt(("at", "id", "notes", "text"),
                              used_by="inbox_worker: an agent's proposal notice to a running task-manager (5a A5)"),
    "proposal_held": Prompt(("notices",), used_by="waiting proposal notices inserted in a start (5a A5, D-194)"),
    "nightly_tasks_due": Prompt(("tasks",), used_by="a night start's continue (nightly_tasks.start_insert)"),
    "proposals_postponed": Prompt(("postponed", "tools"), used_by="a continue's insert naming the postponed "
                                  "agent proposals (delivery.postponed_insert, phase 5a A5)"),
    "refusals_open": Prompt(("refused", "tools"), used_by="a run's first message, naming the refused permission prompts "
                            "without a permanent way (permission_log.open_insert, D-425)"),
    "nightly_task": Prompt(("name", "report", "title"), used_by="head of a nightly task brief"),
    "decision_compaction": Prompt((), used_by="the agent that tidies up the decisions: `tasks.py decision compact brief` (D-706)"),
    "usage_haiku": Prompt(("gaps", "n", "name", "prompts", "totals"), used_by="usage_sampler Haiku judge"),
}

# The Prompts page's words (S14): (moment, name, one line, who gets it). Plain words: no file names, ids or code names.
MOMENTS: tuple[str, ...] = ("start", "go_on", "end", "messages", "reviews", "rules")
_RUN, _START, _STALL = "A task-manager going on", "A new start on a project", "A chat of your own that had stopped"
_SAVE, _AFTER = "A chat that is about to be cleared", "A chat that was just cleared"
_SPRINT, _HELPER, _NIGHT = "A run that fills the week as fast as it can", "A small helper that sorts or judges", "The Claude doing a nightly task"
_ALL, _OLD = (_RUN, _START, _AFTER), ("Nothing: it is no longer used",)
LABELS: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "continue": ("go_on", "Carry on", "Sends Claude back to work when there is room again.", (_RUN, _STALL)),
    "fillup": ("go_on", "One more go before the session resets", "Asks for small work when a session still has room.", (_RUN,)),
    "last_mile": ("go_on", "The last stretch of the week", "Gets Claude to use the rest of the week before it resets.", (_RUN,)),
    "run_sprint": ("start", "Start of a sprint", "Starts a run that works as fast as it can.", (_SPRINT,)),
    "sprint_resume": ("go_on", "Sprint after a reset", "Gets a sprint going again once the session has reset.", (_SPRINT,)),
    "prompt_refused": ("go_on", "A refused question", "Tells Claude that something needing your approval was turned down.", (_RUN,)),
    "sprint_ping": ("go_on", "Sprint check-in", "A short note that keeps a waiting sprint awake.", (_SPRINT,)),
    "sprint_week_full": ("go_on", "Sprint with a full week", "Tells a sprint that the week is used up and to wait.", (_SPRINT,)),
    "sprint_end": ("end", "Sprint over", "Ends a sprint and says why.", (_SPRINT,)),
    "run_pace": ("start", "How fast to work", "Says by when the session should be used.", (_RUN, _START)),
    "run_chain": ("start", "A run that goes on", "Says that the next start continues this run.", (_RUN, _START)),
    "run_last_stretch": ("start", "Start in the last stretch", "Says what to reach before the week resets.", (_RUN, _START)),
    "pace_early": ("go_on", "Too fast", "Warns that the session will be full too early.", (_RUN,)),
    "pace_short": ("go_on", "Too slow", "Warns that the session will not be used up.", (_RUN,)),
    "pace_near": ("go_on", "Nearly full", "Says that the target is close.", (_RUN,)),
    "pace_reached": ("go_on", "Target reached", "Says that the session is as full as it should be.", (_RUN,)),
    "pace_fill": ("go_on", "Fill the session up", "Asks to use the rest just before the reset.", (_RUN,)),
    "chat_run_pace": ("go_on", "A chat became a run", "Says that a chat now works on its own, and how fast.", (_RUN,)),
    "report_progress": ("go_on", "A helper has reported", "Reminds Claude to keep goals and progress up to date.", (_RUN,)),
    "session_end_save": ("end", "Save your notes", "Asks for notes before a chat is cleared.", (_SAVE,)),
    "session_end_save_categories": ("end", "Name the decisions used", "An extra line that asks which kinds of decisions the chat worked on.", (_SAVE,)),
    "session_end_save_retry": ("end", "Ask for the notes again", "Used when the first answer held no notes.", (_SAVE,)),
    "session_end_save_refresh": ("end", "Bring the notes up to date", "Used when something arrived after the notes were saved.", (_SAVE,)),
    "compact": ("end", "Shorten the chat", "An old way of making room, kept for checks only.", _OLD),
    "compact_resume": ("go_on", "After a cleared chat", "Hands the notes back to a fresh chat.", (_AFTER,)),
    "compact_after": ("go_on", "Fresh chat", "Starts a cleared chat off with its notes.", (_AFTER,)),
    "compact_after_waiting": ("go_on", "Fresh chat that waits", "The same when something set for later is still open.", (_AFTER,)),
    "compact_after_run": ("go_on", "Fresh chat during a run", "Tells a cleared chat that the run goes on.", (_AFTER,)),
    "compact_after_chat_run": ("go_on", "Fresh chat during your own run", "The same for a run you started in a chat.", (_AFTER,)),
    "project_start": ("start", "New project, old way", "An earlier text for starting a project.", _OLD),
    "manager_first_start": ("start", "First start of a project", "Gets Claude going on a project it has not seen.", (_START,)),
    "first_start_desc_ref": ("start", "A long project description", "Says where to read a description too long to send along.", (_START,)),
    "run_project": ("start", "Which project", "Names the project a run is for.", (_RUN, _START)),
    "continue_foreign": ("go_on", "Carry on your own chat", "Sends one of your own stopped chats on its way.", (_STALL,)),
    "task_start": ("start", "Start of one task", "An earlier text for starting a single task.", _OLD),
    "guard_respect": ("rules", "Respect the safety checks", "Keeps Claude from working around a refusal.", (_RUN, _START, _STALL, _AFTER)),
    "manager": ("rules", "Rules of a task-manager", "How the Claude that runs a project has to work.", _ALL),
    "manager_project": ("rules", "Rules of the project", "The project's own rules, added to those of every task-manager.", _ALL),
    "afk_rules": ("rules", "Rules while you are away", "What Claude keeps to when nobody is watching.", _ALL),
    "session_rules": ("rules", "Heading of the rules", "Says which part of the rules follows.", _ALL),
    "rules_pointer": ("rules", "Reminder of the rules", "Points a chat to rules it already has.", (_RUN, _AFTER)),
    "rules_command": ("rules", "Where to read the rules", "Says how a chat elsewhere gets its rules.", (_RUN, _AFTER)),
    "usage_review": ("reviews", "Look back at usage", "Asks how the usage could have been spent better.", (_NIGHT,)),
    "stage_eta_review": ("reviews", "Check the time estimates", "Asks how well the guesses for finishing times held.", (_NIGHT,)),
    "stage_eta_review_once": ("reviews", "One check of the estimates", "The same, done once.", (_NIGHT,)),
    "stage_eta_review_once_after_usage": ("reviews", "Estimates after the usage look", "Takes the findings on usage into the check.", (_NIGHT,)),
    "stage_eta_review_rerun": ("reviews", "Estimates checked again", "Asks for the check to be done once more.", (_NIGHT,)),
    "compaction_handoff_review": ("reviews", "Look back at clearing chats", "Compares the two ways of making room in a long chat.", (_NIGHT,)),
    "inbox_triage": ("messages", "Sorting your message", "Decides whether a message can wait.", (_HELPER,)),
    "inbox_now": ("messages", "A message to read at once", "Delivers what you wrote that can't wait.", (_RUN,)),
    "inbox_decision_change": ("messages", "A change to a decision", "Tells Claude what to do with what you wrote under a decision.", (_RUN, _START)),
    "inbox_decision_new": ("messages", "A new decision", "Tells Claude how to record a decision you wrote on the Decisions page.", (_RUN, _START)),
    "inbox_notes": ("messages", "Messages for later", "Delivers what you wrote that could wait.", (_RUN, _START)),
    "inbox_held": ("messages", "Messages that waited for a start", "Delivers what was kept back until Claude started.", (_RUN, _START)),
    "proposal_notice": ("messages", "A proposal has arrived", "Tells a running task-manager that a helper suggests something.", (_RUN,)),
    "proposal_held": ("messages", "Proposals that waited", "Hands over suggestions that arrived while nothing ran.", (_RUN, _START)),
    "nightly_tasks_due": ("start", "Tasks due tonight", "Adds the tasks set for tonight to a start.", (_RUN, _START)),
    "proposals_postponed": ("messages", "Proposals put off", "Reminds of suggestions that were put off.", (_RUN,)),
    "refusals_open": ("messages", "Refused requests", "Lists what was turned down and still needs a way.", (_RUN, _START)),
    "nightly_task": ("reviews", "Heading of a nightly task", "The first lines of what a nightly task is told.", (_NIGHT,)),
    "decision_compaction": ("reviews", "Tidy up the decisions", "Asks Claude to merge and shorten the decisions.", ("A helper that tidies up",)),
    "usage_haiku": ("reviews", "Judge the usage", "Has a small helper weigh what the usage went into.", (_HELPER,)),
}
for _key, (_moment, _name, _what, _gets) in LABELS.items():
    PROMPTS[_key] = replace(PROMPTS[_key], moment=_moment, name=_name, what=_what, gets=_gets)


# D-615: what every {placeholder} stands for, with a made-up example, as the Prompts page says it (the page's copy,
# dashboard/web/src/views/promptVariables.ts, is generated from this by `python -m dashboard.codegen`).
@dataclass(frozen=True)
class Var:
    what: str
    sample: str                          # a system one: an example; a project one: what stands there without a value
    example: Optional[str] = None        # an example where `sample` is not one: a project's value
    only_in: Mapping[str, "Var"] = field(default_factory=dict)   # the prompts where the name means something else


VARIABLES: dict[str, Var] = {
    "afclaude_dir": Var("The folder on the server where AFClaude's own programs are", "/srv/afclaude"),
    "aim_min": Var("How many minutes before the weekly usage reset the target should be reached", "30"),
    "at": Var("When the message was written",
        "14 May, 09:05",
        only_in={
        "proposal_notice": Var("When the agent's proposal arrived", "14 May, 09:05")}),
    "budget": Var("What this run may use of the weekly limit", "budget for this run: 12% of the week"),
    "categories": Var("A whole line that has the chat name the kinds of decisions it worked on; left out without them",
        "Name the decision categories you touched."),
    "command": Var("The command that prints the project's whole description", "python3 tasks.py project show Recipes"),
    "compaction": Var("How and when the chat was cleared", "cleared after a hand-off (done at 21:26)"),
    "context": Var("Room for extra words when a chat of your own is continued; nothing is put there today",
        "The export is half done."),
    "date": Var("The day the review is for", "2027-05-01"),
    "deploy_rule": Var("A whole line on how the project is put live; left out if the project says nothing",
        "",
        example="- To put it live, run `make publish`."),
    "decision": Var("The number of the decision you wrote under", "D-012"),
    "desc": Var("The project's description, as you wrote it", "A site that keeps our family recipes."),
    "docs_rule": Var("A whole line on how the project's documents are read and written",
        "- The project's documents are in AFClaude: read and write them with its tool.",
        example="- The documents are in the folder `docs`."),
    "end": Var("The time of day this session window ends", "01:30"),
    "finish": Var("By when the week is to be full", "the weekly reset"),
    "finish_short": Var("The same in short, for a second mention", "the reset"),
    "finish_why": Var("Why the week is filled now, the start of a sentence",
        "The weekly usage limit resets soon and the remaining quota would expire unused"),
    "fill": Var("A sentence on when the last fill-up begins; empty when none is to come",
        " AFClaude tells you when the fill-up to 99% begins (about 03:20)."),
    "final": Var("How full the session window is filled at the very end, in percent", "99"),
    "gaps": Var("How much Claude wrote between your messages, per model", "1. 2400 tokens, one model"),
    "goals": Var("How long ago the project's goal list was last changed", "2 days ago"),
    "goals_location": Var("Where the project's goal list is", "the project's goals document", example="GOALS.md"),
    "handoff": Var("The notes saved before the chat was cleared",
        "Done: the form. Next: its tests.",
        only_in={
        "session_end_save_refresh": Var("The number of the notes that are out of date", "#12")}),
    "held": Var("Messages of yours that waited for this start, word for word", "Please start with the phone layout."),
    "id": Var("The number of your message",
        "41",
        only_in={
        "proposal_notice": Var("The number of the proposal's message", "41"),
        "inbox_decision_change": Var("The number of your message", "41"),
        "inbox_decision_new": Var("The number of your message", "41"),
        "task_start": Var("The number of the task", "17")}),
    "last_hour": Var("The time the last hour of the session window starts", "00:30"),
    "last_progress": Var("How long ago the last progress note was written", "40 minutes ago"),
    "last_stretch_target_pct": Var("The share of the weekly limit to reach before its reset", "99"),
    "line": Var("The sprint's state in one line",
        "session 40%, week 62%, two helpers at work",
        only_in={
        "sprint_end": Var("Why the sprint is over", "the week is full")}),
    "memo_dir": Var("The folder for the note that tells you a review is unread", "/srv/afclaude/memory/"),
    "n": Var("How many of your latest messages are looked at", "10"),
    "name": Var("The name of the chat being looked at",
        "Recipe search",
        only_in={
        "nightly_task": Var("The short name of the task for the night", "monthly-review")}),
    "newest": Var("The newest notes there are, all older than the request to save", "#11"),
    "next": Var("The time of the next start, which continues this run", "06:30"),
    "notes": Var("Your messages that could wait, added at the end",
        "Also: the logo can stay.",
        only_in={
        "proposal_notice": Var("Your waiting messages, added at the end", "Also: the logo can stay.")}),
    "notices": Var("Proposals of agents that wait for review", "P-7: add a task for the backup test."),
    "numbers": Var("How fast the run is going and how fast it should, in one phrase",
        "session 62% of 95%, until 04:00; needs 11 session %/h, runs at 14"),
    "over": Var("A warning when the running helpers will go past the target; empty otherwise",
        " The running workers would fill the session window: have them commit and stop in time."),
    "pace": Var("How fast to work so that the window is used well, as a sentence",
        "Work so that the session is used by 01:30."),
    "part": Var("Which of the two parts of the standing rules this is", "1"),
    "path": Var("The project's folder on the server", "/srv/projects/recipes"),
    "postponed": Var("Agent proposals you put off, to decide now", "P-4 (rename the start page)"),
    "progress": Var("The file with the project's progress notes",
        "/srv/projects/recipes/PROGRESS.md",
        only_in={
        "manager_first_start": Var("Where the new project keeps its progress notes", "/srv/projects/recipes/PROGRESS.md")}),
    "progress_location": Var("Where the project's progress notes are", "the project's progress document", example="PROGRESS.md"),
    "project": Var("The project's name", "Recipes",
        only_in={
        "inbox_decision_new": Var("What the command takes to name the project: its name in quotes, or none for all "
                                  "projects", "\"Recipes\"")}),
    "project_notes": Var("A whole line of your own for the project's task-manager; left out if empty",
        "",
        example="- Keep the pages quick on a phone."),
    "prompts": Var("Your latest messages in that chat, oldest first", "“why does the search find nothing?”"),
    "public_repo_rule": Var("A whole line with the rules for a public code store; left out if it is not public",
        "",
        example="- The code is public: no names, passwords or addresses in it."),
    "questions_location": Var("Where the project's open questions for you are",
        "the project's open questions in AFClaude",
        example="QUESTIONS.md"),
    "reader": Var("Who reads the answer on the dashboard, as it stands in the middle of a sentence", "the owner",
        only_in={"inbox_held": Var("Who reads the answers: the owner, or whoever wrote each message", "the owner")}),
    "reason": Var("Why AFClaude started or went on", "there is room left in this session"),
    "refused": Var("Commands that were refused because they would have asked for permission",
        "#3 writing outside the folder (2x)"),
    "remaining": Var("How much of the session is left, in percent", "35"),
    "report": Var("The name of the document the report goes into",
        "review:2027-05-01",
        only_in={
        "stage_eta_review_once_after_usage": Var("The document with the usage review's findings", "review:2027-05-01")}),
    "reset": Var("When the session's usage starts again", "14:00"),
    "resume": Var("The text that hands a cleared chat its notes", "This session was cleared. Your notes: …"),
    "rules_command": Var("The command that prints the standing rules for this folder",
        "python3 /srv/afclaude/keepalive.py --session-rules"),
    "session": Var("The chat's own identifier", "3f2a9c41-0000-4000-8000-000000000000"),
    "session_stop_pct": Var("How full a session may get, in percent", "95"),
    "since": Var("The day the collected data begins", "2027-04-01"),
    "size": Var("How big the project's description is, in bytes", "1800"),
    "slug": Var("The name of the project's folder", "recipes"),
    "stages": Var("The phases that are being worked on", "Search (2 of 5 steps)"),
    "started": Var("When this run began", "Tue 21:19"),
    "target": Var("The share of the weekly limit to reach just before its reset", "99"),
    "tasks": Var("The AFClaude program that keeps tasks and notes, with its path",
        "/srv/afclaude/tasks.py",
        only_in={
        "nightly_tasks_due": Var("The tasks that are due this night, each with its report",
            "monthly-review (Usage review; report review:2027-05-01)")}),
    "text": Var("What you wrote, on one line",
        "Please start with the phone layout.",
        only_in={
        "proposal_notice": Var("What the agent proposes", "add a task for the backup test"),
        "inbox_triage": Var("The message that is being sorted", "when will the search be ready?")}),
    "threshold": Var("The size of the chat, in tokens, above which it is cleared", "180000"),
    "title": Var("The project's title",
        "Recipes",
        only_in={
        "nightly_task": Var("The title of the task for the night", "Usage review"),
        "inbox_decision_change": Var("The title of the decision", "Amounts are metric"),
        "task_start": Var("The title of the task", "Add a search box")}),
    "tools": Var("The folder of AFClaude's programs, written before their names", "/srv/afclaude/"),
    "totals": Var("All usage since the last look, per model", "one model: 120000 tokens"),
    "until": Var("The earliest time this run should stop, an hour into the next window", "07:30"),
    "what": Var("Which rules this part holds",
        "the task-manager rules",
        only_in={
        "session_end_save_refresh": Var("What reached the chat after the notes were saved", "a message of yours (from 21:40)")}),
    "when": Var("At which moment the chat was cleared", "right after the run ended"),
    "why": Var("Why the notes are asked for now", "the run is over"),
    "worktree_rule": Var("A whole line naming the files that are changed only in a separate copy; left out if none",
        "",
        example="- Change the live files only in a separate copy."),
    "description": Var("The task's description", "A box on the start page that searches the recipes."),
    "qa": Var("Questions about the task you already answered, with your answers", "Q: which language? A: English."),
    "where": Var("What the new decision is for", "project \"Recipes\""),
    "writer": Var("Who wrote the message; anyone but you is named, with what their word covers", "The owner",
        only_in={
        "inbox_decision_change": Var("Who wrote it, as it stands in the middle of a sentence", "the owner"),
        "inbox_decision_new": Var("Who wrote it, as it stands in the middle of a sentence", "the owner")}),
    "writers": Var("Whose messages follow: yours, or a note that each other one says whose it is",
        "The owner's messages"),
}

# System variables with their own help and examples (D-615): what they are, without and with a date set for a full week
# (D-681; week_goal.finish_words fills them).
SYSTEM_HELP: dict[str, str] = {
    "finish": 'by when the week is filled: "the weekly reset", or "the date set for a full week (Sun 3.1. 24:00)"',
    "finish_short": 'the same in short, for a second mention: "the reset", or "that date"',
    "finish_why": 'why the week is filled now, the start of a sentence: "The weekly usage limit resets soon and the remaining '
                  'quota would expire unused", or "The owner wants this week\'s usage full by Sun 3.1. 24:00, before the '
                  'weekly reset, and that is soon"',
}

# D-197: what a project fills. Values are text. goals_location / progress_location / questions_location are words inside
# a line of the template; the rest are WHOLE-LINE variables (the value carries its own "- "): a line
# that can't be phrased with a value (the public-repo rule, the worktree story) is a variable whose
# default is empty, and render() drops an empty one's line, so a project without it gets no gap.
PROJECT_VARS: dict[str, ProjectVar] = {
    # defaults fit a project whose docs live in the AFClaude DB (docs_rule's default); read as "(the
    # project's goals doc: one short line ...)" and "stop cleanly (state in the project's progress doc)"
    "goals_location": ProjectVar("where the project's goal list lives", "the project's goals doc"),
    "progress_location": ProjectVar("where the project's progress notes (the state of a stopped run) live",
                                    "the project's progress doc"),
    "questions_location": ProjectVar("where the project's open questions for the user live",
                                    "the project's open questions in the AFClaude DB (afclaude_ask)"),
    "public_repo_rule": ProjectVar("whole line: the public-repo rule and the guard the commit hooks run "
                                   "(empty: the repo is not public)", max_len=2000),
    "worktree_rule": ProjectVar("whole line: the files the live system imports, which change only in a git "
                                "worktree (empty: none)", max_len=2000),
    "project_notes": ProjectVar("whole line: a short free-text note for the project's task-manager", max_len=2000),
    "docs_rule": ProjectVar("whole line: how the project docs are read and written",
                            "- The project docs (progress, goals, exceptions, alerts, review reports) live in the "
                            "AFClaude DB: read and write them with the afclaude_doc tool (actions list, show, "
                            "append, set; it knows the calling session's project).", max_len=3000),
    "deploy_rule": ProjectVar("whole line: how the project is deployed (empty: not covered)", max_len=2000),
}

# The migrate step's values for the project at this checkout's path (AFClaude itself): the lines the
# old manager_afclaude.md hard-coded, so the generic template manager_project.md renders the same
# text for it (test_prompts, against testdata/afclaude_manager_project_rendered.md).
CHECKOUT_SEED: dict[str, str] = {
    "goals_location": "GOALS.md",
    "progress_location": "PROGRESS.md",
    "questions_location": (
        "the open questions in the AFClaude DB, kept with `python3 tasks.py question ask` and `question close`"),
    "public_repo_rule": (
        '- The repo will be PUBLIC. Keep personal data, secrets, IP addresses, domains and user-specific '
        'host details (host inventory, personal projects, usage habits) out of committed files. '
        'User-specific questions go into the AFClaude DB (`python3 tasks.py question ask`), never into a '
        'committed file. The pre-commit/pre-push guard `tools/check_public.py` blocks the obvious cases; '
        'never bypass it with `--no-verify`, rephrase instead.'),
    "worktree_rule": (
        '- Subagents that change code the live system imports (keepalive.py, store.py, stalled.py, '
        'usage_sampler.py, export_quickview.py, ka_resume.sh) work in a separate git worktree (`git '
        'worktree add ../AFClaude-wt-<name>`); you review and merge. Cron and the watcher import the live'
        ' files, so a half-edited store.py once migrated the live DB.'),
    "project_notes": (
        '- In this repo the open questions for the user are in the AFClaude DB (`python3 tasks.py question '
        'ask` / `question close`) and the goal list is GOALS.md.'),
    "docs_rule": (
        '- The project docs live in the AFClaude DB (design §7.7): progress, goals, exceptions, alerts '
        'and the review reports (review:<date>). Write through the write path where a command is natural:'
        ' `python3 tasks.py doc append progress "- HH:MM …"` (or the MCP tool afclaude_doc), `python3 '
        'tasks.py doc set goals - < file`; read with `python3 tasks.py doc show progress --entries 20`, '
        "`doc show goals`, `doc show alerts` (the runners' notes and every alert are only in the DB: "
        'ALERTS.md is no longer written). Editing PROGRESS.md, GOALS.md or EXCEPTIONS.md directly still '
        "works: an import every 10 minutes takes the edits in, merged with the runners' notes. Before "
        'each commit that includes PROGRESS.md, GOALS.md or EXCEPTIONS.md, run `python3 tasks.py doc '
        'export` (it imports your edits first, then regenerates the three files from the DB, public-repo '
        'checked) and commit what it wrote. If it reports a conflict (the file and the DB changed the '
        'same lines), merge by hand: put the merged text in the file (`python3 tasks.py doc show NAME` '
        'has the DB side), run `python3 tasks.py doc import --force`, then export again.'),
    "deploy_rule": (
        '- To deploy (rebuild the manager container after a merge to main), run `python3 '
        'tools/deploy.py`, never the bare `docker compose -f docker/compose.yml up -d --build`: it drains'
        ' the runner and waits for the container to go quiet (no sampler / usage-review / unittest / '
        'bridge `claude` call in flight) before rebuilding with the right `AFCLAUDE_CODE_VERSION`, so the'
        " rebuild can't cut an in-flight usage read the way the 21.10. incident did (D-234/D-235/D-257). "
        'It refuses within 30 min before or after a session-window start (a restart during a start alerts'
        " + pauses) and prints the next safe time; don't pass `--force` to get around that."),
}

# What the migrate step wrote before the questions moved into the DB (phase 4b Q3 W3): a project value that
# still equals one of these was never changed by anyone, so `prompts.py migrate` moves it to the new seed.
OLD_CHECKOUT_SEED: dict[str, str] = {
    "questions_location": "OPEN_QUESTIONS.md",
    "public_repo_rule": (
        '- The repo will be PUBLIC. Keep personal data, secrets, IP addresses, domains and user-specific '
        'host details (host inventory, personal projects, usage habits) out of committed files. '
        'User-specific questions go to OPEN_QUESTIONS.md, which is local only (gitignored). The '
        'pre-commit/pre-push guard `tools/check_public.py` blocks the obvious cases; never bypass it with'
        ' `--no-verify`, rephrase instead.'),
    "project_notes": (
        '- In this repo the list of open questions for the user is OPEN_QUESTIONS.md (local only) and the'
        ' goal list is GOALS.md.'),
}


# ---------------------------------------------------------------- bundles (P2, §3.2)

@dataclass(frozen=True)
class Part:
    """One piece of a bundle. Exactly one of the three:
      prompt  a PROMPTS name: rendered (its own system variables, filtered out of the bundle
              call's **system by name, and its project variables) and appended.
      insert  the sender's own free-text goes here if it has any (skipped if empty); the label
              says what that text usually is, for F8 (D-111) -- the mechanism itself (one slot)
              does not care what is actually passed.
      rules   the standing-rule tail of a session message: rules_pointer alone when the session
              already has the rules (hooked=True and manager=True, D-225); guard_respect and rules_command
              (the command that prints manager, manager_project with the project's own values and
              afk_rules: the "project_rules" bundle; they are too long for the tmux line) when manager=True
              and not hooked; guard_respect alone when manager=False (a neutral message, e.g. the user's
              own session)."""
    prompt: str = ""
    insert: str = ""
    rules: bool = False


@dataclass(frozen=True)
class Bundle:
    parts: tuple[Part, ...]
    flat: bool = True     # one tmux line (send-keys) vs. "\n\n"-joined (hook context); per bundle,
                          # not per prompt -- the same prompt (e.g. manager.md) is sent both ways
    used_by: str = ""


BUNDLES: dict[str, Bundle] = {
    # task-manager continue / stall continue (session_message, keepalive._fire_start, D-274/D-275)
    "continue": Bundle((Part(prompt="continue"),
                        Part(insert="the run-pace line, held inbox messages, inbox notes, due nightly tasks, postponed proposals"),
                        Part(rules=True)),
                       used_by="keepalive _fire_start: a session-window start, a postponed one, or a "
                               "last-stretch slot's continue"),
    "fillup": Bundle((Part(prompt="fillup"), Part(insert="the run-pace line, held inbox messages, inbox notes"),
                      Part(rules=True)), used_by="keepalive _fire_start: a fill-up run"),
    "last_mile": Bundle((Part(prompt="last_mile"), Part(insert="the run-pace line, held inbox messages, inbox notes"),
                         Part(rules=True)), used_by="keepalive _fire_start: a last-stretch slot"),
    "run_sprint": Bundle((Part(prompt="run_sprint"), Part(insert="held inbox messages, inbox notes"),
                          Part(rules=True)), used_by="keepalive sprint job: a sprint's start (D-403)"),
    "sprint_resume": Bundle((Part(prompt="sprint_resume"), Part(insert="held inbox messages, inbox notes"),
                             Part(rules=True)), used_by="keepalive sprint job: after a session reset (D-403)"),
    "prompt_refused": Bundle((Part(prompt="prompt_refused"),), used_by="keepalive prompt_watch job: a prompt was refused (D-424)"),
    "sprint_ping": Bundle((Part(prompt="sprint_ping"),), used_by="keepalive sprint job: the keep-warm ping (D-309)"),
    "sprint_week_full": Bundle((Part(prompt="sprint_week_full"),),
                               used_by="keepalive sprint job: waiting for the owner's extra reset (D-404)"),
    "sprint_end": Bundle((Part(prompt="sprint_end"),), used_by="keepalive sprint job: the sprint is over (D-404)"),
    "continue_foreign": Bundle((Part(prompt="continue_foreign"), Part(insert="(rarely used)"), Part(rules=True)),
                               used_by="dispatcher: the user's own stalled session, not the task-manager's"),
    "project_start": Bundle((Part(prompt="project_start"), Part(insert="(rarely used)"), Part(rules=True)),
                            used_by="unused since keepalive --work-on was retired (3b S5); S6 removes it"),
    "manager_first_start": Bundle((Part(prompt="manager_first_start"),
                                   Part(insert="the run-pace line, held inbox messages, inbox notes"),
                                   Part(rules=True)),
                                  used_by="keepalive.create_task_manager: a project's first start (3b S4, D-281)"),
    "task_start": Bundle((Part(prompt="task_start"), Part(insert="(rarely used)"), Part(rules=True)),
                         used_by="unused since D-205"),
    "compact_after": Bundle((Part(prompt="compact_after"), Part(insert="the hand-off read back"), Part(rules=True)),
                            used_by="keepalive message after a compaction"),
    "compact_after_waiting": Bundle((Part(prompt="compact_after_waiting"), Part(insert="the hand-off read back"), Part(rules=True)),
                                    used_by="keepalive message after a /clear with a timer for later open, no run going (D-417)"),
    "compact_after_run": Bundle((Part(prompt="compact_after_run"), Part(insert="inbox notes"), Part(rules=True)),
                                used_by="keepalive message after a mid-run compaction (D-307): the run goes on"),
    "compact_after_chat_run": Bundle((Part(prompt="compact_after_chat_run"), Part(insert="inbox notes"), Part(rules=True)),
                                     used_by="keepalive message after a mid-run /clear of a run started in chat (D-417)"),
    "inbox_now": Bundle((Part(prompt="inbox_now"), Part(insert="(rarely used)"), Part(rules=True)),
                        used_by="inbox_worker: a 'now' message"),
    # compaction, sent as is (no rules tail: inside an already-running session)
    "session_end_save": Bundle((Part(prompt="session_end_save"),), used_by="keepalive save prompt before a "
                               "compaction"),
    "session_end_save_retry": Bundle((Part(prompt="session_end_save_retry"),),
                                     used_by="keepalive: the save prompt re-sent once after a reply without a "
                                             "hand-off"),
    "session_end_save_refresh": Bundle((Part(prompt="session_end_save_refresh"),),
                                       used_by="keepalive: the hand-off asked for again (D-307)"),
    "compact": Bundle((Part(prompt="compact"),), used_by="unused since D-328"),
    # the standing rules the SessionStart hook injects, in two parts (D-225)
    "manager_rules": Bundle((Part(prompt="session_rules"), Part(prompt="manager")), flat=False,
                            used_by="SessionStart hook, part 1: the task-manager rules"),
    "afclaude_rules": Bundle((Part(prompt="session_rules"), Part(prompt="manager_project"),
                              Part(prompt="guard_respect"), Part(prompt="afk_rules")), flat=False,
                             used_by="SessionStart hook, part 2: the AFClaude-repo, guard and AFK rules"),
    # the standing rules of a session outside the repo root, printed by `keepalive.py --rules-for DIR`
    # (its messages carry guard_respect + the command instead: 13 k characters do not fit a tmux line)
    "project_rules": Bundle((Part(prompt="guard_respect"), Part(prompt="manager"), Part(prompt="manager_project"),
                             Part(prompt="afk_rules")), flat=False,
                            used_by="keepalive.py --rules-for: the standing rules of a session in another project"),
    # usage review: a one-off, in its own fresh session (the monthly brief goes through nightly_task below)
    "usage_review_oneoff": Bundle((Part(prompt="usage_review"),
                                   Part(insert="the chained ETA review's pointer, D-228"),
                                   Part(prompt="guard_respect"), Part(prompt="manager")),
                                  used_by="usage_review.run_once: a one-off usage review"),
    "stage_eta_review_oneoff": Bundle((Part(prompt="stage_eta_review_once"),
                                       Part(insert="the chained ETA review's pointer, D-228"),
                                       Part(prompt="guard_respect"), Part(prompt="manager")),
                                      used_by="usage_review.run_once: a one-off ETA review"),
    # nightly task brief (D-254/D-261): the head; the task's own --prompt list is rendered alongside it
    "nightly_task": Bundle((Part(prompt="nightly_task"),), flat=False,
                           used_by="nightly_tasks.brief: the head of a nightly task's brief"),
    # Haiku judges: a single prompt, no tail
    "decision_compaction": Bundle((Part(prompt="decision_compaction"),), flat=False,
                                  used_by="tasks.py decision compact brief: the brief of the agent that tidies up the decisions (D-706)"),
    "usage_haiku": Bundle((Part(prompt="usage_haiku"),), flat=False, used_by="usage_sampler Haiku judge"),
    "inbox_triage": Bundle((Part(prompt="inbox_triage"),), flat=False, used_by="inbox_worker Haiku triage"),
}


class UnknownPrompt(FileNotFoundError):
    """A name the registry doesn't have (a FileNotFoundError: callers treat it as a missing file)."""


class UnknownBundle(LookupError):
    """A kind the registry doesn't have (the registry: prompts.BUNDLES)."""


class StaleOverride(RuntimeError):
    """An override that no longer fits its prompt (the default changed its variables after the edit):
    every send of that prompt fails with this, naming it, until the owner resets or edits it
    (D-235: no send with missing or unknown variables, no silent fall back to the default)."""


class NotMigrated(RuntimeError):
    """The project at this checkout (AFClaude) misses seed values: its rules would render without
    its own lines (D-235: an error, not a thinner text). `prompts.py migrate` writes them."""


def check_name(name: object) -> str:
    if not isinstance(name, str) or name not in PROMPTS:
        raise UnknownPrompt(f"no prompt {name!r} (the registry: prompts.PROMPTS)")
    return name


def path(name: str) -> str:
    return os.path.join(PROMPTS_DIR, check_name(name) + ".md")


def default(name: str) -> str:
    """prompts/<name>.md, the default text (D-169), byte for byte."""
    with open(path(name)) as fh:
        return fh.read()


def override_key(name: str) -> str:
    """prompt_overrides.name: the file name (the key the DB schema and prompt.set use)."""
    return check_name(name) + ".md"


def load_overrides(conn: Optional[sqlite3.Connection] = None) -> dict[str, str]:
    """{registry name: body} of every prompt that has an override now (D-193: one per prompt,
    system-wide). Read on every call (a sender never caches one: a reset takes effect at the next
    send). A DB error is raised, never answered with the defaults (D-235): the send fails. An
    override row of a name the registry doesn't know is not loadable (override_status lists it)."""
    import store
    own = conn is None
    c = store.connect() if conn is None else conn
    try:
        rows = store.retrying(lambda: store.list_prompt_overrides(c), c)
    finally:
        if own:
            c.close()
    return {r["name"][:-3]: r["body"] for r in rows if r["name"].endswith(".md") and r["name"][:-3] in PROMPTS}


def _text(name: str, ov: Mapping[str, str]) -> str:
    """Override > default. An override must still fit its prompt's variables: the default may have
    changed since the edit (base_outdated), so it is checked at every use, not trusted from
    prompt.set (StaleOverride)."""
    body = ov.get(check_name(name))
    if body is None:
        return default(name)
    want, have = variables(name), placeholders(body)
    if not fits(name, have):
        detail = ("unbalanced braces" if have is None
                  else f"missing {sorted(want - have - set(PROMPTS[name].optional))}, unknown {sorted(have - want)}")
        raise StaleOverride(f"the override of prompt {name} no longer fits its variables ({detail}); the default "
                            f"changed since the edit: `python3 prompts.py override diff {name}`, then edit or "
                            f"`override reset {name}`")
    return body


def text(name: str, conn: Optional[sqlite3.Connection] = None) -> str:
    """What a sender sends: the owner's override of `name` if there is one, else the default (D-169,
    D-193; P4). The senders' one loader; `default` stays the file, for the diff and the import."""
    return _text(name, load_overrides(conn))


def placeholders(text: str) -> set[str] | None:
    """The {placeholder} names of a str.format template; None if it isn't one (unbalanced braces)."""
    try:
        return {f.split(".")[0].split("[")[0]
                for _literal, f, _spec, _conv in string.Formatter().parse(text) if f is not None}
    except ValueError:
        return None


def memo_dir() -> str:
    """The memory folder (with a trailing slash) of the task-manager's project, AFClaude, in the config dir its sessions run
    in: the working root's own dir when claude_config_mode is separate, else the default dir. The project's folder name is
    its path with every character but letters and digits as `-` (Claude Code's own naming). Phase 5e G3: nothing of the
    host is in the prompt file; after the move the folder follows the settings and the new clone."""
    import afclaude_config
    import workroot
    root = afclaude_config.setting("working_root")
    sep = afclaude_config.setting("claude_config_mode") == workroot.MODE_SEPARATE and isinstance(root, str) and root
    base = workroot.afclaude_config_dir(str(root)) if sep else "~/.claude"
    return f"{base}/projects/{re.sub(r'[^A-Za-z0-9]', '-', host.repo_dir())}/memory/"


DERIVED: dict[str, Callable[[], str]] = {"memo_dir": memo_dir}


def variables(name: str) -> set[str]:
    spec = PROMPTS[check_name(name)]
    return set(spec.system) | set(spec.project) | set(spec.derived)


def fits(name: str, have: Optional[set[str]]) -> bool:
    """Whether a text with the placeholders `have` (placeholders(): None = unbalanced) can be sent as `name`: exactly its
    variables, the optional ones or not."""
    want = variables(name)
    return have is not None and want - set(PROMPTS[name].optional) <= have <= want


def _render(name: str, project_values: Optional[Mapping[str, str]], system: Mapping[str, object],
            ov: Mapping[str, str]) -> str:
    spec = PROMPTS[check_name(name)]
    missing, unknown = set(spec.system) - set(system), set(system) - set(spec.system)
    if missing or unknown:
        raise ValueError(f"prompt {name}: missing variable(s) {sorted(missing)}, unknown {sorted(unknown)}")
    values: dict[str, object] = dict(system)
    values.update({v: DERIVED[v]() for v in spec.derived})
    body = _text(name, ov)
    for v in spec.project:
        given = (project_values or {}).get(v)
        values[v] = PROJECT_VARS[v].default if given is None else given
        if values[v] == "":          # a whole-line variable without a value leaves no empty line
            body = re.sub(rf"(?m)^\{{{v}\}}\n", "", body)
    return body.format(**values)


def render(name: str, project_values: Optional[Mapping[str, str]] = None, /, **system: object) -> str:
    """`name` (the override, else the default) filled in: exactly its system variables from
    `system`, its project variables from project_values (a project's values, e.g. project_values())
    or their default. A missing or an unknown system variable is a ValueError (no partial text goes
    out, D-235). `name` and `project_values` are positional-only (P2): a prompt can declare a system
    variable literally called "name" (nightly_task.md does) or "project_values" without colliding
    with render()'s own parameters -- callers that pass a bundle's **system straight through are
    common (nightly_tasks.brief)."""
    return _render(name, project_values, system, load_overrides())


# ---------------------------------------------------------------- bundles (P2, §3.2)

def check_bundle(kind: object) -> str:
    if not isinstance(kind, str) or kind not in BUNDLES:
        raise UnknownBundle(f"no bundle {kind!r} (the registry: prompts.BUNDLES)")
    return kind


RULES_PROMPTS = ("rules_pointer", "guard_respect", "rules_command")   # the tail's


def _rules_tail(hooked: bool, manager: bool, project_values: Optional[Mapping[str, str]],
                system: Mapping[str, object], ov: Mapping[str, str]) -> list[str]:
    """The standing-rule tail of a session message (Part(rules=True)): see Part's docstring."""
    if hooked and manager:
        return [_text("rules_pointer", ov)]
    if not manager:
        return [_text("guard_respect", ov)]
    fields = {k: system[k] for k in variables("rules_command") if k in system}
    return [_text("guard_respect", ov), _render("rules_command", None, fields, ov)]


def bundle(kind: str, project_values: Optional[Mapping[str, str]] = None, /, insert: Optional[str] = None,
          hooked: bool = False, manager: bool = True, **system: object) -> str:
    """BUNDLES[kind] rendered: each prompt part gets exactly its own declared system variables out
    of **system (one **system serves every part of a bundle; render()'s strict check still applies
    per part; `kind` and `project_values` are positional-only, render()'s own reason; the overrides
    are read once for the whole bundle), the insert
    part gets `insert` if given (skipped if empty), the rules part gets the standing-rule tail
    (_rules_tail; a bundle without one ignores hooked/manager). Joined
    per the bundle's own `flat` (BUNDLES[kind].flat): one line (tmux send-keys), or a blank line
    between parts, each stripped (hook context)."""
    return _bundle(kind, project_values, insert, hooked, manager, system, load_overrides())


def _bundle(kind: str, project_values: Optional[Mapping[str, str]], insert: Optional[str], hooked: bool,
            manager: bool, system: Mapping[str, object], ov: Mapping[str, str]) -> str:
    b = BUNDLES[check_bundle(kind)]
    chunks: list[str] = []
    for part in b.parts:
        if part.prompt:
            fields = {k: system[k] for k in variables(part.prompt) if k in system}
            chunks.append(_render(part.prompt, project_values, fields, ov))
        elif part.rules:
            chunks.extend(_rules_tail(hooked, manager, project_values, system, ov))
        elif insert:
            chunks.append(str(insert))
    if b.flat:
        return " ".join(" ".join(chunks).split())
    return "\n\n".join(c.strip() for c in chunks)


# ---------------------------------------------------------------- overrides (P4, D-193)

def bundles_using(name: str) -> list[str]:
    """The bundle kinds that send `name`: as a part, or as one of the standing-rule tail's prompts."""
    check_name(name)
    return sorted(k for k, b in BUNDLES.items()
                  if any(p.prompt == name or (p.rules and name in RULES_PROMPTS) for p in b.parts))


def try_render(name: str, body: str) -> None:
    """Render `body` as the override of `name`, with dummy values, everywhere it would be sent: the
    prompt itself and every bundle that uses it (the rules tail in all its hooked / manager
    variants). The first failure is a ValueError naming where: a bad override must not reach a
    live session (prompt.set runs this before it writes). A bundle typed into tmux must still start with
    an AFClaude prefix (owner_words.KEEPALIVE_PREFIXES): the transcript can't tell it from the owner's
    typing otherwise (D-198)."""
    import owner_words
    dummy = {v: "x" for spec in PROMPTS.values() for v in spec.system}
    ov = {check_name(name): body}
    runs: list[tuple[str, Any, bool]] = [(f"prompt {name}", lambda: _render(
        name, None, {v: "x" for v in PROMPTS[name].system}, ov), False)]
    for kind in bundles_using(name):
        for hooked, manager in ((False, True), (True, True), (False, False)):
            runs.append((f"bundle {kind} (hooked={hooked}, manager={manager})",
                         lambda kind=kind, hooked=hooked, manager=manager:
                         _bundle(kind, None, "x", hooked, manager, dummy, ov),
                         BUNDLES[kind].flat and kind != "compact"))   # typed into tmux (/compact is put in front by code)
    for where, fn, typed in runs:
        try:
            text = fn()
        except (KeyError, IndexError, ValueError, AttributeError, StaleOverride) as e:
            raise ValueError(f"the override does not render in {where}: {type(e).__name__}: {e}") from None
        if typed and not text.lstrip().startswith(owner_words.KEEPALIVE_PREFIXES):
            raise ValueError(f"the override does not start with an AFClaude prefix in {where} (one of "
                             f"{', '.join(owner_words.KEEPALIVE_PREFIXES)}): a text typed into tmux that does "
                             "not would pass for the owner's words (D-198)")


def bundle_system(kind: str) -> set[str]:
    """Every system variable a bundle's prompts declare (the rules tail's included): what a sender
    of this kind fills."""
    b = BUNDLES[check_bundle(kind)]
    names: set[str] = set()
    for part in b.parts:
        if part.prompt:
            names |= set(PROMPTS[part.prompt].system)
        elif part.rules:
            for r in RULES_PROMPTS:
                names |= set(PROMPTS[r].system)
    return names


def render_in(conn: sqlite3.Connection, name: str, project_values: Optional[Mapping[str, str]],
              system: Mapping[str, object]) -> str:
    """render() with the overrides read through `conn` (a caller that has its own database open)."""
    return _render(name, project_values, system, load_overrides(conn))


def bundle_in(conn: sqlite3.Connection, kind: str, project_values: Optional[Mapping[str, str]],
              system: Mapping[str, object], insert: Optional[str] = None, hooked: bool = False,
              manager: bool = True) -> str:
    """bundle() with the overrides read through `conn`."""
    return _bundle(kind, project_values, insert, hooked, manager, system, load_overrides(conn))


def override_status(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every current override: name, version, who/when, `base_outdated` (the stored flag, refreshed at
    each deploy's prompt.defaults_sync: None = unknown), `default_changed` (live: the default file is not
    the one the edit was made against), `fits` (the override still has exactly its prompt's variables, but for
    the optional ones; False means every send of it fails, StaleOverride). Read-only."""
    import hashlib
    import store
    out: list[dict[str, Any]] = []
    for r in store.list_prompt_overrides(conn):
        reg = r["name"][:-3] if r["name"].endswith(".md") else r["name"]
        known = reg in PROMPTS
        row: dict[str, Any] = {"name": reg, "version": r["version"], "updated_at": r["updated_at"],
                               "updated_by": r["updated_by"], "base_outdated": None if r["base_outdated"] is None
                               else bool(r["base_outdated"]), "known": known}
        if known:
            row["default_changed"] = (r["base_sha256"] is not None and r["base_sha256"]
                                      != hashlib.sha256(default(reg).encode()).hexdigest())
            row["fits"] = fits(reg, placeholders(r["body"]))
        out.append(row)
    return out


def override_diff(conn: sqlite3.Connection, name: str) -> str:
    """A unified diff default -> override of `name`, headed by its status; '' when it has none."""
    import difflib
    import store
    key = override_key(name)
    row = store.get_prompt_override(conn, key)
    if row is None or row["body"] is None:
        return ""
    st = next(x for x in override_status(conn) if x["name"] == name)
    head = (f"# override of {name} v{row['version']} by {row['updated_by']} at {row['updated_at']}: "
            f"base_outdated={st['base_outdated']} default_changed={st['default_changed']} fits={st['fits']}\n")
    return head + "".join(difflib.unified_diff(default(name).splitlines(keepends=True),
                                               row["body"].splitlines(keepends=True),
                                               f"default/{name}.md", f"override/{name}.md"))


def preview_system(project_path: Optional[str], given: Mapping[str, object], declared: set[str]) -> dict[str, Any]:
    """The system variables a preview (the CLI, the MCP tool) fills itself where `declared` has them:
    the tool paths for the project's directory, the session_stop_pct and last_stretch_target_pct
    settings, the words for a week without a set date (week_goal.finish_words); `given` overrides
    them, and anything else stays for the strict render."""
    import importlib
    config: Any = importlib.import_module("afclaude_config")
    auto: dict[str, Any] = dict(tool_vars(project_path))
    if "session_stop_pct" in declared:
        auto["session_stop_pct"] = f"{float(config.setting('session_stop_pct')):g}"
    if "last_stretch_target_pct" in declared:
        auto["last_stretch_target_pct"] = f"{config.last_stretch_target():g}"
    if declared & set(SYSTEM_HELP):
        import week_goal
        auto.update(week_goal.finish_words(None, timezone.utc))
    if "rules_command" in declared:
        auto["rules_command"] = rules_command(project_path)
    out = {k: v for k, v in auto.items() if k in declared}
    out.update(given)
    return out


# ---------------------------------------------------------------- project values (D-197)

def check_var(name: object, value: object = None) -> str:
    """A PROJECT_VARS name (and, if given, a value it accepts: text within its max_len)."""
    if not isinstance(name, str) or name not in PROJECT_VARS:
        raise ValueError(f"unknown prompt variable {name!r} (one of {', '.join(PROJECT_VARS)})")
    if value is not None:
        if not isinstance(value, str):
            raise ValueError(f"the value of {name} must be text")
        if len(value) > PROJECT_VARS[name].max_len:
            raise ValueError(f"the value of {name} is too long ({len(value)} > {PROJECT_VARS[name].max_len})")
    return name


def project_values(conn: sqlite3.Connection, project_id: int) -> dict[str, str]:
    """Every PROJECT_VARS variable for the project: its stored value, else the declared default."""
    import store
    out = {k: v.default for k, v in PROJECT_VARS.items()}
    for r in store.list_prompt_vars(conn, project_id):
        if r["name"] in out and r["value"] is not None:
            out[r["name"]] = r["value"]
    return out


def tool_vars(repo: Optional[str] = None) -> dict[str, str]:
    """The system variables of manager_project that say where AFClaude's own tools live, for a
    session working in `repo` (None: this checkout). afclaude_dir: the install directory.
    tools: the prefix of a command (`python3 {tools}keepalive.py`): empty in this checkout's root,
    where the commands run as typed (what AFClaude's rules always said), else the install
    directory and a slash, so another project's task-manager can run them from its own."""
    here = os.path.realpath(host.repo_dir())    # the host path: sessions run there (the code itself is at /app)
    own = repo is None or os.path.realpath(repo) == here
    return {"afclaude_dir": host.repo_dir(), "tools": "" if own else here + "/"}


def shell_arg(text: str) -> str:
    """`text` as one shell word that survives the flat join of a tmux line (`" ".join(line.split())`): the
    usual quoting, unless it holds whitespace the join would change (a tab, a newline, two spaces in a
    row): then bash's $'...' form with that whitespace as escapes."""
    if " ".join(text.split()) == text:
        return shlex.quote(text)
    def one(ch: str) -> str:
        if ch in "\\'":
            return "\\" + ch
        if ch.isspace() or not ch.isprintable():
            return f"\\x{ord(ch):02x}" if ord(ch) < 256 else f"\\u{ord(ch):04x}"
        return ch
    return "$'" + "".join(one(c) for c in text) + "'"


def rules_command(repo: Optional[str] = None) -> str:
    """The command a session working in `repo` (None: this checkout) runs to read its standing rules
    (rules_command.md): the install directory's keepalive.py --rules-for, with the directory as one
    shell word (shell_arg)."""
    return f"python3 {tool_vars(repo)['afclaude_dir']}/keepalive.py --rules-for {shell_arg(repo or host.repo_dir())}"


def project_values_at(conn: sqlite3.Connection, repo: Optional[str] = None) -> dict[str, str]:
    """project_values of the project that owns the directory `repo` (the closest parent project;
    None: this checkout's), or the declared defaults when no project does. The project at this
    checkout must have every CHECKOUT_SEED row (the migrate step wrote them): otherwise its
    rules would go out without its own lines, so NotMigrated (D-235)."""
    import store
    p = store.get_project(conn, os.path.abspath(repo or host.repo_dir()), nearest=True)
    if p is None:
        return {k: v.default for k, v in PROJECT_VARS.items()}
    if os.path.realpath(p["path"]) == os.path.realpath(host.repo_dir()):
        missing = sorted(set(CHECKOUT_SEED) - {r["name"] for r in store.list_prompt_vars(conn, p["id"])})
        if missing:
            raise NotMigrated(f"project {p['name']!r} (this checkout) has no value for {', '.join(missing)}: "
                              "run `python3 prompts.py migrate`")
    return project_values(conn, p["id"])


def checkout_project(conn: sqlite3.Connection) -> store.Row | None:
    """The project whose path is this checkout (exactly: a worktree is not the project)."""
    import store
    return store.get_project(conn, host.repo_dir(), nearest=False)


def migrate_plan(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """What the migrate step would write: [{project_id, project, name, value}], the seeds of the
    project at this checkout that it never had a row for, and (with "was": the old value) a row that still
    equals the old seed (OLD_CHECKOUT_SEED, written by an earlier migrate and never changed since), which
    moves to the new one. A value someone set or reset is kept. Read-only."""
    import store
    p = checkout_project(conn)
    if p is None:
        return []
    have = {r["name"]: r["value"] for r in store.list_prompt_vars(conn, p["id"])}
    out: list[dict[str, Any]] = []
    for k, v in CHECKOUT_SEED.items():
        item: dict[str, Any] = {"project_id": p["id"], "project": p["name"], "name": k, "value": v}
        if k not in have:
            out.append(item)
        elif k in OLD_CHECKOUT_SEED and have[k] == OLD_CHECKOUT_SEED[k] != v:
            out.append(dict(item, was=have[k]))
    return out


# ---------------------------------------------------------------- CLI

def _parse_set(s: str) -> tuple[str, str]:
    k, sep, v = s.partition("=")
    if not sep or not k:
        raise argparse.ArgumentTypeError(f"KEY=VALUE expected, got {s!r}")
    return k, v


def _project(conn: sqlite3.Connection, ref: str) -> store.Row:
    import store
    p = store.get_project(conn, int(ref) if ref.isdigit() else ref)
    if p is None:
        raise ValueError(f"no project {ref!r}")
    return p


def _perform(name: str, params: dict[str, Any], deploy: bool = False) -> Any:
    import actions
    import identity
    import store
    conn = store.connect()
    try:
        actor = identity.runner_actor("deploy", conn) if deploy else identity.cli_identity(conn).actor
        return actions.perform(conn, name, params, actor=actor, via="runner" if deploy else "cli")
    finally:
        conn.close()


def _override_cli(a: argparse.Namespace) -> None:
    import store
    if a.ocmd == "list":
        conn = store.connect()
        try:
            rows = override_status(conn)
        finally:
            conn.close()
        for r in rows:
            print(json.dumps(r, ensure_ascii=False))
        return
    name = str(a.name).removesuffix(".md")
    key = override_key(name)
    if a.ocmd == "diff":
        conn = store.connect()
        try:
            d = override_diff(conn, name)
        finally:
            conn.close()
        sys.stdout.write(d or f"{name}: no override\n")
    elif a.ocmd == "set":
        if a.file == "-":
            body = sys.stdin.read()
        else:
            with open(a.file) as fh:
                body = fh.read()
        r = _perform("prompt.set", {"name": key, "body": body})
        print(json.dumps({k: r[k] for k in ("name", "version", "updated_by", "base_outdated") if k in r}))
    else:
        r = _perform("prompt.reset", {"name": key})
        print(json.dumps({k: r[k] for k in ("name", "version", "updated_by") if k in r}))


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="The prompt registry (design §7.6, phase 4a).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="every prompt, its variables and senders")
    s = sub.add_parser("show", help="a prompt's default text")
    s.add_argument("name")
    r = sub.add_parser("render", help="a prompt filled in (system variables with --set)")
    r.add_argument("name")
    r.add_argument("--project", help="fill the project variables with this project's values")
    r.add_argument("--set", type=_parse_set, action="append", default=[], metavar="KEY=VALUE",
                   help="a system variable (the tool paths and session_stop_pct are filled in)")
    v = sub.add_parser("vars", help="the project variables and their values")
    v.add_argument("--project")
    sv = sub.add_parser("set-var", help="set a project's variable (owner, audited)")
    sv.add_argument("project")
    sv.add_argument("name")
    sv.add_argument("value")
    rv = sub.add_parser("reset-var", help="back to the variable's default (owner, audited)")
    rv.add_argument("project")
    rv.add_argument("name")
    sub.add_parser("bundles", help="every bundle kind and its parts (F8's view, D-111)")
    bu = sub.add_parser("bundle", help="a bundle's parts and its rendered text")
    bu.add_argument("kind")
    bu.add_argument("--project", help="fill the project variables with this project's values")
    bu.add_argument("--set", type=_parse_set, action="append", default=[], metavar="KEY=VALUE")
    bu.add_argument("--insert", default=None, help="the sender's own text for the insert part, if any")
    bu.add_argument("--hooked", action="store_true", help="the session already has the standing rules")
    bu.add_argument("--no-manager", dest="manager", action="store_false", default=True)
    ov = sub.add_parser("override", help="the owner's system-wide edit of a prompt (audited, D-193)")
    ovs = ov.add_subparsers(dest="ocmd", required=True)
    ovs.add_parser("list", help="every override with its base_outdated / default_changed / fits flags")
    o1 = ovs.add_parser("set", help="set the override from FILE (- for stdin); validated, test-rendered everywhere")
    o1.add_argument("name")
    o1.add_argument("file")
    o2 = ovs.add_parser("reset", help="back to the default")
    o2.add_argument("name")
    o3 = ovs.add_parser("diff", help="default -> override, with its flags")
    o3.add_argument("name")
    m = sub.add_parser("migrate", help="seed the project at this checkout (idempotent, audited)")
    m.add_argument("--dry-run", action="store_true")
    m.add_argument("--deploy", action="store_true", help="the entrypoint's run: audited as runner:deploy")
    a = ap.parse_args(argv)
    import store
    try:
        if a.cmd == "list":
            for n, p in sorted(PROMPTS.items()):
                vs = ", ".join(sorted(p.system)) or "-"
                pv = f" | project: {', '.join(p.project)}" if p.project else ""
                print(f"{n:36} {vs}{pv}  [{p.used_by}]")
        elif a.cmd == "show":
            sys.stdout.write(default(a.name))
        elif a.cmd == "render":
            values, proj = None, None
            if a.project:
                conn = store.connect()
                try:
                    proj = _project(conn, a.project)
                    values = project_values(conn, proj["id"])
                finally:
                    conn.close()
            sys.stdout.write(render(a.name, values, **preview_system(proj["path"] if proj and proj["path"] else None, dict(a.set), set(PROMPTS[check_name(a.name)].system))))
        elif a.cmd == "vars":
            conn = store.connect()
            try:
                if a.project:
                    print(json.dumps(project_values(conn, _project(conn, a.project)["id"]), indent=2,
                                     ensure_ascii=False))
                else:
                    for k, var in PROJECT_VARS.items():
                        print(f"{k:20} default {var.default!r}: {var.help}")
                    for row in store.list_prompt_vars(conn):
                        print(f"  project {row['project_id']}: {row['name']} = {row['value']!r} "
                              f"(v{row['version']}, {row['updated_by']})")
            finally:
                conn.close()
        elif a.cmd == "bundles":
            for k, b in sorted(BUNDLES.items()):
                labels = ", ".join(part.prompt or (f"insert[{part.insert}]" if part.insert else "rules")
                                   for part in b.parts)
                print(f"{k:28} flat={b.flat!s:5} {labels}  [{b.used_by}]")
        elif a.cmd == "bundle":
            check_bundle(a.kind)
            for part in BUNDLES[a.kind].parts:
                print(f"  - {part.prompt or (f'insert: {part.insert}' if part.insert else 'rules')}")
            values, proj = None, None
            if a.project:
                conn = store.connect()
                try:
                    proj = _project(conn, a.project)
                    values = project_values(conn, proj["id"])
                finally:
                    conn.close()
            print()
            sys.stdout.write(bundle(a.kind, values, insert=a.insert, hooked=a.hooked, manager=a.manager,
                                    **preview_system(proj["path"] if proj and proj["path"] else None, dict(a.set),
                                                   {"afclaude_dir", "tools", "session_stop_pct",
                                                    "last_stretch_target_pct", *SYSTEM_HELP})))
        elif a.cmd == "override":
            _override_cli(a)
        elif a.cmd == "set-var":
            print(json.dumps(_perform("prompt_var.set", {"project": a.project, "name": a.name, "value": a.value}),
                             ensure_ascii=False))
        elif a.cmd == "reset-var":
            print(json.dumps(_perform("prompt_var.reset", {"project": a.project, "name": a.name}),
                             ensure_ascii=False))
        elif a.cmd == "migrate":
            if a.dry_run:
                conn = store.connect()
                try:
                    plan = migrate_plan(conn)
                finally:
                    conn.close()
                print(json.dumps({"would_seed": plan}, ensure_ascii=False))
            else:
                print(json.dumps(_perform("prompt_var.migrate", {}, deploy=a.deploy), ensure_ascii=False))
    except (ValueError, LookupError, OSError, sqlite3.Error, store.DBError) as e:
        print(f"prompts.py: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    import actions
    sys.exit(actions.proposed_exit(main))
