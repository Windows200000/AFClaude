#!/usr/bin/env python3
"""
project_docs.py: a project's docs in the DB (dashboard phase 2d part 2, D-161, D-152, D-181;
docs/dashboard_design/07_data_model.md §7.2, §7.7). The tables are in store.py (DOCS_SCHEMA: docs, the
append-only doc_entries), the write path in actions.py (doc.append, doc.set, doc.sync); this
module maps the files onto them, imports them and writes the public build log back out:

  file (in the project's directory)    doc (per project)      kind
  PROGRESS.md                          progress               log   (entries appended)
  GOALS.md                             goals                  body  (versioned: newest = current)
  EXCEPTIONS.md                        exceptions             log
  ALERTS.md                            alerts                 log
  data/reviews/<name>.md               review:<name>          body
  (BACKLOG.md stays a file until gate 8d, D-065/D-173; OPEN_QUESTIONS.md and DECISIONS.md moved into the DB
  in phase 4b, D-151/D-158, and are neither read nor written since, Q5.)

The DB is the source (the §7.7 switch, built): the writers go through actions.py, audited:
  - the task-manager and the review sessions: `python3 tasks.py doc append progress "…"`,
    `tasks.py doc set goals -`, `tasks.py doc set review:<date> -` (MCP afclaude_doc);
  - the runners' notes: notify.py's alerts (alerts + a progress line) and keepalive.py's progress
    notes call append_note() below (doc.append, actor runner:*); they no longer write the files.
Hand edits of PROGRESS.md / GOALS.md / EXCEPTIONS.md stay possible (the owner and the task-manager
edit them directly): the importer takes them in, on a schedule (the runner's docs_import job, every 10 min,
`import --cron`) and as the first step of every export:
    python3 project_docs.py import [--cron]     (= python3 store.py import-docs; idempotent, files untouched)
It reads every file and runs doc.sync for it (actor runner:import): an unchanged file is a no-op
(or "DB ahead" when the DB moved on), an appended one adds its new entries, an in-place edit is
one 'replace' entry keeping the unchanged entries; when the file and the DB both changed since
the last sync (a hand edit while a runner appended a note), the two are merged against the
file's text at the last sync (actions.merge3; "merged", the DB is then ahead of the file), and
only edits of the same lines are a conflict (nothing imported; `--cron` alerts once per episode;
`--force`: the file wins, the dropped entries stay in the history). Afterwards the DB's text of
each doc that is in sync is checked against the file, byte for byte.

The export (D-181, §7.7) is the ONLY file output: the AFClaude repo's public build log, PROGRESS.md,
GOALS.md and EXCEPTIONS.md, regenerated from the DB into the repo (byte-identical to the format the
files have, so the git diff is just what changed). The task-manager runs it before each commit
that includes them:
    python3 project_docs.py export [--check]        (or: python3 tasks.py doc export)
It first imports the files (a hand edit since the last sync is merged in, never overwritten; a
conflict stops that file), then writes each doc whose DB text differs from its file, after the
public-repo check (tools/check_public.py's line checks) found nothing in it; --check only reports.
ALERTS.md and the reviews are never written (no local exports, D-181): the alerts are read with
`tasks.py doc show alerts` / MCP afclaude_doc / the quickview; a legacy ALERTS.md or
data/reviews/*.md is still imported (unchanged files are no-ops). data/ALERTS.fallback.md stays a
file: the DB-broken path (§7.8, D-171).

The scheduled import also mirrors every project's Markdown files into the DB (phase 6c S7b, D-084: they open
on the project's page), one way only: table project_files, never a file written, never a doc touched
(mirror_all). Which files: what the temp dashboard's list takes, inside the project's own folder.

    python3 project_docs.py status          docs, entries, sync marks
(tasks.py doc list|show|append|set|import|export is the same for the task-manager, MCP afclaude_doc.)
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import importlib
import json
import os
import sqlite3
import stat
import sys
import tempfile
from typing import Any, Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import host  # noqa: E402  (repo_dir: the host path of this checkout)
import store  # noqa: E402  (reads)
import txsource  # noqa: E402  (the reader switch, K4: the doc files through the host kit)
import actions  # noqa: E402  (every write)

FILES = (("progress", "PROGRESS.md"), ("goals", "GOALS.md"), ("exceptions", "EXCEPTIONS.md"),
         ("alerts", "ALERTS.md"))
BUILD_LOG = ("progress", "goals", "exceptions")      # the public build log: the only docs written out (D-181)
# The gitignored files AFClaude itself reads in a project's directory that are in no doc and in no repo (phase 5e G2,
# D-161/D-173: BACKLOG.md stays a file until gate 8d). THE list: the export carries exactly these per project
# (export.project_local_prefixes), the host kit's root scope allows exactly these names (docker/host-kit/host_exec.py
# PROJECT_LOCAL_*, pinned equal by test_export); a new one is added here and nowhere else.
PROJECT_LOCAL_FILES = ("BACKLOG.md",)
PROJECT_LOCAL_DIRS = ("backlog",)
# Names Claude Code reads as instructions wherever they lie, casefolded: never one of a project's local files, never restored (the
# container could otherwise instruct the host's sessions); pinned equal to the kit's by test_export.
INSTRUCTION_FILES = ("claude.md", "claude.local.md", "agents.md")
IMPORT_ACTOR = "runner:import"
CONFLICT_MARK = "docs_conflict_alerted:"      # meta key prefix (+ project/name): the --cron alert's episode
NOTE_PAYLOAD_MAX = 64 * 1024                 # characters of a note kept in the fallback file


# ---- the mirror's limits and the folders it never enters
MIRROR_ACTION = "docs.mirror"
FILE_MAX = 512 * 1024                        # bytes of one file; a larger one is listed without its text
FILES_MAX = 400                              # files with text per project
LEFT_OUT_MAX = 100                           # files beyond the cap that are still listed by name
WALK_MAX = 100_000                           # entries looked at in one folder; more: the folder counts as unread
SKIP_DIRS = frozenset({"node_modules", "__pycache__", "venv", "worktrees", "build", "dist", "target"})
SKIP_TOP = frozenset({"data", "run", "probe", "prompts"})     # as the temp dashboard (export_quickview.EXCLUDE_DIRS)
RETIRED = frozenset({"OPEN_QUESTIONS.md", "DECISIONS.md"})    # in the DB since phase 4b
MIRROR_MARK = "docs_mirror_alerted:"         # meta key prefix (+ project id): what was already alerted
REPO_MOUNT = "/host/repo"                    # the repo as the runner's container has it (compose.host-mounts.yml)


def reviews_dir_default(db_path: Optional[str] = None) -> str:
    """data/reviews next to the database."""
    return os.path.join(os.path.dirname(os.path.abspath(db_path or store.DB_PATH)), "reviews")


def read_text(path: str) -> Optional[str]:
    """The file's exact text (UTF-8, no newline translation); None if it doesn't exist."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except FileNotFoundError:
        return None
    return data.decode("utf-8")


def host_doc_texts(directory: str) -> Optional[dict[str, Optional[str]]]:
    """AFCLAUDE_READERS=bridge (txsource.py, plan §3.4): the build-log files (PROGRESS.md, GOALS.md, EXCEPTIONS.md) of
    the project directory `directory` on the host, read with one `doc-files read` ({file name: text, None when
    the host has no such file}); a bridge failure raises (D-235). None in mount mode: the files are read
    from the path. ALERTS.md, the legacy file the kit cannot read, counts as missing in bridge mode."""
    if not txsource.bridge_on():
        return None
    return txsource.read_docs(directory, tuple(fname for name, fname in FILES if name in BUILD_LOG))


def file_text(name: str, path: str, host_texts: Optional[dict[str, Optional[str]]]) -> Optional[str]:
    """The text of doc `name`'s file: from the bridge's answer `host_texts` for a repo file (host_doc_texts),
    else read_text(path) (the reviews are in the data dir, readable in both modes)."""
    fname = dict(FILES).get(name)
    if host_texts is not None and fname is not None:
        return host_texts.get(fname)
    return read_text(path)


def doc_files(repo: str, reviews_dir: Optional[str]) -> list[tuple[str, str]]:
    """(doc name, file path) for every file the importer reads (missing ones included)."""
    out = [(name, os.path.join(repo, fname)) for name, fname in FILES]
    if reviews_dir:
        for path in sorted(glob.glob(os.path.join(reviews_dir, "*.md"))):
            out.append(("review:" + os.path.basename(path)[:-3], path))
    return out


def resolve_project(conn: sqlite3.Connection, project: Optional[str], repo: str,
                    lookup: Optional[str] = None) -> store.Row:
    """The named project, else the project of `repo` (its path or the closest parent's). `lookup`: the
    host path to look the project up by, when the files are read from another place (this checkout's
    docs are read at the code directory, but its project's path is the host repo)."""
    repo = lookup or repo
    p = store.get_project(conn, project if project else os.path.abspath(repo))
    if p is None:
        raise store.NotFound(f"no project {project!r}" if project else
                             f"no project has the directory {os.path.abspath(repo)} (or a parent of it); "
                             "pass --project")
    return p


def _sync(conn: sqlite3.Connection, project: str, name: str, text: str, actor: str, via: str,
          force: bool) -> dict[str, Any]:
    try:
        r: dict[str, Any] = actions.perform(conn, "doc.sync", {"project": project, "name": name, "text": text,
                                                               "force": force}, actor=actor, via=via)
        return r
    except actions.Conflict as e:
        return {"project": project, "name": name, "outcome": "conflict", "error": str(e)}


def _current(conn: sqlite3.Connection, project_id: int, name: str) -> Optional[str]:
    d = store.get_doc(conn, project_id, name)
    return store.doc_render(conn, d["id"]) if d is not None else None


def import_all(db_path: Optional[str] = None, repo: Optional[str] = None, reviews_dir: Optional[str] = None,
               project: Optional[str] = None, actor: str = IMPORT_ACTOR, via: str = "runner",
               force: bool = False) -> dict[str, Any]:
    """Import (sync) every doc file of the project; idempotent, never changes a file. After each
    import the DB's text is compared with the file (verified). -> a report per doc + totals."""
    lookup = repo or host.repo_dir()
    repo = repo or HERE
    rdir = reviews_dir if reviews_dir is not None else reviews_dir_default(db_path)
    conn = store.connect(db_path)
    try:
        p = resolve_project(conn, project, repo, lookup)
        host_texts = host_doc_texts(lookup)
        docs: dict[str, Any] = {}
        totals = {"files": 0, "imported": 0, "merged": 0, "in_sync": 0, "db_ahead": 0, "conflict": 0,
                  "missing": 0, "entries_added": 0, "unverified": 0}
        for name, path in doc_files(repo, rdir):
            try:
                store.doc_kind(name)
            except ValueError as e:
                docs[name] = {"file": path, "outcome": "skipped", "error": str(e)}
                continue
            text = file_text(name, path, host_texts)
            if text is None:
                docs[name] = {"file": path, "outcome": "missing"}
                totals["missing"] += 1
                continue
            totals["files"] += 1
            r = _sync(conn, p["name"], name, text, actor, via, force)
            outcome = str(r["outcome"])
            totals[outcome] += 1
            totals["entries_added"] += int(r.get("appended") or 0)
            rep: dict[str, Any] = {"file": path, "outcome": outcome, "chars": len(text)}
            for k in ("appended", "kept", "replaced", "error"):
                if r.get(k) not in (None, 0, False):
                    rep[k] = r[k]
            if outcome in ("imported", "in_sync"):
                rep["verified"] = _current(conn, p["id"], name) == text
                if not rep["verified"]:
                    totals["unverified"] += 1
            docs[name] = rep
        return {"project": p["name"], "repo": os.path.abspath(repo), "docs": docs, "totals": totals,
                "counts": {k.split("/", 1)[1]: v for k, v in store.doc_counts(conn).items()
                           if k.split("/", 1)[0] == p["name"]}}
    finally:
        conn.close()


def append_note(name: str, text: str, actor: str, repo: Optional[str] = None,
                db_path: Optional[str] = None) -> bool:
    """A runner's note (notify.py's alerts and their progress line, keepalive.py's progress notes):
    one doc.append entry (audited, via runner) in the log doc `name` of the project whose
    directory is `repo` (default: this repo), exactly as given. No file is written (§7.7: the
    export writes the build log; ALERTS.md is never written). Never raises: a database failure
    takes the §7.8 path (actions.perform / store.report_db_error: recorded in
    data/ALERTS.fallback.md for a replay, escalated when it fails again), a project the DB
    doesn't know is recorded there too. -> stored."""
    where = os.path.abspath(repo or host.repo_dir())
    try:
        conn = store.connect(db_path)
        try:
            p = resolve_project(conn, None, where)
            actions.perform(conn, "doc.append", {"project": p["name"], "name": name, "text": text},
                            actor=actor, via="runner")
        finally:
            conn.close()
        return True
    except (store.NotFound, ValueError) as e:
        store.fallback_note(f"note not stored in the DB ({actor}, {name}): {e}",
                            {"event": "note", "actor": actor, "doc": name, "repo": where, "error": str(e)[:500],
                             "text": text[:NOTE_PAYLOAD_MAX]}, db_path)
    except store.WriterRefused as e:     # the host may not write a container-only database (K5 part 2b): keep the note
        kept = store.fallback_note(f"note not stored in the DB ({actor}, {name}): {e}",
                                   {"event": "note", "actor": actor, "doc": name, "repo": where,
                                    "error": str(e)[:500], "text": text[:NOTE_PAYLOAD_MAX]}, db_path)
        store.alert_refused_write(actor, "doc.append", kept, db_path)     # the owner sees it (D-235)
    except Exception as e:   # noqa: BLE001 - a note never takes a runner down
        err = store.as_db_error(e)
        if err.escalation is None:          # not reported yet (perform reports its own failures)
            store.report_db_error(err, actor=actor, action="doc.append",
                                  params={"repo": where, "name": name, "text": text},
                                  payload_max=NOTE_PAYLOAD_MAX, db_path=db_path, runner=True)
    try:
        sys.stderr.write(f"project_docs: the {name} note was not stored in the DB ({actor}): {text[:300]}\n")
    except Exception:   # noqa: BLE001
        pass
    return False


def doc_text(name: str, repo: Optional[str] = None, db_path: Optional[str] = None) -> Optional[str]:
    """The current text of the doc `name` of the project of `repo` (default: this repo) in the DB;
    None if there is no such project or doc. Database errors raise (the caller decides)."""
    conn = store.connect(db_path)
    try:
        p = store.get_project(conn, os.path.abspath(repo or host.repo_dir()))
        return _current(conn, p["id"], name) if p is not None else None
    finally:
        conn.close()


# ---- the mirror of a project's Markdown files (one way: folder -> project_files) ----------------

def project_folder(path: str) -> Optional[str]:
    """Where this process reads the project folder `path` (a host path), or None when it can't. In the
    container only this checkout is there, mounted read-only (the image's own copy is not the folder)."""
    if not host.in_container():
        return path
    root = host.repo_dir()
    path = os.path.normpath(path)
    if path != root and not path.startswith(root + os.sep):
        return None
    return os.environ.get("AFCLAUDE_REPO_MOUNT", REPO_MOUNT) + path[len(root):]


def _wanted(rel: str) -> bool:
    """Whether the file at `rel` (relative to the folder) is one of the documents."""
    parts = rel.split("/")
    if any(p.startswith(".") or p in SKIP_DIRS for p in parts):
        return False
    if len(parts) > 1 and parts[0] in SKIP_TOP:
        return False
    return parts[-1].endswith(".md") and rel not in RETIRED


def scan_folder(root: str, apart: frozenset[str]) -> tuple[Optional[dict[str, tuple[str, os.stat_result]]], list[str]]:
    """(the folder's documents as {relative path: (real file, its stat)}, the subfolders that could not be
    read, as "dir/" prefixes). None instead of the documents: the folder itself can't be read. `apart`: real
    paths of folders that are not this project's (other projects, the data dir). A link is followed only to a
    file that is itself one of this folder's documents; a nested checkout or worktree is not entered."""
    real_root = os.path.realpath(root)
    if real_root in ("/", os.path.realpath(os.path.expanduser("~"))):
        return None, []
    try:
        os.listdir(real_root)
    except OSError:
        return None, []
    found: dict[str, tuple[str, os.stat_result]] = {}
    failed: list[str] = []
    looked = 0

    def unreadable(e: OSError) -> None:
        failed.append(os.path.relpath(str(e.filename), real_root).replace(os.sep, "/") + "/")

    for here, dirs, files in os.walk(real_root, onerror=unreadable):
        looked += len(dirs) + len(files)
        if looked > WALK_MAX:
            return None, []
        rel_here = os.path.relpath(here, real_root)
        prefix = "" if rel_here == "." else rel_here.replace(os.sep, "/") + "/"
        keep = []
        for d in dirs:
            full = os.path.join(here, d)
            if (d.startswith(".") or d in SKIP_DIRS or (not prefix and d in SKIP_TOP) or full in apart
                    or os.path.lexists(os.path.join(full, ".git"))
                    or os.path.lexists(os.path.join(full, "pyvenv.cfg"))):
                continue
            keep.append(d)
        dirs[:] = keep
        for f in files:
            rel = prefix + f
            if not _wanted(rel):
                continue
            real = os.path.realpath(os.path.join(here, f))
            if not real.startswith(real_root + os.sep):
                continue
            if not _wanted(os.path.relpath(real, real_root).replace(os.sep, "/")):
                continue
            if any(real.startswith(a + os.sep) for a in apart if a.startswith(real_root + os.sep)):
                continue
            try:
                st = os.stat(real)
            except FileNotFoundError:
                continue
            except OSError:
                failed.append(rel)
                continue
            if stat.S_ISREG(st.st_mode):
                found[rel] = (real, st)
    return found, failed


def _read_file(real: str, root: str) -> bytes:
    """The file's first FILE_MAX + 1 bytes; OSError if it is no longer a file inside `root` (swapped for a
    link or a pipe since the scan)."""
    fd = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError("not a regular file")
        if not os.readlink(f"/proc/self/fd/{fh.fileno()}").startswith(os.path.realpath(root) + os.sep):
            raise OSError("leads out of the folder")
        return fh.read(FILE_MAX + 1)


def _file_row(rel: str, real: str, st: os.stat_result, old: Optional[store.Row], root: str) -> dict[str, Any]:
    """The row a file should have now. body None on a stored file: its text is the one stored already."""
    row: dict[str, Any] = {"path": rel, "left_out": None, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                           "sha256": None, "body": None}
    if st.st_size > FILE_MAX:
        return dict(row, left_out="large")
    try:
        data = _read_file(real, root)
    except OSError:
        return dict(row, left_out="unreadable")
    if len(data) > FILE_MAX:
        return dict(row, left_out="large")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return dict(row, left_out="text")
    if "\0" in text:
        return dict(row, left_out="text")
    sha = hashlib.sha256(data).hexdigest()
    if old is not None and old["left_out"] is None and old["sha256"] == sha:
        return dict(row, sha256=sha)
    return dict(row, sha256=sha, body=text)


def plan_mirror(root: Optional[str], apart: frozenset[str], old: dict[str, store.Row], doc_paths: frozenset[str]
                ) -> tuple[list[dict[str, Any]], list[str], str, int, list[str]]:
    """What a project's mirror needs to read like its folder: (rows to write, paths to drop, what could not be
    read: "", "folder" or "part", files beyond the cap not even listed, the problems to tell the owner).
    A file with the size and time it had is not opened. `doc_paths`: files that are a doc of the project
    already (PROGRESS.md and so on), which the doc stands for."""
    found: Optional[dict[str, tuple[str, os.stat_result]]] = None
    failed: list[str] = []
    if root is not None:
        found, failed = scan_folder(root, apart)
    # an empty folder where there were files: a disk that is not mounted reads like this
    if found is None or (not found and old and root is not None and not os.listdir(root)):
        return [], [], "folder", 0, ["folder"]
    assert root is not None
    changed: list[dict[str, Any]] = []
    problems: list[str] = ["part"] if failed else []
    keeping: set[str] = set()
    stored = left = more = 0
    order = sorted((r for r in found if r not in doc_paths), key=lambda r: (r.count("/"), r.casefold(), r))
    unseen = [r for r, row in old.items() if r not in found and row["left_out"] is None
              and any(r == f or r.startswith(f) for f in failed)]
    stored += len(unseen)                       # kept as they were, so they count
    keeping.update(r for r in old if any(r == f or r.startswith(f) for f in failed))
    for rel in order:
        try:
            rel.encode("utf-8")
        except UnicodeEncodeError:
            problems.append("name")             # a name that is not text can't be stored or shown
            continue
        real, st = found[rel]
        had = old.get(rel)
        same = had is not None and (had["size"], had["mtime_ns"]) == (st.st_size, st.st_mtime_ns)
        if stored >= FILES_MAX:
            problems.append("cap")
            if left >= LEFT_OUT_MAX:
                more += 1
                continue
            left += 1
            row = {"path": rel, "left_out": "cap", "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                   "sha256": None, "body": None}
        elif same and had is not None and had["left_out"] in (None, "large", "text"):
            row = dict(had)
        else:
            row = _file_row(rel, real, st, had, root)
        keeping.add(rel)
        if row["left_out"] is None:
            stored += 1
        elif row["left_out"] != "cap":
            problems.append(f"{row['left_out']}:{rel}")
        if had is None or "id" not in row and any(row[k] != had[k] for k in
                                                   ("left_out", "size", "mtime_ns", "sha256")):
            changed.append(row)
    removed = sorted(r for r in old if r not in keeping)
    return changed, removed, "part" if failed else "", more, sorted(set(problems))


def _mirror_words(problem: str) -> str:
    kind, _, path = problem.partition(":")
    words = {"folder": "the project's folder could not be read; the files stay as they were last read",
             "part": "a subfolder could not be read; its files stay as they were last read",
             "cap": f"more than {FILES_MAX} files: the rest is left out",
             "name": "a file whose name is not text is left out",
             "large": f"left out, larger than {FILE_MAX // 1024} KiB",
             "text": "left out, not text", "unreadable": "left out, it could not be read"}[kind]
    return f"{path}: {words}" if path else words


def mirror_project(conn: sqlite3.Connection, project: store.Row, others: list[str]) -> dict[str, Any]:
    """Mirror one project's files; alerts once for each new problem (none for a folder out of reach). -> the counts of what changed."""
    pid = int(project["id"])
    root = project_folder(str(project["path"]))
    real = os.path.realpath(root) if root is not None else ""
    # the data dir (where the database lies) is never a project's documents
    apart = {os.path.realpath(os.path.dirname(str(conn.execute("PRAGMA database_list").fetchone()[2])))}
    for other in others:                        # another project's folder inside this one is not this one's
        there = project_folder(other)
        if there is not None:
            apart.add(os.path.realpath(there))
    apart.discard(real)
    doc_paths: set[str] = set()
    for name, fname in FILES:
        if store.get_doc(conn, pid, name) is not None:
            doc_paths.add(fname)
    old = {str(r["path"]): r for r in store.project_files(conn, pid)}
    changed, removed, unread, more, problems = plan_mirror(root, frozenset(apart), old, frozenset(doc_paths))
    counts = {"added": 0, "updated": 0, "removed": 0}
    if changed or removed or (unread, more) != store.files_state(conn, pid):
        counts = actions.perform(conn, MIRROR_ACTION, {"project": project["name"], "changed": changed,
                                                       "removed": removed, "unread": unread, "more": more},
                                 actor=IMPORT_ACTOR, via="runner")
    if root is None:            # a folder this process can't reach at all (the container): a known limit, no failure;
        problems = []           # the page still says it could not be read
    key = f"{MIRROR_MARK}{pid}"
    told = set(json.loads(store.get_meta(conn, key) or "[]"))
    if set(problems) - told:
        _alert(f"project documents left out or not read: {project['name']}",
               "\n".join(_mirror_words(p) for p in problems[:50]))
    if set(problems) != told:
        with store.transaction(conn):
            store.set_meta(conn, key, json.dumps(problems))
    return counts


def mirror_all(db_path: Optional[str] = None, project: Optional[str] = None) -> str:
    """Mirror the files of every project (or of the named one). -> a line about what changed, or ""."""
    conn = store.connect(db_path)
    try:
        every = store.list_projects(conn)
        parts = []
        for p in every:
            if project is not None and p["name"] != project:
                continue
            c = mirror_project(conn, p, [str(o["path"]) for o in every if o["id"] != p["id"]])
            if c["added"] or c["updated"] or c["removed"]:
                parts.append(f"{p['name']}: +{c['added']} ~{c['updated']} -{c['removed']}")
        return f"{store.now_iso()} docs files " + ", ".join(parts) if parts else ""
    finally:
        conn.close()


def cron_import(db_path: Optional[str] = None, repo: Optional[str] = None,
                reviews_dir: Optional[str] = None, project: Optional[str] = None) -> tuple[int, str]:
    """The scheduled import (the runner's docs_import job): import_all, then a one-line summary (only when
    something happened; an all-quiet run prints nothing, so the log stays small). A conflict
    alerts the owner once per episode per doc (notify.py; the episode ends when the doc imports
    cleanly again). A new install with no project yet has nothing to import into: quiet.
    -> (exit code, the line or "")."""
    if project is None:
        conn = store.connect(db_path)
        try:
            if not store.list_projects(conn):
                return 0, ""
        finally:
            conn.close()
    r = import_all(db_path, repo, reviews_dir, project)
    t = r["totals"]
    conflicts = {n: d.get("error", "") for n, d in r["docs"].items() if d["outcome"] == "conflict"}
    conn = store.connect(db_path)
    try:
        for name, d in r["docs"].items():
            key = f"{CONFLICT_MARK}{r['project']}/{name}"
            alerted = store.get_meta(conn, key)
            if name in conflicts and not alerted:
                _alert(f"docs import: conflict in {r['project']}/{name}",
                       f"{d['file']}: {conflicts[name]}\nThe hand edits of this file are not in the DB until "
                       "it is merged by hand (tasks.py doc show / export --check) or imported with --force.")
                with store.transaction(conn):
                    store.set_meta(conn, key, store.now_iso())
            elif name not in conflicts and alerted:
                with store.transaction(conn):
                    store.set_meta(conn, key, "")
    finally:
        conn.close()
    busy = {k: v for k, v in t.items() if v and k not in ("files", "in_sync", "db_ahead", "missing")}
    line = ""
    if busy:
        parts = [f"{n}: {d['outcome']}" + (f" +{d['appended']}" if d.get("appended") else "")
                 for n, d in r["docs"].items() if d["outcome"] in ("imported", "merged", "conflict")
                 or d.get("verified") is False]
        line = f"{store.now_iso()} docs import {r['project']}: " + ", ".join(parts)
    line = "\n".join(part for part in (line, mirror_all(db_path, project)) if part)
    return (1 if t["conflict"] or t["unverified"] else 0), line


def _alert(subject: str, body: str) -> None:
    """notify.py (a push, and the alert in the DB). A failure is logged and raised (D-235): the caller
    marks the episode as alerted only after this returned, so the next run retries."""
    try:
        notify = importlib.import_module("notify")
        getattr(notify, "notify")(subject, body)
    except Exception as e:
        sys.stderr.write(f"project_docs: alert failed: {type(e).__name__}: {e}\n")
        raise


def public_findings(label: str, text: str) -> list[str]:
    """tools/check_public.py's path and line checks on an exported file (what the pre-commit hook
    would refuse). The module is loaded at run time (it reads the local identity terms and the
    denylist then)."""
    tools = os.path.join(HERE, "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    cp = importlib.import_module("check_public")
    c = cp.Checker()
    c.check_path(label)
    c.check_blob(label, text.encode("utf-8"))
    return [str(f) for f in c.findings]


def _write_atomic(path: str, text: str) -> None:
    """Replace the file in one step (a temp file in the same directory, renamed over it), keeping its mode."""
    d = os.path.dirname(os.path.abspath(path))
    try:
        mode = os.stat(path).st_mode & 0o7777
    except FileNotFoundError:
        mode = 0o644
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8"))
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def export(db_path: Optional[str] = None, repo: Optional[str] = None, project: Optional[str] = None,
           check: bool = False, actor: str = IMPORT_ACTOR, via: str = "runner", emit: bool = False) -> dict[str, Any]:
    """Regenerate the public build log (PROGRESS.md, GOALS.md, EXCEPTIONS.md) from the DB into `repo`.
    Per file: import it first (a hand edit since the last sync wins over nothing; a conflict stops
    this file), render the DB's text, run the public-repo check on it, and write it if it differs
    (then mark it synced). check=True: report only, write nothing. -> report; ok=False if any file
    had a conflict or a public-check finding, or has no doc.
    emit=True (K5 part 2b, D-344): the container cannot write the host's repo, so nothing is written and
    the sync mark is not moved: each file's report carries its `text` (result "emitted", or "unchanged"
    when the file already reads so) for tools/write_docs.py on the host, whose write the next import
    sees as in sync. `project_path` (the project's directory as the host knows it) lets that helper refuse
    another project's log."""
    lookup = repo or host.repo_dir()
    repo = repo or HERE
    conn = store.connect(db_path)
    try:
        p = resolve_project(conn, project, repo, lookup)
        files: dict[str, Any] = {}
        ok = True
        host_texts = host_doc_texts(lookup)
        for name, fname in FILES:
            if name not in BUILD_LOG:
                continue
            path = os.path.join(repo, fname)
            on_disk = file_text(name, path, host_texts)
            rep: dict[str, Any] = {"file": path}
            if on_disk is not None and not check:
                r = _sync(conn, p["name"], name, on_disk, actor, via, False)
                rep["sync"] = r["outcome"]
                if r["outcome"] == "conflict":
                    rep.update(result="conflict", error=r["error"])
                    ok = False
                    files[fname] = rep
                    continue
            text = _current(conn, p["id"], name)
            if text is None:
                rep["result"] = "no doc (import the file first)" if on_disk is not None else "no doc"
                ok = ok and on_disk is None
                files[fname] = rep
                continue
            findings = public_findings(fname, text)
            if findings:
                rep.update(result="refused: public-repo check", findings=findings[:20])
                ok = False
            elif emit:
                rep.update(result="unchanged" if text == on_disk else "emitted", text=text)
            elif text == on_disk:
                rep["result"] = "unchanged"
            elif check:
                d = store.get_doc(conn, p["id"], name)
                edited = (on_disk is not None and d is not None
                          and d["file_sha256"] != store.sha256_text(on_disk))
                rep["result"] = ("the file changed since the last sync: the export imports it first" if edited
                                 else "would write")
            else:
                if host_texts is not None:
                    raise txsource.TxError(f"the export would write {fname} on the host, which only the host wrapper "
                                           "may do (plan §3.4: not built yet); run it with AFCLAUDE_READERS=mount "
                                           "on the host, or --check")
                _write_atomic(path, text)
                actions.perform(conn, "doc.sync", {"project": p["name"], "name": name, "text": text},
                                actor=actor, via=via)          # in sync now: moves the mark
                rep["result"] = "written"
            rep["chars"] = len(text)
            files[fname] = rep
        return {"project": p["name"], "project_path": p["path"], "repo": os.path.abspath(repo), "check": check,
                "emit": emit, "ok": ok, "files": files}
    finally:
        conn.close()


def status(db_path: Optional[str] = None) -> list[dict[str, Any]]:
    conn = store.connect(db_path)
    try:
        return [{k: d[k] for k in ("project", "name", "kind", "entries", "version", "updated_at", "updated_by",
                                   "file_entry")} for d in store.list_docs(conn)]
    finally:
        conn.close()


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="AFClaude project docs in the DB (phase 2d part 2).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("import", help="import the doc files (idempotent; files untouched)")
    e = sub.add_parser("export", help="regenerate PROGRESS.md, GOALS.md, EXCEPTIONS.md from the DB (D-181)")
    for q in (i, e):
        q.add_argument("--db", default=None)
        q.add_argument("--repo", default=None, help="the project's directory (default: this repo)")
        q.add_argument("--project", default=None, help="project name (default: the project of --repo)")
    i.add_argument("--reviews-dir", default=None, help="review reports (default: <the database's dir>/reviews)")
    i.add_argument("--force", action="store_true", help="on a conflict the file wins (DB entries stay as history)")
    i.add_argument("--cron", action="store_true",
                   help="the scheduled run: a one-line summary only when something changed, alert on a conflict")
    e.add_argument("--check", action="store_true", help="report what would be written, write nothing")
    s = sub.add_parser("status", help="docs with their entry counts")
    s.add_argument("--db", default=None)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "import" and args.cron:
            code, line = cron_import(args.db, args.repo, args.reviews_dir, args.project)
            if line:
                print(line)
            return code
        if args.cmd == "import":
            r = import_all(args.db, args.repo, args.reviews_dir, args.project, force=args.force)
            print(json.dumps(r, indent=1, ensure_ascii=False))
            t = r["totals"]
            return 1 if t["conflict"] or t["unverified"] else 0
        if args.cmd == "export":
            x = export(args.db, args.repo, args.project, check=args.check)
            print(json.dumps(x, indent=1, ensure_ascii=False))
            return 0 if x["ok"] else 1
        print(json.dumps(status(args.db), indent=1, ensure_ascii=False))
        return 0
    except (store.DBError, sqlite3.Error) as err:
        print(f"error: database: {err}", file=sys.stderr)
        return 1
    except (ValueError, LookupError, UnicodeDecodeError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(actions.proposed_exit(main))
