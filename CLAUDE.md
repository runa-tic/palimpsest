@AGENTS.md

# Claude Code Harness Notes

- **No Claude-memory wikilinks in vault files:** A `[[wikilink]]` in a vault note must name a vault note, never a `~/.claude/` memory entry (dead in Obsidian and broken on other machines). Mention memory entries in plain text or write a vault note.
- **Selector (`AskUserQuestion`) hides prose above it:** While the dialog is open the operator cannot see text written earlier in the turn. Put any draft, template, diff, numbers, or findings the choice depends on inside option `preview` fields (single-select) or the question text; if it won't fit, skip the selector and end the turn with the content plus a plain-text question.
- **Hooks & local settings:** Project hooks (`tools/hook_session_start.py`, `tools/hook_record.py`) ship in `.claude/settings.json`. Machine-local overrides live in `.claude/settings.local.json` (add it to `.gitignore` if you create one so per-machine paths stay uncommitted).
