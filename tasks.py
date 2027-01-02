#!/usr/bin/env python3
"""
Task store CLI: tasks, blocked questions, and continue/ignore decisions for
stalled sessions, on store.py's SQLite DB (data/afclaude.db).

    tasks.py add "title" [-d TEXT] [-p high|medium|low] [--project P] [--kind K] [--by SESSION]
    tasks.py list [--all | --status S ...] [--project P] [--kind K]   (default: open tasks)
    tasks.py order [--project P] [--kind K]   the ready queue, in execution order
    tasks.py show ID                       task + its event history
    tasks.py edit ID [--title T] [-d TEXT] [--project P] [--kind K] [--sessions N|""]
                                           --sessions: estimated session windows the stage still
                                           needs (stage ETA, D-213); "" clears it
                  [--agreed "FROM..TO"|""] an agreed date (ISO, Berlin; or one date): the stage ETA shows
                                           it instead of an estimate, later stages count from it
    tasks.py prio ID high|medium|low       one stage's priority
    tasks.py move ID N                     stage N (1 = first) within its project
    tasks.py project add NAME [-d TEXT] [--path DIR] [--rank N]
    tasks.py project list                  projects by rank (1 = top)
    tasks.py project show P                one project with its description in full (D-374)
    tasks.py project move P RANK
    tasks.py project delete P --reason TEXT
    tasks.py project prio P high|medium|low   every open stage of the project at once
    tasks.py project edit P [--name N] [-d TEXT] [--path DIR] [--manager SESSION|""]
    tasks.py project launch P [--model M] [--effort E]   the model / effort of P's task-manager session
                                           (D-260; "default" clears one); used at its next start/resume
    tasks.py block ID "question"           -> blocked, waits for the user
    tasks.py answer ID "answer"            -> pending again, for the next pass
    tasks.py start ID [--session S]        -> in_progress
    tasks.py finishing ID "waits for ..."  in_progress -> finishing (D-394): built, only a last piece is
                                           left and it waits on that; counts as done in the stage count
                                           (D-395); `start ID` takes it up again
    tasks.py done ID ["summary"]           (also closes a finishing stage)
    tasks.py cancel ID ["reason"]
    tasks.py reopen ID ["reason"]          done/cancelled/in_progress/finishing -> pending
    tasks.py decide SESSION continue|ignore|clear [--note N]   (current stall only)
    tasks.py rule add session|project MATCH continue|ignore [--note N]
    tasks.py rule list | rule rm ID
    tasks.py question ask "text" [--title T] [--option O ...] [--project P] [--image FILE [--caption C] ...]
                                           ask the owner (plain words, the whole question in the text;
                                           D-279); --option: a short answer choice, repeatable; --image: a
                                           picture under it (D-428: png, jpeg or webp, at most 6 of 2 MB; also
                                           on notice post and inbox reply; links go in as full addresses)
    tasks.py question list [--answered]    the open questions (--answered: the recent answered or closed ones)
    tasks.py question answer ID "text"     the owner's answer to a plain question (question.answer: stored on it
                                           and as an owner message to the task-manager; refused for an autonomous
                                           session and for a decision question)
    tasks.py question close ID --reason R  a question that no longer needs the owner (D-102); one about a
                                           decision entry closes with the entry
    tasks.py inbox                         everything that needs the user's input
    tasks.py inbox list [--all]            the owner's messages from the dashboard (D-241): open ones
                                           (--all: the recent ones), newest first
    tasks.py inbox show ID                 one message in full, with its verdict, status and answer
    (In a question, notice or reply, a part between lines of ``` shows with a Copy button: for a command.)
    tasks.py inbox reply ID "answer" [--needs-input [--option O ...]]   answer it (the owner reads it on the dashboard);
                                           --needs-input: the reply asks the owner something or waits for
                                           their decision (it then shows under "Needs your input");
                                           --option: a suggested answer button, naming with a verb what it approves
    tasks.py inbox retry ID                send a failed message again (triage / delivery)
    tasks.py handoff write --session S --json BODY [--project P]   a compaction hand-off (D-144):
                                           BODY = JSON {summary, done, in_progress, next_steps,
                                           categories, owner_messages, in_flight, held_workers, lessons,
                                           working_notes, drop_working_notes, open_question_ids, notes}
                                           ("-" = read it from stdin)
    tasks.py handoff show [--session S] [--all] [--json]   the latest hand-off (--all: recent ones)
    tasks.py worker hold ID... | go ID...|--all | wait [ID] [--max S] | list
                                           hold background workers' reports across the hand-off + /clear
                                           (D-340, worker_hold.py): wait exits 0 = report now, 3 = still held, 4 = run from a worktree (use the main checkout)
    tasks.py worker carry ID... [--session S]  after a /clear: copy finished workers into this session so SendMessage
                                           can continue them (D-340, worker_carry.py); copies of the same project only
    tasks.py usage-recount AT [--reason R] [--apply]   count a stored usage sample again that counted transcripts
                                           twice after a move (dry run without --apply)
    tasks.py proposals [--project P] [--all | --status S] [--shadow] [--show ID]   agents' proposals for the
                                           task-manager (phase 5a A4, D-182): the open ones (proposed +
                                           postponed); --all: every one incl. the decided; --shadow: also the
                                           shadow week's old records (already applied)
    tasks.py runs [--project P] [--open] [--show ID]   agent runs (subagents, driven sessions) with their summaries
                                           (phase 5a A4, §3.8: every write of the run, direct ones too)
    tasks.py run-hook start|stop|deliver   the SubagentStart / SubagentStop hook (JSON payload on stdin): opens
                                           / closes the subagent's run as runner:hook; deliver: the PostToolUse
                                           hook on Agent (a foreground run's summary as additionalContext, a
                                           background launch's pending-proposals count; A5)
    tasks.py forward ID                    the task-manager passes an agent-blocked task's question on to the
                                           human inbox (until then the task is blocked but not in the inbox)
    tasks.py review ID approve|edit|reject|postpone [--note N] [--set KEY=VALUE ... | --payload JSON]
                                           decide a proposal: approve applies the write as the reviewer; edit
                                           lays the fields over the proposed ones (KEY=VALUE is JSON when it
                                           parses, else text); reject needs a note; a stale version is a
                                           conflict (edit onto the current state or reject)
    tasks.py automation [status]           is automation paused (D-234/D-235), why, since when: the
                                           install-wide pause and every paused project (D-244)
    tasks.py automation resume [--project P | --all]   clear the install-wide pause (after looking
                                           at the error it names); --project: that project's pause
                                           only; --all: the install-wide one and every project's
    tasks.py automation pause [REASON] [--project P]   pause every runner (or one project's) by hand
    tasks.py driven list [--all]           the sessions AFClaude drives (phase 3b): kind, tmux name, project
    tasks.py driven check                  rows vs. the task-managers and the live tmux sessions (exit 1
                                           on a mismatch)
    tasks.py run-now work PROJECT          run now (phase 3b S5, D-153): continue the project's task-manager
                                           at once, no window or budget gate (refused while it runs, at its
                                           limit or held by the owner; a project without one gets it created)
    tasks.py run-now continue SESSION      continue one stalled session now (no decision needed)
    tasks.py run-now review                a one-off usage review now, without its quota wait
    tasks.py run-now list [--all]          the open requests (--all: the recent ones, with their outcome)
    tasks.py sprint start [--project P] [--mode week-full|extra-reset] [--stop-pct N]
                                           sprint mode (D-403/D-404; docs/sprint_plan.md): queue a sprint for the
                                           project's task-manager (default: this directory's project); S1 only records
                                           the row, the runner's keep-warm / resume job comes with S2
    tasks.py sprint stop [--project P] [--reason TEXT]   queue the end of the project's open sprint
    tasks.py goal set (--promo-ends DAY | --full-by "DAY HH:MM") [--reserve PCT | --reserve-sessions N]
                                           the running week full by a set date (D-681, docs/full_by_date_design.md):
                                           --promo-ends = midnight the day before that day; the reserve stays free
                                           for you until the weekly reset (D-682)
    tasks.py goal show | clear             the goal and what it means now | back to the normal rules
    tasks.py sprint status                 the open sprint (and the recent ones), its stop and the usage now
    tasks.py doc list [--project P]        the project's docs in the DB (phase 2d, project_docs.py)
    tasks.py doc show NAME [--project P] [--entries N]   a doc's text (--entries: its newest entries)
    tasks.py doc append NAME TEXT|- [--project P]   add an entry to progress|exceptions|alerts
                                           (a newline is added if TEXT doesn't end with one)
    tasks.py doc set NAME TEXT|- [--project P] [--version N]   replace goals / review:<name> (or rewrite a log)
    tasks.py doc import [--repo DIR] [--project P] [--force]   take hand edits of the files into the DB (also every 10 min)
    tasks.py doc export [--repo DIR] [--project P] [--check]   regenerate PROGRESS.md, GOALS.md,
                                           EXCEPTIONS.md from the DB (D-181; run before committing)
    tasks.py decision tldr [--all]         the owner's decisions in the DB (D-242, decisions.py): one
                                           line per current one (--all: done/superseded too)
    tasks.py decision find KW... [--all] [--limit N]   full entries matching any keyword or phrase
                                           (keyword matches first, then full-text hits; default 10)
    tasks.py decision show ID              one decision's full entry (D-NNN / M-NNN)
    tasks.py decision keywords ID add|remove KW...   keep a decision's keywords current (audited;
                                           kept apart from the imported Keywords line)
    tasks.py decision topics [ID add|remove T...]   an entry's topics (D-284: free keywords, "all" allowed,
                                           keep few); without ID: every topic in use, with counts
    tasks.py decision add --title T --topic T... --author owner|task-manager --project NAME|none
                          [--words W ...] [--from inbox:N|chat:S:UUID] [--supersedes ID ...]   write a decision into the DB
                                           (owner: active at once, exact --words required, D-285; task-manager:
                                           active at once, D-322; --supersedes: owner's entries it replaces,
                                           then it waits as a proposal for the owner's confirmation and they
                                           are deleted on it). A session AFClaude
                                           launched (CLAUDE_GUARD_DISABLE=1) records author owner only
                                           against an owner message of its own session that contains every
                                           --words quote (--from when several do; the date and source come
                                           from that message), confirms only against one that names the id,
                                           and may not change the owner's entries (D-104)
    tasks.py decision move --project NAME|none ID...|--from-file FILE [--dry-run] [--reason R]
                                          move decisions to a project, all or nothing (audited)
    tasks.py decision edit|expire|delete|confirm ID ...   overwrite fields (not the words or summary of an
                                           owner's entry), remove an expired one-off or one that no longer
                                           applies (audited with the old text), the owner's confirmation of a
                                           proposal
    tasks.py decision judge NEW OLD VERDICT           the judging of add, for two saved entries
    tasks.py decision resolve ID ID2 --keep ID|both [--words W]   settle an open conflict (D-588)
    tasks.py decision ask ID ID2 [--note T]   ask again about one the answer didn't settle
    tasks.py decision area TOPIC...        their current decisions, short, in pages (number, title, words)
    tasks.py decision long-titles          entries whose title is over the limit (reads only)
    tasks.py decision uncovered --since "YYYY-MM-DD [HH:MM]"   owner messages with parts no entry quotes
    tasks.py decision covered REF --in D-n | --nothing WHY [--part ID]   mark such a part (D-588)
    tasks.py decision link ID refines|requires|conflicts TO [--remove]   relate two decisions
    tasks.py refusals [--all] [--project P]   permission prompts refused during runs, by cause (D-425)
    tasks.py refusals show ID | solve ID --note TEXT | reopen ID
    tasks.py notice post --title T --text TEXT|- [--project P]   a notice for the owner on the
                                           dashboard (D-306), shown until the owner dismisses it
    tasks.py notice list [--all]           the notices still shown (--all: the dismissed ones too)
    tasks.py notice dismiss ID [--reason TEXT] [--solved | --replaced-by N]   dismiss one (the owner; the
                                           dashboard's Dismiss button; the project's task-manager once it no longer
                                           holds: a reason, and solved or replaced; notice post --replaces M does
                                           post and replace at once)
    tasks.py machine code [--user ID] [--ttl MINUTES]   a one-time registration code for a machine user
                                           (phase 5a, D-195): shown once, valid 15 minutes (--ttl up to 60), single use;
                                           --user: re-issue the token of that machine
    tasks.py machine register <URL> [CODE] [--file F] [--force]   on another computer (no database): spend a code
                                           over the dashboard's API and write the token file; CODE is asked
                                           for when left out (machine_remote.py)
    tasks.py machine register [CODE] [--label L] [--file F | --print]   spend a code: a machine user (label = L or the
                                           hostname, no access until granted) and its token, written to the
                                           token file (mode 0600; --file F: elsewhere, --print: show it once
                                           instead; an existing file is kept unless --force)
    tasks.py machine register-host [--label L] [--file F]   this host's machine user, its token file and the owner
                                           grant in one step (phase 5a A7; the owner in a plain shell, refused
                                           inside a Claude session)
    tasks.py machine list | rename ID LABEL | revoke ID   the machine users, their tokens and grants
    tasks.py grant set USER --owner | --project P --level viewer|editor|manager   give a user the owner role
                                           or a level on a project (D-172, D-192); making an owner alerts
    tasks.py grant remove USER --owner | --project P   take a manual grant away (the last manual person
                                           owner stays, D-183)
    tasks.py grant list [--user ID]        the grants (source manual or oidc:<group>), users by id

Tasks are the stages of a project; projects form a ranked list. Execution
order: every high stage (by project rank, then stage), then every medium one,
then every low one; only pending tasks are ready. A project P is a name or a
directory ("." = here; a directory maps to the project whose path is it or its
closest parent). add/edit with an unknown P create that project at the bottom.

SESSION is a session id or unique prefix. A project MATCH is a path (the
session's cwd or a parent dir; "." = here) or a ~/.claude/projects dir name
(those start with "-": put "--" before it, e.g. rule add project -- -mnt-x ignore).
--json prints machine-readable output. Times are shown in Europe/Berlin.
inbox and decide first run stalled.py's incremental scan (--no-scan skips it).
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import textwrap
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import store  # noqa: E402  (reads)
import decisions  # noqa: E402  (pure: the entry text, the writing rules)
import actions  # noqa: E402  (every write: validation, one transaction, audit row)
import manager_launch  # noqa: E402  (D-260: the task-manager launch choices)
import files  # noqa: E402  (what `file list` shows; files.sweep after a removal)
import identity  # noqa: E402  (phase 5a A2: who is acting)
import machine_remote  # noqa: E402  (phase 6a S10: registering over the dashboard's API)
import host as host_mod  # noqa: E402  (register-host is refused in the container)
import permissions  # noqa: E402  (FOR_ALL; decision move --dry-run's verdict)
import proposals  # noqa: E402  (phase 5a A4: the run summary text)
import pictures  # noqa: E402  (D-428: --image files)
import schedule  # noqa: E402  (the owner's time zone)
import week_goal  # noqa: E402  (pure: the week full by a set date, D-681)
import delivery  # noqa: E402  (phase 5a A5: run summaries into the task-manager's context)
import worker_hold  # noqa: E402  (D-340: hold workers across the hand-off + /clear)
import worker_carry  # noqa: E402  (D-340: continue a finished worker after a /clear)
import inbox  # noqa: E402  (who wrote a message)
import owner_words  # noqa: E402  (another person's words as data)

BERLIN = ZoneInfo("Europe/Berlin")


def berlin(s: str | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    dt = store.parse_iso(s)
    return dt.astimezone(BERLIN).strftime(fmt) if dt else "-"


def cut(s, n):
    s = (s or "").replace("\n", " ")
    return s if len(s) <= n else s[:n - 1] + "…"


def short_project(p):
    return os.path.basename(p.rstrip("/")) or p if p and p.startswith("/") else (p or "-")


def dump(obj):
    print(json.dumps(obj, indent=1, ensure_ascii=False))


# ---------------------------------------------------------------- output

def stage_label(t):
    return f"{t['project_rank']}.{t['stage_seq']}" if t.get("project_id") else "-"


def print_tasks(rows, numbered=False):
    if not rows:
        print("no tasks")
        return
    num = f"{'#':>3}  " if numbered else ""
    print(f"{num}{'id':>4}  {'prio':6}  {'status':11}  {'project':16}  {'stage':5}  {'updated':16}  title")
    for i, t in enumerate(rows, 1):
        title = ("[backlog] " if t["kind"] == "backlog_project" else "") + t["title"]
        num = f"{i:>3}  " if numbered else ""
        print(f"{num}{t['id']:>4}  {t['priority']:6}  {t['status']:11}  {cut(short_project(t['project']), 16):16}  "
              f"{stage_label(t):5}  {berlin(t['updated_at']):16}  {cut(title, 70)}")


def print_projects(rows):
    if not rows:
        print("no projects")
        return
    print(f"{'rank':>4}  {'open':>4}  {'ready h/m/l':11}  {'name':20}  path")
    for p in rows:
        r = p["ready"]
        print(f"{p['rank']:>4}  {p['open']:>4}  {r['high']:>3}/{r['medium']}/{r['low']:<5}  "
              f"{cut(p['name'], 20):20}  {p['path'] or '-'}"
              + (f"  (managed by {p['manager_session'][:8]})" if p.get("manager_session") else "")
              + launch_text(p))


def launch_text(p):
    """"  [model M, effort E]" for a project whose task-manager launch is set (D-260), else ""."""
    set_ = [f"{k} {p[f'manager_{k}']}" for k in ("model", "effort") if p.get(f"manager_{k}")]
    return f"  [task-manager {', '.join(set_)}]" if set_ else ""


def event_text(e):
    d = e["detail"] or {}
    ev = e["event"]
    if ev in ("priority", "moved"):
        return f"{d.get('from')} -> {d.get('to')}" + (f" (whole {d['via']})" if d.get("via") else "")
    if ev in ("updated", "migrated"):
        return ", ".join(f"{k}: {cut(str(v[0]), 25)} -> {cut(str(v[1]), 25)}" if isinstance(v, list)
                         else f"{k}: {cut(str(v), 25)}" for k, v in d.items())
    if ev == "created":
        return (f"prio {d.get('priority')}, {d.get('kind')}" + (f", project {d['project']}" if d.get("project") else "")
                + (f", by {d['created_by_session'][:8]}" if d.get("created_by_session") else ""))
    parts = [f"from {d['from']}"] if d.get("from") else []
    for k in ("question", "answer", "session", "summary", "reason", "waits_for"):
        if d.get(k):
            parts.append(f"{k}: {cut(d[k], 70)}")
    return "; ".join(parts)


def print_task(t, events):
    kind = " [backlog project]" if t["kind"] == "backlog_project" else ""
    print(f"#{t['id']}  {t['title']}{kind}")
    stage = (f", stage {t['stage_seq']} of project #{t['project_rank']} {t['project']}" if t["project_id"]
             else ", no project")
    print(f"  status {t['status']}, priority {t['priority']}{stage}")
    by = f" by {t['created_by_session']}" if t["created_by_session"] else ""
    print(f"  created {berlin(t['created_at'])}{by}, updated {berlin(t['updated_at'])}")
    if t["assigned_session"]:
        print(f"  session {t['assigned_session']}")
    if t.get("waits_for"):
        print(f"  waits for: {t['waits_for']}")
    if t["blocked_question"]:
        print(f"  question ({berlin(t['blocked_at'])}): {t['blocked_question']}")
    if t["answer"]:
        print(f"  answer   ({berlin(t['answered_at'])}): {t['answer']}")
    if t["result_summary"]:
        print(f"  result   ({berlin(t['done_at'])}): {t['result_summary']}")
    if t["description"]:
        print("  description:")
        for ln in t["description"].splitlines():
            print(f"    {ln}")
    print("  history (Berlin):")
    for e in events:
        print(f"    {berlin(e['ts'])}  {e['event']:9}  {event_text(e)}")


def print_session_line(s):
    kind = s.get("stall_kind") or "?"
    print(f"  {s['session_id'][:8]}  {kind} limit, stalled {berlin(s.get('stalled_since'))}, "
          f"resets {berlin(s.get('stall_reset_at'))}{'  (own)' if s.get('own') else ''}")
    print(f"      {cut(s.get('title') or '(untitled)', 50)}  {s.get('cwd') or '-'}")


SESSION_JSON = ("session_id", "title", "cwd", "project_dir", "own", "stalled_since", "stall_kind",
                "stall_reset_at", "stall_text", "hits", "last_hit", "path", "decision", "decision_source")


def session_json(s: Mapping[str, Any]) -> dict[str, Any]:
    d = {k: s.get(k) for k in SESSION_JSON}
    d["own"] = bool(d["own"])
    d["stall_reset_at_berlin"] = berlin(s.get("stall_reset_at"), "%Y-%m-%d %H:%M %Z") \
        if s.get("stall_reset_at") else None
    return d


def print_inbox(box):
    bt, us = box["blocked_tasks"], box["undecided_sessions"]
    if not bt and not us:
        print("nothing needs your input")
        return
    if bt:
        print(f"{len(bt)} blocked task(s), answer with: tasks.py answer ID \"...\"")
        for t in bt:
            print(f"  #{t['id']}  {t['priority']}  {cut(short_project(t['project']), 16)}  {cut(t['title'], 60)}")
            print(f"      Q ({berlin(t['blocked_at'])}): {t['blocked_question']}")
    if us:
        print(f"{len(us)} undecided stalled session(s), decide with: tasks.py decide ID continue|ignore")
        for s in us:
            print_session_line(s)


def print_rules(rules):
    if not rules:
        print("no standing rules")
        return
    print(f"{'id':>3}  {'scope':7}  {'decision':8}  {'created':16}  match  (note)")
    for r in rules:
        note = f"  ({r['note']})" if r["note"] else ""
        print(f"{r['id']:>3}  {r['scope']:7}  {r['decision']:8}  {berlin(r['created_at']):16}  {r['match']}{note}")


# ---------------------------------------------------------------- commands

def resolve_session(conn: sqlite3.Connection, prefix: str) -> str:
    m = store.find_sessions(conn, prefix)
    if len(m) == 1:
        return m[0]["session_id"]
    if len(m) > 1:
        raise store.NotFound(f"{len(m)} sessions match {prefix!r}: "
                             + ", ".join(x["session_id"][:13] for x in m[:10]))
    if len(prefix) == 36:       # full uuid of a session the scan hasn't seen (session rules only)
        return prefix
    raise store.NotFound(f"no session matches {prefix!r}")


_WHO: tuple[Any, identity.Identity] | None = None


def who(conn):
    """This process's principal (identity.py: cli for a shell; a Claude session's machine user,
    task-manager or agent), resolved once per connection. `autonomous` (CLAUDE_GUARD_DISABLE=1, which every
    session AFClaude launches carries, or a session id the registry knows) is what the decision commands
    refuse what MCP refuses it (confirm, the owner's entries, author owner: actions.decision_autonomous)."""
    global _WHO
    if _WHO is None or _WHO[0] is not conn:
        _WHO = (conn, identity.cli_identity(conn))
    return _WHO[1]


def act(conn, action, /, **params):
    """One write through the shared write path (actions.py), as this process's principal."""
    w = who(conn)
    return actions.perform(conn, action, params, actor=w.actor, via="cli", autonomous=w.autonomous, session=w.session)


def visible(conn, what, rows, project_of, public_global=False):
    """A listing as this process's principal may see it (actions.read_filter, phase 5a A3)."""
    w = who(conn)
    return actions.read_filter(conn, w.actor, w.session, what, rows, project_of, public_global=public_global)


def run_roles(args):
    """`roles mode`: the role rules are always enforced (permissions.py, phase 5a A8). Kept because the standing
    rules and notes name it."""
    if args.json:
        return print(json.dumps({"roles_enforce": "on", "problem": None}))
    return print("roles_enforce: on")


def print_proposal(p, names, full=False):
    """One proposal: a line, and with `full` its payload (the exact params the approval would apply)."""
    mark = " [applied in the shadow week]" if p["shadow"] else ""
    print(f"P-{p['id']:<4} {p['status']:<9} {names.get(p['project_id'], '-'):<14} {p['actor']}  {p['summary']}{mark}")
    if full:
        print(f"       proposed {berlin(p['created_at'])}" + (f", {p['status']} by {p['reviewer']}: {p['note'] or ''}"
                                                              if p["decided_at"] else ""))
        print("       payload: " + json.dumps(p["payload"], ensure_ascii=False))


def run_proposals(conn, args):
    """Phase 5a A4 (D-182, D-188): the agents' proposals waiting for the task-manager, and its decision on them."""
    names = {p["id"]: p["name"] for p in store.list_projects(conn)}
    if args.cmd == "review":
        payload = json.loads(args.payload) if args.payload else None
        if args.set:
            payload = dict(payload or {})
            for kv in args.set:
                k, sep, v = kv.partition("=")
                if not sep or not k:
                    raise ValueError(f"--set wants KEY=VALUE, got {kv!r}")
                try:
                    payload[k] = json.loads(v)
                except ValueError:
                    payload[k] = v
        r = act(conn, "proposal.review", proposal_id=args.id, decision=args.decision, note=args.note, payload=payload)
        return dump(r) if args.json else print(f"P-{r['proposal_id']}: {r['status']}")
    if args.show is not None:
        p = store.get_proposal(conn, args.show)
        if p is None or not visible(conn, "proposals", [p], lambda r: r["project_id"]):
            raise store.NotFound(f"no proposal P-{args.show}")
        return dump(p) if args.json else print_proposal(p, names, full=True)
    pid = None
    if args.project:
        pid = doc_project(conn, args.project)["id"]
    rows = store.list_proposals(conn, project_id=pid, status=args.status, open_only=not (args.all or args.status),
                                include_shadow=args.shadow or bool(args.all or args.status))
    rows = visible(conn, "proposals", rows, lambda r: r["project_id"])
    if args.json:
        return dump(rows)
    if not rows:
        return print("no open proposals" if not (args.all or args.status) else "no proposals")
    for p in rows:
        print_proposal(p, names)
    return None


HOOK_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def hook_is_inert(args) -> bool:
    """True when `run-hook` runs somewhere that isn't the live install: this checkout is not the live repo (its .git
    is no directory: a linked worktree, or a copy) and the DB it would use doesn't exist. The harness fires the hook
    of the checked-in settings in every session started inside such a checkout; there it is a no-op (the checkout
    has no runs to record). The live checkout with a missing DB is NOT inert: a lost or mis-mounted data
    volume stays an error and an alert (D-235, D-171/D-187), as does a DB that exists but can't be opened. A
    non-live checkout pointed at an existing DB (--db / AFCLAUDE_DB) records as usual."""
    live = os.path.isdir(os.path.join(HERE, ".git"))
    db = db_file(args)
    return not live and not (db and os.path.isfile(db))


def db_file(args) -> str | None:
    """The database file this command would open (--db, $AFCLAUDE_DB, else AFCLAUDE_DATA/afclaude.db); None when
    none can be named because AFCLAUDE_DATA is not set (it has no default, D-180). Only the callers that treat
    "no database here" as a local answer (a worktree) use this; every other path lets store raise DataDirError."""
    try:
        return args.db or store.DB_PATH
    except store.DataDirError:
        return None


def linked_worktree_without_db(args, dir_only: bool = False) -> str | None:
    """The main checkout's path when this tasks.py runs from a linked git worktree (its .git is a file naming the
    main repo's git dir) and the DB it would open doesn't exist; else None. A worktree has no data/ and no DB by
    design, so a "database missing" there is the wrong place, not a lost volume: the command fails locally and
    pushes no alert (the false alarm of 16.11.). The marker is the .git FILE only: the live checkout (.git is a
    directory) and a plain copy or image without .git keep the D-171/D-235 alert for a missing DB, as does a
    worktree pointed at an existing DB (--db / AFCLAUDE_DB)."""
    git = os.path.join(HERE, ".git")
    db = db_file(args)
    if dir_only and db:             # `worker`: only the holds' folder (next to the DB) matters, not the file
        db = db if os.path.isdir(os.path.dirname(os.path.abspath(db))) else None
    if not os.path.isfile(git) or (db and (dir_only or os.path.isfile(db))):
        return None
    try:
        with open(git, encoding="utf-8") as f:
            line = f.readline().strip()
    except OSError as e:
        raise ValueError(f"can't read {git}: {e}") from e
    gitdir = line[len("gitdir:"):].strip() if line.startswith("gitdir:") else ""
    marker = os.sep + ".git" + os.sep + "worktrees" + os.sep
    if marker not in gitdir:
        raise ValueError(f"{git} is no linked-worktree pointer ({line[:80]!r}): can't tell the main checkout")
    return gitdir.split(marker)[0]


def run_hook(conn, args):
    """Phase 5a A4 (§3.3, §3.8): the SubagentStart / SubagentStop hook. The payload (stdin JSON) names the parent
    session, the subagent and its type. A subagent with no type (a helper agent of an interactive session) and a
    session that is no AFClaude task-manager or driven session are not runs: nothing is written. A payload
    that doesn't parse, or a call from inside a subagent (it would be an agent opening runs), is an error
    (D-235). Acts as runner:hook (the hook is the harness, not the agent)."""
    if os.environ.get("AFCLAUDE_AGENT_ID"):
        raise ValueError("run-hook is the harness's hook, not for an agent to call")
    try:
        payload = json.loads(sys.stdin.read())
    except ValueError as e:
        raise ValueError(f"the hook payload is not JSON: {e}") from e
    if not isinstance(payload, dict):
        raise ValueError("the hook payload needs session_id and agent_id")
    if args.hook == "deliver":                         # PostToolUse on Agent: the run's summary into the context
        context, note = delivery.agent_hook(conn, payload)
        if context:
            return print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                            "additionalContext": context}}, ensure_ascii=False))
        return print(note)
    session, agent = payload.get("session_id"), payload.get("agent_id")
    if not isinstance(session, str) or not HOOK_ID_RE.match(session) \
            or not isinstance(agent, str) or not HOOK_ID_RE.match(agent):
        raise ValueError("the hook payload needs session_id and agent_id")
    if not payload.get("agent_type"):
        return print("no run: a subagent with no type is a helper agent")
    if store.run_project(conn, session) is None:       # start and stop alike: no write transaction for a stranger
        return print(f"no run: {session} is neither a task-manager nor a driven session of a project")
    params = {"session": session, "agent_id": agent}
    if args.hook == "stop":
        r = actions.perform(conn, "run.close", params | {"reason": "SubagentStop"}, actor="runner:hook", via="runner")
        return print(f"run {r['id']} closed" if r else "no open run for this subagent (a stop with no start)")
    r = actions.perform(conn, "run.open", params, actor="runner:hook", via="runner")
    return print(f"run {r['id']} open")


def run_runs(conn, args):
    """Phase 5a A4 (§3.8): the agent runs and their summaries."""
    names = {p["id"]: p["name"] for p in store.list_projects(conn)}
    if args.show is not None:
        r = store.get_agent_run(conn, args.show)
        if r is None or not visible(conn, "runs", [r], lambda x: x["project_id"]):
            raise store.NotFound(f"no run {args.show}")
        if args.json:
            return dump(r)
        if r["summary"] is None:
            return print(f"run {r['id']} ({r['kind']} {r['session_id']}) is still open since {berlin(r['started_at'])}")
        return print(proposals.summary_text(r["summary"]))
    pid = doc_project(conn, args.project)["id"] if args.project else None
    rows = visible(conn, "runs", store.list_agent_runs(conn, project_id=pid, open_only=args.open),
                   lambda x: x["project_id"])
    if args.json:
        return dump(rows)
    if not rows:
        return print("no runs")
    for r in rows:
        who_ = r["session_id"] + (f"/{r['agent_id']}" if r["agent_id"] else "")
        n = f"{r['summary']['write_count']} write(s)" + proposals.refused_text(r["summary"]) if r["summary"] else "open"
        print(f"run {r['id']:<5} {r['kind']:<8} {names.get(r['project_id'], '-'):<14} {who_}  "
              f"{berlin(r['started_at'])}  {n}  {r['end_reason'] or ''}")
    return None


def deliver(result):
    """The alerts an action returned (a new owner, a token seen from two hosts), pushed after its
    transaction (actions.deliver_alerts); a failure is an error the caller sees (D-235), the write stays."""
    try:
        actions.deliver_alerts(result)
    except Exception as e:      # noqa: BLE001 - reported, not swallowed: the change itself is committed
        raise ValueError(f"the change was saved but its alert failed: {type(e).__name__}: {e}") from e


# The machine token file (phase 5a A1, plan §3.3): where `machine register` leaves this host's token and the
# host-side MCP server will read it (A2). Mode 0600; AFCLAUDE_MACHINE_FILE overrides the path.
MACHINE_FILE = os.environ.get("AFCLAUDE_MACHINE_FILE", os.path.expanduser("~/.config/afclaude/machine.json"))


def secure_token_dir(d: str) -> None:
    """The token's directory must not be writable by others and must be the user's own (identity.read_token and the
    host wrapper ignore a token in any other): an existing one of this user's with group/world write (a umask 002
    host) gets go-w now, with a note; one of another user is refused, with the reason. The current directory (a
    bare --file name), the home directory and a symlink are never changed this way: refused, naming the fix.
    Read errors surface (D-235)."""
    st = os.stat(d)
    if st.st_uid != os.getuid():
        raise ValueError(f"{d} is not owned by this user: the token in it would be ignored (identity.read_token). "
                         "Use a directory of your own (AFCLAUDE_MACHINE_FILE or --file)")
    if st.st_mode & 0o022:
        real, a = os.path.realpath(d), os.path.abspath(d)
        if real == os.path.realpath(os.getcwd()):
            what = "the current directory"
        elif real == os.path.realpath(os.path.expanduser("~")):
            what = "your home directory"
        elif real != os.path.join(os.path.realpath(os.path.dirname(a)), os.path.basename(a)):
            what = f"a symlink (to {real})"      # its last component resolves elsewhere (also link/. or link/x/..)
        else:
            what = ""
        if what:
            raise ValueError(f"{d} can be written by others, and it is {what}: its mode is not changed here. Put the "
                             "token in a directory of its own (--file <dir>/machine.json, default "
                             "~/.config/afclaude/machine.json), or chmod go-w the directory yourself")
        try:
            os.chmod(d, st.st_mode & ~0o022)
        except OSError as e:
            raise ValueError(f"{d} can be written by others and could not be fixed ({e.strerror}): chmod go-w it, "
                             "or the token in it would be ignored") from e
        print(f"note: {d} could be written by others; made it go-w (a token in it would be ignored otherwise)")


def machine_file_free(path: str, force: bool) -> None:
    """Refuse before registering when the token file can't be written (the code would be spent and the
    token lost)."""
    if os.path.lexists(path) and not force:
        raise ValueError(f"{path} exists: this machine has a token already (--force replaces it, --print shows "
                         "the new one instead)")
    if os.path.isdir(path):
        raise ValueError(f"{path} is a directory: give the token file's own path")
    d = os.path.dirname(path) or "."
    os.makedirs(d, mode=0o700, exist_ok=True)
    secure_token_dir(d)
    if not os.access(os.path.dirname(path) or ".", os.W_OK):
        raise ValueError(f"{path} is not writable")


def write_machine_file(path: str, rec: dict, replace: bool = True) -> None:
    """The token file: a temp file (0600, O_EXCL) renamed into place. `replace=False` never overwrites a file that
    is there (a concurrent run's token stays): FileExistsError."""
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(rec, fh, indent=1)
            fh.write("\n")
        if replace:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)           # fails if the path exists (no overwrite)
            os.unlink(tmp)
    except BaseException:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        raise


def _undo_registration(conn, r, why):
    """register-host failed after the machine user was registered: revoke it (its token with it), so the owner
    re-runs the command; when even that fails, say exactly what is left and how to finish by hand."""
    try:
        act(conn, "machine.revoke", user_id=r["user_id"])
    except Exception as e2:      # noqa: BLE001 - the error below tells the owner what state is left
        raise ValueError(f"{why}; undoing the registration failed too ({type(e2).__name__}: {e2}): machine "
                         f"{r['user_id']} exists. Fix: `machine revoke {r['user_id']}`, then run register-host "
                         f"again; or `grant set {r['user_id']} --owner` and put this token, shown once, in the "
                         f"token file: {r['token']}") from e2
    raise ValueError(f"{why}; the registration was undone (machine {r['user_id']} revoked): nothing is left, "
                     "run register-host again")


def register_host(conn, args):
    """Phase 5a A7 (D-290, D-330): this host's machine user in one step, for the owner at a plain shell: a
    registration code, the machine user, the owner grant, then its token written to the token file (a failure of
    the grant or the file revokes the new user again). Refused inside a Claude session (its env or the hook's
    agent id is set: a session must not hand itself an owner credential, plan A7; only a guard rail, a shell
    is full control, D-290), inside the container (the token belongs to the host: K2), when this host has a
    machine user already (a lost token is re-issued with `machine code --user ID`), or when the token file
    can't be written (checked before the code is spent)."""
    import roles
    env = os.environ
    if host_mod.in_container():
        raise ValueError("machine register-host registers the host, not the container: run it in a plain shell on "
                         "the host itself (python3 tasks.py machine register-host)")
    if identity.in_claude_session(env) or env.get(identity.AGENT_VAR):
        raise ValueError("machine register-host is run by the owner in a plain shell, not inside a Claude session "
                         "(a session must not give itself an owner credential): open a terminal on this host and run "
                         "it there")
    if who(conn).kind != "host":
        raise ValueError(f"machine register-host needs the host owner (this is {who(conn).actor})")
    host = identity.host_name()
    have = store.host_machine_users(conn, host)
    if have:
        # another computer can have registered under this host's name (S10): never advise the grant unchecked
        raise ValueError(f"a machine user registered under this host's name exists already (#{have[0]}): nothing "
                         "registered. If that wasn't this host (`machine list`; a computer names itself), remove it: "
                         f"`machine revoke {have[0]}`, then run register-host again. If it was, a lost token: "
                         f"`machine code --user {have[0]}`, then `machine register CODE --force` here; only after "
                         f"that the grant: `grant set {have[0]} --owner`")
    path = args.file or MACHINE_FILE
    machine_file_free(path, False)
    code = roles.new_registration_code()
    act(conn, "machine.code", code_sha256=roles.code_sha256(code))
    r = actions.register_machine(conn, code, host, actor=who(conn).actor, via="cli", label=args.label)
    try:
        g = act(conn, "grant.set", user_id=r["user_id"], scope="owner")
    except Exception as e:       # noqa: BLE001 - undone or reported with the fix, never half-done silently
        _undo_registration(conn, r, f"the owner grant for machine {r['user_id']} failed ({type(e).__name__}: {e})")
    try:
        write_machine_file(path, {"token": r["token"], "user_id": r["user_id"], "label": r["label"],
                                  "token_id": r["token_id"], "hostname": host}, replace=False)
    except OSError as e:
        _undo_registration(conn, r, f"the token file {path} could not be written ({type(e).__name__}: {e})")
    out = {"user_id": r["user_id"], "label": r["label"], "token_id": r["token_id"], "file": path, "owner": True}
    done = (f"machine {r['user_id']} ({r['label']}) registered for this host and granted the owner role; "
            f"token written to {path}\nSessions that start from now on act as machine:{r['user_id']} (owner).")
    try:
        deliver(g)
    except ValueError as e:      # everything else is done: say so
        raise ValueError(f"{e}. The registration itself is complete: {done}") from e
    if args.json:
        return dump(out)
    return print(done)


def ask_code():
    """A registration code left off the command line (where it shows in the history and process list)."""
    if sys.stdin.isatty():
        code = getpass.getpass("Registration code (not shown): ")
    else:
        code = sys.stdin.readline()
    if not code.strip():
        raise ValueError("no registration code given")
    return code.strip()


def register_remote(args):
    """Phase 6a S10: `machine register <URL> [CODE]` on a computer with a checkout and no database. Everything
    that can fail here is checked before the code is sent; the token is only ever written to its file."""
    if args.print or args.label:
        raise ValueError("--print and --label are for registering on the AFClaude host, not over its address")
    server = machine_remote.parse_url(args.target)
    path = args.file or MACHINE_FILE
    if os.path.lexists(path) and not args.force:
        raise ValueError(f"{path} exists: this machine has a token already (--force replaces it); {path} is "
                         "unchanged and the code is not used")
    machine_file_free(path, True)
    code = args.code.strip() if args.code else ask_code()
    host = identity.host_name()
    r = machine_remote.register(server, code, host)
    try:
        write_machine_file(path, {"token": r.token, "user_id": r.user_id, "label": r.label, "token_id": r.token_id,
                                  "hostname": host}, replace=args.force)
    except OSError as e:     # the token is not printed: a new code, and an orphan machine goes (a re-issued one stays)
        fix = (f"on the AFClaude host: `afclaude machine code --user {r.user_id}`" if r.reissued else
               f"and remove machine {r.user_id} on the AFClaude host: `afclaude machine revoke {r.user_id}`")
        raise ValueError(f"the token file {path} could not be written ({type(e).__name__}: {e}); the code is used "
                         f"up. Ask for a new one, {fix}") from e
    if args.json:
        return dump({"user_id": r.user_id, "token_id": r.token_id, "label": r.label, "reissued": r.reissued,
                     "file": path})
    what = "re-issued for" if r.reissued else "registered"
    return print(f"machine {r.user_id} ({r.label}) {what}; token written to {path} (mode 0600).\n"
                 "It has no rights until an owner grants them.\n"
                 "Next, add the MCP server to Claude Code on this computer (this changes your Claude config, so you "
                 "run it):\n"
                 f"  {machine_remote.mcp_command(server, os.path.abspath(path))}\n"
                 "Claude Code reads the token from its file at each connection; keep the file where it is.\n"
                 "The address is the reverse proxy's /mcp route; through your own tunnel use the forwarded MCP "
                 "port instead (mcp_register.md).")


def run_machine(conn, args):
    """Phase 5a A1 (D-195, D-198): machine users: code | register | list | rename | revoke."""
    mc = args.machine_cmd
    if mc == "code":
        import roles
        code = roles.new_registration_code()
        params = {"code_sha256": roles.code_sha256(code), "ttl_minutes": args.ttl}
        if args.user is not None:
            params["user_id"] = args.user
        r = act(conn, "machine.code", **params)
        if args.json:
            return dump({**r, "code": code})
        return print(f"registration code (shown once, valid until {berlin(r['expires_at'])}, single use"
                     + (f", re-issues machine {r['user_id']}" if r["user_id"] else "") + f"):\n  {code}\n"
                     "on this host:            python3 tasks.py machine register <code>\n"
                     "on another computer:     python3 afclaude.py machine register <dashboard URL>   (asks for "
                     "the code)")
    if mc == "register":
        if args.code is not None:
            raise ValueError("the first argument is no address (https://host[:port]); a code alone goes there without "
                             "a second argument")       # not echoed: it may be the code
        code = args.target or ask_code()
        host = identity.host_name()          # the clone check compares against it (the container's own id is never one)
        path = args.file or MACHINE_FILE
        if not args.print:
            machine_file_free(path, args.force)
        r = actions.register_machine(conn, code, host, actor=who(conn).actor, via="cli", label=args.label)
        out = {k: v for k, v in r.items() if k != "token"}
        if args.print:
            out["token"] = r["token"]
        else:
            try:
                write_machine_file(path, {"token": r["token"], "user_id": r["user_id"], "label": r["label"],
                                          "token_id": r["token_id"], "hostname": host})
            except OSError as e:     # the code is spent: the token must not be lost with the error
                raise ValueError(f"the token file could not be written ({e}); the token, shown once: "
                                 f"{r['token']}") from e
            out["file"] = path
        if args.json:
            return dump(out)
        what = "re-issued for" if r["reissued"] else "registered"
        print(f"machine {r['user_id']} ({r['label']}) {what}: token #{r['token_id']}"
              + (f" written to {path}" if not args.print else f"\n  {r['token']}\n  (shown once)"))
        return print("no access until an owner grants it a role: tasks.py grant set "
                     f"{r['user_id']} --owner | --project P --level L") if not r["reissued"] else None
    if mc == "register-host":
        return register_host(conn, args)
    if mc == "list":
        rows = []
        for u in store.list_users(conn, "machine"):
            rows.append({**u, "tokens": store.list_machine_tokens(conn, u["id"]),
                         "grants": store.list_grants(conn, u["id"])})
        for r in rows:       # the hash never leaves the store
            for t in r["tokens"]:
                t.pop("token_sha256", None)
        if args.json:
            return dump(rows)
        if not rows:
            return print("no machine users")
        for u in rows:
            live = [t for t in u["tokens"] if not t["revoked_at"]]
            seen = max((t["last_seen_at"] or "" for t in live), default="")
            grants = ", ".join(grant_text(conn, g) for g in u["grants"]) or "no access"
            print(f"#{u['id']}  {u['label']}  {'REVOKED ' + berlin(u['revoked_at']) if u['revoked_at'] else 'active'}  "
                  f"tokens {len(live)}  last seen {berlin(seen) if seen else '-'}  {grants}")
        return None
    if mc == "rename":
        r = act(conn, "machine.rename", user_id=args.id, label=args.label)
    else:   # revoke
        r = act(conn, "machine.revoke", user_id=args.id)
    return dump(r) if args.json else print(f"machine {r['id']} ({r['label']}): "
                                           + ("revoked" if r["revoked_at"] else "renamed"))


def grant_text(conn, g):
    if g["scope"] == "owner":
        what = "owner"
    else:
        p = store.get_project(conn, g["project_id"])
        what = f"{g['level']} of {p['name'] if p else g['project_id']}"
    return what + ("" if g["source"] == "manual" else f" ({g['source']})")


def run_grant(conn, args):
    """Phase 5a A1 (D-172, D-192): grants: set | remove | list."""
    gc = args.grant_cmd
    if gc == "list":
        rows = store.list_grants(conn, args.user)
        if args.json:
            return dump(rows)
        if not rows:
            return print("no grants")
        for g in rows:
            u = store.get_user(conn, g["user_id"])
            print(f"#{g['id']}  user {g['user_id']} ({u['kind']} {u['label']}"
                  f"{', revoked' if u['revoked_at'] else ''})  {grant_text(conn, g)}")
        return None
    params = {"user_id": args.user, "scope": "owner" if args.owner else "project"}
    if not args.owner:
        params["project"] = project_ref(args.project)
    if gc == "set":
        params["level"] = args.level
        r = act(conn, "grant.set", **params)
    else:
        r = act(conn, "grant.remove", **params)
    deliver(r)
    if args.json:
        return dump(r)
    return print(f"grant #{r['id']} user {r['user_id']}: "
                 + ("removed" if r.get("removed") else "unchanged" if r.get("unchanged") else "set")
                 + f" ({'owner' if r['scope'] == 'owner' else r['level']})")


def maybe_scan(conn, args):
    if not args.no_scan:
        import stalled      # imports keepalive/usage_sampler; only needed here
        stalled.scan(conn, args.projects_dir)


def task_out(args, t):
    if args.json:
        dump(t)
    else:
        where = f"  {t['project']} stage {t['stage_seq']}" if t["project_id"] else ""
        waits = f"  (waits for: {t['waits_for']})" if t.get("waits_for") else ""
        print(f"#{t['id']}  {t['status']}  {t['priority']}{where}  {t['title']}{waits}")


def project_ref(p):
    """CLI project argument: '.', './x', '../x', '~/x' are directories (made absolute)."""
    if p is not None and (p == "." or p == ".." or p.startswith(("./", "../"))):
        return os.path.normpath(os.path.join(host_mod.caller_dir(), p))     # relative to $CLAUDE_PROJECT_DIR, else the cwd
    if p is not None and p.startswith("~"):
        return os.path.abspath(os.path.expanduser(p))
    return p


def run_project(conn, args):
    pc = args.project_cmd
    if pc == "list":
        rows = visible(conn, "projects", store.list_projects(conn), lambda p: p["id"])
        return dump(rows) if args.json else print_projects(rows)
    if pc == "show":       # D-374: the first-start line points here when the description is too long for it
        rows = visible(conn, "projects", [store._project_row(conn, project_ref(args.project))], lambda p: p["id"])
        if not rows:
            raise ValueError(f"project {args.project!r} is not visible to you")
        if args.json:
            return dump(rows[0])
        p = rows[0]
        print(f"{p['name']}  (path {p.get('path') or '-'})\n{p.get('description') or '(no description)'}")
        return None
    if pc == "add":
        p = act(conn, "project.add", name=args.name, description=args.description, path=project_ref(args.path),
                rank=args.rank)
    elif pc == "move":
        p = act(conn, "project.move", project=project_ref(args.project), rank=args.rank)
    elif pc == "edit":
        f = {k: v for k, v in (("name", args.name), ("description", args.description),
                               ("path", project_ref(args.path))) if v is not None}
        if args.manager is not None:   # "" clears it
            f["manager_session"] = resolve_session(conn, args.manager) if args.manager.strip() else None
        if not f:
            raise ValueError("nothing to change (use --name/-d/--path/--manager)")
        p = act(conn, "project.edit", project=project_ref(args.project), **f)
    elif pc == "delete":
        r = act(conn, "project.delete", project=project_ref(args.project), reason=args.reason)
        return dump(r) if args.json else print(f"project {r['name']} deleted")
    elif pc == "launch":
        if args.model is None and args.effort is None:
            v = manager_launch.view(conn, store._project_row(conn, project_ref(args.project)))
            return dump(v) if args.json else print(
                f"task-manager: model {v['model']} ({v['source']['model']}), effort {v['effort']} "
                f"({v['source']['effort']})")
        p = act(conn, "project.manager_launch", project=project_ref(args.project), model=args.model,
                effort=args.effort)
        if not args.json:
            v = p["launch"]
            return print(f"project {p['name']}: task-manager model {v['model']}, effort {v['effort']} "
                         "(from its next start/resume)")
    else:  # prio
        r = act(conn, "project.priority", project=project_ref(args.project), priority=args.priority)
        if args.json:
            return dump(r)
        return print(f"{r['project']}: {len(r['changed'])} open stage(s) set to {r['priority']}")
    if args.json:
        dump(p)
    else:
        print(f"project {p['name']}  rank {p['rank']}" + (f"  {p['path']}" if p["path"] else ""))


def run_handoff(conn, args):
    if args.handoff_cmd == "write":
        body = sys.stdin.read() if args.body == "-" else args.body
        sid = resolve_session(conn, args.session)
        h = act(conn, "handoff.write", session_id=sid, body=body, project=project_ref(args.project))
        return print(f"hand-off #{h['id']} saved for {h['session_id'][:8]} "
                     f"({len(h['body']['working_notes'])} working notes; {store.handoff_size(conn, h)}): HANDOFF SAVED")
    sid = resolve_session(conn, args.session) if args.session else None
    rows = store.list_handoffs(conn, sid, limit=20 if args.all else 1)
    if args.json:
        return dump(rows if args.all else (rows[0] if rows else None))
    if not rows:
        return print("no hand-off" + (f" for {sid[:8]}" if sid else ""))
    for h in rows:
        state = f"consumed {berlin(h['consumed_at'])} by {h['consumed_by_start']}" if h["consumed_at"] else "open"
        print(f"#{h['id']}  {h['session_id'][:8]}  {berlin(h['created_at'])}  {state}")
        print("   " + store.render_handoff(h))


EXPAND_NOTICE = ("(The full entry above is what to act on: a title, a list line or a summary names the topic "
                 "only, and an interpretation is not binding, D-176.)")


def decision_out(d):
    """A decision's full entry, plus what the DB adds: state, topics, links, changed keywords, and first what a
    reader must know before following it (conflict)."""
    print(d["body"])
    for m in store.decision_marks(d):
        print(f"- ({m})")
    if d["state"] == "proposed":
        print("- (proposed: not yet confirmed by the owner)")
    if d.get("confirmed_at"):
        print(f"- (confirmed by the owner, {berlin(d['confirmed_at'])}, via {d['confirmed_by']}: protected, "
              "changed only through the owner)")
    if d["topics"]:
        print(f"- (topics: {', '.join(d['topics'])})")
    if d["links"]:
        print(f"- (links: {', '.join(store.link_text(x) + ' ' + x['title'] for x in d['links'])})")
    if d["keywords_added"] or d["keywords_removed"]:
        print(f"- (keywords in the DB: {', '.join(d['effective_keywords'])})")


def category_line(conn, entries=(), topics=()):
    """Print the categories this session touches and has not loaded (D-705; start_list.category_note), if any."""
    import start_list
    w = who(conn)
    note = start_list.category_note(conn, w.session, w.agent_id, entries, topics)
    if note:
        print("\n" + note)


def changed_line(conn, *ids):
    """category_line for the decisions a command changed (one it removed is gone: none)."""
    found = [store.get_decision_entry(conn, i) for i in ids]
    return category_line(conn, [d for d in found if d is not None])


def decision_move_ids(args, target):
    """The ids to move: the ones named, or the rows of --from-file (tab-separated: id, target, ...) whose target
    is `target` (a project's name, None: for-all or none). -> (ids, {other target: rows skipped})."""
    if bool(args.ids) == bool(args.from_file):
        raise ValueError("name the decision ids or --from-file FILE, one of the two")
    if args.ids:
        return args.ids, {}
    wanted = {target.casefold()} if target is not None else {"for-all", permissions.FOR_ALL}
    ids, skipped = [], {}
    with open(args.from_file, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            cells = [c.strip() for c in line.rstrip("\n").split("\t")]
            if not any(cells) or (n == 1 and cells[0] == "id"):
                continue
            if len(cells) < 2 or not cells[0] or not cells[1]:
                raise ValueError(f"{args.from_file} line {n}: expected id<tab>target")
            if cells[1].casefold() in wanted:
                ids.append(cells[0])
            else:
                skipped[cells[1]] = skipped.get(cells[1], 0) + 1
    if not ids:
        raise ValueError(f"nothing to move: no row of {args.from_file} has the target {target or 'for-all'}"
                         f" ({sum(skipped.values())} rows have another one)")
    return ids, skipped


def decision_move(conn, args):
    """decision move: the audited action, or with --dry-run its plan and the matrix's verdict (no write)."""
    target = None
    if args.project != permissions.FOR_ALL:
        p = store.get_project(conn, args.project, nearest=False)
        if p is None:
            raise store.NotFound(f"no project {args.project!r}")
        target = p["name"]
    ids, skipped = decision_move_ids(args, target)
    params = {"ids": ids, "project": target, "reason": args.reason}
    if args.dry_run:
        plan = actions.plan_decision_move(conn, ids, target)
        w = who(conn)
        verdict = permissions.check(conn, "decision.move", params, w.actor, w.session)
        r = {"project": target, "moved": [d["id"] for d in plan["move"]], "already": plan["already"],
             "dry_run": True, "permission": verdict.outcome}
    else:
        r = act(conn, "decision.move", **params)
    r = dict(r, skipped=skipped)
    if args.json:
        return dump(r)
    where = f"project {target}" if target else "for all projects"
    print(f"{'would move' if args.dry_run else 'moved'} {len(r['moved'])} to {where}; "
          f"{len(r['already'])} already there")
    if r["moved"]:
        print(" ".join(r["moved"]))
    if skipped:
        print(f"skipped {sum(skipped.values())} rows of the file, their target is another one: "
              + ", ".join(f"{k} {n}" for k, n in sorted(skipped.items())))
    if args.dry_run:
        print(f"dry run, nothing written; permission for this caller: {r['permission']}")
    return None


def run_uncovered(conn, args):
    """decision uncovered: the owner's messages of a time span with parts no entry quotes."""
    if who(conn).actor.startswith("agent:"):
        raise actions.Forbidden("decision uncovered lists the owner's messages: not for an agent")

    def at(text):
        t = datetime.fromisoformat(text)
        return t if t.tzinfo else t.replace(tzinfo=decisions_berlin())

    rows = actions.decision_uncovered(conn, at(args.since), args.until and at(args.until), args.session or ())
    if args.json:
        return dump(rows)
    for r in rows:
        print(f"{r['ref']}  {r['at']}")
        print("\n".join(f"  [{x['part']}] {x['text']}" for x in r["parts"]))
    print(f"{len(rows)} message(s) with parts no entry quotes."
          + (" Mark: tasks.py decision covered REF --in D-n | --nothing WHY [--part ID]" if rows else ""))
    return None


def decisions_berlin():
    import decisions
    return decisions.BERLIN


def repeat_add(argv, e):
    """The refused `decision add` again, with a placeholder for everything still missing (nothing typed is lost)."""
    extra = [a for i in e.missing for a in ("--judge", f"{i}=VERDICT")]
    return shlex.join(["python3", "tasks.py", *argv, *extra])


def repeat_title(argv):
    """The refused `decision add` again with the title left to shorten."""
    out = list(argv)
    for i, a in enumerate(out):
        if a == "--title":
            out[i + 1] = "SHORTER TITLE"
        elif a.startswith("--title="):
            out[i] = "--title=SHORTER TITLE"
    return shlex.join(["python3", "tasks.py", *out])


def decision_write(conn, args):
    """decision add|edit|expire|delete|confirm|resolve|link|topics: one audited action each."""
    dc = args.decision_cmd
    if dc == "add":
        r = act(conn, "decision.add", title=args.title, topics=args.topic, author=args.author, words=args.words,
                summary=args.summary, scope=args.scope, source=args.source, interpretation=args.interpretation,
                date=args.date, status=args.status, keywords=args.keyword, project=args.project, slug=args.slug,
                supersedes=args.supersedes, ref=args.ref, session=os.environ.get("CLAUDE_CODE_SESSION_ID"),
                judged=args.judge, none_touch=args.none_touch, shown=args.shown)
    elif dc == "resolve":
        r = act(conn, "decision.resolve", decision=args.id, other=args.other, keep=args.keep, words=args.words,
                ref=args.ref, session=os.environ.get("CLAUDE_CODE_SESSION_ID"))
        if args.json:
            return dump(r)
        print(f"{r['newer']} / {r['older']} settled: {r['resolution']}")
        return changed_line(conn, r["newer"], r["older"])
    elif dc == "judge":
        r = act(conn, "decision.judge", decision=args.id, other=args.other, verdict=args.verdict)
        if args.json:
            return dump(r)
        asked = r.get("conflict_questions", {}).get(r["other"])
        print(f"{r['id']} against {r['other']}: {r['verdict']}" + (f", question #{asked}" if asked else ""))
        return changed_line(conn, r["id"])
    elif dc == "ask":
        r = act(conn, "decision.ask", decision=args.id, other=args.other, note=args.note)
        if args.json:
            return dump(r)
        return print(f"asked again about {r['newer']} / {r['older']}: question #{r['question_id']}")
    elif dc == "edit":
        fields = {k: getattr(args, k) for k in ("title", "date", "status", "summary", "words", "source", "scope",
                                                "interpretation", "slug") if getattr(args, k) is not None}
        if args.ref is None and args.words is not None:
            if len(args.words) > 1:
                raise ValueError("several --words go with --from (a change asked for on the Decisions page)")
            fields["words"] = args.words[0]
        if args.ref is not None:      # a change asked for under the decision on the Decisions page
            fields.update(ref=args.ref, session=os.environ.get("CLAUDE_CODE_SESSION_ID"), keywords=args.keyword,
                          judged=args.judge, none_touch=args.none_touch, shown=args.shown)
        r = act(conn, "decision.edit", decision=args.id, version=args.version, **fields)
    elif dc == "expire":
        r = act(conn, "decision.expire", decision=args.id, reason=args.reason, version=args.version, words=args.words,
                ref=args.ref, session=os.environ.get("CLAUDE_CODE_SESSION_ID"))
    elif dc == "delete":
        r = act(conn, "decision.delete", decision=args.id, reason=args.reason, version=args.version)
    elif dc == "confirm":
        r = act(conn, "decision.confirm", decision=args.id, version=args.version, ref=args.ref,
                session=os.environ.get("CLAUDE_CODE_SESSION_ID"))
    elif dc == "link":
        r = act(conn, "decision.link", decision=args.id, to=args.to, kind=args.kind,
                op="remove" if args.remove else "add")
    elif args.id is None:                       # topics: the ones in use
        counts = store.decision_topic_counts(conn)
        if args.json:
            return dump(counts)
        return print("\n".join(f"{n:>4}  {t}" for t, n in counts.items()) or "no topics yet")
    else:
        r = act(conn, "decision.topics", decision=args.id, op=args.op, topics=args.topics)
    if args.json:
        return dump(r)
    if r.get("deleted"):
        return print(f"{r['id']} removed ({r['reason']}); the old entry is in the audit log")
    parts = [f"{r['id']}"] + [f"{k}: {', '.join(v) if isinstance(v, list) else v}"
                              for k, v in r.items() if k in ("state", "topics", "links") and v]
    print(" ".join(parts[:1]) + (" (" + "; ".join(parts[1:]) + ")" if parts[1:] else ""))
    if r.get("where"):
        print(f"went to: {r['where']} (change: tasks.py decision move --project NAME|none {r['id']})")
    if r.get("evidence"):
        print(f"recorded against the owner's message {r['evidence']}")
    if r.get("uncovered"):
        print("No entry quotes these parts of that message yet. Store each wish among them, or mark it "
              f"(tasks.py decision covered {r['evidence']} --in D-n | --nothing WHY [--part ID]):")
        print("\n".join(f"  [{x['part']}] {x['text']}" for x in r["uncovered"]))
    if r.get("dropped"):
        print("left out of the earlier wording: " + " | ".join(f'"{x}"' for x in r["dropped"]))
    if r.get("replaced"):
        print(f"replaced (deleted, in the audit log): {', '.join(r['replaced'])}")
    for old, qid in (r.get("conflict_questions") or {}).items():
        print(f"OPEN CONFLICT with {old}: neither holds; the owner is asked (question #{qid}). Work on this point waits.")
    for k in ("new_topics", "topic_note"):
        if r.get(k):
            print(f"{k.replace('_', ' ')}: {r[k] if isinstance(r[k], str) else ', '.join(r[k])}"
                  + (f". {actions.DECISION_TOPIC_NUDGE}" if k == "new_topics" else ""))
    if dc == "add":
        return category_line(conn, topics=r["topics"])
    return changed_line(conn, r["id"])


def gone_line(gone):
    """A removed or merged number leads to what took its place (D-706)."""
    how = ("exact duplicate, removed without asking" if gone.get("duplicate") else
           f"contained in {gone['contained_in']}, removed without asking" if gone.get("contained_in") else
           "approved by the owner")
    head = f"{gone['id']} was tidied away (tidy-up #{gone['proposal']}, {how})"
    head += f": {gone['new']} holds now." if gone["new"] else ": it was a one-off that is over."
    return head + (f"\nIts words then: \"{gone['words']}\"" if gone["words"] else "")


def decision_compact(conn, args):
    """`decision compact brief|list|add|close|show`: the reviewing agent's brief (the prompt decision_compaction, with the
    owner's edits) and what it uses."""
    import decision_compaction
    if args.compact_cmd == "brief":
        import prompts
        return print(prompts.bundle("decision_compaction"))
    if args.compact_cmd == "list":
        parts = decision_compaction.portions(conn, args.size)
        if args.part is None:
            return print(f"{len(parts)} portion(s) to review: decision compact list --part 1..{len(parts)}")
        if not 1 <= args.part <= len(parts):
            raise ValueError(f"there are {len(parts)} portion(s)")
        return print(parts[args.part - 1], end="")
    if args.compact_cmd == "add":
        if args.file == "-":
            raw = json.load(sys.stdin)
        else:
            with open(args.file, encoding="utf-8") as fh:
                raw = json.load(fh)
        r = act(conn, "decision.compact_add", proposals_list=raw if isinstance(raw, list) else [raw])
        for i in r["skipped"]:
            print(f"{i}: removed already, another entry contains it (D-713, D-715); its proposal was not needed")
        print(f"run {r['run']}: added proposal(s) {', '.join('#' + str(n) for n in r['added']) or 'none'}")
        if r["approved"]:
            print(f"approved without asking (none of the owner's words dropped, D-728): "
                  f"{', '.join('#' + str(n) for n in r['approved'])}")
        proofs = [p["id"] for p in store.decision_proposals(conn, ("open",))
                  if p["id"] in r["added"] and decision_compaction.waiting_confirmation(p)]
        if proofs:
            print(f"{', '.join('#' + str(n) for n in proofs)}: a contained proof, not shown to the owner; the "
                  "project's task-manager reads it: decision compact contained")
        return None
    if args.compact_cmd == "sentences":
        with open(args.file, encoding="utf-8") as fh:
            r = act(conn, "decision.compact_sentences", sentences=json.load(fh))
        return print(f"replaced the sentence of {len(r['changed'])} open proposal(s)")
    if args.compact_cmd == "by":
        with open(args.file, encoding="utf-8") as fh:
            r = act(conn, "decision.compact_by", by=json.load(fh))
        return print(f"named what replaces the cut words of {len(r['changed'])} open proposal(s)")
    if args.compact_cmd == "duplicates":
        if args.dry_run:
            found = decision_compaction.duplicates(conn)
            for gone, kept in found:
                print(f"{gone['id']} would go: {kept['id']} says all of it")
            return print(f"{len(found)} contained entr(ies); nothing was changed (dry run)")
        out = act(conn, "decision.compact_duplicates")
        removed = out["removed"]
        for n, why in out["held"].items():
            print(f"#{n} stays with the owner: {why}")
        print(f"{len(out['approved'])} proposal(s) that drop no words of the owner approved (D-728)")
        for x in removed:
            print(f"{x['id']} removed: {x['by']} says all of it (undo on the dashboard)")
        return print(f"{len(removed)} contained entr(ies) removed")
    if args.compact_cmd == "contained":
        return decision_compact_contained(conn, args)
    if args.compact_cmd == "close":
        return dump(act(conn, "decision.compact_close", run=args.run))
    rows = store.decision_proposals(conn, run=args.run)
    if args.json:
        return dump(rows)
    for p in rows:
        print(f"#{p['id']} run {p['run_id']} {p['status']:<8} {p['kind']:<10} {', '.join(p['before'])}  {p['reason']}")
    return print(json.dumps(decision_compaction.summary(conn, args.run)))


def decision_compact_contained(conn, args):
    """`decision compact contained [--confirm N | --reject N --why ...]`: the second reading of the contained
    proofs (D-715), by the project's task-manager."""
    import decision_compaction
    for n, name in ((args.confirm, "decision.compact_confirm"), (args.reject, "decision.compact_decline")):
        if n is not None:
            r = act(conn, name, proposal=n, why=args.why)
            return print(f"#{n}: {r['removed']} removed, {r['kept']} holds now (undo on the dashboard)"
                         if "removed" in r else f"#{n} declined: the owner is asked (suggestion #{r['asked']})")
    waiting = [p for p in store.decision_proposals(conn, ("open",))
               if decision_compaction.waiting_confirmation(p)]
    for p in waiting:
        gone, = decision_compaction.changed_ids(p)
        stale = decision_compaction.stale_why(conn, p)
        print(f"#{p['id']} {gone} contained in {p['after']['by']}? {p['reason']}"
              + (f"\nOUT OF DATE: {stale}" if stale else ""))
        for title, did in (("goes", gone), ("stays", p["after"]["by"])):
            print(f"\n--- {did} {title} ---\n{p['before'][did]['body'].rstrip()}")
        print("\n--- proof ---")
        for x in p["after"]["contained"]:
            print(f"- {x['text']!r}\n  covered by {x['quote']!r}")
        print()
    return print(f"{len(waiting)} proof(s) wait for a confirmation"
                 + (": --confirm N --why ... or --reject N --why ..." if waiting else ""))


def run_decision(conn, args):
    import decisions
    dc = args.decision_cmd
    if dc == "tldr":
        rows = store.list_decision_entries(conn, None if args.all else decisions.CURRENT)
        if args.json:
            return dump([{"id": d["id"], "title": d["title"], "state": d["state"], "status": d["status"],
                          "topics": d["topics"]} for d in rows])
        return print(decisions.tldr_text([decisions.tldr_line(d) for d in rows]))
    if dc == "compact":
        return decision_compact(conn, args)
    if dc == "show":
        d = store.get_decision_entry(conn, args.id)
        gone = None
        if d is None:
            gone = store.decision_successor(conn, args.id)
            if gone is None:
                raise store.NotFound(f"no decision {args.id}")
            d = None if gone["new"] is None else store.get_decision_entry(conn, gone["new"])
        if gone is not None and not args.json:
            print(gone_line(gone))
            if d is None:
                return None
        if args.json and d is None:
            return dump({"replaced": gone})
        assert d is not None
        if args.json and gone is not None:
            return dump(dict(d, notice=EXPAND_NOTICE, replaced=gone))
        if args.json:
            return dump(dict(d, notice=EXPAND_NOTICE))
        decision_out(d)
        return print(EXPAND_NOTICE)
    if dc == "move":
        return decision_move(conn, args)
    if dc == "keywords":
        r = act(conn, "decision.keywords", decision=args.id, op=args.op, keywords=args.keywords)
        return dump(r) if args.json else print(f"{r['id']} keywords: {', '.join(r['keywords'])}")
    if dc == "add":
        try:
            return decision_write(conn, args)
        except decisions.Unjudged as e:
            raise ValueError(f"{e}\n\nRepeat with:\n{repeat_add(args.argv, e)}") from e
        except decisions.TitleTooLong as e:
            raise ValueError(f"{e}\n\nRepeat with:\n{repeat_title(args.argv)}") from e
    if dc == "area":
        entries = store.list_decision_entries(conn)
        known = {t for d in entries for t in d["topics"]}
        unknown = [t for t in args.topics if t not in known]
        if unknown:
            raise ValueError(f"no decision has the topic {', '.join(unknown)} (tasks.py decision topics lists them)")
        entries = visible(conn, "decisions", entries, lambda d: d["project_id"], public_global=True)
        import start_list
        w = who(conn)
        seen, problem = start_list.seen_by(conn, w.session, w.agent_id)
        text = decisions.area_text(entries, args.topics, args.page, args.after, seen)
        if args.json:
            return dump({"text": text, "problem": problem})
        return print(text + (f"\n{problem}" if problem else ""))
    if dc == "long-titles":
        rows = [d for d in store.list_decision_entries(conn, ("active", "partial", "proposed"))
                if len(d["title"]) > decisions.TITLE_MAX]
        if args.json:
            return dump([{"id": d["id"], "length": len(d["title"]), "title": d["title"]} for d in rows])
        for d in rows:
            print(f"{d['id']} ({len(d['title'])}) {d['title']}")
        return print(f"{len(rows)} title(s) over {decisions.TITLE_MAX} characters.")
    if dc == "uncovered":
        return run_uncovered(conn, args)
    if dc == "covered":
        r = act(conn, "decision.covered", ref=args.ref, decision=args.in_decision, nothing=args.nothing,
                parts=args.part)
        if args.json:
            return dump(r)
        return print(f"{r['ref']}: {', '.join(r['marked'])} marked "
                     + (f"as stored in {r['decision']}" if r["decision"] else f"as nothing to store: {r['nothing']}"))
    if dc in ("edit", "expire", "delete", "confirm", "resolve", "judge", "ask", "link", "topics"):
        return decision_write(conn, args)
    hits = store.find_decision_entries(conn, args.keywords, None if args.all else decisions.CURRENT)
    shown = hits if args.limit == 0 else hits[:args.limit]
    if args.json:
        return dump({"hits": shown, "more": len(hits) - len(shown), "notice": EXPAND_NOTICE})
    if not hits:
        return print(f"no {'' if args.all else 'current '}decision matches {' / '.join(args.keywords)}"
                     + ("" if args.all else " (--all: also done, superseded and proposed ones)"))
    for n, d in enumerate(shown):
        if n:
            print()
        how = f"keywords: {', '.join(d['matched'])}" if d["match"] == "keyword" else "text match"
        print(f"=== {d['id']} ({how})")
        decision_out(d)
    if len(hits) > len(shown):
        print(f"\n({len(hits) - len(shown)} more matches not shown: "
              + ", ".join(d["id"] for d in hits[len(shown):]) + "; --limit 0 shows all)")
    return print("\n" + EXPAND_NOTICE)


def doc_project(conn, p):
    """--project for the doc commands: a name or directory, default this directory's project."""
    ref = project_ref(p) if p else host_mod.caller_dir()
    proj = store.get_project(conn, ref)
    if proj is None:
        raise store.NotFound(f"no project {p!r}" if p else f"no project for {ref} (pass --project)")
    return proj


def entry_text(text):
    """An appended entry ends with a newline (the next one starts on its own line)."""
    return text if text.endswith("\n") else text + "\n"


def run_doc(conn, args):
    import project_docs
    dc = args.doc_cmd
    if dc in ("import", "export"):
        repo = os.path.abspath(args.repo) if args.repo else None
        if dc == "import":
            r = project_docs.import_all(args.db, repo, None, args.project, actor=who(conn).actor, via="cli",
                                         force=args.force)
            ok = not (r["totals"]["conflict"] or r["totals"]["unverified"])
            if args.json:
                dump(r)
            else:
                for name, d in r["docs"].items():
                    extra = f"  +{d['appended']}" if d.get("appended") else ""
                    print(f"{name:<12} {d['outcome']}{extra}" + (f"  {d['error']}" if d.get("error") else ""))
        else:
            if args.emit and args.check:
                raise ValueError("--emit and --check are exclusive")
            r = project_docs.export(args.db, repo, args.project, check=args.check, actor=who(conn).actor, via="cli",
                                    emit=args.emit)
            ok = r["ok"]
            if args.emit:
                dump(r)     # always JSON: the host helper reads it
            elif args.json:
                dump(r)
            else:
                for fname, d in r["files"].items():
                    print(f"{fname:<14} {d['result']}" + (f"  {d['error']}" if d.get("error") else ""))
                    for f in d.get("findings", []):
                        print(f"    {f}")
        return 0 if ok else 1
    proj = doc_project(conn, args.project)
    if dc == "list":
        rows = store.list_docs(conn, proj["id"])
        if args.json:
            return dump(rows)
        if not rows:
            return print(f"no docs for {proj['name']}")
        for d in rows:
            print(f"{d['name']:<12} {d['kind']:<4}  {d['entries']:>4} entries  v{d['version']}  "
                  f"{berlin(d['updated_at'])}  {d['updated_by']}")
        return None
    if dc == "show":
        doc = store.get_doc(conn, proj["id"], args.name)
        if doc is None:
            raise store.NotFound(f"no doc {args.name!r} for {proj['name']}")
        if args.entries:
            rows = store.doc_entries(conn, doc["id"], args.entries)
            if args.json:
                return dump(rows)
            for e in rows:
                keep = f" keep {e['keep']}" if e["op"] == "replace" else ""
                print(f"#{e['id']}  {e['op']}{keep}  {berlin(e['ts'])}  {e['author']}")
                print("   " + cut(e["body"], 200))
            return None
        text = store.doc_render(conn, doc["id"])
        if args.json:
            return dump(dict({k: v for k, v in doc.items() if k != "file_text"}, text=text))
        sys.stdout.write(text)
        return None
    text = sys.stdin.read() if args.text == "-" else args.text
    if dc == "append" and args.cutover:
        r = actions.perform(conn, "doc.append", {"project": proj["name"], "name": args.name, "text": entry_text(text)},
                            actor=identity.cli_identity(conn, claim=identity.CUTOVER).actor, via="cli")
    elif dc == "append":
        r = act(conn, "doc.append", project=proj["name"], name=args.name, text=entry_text(text))
    else:
        r = act(conn, "doc.set", project=proj["name"], name=args.name, text=text, version=args.version)
    if args.json:
        return dump(r)
    return print(f"{r['project']}/{r['name']}: " + ("unchanged" if r.get("unchanged") else f"entry #{r['entry']} saved"))


def run(conn, args):
    c = args.cmd
    if c in ("add", "edit") and args.title is not None:
        warning = store.stage_name_warning(args.title)
        if warning:
            print(f"warning: {warning}", file=sys.stderr)
    if c == "add":
        task_out(args, act(conn, "task.add", title=args.title, description=args.description,
                           project=project_ref(args.project), priority=args.priority, kind=args.kind,
                           created_by_session=args.by))
    elif c == "list":
        status = None if args.all else (args.status or list(store.OPEN_STATUSES))
        rows = visible(conn, "tasks", store.list_tasks(conn, status=status, project=project_ref(args.project),
                                                       kind=args.kind), lambda t: t["project_id"])
        dump(rows) if args.json else print_tasks(rows)
    elif c == "order":
        rows = visible(conn, "tasks", store.execution_order(conn, project=project_ref(args.project), kind=args.kind),
                       lambda t: t["project_id"])
        dump(rows) if args.json else print_tasks(rows, numbered=True)
    elif c == "project":
        run_project(conn, args)
    elif c == "writers":
        if args.value is None:
            have = store.writers_mark(conn) or store.WRITERS_HOST
            dump({"writers": have}) if args.json else print(f"writers: {have}")
        else:
            r = act(conn, "writers.set", value=args.value)
            dump(r) if args.json else print(f"writers: {r['writers']}")
    elif c == "start-insert":
        if args.start_insert_cmd == "add":
            r = act(conn, "start_insert.set", session_id=args.session, text=args.text, source=args.source)
            dump(r) if args.json else print(f"start insert for {r['session_id'][:8]} set ({len(r['text'])} characters, "
                                            f"source {r['source']}): it goes into the session's next run start, once")
        else:
            rec = actions.start_insert_get(conn, args.session)
            dump(rec) if args.json else print("no start insert" if rec is None else
                                              f"{rec['source']}, set {rec['created_at']}, "
                                              f"{'consumed ' + rec['consumed_at'] if rec['consumed_at'] else 'superseded ' + rec['superseded_at'] if rec.get('superseded_at') else 'not consumed yet'}:"
                                              f"\n{rec['text']}")
    elif c == "usage-recount":
        import txsource
        import usage_sampler
        if actions.get_setting(conn, "claude_config_mode") == "separate" and not txsource.bridge_on():
            raise ValueError("here only the owner's own Claude folder would be read, not AFClaude's: run it in the container "
                             "(`afclaude tasks usage-recount ...`)")
        rows = usage_sampler.recount(args.at)
        for r in rows:
            old = json.loads(r["old"])
            print(f"{r['kind']} {old.get('at') or old.get('window_end')}")
            for k, v in r["new"].items():
                if k == "activity":
                    old_v, v = ({who: {x: n for x, n in (a.get(who) or {}).items() if x != "tokens"} for who in ("own", "other")}
                                for a in (old[k], v))
                elif k == "split":
                    old_v, v = ({x: s[x] for x in ("session_pct", "requests")} if s else s for s in (old[k], v))
                else:
                    old_v = old.get(k)
                print(f"  {k}: {json.dumps(old_v)} -> {json.dumps(v)}")
        if args.apply:
            n = len(act(conn, "usage.correct", rows=rows, reason=args.reason)["corrected"])
            print(f"corrected {n} rows (the stored ones stay, marked in meta.usage_corrections)")
        else:
            print("dry run: nothing was changed (--apply corrects these rows)")
    elif c == "whoami":
        w = who(conn)
        dump(w.as_dict()) if args.json else print(
            f"{w.actor}  ({w.kind}" + (f", session {w.session}" if w.session else "")
            + (f", agent {w.agent_id}" if w.agent_id else "") + (f", token {w.token}" if w.token != "none" else "")
            + (", autonomous" if w.autonomous else "") + ")")
    elif c == "move":
        task_out(args, act(conn, "task.move", task_id=args.id, stage=args.stage))
    elif c == "show":
        t = store.get_task(conn, args.id)
        if t is None:
            raise store.NotFound(f"no task #{args.id}")
        if not visible(conn, "task", [t], lambda t: t["project_id"]):
            raise store.NotFound(f"no task #{args.id}")
        ev = store.task_events(conn, args.id)
        dump(dict(t, events=ev)) if args.json else print_task(t, ev)
    elif c == "edit":
        f = {k: v for k, v in (("title", args.title), ("description", args.description),
                               ("project", project_ref(args.project)), ("kind", args.kind)) if v is not None}
        if args.sessions is not None:
            f["estimated_sessions"] = float(args.sessions) if args.sessions.strip() else None
        if args.agreed is not None:
            f["agreed"] = args.agreed
        if not f:
            raise ValueError("nothing to change (use --title/-d/--project/--kind/--sessions/--agreed)")
        task_out(args, act(conn, "task.edit", task_id=args.id, **f))
    elif c == "prio":
        task_out(args, act(conn, "task.priority", task_id=args.id, priority=args.priority))
    elif c == "block":
        task_out(args, act(conn, "task.block", task_id=args.id, question=args.question))
    elif c == "answer":
        task_out(args, act(conn, "task.answer", task_id=args.id, answer=args.answer))
    elif c == "start":
        task_out(args, act(conn, "task.start", task_id=args.id, session=args.session))
    elif c == "finishing":
        task_out(args, act(conn, "task.finishing", task_id=args.id, waits_for=args.waits_for))
    elif c == "done":
        task_out(args, act(conn, "task.finish", task_id=args.id, summary=args.summary))
    elif c == "cancel":
        task_out(args, act(conn, "task.cancel", task_id=args.id, reason=args.reason))
    elif c == "reopen":
        task_out(args, act(conn, "task.reopen", task_id=args.id, reason=args.reason))
    elif c == "decide":
        maybe_scan(conn, args)
        sid = resolve_session(conn, args.session)
        if args.decision == "clear":
            act(conn, "session.clear", session_id=sid)
        else:
            act(conn, "session.decide", session_id=sid, decision=args.decision, note=args.note)
        dec, src = store.effective_decision(conn, sid)
        if args.json:
            dump({"session_id": sid, "decision": dec, "source": src})
        else:
            print(f"{sid[:8]}: {dec or 'undecided'}" + (f" ({src})" if src else ""))
    elif c == "rule":
        if args.rule_cmd == "list":
            rules = visible(conn, "rules", store.list_rules(conn), lambda r: None)
            dump(rules) if args.json else print_rules(rules)
        elif args.rule_cmd == "rm":
            act(conn, "rule.remove", rule_id=args.id)
            dump({"removed": args.id}) if args.json else print(f"rule #{args.id} removed")
        else:
            match = args.match
            if args.scope == "session":
                match = resolve_session(conn, match)
            elif match == "." or match.startswith(("./", "../", "~")):
                match = os.path.abspath(os.path.expanduser(match))
            r = act(conn, "rule.add", scope=args.scope, match=match, decision=args.decision, note=args.note)
            dump(r) if args.json else print_rules([r])
    elif c == "handoff":
        run_handoff(conn, args)
    elif c == "doc":
        return run_doc(conn, args) or 0
    elif c == "decision":
        run_decision(conn, args)
    elif c == "automation":
        run_automation(conn, args)
    elif c == "driven":
        return run_driven(conn, args) or 0
    elif c == "host":
        import host_renew
        return host_renew.main(conn, lambda: act(conn, "host.renew"))
    elif c == "run-now":
        return run_now(conn, args) or 0
    elif c == "sprint":
        return run_sprint(conn, args) or 0
    elif c == "goal":
        return run_goal(conn, args) or 0
    elif c == "refusals":
        run_refusals(conn, args)
    elif c == "notice":
        run_notice(conn, args)
    elif c == "file":
        run_file(conn, args)
    elif c == "machine":
        return run_machine(conn, args) or 0
    elif c == "grant":
        return run_grant(conn, args) or 0
    elif c == "roles":
        return run_roles(args) or 0
    elif c in ("proposals", "review"):
        return run_proposals(conn, args) or 0
    elif c == "runs":
        return run_runs(conn, args) or 0
    elif c == "run-hook":
        return run_hook(conn, args) or 0
    elif c == "forward":
        task_out(args, act(conn, "task.forward", task_id=args.id))
    elif c == "question":
        run_question(conn, args)
    elif c == "inbox" and args.inbox_cmd:
        run_inbox_messages(conn, args)
    elif c == "inbox":
        maybe_scan(conn, args)
        box = store.pending_user_input(conn)
        box = dict(box, blocked_tasks=visible(conn, "inbox", box["blocked_tasks"], lambda t: t["project_id"]),
                   undecided_sessions=visible(conn, "stalled", box["undecided_sessions"], lambda s: None))
        if args.json:
            dump({"blocked_tasks": box["blocked_tasks"],
                  "undecided_sessions": [session_json(s) for s in box["undecided_sessions"]]})
        else:
            print_inbox(box)
    return 0


INBOX_OPEN = ("pending", "delivered", "noted", "error")


def print_inbox_message(m, full=False, writer=None):
    verdict = f"{m['verdict']}: {m['verdict_reason']}" if m["verdict"] else "not triaged yet"
    print(f"#{m['id']}  {m['status']}  {berlin(m['created_at'])}  ({verdict})")
    if writer is not None and not writer.owner:
        print(f"   from {writer.full}")
    raw = m["text"] if writer is None or writer.owner else owner_words.clean_text(m["text"])
    text = raw if full else cut(" ".join(raw.split()), 200)
    print("   " + text.replace("\n", "\n   "))
    if m["hold"]:
        print(f"   waiting since {berlin(m['hold_since'])}: {m['hold']}")
    if m["error"]:
        print(f"   ERROR {berlin(m['error_at'])}: {m['error']}")
    if m["included_by"]:
        print(f"   sent along with {m['included_by']} at {berlin(m['included_at'])}")
    if m["parent_id"] is not None:
        print(f"   follow-up in the thread of #{m['parent_id']}")
    if m.get("notice_id") is not None:
        print(f"   reply to notice #{m['notice_id']} (tasks.py notice list --all)")
    replies = store.inbox_replies(m)
    for i, r in enumerate(replies):                        # D-387: each reply is its own bubble on the dashboard
        ans = r["text"] if full else cut(" ".join(r["text"].split()), 200)
        flag = ", needs the owner" if m["needs_input"] and i == len(replies) - 1 else ""
        print(f"   answer ({berlin(r['at'])}){flag}: " + ans.replace("\n", "\n   "))


def run_inbox_messages(conn, args):
    """The owner's messages to the task-manager (D-178/D-241): read them, answer them."""
    ic = args.inbox_cmd
    if ic == "list":
        rows = store.list_inbox(conn, None if args.all else INBOX_OPEN, limit=50)
        if not args.all:      # A5: a delivered proposal notice needs no answer (`tasks.py proposals` has the proposal)
            rows = [m for m in rows if not (m["origin"] == store.PROPOSAL_ORIGIN and m["status"] == "delivered")]
        if args.json:
            return dump(rows)
        if not rows:
            return print("no open messages from the owner" if not args.all else "no messages")
        for m in rows:
            print_inbox_message(m, writer=inbox.writer_of(conn, m))
        return None
    if ic == "show":
        m = store.inbox_row(conn, args.id)
        return dump(m) if args.json else print_inbox_message(m, full=True, writer=inbox.writer_of(conn, m))
    if ic == "reply":
        m = act(conn, "inbox.reply", message_id=args.id, answer=args.answer, needs_input=args.needs_input,
                options=args.option,
                **picture_params(args))
    else:   # retry
        m = act(conn, "inbox.retry", message_id=args.id)
    if args.json:
        return dump(m)
    return print(f"inbox #{m['id']}: {m['status']}")


def run_automation(conn, args):
    """D-234/D-235: a runner pauses automation on any failure; the owner looks, then resumes.
    Two scopes (D-244): the install-wide pause and a project's (an inbox error pauses only the
    project its message was for). resume / pause act on the install-wide one; --project on that
    project's; resume --all on both kinds."""
    import failstop
    cmd = getattr(args, "automation_cmd", None)
    project = getattr(args, "project", None)
    if project is not None and project.isdigit():
        project = int(project)                     # an id (store.get_project: a string is a name or path)
    if cmd == "resume":
        if project is not None and args.all:
            raise ValueError("automation resume: --project or --all, not both")
        if project is not None:
            act(conn, "automation.set_project", project=project, paused=False)
        else:
            act(conn, "automation.set", paused=False, force=bool(getattr(args, "force_unvalidated", False)))
            if args.all:
                for pp in store.project_pauses(conn):
                    act(conn, "automation.set_project", project=pp["project_id"], paused=False)
    elif cmd == "pause":
        reason = args.reason or "paused by hand (tasks.py)"
        if project is not None:
            act(conn, "automation.set_project", project=project, paused=True, reason=reason)
        else:
            act(conn, "automation.set", paused=True, reason=reason)
    row = store.get_setting_row(conn, "automation_paused")
    st = {"paused": bool(actions.get_setting(conn, "automation_paused")),
          "reason": actions.get_setting(conn, "automation_paused_reason") or None,
          "since": row["updated_at"] if row else None, "by": row["updated_by"] if row else None,
          "projects": [{"project": r["project_id"], "name": r["name"], "reason": r["reason"],
                        "since": r["updated_at"], "by": r["updated_by"]} for r in store.project_pauses(conn)]}
    if args.json:
        return dump(st)
    if st["paused"]:
        print(f"automation PAUSED since {berlin(st['since'])} (by {st['by']}): {st['reason'] or '(no reason given)'}")
    else:
        print("automation running (not paused)" if not st["projects"] else
              "automation running install-wide (not paused); paused project(s) below")
    for pp in st["projects"]:
        print(f"project {pp['name']} PAUSED since {berlin(pp['since'])} (by {pp['by']}): "
              f"{pp['reason'] or '(no reason given)'}")
    if st["paused"] or st["projects"]:
        print("look at the error (tasks.py doc show alerts), fix it, then: "
              + "; ".join(([failstop.RESUME_CMD] if st["paused"] else [])
                          + [failstop.resume_cmd(pp["name"]) for pp in st["projects"]])
              + (f" (or all at once: {failstop.RESUME_CMD} --all)" if len(st["projects"]) + st["paused"] > 1 else ""))
    return None


RUN_NOW_KINDS = {"work": "work_on_now", "continue": "continue_now", "review": "review_now"}


def run_now_usage() -> str:
    """The run-now's cost context (docs/phase3b_plan.md §5 S5 risk: it spends budget outside the
    plan): the current session % and the weekly % with the budget headroom, from the usage cache.
    A reading that fails is said so (the request is still the owner's call, D-153). -> one line."""
    import keepalive as ka
    from datetime import datetime, timezone
    try:
        u = ka.usage_cache_checked()
        now = datetime.now(timezone.utc)
        parts = []
        for k, label in (("session", "session"), ("weekly", "weekly")):
            m = (u or {}).get(k) or {}
            when = f", resets {ka.berlin(m['resets_at'])}" if m.get("resets_at") else ""
            parts.append(f"{label} {m['percent']:.0f} %{when}" if m.get("percent") is not None else f"{label} unknown")
        parts.append(ka.budget_headroom(u, now)[1])
        return "usage now: " + "; ".join(parts)
    except Exception as e:  # noqa: BLE001 - shown as what it is, the request is not blocked by it
        return f"usage now: NOT READ ({type(e).__name__}: {str(e)[:200]})"


def request_line(conn, r):
    """One request as `run-now list` shows it: a project target by its name; the outcome is the tmux name, or the reason
    (also a "recorded" outcome's note, request.start)."""
    res = json.loads(r["result"]) if r.get("result") else {}
    what = res.get("tmux") or res.get("reason") or ""
    tgt = r["target"]
    if tgt and r["kind"] in ("work_on_now", "proposal_review", *actions.SPRINT_REQUESTS):
        tgt = next((p["name"] for p in store.list_projects(conn) if str(p["id"]) == str(tgt)), f"project #{tgt}")
    tgt = f" {tgt}" if tgt else ""
    return f"#{r['id']}  {r['status']}  {r['kind']}{tgt}  {berlin(r['ts'])}  by {r['actor']}" + (f"  {what}" if what else "")


def run_now(conn, args):
    """Phase 3b S5 (run_now.py): queue a run-now request (request.add, as the owner) after printing
    the current usage, then wake the runner; or list the requests."""
    if args.run_now_cmd == "list":
        rows = store.list_requests(conn, None if args.all else "open")
        if args.json:
            return dump(rows)
        for r in rows:
            print(request_line(conn, r))
        if not rows:
            print("(no open run-now requests)" if not args.all else "(no run-now requests)")
        return 0
    kind = RUN_NOW_KINDS[args.run_now_cmd]
    target = None
    if kind == "work_on_now":
        target = project_ref(args.project)
    elif kind == "continue_now":
        target = resolve_session(conn, args.session.strip())
    print(run_now_usage() + "; run-now skips the window and the budget (D-153)",
          file=sys.stderr if args.json else sys.stdout)
    r = act(conn, "request.add", kind=kind, target=target)
    import runner
    runner.wake()
    if args.json:
        return dump(r)
    print(request_line(conn, r) + ("  (queued; the runner starts it now)" if r["status"] == "open" else ""))
    return 0


def sprint_status_lines(conn):
    """Sprint mode S1: the open sprint's row and its status line from the usage cache, then the recent rows. A usage
    reading that fails is said so (the line then has no numbers). -> lines."""
    import keepalive as ka
    import sprint
    from datetime import datetime, timezone
    lines = []
    cur = store.open_sprint(conn)
    if cur is None:
        lines.append("(no open sprint)")
    else:
        now = datetime.now(timezone.utc)
        s_pct = w_pct = s_reset = r = None
        try:
            r = sprint.reading_from_usage(ka.usage_cache_checked() or {}, now)
            s_pct, s_reset, w_pct = r.session_pct, r.session_reset, r.week_pct
        except Exception as e:  # noqa: BLE001 - shown as what it is: a display, not a decision
            lines.append(f"usage NOT READ ({type(e).__name__}: {str(e)[:200]})")
        stop = cur["stop_pct"] if cur["stop_pct"] is not None else actions.get_setting(conn, "sprint_session_stop_pct")
        aim = ka.sprint_aim(cur, r, now)        # D-683: a kept reserve stops the sprint too
        lines.append(sprint.status_line(
            now=now, session_pct=s_pct, session_reset=s_reset, week_pct=w_pct,
            target_pct=aim.top, reserve_pct=aim.held, stop_pct=stop,
            final_pct=actions.get_setting(conn, "sprint_final_hour_pct"), mode=cur["mode"], sprint_id=cur["id"]))
        lines.append(f"  {cur['status']}, since {berlin(cur['started_at'])} by {cur['started_by']}")
    for r in store.list_sprints(conn, 5):
        if cur is None or r["id"] != cur["id"]:
            end = f"  ended {berlin(r['ended_at'])}: {r['end_reason']}" if r["ended_at"] else ""
            lines.append(f"#{r['id']}  {r['status']}  {r['mode']}  project #{r['project_id']}  {berlin(r['started_at'])}{end}")
    return lines


def _goal_lines(conn, now):
    """The stored goal in words, with the week now from the usage cache (a reading that fails is said so)."""
    import keepalive as ka
    row = actions.week_goal_row(conn)
    g = week_goal.parse(row)
    if g is None:
        return ["(no goal: the week is filled right before its reset)"]
    fmt = "%a %Y-%m-%d %H:%M %Z"
    tz = schedule.load().zone
    at = g.at.astimezone(tz)
    kind = f"something ends on {at:%A}: full by midnight the day before" if g.kind == "promo_ends" else "full by a set time"
    kept = f"{g.reserve:g}%" if g.unit == "pct" else f"{g.reserve:g} session window(s)"
    lines = [f"goal: the week full by {at.strftime(fmt)} ({kind}), reserve {kept if g.reserve else 'none'}, set "
             f"{g.set_at.astimezone(tz).strftime(fmt)}"]
    try:
        w = (ka.usage_cache_checked() or {}).get("weekly") or {}
        pct, reset = w.get("percent"), w.get("resets_at")
        if pct is None or reset is None or reset <= now:
            return lines + ["  the usage cache has no current weekly reading"]
        a = ka.week_aim(reset, now)
        if not a.active:
            return lines + ["  over: its week has ended or its reset has moved (the runner clears it)"]
        what = ("until the goal" if a.phase == "before" else "the goal's time has passed: normal rules until the weekly reset")
        lines.append(f"  {what}; the week is at {pct:.0f}%, filled to {a.top:.0f}%"
                     + (f", {a.reserve_pct:.0f}% stay free until the reset {ka.berlin(reset)}" if a.reserve_pct else ""))
    except Exception as e:  # noqa: BLE001 - shown as what it is: a display, not a decision
        lines.append(f"  usage NOT READ ({type(e).__name__}: {str(e)[:200]})")
    return lines


def run_goal(conn, args):
    """The week full by a set date (docs/full_by_date_design.md; D-681, D-682). `set` reads the usage first (never set
    blind): a reading that fails sets nothing."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    if args.goal_cmd == "set":
        import keepalive as ka
        tz = schedule.load().zone
        at = week_goal.promo_ends(args.promo_ends, tz, now) if args.promo_ends else week_goal.full_by(args.full_by, tz, now)
        sessions = args.reserve_sessions is not None
        u = ka.fresh_usage(now, display=True) or {}
        w = u.get("weekly") or {}
        known = u and w and not w.get("percent_missing")
        r = act(conn, "goal.set", at=at.isoformat(), kind="promo_ends" if args.promo_ends else "full_by",
                reserve=(args.reserve_sessions if sessions else args.reserve) or 0, unit="sessions" if sessions else "pct",
                weekly_reset=w["resets_at"].isoformat() if known and w.get("resets_at") else None,
                week_pct=w.get("percent") if known else None, read_at=u["fetched_at"].isoformat() if known else None,
                ratio=ka._fillup_ratio() if sessions else None)
        if args.json:
            return dump(r)
        print("\n".join(_goal_lines(conn, now) + [f"note: {x}" for x in r["warnings"]]))
        return 0
    if args.goal_cmd == "clear":
        r = act(conn, "goal.clear", reason="the owner cleared it")
        if args.json:
            return dump(r)
        print("goal cleared: the normal rules apply again" if r["cleared"] else "(no goal was set)")
        return 0
    if args.json:
        return dump(actions.week_goal_row(conn))
    print("\n".join(_goal_lines(conn, now)))
    return 0


def run_sprint(conn, args):
    """Sprint mode S1 (docs/sprint_plan.md §3.1; D-403): queue a sprint start / stop (request.add as the owner; the
    runner's request job writes the row, run_now.py), or show the sprint. A start prints the run-now usage warning:
    a sprint spends budget outside the plan."""
    if args.sprint_cmd == "status":
        lines = sprint_status_lines(conn)
        if args.json:
            return dump({"open": store.open_sprint(conn), "recent": store.list_sprints(conn, 5)})
        print("\n".join(lines))
        return 0
    target = project_ref(args.project or ".")
    if args.sprint_cmd == "start":
        mode = args.mode or actions.get_setting(conn, "sprint_end_mode")
        print(run_now_usage() + f"; a sprint ({mode}) spends the account's week outside the plan (D-403)",
              file=sys.stderr if args.json else sys.stdout)
        r = act(conn, "request.add", kind="sprint_start", target=target, mode=args.mode, stop_pct=args.stop_pct)
    else:
        r = act(conn, "request.add", kind="sprint_stop", target=target, reason=args.reason)
    import runner
    runner.wake()
    if args.json:
        return dump(r)
    print(request_line(conn, r) + ("  (queued; the runner records it now)" if r["status"] == "open" else ""))
    return 0


def run_driven(conn, args):
    """Phase 3b (driven.py): the driven sessions and their tmux names; check compares them with the
    projects and the live tmux sessions (exit 1 on a problem, or when tmux can't be asked)."""
    import driven
    if args.driven_cmd == "list":
        rows = driven.describe(conn, include_ended=args.all)
        return dump(rows) if args.json else driven.print_rows(rows)
    try:
        rep = driven.check(conn)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        print(f"error: tmux could not be asked ({type(e).__name__}: {e})", file=sys.stderr)
        return 1
    dump(rep) if args.json else driven.print_check(rep)
    return 0 if rep["ok"] else 1


def print_notice(n):
    state = f"dismissed {berlin(n['dismissed_at'])}" if n["dismissed_at"] else "shown"
    about = f"  [{n['project_name']}]" if n["project_name"] else ""
    print(f"#{n['id']}  {berlin(n['created_at'])}  {state}{about}  {n['title']}")
    print("   " + n["text"].replace("\n", "\n   "))


def print_question(q):
    where = f"  {q['project']}" if q["project_id"] else ""
    about = f"  [about {q['decision_id']}]" if q.get("decision_id") else ""
    print(f"#{q['id']}  {q['status']}{where}{about}  {q['title']}")
    if q["status"] == "blocked":
        print("   " + (q["blocked_question"] or "").replace("\n", "\n   "))
    if q.get("options"):
        print("   options: " + " | ".join(q["options"]))
    if q["answer"]:
        print(f"   answer ({berlin(q['answered_at'])}): {q['answer']}")


class _ImageArg(argparse.Action):
    """--image FILE, repeatable; a --caption after it belongs to it."""

    def __call__(self, parser, namespace, values, option_string=None):
        namespace.images = [*(namespace.images or []), [values, None]]


class _CaptionArg(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        images = getattr(namespace, "images", None)
        if not images or images[-1][1] is not None:
            parser.error("--caption goes after the --image it describes, one each")
        images[-1][1] = values


def add_image_args(q):
    q.add_argument("--image", dest="images", action=_ImageArg, metavar="FILE",
                   help=f"a picture for the owner (png, jpeg or webp by content; at most {pictures.MAX_COUNT} of "
                        f"{pictures.MAX_BYTES // (1024 * 1024)} MB; repeatable)")
    q.add_argument("--caption", action=_CaptionArg, help="the caption of the --image before it (e.g. \"A\")")


def picture_params(args):
    """The `pictures` param of the --image files (D-428), {} without one."""
    if not args.images:
        return {}
    if len(args.images) > pictures.MAX_COUNT:           # before any file is read
        raise ValueError(f"too many pictures ({len(args.images)} > {pictures.MAX_COUNT})")
    return {"pictures": [pictures.from_file(path, caption) for path, caption in args.images]}


def run_question(conn, args):
    """Phase 4b Q3: questions for the owner (ask, list, answer, close). The owner answers on the dashboard, or here."""
    qc = args.question_cmd
    if qc == "list":
        rows = store.list_tasks(conn, kind=store.QUESTION_KIND,
                                status=("done", "cancelled") if args.answered else "blocked")
        if args.answered:
            rows = sorted(rows, key=lambda t: t["done_at"] or "", reverse=True)[:args.limit]
        if args.json:
            return dump(rows)
        if not rows:
            return print("no answered or closed questions" if args.answered else "no open questions")
        for q in rows:
            print_question(q)
        return None
    if qc == "ask":
        project = project_ref(args.project)
        if project is None:     # the project of the directory the command runs in, if there is one
            p = store.get_project(conn, host_mod.caller_dir())
            project = p["name"] if p else None
        q = act(conn, "task.ask", question=args.text, title=args.title, options=args.option, project=project,
                created_by_session=os.environ.get("CLAUDE_CODE_SESSION_ID"), **picture_params(args))
    elif qc == "answer":
        q = act(conn, "question.answer", task_id=args.id, answer=args.text)
    else:   # close
        q = act(conn, "question.close", task_id=args.id, reason=args.reason)
    return dump(q) if args.json else print(f"question #{q['id']}: {q['status']}")


def run_refusals(conn, args):
    """D-425: the permission prompts refused during runs, grouped by cause (list, show one, solve, reopen)."""
    rc = args.refusals_cmd
    if rc in ("solve", "reopen"):
        params = {"cause_id": args.id, **({"note": args.note} if args.note else {})}
        c = act(conn, f"refusal.{rc}", **params)
        return dump(c) if args.json else print(f"#{c['id']} {c['cause']}: {c['state']}")
    if rc == "show":
        c = store.get_refusal_cause(conn, args.id)
        if c is None:
            raise store.NotFound(f"no refused kind of call #{args.id}")
        rows = store.list_refusals(conn, args.id, args.limit)
        if args.json:
            return dump(dict(c, refusals=rows))
        print(f"#{c['id']} [{c['state']}] {c['cause']}" + (f"\n   note: {c['note']}" if c["note"] else ""))
        for r in rows:
            who = f"worker {r['agent_id']} ({r['agent_type'] or '?'})" if r["agent_id"] else "main session"
            print(f"- {berlin(r['at'])} {r['session_id'][:8]} {who}: {r['tool']}: {r['wanted']}\n"
                  f"     why it asked: {r['reason'] or 'not known'}\n     instead: {r['did_next'] or 'not known'}")
        return None
    pid = doc_project(conn, args.project)["id"] if args.project else None
    rows = store.list_refusal_causes(conn, project_id=pid, state=None if args.all else "open")
    if args.json:
        return dump(rows)
    if not rows:
        return print("no refused permission prompts" + ("" if args.all else " without a permanent way (--all: the solved ones too)"))
    for c in rows:
        print(f"#{c['id']} [{c['state']}] {c['count']}x, last {berlin(c['last_at'])}, {c['project_name'] or 'no project'}: {c['cause']}"
              + (f"\n   note: {c['note']}" if c["note"] else ""))
    return None


def run_file(conn, args):
    """`tasks.py file list | remove` (D-733)."""
    if args.file_cmd == "list":
        rows = files.biggest(conn, see=lambda all_: visible(conn, "inbox", all_, lambda r: r["project_id"]))
        if args.json:
            return dump({"items": rows})
        for r in rows:
            print(f"{r['kind']} {r['id']}: {r['bytes']} bytes, {r['mime']}, {r['name']!r}, sent in {r['sent_in']} "
                  f"{r['sent_id'] or ''} on {r['at'][:10]} by {r['by']}"
                  + (f", sent {r['times']} times (ids {', '.join(map(str, r['ids']))})" if len(r["ids"]) > 1 else ""))
        return None
    out = act(conn, "file.remove", files=args.file, pictures=args.picture, reason=args.reason)
    files.sweep(conn)
    if args.json:
        return dump(out)
    print(f"removed {len(out['files'])} file(s) and {len(out['pictures'])} picture(s). {out['note']}")
    return None


def run_notice(conn, args):
    """D-306: notices for the owner on the dashboard (post, list, dismiss)."""
    nc = args.notice_cmd
    if nc == "list":
        rows = store.list_notices(conn, include_dismissed=args.all)
        if args.json:
            return dump(rows)
        if not rows:
            return print("no notices shown" if not args.all else "no notices")
        for n in rows:
            print_notice(n)
        return None
    if nc == "post" and bool(args.cutover) != bool(args.source):
        raise ValueError("--cutover and --source go together")
    if nc == "post" and args.cutover and args.replaces is not None:
        raise ValueError("--replaces doesn't go with --cutover")
    if nc == "post" and args.cutover:
        got = actions.perform(conn, "notice.post_once", {"title": args.title, "text": args.text, "source": args.source},
                              actor=identity.cli_identity(conn, claim=identity.CUTOVER).actor, via="cli")
        return print(f"notice #{got['notice']['id']}: {'posted' if got['posted'] else 'posted before'}")
    if nc == "post":
        text = sys.stdin.read() if args.text == "-" else args.text
        params = {"title": args.title, "text": text, **picture_params(args)}
        if args.project:
            params["project"] = doc_project(conn, args.project)["id"]
        if args.replaces is not None:
            params["replaces"] = args.replaces
        if args.reason:
            params["reason"] = args.reason
        n = act(conn, "notice.post", **params)
    else:   # dismiss
        given = {"reason": args.reason, "solved": args.solved or None, "replaced_by": args.replaced_by}
        n = act(conn, "notice.dismiss", notice_id=args.id, **{k: v for k, v in given.items() if v is not None})
    return dump(n) if args.json else print(f"notice #{n['id']}: {'dismissed' if n['dismissed_at'] else 'posted'}")


class _RemovedFlag(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        parser.error(f"{option_string} was removed (D-661): there are no 'maybe' marks. Save the owner's words exactly "
                     "as said, leave the flag out")


def _removed_maybe_flags(q):
    """--maybe / --firm: refused with the reason, not silently taken."""
    q.add_argument("--maybe", "--firm", nargs=0, action=_RemovedFlag, help=argparse.SUPPRESS)


def parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0].strip(),
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", help="SQLite file (default: $AFCLAUDE_DB or $AFCLAUDE_DATA/afclaude.db)")
    ap.add_argument("--projects-dir", help="transcripts root for the scan (default ~/.claude/projects)")
    js = argparse.ArgumentParser(add_help=False)
    js.add_argument("--json", action="store_true", help="machine-readable output")
    scan = argparse.ArgumentParser(add_help=False)
    scan.add_argument("--no-scan", action="store_true", help="skip the stalled-session scan")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("add", parents=[js], help="new task (pending)")
    p.add_argument("title")
    p.add_argument("-d", "--description")
    p.add_argument("-p", "--priority", choices=store.PRIORITIES, default=store.DEFAULT_PRIORITY)
    p.add_argument("--project", help="name or directory; unknown ones are created")
    p.add_argument("--kind", choices=store.TASK_KINDS, default="task")
    p.add_argument("--by", help="session that created it")
    p = sub.add_parser("list", parents=[js], help="tasks in execution order (default: open ones)")
    p.add_argument("--status", nargs="+", choices=store.TASK_STATUSES)
    p.add_argument("--all", action="store_true", help="include done and cancelled")
    p.add_argument("--project")
    p.add_argument("--kind", choices=store.ALL_TASK_KINDS)
    p = sub.add_parser("order", parents=[js], help="the ready queue in execution order")
    p.add_argument("--project")
    p.add_argument("--kind", choices=store.TASK_KINDS)
    p = sub.add_parser("move", parents=[js], help="move a task to stage N of its project")
    p.add_argument("id", type=int)
    p.add_argument("stage", type=int)
    sub.add_parser("whoami", parents=[js], help="who this process acts as in the audit log (identity.py: cli, "
                   "machine:<id>, task-manager:<session>, agent:<session>)")
    p = sub.add_parser("project", help="the ranked project list")
    ps = p.add_subparsers(dest="project_cmd", required=True)
    q = ps.add_parser("add", parents=[js], help="new project (bottom of the list unless --rank)")
    q.add_argument("name")
    q.add_argument("-d", "--description")
    q.add_argument("--path", help="its directory, so sessions there map to it")
    q.add_argument("--rank", type=int)
    ps.add_parser("list", parents=[js], help="projects by rank")
    q = ps.add_parser("show", parents=[js], help="one project with its description in full (D-374)")
    q.add_argument("project", help="name, directory or id")
    q = ps.add_parser("move", parents=[js], help="set a project's rank (1 = top)")
    q.add_argument("project")
    q.add_argument("rank", type=int)
    q = ps.add_parser("prio", parents=[js], help="set every open stage of a project")
    q.add_argument("project")
    q.add_argument("priority", choices=store.PRIORITIES)
    q = ps.add_parser("edit", parents=[js], help="rename / describe / set the path")
    q.add_argument("project")
    q.add_argument("--name")
    q.add_argument("-d", "--description")
    q.add_argument("--path")
    q.add_argument("--manager", metavar="SESSION",
                   help="managed project: this session works its stages, the dispatcher starts no "
                        "task sessions for it (\"\" = unmanaged)")
    q = ps.add_parser("delete", parents=[js], help="delete a project with nothing attached (D-323, owner-only)")
    q.add_argument("project")
    q.add_argument("--reason", required=True)
    q = ps.add_parser("launch", parents=[js], help="show / set the model and effort of the project's "
                      "task-manager session (D-260, owner-only)")
    q.add_argument("project")
    q.add_argument("--model", help=f"a full model id, e.g. {' or '.join(manager_launch.EXAMPLES)} (the newest version "
                   "of its class is what runs, D-408), or \"default\"")
    q.add_argument("--effort", help=f"{'|'.join(manager_launch.EFFORTS)} or \"default\"")
    p = sub.add_parser("show", parents=[js], help="task + history")
    p.add_argument("id", type=int)
    p = sub.add_parser("edit", parents=[js], help="change title/description/project/kind")
    p.add_argument("id", type=int)
    p.add_argument("--title")
    p.add_argument("-d", "--description")
    p.add_argument("--project")
    p.add_argument("--kind", choices=store.TASK_KINDS)
    p.add_argument("--sessions", metavar="N", help='estimated session windows this stage still needs '
                   '(stage ETA, D-213); "" = clear (the default from history is used)')
    p.add_argument("--agreed", metavar="FROM..TO", help='the stage\'s agreed date, e.g. "2026-12-24 18:00..2026-12-28 06:00" '
                   'or "2026-12-24" (Berlin); shown instead of the estimate; "" = clear')
    p = sub.add_parser("prio", parents=[js], help="set one stage's priority")
    p.add_argument("id", type=int)
    p.add_argument("priority", choices=store.PRIORITIES)
    p = sub.add_parser("block", parents=[js], help="blocked on a question for the user")
    p.add_argument("id", type=int)
    p.add_argument("question")
    p = sub.add_parser("answer", parents=[js], help="answer a blocked task -> pending")
    p.add_argument("id", type=int)
    p.add_argument("answer")
    p = sub.add_parser("start", parents=[js], help="pending or finishing -> in_progress")
    p.add_argument("id", type=int)
    p.add_argument("--session")
    p = sub.add_parser("finishing", parents=[js], help="in_progress -> finishing: only a last piece is left (D-394)")
    p.add_argument("id", type=int)
    p.add_argument("waits_for", help="what the last piece waits for, a short plain phrase")
    for name, arg in (("done", "summary"), ("cancel", "reason"), ("reopen", "reason")):
        p = sub.add_parser(name, parents=[js], help=f"{name} a task")
        p.add_argument("id", type=int)
        p.add_argument(arg, nargs="?")
    p = sub.add_parser("decide", parents=[js, scan], help="continue/ignore a stalled session")
    p.add_argument("session")
    p.add_argument("decision", choices=store.DECISIONS + ("clear",))
    p.add_argument("--note")
    p = sub.add_parser("rule", help="standing rules")
    rs = p.add_subparsers(dest="rule_cmd", required=True)
    q = rs.add_parser("add", parents=[js], help="always continue/ignore for a session or project")
    q.add_argument("scope", choices=store.RULE_SCOPES)
    q.add_argument("match")
    q.add_argument("decision", choices=store.DECISIONS)
    q.add_argument("--note")
    rs.add_parser("list", parents=[js])
    q = rs.add_parser("rm", parents=[js])
    q.add_argument("id", type=int)
    p = sub.add_parser("inbox", parents=[js, scan], help="blocked tasks + undecided stalled sessions; "
                       "list|show|reply|retry: the owner's messages from the dashboard (D-241)")
    ibs = p.add_subparsers(dest="inbox_cmd")
    q = ibs.add_parser("list", parents=[js], help="the owner's open messages (--all: the recent ones)")
    q.add_argument("--all", action="store_true")
    q = ibs.add_parser("show", parents=[js], help="one message in full")
    q.add_argument("id", type=int)
    q = ibs.add_parser("reply", parents=[js], help="answer a message (shown on the dashboard)")
    q.add_argument("id", type=int)
    q.add_argument("answer", help="a part between lines of ``` shows with a Copy button (a command to paste)")
    q.add_argument("--needs-input", action="store_true",
                   help="the reply asks the owner something or waits for their decision: it shows under "
                        "'Needs your input' until they answer or dismiss it (D-324)")
    q.add_argument("--option", action="append",
                   help="with --needs-input: a suggested answer button (repeat for more), saying with a verb what it "
                        "approves, e.g. 'Yes, remove the switch', never just 'ok' (D-440)")
    add_image_args(q)
    q = ibs.add_parser("retry", parents=[js], help="send a failed message again")
    q.add_argument("id", type=int)
    p = sub.add_parser("handoff", help="compaction hand-offs (D-144)")
    hs = p.add_subparsers(dest="handoff_cmd", required=True)
    q = hs.add_parser("write", help="save a hand-off for your compacted self (prints HANDOFF SAVED)")
    q.add_argument("--session", required=True, help="the writing session (full id or unique prefix)")
    q.add_argument("--json", dest="body", required=True, metavar="BODY",
                   help="JSON {summary, done, in_progress, next_steps, categories (the decision topics in work, at least "
                        "one: loaded after the /clear), owner_messages, in_flight, held_workers "
                        "(D-340: '<agent id>: <task>, branch <b>' per worker held for the /clear), lessons, "
                        "working_notes, drop_working_notes (numbers of earlier notes that no longer hold; the last "
                        "hand-off's working notes are carried over), open_question_ids, notes}; - = stdin")
    q.add_argument("--project", help="name or directory (default: the project the session manages)")
    q = hs.add_parser("show", parents=[js], help="the latest hand-off")
    q.add_argument("--session", help="only this session's (id or unique prefix)")
    q.add_argument("--all", action="store_true", help="the recent ones, newest first")
    p = sub.add_parser("worker", help="hold background workers' reports across the hand-off + /clear (D-340)")
    wks = p.add_subparsers(dest="worker_cmd", required=True)
    q = wks.add_parser("hold", help="the task-manager, before its hand-off: hold these workers")
    q.add_argument("ids", nargs="+", metavar="AGENT_ID")
    q = wks.add_parser("go", help="the task-manager, after the /clear: release them")
    q.add_argument("ids", nargs="*", metavar="AGENT_ID")
    q.add_argument("--all", action="store_true", help="every held worker")
    q = wks.add_parser("wait", help="the worker, before its final report: exit 0 = send it now, 3 = still held "
                                    "(run it again)")
    q.add_argument("id", nargs="?", metavar="AGENT_ID", help="your agent id (default: $AFCLAUDE_AGENT_ID)")
    q.add_argument("--max", type=float, default=worker_hold.WAIT_MAX, help="seconds to poll (default %(default)s)")
    wks.add_parser("list", help="the held workers")
    q = wks.add_parser("carry", help="the task-manager, after a /clear: copy finished workers into this session so "
                                     "SendMessage can continue them")
    q.add_argument("ids", nargs="+", metavar="AGENT_ID")
    q.add_argument("--session", help="the current session's id (default: $CLAUDE_CODE_SESSION_ID)")
    p = sub.add_parser("automation", help="the automation pause (D-234/D-235): status | resume | pause")
    ats = p.add_subparsers(dest="automation_cmd")
    ats.add_parser("status", parents=[js], help="paused or not, why, since when; every paused project (the default)")
    q = ats.add_parser("resume", parents=[js], help="clear the install-wide pause: the runners start and continue "
                       "again (a paused project stays paused: --project / --all)")
    q.add_argument("--project", help="clear only this project's pause (name, directory or id)")
    q.add_argument("--all", action="store_true", help="clear the install-wide pause and every project's")
    q.add_argument("--force-unvalidated", action="store_true", help="a restored install: lift the pause although its post-restore "
                   "validation (afclaude validate, phase 5d X6) has not passed parts a and b")
    q = ats.add_parser("pause", parents=[js], help="pause every runner (or one project's) by hand")
    q.add_argument("reason", nargs="?", help="why (shown in the quickview)")
    q.add_argument("--project", help="pause only this project's runs (name, directory or id)")
    p.set_defaults(json=False)
    p = sub.add_parser("driven", help="the sessions AFClaude drives and their tmux names (phase 3b): list | check")
    dvs = p.add_subparsers(dest="driven_cmd", required=True)
    q = dvs.add_parser("list", parents=[js], help="the live rows: session, kind, tmux name, project")
    q.add_argument("--all", action="store_true", help="the ended ones too")
    dvs.add_parser("check", parents=[js], help="rows vs. the projects' task-managers and the live tmux sessions "
                                               "(exit 1 on a mismatch)")
    p = sub.add_parser("host", help="the part of AFClaude on the server (D-692): renew")
    hs = p.add_subparsers(dest="host_cmd", required=True)
    hs.add_parser("renew", help="ask it to renew itself now (refused while a session works or a window start is near)")
    p = sub.add_parser("run-now", help="run now, outside the window and the budget (phase 3b S5, D-153): "
                                      "work PROJECT | continue SESSION | review | list")
    rns = p.add_subparsers(dest="run_now_cmd", required=True)
    q = rns.add_parser("work", parents=[js], help="continue the project's task-manager now (created at its first "
                                                  "start)")
    q.add_argument("project", help="name, directory or id")
    q = rns.add_parser("continue", parents=[js], help="continue one stalled session now (no decision needed)")
    q.add_argument("session", help="session id or unique prefix")
    rns.add_parser("review", parents=[js], help="a one-off usage review now, without its quota wait")
    q = rns.add_parser("list", parents=[js], help="the open requests")
    q.add_argument("--all", action="store_true", help="the recent ones too, with their outcome")
    p = sub.add_parser("sprint", help="sprint mode (D-403/D-404, docs/sprint_plan.md): start | stop | status")
    sps = p.add_subparsers(dest="sprint_cmd", required=True)
    q = sps.add_parser("start", parents=[js], help="queue a sprint for the project's task-manager: it runs until "
                                                   "the week is full (S1 records the row; S2 acts on it)")
    q.add_argument("--project", help="name, directory or id (default: this directory's project)")
    q.add_argument("--mode", choices=actions.SPRINT_END_MODES,
                   help="week-full (until the week is full) | extra-reset (full, then an extra weekly reset used "
                        "and filled again); default the setting sprint_end_mode")
    q.add_argument("--stop-pct", type=float, metavar="N", help="this sprint's session stop % (setting "
                                                               "sprint_session_stop_pct, 85-97)")
    q = sps.add_parser("stop", parents=[js], help="queue the end of the project's open sprint")
    q.add_argument("--project", help="name, directory or id (default: this directory's project)")
    q.add_argument("--reason", help="why (kept with the sprint's end reason)")
    sps.add_parser("status", parents=[js], help="the open sprint and the recent ones")
    p = sub.add_parser("goal", help="the running week full by a set date, with a reserve (D-681, D-682): set | show | clear")
    gls = p.add_subparsers(dest="goal_cmd", required=True)
    q = gls.add_parser("set", parents=[js], help="set it (again: replace it), for the running week only")
    g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--promo-ends", metavar="DAY", help=f"the day something ends: the week is full by midnight the day "
                                                       f"before ({week_goal.DAY_FORMS})")
    g.add_argument("--full-by", metavar='"DAY HH:MM"', help="that very time; 24:00 = the end of the day")
    g = q.add_mutually_exclusive_group()
    g.add_argument("--reserve", type=float, metavar="PCT", help="weekly %% that stays free for you until the reset (default 0)")
    g.add_argument("--reserve-sessions", type=float, metavar="N", help="the same as a number of full session windows")
    gls.add_parser("show", parents=[js], help="the goal and what it means now")
    gls.add_parser("clear", parents=[js], help="back to the normal rules")
    p = sub.add_parser("writers", parents=[js], help="who may write the database (K5 part 2b, D-344): "
                                                     "`container` = only the container does, `host` = any process "
                                                     "(the rollback); no value = show")
    p.add_argument("value", nargs="?", choices=(store.WRITERS_CONTAINER, store.WRITERS_HOST),
                   help="container (run it inside the container: through the host wrapper) | host")
    p = sub.add_parser("usage-recount", help="count a stored usage sample again that counted transcripts twice (a restore "
                                             "into other folders before the offsets moved along): shows before and after; "
                                             "--apply corrects it, its series line and its session window (audited)")
    p.add_argument("at", help="the sample's time as stored (UTC ISO, or its start: 2026-12-24T18:34)")
    p.add_argument("--reason", default="counted transcripts again that a move had copied", help="kept with the correction")
    p.add_argument("--apply", action="store_true", help="store the correction (without it: a dry run)")
    p = sub.add_parser("start-insert", help="a one-time system line for a session's next run start (5e, the cut-over's "
                                            "new paths; marked as AFClaude's, not the owner's): add | show")
    sis = p.add_subparsers(dest="start_insert_cmd", required=True)
    q = sis.add_parser("add", parents=[js], help="set (or replace) the session's start insert, unconsumed")
    q.add_argument("--session", required=True, help="the full session id")
    q.add_argument("--text", required=True, help="the line")
    q.add_argument("--source", required=True, help="who writes it, a short name (e.g. cutover-5e)")
    q = sis.add_parser("show", parents=[js], help="the session's start insert and whether it went out")
    q.add_argument("--session", required=True, help="the full session id")
    p = sub.add_parser("doc", help="project docs in the DB: progress, goals, exceptions, alerts, reviews")
    ds = p.add_subparsers(dest="doc_cmd", required=True)
    q = ds.add_parser("list", parents=[js], help="the project's docs")
    q.add_argument("--project", help="name or directory (default: this directory's project)")
    q = ds.add_parser("show", parents=[js], help="a doc's current text")
    q.add_argument("name")
    q.add_argument("--project", help="name or directory (default: this directory's project)")
    q.add_argument("--entries", type=int, default=0, metavar="N", help="its newest N entries instead")
    q = ds.add_parser("append", parents=[js], help="add an entry to a log doc (progress|exceptions|alerts)")
    q.add_argument("name")
    q.add_argument("text", help="the entry (- = stdin)")
    q.add_argument("--project", help="name or directory (default: this directory's project)")
    q.add_argument("--cutover", action="store_true",
                   help="only for tools/cutover_5e.py's failure alert: written as runner:cutover, so it isn't use of the new install")
    q = ds.add_parser("set", parents=[js], help="replace a doc's whole text (goals, review:<name>)")
    q.add_argument("name")
    q.add_argument("text", help="the new text (- = stdin)")
    q.add_argument("--project", help="name or directory (default: this directory's project)")
    q.add_argument("--version", type=int, help="the doc version you read (a mismatch is refused)")
    q = ds.add_parser("import", parents=[js], help="sync the doc files into the DB (idempotent)")
    q.add_argument("--repo", help="the project's directory (default: this repo)")
    q.add_argument("--project", help="project name (default: the project of --repo)")
    q.add_argument("--force", action="store_true", help="on a conflict the file wins")
    q = ds.add_parser("export", parents=[js], help="regenerate PROGRESS.md, GOALS.md, EXCEPTIONS.md (D-181)")
    q.add_argument("--repo", help="the project's directory (default: this repo)")
    q.add_argument("--project", help="project name (default: the project of --repo)")
    q.add_argument("--check", action="store_true", help="report only, write nothing")
    q.add_argument("--emit", action="store_true",
                   help="write nothing: print the three files' texts as JSON ({files: {name: {result, text}}}) for "
                        "tools/write_docs.py on the host (the container cannot write the host's repo)")
    p = sub.add_parser("decision", help="the owner's decisions in the DB (D-242): tldr | find | show | keywords | topics | "
                                      "add | move | edit | expire | delete | confirm | link | import")
    dcs = p.add_subparsers(dest="decision_cmd", required=True)
    q = dcs.add_parser("tldr", parents=[js], help="one line per current decision: id, title, [state]")
    q.add_argument("--all", action="store_true", help="also the done, superseded and proposed ones")
    q = dcs.add_parser("find", parents=[js], help="the full entries matching keywords (keyword matches "
                                                  "first, then full-text hits)")
    q.add_argument("keywords", nargs="+", help="keywords or phrases (quote a phrase); any may match")
    q.add_argument("--all", action="store_true", help="also the done, superseded and proposed ones")
    q.add_argument("--limit", type=int, default=10, help="entries shown (default 10; 0 = all)")
    q = dcs.add_parser("compact", help="tidy the decision store: proposals the owner approves one by one (D-706)")
    cps = q.add_subparsers(dest="compact_cmd", required=True)
    cps.add_parser("brief", help="the reviewing agent's task, to be followed to the letter")
    c = cps.add_parser("list", help="what to review, in portions")
    c.add_argument("--part", type=int, help="portion to print (none: how many there are)")
    c.add_argument("--size", type=int, default=30000, help="characters per portion (default 30000)")
    c = cps.add_parser("add", help="add proposals from a JSON file (- = stdin): one object or a list")
    c.add_argument("file")
    c = cps.add_parser("sentences", help="replace the sentences of open proposals (D-722): the task-manager")
    c.add_argument("file", help='JSON {"proposal number": "sentence"}')
    c = cps.add_parser("by", help="name what replaces the words open shortenings cut (D-726): the task-manager")
    c.add_argument("file", help='JSON {"proposal number": ["D-nnn"]}')
    c = cps.add_parser("duplicates", help="remove every entry the code proves another contains, and approve "
                                          "what drops no words of the owner, without asking (D-713, D-715, D-728)")
    c.add_argument("--dry-run", action="store_true", help="only list them")
    c = cps.add_parser("contained", help="the contained proofs to confirm (D-715): the project's task-manager")
    g = c.add_mutually_exclusive_group()
    g.add_argument("--confirm", type=int, metavar="N", help="every rule is covered: the entry goes")
    g.add_argument("--reject", type=int, metavar="N", help="not sure: the owner is asked")
    c.add_argument("--why", help="what you checked (needed with --confirm and --reject)")
    c = cps.add_parser("close", help="close a run with its summary")
    c.add_argument("run", type=int)
    c = cps.add_parser("show", parents=[js], help="the proposals and the summary")
    c.add_argument("--run", type=int)
    q = dcs.add_parser("show", parents=[js], help="one decision's full entry")
    q.add_argument("id", help="D-NNN or M-NNN")
    q = dcs.add_parser("keywords", parents=[js], help="add or remove keywords of a decision (audited)")
    q.add_argument("id", help="D-NNN or M-NNN")
    q.add_argument("op", choices=("add", "remove"))
    q.add_argument("keywords", nargs="+", help="one or more keywords (quote one with spaces)")
    q = dcs.add_parser("topics", parents=[js], help="topics of a decision, or every topic in use (reuse before "
                                                    "adding one; keep the total low)")
    q.add_argument("id", nargs="?", help="D-NNN or M-NNN; without it the topics in use are listed")
    q.add_argument("op", nargs="?", choices=("add", "remove"))
    q.add_argument("topics", nargs="*", help="one or more topics")
    q = dcs.add_parser("add", parents=[js], help="write a decision into the DB",
                       formatter_class=argparse.RawDescriptionHelpFormatter,
                       epilog=textwrap.fill(decisions.HOW_FULL, 100))
    q.add_argument("--title", required=True, help="where it is relevant, never the rule; at most "
                   f"{decisions.TITLE_MAX} characters")
    q.add_argument("--topic", action="append", required=True, help="a topic (repeat; at least one, D-284)")
    q.add_argument("--author", choices=store.DECISION_AUTHORS, required=True,
                   help="owner: the owner's words, active at once (not for an autonomous session); "
                        "task-manager: your own, active at once; with --supersedes (an owner's entry) it is "
                        "proposed until the owner confirms (D-322)")
    q.add_argument("--words", action="append", help="the owner's exact words (required for author owner; repeat "
                   "for several quotes, all from one message; an autonomous session's must occur in a message "
                   "of the owner in its own session: inbox or chat)")
    q.add_argument("--from", dest="ref", metavar="inbox:N|chat:SESSION:UUID",
                   help="which owner message the words are from, when several contain them (autonomous session); "
                        "inbox:N may be the owner's click on an answer button (words = its exact text)")
    q.add_argument("--supersedes", action="append", metavar="ID",
                   help="an owner's decision this entry replaces, rewords or merges (repeat): the entry waits for the "
                        "owner's confirmation (D-322); the original is deleted when it is confirmed")
    for f in ("summary", "scope", "source", "interpretation", "date", "status", "slug"):
        q.add_argument(f"--{f}")
    q.add_argument("--keyword", action="append", help="a keyword (repeat)")
    q.add_argument("--project", help="required: the project's name for what concerns that project only, none "
                   "only for a rule every project follows (left out only with --supersedes: then the project of "
                   "those entries, if they share one)")
    q.add_argument("--judge", action="append", metavar="ID=VERDICT", help="fits | refines | replaces[:QUOTE] | "
                   "conflicts, for each current decision the refused add listed (repeat)")
    q.add_argument("--none-touch", metavar="WHY", help="none of the listed ones touches this, and why (kept); "
                   "needs --shown")
    q.add_argument("--shown", type=lambda s: s.split(","), metavar="ID,ID", help="the ids --none-touch covers")
    _removed_maybe_flags(q)
    q = dcs.add_parser("judge", parents=[js], help="judge two saved entries against each other (audited)")
    q.add_argument("id", metavar="NEW")
    q.add_argument("other", metavar="OLD")
    q.add_argument("verdict", metavar="VERDICT", help="fits | refines | replaces:QUOTE (from NEW's words) | "
                   "conflicts")
    q = dcs.add_parser("resolve", parents=[js], help="settle an open conflict the owner answered outside its "
                       "question (audited)")
    q.add_argument("id", metavar="ID")
    q.add_argument("other", metavar="ID2")
    q.add_argument("--keep", required=True, help="the id that holds, or both")
    q.add_argument("--words", help="the owner's words (required for both, and for an autonomous session)")
    q.add_argument("--from", dest="ref", metavar="inbox:N|chat:SESSION:UUID")
    q = dcs.add_parser("ask", parents=[js], help="ask the owner again about a conflict still open after their "
                       "answer (audited)")
    q.add_argument("id", metavar="ID")
    q.add_argument("other", metavar="ID2")
    q.add_argument("--note", help="what is still unclear, shown in the question")
    q = dcs.add_parser("area", parents=[js], help="all current decisions of the topics, short: number, title, "
                       "the exact words; in pages (load once at a session's start)")
    q.add_argument("topics", nargs="+", metavar="TOPIC")
    q.add_argument("--page", type=int, default=1, help="the next page, with --after, as the page before says")
    q.add_argument("--after", metavar="D-NNN", help="the last entry of the page before")
    dcs.add_parser("long-titles", parents=[js], help="current entries whose title is too long (reads only)")
    q = dcs.add_parser("uncovered", parents=[js], help="owner messages with parts no entry quotes (Berlin time)")
    q.add_argument("--since", required=True, metavar="YYYY-MM-DD[ HH:MM]")
    q.add_argument("--until", metavar="YYYY-MM-DD[ HH:MM]")
    q.add_argument("--session", action="append", help="another session to read (repeat)")
    q = dcs.add_parser("covered", parents=[js], help="mark those parts: stored in an entry, or nothing to store "
                       "(audited)")
    q.add_argument("ref", metavar="inbox:N|chat:SESSION:UUID")
    g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--in", dest="in_decision", metavar="D-n", help="the entry that holds it")
    g.add_argument("--nothing", metavar="WHY", help="a question, a one-off order, chatter")
    q.add_argument("--part", action="append", metavar="ID", help="only these parts (default: all open ones)")
    q = dcs.add_parser("move", parents=[js], help="move decisions to a project, all or nothing (audited)")
    q.add_argument("ids", nargs="*", metavar="ID", help="D-NNN or M-NNN")
    q.add_argument("--project", required=True, help="the target project, or none for all projects")
    q.add_argument("--from-file", metavar="FILE", help="tab-separated id, target, ...: moves the rows whose "
                                                       "target is --project (none: for-all)")
    q.add_argument("--reason", help="kept in the audit rows")
    q.add_argument("--dry-run", action="store_true", help="check and show, write nothing")
    q = dcs.add_parser("edit", parents=[js], help="overwrite fields of a native decision (audited; \"\" clears)")
    q.add_argument("id")
    for f in ("title", "date", "status", "summary", "source", "scope", "interpretation", "slug"):
        q.add_argument(f"--{f}")
    q.add_argument("--words", action="append", help="the words it holds; with --from repeat it, in the order they "
                   "shall stand: each piece quoted from that message or from the entry's present words")
    q.add_argument("--version", type=int, help="the version you read (refuse if it changed)")
    q.add_argument("--from", dest="ref", metavar="inbox:N", help="a change asked for under this decision on the "
                   "Decisions page, at least one --words from that message (can be undone there)")
    q.add_argument("--keyword", action="append", help="with --from: the keywords from now on (repeat)")
    q.add_argument("--judge", action="append", metavar="ID=VERDICT", help="with --from: fits | refines, for each "
                   "close decision the refused edit listed (repeat)")
    q.add_argument("--none-touch", metavar="WHY", help="with --from: none of the listed ones touches this, and why")
    q.add_argument("--shown", type=lambda s: s.split(","), metavar="ID,ID", help="the ids --none-touch covers")
    _removed_maybe_flags(q)
    q = dcs.add_parser("expire", parents=[js], help="an expired one-off leaves the list for the change history")
    q.add_argument("id")
    q.add_argument("--reason", help="added to 'expired' in the audit row")
    q.add_argument("--words", help="the owner's yes, exactly as written (an autonomous task-manager, for an owner's "
                                   "entry; with --from)")
    q.add_argument("--from", dest="ref", metavar="inbox:N", help="the owner message the words are from")
    q.add_argument("--version", type=int)
    q = dcs.add_parser("delete", parents=[js], help="remove a decision that no longer applies (audited, old text kept)")
    q.add_argument("id")
    q.add_argument("--reason", required=True)
    q.add_argument("--version", type=int)
    q = dcs.add_parser("confirm", parents=[js], help="the owner confirms a proposed decision (an autonomous "
                                                     "session: against an owner message that names the id)")
    q.add_argument("id")
    q.add_argument("--from", dest="ref", metavar="inbox:N|chat:SESSION:UUID",
                   help="which owner message names the id, when several do (autonomous session)")
    q.add_argument("--version", type=int)
    q = dcs.add_parser("link", parents=[js], help="ID refines|requires|conflicts TO (shown with every hit)")
    q.add_argument("id")
    q.add_argument("kind", choices=store.DECISION_LINK_KINDS)
    q.add_argument("to")
    q.add_argument("--remove", action="store_true")
    p = sub.add_parser("question", help="questions for the owner (phase 4b Q3): ask | list | answer | close")
    qs = p.add_subparsers(dest="question_cmd", required=True)
    q = qs.add_parser("ask", parents=[js], help="ask the owner: plain words, the whole question in the text")
    q.add_argument("text", help="a part between lines of ``` shows with a Copy button (a command to paste)")
    q.add_argument("--title", help="a short heading (default: the first line of the text)")
    q.add_argument("--option", action="append", help="a short answer choice (repeat for more); the owner may "
                                                     "always type an answer of their own")
    q.add_argument("--project", help="name or directory (default: the project of the current directory)")
    add_image_args(q)
    q = qs.add_parser("list", parents=[js], help="the open questions")
    q.add_argument("--answered", action="store_true", help="the recent answered or closed ones instead")
    q.add_argument("--limit", type=int, default=30, help="with --answered: how many (default 30)")
    q = qs.add_parser("answer", parents=[js], help="the owner's answer to a plain question (not for an autonomous "
                                                   "session; a decision question is decided on the dashboard)")
    q.add_argument("id", type=int)
    q.add_argument("text")
    q = qs.add_parser("close", parents=[js], help="a question that no longer needs the owner (cancelled, audited)")
    q.add_argument("id", type=int)
    q.add_argument("--reason", required=True)
    p = sub.add_parser("refusals", parents=[js], help="permission prompts refused during runs, grouped by cause (D-425): "
                                                      "list | show | solve | reopen")
    p.add_argument("--all", action="store_true", help="also the solved ones")
    p.add_argument("--project", help="name or directory (default: all projects)")
    rs = p.add_subparsers(dest="refusals_cmd")
    q = rs.add_parser("show", help="the refused calls of one cause: what, why it asked, what was done instead")
    q.add_argument("id", type=int)
    q.add_argument("--limit", type=int, default=20)
    q = rs.add_parser("solve", help="it has a permanent way without a prompt now (records only, changes no permission)")
    q.add_argument("id", type=int)
    q.add_argument("--note", required=True, help="which way")
    q = rs.add_parser("reopen", help="undo solve")
    q.add_argument("id", type=int)
    q.add_argument("--note")
    p = sub.add_parser("notice", help="notices for the owner on the dashboard (D-306): post | list | dismiss")
    ns = p.add_subparsers(dest="notice_cmd", required=True)
    q = ns.add_parser("post", parents=[js], help="post a notice (shown until the owner dismisses it)")
    q.add_argument("--title", required=True, help=f"one line, at most {store.NOTICE_TITLE_MAX} characters")
    q.add_argument("--text", required=True, help=f"the full content, at most {store.NOTICE_TEXT_MAX} "
                                                 "characters; - = stdin; a part between lines of ``` shows with a Copy button (a command to paste)")
    q.add_argument("--project", help="name or directory of the project it is about (default: none)")
    q.add_argument("--cutover", action="store_true",
                   help="only for tools/cutover_5e.py's steps for the owner: written as runner:cutover, once per --source")
    q.add_argument("--source", help="with --cutover: the notice's unique key")
    q.add_argument("--replaces", type=int, metavar="M", help="dismiss notice M, which this one updates (needs --reason)")
    q.add_argument("--reason", help="with --replaces: why M no longer holds")
    add_image_args(q)
    q = ns.add_parser("list", parents=[js], help="the notices still shown")
    q.add_argument("--all", action="store_true", help="also the dismissed ones")
    q = ns.add_parser("dismiss", parents=[js], help="dismiss a notice")
    q.add_argument("id", type=int)
    q.add_argument("--reason", help="why it no longer holds, plain words for the owner (a task-manager must give one)")
    q.add_argument("--solved", action="store_true", help="the matter is fully over (a task-manager: this or --replaced-by)")
    q.add_argument("--replaced-by", type=int, metavar="N", help="the newer, shown notice with the current state")

    p = sub.add_parser("file", help="the files and pictures sent in the dashboard (D-733): list | remove")
    fs = p.add_subparsers(dest="file_cmd", required=True)
    fs.add_parser("list", parents=[js], help="the biggest files and pictures still there, with their ids")
    q = fs.add_parser("remove", parents=[js], help="remove ones that have served their purpose (a screenshot of a "
                                                  "fixed issue); the message stays and says so")
    q.add_argument("--file", type=int, action="append", default=[], metavar="ID", help="repeatable")
    q.add_argument("--picture", type=int, action="append", default=[], metavar="ID", help="repeatable")
    q.add_argument("--reason", required=True, help="a few plain words, shown where the file was")

    p = sub.add_parser("machine", help="machine users, one per machine running Claude Code (D-195, phase 5a): "
                                       "code | register | register-host | list | rename | revoke")
    ms = p.add_subparsers(dest="machine_cmd", required=True)
    q = ms.add_parser("code", parents=[js], help="a one-time registration code (shown once, 15 minutes)")
    q.add_argument("--user", type=int, help="re-issue the token of this machine user")
    q.add_argument("--ttl", type=int, default=15, help="minutes it stays valid (default 15, at most 60)")
    q = ms.add_parser("register", parents=[js], help="spend a code: a machine user and its token")
    q.add_argument("target", nargs="?", metavar="URL|CODE",
                   help="the dashboard's address (on another computer), else the code; a code left out is asked for")
    q.add_argument("code", nargs="?", help="with an address: the code")
    q.add_argument("--label", help="the machine user's name (default: this host's name)")
    where = q.add_mutually_exclusive_group()
    where.add_argument("--file", help=f"token file (default {MACHINE_FILE})")
    where.add_argument("--print", action="store_true", help="show the token once instead of writing a file")
    q.add_argument("--force", action="store_true", help="replace an existing token file")
    q = ms.add_parser("register-host", parents=[js], help="this host's machine user with the owner role, in one "
                                                          "step (the owner, in a plain shell: A7)")
    q.add_argument("--label", help="the machine user's name (default: this host's name)")
    q.add_argument("--file", help=f"token file (default {MACHINE_FILE})")
    ms.add_parser("list", parents=[js], help="the machine users, their tokens and grants")
    q = ms.add_parser("rename", parents=[js], help="change a machine user's label")
    q.add_argument("id", type=int)
    q.add_argument("label")
    q = ms.add_parser("revoke", parents=[js], help="end a machine user: every token revoked")
    q.add_argument("id", type=int)

    p = sub.add_parser("grant", help="roles (phase 5a, D-172, D-192): set | remove | list")
    gs = p.add_subparsers(dest="grant_cmd", required=True)
    for name, helptext in (("set", "give a user the owner role or a level on a project"),
                           ("remove", "take a manual grant away")):
        q = gs.add_parser(name, parents=[js], help=helptext)
        q.add_argument("user", type=int, help="the user id (machine list shows it)")
        what = q.add_mutually_exclusive_group(required=True)
        what.add_argument("--owner", action="store_true", help="the owner role")
        what.add_argument("--project", help="a project (name or directory)")
        if name == "set":
            q.add_argument("--level", choices=("viewer", "editor", "manager"), help="for --project")
    q = gs.add_parser("list", parents=[js], help="the grants")
    q.add_argument("--user", type=int, help="only this user's")

    p = sub.add_parser("proposals", parents=[js], help="agents' proposals for the task-manager (phase 5a A4, D-182)")
    p.add_argument("--project", help="name or directory (default: every project you may see)")
    p.add_argument("--all", action="store_true", help="every proposal, the decided ones too")
    p.add_argument("--status", choices=("proposed", "approved", "edited", "rejected", "postponed"))
    p.add_argument("--shadow", action="store_true", help="also the shadow week's old records (already applied)")
    p.add_argument("--show", type=int, metavar="ID", help="one proposal with its payload")
    p = sub.add_parser("review", parents=[js], help="decide an agent's proposal (D-188): approve | edit | reject | "
                                                    "postpone")
    p.add_argument("id", type=int)
    p.add_argument("decision", choices=("approve", "edit", "reject", "postpone"))
    p.add_argument("--note", help="why (needed for reject)")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="edit: a field to change (repeatable)")
    p.add_argument("--payload", metavar="JSON", help="edit: the fields to change, as a JSON object")

    p = sub.add_parser("runs", parents=[js], help="agent runs and their summaries (phase 5a A4, §3.8)")
    p.add_argument("--project", help="name or directory (default: every project you may see)")
    p.add_argument("--open", action="store_true", help="only the runs still going")
    p.add_argument("--show", type=int, metavar="ID", help="one run's summary")
    p = sub.add_parser("run-hook", help="SubagentStart / SubagentStop hook: opens / closes a subagent's run; "
                                        "deliver: the PostToolUse hook on Agent, a run's summary into the "
                                        "task-manager's context (JSON payload on stdin)")
    p.add_argument("hook", choices=("start", "stop", "deliver"))
    p = sub.add_parser("forward", parents=[js], help="pass an agent-blocked task's question on to the human inbox "
                                                     "(the task-manager's step)")
    p.add_argument("id", type=int)

    p = sub.add_parser("roles", help="the role rules (permissions.py): mode (they are always on)")
    rs = p.add_subparsers(dest="roles_cmd", required=True)
    rs.add_parser("mode", parents=[js], help="answers roles_enforce: on")
    return ap


def db_error(e, args):
    """A database error -> the hand-back text on stderr (docs/dashboard_design/07_data_model.md §7.8): class,
    message, what was not saved, the escalation, the next step. -> exit code 1. A failed write
    was already recorded and escalated by actions.perform; any other (a read, opening the DB)
    is reported here."""
    err = store.as_db_error(e)
    if err.escalation is None:
        store.report_db_error(err, actor=identity.fallback_actor(), action=f"cli:{args.cmd}", write=False,
                              params={k: v for k, v in vars(args).items() if k not in ("db", "func")},
                              db_path=args.db)
    print(store.handback_text(err), file=sys.stderr)
    return 1


def delivery_notice(conn, args):
    """Phase 5a A5 (§3.8): when the caller is a project's task-manager and a subagent run of its project finished
    without its summary being delivered (a background subagent), say so once on stderr (stdout may be JSON) and
    mark it delivered. One query when no run waits. A failure here is shown, never swallowed (D-235), but does not
    turn a command that already ran into a failed one."""
    if args.cmd == "run-hook":
        return
    try:
        if store.any_undelivered_run(conn):
            line = delivery.notice(conn, who(conn))
            if line:
                print(line, file=sys.stderr)
    except Exception as e:      # noqa: BLE001 - reported on stderr: the command itself succeeded
        print(f"error: the run-summary notice failed: {type(e).__name__}: {e}", file=sys.stderr)


def main(argv=None):
    try:
        return _entry(argv)
    except store.DataDirError as e:         # no default for the data directory (D-180): the setup chooses it
        print(f"error: {e}", file=sys.stderr)
        return 1


def _entry(argv=None):
    args = parser().parse_args(argv)
    args.argv = list(sys.argv[1:] if argv is None else argv)
    if args.cmd == "machine" and args.machine_cmd == "register" and "://" in (args.target or ""):
        try:                   # no data folder, no database: the other computer's side (machine_remote.py)
            return register_remote(args) or 0
        except (ValueError, OSError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
    if args.cmd == "worker" and args.worker_cmd == "carry":    # transcripts only: no data folder, any checkout
        return worker_carry.cli(args)
    if args.cmd == "worker":   # no connection: a waiting worker holds none
        main_checkout = linked_worktree_without_db(args, dir_only=True)
        if main_checkout is not None:       # the holds are in the main checkout's data folder, not here: say so, don't guess
            print(f"error: no AFClaude data folder here: run `tasks.py worker {args.worker_cmd}` from the main checkout "
                  f"{main_checkout} (this is a git worktree: it has no data/)", file=sys.stderr)
            return worker_hold.EXIT_WRONG_CHECKOUT
        return worker_hold.cli(args, args.db or store.DB_PATH)
    if args.cmd == "run-hook" and hook_is_inert(args):
        return print("no run: this checkout is not the live install (no database): nothing recorded") or 0
    main_checkout = linked_worktree_without_db(args)
    if main_checkout is not None:       # no connect, no alert, nothing written: a local error only
        print(f"error: no AFClaude database here: run tasks.py from the main checkout {main_checkout} "
              "(this is a git worktree: it has no data/)", file=sys.stderr)
        return 1
    if args.cmd == "run-hook" and args.hook == "deliver":
        # the PostToolUse hook has 30 s: every DB wait is short and tried once (a lock is an error it shows)
        with store.quick_waits(HOOK_BUSY):
            return _main(args)
    return _main(args)


HOOK_BUSY = 2.0     # seconds a DB lock is waited for in `run-hook deliver` (store.quick_waits)


def _main(args):
    try:
        conn = store.connect(args.db)
    except (store.DBError, sqlite3.Error) as e:
        return db_error(e, args)
    try:
        rc = run(conn, args)
        if not rc:
            delivery_notice(conn, args)
        return rc
    except actions.Proposed as e:                   # an agent's write stored as a proposal: nothing was changed
        print(json.dumps(e.to_json(), ensure_ascii=False) if getattr(args, "json", False) else e.message)
        return 0
    except (ValueError, LookupError) as e:          # validation, bad transition, not found
        msg = e.args[0] if isinstance(e, LookupError) and e.args else str(e)
        print(f"error: {msg}", file=sys.stderr)
        return 1
    except (store.DBError, sqlite3.Error) as e:     # the DB error path, incl. the schema guard
        return db_error(e, args)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
