#!/usr/bin/env python3
"""Compare Antigravity's per-machine hook file with the copy the operator reviewed.

`.agents/hooks.json` is gitignored and set per machine, and any Antigravity session can
write it. The reviewed copy, `tools/agy-hooks.reviewed.<platform>.json`, is tracked, so a
change to what was approved shows up in `git diff` and is never swept into an automatic
content commit (`tools` is CODE in `vault_push.py`).

Two callers:
  - `hook_agy_start.py` puts `opener_line()` into the Antigravity session opener. It reads
    two small files and runs no subprocess, adding negligible time to session startup.
  - `maintenance.py` adds `health_token()` to the Vault Health summary line, which every
    Claude Code session opener prints. That path does not depend on `.agents/hooks.json`,
    so it still reports when the SessionStart entry itself has been removed or disabled.

After a legitimate change to the hook file, the operator accepts it in one step:
    cp .agents/hooks.json tools/agy-hooks.reviewed.<platform>.json
and commits the copy. `python3 tools/agy_hooks_guard.py` prints the current verdict.

Nothing here writes a file or logs an error: an absent file is the normal case on a
machine without Antigravity hooks, and the opener replays the error log for 24 hours.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
except Exception:
    pass

TOOLS = Path(__file__).resolve().parent
VAULT = TOOLS.parent

MAX_READ_BYTES = 64 * 1024
# Antigravity also discovers these folders next to `.agents/`.
OTHER_CUSTOMIZATION_DIRS = (".agent", "_agents", "_agent")
_NAME_OK = re.compile(r"[^A-Za-z0-9._-]")


class Verdict(NamedTuple):
    state: str   # ok | absent | missing | drift | unreadable | noref | refbad
    detail: str  # short, sanitised; never file content


def hooks_path(vault: Path = VAULT) -> Path:
    return vault / ".agents" / "hooks.json"


def reference_path(vault: Path = VAULT, platform: str | None = None) -> Path:
    return vault / "tools" / f"agy-hooks.reviewed.{platform or sys.platform}.json"


def kill_file_path(vault: Path = VAULT) -> Path:
    return vault / "tools" / "logs" / "agy-hooks.disabled"


def _rel(p: Path, vault: Path) -> str:
    try:
        return p.relative_to(vault).as_posix()
    except ValueError:
        return p.name


def _read_bounded(p: Path) -> bytes:
    with p.open("rb") as fh:
        data = fh.read(MAX_READ_BYTES + 1)
    if len(data) > MAX_READ_BYTES:
        raise ValueError("larger than 64 KiB")
    return data


def _safe_name(name: object) -> str:
    s = _NAME_OK.sub("?", str(name))[:40]
    return s or "?"


def _names(items: list[str], limit: int = 4) -> str:
    shown = ", ".join(f"`{_safe_name(n)}`" for n in sorted(items)[:limit])
    more = len(items) - limit
    return shown + (f" and {more} more" if more > 0 else "")


def _describe_drift(cur_b: bytes, ref_b: bytes) -> str:
    """Name what differs, by hook name and count only."""
    try:
        cur = json.loads(cur_b.decode("utf-8"))
    except Exception:
        return "it is not valid JSON"
    try:
        ref = json.loads(ref_b.decode("utf-8"))
    except Exception:
        return "the reviewed copy is not valid JSON"
    if not isinstance(cur, dict):
        return "it is not a JSON object"
    if not isinstance(ref, dict):
        return "the reviewed copy is not a JSON object"
    added = [k for k in cur if k not in ref]
    removed = [k for k in ref if k not in cur]
    changed = [k for k in cur if k in ref and cur[k] != ref[k]]
    disabled = [k for k in changed if isinstance(cur[k], dict) and cur[k].get("enabled") is False]
    changed = [k for k in changed if k not in disabled]
    parts = []
    if added:
        parts.append(f"added {_names(added)}")
    if removed:
        parts.append(f"removed {_names(removed)}")
    if disabled:
        parts.append(f"disabled {_names(disabled)}")
    if changed:
        parts.append(f"changed {_names(changed)}")
    return "; ".join(parts) or "same entries, different bytes (formatting or key order)"


def other_hook_files(vault: Path = VAULT) -> list[str]:
    """Hook files in the other customization folders Antigravity also discovers."""
    found = []
    for d in OTHER_CUSTOMIZATION_DIRS:
        try:
            if (vault / d / "hooks.json").exists():
                found.append(f"{d}/hooks.json")
        except Exception:
            pass
    return found


def check(vault: Path = VAULT, platform: str | None = None) -> Verdict:
    v = _check_main(vault, platform)
    others = other_hook_files(vault)
    if not others:
        return v
    extra = f"another hook file exists: {', '.join(f'`{o}`' for o in others)}"
    if v.state in ("ok", "absent"):
        return Verdict("drift", extra)
    return Verdict(v.state, f"{v.detail}; {extra}")


def _check_main(vault: Path, platform: str | None) -> Verdict:
    hp = hooks_path(vault)
    rp = reference_path(vault, platform)
    try:
        if not hp.exists():
            if rp.exists():
                return Verdict(
                    "missing",
                    "`.agents/hooks.json` is missing, so both Antigravity hooks are off, "
                    "though this machine has a reviewed copy",
                )
            return Verdict("absent", "")
        cur_b = _read_bounded(hp)
    except Exception as e:
        return Verdict("unreadable", f"`{_rel(hp, vault)}` could not be read ({type(e).__name__})")
    try:
        if not rp.exists():
            return Verdict("noref", f"there is no reviewed copy for this machine (`{_rel(rp, vault)}`)")
        ref_b = _read_bounded(rp)
    except Exception as e:
        return Verdict("refbad", f"the reviewed copy `{_rel(rp, vault)}` could not be read ({type(e).__name__})")
    if hashlib.sha256(cur_b).digest() == hashlib.sha256(ref_b).digest():
        return Verdict("ok", "")
    return Verdict("drift", _describe_drift(cur_b, ref_b))


def opener_line(vault: Path = VAULT, platform: str | None = None) -> str:
    """One line for the Antigravity opener, or "" when the file matches or is absent."""
    v = check(vault, platform)
    if v.state in ("ok", "absent"):
        return ""
    rp = _rel(reference_path(vault, platform), vault)
    if v.state == "drift":
        what = f"the Antigravity hook setup differs from the reviewed copy `{rp}`: {v.detail}"
    else:
        what = v.detail
    return (
        f"**AGY hook file:** ⚠️ {what}. Tell the operator this at the start of your first reply. "
        "Do not edit, restore or delete either file; the operator decides."
    )


def _reference_uncommitted(vault: Path, rp: Path) -> bool | None:
    """True if the reviewed copy differs from HEAD or is untracked; None if git cannot say."""
    try:
        p = subprocess.run(
            ["git", "--no-optional-locks", "status", "--porcelain", "--", _rel(rp, vault)],
            cwd=str(vault),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if p.returncode != 0:
            return None
        return bool(p.stdout.strip())
    except Exception:
        return None


def health_token(vault: Path = VAULT, platform: str | None = None) -> tuple[str, str]:
    """(summary token, Vault Health section) for maintenance.py. Never raises.

    Both are "" when the state is `absent` (no hook file and no reviewed copy for this
    platform): a machine without Antigravity hooks gets no token and no section.
    """
    try:
        v = check(vault, platform)
        state = v.state
        if state == "absent":
            return "", ""
        notes = []
        if kill_file_path(vault).exists():
            notes.append("off")
        rp = reference_path(vault, platform)
        if rp.exists() and _reference_uncommitted(vault, rp):
            notes.append("ref-uncommitted")
        token = "agy-hooks=" + ",".join([state] + notes)
        meaning = {
            "ok": "matches the reviewed copy",
            "drift": f"the hook setup differs from the reviewed copy: {v.detail}",
            "missing": v.detail,
            "unreadable": v.detail,
            "noref": v.detail,
            "refbad": v.detail,
        }.get(state, state)
        lines = [
            f"- `.agents/hooks.json` {meaning}."
            if state == "ok"
            else f"- {meaning[0].upper()}{meaning[1:]}."
        ]
        if "off" in notes:
            lines.append("- The kill file `tools/logs/agy-hooks.disabled` is present: both hooks are off.")
        if "ref-uncommitted" in notes:
            lines.append(
                f"- The reviewed copy `{_rel(rp, vault)}` has uncommitted changes. "
                "Commit it if you made them; if you did not, find out who did."
            )
        section = (
            "## 🪝 Antigravity hook file\n"
            "> Antigravity's per-machine hook file against the copy the operator reviewed. Accept a change "
            "you made with `cp .agents/hooks.json " + _rel(rp, vault) + "`, then commit the copy.\n"
            + "\n".join(lines) + "\n"
        )
        return token, section
    except Exception as e:
        return f"agy-hooks=error({type(e).__name__})", ""


if __name__ == "__main__":
    token, section = health_token()
    print(token)
    print(section)
