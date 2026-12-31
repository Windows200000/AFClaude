# AFClaude's memory limit for one tool command (D-659, D-663, D-667; docs/memory_protection_plan.md, stage 4).
# Sourced, never run: the session-start hook (`afclaude hook session-limit`, afclaude_host.py) puts a line into
# CLAUDE_ENV_FILE that sources it before every Bash command. Part of the host kit, so only the owner's install writes
# it (D-338). Only in a session AFClaude started (both marks of memory_guard.py); anywhere else it does nothing.
#   oom_score_adj 900      the kernel's first victim
#   RLIMIT_DATA, hard      _AFCLAUDE_LIMIT_KB of that line (the hook: 3/4 of the guard's cap of one session), a plain
#                          number from 48 MB to 1 TB: every process of the command inherits it, also after setsid or
#                          env -i, and none can raise it
#   RLIMIT_CORE 0, hard    no core dumps
# It prints nothing when it works. A limit that can't be set ends the shell, so the command does not run (D-235).
# Bash built-ins only: this runs before every command.
if [ "${CLAUDE_GUARD_DISABLE-}" = 1 ] && [ -n "${CLAUDE_CONFIG_DIR-}" ]; then
    _afclaude_limit() {
        local want=${_AFCLAUDE_LIMIT_KB-} cur= score= self=/proc/${BASHPID:-$$}
        case "$want" in ''|0*|*[!0-9]*) want= ;; esac
        [ -n "$want" ] && [ ${#want} -le 10 ] && [ "$want" -ge 49152 ] && [ "$want" -le 1073741824 ] ||
            { echo "AFClaude: command not run: its memory limit is not a number of KB from 48 MB to 1 TB: '${_AFCLAUDE_LIMIT_KB-}' (D-235)" >&2; return 1; }
        { read -r score < "$self/oom_score_adj"; } 2>/dev/null
        if [ -z "$score" ] || [ "$score" -lt 900 ]; then
            { echo 900 > "$self/oom_score_adj"; } 2>/dev/null ||
                { echo "AFClaude: command not run: oom_score_adj could not be set to 900 (D-235)" >&2; return 1; }
        fi
        # a hard limit that is already as low (a shell inside a limited one) counts; it could not be raised anyway
        if ! ulimit -d "$want" 2>/dev/null; then
            cur=$(ulimit -H -d)
            [ "$cur" != unlimited ] && [ "$cur" -le "$want" ] 2>/dev/null ||
                { echo "AFClaude: command not run: the memory limit of $((want / 1024)) MB could not be set (D-235)" >&2; return 1; }
        fi
        ulimit -c 0 2>/dev/null ||
            { echo "AFClaude: command not run: core dumps could not be turned off (D-235)" >&2; return 1; }
    }
    _afclaude_limit || exit 1
    unset -f _afclaude_limit
fi
unset _AFCLAUDE_LIMIT_KB
