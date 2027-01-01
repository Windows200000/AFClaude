#!/usr/bin/env python3
"""An expired or invalid Claude login, told apart from every other failure of a `claude -p` call (D-320).

Background (02.11.2026 14:15): the usage read failed and AFClaude paused with only "`claude -p /usage`
did not refresh ~/.claude.json". The cause was an expired login: the token-refresh request (a tiny Haiku
`claude -p`) had printed {"is_error": true, "result": "Failed to authenticate: OAuth session expired and
could not be refreshed"} with exit code 1, which the log kept cut to 60 characters. `claude -p /usage`
itself is a local command: it exits 0 with only the cost summary, so it never shows the cause.

This module is the one detector every `claude -p` caller uses (the usage read and its token-refresh
request, the inbox triage, the Haiku usage judgement, the rc-continue sender, the push notification, the
window-start ping), plus the state the dashboard shows:

  detect(returncode, stdout, stderr)   -> the CLI's own message when the call failed to authenticate, else None
  usage_limited(returncode, stdout, stderr)  -> the CLI's message when a usage limit turned the call away (the login works), else None
  record_expired(source, found)        the state "login expired" (data: runner state 'keepalive.usage_refresh',
                                       key "auth"; the quickview's banner reads it)
  record_ok(source)                    a later successful call clears it (also: record_ok is cheap, it writes
                                       only while the state says expired)
  login_commands()                     for each place whose login expired: plain words and the command that signs it
                                       in (D-676); what the owner's texts show (owner_text.login_text)

The state is a handled one (D-685), no failure: failstop.fail(SUBJECT) tells the owner once per expiry (note_told)
instead of pausing, and while it is set nothing that needs Claude is started (WAITS: what every gate answers). The
runner's `run_readings` job looks for the new sign-in (keepalive.login_probe_tick); then everything goes on by itself.
A call turned away by a usage limit was signed in, and so was a session that answered after the expiry. Probes that fail
for something else say so after PROBE_FAILS_MAX; a session still refused after REFUSED_ROUNDS is an ordinary failure.

A place is the Claude folder the failed call ran in: "default" (the host user's, every plain `claude -p` call) or
"own" (AFClaude's own, separate mode: the push notification's session). Each is cleared only by a success there.

A caller that finds an auth failure still fails fast (D-235), with SUBJECT as the failure's subject: the alert then
says plainly what to do. It is never a retry or a fallback.

What counts (the strings the Claude CLI 2.1.x prints, found in its binary): "Failed to authenticate: OAuth
session expired and could not be refreshed" (`-p`), "Not logged in · Please run /login", "API Error: 401
Invalid API key · Please run /login", "Your session has expired. Please run /login to sign in again.",
"Authentication required", and an assistant/result event with error "authentication_failed". Not a login
problem, so not matched: "Failed to refresh OAuth token: another Claude Code process is refreshing it"
(transient), a full disk, a usage limit.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# The fix, as true for this setup: the credentials are the host user's (the container's calls run
# `claude` on the host through the bridge), and /login is an interactive command of a terminal session.
FIX = "run `claude` in a terminal on the host, then type /login and sign in again (not possible over Remote Control)"
SHORT = "Claude login expired"
SUBJECT = f"{SHORT}: {FIX}"   # failstop's subject: stable, and the pause reason says what to do
WAITS = "waiting for your Claude sign-in"     # why a start, a message or a request is held while a login is expired (D-685)
COMPONENT = "keepalive.usage_refresh"   # the runner state the "auth" key lives in (no new component)
KEY = "auth"
REFUSED = "refused"                     # the key next to it: how often each session was refused again (note_refused)
REFUSED_KEPT = 20
FOUND_MAX = 300
DEFAULT, OWN, UNKNOWN = "default", "own", "unknown"   # places (module doc); unknown: a state stored without its place
PROBE_FAILS_MAX = 3            # this many probes in a row that say nothing about the login: the owner hears what fails (note_probed)
REFUSED_ROUNDS = 3             # a session refused in this many expiries, though the sign-in worked in between: a failure (note_refused)
OWN_PUSH_RETRY = timedelta(minutes=15)                # after this a push tries AFClaude's own folder again (see blocks_push)
WORDS_OWN = "AFClaude's own Claude folder, which its work sessions use"
WORDS_DEFAULT = "Your own Claude folder on the server, which AFClaude uses to read your usage and sort your messages"
WORDS_SHARED = "The Claude sign-in on the server"
WORDS_UNKNOWN = "A sign-in on the server that AFClaude can't name"

# Anchored to the CLI's own sentences: a bare "Authentication required" (an MCP server's), "session expired" (a
# Remote Control session's) or "not logged in" (another tool's) is no login problem of the Claude account.
_AUTH = re.compile(
    r"please run /login|not logged in \u00b7|^\s*failed to authenticate: |^\s*authentication required \u00b7 sign in"
    r"|\bauthentication_failed\b|oauth session expired|oauth (?:access )?token (?:has )?(?:expired|revoked)"
    r"|invalid api key|api error: 401", re.I)
_LIMIT = re.compile(r"hit your [\w ]*?\s*limit", re.I)      # keepalive.LIMIT_TEXT_RE's sentence (keepalive imports this module; a test compares them)


def _events(stdout: str) -> list[dict[str, Any]]:
    """The JSON objects `claude -p` printed: one object (--output-format json), a list of events, or
    one event per line (stream-json). Lines that are no JSON object are skipped."""
    text = (stdout or "").strip()
    if not text:
        return []
    try:
        whole = json.loads(text)
        if isinstance(whole, dict):
            return [whole]
        if isinstance(whole, list):
            return [e for e in whole if isinstance(e, dict)]
    except ValueError:
        pass
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


def _message_text(ev: dict[str, Any]) -> str:
    c = (ev.get("message") or {}).get("content") if isinstance(ev.get("message"), dict) else None
    if isinstance(c, list):
        return " ".join(str(b.get("text") or "") for b in c if isinstance(b, dict))
    return c if isinstance(c, str) else ""


def detect(returncode: int, stdout: str = "", stderr: str = "", local: bool = False) -> Optional[str]:
    """The Claude CLI's own words when this `claude -p` call failed to authenticate (an expired or invalid
    login), else None. Looks only where an error is: an error result (is_error), an assistant/result event
    whose error is "authentication_failed"; stderr and stdout are searched only when the call printed no
    JSON result at all (a failed call, exit code != 0). A successful call's model answer is never searched
    (it may mention /login). local=True: the call is a local command with no model reply (`-p /usage`),
    so its whole output counts, whatever the exit code."""
    texts: list[str] = []
    failed = returncode != 0
    events = _events(stdout)
    for ev in events:
        is_auth_event = ev.get("error") == "authentication_failed" or ev.get("api_error_status") == 401
        if ev.get("is_error") or is_auth_event:
            failed = True
            texts.append(str(ev.get("result") or "") + " " + _message_text(ev))
            if is_auth_event:
                texts.append("authentication_failed")   # the event's error code, when its text names nothing
    if local or (failed and not events):
        texts += [stderr or "", stdout or ""]
    for t in texts:
        m = _AUTH.search(t)
        if m:
            return " ".join(t.split())[:FOUND_MAX]
    return None


def succeeded(returncode: int, stdout: str) -> bool:
    """The call printed a JSON result that is no error and exited 0: it really authenticated and ran
    (what clears the "login expired" state). Unparseable output proves nothing."""
    events = _events(stdout)
    return (returncode == 0 and any(e.get("type") == "result" for e in events)
            and not any(e.get("is_error") for e in events))


def usage_limited(returncode: int, stdout: str = "", stderr: str = "") -> Optional[str]:
    """The Claude CLI's own words when this failed `claude -p` call was turned away by a usage limit, else None. The login itself works then:
    the limit is the account's, so the call was signed in. Looks only where `detect` does (never at a model's answer)."""
    events = _events(stdout)
    texts = [(str(ev.get("result") or "") + " " + _message_text(ev), ev.get("error") == "rate_limit") for ev in events
             if ev.get("is_error") or ev.get("error") == "rate_limit"]
    if returncode != 0 and not events:
        texts = [(stderr or "", False), (stdout or "", False)]
    for t, said in texts:
        if said or _LIMIT.search(t):
            return " ".join(t.split())[:FOUND_MAX] or "rate_limit"
    return None


def failure_detail(found: str) -> str:
    """The alert text for an auth failure `found` (detect's result), with the commands for the owner (D-676)."""
    lines = "; ".join(f"{words}: `{cmd}`" for words, cmd in login_commands() if cmd)
    tell = f" Commands for the owner (each in a terminal on the server): {lines}." if lines else ""
    return (f"The Claude CLI answered: {found!r}. The login of the host user's Claude account has expired (or is "
            f"invalid), so no `claude -p` call works until you log in again: {FIX}. AFClaude notices the new sign-in by "
            "itself (its next successful Claude call)."
            f"{tell}")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def state(path: Optional[str] = None) -> dict[str, Any]:
    """The stored auth state ({expired, since, last, source, found, cleared_at}) or {} (none yet). `path`:
    a side file (tests); None = the live DB state. Never raises (runner_state.load)."""
    import runner_state
    got = runner_state.load(COMPONENT, path).get(KEY)
    return dict(got) if isinstance(got, dict) else {}


def places(st: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The places a stored state says are expired. A state stored before places existed: the push notification ran
    in a folder it did not name, every other call in the default one."""
    if not st.get("expired"):
        return {}
    got = st.get("places")
    if isinstance(got, dict) and got:
        return {str(k): dict(v) for k, v in got.items() if isinstance(v, dict)}
    where = UNKNOWN if st.get("source") == "push notification" else DEFAULT
    return {where: {k: st.get(k) for k in ("since", "last", "source", "found")}}


def is_expired(path: Optional[str] = None, place: Optional[str] = None) -> bool:
    """Any place's login, or `place`'s (an unnamed one counts for each)."""
    st = state(path)
    if place is None:
        return bool(st.get("expired"))
    got = places(st)
    return place in got or UNKNOWN in got


def blocks_push(place: str, path: Optional[str] = None, now: Optional[datetime] = None) -> bool:
    """Whether a push from `place` is pointless: its login expired. AFClaude's own folder has no other caller that
    would notice a new sign-in, so a push tries it again after OWN_PUSH_RETRY."""
    st = state(path)
    got = places(st)
    rec = got.get(place) or got.get(UNKNOWN)
    if rec is None:
        return False
    if place != OWN:
        return True
    try:
        last = datetime.fromisoformat(str(rec.get("last")))
        return (now or _now()) - last < OWN_PUSH_RETRY
    except (ValueError, TypeError):
        return False


def cleared_at(path: Optional[str] = None, place: Optional[str] = None) -> Optional[datetime]:
    """When a Claude call last ended an expiry (of `place`; None: of any), or None: none did. An older login error, or a
    hold from before it, is over."""
    got = state(path).get("cleared")
    times = [str(v) for k, v in got.items() if place in (None, k)] if isinstance(got, dict) else []
    try:
        return max((datetime.fromisoformat(t) for t in times), default=None)
    except ValueError:
        return None


def untold(path: Optional[str] = None) -> list[str]:
    """The expired places the owner has not been told of in this expiry."""
    return [k for k, v in places(state(path)).items() if not v.get("told")]


def _note(which: list[str], path: Optional[str], now: Optional[datetime], key: str) -> bool:
    import runner_state
    doc = runner_state.load(COMPONENT, path)
    old = doc.get(KEY)
    old = old if isinstance(old, dict) else {}
    got = places(old)
    for k in which:
        if k in got:
            got[k][key] = (now or _now()).isoformat()
    if got:
        doc[KEY] = _doc_state(got, old)
    return bool(runner_state.save(COMPONENT, doc, path))


def note_told(which: list[str], path: Optional[str] = None, now: Optional[datetime] = None) -> bool:
    """The owner was told of these places' expiry: once per expiry (D-685). -> stored."""
    return _note(which, path, now, "told")


def probe_due(place: str, every: timedelta, path: Optional[str] = None, now: Optional[datetime] = None) -> bool:
    """`place`'s login is expired, and its last failed call or probe is at least `every` ago."""
    rec = places(state(path)).get(place)
    if rec is None:
        return False
    try:
        last = max(datetime.fromisoformat(str(rec[k])) for k in ("last", "probed") if rec.get(k))
    except (ValueError, TypeError):
        return True
    return (now or _now()) - last >= every


def note_probed(place: str, path: Optional[str] = None, now: Optional[datetime] = None) -> int:
    """A probe of `place` failed for something else than the login: it proves nothing. -> how many in a row by now (a
    refusal for the login begins anew: record_expired), 0: `place` is not expired."""
    import runner_state
    doc = runner_state.load(COMPONENT, path)
    old = doc.get(KEY)
    old = old if isinstance(old, dict) else {}
    got = places(old)
    rec = got.get(place) or got.get(UNKNOWN)
    if rec is None:
        return 0
    rec.update(probed=(now or _now()).isoformat(), fails=int(rec.get("fails") or 0) + 1)
    doc[KEY] = _doc_state(got, old)
    runner_state.save(COMPONENT, doc, path)
    return int(rec["fails"])


def note_refused(who: str, at: datetime, answered: Callable[[datetime], bool], path: Optional[str] = None,
                 place: str = DEFAULT) -> tuple[int, bool]:
    """The session `who` was refused for its login at `at`. -> (in how many expiries in a row by now, whether this refusal
    is a new one). The next one counts when `place` was found signed in since the last one and the session gave no
    answer in between (`answered(since)`): it goes on with an old sign-in that no new one replaces."""
    import runner_state
    doc = runner_state.load(COMPONENT, path)
    got = doc.get(REFUSED)
    got = dict(got) if isinstance(got, dict) else {}
    was, n = got.get(who), 1
    if isinstance(was, dict):
        last = datetime.fromisoformat(str(was["at"]))
        if at <= last:
            return int(was["n"]), False
        if not answered(last):
            ended = cleared_at(path, place)
            n = int(was["n"]) + (1 if ended is not None and last < ended else 0)
    got[who] = {"at": at.isoformat(), "n": n}
    doc[REFUSED] = {k: got[k] for k in sorted(got, key=lambda k: str(got[k]["at"]))[-REFUSED_KEPT:]}
    runner_state.save(COMPONENT, doc, path)
    return n, True


def sessions_place() -> str:
    """The place AFClaude's own work sessions sign in with: its own folder in separate mode, else the default one."""
    return OWN if _install()[0] else DEFAULT


def _doc_state(got: dict[str, dict[str, Any]], old: dict[str, Any]) -> dict[str, Any]:
    """The stored state of these expired places: the latest failure's source and message, the oldest `since`; the
    times an expiry ended are kept from `old`."""
    newest = max(got.values(), key=lambda r: str(r.get("last")))
    return {"expired": True, "since": min(str(r.get("since")) for r in got.values()), "last": newest.get("last"),
            "source": newest.get("source"), "found": newest.get("found"), "places": got,
            "cleared": dict(old.get("cleared") or {})}


def record_expired(source: str, found: str, path: Optional[str] = None, now: Optional[datetime] = None,
                   place: str = DEFAULT, again: bool = False) -> dict[str, Any]:
    """Store "login expired" for `place` (its `since` is kept while it stays expired). -> the state. A state that
    can't be stored is logged by runner_state (the failure itself is reported by the caller's fail-stop).
    again: a session refused once more right after a sign-in that worked (note_refused): the owner was told of it
    already and is not told again, unless another call is refused too (then it is a new expiry)."""
    import runner_state
    now = now or _now()
    doc = runner_state.load(COMPONENT, path)
    old = doc.get(KEY)
    old = old if isinstance(old, dict) else {}
    got = places(old)
    was = got.get(place) or {}
    got.pop(UNKNOWN, None)
    told = was.get("told") if again or not was.get("again") else None
    got[place] = {"since": was.get("since") or now.isoformat(), "last": now.isoformat(), "source": source,
                  "found": found[:FOUND_MAX], **({"told": told} if told else {})}
    if again and (not was or was.get("again")):
        got[place].update(again=True, told=told or now.isoformat())
    doc[KEY] = st = _doc_state(got, old)
    runner_state.save(COMPONENT, doc, path)
    return st


def record_ok(source: str, path: Optional[str] = None, now: Optional[datetime] = None, place: str = DEFAULT) -> bool:
    """A Claude call authenticated in `place`: that place is no longer expired. -> True when the state was cleared
    (no other place is expired)."""
    import runner_state
    if not is_expired(path, place):
        return False
    now = now or _now()
    doc = runner_state.load(COMPONENT, path)
    old = doc.get(KEY)
    old = old if isinstance(old, dict) else {}
    got = places(old)
    got.pop(place, None)
    got.pop(UNKNOWN, None)
    old = {"cleared": {**(old.get("cleared") or {}), place: now.isoformat()}}
    doc[KEY] = _doc_state(got, old) if got else {"expired": False, "cleared_at": now.isoformat(), "source": source, **old}
    runner_state.save(COMPONENT, doc, path)
    return not got


def _install() -> tuple[Optional[str], bool]:
    """(AFClaude's own Claude folder or None, whether the settings could be read)."""
    try:
        import actions
        import store
        import workroot
        conn = store.connect()
        try:
            root = actions.get_setting(conn, "working_root")
            mode = actions.get_setting(conn, "claude_config_mode")
        finally:
            conn.close()
        return (workroot.afclaude_config_dir(root) if root and mode == workroot.MODE_SEPARATE else None), True
    except Exception as e:  # noqa: BLE001 - said here and in the owner's text (no command), never a guessed one
        sys.stderr.write(f"claude_auth: the Claude folders' settings can't be read ({type(e).__name__}: {e})\n")
        return None, False


def _host_check_says() -> bool:
    """The latest host check found the sessions' Claude folder not logged in (hostcheck logged_in)."""
    try:
        import store
        conn = store.connect()
        try:
            rows = store.host_check_rows(conn)
        finally:
            conn.close()
        return any(r["name"] == "logged_in" and r["status"] == "fail" and "not logged in" in str(r["detail"]).lower()
                   for r in rows)
    except Exception as e:  # noqa: BLE001 - the state's places still stand
        sys.stderr.write(f"claude_auth: the host checks can't be read ({type(e).__name__}: {e})\n")
        return False


def login_commands(path: Optional[str] = None) -> list[tuple[str, str]]:
    """(the place in plain words, the command that signs it in) for every place whose login expired (D-676), from the
    failed calls' places and the latest host check. An empty command: AFClaude can't tell which folder it is. A list
    of places, so further ones (isolated containers) can be added."""
    where = set(places(state(path)))
    checked = _host_check_says()
    if not where and not checked:
        return []
    own_dir, known = _install()
    if checked:
        where.add(OWN if own_dir else DEFAULT if known else UNKNOWN)
    out: list[tuple[str, str]] = []
    if DEFAULT in where:
        out.append((WORDS_DEFAULT if own_dir else WORDS_SHARED, "claude auth login"))
    if OWN in where:
        cmd = ""
        if own_dir:
            import claudehome
            cmd = claudehome.login_line(own_dir)
        out.append((WORDS_OWN, cmd))
    if UNKNOWN in where:
        out.append((WORDS_UNKNOWN, ""))
    return out
