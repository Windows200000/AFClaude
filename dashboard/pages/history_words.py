"""History's wording (docs/phase6c_plan.md §4.13, §5 S13): one plain sentence per audit row, with the old and the new
value where the row's action allows one.

Every registered action, and every row written beside them, is either worded (WORDS) or hidden (HIDDEN); a test
fails for one that is neither. VALUES is an allow-list per action: an action without an entry shows its sentence
without values. What is shown is cut from the row itself (never looked up elsewhere, but for the label of a user
the row names), so it tells no more than the row may; addresses, links, tokens, hashes and ids that stand in a
title or a name are cut out (`clean`).
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

Doc = Mapping[str, Any]
Names = Callable[[int], str]          # a user id -> the label the row's reader sees

RETIRED: Final[frozenset[str]] = frozenset({"picture.prune"})       # gone (D-733); old audit rows stay hidden
# machinery, bookkeeping and noise: no change anyone made to a thing they would look for
HIDDEN: Final[frozenset[str]] = frozenset({
    "user.set_preference",                  # a person's own, for nobody else (D-472)
    "auth.challenge_begin", "auth.challenge_claim", "auth.clear_failures", "auth.mds_retry", "auth.mds_store",
    "auth.oidc_begin", "auth.oidc_claim_flow", "auth.oidc_identity", "auth.record_failure", "auth.rehash_password",
    "auth.session_rotate", "auth.use_totp_step", "backup.prune", "backup.record", "cost_model.set",
    "decision.archive", "decision.compact_add", "decision.compact_by", "decision.compact_close",
    "decision.compact_confirm", "decision.compact_decline", "decision.compact_sentences", "decision.covered",
    "decision.import", "decision.judge", "decision.seed", "doc.sync", "docs.mirror", "driven.launched", "driven.link", "driven.set",
    "driven_session.add", "goal.moved", "handoff.consume", "health.tell", "host.renew_claim", "inbox.defer", "inbox.deliver",
    "inbox.hold", "inbox.include", "inbox.redeliver", "inbox.triage", "inbox.triage_hold", "install.claude_config",
    "install.legacy_root", "install.path_map", "install.setup_step", "install.stamp", "install.validation", "job.put",
    "job.started", "log.prune", "machine.seen", "masterkey.check", "passkey.used",
    "prompt.defaults_sync", "prompt_var.migrate", "proposal.alert", "question.import", "refusal.followed",
    "refusal.import", "request.finish", "request.start", "run.close", "run.deliver", "run.open", "runner.prune",
    "runner_state.save", "session.cleared", "setting.import", "start_insert.consume", "start_insert.set",
    "typed.record", "user_model.set",
})

# The settings' names as the Config page has them (web/src/views/generalTexts.ts; a test keeps them the same)
SETTING_NAMES: Final[Mapping[str, str]] = {
    "window_days": "Working hours",
    "window_tz": "Time zone",
    "session_hours": "Length of a session",
    "usage_model": "How your weekly limit is judged",
    "reserve_threshold": "Room kept in your weekly limit",
    "last_mile_hours": "Last hours before the weekly usage reset",
    "last_stretch_target_pct": "Fill your weekly limit up to",
    "stage_share": "Share of work that moves the plan",
    "pacing_idle_min": "Wait after you were active",
    "pacing_session_cap": "No start above this session use",
    "pacing_last_mile_yield": "Wait for you in the last hours too",
    "projection_threshold": "Today's pace: stop at",
    "cutoff_after_window_hours": "Today's pace: reset just after hours",
    "session_stop_pct": "Stop at this session use",
    "fillup_enabled": "One more go before the session end reset",
    "fillup_factor": "Spare time for the one more go",
    "sprint_end_mode": "When a sprint ends",
    "sprint_session_stop_pct": "Sprint: no new work above",
    "sprint_final_hour_pct": "Sprint: fill up at the end to",
    "sprint_keepwarm_min": "Sprint: keep the chat ready after",
    "sprint_resume_wait_min": "Sprint: keep retrying for",
    "run_start_factor": "Start as late as this allows",
    "window_ping": "Open the session on time",
    "compaction_enabled": "Clear long chats",
    "compaction_threshold_tokens": "Clear a chat from",
    "automation_paused": "AFClaude",
    "automation_paused_reason": "Why it is paused",
    "ui_chat_reset_hours": "Message box starts fresh after",
    "stall_take_over_idle": "Take over an idle chat at a limit",
    "stall_verify_minutes": "Expect an answer within",
    "cleanup_finished_grace_minutes": "Close finished work after",
    "cleanup_idle_hours": "Close idle chats after",
    "remote_control_task_manager": "Claude app access: project chats",
    "remote_control_review": "Claude app access: review chats",
    "remote_control_continue": "Claude app access: continued chats",
    "remote_control_test": "Claude app access: test chats",
    "log_retention_days": "Keep log lines for",
    "log_retention_overrides": "Other times for some logs",
    "host_claude_tested_version": "Newest tested Claude Code",
    "host_disk_warn_gb": "Warn when free space is below",
    "host_disk_fail_gb": "Fail when free space is below",
    "proposal_alert_hours": "Tell you about waiting suggestions after",
    "runner_start_catchup": "Make up a missed start within",
    "runner_runs_retention_days": "Keep job records for",
    "restore_starts_paused": "Start paused after a restore",
    "backup_time": "Daily safety copy at",
    "backup_keep": "Daily safety copies kept",
    "backup_weekly_day": "Weekly safety copy on",
    "db_wal_retention_days": "Undo changes up to",
    "db_wal_max_mb": "Change file limit",
    "db_wal_archive_max_mb": "Safety copy size limit",
    "db_wal_min_free_mb": "Disk space to keep free",
    "db_wal_lag_alert_s": "Longest delay of the safety copy",
    "db_wal_alert_after_checks": "Failed checks before you are told",
    "auth_idle_timeout_min": "Sign out after no use for",
    "auth_absolute_lifetime_h": "Longest one sign-in lasts",
    "auth_remember_device_days": "Remember a device for",
    "auth_reauth_window_min": "Ask again for big changes after",
    "auth_max_sessions_per_user": "Browsers signed in at once",
    "auth_mds_max_age_days": "Oldest security key list",
    "auth_login_rate": "Wrong passwords allowed",
    "auth_trusted_proxies": "Trusted front servers",
    "auth_oidc_enabled": "Sign-in through a sign-in service",
    "auth_oidc_issuer": "Sign-in service address",
    "auth_oidc_client_id": "Service's name for AFClaude",
    "auth_oidc_client_secret": "Sign-in service secret",
    "auth_oidc_label": "Button name on sign-in",
    "auth_oidc_scopes": "What is asked of the service",
    "auth_oidc_groups_claim": "Where groups are listed",
    "auth_oidc_group_map": "What each group may do",
    "auth_oidc_backchannel_logout": "Sign out with the service",
    "usage_abnormal_periods": "Unusual weeks",
    "memory_session_mb": "Memory for one chat's commands",
    "memory_total_mb": "Memory for all chats' commands",
    "memory_floor_mb": "Memory always kept free",
    "memory_procs": "Processes per chat",
    "claude_plan": "Your Claude plan",
    "working_root": "Working folder",
    "working_root_origin": "How the folder was chosen",
    "chat_places": "Where chats may run",
    "chat_place_default": "New projects start",
    "claude_config_mode": "Claude folder",
    "claude_transcript_retention_days": "Keep AFClaude's chat records",
    "owner_session_continuation": "Continue your own chats with your folder",
    "project_create_by": "Who may create a project",
}


def clean(text: object, limit: int = 120) -> str:
    """A title or a name as History may show it: one line, cut short, and without anything that looks like a link,
    an address, a token, a hash or an id."""
    found = _PRIVATE.sub("(hidden)", " ".join(str(text).split()))
    return found if len(found) <= limit else found[:limit - 1].rstrip() + "…"


_TLD = "com|net|org|de|my|io|dev|app|eu|uk|ch|at|info|xyz|cloud|online|me|co|nl|fr|local|lan|internal|home|arpa"
_PRIVATE: Final = re.compile(
    r"[a-z][a-z0-9+.-]*://\S+"                                      # links
    r"|[^\s@]+@[^\s@]+\.[a-z]{2,}"                                   # mail addresses
    r"|\b(?:\d{1,3}\.){3}\d{1,3}(?:/\d+)?\b"                        # IPv4
    r"|\b(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{0,4}\b|\b(?:[0-9a-f]{1,4}:)+:[0-9a-f:]*"    # IPv6
    r"|\b(?:[a-z0-9-]+\.)+(?:" + _TLD + r")\b(?:/\S*)?"              # host names
    r"|\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"          # session and other ids
    r"|\b[0-9a-f]{16,}\b"                                            # hashes
    r"|\b(?=[A-Za-z0-9_+/=-]*\d)(?=[A-Za-z0-9_+/=-]*[A-Za-z])[A-Za-z0-9_+/=-]{24,}"    # tokens and keys
    r"|\b(?:sk|ghp|gho|xox[abp])[-_][A-Za-z0-9_-]{8,}",
    re.IGNORECASE)


@dataclass(frozen=True)
class Wording:
    say: str
    before: str | None = None
    after: str | None = None
    secret: bool = False


def _titled(noun: str, verb: str) -> Callable[[Doc, Doc, Names], str]:
    """'The task “x” was finished', the title from the row; without one 'A task was finished'."""
    def say(before: Doc, after: Doc, names: Names) -> str:
        title = after.get("title") or before.get("title")
        if not title:
            return f"{_a(noun)} {noun} was {verb}"
        return f"The {noun} “{clean(title, 80)}” was {verb}"
    return say


def _a(noun: str) -> str:
    return "An" if noun[0] in "aeiou" else "A"


def _person(doc: Doc, names: Names, fallback: Doc | None = None, fallback_word: str = "Someone") -> str:
    uid = doc.get("user_id", (fallback or {}).get("user_id"))
    return clean(names(uid), 60) if isinstance(uid, int) else fallback_word


def _project_say(verb: str) -> Callable[[Doc, Doc, Names], str]:
    def say(before: Doc, after: Doc, names: Names) -> str:
        name = after.get("name") or before.get("name")
        return f"The project “{clean(name, 60)}” was {verb}" if name else f"A project was {verb}"
    return say


def _setting(verb: str) -> Callable[[Doc, Doc, Names], str]:
    def say(before: Doc, after: Doc, names: Names) -> str:
        return f"A setting was {verb}"          # the name is added by word()
    return say


def _paused(before: Doc, after: Doc, names: Names) -> str:
    value = after.get("value", after.get("paused"))
    return "AFClaude was paused" if value else "AFClaude was resumed"


def _project_paused(before: Doc, after: Doc, names: Names) -> str:
    value = after.get("paused", after.get("value"))
    return "Work on a project was paused" if value else "Work on a project was resumed"


def _grant_set(before: Doc, after: Doc, names: Names) -> str:
    who = _person(after, names, before)
    return f"{who} was given access" if not before else f"The access of {_person(after, names, before, 'someone')} was changed"


def _grant_removed(before: Doc, after: Doc, names: Names) -> str:
    return f"The access of {_person(before, names, fallback_word='someone')} was taken away"


def _created_person(before: Doc, after: Doc, names: Names) -> str:
    return f"{_person(after, names)} was added as a person"


WORDS: Final[Mapping[str, str | Callable[[Doc, Doc, Names], str]]] = {
    # tasks and questions
    "task.add": _titled("task", "added"), "task.ask": _titled("question", "asked"),
    "task.edit": _titled("task", "changed"), "task.update": _titled("task", "changed"),
    "task.priority": _titled("task", "given another priority"), "task.move": _titled("task", "moved in its project"),
    "task.block": _titled("task", "held back for a question"), "task.forward": _titled("question", "passed on to you"),
    "task.answer": _titled("question", "answered"), "task.start": _titled("task", "started"),
    "task.finishing": _titled("task", "nearly finished"), "task.finish": _titled("task", "finished"),
    "task.cancel": _titled("task", "cancelled"), "task.reopen": _titled("task", "opened again"),
    "question.answer": _titled("question", "answered"), "question.decide": _titled("question", "decided"),
    "question.close": _titled("question", "closed without an answer"),
    # sent files
    "file.remove": "Removed sent files or pictures", "file.compress": "Compressed sent files or pictures",
    # projects
    "project.add": _project_say("added"), "project.edit": _project_say("changed"),
    "project.move": _project_say("moved in the order"), "project.priority": _project_say("given another priority"),
    "project.delete": _project_say("deleted"), "project.manager_launch": _project_say("set to start another way"),
    # decisions
    "decision.add": _titled("decision", "added"), "decision.edit": _titled("decision", "changed"),
    "decision.delete": _titled("decision", "removed"),
    "decision.undo": "A change to a decision was taken back", "decision.expire": _titled("decision", "ended"),
    "decision.move": _titled("decision", "moved to another project"),
    "decision.confirm": _titled("decision", "confirmed"), "decision.keywords": _titled("decision", "given other search words"),
    "decision.topics": _titled("decision", "given other topics"), "decision.link": _titled("decision", "linked"),
    "decision.ask": "A question about two decisions was asked", "decision.resolve": "Two clashing decisions were settled",
    "decision.activate_own": "Claude's own decisions were switched on",
    "decision.compact_approve": "A tidied decision text was accepted",
    "decision.compact_reject": "A tidied decision text was turned down",
    "decision.compact_undo": "A tidying of decisions was taken back",
    "decision.compact_duplicate": "Two decisions that say the same were joined",
    "decision.compact_duplicates": "Decisions that say the same were joined",
    "decision.compact_contained": "A decision whose words another one already holds was removed",
    "decision.compact_lossless": "A tidied decision text that drops no words was accepted",
    # messages, notices, notes
    "inbox.post": "A message was sent", "file.add": "A file was uploaded",
    "file.prune": "Unsent uploads were removed", "inbox.reply": "A message was answered",
    "inbox.dismiss": "A message was put away", "inbox.fail": "A message could not be handled",
    "inbox.retry": "A message was sent once more",
    "notice.post": _titled("notice", "posted"), "notice.post_once": _titled("notice", "posted"),
    "notice.update": _titled("notice", "updated"), "notice.dismiss": _titled("notice", "dismissed"),
    "colors.share": "The colours for everyone were changed", "notice.put_away": "A notice was put away", "inbox.put_away": "A conversation was put away",
    "postbox.put_away": "An entry in the postbox was put away",
    "doc.append": "Notes of the project were added to", "doc.set": "Notes of the project were changed",
    "handoff.write": "A hand-off note was written",
    "proposal.review": "A helper's proposal was decided",
    "refusal.solve": "A refused call was marked as solved", "refusal.reopen": "A refused call was opened again",
    # settings and running
    "setting.set": _setting("changed"), "setting.reset": _setting("put back to standard"),
    "window.set": "The working hours were changed",
    "goal.set": "A goal for the week was set", "goal.clear": "The goal for the week was removed",
    "automation.set": _paused, "automation.set_project": _project_paused,
    "rule.add": "A rule for stopped chats was added", "rule.remove": "A rule for stopped chats was removed",
    "session.decide": "A stopped chat was decided on", "session.clear": "The decision on a stopped chat was removed",
    "sprint.start": "A sprint was started", "sprint.update": "A sprint was changed", "sprint.end": "A sprint ended",
    "request.add": "A run was asked for", "request.wake": "The task-manager was woken",
    "prompt.set": "A prompt AFClaude uses was changed", "prompt.reset": "A prompt was put back to standard",
    "prompt_var.set": "A prompt value of a project was changed",
    "prompt_var.reset": "A prompt value of a project was put back",
    "writers.set": "Who may write the database was changed", "models.forget": "A model was forgotten",
    "usage.correct": "Usage readings were corrected",
    "host.renew": "An update of the part on the server was asked for",
    "backup.problem_set": "A problem with the backups was noted",
    "backup.problem_clear": "A problem with the backups was cleared",
    "install.setup_setting": "A choice of the set-up was made", "install.working_root": "The working folder was chosen",
    "install.restored": "AFClaude was restored from a backup", "install.moved": "AFClaude was moved to another server",
    "install.unfenced": "The move to another server was undone",
    "masterkey.rotate": "The key that protects saved secrets was replaced",
    # people, access and sign-in
    "user.create_person": _created_person,
    "user.rename": "A person was renamed", "user.revoke": "A person's access was ended",
    "user.set_display_tz": "The time zone a person sees was changed",
    "grant.set": _grant_set, "grant.remove": _grant_removed,
    "grant.sync_groups": "Access from sign-in groups was updated",
    "setup.mint_code": "A code to get in was made", "setup.claim_code": "A code to get in was used",
    "auth.session_login": "Someone signed in", "auth.session_logout": "Someone signed out",
    "auth.session_revoke": "A sign-in was ended", "auth.set_password": "A password was set",
    "auth.set_totp": "An authenticator app was set up", "auth.set_recovery_codes": "Recovery codes were made",
    "auth.use_recovery_code": "A recovery code was used", "auth.remember_device": "A device was remembered",
    "auth.forget_devices": "Remembered devices were forgotten", "auth.clear_factors": "Sign-in methods were removed",
    "auth.reset_user": "A person's sign-in was reset", "auth.oidc_configure": "Single sign-on was set up",
    "auth.sso_only_off": "Password sign-in was switched on again", "auth.oidc_link": "Single sign-on was connected",
    "auth.oidc_unlink": "Single sign-on was disconnected", "auth.oidc_refused": "A single sign-on was refused",
    "auth.oidc_backchannel_logout": "The sign-in provider ended a sign-in",
    "passkey.register": "A passkey was added", "passkey.confirm": "A passkey was confirmed",
    "passkey.rename": "A passkey was renamed", "passkey.remove": "A passkey was removed",
    "passkey.disable": "A passkey was switched off",
    "machine.code": "A code to add a computer was made", "machine.register": "A computer was added",
    "machine.rename": "A computer was renamed", "machine.revoke": "A computer was removed",
    "machine.token_refused": "A computer was turned away",
}

# The change itself is a secret: that it happened is all that is ever told
SECRET: Final[frozenset[str]] = frozenset({
    "auth.set_password", "auth.set_totp", "auth.set_recovery_codes", "masterkey.rotate"})

_STATUS: Final[Mapping[str, str]] = {
    "pending": "Waiting", "in_progress": "In progress", "finishing": "Nearly finished", "done": "Done",
    "cancelled": "Cancelled", "blocked": "Held back", "open": "Open", "approved": "Approved", "rejected": "Turned down",
}
_LEVELS: Final[Mapping[str, str]] = {"viewer": "Viewer", "editor": "Editor", "manager": "Manager"}
_PRIORITY: Final[Mapping[str, str]] = {"high": "High", "medium": "Medium", "low": "Low"}


def _choice(words: Mapping[str, str]) -> Callable[[Any], str | None]:
    return lambda value: words.get(value) if isinstance(value, str) else None


def _name(value: Any) -> str | None:
    return clean(value) if isinstance(value, str) and value.strip() else None


def _number(value: Any) -> str | None:
    return str(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _level(value: Any) -> str | None:
    return "No access" if value is None else _choice(_LEVELS)(value)


def _decided_project(value: Any) -> str | None:
    return "All projects" if value is None else _name(value)


# action -> ((the row's field, its name, how it reads), ...); the fields that differ are shown
_Field = tuple[str, str, Callable[[Any], str | None]]
_TITLE: Final[_Field] = ("title", "Title", _name)
_TASK_STATUS: Final[_Field] = ("status", "State", _choice(_STATUS))
_TASK_PRIORITY: Final[_Field] = ("priority", "Priority", _choice(_PRIORITY))
VALUES: Final[Mapping[str, tuple[_Field, ...]]] = {
    **{a: (_TITLE, _TASK_STATUS, _TASK_PRIORITY) for a in ("task.edit", "task.update")},
    "task.priority": (_TASK_PRIORITY,), "task.move": (("seq", "Position", _number),),
    **{a: (_TASK_STATUS,) for a in ("task.block", "task.answer", "task.start", "task.finishing", "task.finish",
                                    "task.cancel", "task.reopen", "question.answer", "question.close")},
    "project.edit": (("name", "Name", _name),), "project.priority": (_TASK_PRIORITY,),
    "decision.edit": (_TITLE,), "decision.undo": (_TITLE,), "decision.move": (("project", "Project", _decided_project),),
    "user.rename": (("label", "Name", _name),), "passkey.rename": (("label", "Name", _name),),
    "proposal.review": (("status", "State", _choice(_STATUS)),),
    "grant.set": (("level", "Role", _level),),
}


def _setting_value(value: Any) -> str | None:
    """A switch or a number. Any text could be a path, an address or a secret: never shown."""
    if value is None:
        return "Standard"
    if isinstance(value, bool):
        return "On" if value else "Off"
    if value == "auto":
        return "Automatic"
    return _number(value)


def _values(action: str, before: Doc, after: Doc) -> tuple[str, str] | None:
    if action in ("setting.set", "setting.reset"):
        old, new = _setting_value(before.get("value")), _setting_value(after.get("value"))
        return None if old is None or new is None else (old, new)
    changed: list[tuple[str, str, str]] = []
    for field, name, read in VALUES.get(action, ()):
        # a grant that did not exist reads as no access; elsewhere both sides have to name the field
        if field not in after or (field not in before and action != "grant.set"):
            continue
        old, new = read(before.get(field)), read(after[field])
        if old is not None and new is not None and old != new:
            changed.append((name, old, new))
    if not changed:
        return None
    if len(changed) == 1:
        return changed[0][1], changed[0][2]
    return ("; ".join(f"{name}: {old}" for name, old, _ in changed),
            "; ".join(f"{name}: {new}" for name, _, new in changed))


def shown(action: str) -> bool:
    return action not in HIDDEN and action not in RETIRED


def word(action: str, target: str, before: Doc, after: Doc, names: Names) -> Wording:
    """The sentence and values of one row that is `shown`."""
    if "refused" in after:
        return Wording("A change was refused, so nothing changed")
    said = WORDS.get(action)
    if said is None:                    # a row of an action that no longer exists: old logs keep them
        return Wording("A change of a kind AFClaude no longer has")
    say = said if isinstance(said, str) else said(before, after, names)
    if action in ("setting.set", "setting.reset") and target in SETTING_NAMES:
        say = f"The setting “{SETTING_NAMES[target]}” was {say.partition(' was ')[2]}"
    if action in SECRET:
        return Wording(say, secret=True)
    values = _values(action, before, after)
    return Wording(say) if values is None else Wording(say, *values)
