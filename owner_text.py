#!/usr/bin/env python3
"""Plain words for the owner (D-345, D-347): what an alert's phone push and the quickview's pause
banner say, kept apart from the technical detail.

    "a lot of them seem kinda nothing or illegabpe because they are too condensed for me as a human
     to get it without the whole context" (D-345)

A fail-stop (failstop.fail) or an alert (notify.notify) keeps its technical subject and detail: they
go to the component's log, the stored pause reason and the alerts doc, where the task-manager reads
them. The owner sees only the owner text, found here from that subject: RULES (a pattern on the
subject -> the sentence) for the known subjects, runner job failures by the job's plain name (JOBS),
and GENERIC for every subject without a rule (never the raw subject). One table serves both the push
(push_line, at alert time) and the banner (for_pause, from the stored reason at export time), so the
two always say the same, and no schema holds a second text. Every text here passes
actions.notice_unreadable (test_owner_text checks each one): no ids, commands, file names, hashes or
code names (but for the expired login's blocks to copy, D-676), and no "Nothing to do" line (D-347). What stops, pauses and alerts does not change
(D-234/D-235/D-257/D-282): only the words the owner sees.
"""
from __future__ import annotations

import re
from typing import Optional

import claude_auth

PUSH_MAX = 180          # a push longer than this is cut (at a sentence, else a word)
GENERIC = "Something inside AFClaude went wrong. The task-manager has the technical details."
HAND = "AFClaude was paused by hand."

# D-676: the expired login says what to paste. login_text adds one command block per place (claude_auth.login_commands),
# the only commands in an owner text; notice_unreadable leaves blocks (outside_blocks) alone.
LOGIN = "Your Claude login on the server has expired. AFClaude waits for you to sign in and then goes on by itself."
LOGIN_ONE = "Paste this into a terminal on the server (Remote Control can't do it):"
LOGIN_MORE = "Paste each of these into a terminal on the server (Remote Control can't do it):"
LOGIN_AFTER = ("The command prints a web link: open it, sign in, and if the page shows a code, paste it back into the "
               "terminal. If AFClaude is paused, it stays paused until the task-manager lifts the pause: open a chat "
               "with it and say that you signed in.")
LOGIN_NO_COMMAND = ("AFClaude can't tell which sign-in on the server it is, so there is no command to copy here. Open a "
                    "chat with the task-manager about it.")
LOGIN_ELSEWHERE = "The commands to sign in are on the dashboard."
# the pause reason outlives the expiry: with no expired sign-in left, it must not say that one has expired now
LOGIN_WAS = "AFClaude stopped because your Claude login on the server had expired."
LOGIN_NONE = ("No sign-in is recorded as expired now. The pause stays until the task-manager lifts it: open a chat "
              "with it.")
# A block to copy (D-680, docs/dashboard_design/15_ui_guidelines.md): lines of three backticks around it.
BLOCK = re.compile(r"^[ \t]{0,3}```[\w+-]*[ \t]*\r?\n(?:.*?\r?\n)??[ \t]{0,3}```[ \t]*\r?$", re.M | re.S)
# The quickview's login card (export_quickview.auth_block, D-320/D-347): same facts as LOGIN, more room.
LOGIN_CARD_TITLE = "AFClaude waits for your Claude sign-in"
LOGIN_CARD_END = ("Nothing is lost: your messages, the runs you asked for and a missed start follow after the sign-in. This notice "
                  "goes away by itself once AFClaude has used Claude successfully again, usually within a few minutes.")
LOGIN_UNKNOWN_TITLE = "AFClaude can't tell if your Claude login still works"
LOGIN_UNKNOWN = ("Its saved login status could not be read. If automatic runs stop working, check that you are still "
                 "signed in to Claude on the server. The task-manager has the technical details.")
USAGE = ("AFClaude couldn't read how much of your Claude usage is left, so it holds new work rather than risk running "
         "into your limit.")
BUDGET = "AFClaude couldn't work out how much of your weekly Claude usage it may use, so it holds new work."
CRASH = "A part of AFClaude stopped with an unexpected error, so it holds new work until the cause is found."
START = "A planned work session did not start, because a check right before the start failed."
RECORD = "AFClaude couldn't save the record of a step it took, so it stopped to keep its records correct."
INBOX_MSG = ("A message you sent could not be passed on to the task-manager. It is still saved; the work it is about "
             "waits until the problem is fixed.")
DB = "AFClaude can't use its database right now, so nothing new starts. It goes on by itself once the database works again."
REVIEW = "A scheduled review of how much Claude usage AFClaude may use did not finish."

# The red banner of a failed database backup (D-350; backup_problems, export_quickview.backup_block): a title and
# the facts, what the owner can do, and that it goes away by itself. Keyed by the failure's cause (disk | other);
# the title by what failed (backup_problems.kind). No command, no file name, no raw error (D-345/D-347).
BACKUP_AUTO = "AFClaude keeps working meanwhile. This notice goes away by itself after the next successful backup."
BACKUP_TITLES = {"prune": "Cleaning up old database backups failed",
                 "verify": "A saved database backup did not pass its check"}
BACKUP_TITLE = "The backup of AFClaude's database failed"
BACKUP_TEXTS = {
    "disk": ("The server's disk is too full to make a backup of AFClaude's database. To fix it, free some disk space "
             "on the server, for example by deleting files you no longer need. The older backups are kept. "
             + BACKUP_AUTO),
    "other": ("A backup of AFClaude's database could not be made or did not check out. The older backups are kept, "
              "but your newest data is not safe in a backup until a new one works. The task-manager has the "
              "technical details: open a chat with it to have it looked at. " + BACKUP_AUTO),
}
# The continuous backup (the WAL archive check, source `wal_archive`, kind `wal`; D-366): reported only after
# several failed checks in a row; the daily backups are not affected.
WAL_TITLE = "The continuous backup of AFClaude's database is not working"
WAL_AUTO = "AFClaude keeps working meanwhile. This notice goes away by itself once the continuous backup works again."
WAL_TEXTS = {
    "disk": ("AFClaude copies every change to its database to a second place as it happens, so the database can be "
             "rolled back to any moment of the last few days. That copying keeps failing because the server's disk "
             "is nearly full. To fix it, free some disk space on the server, for example by deleting files you no "
             "longer need. The daily backups are not affected. " + WAL_AUTO),
    "other": ("AFClaude copies every change to its database to a second place as it happens, so the database can be "
              "rolled back to any moment of the last few days. That copying has failed several checks in a row, so "
              "the newest changes may not be safe there yet. The daily backups are not affected. The task-manager "
              "has the technical details: open a chat with it to have it looked at. " + WAL_AUTO),
}
BACKUP_UNKNOWN_TITLE = "AFClaude can't tell whether its last database backup worked"
BACKUP_UNKNOWN = ("The saved state of the backups could not be read. If this stays, ask the task-manager to look at "
                  "the database. AFClaude keeps working meanwhile.")


def outside_blocks(text: str) -> str:
    """`text` without its blocks to copy: what must be plain words."""
    return BLOCK.sub("", text)


def plain(text: str) -> str:
    """`text` without the fence lines, for places that show no boxes (the phone)."""
    return re.sub(r"^[ \t]{0,3}```[\w+-]*[ \t]*\r?$\n?", "", text, flags=re.M)


def login_text(commands: list[tuple[str, str]]) -> str:
    """The expired login's words with one block per place (claude_auth.login_commands); no place at all: it is over."""
    if not commands:
        return f"{LOGIN_WAS} {LOGIN_NONE}"
    ready = [(w, c) for w, c in commands if c]
    if not ready:
        return f"{LOGIN} {LOGIN_NO_COMMAND}"
    blocks = "".join(f"\n\n{w}:\n```\n{c}\n```" for w, c in ready)
    rest = f"\n\n{LOGIN_NO_COMMAND}" if len(ready) < len(commands) else ""
    return f"{LOGIN} {LOGIN_ONE if len(ready) == 1 else LOGIN_MORE}{blocks}{rest}\n\n{LOGIN_AFTER}"


def login_push(head: str) -> str:
    """The phone push of an expired login: the commands when they fit whole, never a cut one."""
    ready = [c for _, c in claude_auth.login_commands() if c]
    text = f"{head}Claude login expired, work waits for it. In a terminal on the server run: " + " and also: ".join(ready)
    if ready and len(text) <= PUSH_MAX:
        return text
    return f"{head}Claude login on the server expired. {LOGIN_ELSEWHERE}"


def backup_banner(kind: str, cause: str) -> dict[str, str]:
    """The banner's {title, text} for a backup failure of this kind and cause (backup_problems)."""
    if kind == "wal":
        return {"title": WAL_TITLE, "text": WAL_TEXTS.get(cause, WAL_TEXTS["other"])}
    return {"title": BACKUP_TITLES.get(kind, BACKUP_TITLE), "text": BACKUP_TEXTS.get(cause, BACKUP_TEXTS["other"])}


# (pattern on the subject, the owner's sentence); the first match wins, so the specific ones come first.
RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(p, re.I), t) for p, t in (
    # the Claude login (claude_auth.SUBJECT, host check logged_in)
    (r"^Claude login expired|^host check logged_in failed", LOGIN),
    (r"^session \S+ is refused for its Claude login, although the sign-in works",
     "A Claude session still uses its old sign-in, although the new one works. It has to be ended and started again."),
    (r"^AFClaude can't tell whether the Claude login works again",
     "AFClaude can't tell whether your Claude login works again: its test call fails for another reason. It keeps trying, and "
     "what needs Claude waits."),
    (r"did not go on after the sign-in$", "A Claude session did not go on with its work after you signed in again."),
    # records that could not be written (run_log rows, hand-offs and notes not marked)
    (r"could not be written to run_log|its \w+ row could not be written|not marked (?:consumed|included)", RECORD),
    # the usage reading and the budget model
    (r"usage reading failed", USAGE),
    (r"^pace watch failed", "AFClaude could not work out whether a work session uses your Claude usage at the right pace."),
    (r"^budget model failed|^last-stretch slot time failed", BUDGET),
    # session starts and hand-overs
    (r"^start of \S+ aborted|did NOT continue .*preflight failed|at a (?:postponed )?session-window start$", START),
    (r"^the new task-manager of .* did not reply|^no reply from \S+ .*to its hand-off",
     "A new task-manager session was started but did not answer, so AFClaude stopped instead of leaving the work "
     "half handed over."),
    (r"^compaction of \S+ failed",
     "A task-manager session got too long and could not be tidied up safely (its notes for carrying on were "
     "missing), so AFClaude stopped instead of losing work."),
    (r"^compaction \S+ of \S+ still recorded as running",
     "The tidy-up of a long task-manager session is still marked as running although it should have finished."),
    (r"session ran longer than one session length", "A Claude session has been running longer than planned."),
    (r"--session disagrees with the task-manager registry",
     "AFClaude's session watcher was started for the wrong session, so it stopped."),
    (r"^missed session-window start",
     "AFClaude missed a planned start of work by more than half an hour (the server or its service was probably "
     "down), so it did not start late."),
    (r"^the previous runner did not exit cleanly",
     "AFClaude's background service did not shut down cleanly last time (for example the server restarted), so it "
     "holds new work until nothing is left half done."),
    (r"^a scheduled job has no valid run time|^a planned act is not valid",
     "One of AFClaude's planned jobs has an invalid time or setting, so it was not run."),
    (r"^AFCLAUDE_LAYOUT is not valid", "AFClaude's setup on the server is not valid, so it could not start."),
    (r"^the master key is not usable", "AFClaude can't unlock its stored secrets, so it could not start."),
    (r"^a session stood still on a question",
     "A Claude session stood still on a question in its terminal. Your dashboard says what it was about and whether "
     "it goes on."),
    (r"^(?:look for an open prompt|open-call check) failed", "AFClaude couldn't check whether a Claude session is stuck on a "
     "question in its terminal."),
    # crashes and failed regular passes
    (r"(?:web service|inbox API) was not running|web service crashed",
     "The service behind your message box and dashboard had stopped."),
    (r"\bcrashed\b|^(?:watcher|postponed window-start|fill-up|compaction) pass failed|"
     r"^long-running session check failed", CRASH),
    # your messages (inbox)
    (r"^inbox message", INBOX_MSG),
    (r"^inbox (?:activity|delivery) check failed",
     "AFClaude couldn't check whether your messages reached the task-manager, so it holds work to make sure none "
     "get lost."),
    (r"^proposal wake failed", "AFClaude couldn't wake the task-manager to look at its agents' suggestions."),
    (r"was not running$", "A background service of AFClaude had stopped and is being started again."),
    # the server health check (hostcheck.py; logged_in is LOGIN above)
    (r"^host check disk failed", "The server is running low on disk space."),
    (r"^host check clock failed", "The server's clock is off, which can make AFClaude start work at the wrong time."),
    (r"^host check usage failed", "The server's health check couldn't read your Claude usage."),
    (r"^host check \S+ failed",
     "A health check of the server found a problem with the tools AFClaude needs to run Claude."),
    # the server part's renewal (host_renew.py)
    (r"^the server part could not be updated\. Line: (?P<line>.+?) Reason: (?P<why>.+)",
     "AFClaude could not update the part of itself that runs on the server: {why}. The old version keeps running. To try "
     "again, type this on the server: {line}"),
    (r"^the server part could not be updated nor put back\. Line: (?P<line>.+?) Reason: (?P<why>.+)",
     "AFClaude could not update its part on the server and could not put the old version back: {why}. To repair it, "
     "type this on the server: {line}"),
    (r"^the look at the server part's update failed",
     "AFClaude could not check whether the part of itself that runs on the server needs an update. It keeps running."),
    # the memory guard (memory_watch.py)
    (r"^the memory guard is not running",
     "The part of AFClaude that ends commands before they use up the server's memory is not running and could not be "
     "started, so AFClaude holds new work."),
    (r"^the memory guard keeps stopping",
     "The part of AFClaude that ends commands before they use up the server's memory keeps stopping, so AFClaude holds "
     "new work."),
    (r"^the memory guard can't end a command",
     "AFClaude could not end a command that uses too much of the server's memory, so it holds new work."),
    (r"^the memory guard reports an error|^the look at the memory guard failed",
     "The part of AFClaude that watches the server's memory reported a problem, so AFClaude holds new work."),
    (r"^the memory limits can't be used",
     "A memory limit in AFClaude's settings does not fit this server, so AFClaude holds new work."),
    (r"^a session keeps hitting the memory limits",
     "The same Claude session started commands that use too much memory again and again. AFClaude ended each of them."),
    (r"^too much memory is used and the memory guard finds no command to end \(the most uses \"(?P<program>.+)\": (?P<size>[\d.]+ [GM]B)\)",
     "The server is short of memory, and no command of AFClaude's is big enough to end for it. The program \"{program}\" "
     "uses the most: {size}."),
    (r"^too much memory is used and the memory guard finds no command to end",
     "The server is short of memory, and none of AFClaude's own commands is big enough to be ended for it."),
    (r"^a command that may be a session's uses too much memory",
     "A program in a tmux window uses a lot of the server's memory. It may be yours and not a Claude session's, so AFClaude "
     "leaves it running."),
    # the usage reviews (usage_review.py)
    (r"review stopped at the usage limit: retried",
     "A review of how much Claude usage AFClaude may use hit your usage limit; it runs again after the limit resets."),
    (r"review hit the usage limit",
     "A scheduled review of how much Claude usage AFClaude may use ran into your usage limit and could not finish."),
    (r"review not started: automation is paused",
     "A planned review of how much Claude usage AFClaude may use was skipped because AFClaude is paused."),
    (r"\breview\b.*(?:did not finish|died|launch failed|scheduling failed|launch was lost)", REVIEW),
    (r"^the nightly task .* was not done", "A planned nightly task was not finished."),
    # a sprint (keepalive's sprint job; D-403)
    (r"^sprint #\d+ of \S+ failed",
     "The sprint could not go on and was ended. It doesn't start again by itself: you can start a new one once the "
     "cause is fixed."),
    (r"^sprint #\d+ of \S+ ended, but its end message failed",
     "The sprint has ended, but its Claude session could not be told, so it may still be at work."),
    (r"^sprint #\d+: \S+ not .+ yet$",
     "The sprint waits: its Claude session can't take a message now. If a draft or a question is open in its "
     "terminal, close it and the sprint goes on."),
    # run-now requests (run_now.py)
    (r"^run-now request .* failed", "A run you asked to start right away failed."),
    # the database (store.py's error path, the sampler's check, a pause that can't be read)
    (r"DB error \(|^database check failed", DB),
    (r"DB healthy again", "AFClaude's database works again, and work goes on."),
    (r"^no database at|pause setting could not be read",
     "AFClaude can't read its own database, so it holds all work to be safe."),
    (r"tried to write to AFClaude's database after the switch",
     "Something on the server outside AFClaude tried to change its database and was blocked. Tell the task-manager."),
    (r"^restored from a backup",
     "AFClaude's data was restored from a backup, so it waits until someone checks that everything is in order."),
    (r"prompt override\(s\) no longer fit",
     "After an update, some custom instructions for AFClaude's sessions no longer fit; the sessions that use them "
     "can't start until they are fixed."),
    # roles (actions.py)
    (r"^owner role given to",
     "Full owner rights over AFClaude were given to another user or machine. If that wasn't you, tell the "
     "task-manager right away."),
    (r"^the sign-in to the dashboard was changed",
     "A password, passkey, authenticator app or recovery codes for the dashboard changed. If that wasn't you, "
     "reset the sign-in from a terminal on the server."),
    (r"^a passkey sign-in to the dashboard was refused",
     "A passkey was refused at the dashboard sign-in because it may be copied. If that wasn't you, reset the "
     "sign-in from a terminal on the server."),
    (r"^fido metadata refresh failed",
     "The daily check of the security-key list failed. If it keeps failing, security keys alone stop signing "
     "in. Tell the task-manager."),
    (r"^role refusal:", "AFClaude blocked one of its agents from doing something it isn't allowed to do."),
    (r"^a refusal (?:could not be audited|alert could not be sent)|^the read filter failed",
     "AFClaude's permission check for its agents failed, so it holds work to stay on the safe side."),
    # scheduled backups (backup.py, phase 5c B3)
    (r"^the daily database backup failed",
     "The daily database backup failed. Older backups are kept and AFClaude keeps working; a red notice on your "
     "dashboard stays until a backup works."),
    (r"^a database backup step run by hand failed",
     "A database backup step started by hand failed. Older backups are kept and AFClaude keeps working; a red "
     "notice on your dashboard stays until a backup works."),
    (r"^the continuous database backup keeps failing",
     "The continuous database backup failed several checks in a row. Daily backups are fine; a red notice stays "
     "on your dashboard until it works again."),
    (r"^a failed database backup could not be recorded for the dashboard banner",
     "A database backup failed, and AFClaude couldn't even save that for the red notice on your dashboard. "
     "The older backups are kept."),
    # proposals, deploys
    (r"agent proposal\(s\) waiting for review",
     "Suggestions from AFClaude's agents have been waiting a long time for the task-manager's review."),
    (r"^deploy:", "An update of AFClaude on the server did not go through cleanly."),
    (r"^cut-over: the ROLLBACK failed",
     "Moving AFClaude to its new setup failed, and so did going back to the old one. Tell the task-manager right away."),
    (r"^cut-over:", "Moving AFClaude to its new setup on the server failed."),
))

# a runner job (runner.JOBS) by its plain name, for "<job> failed" / "timed out" / "interrupted by a runner restart"
JOBS = {
    "stall_scan": "the check for stuck sessions",
    "sampler": "the regular reading of your Claude usage",
    "dispatcher": "the planner that decides when work starts",
    "quickview": "the update of your dashboard page",
    "docs_import": "the import of the project notes",
    "prune_logs": "the nightly clean-up of old logs",
    "prune_runs": "the nightly clean-up of old run records",
    "status_snapshot": "the regular status snapshot",
    "proposal_alert": "the reminder about agents' suggestions waiting for review",
    "host_check": "the hourly health check of the server",
    "backup": "the daily backup of AFClaude's database",
    "wal_check": "the check that the database's change archive is up to date",
    "mds_refresh": "the daily check of the security-key list",
    "memory_watch": "the watch over the server's memory",
    "usage_review": "the regular review of how much Claude usage AFClaude may use",
    "window_start": "the planned start of a work session",
    "at": "a scheduled one-off job",
    "watch": "the watch over running sessions",
    "prompt_watch": "the look for sessions stuck on a question",
    "refusals_import": "the record of refused permission questions",
    "run_readings": "the usage readings during a run",
    "compaction_check": "the check whether a long session needs tidying up",
    "last_stretch": "the last work session before your usage resets",
    "deferred_start": "a postponed start of a work session",
    "fillup": "an extra work session to use spare usage",
    "sprint": "the non-stop work to use up your weekly usage",
    "pace": "the message to an idle session that its usage needs attention",
    "compaction": "the tidy-up of a long task-manager session",
    "inbox": "the handling of your messages",
    "inbox_verify": "the check that your messages arrived",
    "request": "a run you asked for",
    "phone_push": "the sending of messages to your phone",
}
JOB_SUBJECT = re.compile(r"^(?P<job>\w+) (?P<what>failed|timed out|interrupted by a runner restart)$")
JOB_WHAT = {"failed": "failed", "timed out": "took too long and was stopped",
            "interrupted by a runner restart": "was cut off by a restart of AFClaude's background service"}

STOPPED = re.compile(r"^AFClaude STOPPED(?: \((?P<project>[^)]*)\))?: (?P<subject>.*)$", re.S)
# one entry of a pause reason failstop.fail stored: "<dd.mm. HH:MM> <component>: <subject>", several joined by " | also: "
ENTRY = re.compile(r"(?:^|\| also: )\d\d\.\d\d\. \d\d:\d\d [\w.-]+: (.+?)(?= \| also: \d\d\.\d\d\. |$)", re.S)


# alerts the dashboard shows already: a pause has its banner, the login its card, a stuck session its own notice, a failed
# backup its banner, a host check its tile; the database working again takes its banner away
ON_PAGE = re.compile(r"^Claude login expired|^a session stood still on a question|^host check |^the (?:daily|continuous) database backup|"
                     r"^a database backup step run by hand failed|DB healthy again", re.I)


def shown_on_page(subject: str) -> bool:
    """Whether the dashboard shows this alert's cause without a notice of its own (notify.on_dashboard)."""
    s = " ".join(subject.split())
    return STOPPED.match(s) is not None or ON_PAGE.search(s) is not None


def matched(subject: str) -> Optional[str]:
    """The owner text of a technical subject (a fail-stop's or an alert's), or None without a rule."""
    s = " ".join(subject.split())
    m = JOB_SUBJECT.match(s)
    if m and m["job"] in JOBS:
        job = JOBS[m["job"]]
        return f"{job[0].upper()}{job[1:]} {JOB_WHAT[m['what']]}."
    for rx, text in RULES:
        found = rx.search(s)
        if found:
            return login_text(claude_auth.login_commands()) if text == LOGIN else text.format(**found.groupdict()) if rx.groupindex else text
    return None


def for_subject(subject: str) -> str:
    """The owner text of a subject: its rule's sentence, else GENERIC (never the raw subject)."""
    return matched(subject) or GENERIC


def fit(text: str, limit: int = PUSH_MAX) -> str:
    """`text` cut to `limit` characters: at the last full sentence that fits, else at a word."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = cut.rfind(". ")
    if end > limit // 2:
        return cut[:end + 1]
    return cut[:cut.rfind(" ")].rstrip(",;:") + "…"


def push_line(subject: str) -> str:
    """The phone push of an alert with this subject (notify.notify): a fail-stop's ("AFClaude STOPPED[ (project)]:
    ...") says AFClaude paused (or paused that project), any other alert starts with "AFClaude:"."""
    m = STOPPED.match(subject.strip())
    if m:
        head = f"AFClaude paused work on {m['project']}: " if m["project"] else "AFClaude paused: "
        subject = m["subject"]
    else:
        head = "AFClaude: "
    text = for_subject(subject)
    return login_push(head) if text.startswith((LOGIN, LOGIN_WAS)) else fit(head + text)


def for_pause(reason: Optional[str], by: Optional[str] = None) -> list[str]:
    """The banner's sentences for a stored pause reason (failstop.fail's entries, a pause set by hand, a backup
    restore, a pause that can't be read): one sentence per distinct cause, in order. A hand-set reason (not by a
    runner) is shown as written when it is plain words, else HAND."""
    reason = (reason or "").strip()
    subjects = ENTRY.findall(reason)
    if subjects:
        out: list[str] = []
        for s in subjects:
            t = for_subject(s)
            if t not in out:
                out.append(t)
        return out
    known = matched(reason) if reason else None
    if known:
        return [known]
    if not reason or (by or "").startswith("runner:"):
        return [GENERIC]
    import actions      # late: actions is heavy, and the export and notify import this module
    return [reason if not actions.notice_unreadable("", reason) else HAND]
