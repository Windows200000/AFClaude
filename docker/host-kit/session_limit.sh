# AFClaude's memory limit for one tool command (D-659, D-663, D-667; docs/memory_protection_plan.md, stage 4).
# Sourced, never run: the session-start hook (`afclaude hook session-limit`, afclaude_host.py) puts a line into
# CLAUDE_ENV_FILE that sources it before every Bash command. Part of the host kit, so only the owner's install writes
# it (D-338). Only in a session AFClaude started (both marks of memory_guard.py); anywhere else it does nothing.
#   oom_score_adj 900      the kernel's first victim
#   RLIMIT_DATA, hard      3/4 of the guard's cap of one session (MemTotal/4, at least 2 GB): every process of the command
#                          inherits it, also after setsid or env -i, and none can raise it
#   RLIMIT_CORE 0, hard    no core dumps
# It prints nothing when it works. A limit that can't be set ends the shell, so the command does not run (D-235).
# Bash built-ins only: this runs before every command.
if [ "${CLAUDE_GUARD_DISABLE-}" = 1 ] && [ -n "${CLAUDE_CONFIG_DIR-}" ]; then
    _afclaude_limit() {
        local key= kb= rest= want= cur= score= self=/proc/${BASHPID:-$$}
        { read -r key kb rest < /proc/meminfo; } 2>/dev/null
        case "$key$kb" in MemTotal:*[!0-9]*) kb= ;; MemTotal:?*) ;; *) kb= ;; esac
        [ -n "$kb" ] || { echo "AFClaude: command not run: the host's memory size could not be read, so no memory limit (D-235)" >&2; return 1; }
        want=$((kb / 4))
        [ "$want" -ge 2097152 ] || want=2097152
        want=$((want * 3 / 4))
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
