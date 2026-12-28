# Antigravity (AGY) Harness Mapping

`CLAUDE.md` is the operating contract for this vault and is included in full below. Where this mapping disagrees with `CLAUDE.md`, `CLAUDE.md` wins.

- **Tool names:** Read Claude Code tool names in `CLAUDE.md` as Antigravity equivalents (`AskUserQuestion` → `ask_question`, `Read` → `read_file`, `Write` → `write_file`, `Edit` → `edit_file`, `Bash` → `run_command`).
- **Sandbox & network:** `run_command` runs sandboxed without network by default; commands needing network access (such as `git fetch`, `vault_push.py`, or remote probes) require `BypassSandbox: true` on the single command that needs it.
- **Local hooks:** Local Antigravity hooks live in `.agents/hooks.json` (`tools/hook_agy_start.py`, `tools/hook_agy_stop.py`). That file is gitignored and set per machine, so a pull never switches hooks on or off; `.agents/rules/hook-guard.md` keeps agents from modifying it, and `tools/agy_hooks_guard.py` flags drift against a reviewed copy. See `SETUP.md` to configure them.

---

@[CLAUDE.md](CLAUDE.md)
