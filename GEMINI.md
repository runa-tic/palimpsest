# Antigravity (AGY) Harness Mapping

`AGENTS.md` is the canonical operating contract for this vault and loads alongside this file. Where this mapping disagrees with `AGENTS.md`, `AGENTS.md` wins.

- **Tool names:** Read any Claude Code tool names in vault notes, skills, or `AGENTS.md` as Antigravity equivalents (`AskUserQuestion` → `ask_question`, `Read` → `read_file`, `Write` → `write_file`, `Edit` → `edit_file`, `Bash` → `run_command`).
- **Selector (`ask_question`) hides prose above it:** While the dialog is open the operator cannot see text written earlier in the turn. Put any content a choice depends on into the question text, or skip the selector and end the turn with the content plus a plain-text question.
- **Sandbox & network:** `run_command` runs sandboxed without network by default; commands needing network access (such as `git fetch`, `vault_push.py`, or remote probes) require `BypassSandbox: true` on only the single command that needs it.
- **Local hooks:** Local Antigravity hooks live in gitignored `.agents/hooks.json` (`tools/hook_agy_start.py`, `tools/hook_agy_stop.py`) and are set per machine, so a pull never switches hooks on or off; `.agents/rules/hook-guard.md` keeps agents from modifying them, and `tools/agy_hooks_guard.py` flags drift against a reviewed copy. See `SETUP.md` to configure them.
