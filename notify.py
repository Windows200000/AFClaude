#!/usr/bin/env python3
"""Failure alerts for AFClaude.

notify(subject, body) records the alert in the project's docs in the DB (D-161, design §7.7): an entry in
`alerts` and one line in `progress` (doc.append through actions.py, actor runner:notify;
project_docs.append_note), puts its plain words on the dashboard where nothing there shows them yet
(on_dashboard, D-306), and sends a phone push (phone_push.py: queued for the runner's `phone_push` job, or sent
right here when the runner can't take it). ALERTS.md is no longer written (D-181: alerts are read with
`tasks.py doc show alerts`, MCP afclaude_doc, the quickview); PROGRESS.md gets the line at the next export. When
the DB itself is broken the alert goes to data/ALERTS.fallback.md (§7.8, D-171). The push's outcome (sent, or
failed and why) stands next to the alert, a queued one's in an entry of its own; a push that did not go out never
counts as sent.

The push carries the owner text (owner_text.push_line: plain words found from the subject, D-345/D-347),
never the technical subject or body; the alerts doc keeps both for the task-manager, with the line the
owner was sent.

CLI: notify.py "subject" "body"
"""
import hashlib
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import datadir  # noqa: E402  (AFCLAUDE_DATA, no default: phase 5e G1, the data folder is not next to the code)
import owner_text  # noqa: E402  (D-345/D-347: the push says plain words, not the technical subject)
import phone_push  # noqa: E402  (the push itself, its outcome and its retries)
import project_docs  # noqa: E402  (the alert into the DB: doc.append)
ACTOR = "runner:notify"
BERLIN = ZoneInfo("Europe/Berlin")
NOTICE_TITLE = "AFClaude noticed something you should know"
DIRECT = "push sent directly, the outcome follows in this doc"


def push(text, tmux=None):
    """One push, waited for (about a minute and a half) -> phone_push.SENT or "push failed: <reason>" (phone_push.delivered)."""
    return phone_push.send(text, tmux)


def on_dashboard(subject):
    """The alert's plain words as a dashboard notice (D-306), unless the page shows its cause anyway -> what happened."""
    if owner_text.shown_on_page(subject):
        return "on the dashboard by its own banner or notice"
    text = owner_text.for_subject(subject)
    source = f"alert:{hashlib.sha256(text.encode()).hexdigest()[:12]}:{datetime.now(BERLIN):%Y-%m-%d}"     # one a day per text
    return phone_push.post_notice(NOTICE_TITLE, text, source)


def notify(subject: str, body: str = "", do_push: bool = True) -> str:
    now = datetime.now(BERLIN).strftime("%Y-%m-%d %H:%M")
    os.makedirs(datadir.import_dir(), exist_ok=True)
    told = owner_text.push_line(subject)
    result, shown = "push skipped", ""
    if do_push:
        shown = f"; dashboard: {on_dashboard(subject)}"
        result = "push skipped: it is about the push itself" if phone_push.own_trouble(subject) \
            else phone_push.enqueue(told, subject) or DIRECT
    project_docs.append_note("alerts", f"- **{now}** {subject}\n  {body.strip()[:1500]}\n"
                             f"  _(for the owner: {told}; push: {result.removeprefix('push ')}{shown})_\n", ACTOR)
    project_docs.append_note("progress", f"- {now[11:]} [ALERT] {subject} (details in the alerts doc)\n", ACTOR)
    if result == DIRECT:           # after the entry: it takes a minute and a half, and the caller may be ended meanwhile
        result = push(told)
        project_docs.append_note("alerts", f"  _(the push for \"{subject}\", {now}: {result})_\n", ACTOR)
    return result


if __name__ == "__main__":
    print(notify(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else ""))
