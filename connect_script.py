"""The one file the dashboard serves at PATH, so that setting up another computer is one copied line (D-730):

    curl -fsSL <address>/connect.py | python3 - <address> <code>

build() puts it together from the sources, so the rules are written once: machine_remote.py (the registration and
Claude Code's entry), the token rules of roles.py, identity.host_name, tasks.py's token file rules, and connect()
below. Standard library only; it holds no secret, no address and nothing of this install. Everything in it is inside
one function that the last line calls, so that a download cut off half way does nothing.
"""
from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import textwrap
from typing import TYPE_CHECKING

from machine_remote import RegisterError, Server, mcp_command, mcp_config, parse_url, register

if TYPE_CHECKING:       # the served file gets these from their sources; importing tasks here would open its world
    from identity import host_name
    from tasks import MACHINE_FILE, machine_file_free, write_machine_file

PATH = "/connect.py"
SIZE_MAX = 64 * 1024
CLAUDE_TIMEOUT_S = 60
_NEW_LINE = 'For a new line, press "Get a code" on the dashboard\'s Server page.'
# what the served file takes from each source, by name; a name that is gone stops the build
_PARTS = (("roles.py", ("TOKEN_PREFIX", "_TOKEN_RE", "format_token", "parse_token")),
          ("identity.py", ("HOST_VAR", "HOST_NAME_VAR", "host_name")),
          ("tasks.py", ("MACHINE_FILE", "secure_token_dir", "machine_file_free", "write_machine_file")),
          ("machine_remote.py", None),           # the whole file
          ("connect_script.py", ("CLAUDE_TIMEOUT_S", "_NEW_LINE", "_claude", "_add_to_claude", "connect")))


def _claude(claude: str, *args: str) -> tuple[bool, str]:
    """-> (it ended well, what it said). An argument list, never a shell; nothing to read on stdin."""
    try:
        done = subprocess.run([claude, "mcp", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              errors="replace", timeout=CLAUDE_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    said = "".join(c for c in done.stdout + done.stderr if c.isprintable() or c == "\n").strip()
    return done.returncode == 0, said[-600:]


def _add_to_claude(server: Server, path: str) -> int:
    """The MCP entry on this computer, once the token is in its file. -> the exit code."""
    line = mcp_command(server, path)
    stays = f"This computer is registered and its key is in {path}, but Claude Code here does not know AFClaude yet."
    claude = shutil.which("claude")
    if claude is None:
        print(f"{stays} The `claude` command was not found. Install Claude Code, then run:\n  {line}")
        return 1
    if _claude(claude, "get", "afclaude")[0]:
        print(f"{stays} Claude Code has an entry named afclaude already, which was not changed. To replace it, run:\n"
              f"  claude mcp remove afclaude\n  {line}")
        return 1
    ok, said = _claude(claude, "add-json", "--scope", "user", "afclaude", mcp_config(server, path))
    if not ok:
        print(f"{stays} Claude Code refused to add it: {said}\nTry it yourself:\n  {line}")
        return 1
    ok, said = _claude(claude, "get", "afclaude")
    if not (ok and "Connected" in said):
        print(f"This computer is registered and added to Claude Code, but Claude Code does not report a connection "
              f"to {server.origin}/mcp. Look with `claude mcp list`. Through your own tunnel the MCP port differs: run "
              f"`claude mcp remove afclaude`, then this line with that port:\n  {line}")
        return 1
    print("Connected: Claude Code on this computer reaches AFClaude. Next, an owner gives it rights on the dashboard.")
    return 0


def connect(argv: list[str]) -> int:
    """<address> <code>: register, write the token file, add the MCP entry. -> the exit code."""
    if len(argv) != 2:
        print(f"Nothing was done: the line needs the dashboard's address and a code. {_NEW_LINE}")
        return 2
    try:
        server = parse_url(argv[0])
        path = os.path.abspath(MACHINE_FILE)
        if os.path.lexists(path):
            print(f"Nothing was changed and the code is not used: this computer has a key already ({path}). If Claude "
                  f"Code here does not know AFClaude yet, run:\n  {mcp_command(server, path)}\nTo register again, move "
                  "that file away and run your line again.")
            return 1
        machine_file_free(path, True)
        host = host_name()
        r = register(server, argv[1], host)
    except RegisterError as e:
        print(f"Not connected: {e}.\n{_NEW_LINE}")
        return 1
    except (ValueError, OSError) as e:
        print(f"Not connected, the code is not used: {e}. Fix that, then run your line again (AFCLAUDE_MACHINE_FILE "
              "names another place for the key file).")
        return 1
    try:
        write_machine_file(path, {"token": r.token, "user_id": r.user_id, "label": r.label, "token_id": r.token_id,
                                  "hostname": host}, replace=False)
    except OSError as e:     # the token is not printed: a new code; an orphan machine is removed on the dashboard's host
        print(f"Not connected: the key file {path} could not be written ({e}) and the code is used up. "
              + ("" if r.reissued else f"Remove computer {r.user_id} ({r.label}) on the dashboard's host "
                                       f"(`afclaude machine revoke {r.user_id}`). ") + _NEW_LINE)
        return 1
    return _add_to_claude(server, path)


def _names(node: ast.stmt) -> list[str]:
    if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    return []


def build() -> str:
    """The served file's text. Raises when a source lost a part or the result is too large (D-235)."""
    here = os.path.dirname(os.path.abspath(__file__))
    imports = ["import os", "import shutil", "import subprocess", "import sys", "import types"]
    body: list[str] = []
    for filename, wanted in _PARTS:
        with open(os.path.join(here, filename), encoding="utf-8") as fh:
            source = fh.read()
        lines = source.splitlines()
        found: set[str] = set()
        for node in ast.parse(source).body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module = node.module if isinstance(node, ast.ImportFrom) else None
                if wanted is None and module != "__future__" and ast.unparse(node) != "import roles":
                    imports.append(ast.unparse(node))
                continue
            if wanted is None and isinstance(node, ast.Expr):          # the module's docstring
                continue
            names = _names(node)
            if wanted is None or set(names) & set(wanted):
                found.update(names)
                first = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
                body.append("\n".join(lines[first - 1:node.end_lineno]))
        missing = set(wanted or ()) - found
        if missing:
            raise ValueError(f"{filename} no longer has {sorted(missing)}: the file of {PATH} can't be built")
        if filename == "roles.py":          # machine_remote.py says `roles.parse_token`
            body.append("roles = types.SimpleNamespace(format_token=format_token, parse_token=parse_token)")
    inside = "\n\n".join(["\n".join(sorted(set(imports))), *body, "raise SystemExit(connect(sys.argv[1:]))"])
    text = ("# AFClaude: connects this computer's Claude Code. Use the line the dashboard's Server page gives.\n"
            "# Made from AFClaude's sources (connect_script.py). Python 3.9 or newer, standard library only.\n"
            "from __future__ import annotations\n\n\n"
            "def _afclaude_connect():\n" + textwrap.indent(inside, "    ") + "\n\n\n_afclaude_connect()\n")
    if len(text.encode()) > SIZE_MAX:
        raise ValueError(f"the file of {PATH} is larger than {SIZE_MAX} bytes")
    return text


if __name__ == "__main__":      # for a look at what is served
    sys.stdout.write(build())
