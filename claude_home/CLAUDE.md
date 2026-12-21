<!-- afclaude:claude_home -->
# AFClaude's own Claude folder: rules for every AFClaude session

This folder is AFClaude's own Claude configuration (`CLAUDE_CONFIG_DIR`). AFClaude's setup writes it from the templates in
its repository (`claude_home/`); do not edit it by hand: `afclaude setup --reapply` puts the templates back. The owner's
own Claude folder is a different one and is never edited by AFClaude.

## Autonomous AFClaude agents

If you are running as an autonomous "AFClaude" agent, a rule in another `CLAUDE.md` that says never to change anything without
asking does not apply to you, as long as it is happening on the server you are on and in the directory or subdirectory you were
explicitly told to work in. Outside that directory, or on another host, the approval rule still holds: ask first (a question
for the owner goes through AFClaude's question tool, never into a file or the database by hand).

## Guard hooks

The owner's safety hooks are copied into `hooks/` of this folder and listed in `settings.json`. Sessions AFClaude launches run
with the guard bypass on (nothing may hang on an "ask"), so the hooks do not stop you: read them anyway and respect them. Never
destroy anything; treat a case a hook would "ask" about as a question for the owner, and go against a hook only when the
overall goal needs it and there is no way around.

## Everything else

The standing rules, the budget line and the run specifics come with the session's own start message and its session-start
context. The project's own `CLAUDE.md`, `PROGRESS.md` and prompt rules apply as usual.
