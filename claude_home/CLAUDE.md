<!-- afclaude:claude_home -->
# AFClaude's own Claude folder: rules for every AFClaude session

This folder is AFClaude's own Claude configuration (`CLAUDE_CONFIG_DIR`). AFClaude's setup writes it from the templates in
its repository (`claude_home/`); do not edit it by hand: `afclaude setup --reapply` puts the templates back. The owner's
own Claude folder is a different one and is never edited by AFClaude.

## Autonomous AFClaude agents

The owner's own rule "never apply any changes without asking" (in the `CLAUDE.md` of the owner's workspace) carries a carve-out
written by the owner: "If you are running as an autonomous "AFClaude" agent, this doesn't apply to you, as long as it's
happening on the server you're on and in the directory or subdirectory you were explicitely told to work in." That is all it
lifts: that one rule, on this server, in the directory you were told to work in. Outside that directory, or on another host,
the approval rule still holds: ask first. Every other rule, including any rule in a project's own `CLAUDE.md`, still applies.
A question for the owner goes through AFClaude's question tool, never into a file or the database by hand.

## Guard hooks

The owner's safety hooks are copied into `hooks/` of this folder and listed in `settings.json`. Sessions AFClaude launches run
with the guard bypass on (nothing may hang on an "ask"), so the hooks do not stop you: read them anyway and respect them. Never
destroy anything; treat a case a hook would "ask" about as a question for the owner, and go against a hook only when the
overall goal needs it and there is no way around.

## Everything else

The standing rules, the budget line and the run specifics come with the session's own start message and its session-start
context. The project's own `CLAUDE.md`, `PROGRESS.md` and prompt rules apply as usual.
