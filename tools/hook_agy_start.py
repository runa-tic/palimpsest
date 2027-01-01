#!/usr/bin/env python3
"""Antigravity (`agy`) SessionStart hook: bounded vault opener + detached refresh.

Thin synchronous hook designed around Antigravity's hook model and `palimpsest.json`:
  - Checks `tools/logs/agy-hooks.disabled` first (immediate off switch taking effect on
    the next call regardless of hook caching; `AGY_HOOKS_KILL_FILE` overrides for tests).
  - Skips when `CLAUDE_BRAIN_NO_HOOK` or `PALIMPSEST_NO_HOOK` is set.
  - Fails closed on missing `conversationId` / `rootConversationId` and quietly skips
    subagents (`conversationId != rootConversationId`).
  - If `palimpsest.json` does not exist yet, emits the `FIRST_RUN` onboarding brief.
  - Runs `vault_push.py --pull-only` ONLY when `steps.pull` is enabled in `palimpsest.json`
    (4 s lock + 10 s net inside a 22 s subprocess timeout).
  - Refreshes `briefing.py` (15 s timeout) whenever pull is off or succeeded.
  - Runs `state.py show --hot --opener` (5 s timeout) ONLY when `State/entities.json` exists.
  - Checks `.agents/hooks.json` via `agy_hooks_guard.opener_line(VAULT)` and surfaces drift.
  - Keeps rendered opener text compact under 9,500 chars with an explicit truncation notice
    when trimmed.
  - Detached child runs debounced `maintenance.py` (and `state.py probe` when `steps.state`
    is enabled) under a cross-platform lock (`fcntl.flock` on POSIX, atomic `O_CREAT|O_EXCL`
    lockfile with stale-lock reclaim on Windows).
  - Logs errors with rotation to `tools/logs/agy-hook-errors.log` (overridable via
    `AGY_HOOK_ERROR_LOG` for hermetic testing).

Strictly emits one valid AGY protojson object on stdout.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import time
import traceback
from datetime import date, datetime
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover (Windows fallback)
    fcntl = None  # type: ignore[assignment]

try:
    # UTF-8 whatever the code page, as callers read it, and backslashreplace: under "strict" a
    # surrogate (argv or a path that is not UTF-8) crashed the very error that carried it.
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
except Exception:
    pass

TOOLS = Path(__file__).resolve().parent
VAULT = TOOLS.parent
LOGS = TOOLS / "logs"
PY = sys.executable or "python3"

ERROR_LOG = LOGS / "agy-hook-errors.log"
ERROR_LOG_MAX_BYTES = 512 * 1024
KILL_FILE = LOGS / "agy-hooks.disabled"
RECORDER_STATUS = LOGS / "agy-recorder-status.json"
START_STAMP = LOGS / "agy_start_stamp"
START_LOCK = LOGS / "agy_start_stamp.lock"
REFRESH_LOG = LOGS / "agy-start-refresh.log"
REFRESH_DEBOUNCE_S = 120
LOCK_STALE_S = 300

# Blocking timeouts (sum = 22 + 15 + 5 = 42 s, strictly under 55 s hook timeout).
SESSION_START_HOOK_TIMEOUT_S = 55
PULL_LOCK_WAIT_S = 4
PULL_NET_TIMEOUT_S = 10
PULL_SUBPROC_TIMEOUT_S = 22
BRIEFING_TIMEOUT_S = 15
STATE_SHOW_TIMEOUT_S = 5

# Hard ceilings on the injected opener so it never overflows session context limits.
MAX_OPENER_CHARS = 9_500
MAX_ENTITY_LINE_BYTES = 500
MAX_STATE_BYTES = 4_500
TASKS_SHOWN = 8
TASK_CHARS = 170

# Antigravity rule-file cap (after expanding `@[label](path)` includes).
GEMINI_RULES_CAP_BYTES = 24_000
GEMINI_RULES_WARN_BYTES = 23_000
_MD_INCLUDE_RE = re.compile(r"@\[[^\]]*\]\(([^)]+)\)")

# Drop order when trimming briefing sections to fit MAX_OPENER_CHARS.
DROP_ORDER = (
    "Note of the day",
    "Duplicate notes",
    "Skill proposals",
    "Memory freshness",
    "Recent conversations",
    "Active projects",
    "Rolled-over tasks",
)

if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def _resolve_error_log() -> Path:
    override = os.environ.get("AGY_HOOK_ERROR_LOG")
    return Path(override) if override else ERROR_LOG


def _resolve_kill_file() -> Path:
    override = os.environ.get("AGY_HOOKS_KILL_FILE")
    return Path(override) if override else KILL_FILE


def _skip_by_env() -> bool:
    """Skip internal headless runs when CLAUDE_BRAIN_NO_HOOK or PALIMPSEST_NO_HOOK is set."""
    return bool(os.environ.get("CLAUDE_BRAIN_NO_HOOK") or os.environ.get("PALIMPSEST_NO_HOOK"))


def _is_disabled() -> bool:
    """Immediate kill switch + env guards, checked before any I/O or subprocess."""
    return _skip_by_env() or _resolve_kill_file().exists()


def _child_env(**extra: str) -> dict[str, str]:
    return {
        **os.environ,
        "CLAUDE_BRAIN_NO_HOOK": "1",
        "PALIMPSEST_NO_HOOK": "1",
        **extra,
    }


def _log_error(where: str, exc: BaseException | str) -> None:
    try:
        log_path = _resolve_error_log()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.exists() and log_path.stat().st_size > ERROR_LOG_MAX_BYTES:
            log_path.replace(log_path.with_suffix(log_path.suffix + ".1"))
        detail = (
            "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            if isinstance(exc, BaseException)
            else str(exc)
        )
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] hook_agy_start ({where}): {detail.strip()}\n")
    except Exception:
        pass


def _is_top_level_session(payload: dict) -> tuple[bool, str | None]:
    """Fail-closed subagent guard: require both conversationId and rootConversationId equal."""
    conv_id = payload.get("conversationId")
    root_id = payload.get("rootConversationId")
    if not isinstance(conv_id, str) or not conv_id.strip() or not isinstance(root_id, str) or not root_id.strip():
        return False, f"missing conversationId/rootConversationId (conv={conv_id!r}, root={root_id!r})"
    if root_id.strip() != conv_id.strip():
        return False, None  # normal subagent — quiet skip
    return True, None


def _age(then: datetime) -> str:
    s = max(0.0, (datetime.now() - then).total_seconds())
    if s < 60:
        return f"{int(s)}s ago"
    if s < 3600:
        return f"{int(s // 60)}m ago"
    if s < 86400:
        return f"{int(s // 3600)}h ago"
    return f"{int(s // 86400)}d ago"


def _u16_len(s: str) -> int:
    """Length in UTF-16 code units (always >= len(s), matching JS/editor char budgets)."""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n].rstrip() + "…"


def _cap_bytes(text: str, max_bytes: int, suffix: str = "\n… (truncated)") -> str:
    """Truncate `text` on line boundaries so its UTF-8 encoding is strictly <= `max_bytes`."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix_b = suffix.encode("utf-8")
    budget = max(0, max_bytes - len(suffix_b))
    if budget == 0:
        return suffix_b[:max_bytes].decode("utf-8", errors="ignore")
    cut = encoded[:budget].decode("utf-8", errors="ignore")
    nl = cut.rfind("\n")
    if nl > len(cut) // 2:
        cut = cut[:nl]
    return cut.rstrip() + suffix


def compact_state_block(
    raw_state: str,
    max_line_bytes: int = MAX_ENTITY_LINE_BYTES,
    max_total_bytes: int = MAX_STATE_BYTES,
) -> str:
    """Keep every hot entity's leading attributes visible while capping oversized lines."""
    if not raw_state:
        return ""
    out_lines: list[str] = []
    for line in raw_state.splitlines():
        line_b = len(line.encode("utf-8"))
        if line_b <= max_line_bytes:
            out_lines.append(line)
            continue
        m_eid = re.match(r"^- \*\*([^*]+)\*\*", line)
        eid = m_eid.group(1) if m_eid else "entity"
        extra_kb = max(1, (line_b - max_line_bytes) // 1024)
        tail = f" · … (+{extra_kb} KB; `python3 tools/state.py show {eid}`)"
        budget = max(80, max_line_bytes - len(tail.encode("utf-8")))
        parts = line.split(" · ")
        kept: list[str] = []
        used = 0
        for part in parts:
            add = (3 if kept else 0) + len(part.encode("utf-8"))
            if kept and used + add > budget:
                break
            if not kept and add > budget:
                kept.append(part.encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip())
                break
            kept.append(part)
            used += add
        out_lines.append(" · ".join(kept) + tail)
    return _cap_bytes(
        "\n".join(out_lines),
        max_total_bytes,
        suffix="\n… (state block capped — run `python3 tools/state.py show --hot`)",
    )


def _slim_tasks(lines: list[str], today: str) -> str:
    """Shorten a rolled-over task list for the opener; the complete list stays in the daily note."""
    tasks = [ln[6:].strip() for ln in lines if ln.startswith("- [ ] ")]
    if not tasks:
        return "- *(none)*"

    def since(t: str) -> str:
        m = re.search(r"⏰ \*open since (\d{4}-\d{2}-\d{2})\*\s*$", t)
        return m.group(1) if m else today

    due = [t for t in tasks if re.search(r"⏰ \*due \S+ passed\*\s*$", t)]
    rest = sorted((t for t in tasks if t not in due), key=since, reverse=True)
    today_d = date.fromisoformat(today)
    old = 0
    for t in rest:
        try:
            if (today_d - date.fromisoformat(since(t))).days >= 30:
                old += 1
        except ValueError:
            pass

    def fmt_line(t: str) -> str:
        m = re.search(r"\s*(⏰ \*[^*]+\*)\s*$", t)
        text, mark = (t[:m.start()], " " + m.group(1)) if m else (t, "")
        return "- [ ] " + _clip(text, TASK_CHARS) + mark

    shown = (due + rest)[:TASKS_SHOWN]
    head = (
        f"{len(tasks)} open, {old} of them for 30 days or more: check the ledger before treating an old one "
        f"as still open. Newest {len(shown)}; all in `Daily/{today}.md`."
    )
    return "\n".join([head] + [fmt_line(t) for t in shown])


def _slim_brief(brief: str, today: str) -> list[tuple[str, str]]:
    """Split today's briefing into compact (heading, text) sections."""
    if not brief or not brief.strip():
        return []
    if not re.search(r"(?m)^### ", brief):
        return [("🌅 Briefing", brief.strip())]
    out: list[tuple[str, str]] = []
    for part in re.split(r"(?m)^### ", brief)[1:]:
        title, _, body = part.partition("\n")
        lines = [ln for ln in body.strip().splitlines() if ln.strip()]
        if "Rolled-over tasks" in title:
            text = _slim_tasks(lines, today)
        elif "Active projects" in title or "Recent conversations" in title:
            text = " · ".join(ln[2:].strip() if ln.startswith("- ") else ln.strip() for ln in lines)
        else:
            text = "\n".join(_clip(ln, 400) for ln in lines)
        out.append((title.strip(), text))
    return out


def _tight_pull() -> str:
    """Blocking pull with tight budgets (4 s lock + 10 s net <= 22 s subprocess)."""
    try:
        env = _child_env(
            VAULT_PUSH_LOCK_WAIT=str(PULL_LOCK_WAIT_S),
            VAULT_PUSH_NET_TIMEOUT=str(PULL_NET_TIMEOUT_S),
        )
        p = subprocess.run(
            [PY, str(TOOLS / "vault_push.py"), "--pull-only"],
            cwd=str(VAULT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PULL_SUBPROC_TIMEOUT_S,
        )
        out = [ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip()]
        msg = out[-1].replace("vault-push: ", "") if out else f"exit {p.returncode}, no output"
        if "lock" in msg.lower() and "skip" in msg.lower():
            return "**Pull at start:** ⚠️ pull skipped (lock held)"
    except subprocess.TimeoutExpired:
        msg = f"timed out after {PULL_SUBPROC_TIMEOUT_S}s (remote slow or unreachable)"
    except Exception as e:
        _log_error("pull", e)
        msg = f"could not run ({type(e).__name__})"
    warn = "" if msg.startswith("pull:") else "⚠️ "
    return f"**Pull at start:** {warn}{msg}"


def _cached_health_line() -> str:
    hp = VAULT / "Reviews" / "Vault Health.md"
    if not hp.is_file():
        return ""
    try:
        text = hp.read_text(encoding="utf-8", errors="replace")
        m_gen = re.search(r"\*Generated ([^*]+) by", text)
        gen = m_gen.group(1).strip() if m_gen else "unknown time"
        m_state = re.search(r"\*(state: [^*]+)\*", text)
        st = f" · {m_state.group(1)}" if m_state else ""
        return f"**Vault health (cached {gen}):** [[Vault Health]]{st}"
    except Exception as e:
        _log_error("health_read", e)
        return ""


def _cached_state_block() -> str:
    """Read-only fold of State/facts.jsonl when State/entities.json exists (no probes)."""
    if not (VAULT / "State" / "entities.json").exists():
        return ""
    try:
        p = subprocess.run(
            [PY, str(TOOLS / "state.py"), "show", "--hot", "--opener"],
            cwd=str(VAULT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=STATE_SHOW_TIMEOUT_S,
            env=_child_env(),
        )
        if p.returncode != 0:
            err = [ln for ln in (p.stderr or "").splitlines() if ln.strip()]
            return (
                f"**State:** ⚠️ ledger unreadable (exit {p.returncode}): "
                f"{err[-1][:180] if err else 'no output'} — state answers are unverified"
            )
        raw = (p.stdout or "").strip()
        if not raw:
            return ""
        return compact_state_block(raw)
    except Exception as e:
        _log_error("state_show", e)
        return f"**State:** ⚠️ ledger unavailable ({type(e).__name__})"


def _expand_rules_includes(path: Path, seen: set[Path] | None = None) -> str:
    """Expand `@[label](path)` includes relative to each rule file (cycle-guarded)."""
    resolved = path.resolve()
    visited = set() if seen is None else set(seen)
    if resolved in visited:
        return ""
    visited.add(resolved)
    text = resolved.read_text(encoding="utf-8", errors="replace")

    def _sub(match: re.Match) -> str:
        rel = match.group(1).strip()
        if not rel or "://" in rel:
            return match.group(0)
        target = (resolved.parent / rel).resolve()
        if target.is_file():
            return _expand_rules_includes(target, visited)
        return match.group(0)

    return _MD_INCLUDE_RE.sub(_sub, text)


def measure_expanded_rules_bytes(path: Path) -> int:
    """Return UTF-8 byte length of a rule file after expanding `@[label](path)` includes."""
    return len(_expand_rules_includes(path).encode("utf-8"))


def gemini_rules_warning_line(
    vault_root: Path = VAULT,
    *,
    warn_bytes: int = GEMINI_RULES_WARN_BYTES,
    cap_bytes: int = GEMINI_RULES_CAP_BYTES,
) -> str:
    """Warn in the AGY opener when expanded AGENTS.md or GEMINI.md approaches or exceeds AGY's 24 KB per-file cap."""
    warnings: list[str] = []
    for name in ("AGENTS.md", "GEMINI.md"):
        rp = vault_root / name
        if not rp.is_file():
            continue
        try:
            size_b = measure_expanded_rules_bytes(rp)
        except Exception as e:
            _log_error("gemini_rules_size", e)
            continue
        if size_b > cap_bytes:
            warnings.append(
                f"`{name}` {size_b:,} B exceeds Antigravity's {cap_bytes:,} B cap "
                f"(+{size_b - cap_bytes:,} B will be truncated from its tail)"
            )
        elif size_b >= warn_bytes:
            warnings.append(
                f"`{name}` {size_b:,} B / {cap_bytes:,} B cap "
                f"({cap_bytes - size_b:,} B headroom before its tail is truncated)"
            )
    if not warnings:
        return ""
    return "**AGY rules size:** ⚠️ " + "; ".join(warnings)


def _hook_file_line() -> str:
    """Warn when `.agents/hooks.json` differs from its reviewed copy (`agy_hooks_guard.py`)."""
    import agy_hooks_guard

    return agy_hooks_guard.opener_line(VAULT)


def _recorder_line() -> str:
    """Surface AGY recorder freshness + any recent hook error."""
    parts: list[str] = []
    if RECORDER_STATUS.is_file():
        try:
            d = json.loads(RECORDER_STATUS.read_text(encoding="utf-8"))
            dt = datetime.fromisoformat(d["updated"])
            note = d.get("note", "?")
            parts.append(f"last note written {_age(dt)} (`{note}`)")
        except Exception as e:
            parts.append(f"⚠️ unreadable status ({type(e).__name__})")
    else:
        parts.append("no AGY note recorded yet")

    log_path = _resolve_error_log()
    if log_path.is_file():
        try:
            st = log_path.stat()
            if time.time() - st.st_mtime < 86400 and st.st_size > 0:
                lines = [
                    ln.strip()
                    for ln in log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                    if ln.strip()
                ]
                if lines:
                    parts.append(f"⚠️ recent error: `{lines[-1][:140]}`")
        except Exception:
            pass
    return "**AGY recorder:** " + " · ".join(parts)


def _run_blocking_briefing(timeout_s: int = BRIEFING_TIMEOUT_S) -> str:
    """Run briefing.py synchronously before turn 1 (relies on briefing.py's atomic save)."""
    try:
        p = subprocess.run(
            [PY, str(TOOLS / "briefing.py")],
            cwd=str(VAULT),
            env=_child_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        if p.returncode != 0:
            err = [ln.strip() for ln in (p.stderr or "").splitlines() if ln.strip()]
            detail = err[-1][:140] if err else f"exit {p.returncode}"
            _log_error("briefing", f"rc={p.returncode}: {detail}")
            return f"**Briefing:** ⚠️ `briefing.py` failed ({detail}); daily note unchanged"
        return ""
    except subprocess.TimeoutExpired:
        _log_error("briefing", f"timed out after {timeout_s}s")
        return (
            f"**Briefing:** ⚠️ `briefing.py` timed out after {timeout_s}s "
            "(daily note left untouched; run `python3 tools/briefing.py` if needed)"
        )
    except Exception as e:
        _log_error("briefing", e)
        return f"**Briefing:** ⚠️ `briefing.py` error ({type(e).__name__})"


_REFRESH_RUNNER = r"""
import os, sys, subprocess, time
from pathlib import Path
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="backslashreplace")
    except Exception:
        pass
vault, tools = Path(sys.argv[1]), Path(sys.argv[2])
run_probe = sys.argv[3] == "1" if len(sys.argv) > 3 else False
py = sys.executable or "python3"
env = {**os.environ, "CLAUDE_BRAIN_NO_HOOK": "1", "PALIMPSEST_NO_HOOK": "1"}
print(f"=== agy-start-refresh {time.strftime('%Y-%m-%d %H:%M:%S')} ===", flush=True)
steps = []
if run_probe:
    steps.append(("state probe", [py, str(tools / "state.py"), "probe"], 75))
steps.append(("maintenance", [py, str(tools / "maintenance.py")], 90))
for label, cmd, tmo in steps:
    try:
        r = subprocess.run(cmd, cwd=str(vault), env=env, stdout=sys.stdout, stderr=sys.stderr, timeout=tmo)
        print(f"--- {label}: rc={r.returncode}", flush=True)
    except Exception as e:
        print(f"--- {label}: ERROR {type(e).__name__}: {e}", flush=True)
"""


def _check_and_touch_stamp(stamp_path: Path, debounce_s: float) -> bool:
    now = time.time()
    try:
        if now - stamp_path.stat().st_mtime < debounce_s:
            return False
    except FileNotFoundError:
        pass
    stamp_path.touch()
    return True


def _claim_slot_lockfile(
    lock_path: Path,
    stamp_path: Path,
    *,
    debounce_s: float = REFRESH_DEBOUNCE_S,
    stale_s: float = LOCK_STALE_S,
) -> bool:
    """Atomic O_CREAT|O_EXCL lockfile with stale-lock reclaim (Windows / non-fcntl fallback)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        st = lock_path.stat()
        if time.time() - st.st_mtime > stale_s:
            try:
                lock_path.unlink()
            except OSError:
                pass
    except FileNotFoundError:
        pass

    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False

    try:
        try:
            os.write(fd, f"pid {os.getpid()} at {int(time.time())}\n".encode("ascii"))
        finally:
            os.close(fd)
        return _check_and_touch_stamp(stamp_path, debounce_s)
    finally:
        try:
            lock_path.unlink()
        except OSError:
            pass


def _claim_refresh_slot(
    lock_path: Path = START_LOCK,
    stamp_path: Path = START_STAMP,
    *,
    debounce_s: float = REFRESH_DEBOUNCE_S,
    stale_s: float = LOCK_STALE_S,
    use_fcntl: bool | None = None,
) -> bool:
    """Atomically claim the debounce slot so near-simultaneous starts do not stampede.

    Uses `fcntl.flock` on POSIX and an atomic `O_CREAT | O_EXCL` lockfile with stale-lock
    reclaim on Windows (or whenever `fcntl` is unavailable).
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    posix_flock = (fcntl is not None) if use_fcntl is None else (bool(use_fcntl) and fcntl is not None)
    if not posix_flock:
        return _claim_slot_lockfile(lock_path, stamp_path, debounce_s=debounce_s, stale_s=stale_s)
    with lock_path.open("a+", encoding="utf-8") as lfh:
        try:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        try:
            return _check_and_touch_stamp(stamp_path, debounce_s)
        finally:
            try:
                fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


def _spawn_detached_refresh(*, run_state_probe: bool = False) -> bool:
    """Spawn debounced detached `maintenance.py` (and `state.py probe` if enabled)."""
    try:
        if not _claim_refresh_slot():
            return False
        if REFRESH_LOG.exists() and REFRESH_LOG.stat().st_size > 2_000_000:
            REFRESH_LOG.replace(REFRESH_LOG.with_suffix(".log.1"))
        log = open(REFRESH_LOG, "ab")
        kw: dict = dict(
            cwd=str(VAULT),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=_child_env(),
            close_fds=True,
        )
        if os.name == "nt":
            kw["creationflags"] = (
                subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NEW_PROCESS_GROUP
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            kw["start_new_session"] = True
        subprocess.Popen(
            [PY, "-c", _REFRESH_RUNNER, str(VAULT), str(TOOLS), "1" if run_state_probe else "0"],
            **kw,
        )
        log.close()
        return True
    except Exception as e:
        _log_error("spawn_refresh", e)
        return False


def build_opener_text(
    *,
    today: str,
    health: str,
    status_lines: list[str],
    state_block: str,
    brief: str,
    footer_note: str,
    max_chars: int = MAX_OPENER_CHARS,
) -> str:
    """Assemble and hard-cap the opener text under `max_chars` with explicit truncation notes."""
    head_lines = ([health] if health else []) + [ln for ln in status_lines if ln]
    raw_state = state_block or ""
    state = compact_state_block(raw_state) if raw_state else ""
    cut_state = bool(raw_state) and (
        state != raw_state or "state block capped" in state or " · … (+" in state
    )
    sections = _slim_brief(brief, today)
    dropped: list[str] = []
    cut_brief = False

    def render() -> str:
        note = ""
        if dropped or cut_state or cut_brief:
            what: list[str] = []
            if cut_state:
                what.append("the end of Where things run (run `python3 tools/state.py show --hot --opener`)")
            if cut_brief:
                what.append(f"part of the briefing (in `Daily/{today}.md`)")
            what.extend(f"{t} (in `Daily/{today}.md`)" for t in dropped)
            note = "⚠️ **Opener cut to fit:** left out " + ", ".join(what) + "."
        body = [f"<!-- agy-opener -->\n# 🧠 Brain session — {today}"]
        if note:
            body.append(note)
        body.extend(head_lines)
        if state:
            body.append(state)
        body.extend(f"### {t}\n{x}" for t, x in sections)
        if footer_note:
            body.append(footer_note)
        return "\n\n".join(body)

    # 1. Drop lower-priority briefing sections first.
    for word in DROP_ORDER:
        if _u16_len(render()) <= max_chars:
            break
        hit = [s for s in sections if word in s[0]]
        for s in hit:
            sections.remove(s)
            dropped.append(s[0])

    # 2. Trim or drop any remaining briefing sections (e.g. custom or unheaded briefing text).
    while _u16_len(render()) > max_chars and sections:
        over = _u16_len(render()) - max_chars
        title, text = sections[-1]
        if len(text) > over + 160:
            sections[-1] = (title, text[:len(text) - over - 80].rstrip() + "…")
            cut_brief = True
        else:
            sections.pop()
            dropped.append(title)

    # 3. Trim the state block if still over budget.
    while _u16_len(render()) > max_chars and len(state) > 201:
        cut_state = True
        over = _u16_len(render()) - max_chars
        state = state[:max(200, len(state) - max(200, over))].rstrip() + "…"

    # 4. Final hard backstop so output never exceeds max_chars.
    text = render()
    if _u16_len(text) > max_chars:
        suffix = "\n… (opener truncated to fit)"
        target = max(0, max_chars - _u16_len(suffix))
        while text and _u16_len(text) > target:
            step = max(1, _u16_len(text) - target)
            text = text[:max(0, len(text) - step)]
        text = (text.rstrip() + suffix) if target > 0 else suffix[:max_chars]
    return text


def _build_opener() -> str:
    import config as cfgmod
    import hook_session_start as hss

    if not cfgmod.is_configured():
        return "<!-- agy-opener -->\n" + hss.FIRST_RUN

    cfg = cfgmod.load()
    config_problem = cfgmod.problem()
    today = date.today().isoformat()

    pull = _tight_pull() if cfg["steps"].get("pull") else ""
    briefing_warn = ""
    if not pull or hss.pull_is_ok(pull):
        briefing_warn = _run_blocking_briefing()
    else:
        pull += " · briefing not refreshed (tree may be behind the other machine)"

    brief = ""
    daily = VAULT / "Daily" / f"{today}.md"
    if daily.exists():
        try:
            m = hss.BRIEF_BLOCK.search(daily.read_text(encoding="utf-8", errors="replace"))
            if m:
                brief = m.group(1).strip()
        except Exception as e:
            _log_error("daily_read", e)

    status_lines: list[str] = []
    if config_problem:
        status_lines.append(
            f"**Config:** ⚠️ {config_problem} — running on defaults (pull/push/state OFF)"
        )
    if briefing_warn:
        status_lines.append(briefing_warn)
    for fn in (_hook_file_line, lambda: pull, hss.sync_line, _recorder_line, gemini_rules_warning_line):
        try:
            line = fn()
            if line:
                status_lines.append(line)
        except Exception as e:
            _log_error("status_line", e)

    sb = _cached_state_block()
    run_state_probe = bool(cfg["steps"].get("state"))
    did_pm = _spawn_detached_refresh(run_state_probe=run_state_probe)
    if did_pm:
        note = "state probe + Vault Health refreshing in background" if run_state_probe else "Vault Health refreshing in background"
    else:
        note = "recent background refresh already ran"
    footer = (
        f"*(Antigravity session opener — {note}. Recall from vault notes and cite [[them]]; "
        "capture durable insights and state changes as you go.)*"
    )

    return build_opener_text(
        today=today,
        health=_cached_health_line(),
        status_lines=status_lines,
        state_block=sb,
        brief=brief,
        footer_note=footer,
    )


def main() -> int:
    if _is_disabled():
        print("{}")
        return 0
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        payload = json.loads(raw or "{}")
        if not isinstance(payload, dict):
            payload = {}
    except Exception as e:
        _log_error("stdin_parse", e)
        print("{}")
        return 0

    ok, err_note = _is_top_level_session(payload)
    if not ok:
        if err_note:
            _log_error("subagent_guard", err_note)
        print("{}")
        return 0

    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ctx = _build_opener()
        print(json.dumps({
            "injectSteps": [{
                "systemMessage": {
                    "systemMessage": ctx,
                }
            }]
        }))
    except Exception as e:
        _log_error("main", e)
        print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
