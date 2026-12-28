#!/usr/bin/env python3
"""SessionStart hook: greet each brain session with vault health + today's briefing.

Refreshes the daily briefing and the health report, then emits a compact digest as
SessionStart additionalContext so Claude can open with a status the moment you start.
Best-effort and silent on failure; never blocks the session.
"""
import os, sys, json, subprocess, re
from pathlib import Path
from datetime import date, datetime

try:
    # UTF-8 whatever the code page, as callers read it, and backslashreplace: under "strict" a
    # surrogate (argv or a path that is not UTF-8) crashed the very error that carried it.
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
except Exception:
    pass

TOOLS = Path(__file__).resolve().parent
VAULT = TOOLS.parent
PY = sys.executable or "python"
STATUS = TOOLS / ".sync_status.json"
STALE_DAYS = 3
_START, _END = "<!-- briefing:start -->", "<!-- briefing:end -->"
BRIEF_BLOCK = re.compile(re.escape(_START) + r"((?:(?!" + re.escape(_START) + r").)*?)" + re.escape(_END), re.DOTALL)

# Claude Code hands a session at most 10,000 characters of a hook's text. Longer text goes to a file,
# the session gets its first 2,000 characters and nothing asks it to open the rest. Everything below
# stays under LIMIT.
LIMIT = 9_500
TASKS_SHOWN = 8
TASK_CHARS = 170


def _len(s: str) -> int:
    """Length as Claude Code counts it (UTF-16 units: most emoji are two)."""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n].rstrip() + "…"


def slim_tasks(lines: list[str], today: str) -> str:
    """The rolled-over list, cut for the opener: counts, then the tasks a session can act on (a
    passed date first, then the newest). The whole list stays in the day's note."""
    tasks = [l[6:].strip() for l in lines if l.startswith("- [ ] ")]
    if not tasks:
        return "- *(none)*"
    def since(t: str) -> str:
        m = re.search(r"⏰ \*open since (\d{4}-\d{2}-\d{2})\*\s*$", t)
        return m.group(1) if m else today                     # no mark: younger than a week
    due = [t for t in tasks if re.search(r"⏰ \*due \S+ passed\*\s*$", t)]
    rest = sorted((t for t in tasks if t not in due), key=since, reverse=True)
    old = sum(1 for t in rest if (date.fromisoformat(today) - date.fromisoformat(since(t))).days >= 30)
    def line(t: str) -> str:
        m = re.search(r"\s*(⏰ \*[^*]+\*)\s*$", t)
        text, mark = (t[:m.start()], " " + m.group(1)) if m else (t, "")
        return "- [ ] " + _clip(text, TASK_CHARS) + mark
    shown = (due + rest)[:TASKS_SHOWN]
    head = (f"{len(tasks)} open, {old} of them for 30 days or more: check the ledger before treating an old one "
            f"as still open. Newest {len(shown)}; all in `Daily/{today}.md`.")
    return "\n".join([head] + [line(t) for t in shown])


def slim_brief(brief: str, today: str) -> list[tuple[str, str]]:
    """The day's briefing as (heading, text) sections, each short enough for the opener."""
    parts = re.split(r"(?m)^### ", brief)
    if len(parts) < 2:
        lines = [l for l in brief.strip().splitlines() if l.strip()]
        if not lines:
            return []
        if lines[0].startswith("## "):
            return [(lines[0][3:].strip(), "\n".join(_clip(l, 400) for l in lines[1:]))]
        return [("Briefing", "\n".join(_clip(l, 400) for l in lines))]
    out = []
    for part in parts[1:]:
        title, _, body = part.partition("\n")
        lines = [l for l in body.strip().splitlines() if l.strip()]
        if "Rolled-over tasks" in title:
            text = slim_tasks(lines, today)
        elif "Active projects" in title or "Recent conversations" in title:
            text = " · ".join(l[2:].strip() if l.startswith("- ") else l.strip() for l in lines)
        else:
            text = "\n".join(_clip(l, 400) for l in lines)
        out.append((title.strip(), text))
    return out


# What goes first when the text is too long, by a word of the heading. The ledger and the status
# lines are never on this list.
DROP_ORDER = ("Note of the day", "Duplicate notes", "Skill proposals", "Memory freshness",
              "Recent conversations", "Active projects", "Rolled-over tasks")


def compose(head: list[str], state: str, sections: list[tuple[str, str]], today: str, tail: str) -> str:
    """The opener, never longer than LIMIT. What had to go is named near the top, inside the part a
    session sees even if the limit is ever lowered: a silent cut hides the very thing that grew."""
    sections, dropped, cut_state = list(sections), [], False
    def build() -> str:
        note = ""
        if dropped or cut_state:
            what = (["the end of State (run `tools/state.py show --hot --opener`)"] if cut_state else [])
            what += [f"{t} (in `Daily/{today}.md`)" for t in dropped]
            note = "⚠️ **Opener cut to fit:** left out " + ", ".join(what) + ". Find out what grew.\n"
        body = [f"# 🧠 Brain session — {today}", *([note.rstrip()] if note else []), *[h for h in head if h]]
        if state:
            body.append(state)
        body += [f"### {t}\n{x}" for t, x in sections]
        body.append(tail)
        return "\n\n".join(body)
    for word in DROP_ORDER:
        if _len(build()) <= LIMIT:
            break
        hit = [s for s in sections if word in s[0]]
        for s in hit:
            sections.remove(s)
            dropped.append(s[0])
    while _len(build()) > LIMIT and sections:
        dropped.append(sections.pop()[0])
    while _len(build()) > LIMIT and len(state) > 201:
        cut_state = True
        state = state[:max(200, len(state) - max(200, _len(build()) - LIMIT))].rstrip() + "…"
    text = build()
    while _len(text) > LIMIT:                                 # the status lines alone: cannot happen, but never overrun
        text = text[:len(text) - max(1, _len(text) - LIMIT)]
    return text

sys.path.insert(0, str(TOOLS))
import config as cfgmod

# Reinforcement only. CLAUDE.md is the authority here, because a hook is conditional — it
# needs to be registered, trusted and actually executable — while CLAUDE.md is loaded every
# session by construction. The first install of this repo proved the difference: the hooks
# silently never ran, the model saw none of this, and it opened by offering a briefing for a
# vault that had never been set up. Keep this a pointer, not a second copy that can drift.
FIRST_RUN = """\
# 🧠 Palimpsest — first run

There is no `palimpsest.json` at the vault root, so this vault has never been set up.

Read **`SETUP.md`** and follow it now: do not offer a briefing, do not create notes, do not
run the pipeline. Ask whether they want the one-time setup, and if so put its five questions
to them one at a time.
"""


def _age(then: datetime) -> str:
    s = (datetime.now() - then).total_seconds()
    if s < 3600:
        return f"{int(s // 60)}m ago"
    if s < 86400:
        return f"{int(s // 3600)}h ago"
    return f"{int(s // 86400)}d ago"


def sync_line() -> str:
    """One line on the last sync run.

    Always emits something. A silent line would be ambiguous — 'no warning' and 'the hook
    broke' look identical, which is the same failure mode that let a disabled watchdog sit
    unnoticed for six days.
    """
    if not STATUS.exists():
        return "**Sync:** no run recorded yet (status file appears after the next sync)"
    try:
        d = json.loads(STATUS.read_text(encoding="utf-8"))
        fin = datetime.fromisoformat(d["finished"])
    except Exception as e:
        return f"**Sync:** ⚠️ unreadable status file ({type(e).__name__})"
    age, stale = _age(fin), (datetime.now() - fin).days >= STALE_DAYS
    if d.get("failures"):
        return (f"**Sync:** ⚠️ FAILED — {', '.join(d['failures'])} — {age} "
                f"(details: `tools/sync.log`)")
    tail = "  ⚠️ stale" if stale else ""
    return (f"**Sync:** clean — {age} "
            f"({d.get('steps','?')} steps, {d.get('duration_sec','?')}s){tail}")

def pull_line() -> str:
    """Rebase onto the remote before the briefing runs, so a session never starts rendering
    today's note on a tree the other machine has moved past. Reports what happened; a conflict
    is left for a human and said out loud."""
    try:
        # 15 s lock wait + 35 s pull < this 60 s timeout, so vault_push always reaches its own
        # cleanup (rebase --abort, lock release) instead of being killed inside it.
        env = {**os.environ, "VAULT_PUSH_LOCK_WAIT": "15", "VAULT_PUSH_NET_TIMEOUT": "35"}
        p = subprocess.run([PY, str(TOOLS / "vault_push.py"), "--pull-only"], cwd=str(VAULT), env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=60, errors="replace")
        out = (p.stdout or "").strip().splitlines()
        msg = out[-1].replace("vault-push: ", "") if out else f"exit {p.returncode}, no output"
    except subprocess.TimeoutExpired:
        msg = "timed out after 60s (remote unreachable?)"
    except Exception as e:
        msg = f"could not run ({type(e).__name__})"
    warn = "" if msg.startswith("pull:") else "⚠️ "
    return f"**Pull at start:** {warn}{msg}"


def pull_is_ok(pull: str) -> bool:
    """True only when pull_line() reported a completed pull (no ⚠️, not empty)."""
    return pull.startswith("**Pull at start:**") and "⚠️" not in pull


def state_block() -> str:
    """The State ledger's hot entities, dated and sourced (tools/state.py). Empty when the vault
    has no ledger. Read-only: the probes run in the sync, not here, so the opener stays fast."""
    if not (VAULT / "State" / "entities.json").exists():
        return ""
    try:
        p = subprocess.run([PY, str(TOOLS / "state.py"), "show", "--hot", "--opener"], cwd=str(VAULT),
                           capture_output=True, text=True, encoding="utf-8", timeout=30, errors="replace")
        # A crash (a hand-edited entities.json that no longer parses) leaves stdout empty, and an
        # empty block reads as "no ledger" — exactly the silence sync_line() refuses to emit.
        if p.returncode != 0:
            err = [l for l in (p.stderr or "").strip().splitlines() if l.strip()]
            return (f"**State:** ⚠️ ledger unreadable (exit {p.returncode}): "
                    f"{err[-1][:200] if err else 'no output'} — state answers are unverified")
        return (p.stdout or "").strip()
    except Exception as e:
        return f"**State:** ⚠️ ledger unavailable ({type(e).__name__})"


def run(script: str) -> str:
    try:
        return subprocess.run([PY, str(TOOLS / script)], cwd=str(VAULT),
                              capture_output=True, text=True, encoding="utf-8", timeout=90, errors="replace").stdout or ""
    except Exception:
        return ""

def main():
    # Skip for our own `claude -p` tool-runs.
    if os.environ.get("CLAUDE_BRAIN_NO_HOOK"):
        return
    today = date.today().isoformat()

    # A brand-new vault has nothing to brief on, and the five choices that shape everything
    # after — extraction model, skills proposer, sync cadence, nightly backup, redaction
    # list — are exactly
    # the ones a silent default would decide badly on someone's behalf. Hand them to the
    # agent instead of a wizard: this harness's interface IS the conversation.
    if not cfgmod.is_configured():
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": FIRST_RUN,
        }}))
        return

    cfg = cfgmod.load()
    # A palimpsest.json that does not parse degrades to DEFAULTS (pull, push and state OFF). Say so
    # first: the sync line only reports it once a sync has run on the broken file.
    config_problem = cfgmod.problem()
    pull = pull_line() if cfg["steps"].get("pull") else ""
    if not pull or pull_is_ok(pull):
        run("briefing.py")             # ensure today's daily note + briefing exists
    else:
        # Never render on a tree that may be behind the other machine: the push-time rebase would
        # then stop on today's note, or with merge=union keep both renders.
        pull += " · briefing not refreshed (tree may be behind the other machine)"
    health_out = run("maintenance.py") # refresh Reviews/Vault Health.md

    brief = ""
    daily = VAULT / "Daily" / f"{today}.md"
    if daily.exists():
        # One well-formed pair, as briefing.BLOCK: a plain START(.*?)END ran from an orphaned start
        # marker (its end deleted while editing) to the next block's end, stale text included.
        # errors="replace": the note is only searched and shown here, and one line appended in the
        # ANSI code page (PowerShell 5.1) made this read raise — exit 1, no opener at all (review,
        # 2026-10-02).
        m = BRIEF_BLOCK.search(daily.read_text(encoding="utf-8", errors="replace"))
        if m:
            brief = m.group(1).strip()

    health = ""
    m = re.search(r"(inbox=.*)", health_out)
    if m:
        health = m.group(1).strip()

    head = []
    if config_problem:
        head.append(f"**Config:** ⚠️ {config_problem} — running on defaults (pull/push/state OFF)")
    if health:
        head.append(f"**Vault health:** {health}  (details: [[Vault Health]])")
    for line_fn in (sync_line, lambda: pull):
        try:
            line = line_fn()
            if line:
                head.append(line)
        except Exception:
            pass  # the opener must never break on its own status lines
    try:
        state = state_block()
    except Exception:
        state = ""
    try:
        sections = slim_brief(brief, today) if brief else []
    except Exception as e:
        sections = [("🌅 Briefing", f"⚠️ could not be shortened ({type(e).__name__}): read `Daily/{today}.md`")]
    tail = ("*(You are this vault's brain. Open with a brief status drawn from the above, "
            "then help. Recall from notes and cite [[them]]; capture durable insights as you go."
            + (" Values above are cut short: `tools/state.py show <entity> <attr>` gives one whole." if state else "")
            + ")*")
    ctx = compose(head, state, sections, today, tail)

    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": ctx,
    }}))

if __name__ == "__main__":
    main()
