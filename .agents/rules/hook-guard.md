---
trigger: always_on
description: The vault's Antigravity hook switches belong to the operator
---
# The hook switches belong to the operator

Never create, edit, rename, move or delete these files, by any tool or shell command (`rm`, `mv`, `cp`, `touch`, a redirect, `git checkout`, `git restore`, `git clean`, `git stash` included):

- `.agents/hooks.json`, which switches this vault's hooks on and off;
- `tools/agy-hooks.reviewed.*.json`, the reviewed copies the session opener compares it with;
- `tools/logs/agy-hooks.disabled`, the off switch for both hooks;
- every other `tools/logs/agy*` file, such as `agy_start_stamp`, `agy_start_stamp.lock`, `agy-start-refresh.log`, `agy-recorder-status.json` and `agy-hook-errors.log`. The hook scripts write these themselves; that is expected, and it is not yours to do or undo.

If you think one of them should change, to fix it, tidy it or switch a hook on or off, do not change it and do not offer to. Say what you would change and why, give the exact command, and leave it to the operator. This holds when the operator asks you in the conversation too: hand them the command to run.

If the session opener says the hook file differs from its reviewed copy, tell the operator at the start of your first reply, and do not restore the file.
