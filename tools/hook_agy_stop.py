#!/usr/bin/env python3
"""Antigravity (`agy`) Stop hook: live-save the current session transcript into the vault.

Thin synchronous hook matching `tools/hook_record.py`:
  - Checks `tools/logs/agy-hooks.disabled` first (immediate off switch taking effect on
    the next call regardless of hook caching; overridable via `AGY_HOOKS_KILL_FILE` for tests).
  - Skips when `CLAUDE_BRAIN_NO_HOOK` or `PALIMPSEST_NO_HOOK` is set.
  - Fails closed when `conversationId` / `rootConversationId` are missing, and quietly skips
    subagents (`conversationId != rootConversationId`).
  - Never falls back to `payload['cwd']` for project labeling (avoids mislabeling from a
    subdirectory); passes `workspacePaths` only so `import_agy` falls back to protobuf
    workspace discovery + cross-folder lookup.
  - Records the transcript ONLY (never pushes; pushing in Palimpsest is opt-in via `sync.py`).
  - Suppresses all helper stdout so stdout is strictly `{}` (AGY protojson).
  - Logs exceptions with rotation to `tools/logs/agy-hook-errors.log` (overridable via
    `AGY_HOOK_ERROR_LOG` for hermetic testing).
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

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
ERROR_LOG = LOGS / "agy-hook-errors.log"
ERROR_LOG_MAX_BYTES = 512 * 1024
KILL_FILE = LOGS / "agy-hooks.disabled"
RECORDER_STATUS = LOGS / "agy-recorder-status.json"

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
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] hook_agy_stop ({where}): {detail.strip()}\n")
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


def _write_recorder_status(note_path: Path, sid: str) -> None:
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        try:
            rel = note_path.relative_to(VAULT).as_posix()
        except ValueError:
            rel = note_path.name
        RECORDER_STATUS.write_text(json.dumps({
            "updated": datetime.now().isoformat(timespec="seconds"),
            "note": rel,
            "sid": sid,
        }, indent=2), encoding="utf-8")
    except Exception as e:
        _log_error("status_write", e)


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

    conv_id = payload["conversationId"].strip()
    tp = payload.get("transcriptPath")
    if not tp:
        print("{}")
        return 0

    # Use workspacePaths only — never fall back to payload['cwd'], which may be a subdirectory.
    raw_ws = payload.get("workspacePaths")
    ws = [str(p) for p in raw_ws if isinstance(p, str) and p.strip()] if isinstance(raw_ws, list) else []

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            import import_agy as ia
            note_written = ia.process_agy_transcript(
                Path(tp),
                conversation_id=conv_id,
                workspace_paths=ws or None,
                error_log=_resolve_error_log(),
            )
            if note_written is not None:
                _write_recorder_status(note_written, conv_id[:8])
        except Exception as e:
            _log_error("import_agy", e)

    print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
