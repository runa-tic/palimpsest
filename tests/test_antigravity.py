"""Hermetic tests for the Antigravity (`agy`) integration in Palimpsest.

Covers:
  1. import_agy.py: JSONL parsing (USER_INPUT, PLANNER_RESPONSE, GENERIC/SYSTEM_SDK skip),
     <USER_REQUEST> extraction, metadata stripping, redaction of body/title/filename
     (including [ ] # ^), project scoping vs --all-projects, idempotent re-import,
     trivial-greeting filename upgrade, AGY_BRAIN_DIR / --brain-dir overrides, and
     cross-platform path/URI parsing.
  2. hook_agy_stop.py: strict `{}` protojson stdout, top-level recording + status receipt,
     fail-closed on missing conversationId/rootConversationId, quiet subagent skip, never
     falling back to payload['cwd'], CLAUDE_BRAIN_NO_HOOK / PALIMPSEST_NO_HOOK,
     AGY_HOOKS_KILL_FILE, AGY_HOOK_ERROR_LOG rotation, and never triggering a git push.
  3. hook_agy_start.py: single protojson output, FIRST_RUN when unconfigured, Config warning
     on unreadable palimpsest.json, bounded opener (<9,500 chars) with briefing + state +
     health + explicit truncation note when cut, optional State/entities.json, drift warning
     on .agents/hooks.json, kill file / subagent / env skips, and direct unit tests of the
     Windows atomic lockfile fallback (non-fcntl path).
  4. agy_hooks_guard.py + maintenance.py: silent when absent; ok/drift/missing/noref/
     unreadable/refbad verdicts and off/ref-uncommitted notes; maintenance.py includes
     agy-hooks=... and its section only when active.
  5. sync.py + setup.py + agy-hooks.example.json: import_agy runs when enabled in
     palimpsest.json and is skipped by default; example config shape is valid.
"""
from __future__ import annotations

import base64
import json
import os
import stat
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

from _util import UTF8_STDIO, Checks, git, make_vault, run, tempdir, write

TERM = "zzqprivateterm"
FAKE_KEY = "AKIA" + "QZXW" * 4


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    drop = {
        "CLAUDE_BRAIN_NO_HOOK",
        "PALIMPSEST_NO_HOOK",
        "AGY_HOOKS_KILL_FILE",
        "AGY_HOOK_ERROR_LOG",
        "AGY_BRAIN_DIR",
    }
    env = {k: v for k, v in os.environ.items() if k not in drop}
    if extra:
        env.update(extra)
    return env


def _run_hook(
    v: Path,
    script: str,
    payload: dict | str,
    *,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    raw = payload.encode("utf-8") if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return subprocess.run(
        [sys.executable, str(v / "tools" / script)],
        cwd=v,
        input=raw,
        capture_output=True,
        env=_clean_env(extra_env),
        timeout=60,
    )


def _pb_field(field_num: int, data: bytes) -> bytes:
    out = bytearray([(field_num << 3) | 2])
    n = len(data)
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    out.extend(data)
    return bytes(out)


def _make_brain_session(
    brain_root: Path,
    conv_id: str,
    rows: list[dict],
    *,
    workspace_uri: str | None = None,
    compact_only: bool = False,
) -> Path:
    bdir = brain_root / conv_id
    logs_dir = bdir / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    fname = "transcript.jsonl" if compact_only else "transcript_full.jsonl"
    tr = logs_dir / fname
    tr.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    if workspace_uri:
        msg_dir = bdir / ".system_generated" / "messages"
        msg_dir.mkdir(parents=True, exist_ok=True)
        # Nested protobuf bytes carrying a file:// URI (mirrors Antigravity stepPayload wire format).
        nested = _pb_field(2, _pb_field(1, workspace_uri.encode("utf-8")))
        msg = {"sender": "user", "stepPayload": base64.b64encode(nested).decode("ascii")}
        (msg_dir / "001.json").write_text(json.dumps(msg), encoding="utf-8")
    return tr


def _sample_rows(user_text: str, reply_text: str = "Here is the answer.", *, model: str = "gemini-3-pro") -> list[dict]:
    return [
        {
            "step_index": 0,
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM_SDK",
            "created_at": "2026-12-20T09:00:00Z",
            "content": "<!-- agy-opener -->\n# Brain session",
        },
        {
            "step_index": 1,
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "created_at": "2026-12-20T09:00:01Z",
            "content": (
                "<ADDITIONAL_METADATA>secret workspace dump</ADDITIONAL_METADATA>\n"
                "<USER_SETTINGS_CHANGE>mode=fast</USER_SETTINGS_CHANGE>\n"
                f"<USER_REQUEST>\n{user_text}\n</USER_REQUEST>"
            ),
        },
        {
            "step_index": 2,
            "type": "GENERIC",
            "source": "TOOL",
            "created_at": "2026-12-20T09:00:02Z",
            "content": "huge raw tool stdout that must be skipped",
        },
        {
            "step_index": 3,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "model": model,
            "created_at": "2026-12-20T09:00:05Z",
            "content": reply_text,
            "thinking": "internal step-by-step reasoning",
            "tool_calls": [{"name": "read_file"}],
        },
    ]


# ---------- 1. import_agy.py ----------

def check_import_agy(c: Checks) -> None:
    v = make_vault()
    write(v, "tools/.redact_terms.txt", TERM + "\n")
    brain_root = tempdir("palimpsest-agy-brain-")

    # Basic parsing + <USER_REQUEST> extraction + metadata stripping + redaction + [ ] # ^ stripping.
    rows = _sample_rows(
        f"Investigate [{TERM}] #191 ^blk and [4295] with {FAKE_KEY} today",
        reply_text=f"Scrubbed body mention of {TERM} and {FAKE_KEY}.",
    )
    tr = _make_brain_session(brain_root, "aaaa1111-0000-0000-0000-000000000001", rows)
    r = run(v, "import_agy.py", "file", str(tr), "--workspace", str(v), env=_clean_env())
    notes = list((v / "40 Resources" / "Claude Conversations" / "Antigravity").rglob("*(aaaa1111).md"))
    c.ok(r.returncode == 0 and len(notes) == 1, "import_agy file: imports JSONL transcript", r.stdout + r.stderr)
    if notes:
        n = notes[0]
        body = n.read_text(encoding="utf-8")
        c.ok(
            "secret workspace dump" not in body
            and "mode=fast" not in body
            and "huge raw tool stdout" not in body
            and "<!-- agy-opener" not in body
            and "### 🧑 **Me**" in body
            and "### 🤖 **Antigravity**" in body
            and "source: antigravity" in body,
            "import_agy: extracts <USER_REQUEST>, strips metadata/GENERIC/opener, keeps turn format",
            body[:400],
        )
        c.ok(
            TERM not in n.name
            and FAKE_KEY not in n.name
            and TERM not in body
            and FAKE_KEY not in body
            and "[redacted]" in body,
            "import_agy: redacts deny-listed terms and credentials in both filename and body",
            f"name={n.name!r}\nbody={body[:300]!r}",
        )
        c.ok(
            not any(ch in n.name for ch in "[]#^"),
            "import_agy: strips [ ] # ^ from generated filename so wikilinks stay valid",
            n.name,
        )

        # Idempotent re-import leaves mtime untouched when content is unchanged.
        old_mtime = n.stat().st_mtime - 60
        os.utime(n, (old_mtime, old_mtime))
        r2 = run(v, "import_agy.py", "file", str(tr), "--workspace", str(v), env=_clean_env())
        c.ok(
            r2.returncode == 0 and abs(n.stat().st_mtime - old_mtime) < 1.0,
            "import_agy: idempotent re-import does not rewrite unchanged note",
            f"before={old_mtime} after={n.stat().st_mtime} out={r2.stdout}",
        )

    # Trivial greeting on turn 1 delays write; substantive turn 2 upgrades to a durable filename.
    v_greet = make_vault()
    tr_greet = _make_brain_session(
        brain_root,
        "bbbb2222-0000-0000-0000-000000000002",
        _sample_rows("hi", "Hello! How can I help?"),
    )
    r_g1 = run(v_greet, "import_agy.py", "file", str(tr_greet), "--workspace", str(v_greet), env=_clean_env())
    g1_notes = list((v_greet / "40 Resources" / "Claude Conversations").rglob("*(bbbb2222).md"))
    c.ok(
        r_g1.returncode == 0 and len(g1_notes) == 0 and "skipped" in r_g1.stdout,
        "import_agy: trivial turn-1 greeting delays first write instead of freezing filename",
        f"stdout={r_g1.stdout!r} notes={g1_notes}",
    )
    rows_turn2 = _sample_rows("hi", "Hello! How can I help?") + [
        {
            "step_index": 4,
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "created_at": "2026-12-20T09:01:00Z",
            "content": "<USER_REQUEST>Debug the sync pipeline lockfile behavior on Windows</USER_REQUEST>",
        },
        {
            "step_index": 5,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "created_at": "2026-12-20T09:01:05Z",
            "content": "Let us inspect the atomic lock helper.",
        },
    ]
    tr_greet.write_text("\n".join(json.dumps(r) for r in rows_turn2) + "\n", encoding="utf-8")
    r_g2 = run(v_greet, "import_agy.py", "file", str(tr_greet), "--workspace", str(v_greet), env=_clean_env())
    g2_notes = list((v_greet / "40 Resources" / "Claude Conversations").rglob("*(bbbb2222).md"))
    c.ok(
        r_g2.returncode == 0 and len(g2_notes) == 1 and "Debug the sync pipeline" in g2_notes[0].name,
        "import_agy: turn-2 substantive prompt writes note with durable filename",
        f"notes={[p.name for p in g2_notes]} stdout={r_g2.stdout!r}",
    )

    # Project scoping in `all` vs `--all-projects`, plus AGY_BRAIN_DIR env override.
    v_scope = make_vault()
    other_proj = tempdir("palimpsest-other-proj-")
    brain_scope = tempdir("palimpsest-agy-scope-")
    _make_brain_session(
        brain_scope,
        "cccc3333-0000-0000-0000-000000000003",
        _sample_rows("Vault-scoped conversation about atomic notes"),
        workspace_uri=v_scope.resolve().as_uri(),
    )
    _make_brain_session(
        brain_scope,
        "dddd4444-0000-0000-0000-000000000004",
        _sample_rows("Unrelated project conversation that should stay out"),
        workspace_uri=other_proj.resolve().as_uri(),
    )
    _make_brain_session(
        brain_scope,
        "eeee5555-0000-0000-0000-000000000005",
        _sample_rows("No workspace metadata at all in this session"),
        workspace_uri=None,
    )

    r_env = run(v_scope, "import_agy.py", "all", env=_clean_env({"AGY_BRAIN_DIR": str(brain_scope)}))
    scoped_notes = sorted(p.name for p in (v_scope / "40 Resources" / "Claude Conversations").rglob("*.md"))
    c.ok(
        r_env.returncode == 0
        and len(scoped_notes) == 1
        and "(cccc3333)" in scoped_notes[0]
        and "this vault only" in r_env.stdout,
        "import_agy all: AGY_BRAIN_DIR override works and default scope imports only this vault",
        f"rc={r_env.returncode} notes={scoped_notes} stdout={r_env.stdout!r}",
    )

    r_all = run(
        v_scope,
        "import_agy.py",
        "all",
        "--brain-dir",
        str(brain_scope),
        "--all-projects",
        env=_clean_env(),
    )
    all_notes = sorted(p.name for p in (v_scope / "40 Resources" / "Claude Conversations").rglob("*.md"))
    c.ok(
        r_all.returncode == 0
        and len(all_notes) == 3
        and any("(dddd4444)" in n for n in all_notes)
        and any("(eeee5555)" in n for n in all_notes),
        "import_agy all --all-projects: widens to every project in --brain-dir",
        f"rc={r_all.returncode} notes={all_notes} stdout={r_all.stdout!r}",
    )

    # Cross-platform URI / path helpers (Windows drive URI + Windows path basename on any OS).
    probe = UTF8_STDIO + (
        "import json, sys\n"
        "sys.path.insert(0, 'tools')\n"
        "import import_agy as ia\n"
        "out = {\n"
        "  'win_uri': ia._uri_to_path_str('file:///C:/Projects/demo-vault'),\n"
        "  'win_enc': ia._uri_to_path_str('file:///c%3A/Projects/my%20vault'),\n"
        "  'win_base': ia._path_basename('C:\\\\Projects\\\\demo-vault\\\\'),\n"
        "  'posix_base': ia._path_basename('/opt/work/demo-vault/'),\n"
        "  'drive_only': ia._path_basename('C:\\\\'),\n"
        "}\n"
        "print(json.dumps(out))\n"
    )
    rp = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=v_scope,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    parsed = json.loads(rp.stdout) if rp.returncode == 0 and rp.stdout.strip() else {}
    c.ok(
        parsed == {
            "win_uri": "C:/Projects/demo-vault",
            "win_enc": "c:/Projects/my vault",
            "win_base": "demo-vault",
            "posix_base": "demo-vault",
            "drive_only": "",
        },
        "import_agy: cross-platform URI and path basename helpers handle Windows and POSIX paths",
        f"rc={rp.returncode} got={parsed!r} err={rp.stderr}",
    )


# ---------- 2. hook_agy_stop.py ----------

def check_hook_agy_stop(c: Checks) -> None:
    v = make_vault()
    # Set up a bare remote + push_remote + steps.push=True to prove hook_agy_stop NEVER pushes.
    remote = tempdir("palimpsest-agy-remote-") / "vault.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    git(v, "remote", "add", "backup", str(remote))
    write(v, "palimpsest.json", json.dumps({"version": 1, "push_remote": "backup", "steps": {"push": True}}))
    write(v, "10 Notes/seed.md", "# Seed\n")
    git(v, "add", "10 Notes/seed.md")
    git(v, "commit", "-q", "-m", "seed")
    head_before = git(v, "rev-parse", "HEAD").stdout.strip()

    brain_root = tempdir("palimpsest-agy-stop-brain-")
    tr = _make_brain_session(
        brain_root,
        "1111aaaa-0000-0000-0000-000000000001",
        _sample_rows("Explain how the stop hook keeps stdout clean"),
    )
    err_log = v / "tools" / "logs" / "custom-stop-errors.log"
    payload = {
        "conversationId": "1111aaaa-0000-0000-0000-000000000001",
        "rootConversationId": "1111aaaa-0000-0000-0000-000000000001",
        "transcriptPath": str(tr),
        "workspacePaths": [str(v)],
        "cwd": str(v / "some-wrong-subdir"),
    }
    r = _run_hook(v, "hook_agy_stop.py", payload, extra_env={"AGY_HOOK_ERROR_LOG": str(err_log)})
    stdout = r.stdout.decode("utf-8", "replace").strip()
    notes = list((v / "40 Resources" / "Claude Conversations" / "Antigravity").rglob("*(1111aaaa).md"))
    status_file = v / "tools" / "logs" / "agy-recorder-status.json"
    status_data = json.loads(status_file.read_text(encoding="utf-8")) if status_file.exists() else {}
    remote_refs = subprocess.run(
        ["git", "--git-dir", str(remote), "for-each-ref"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()
    head_after = git(v, "rev-parse", "HEAD").stdout.strip()
    c.ok(
        r.returncode == 0
        and stdout == "{}"
        and len(notes) == 1
        and notes[0].parent.name == v.name
        and status_data.get("sid") == "1111aaaa",
        "hook_agy_stop: records top-level session, writes status receipt, emits strictly `{}`",
        f"rc={r.returncode} stdout={stdout!r} notes={notes} status={status_data}",
    )
    c.ok(
        remote_refs == "" and head_after == head_before,
        "hook_agy_stop: never commits or pushes to git remote",
        f"remote_refs={remote_refs!r} head_before={head_before} head_after={head_after}",
    )

    # Never falls back to payload['cwd'] when workspacePaths is absent.
    tr_nocwd = _make_brain_session(
        brain_root,
        "2222bbbb-0000-0000-0000-000000000002",
        _sample_rows("Check that cwd is never used as project label"),
    )
    r_cwd = _run_hook(
        v,
        "hook_agy_stop.py",
        {
            "conversationId": "2222bbbb-0000-0000-0000-000000000002",
            "rootConversationId": "2222bbbb-0000-0000-0000-000000000002",
            "transcriptPath": str(tr_nocwd),
            "cwd": str(v / "do-not-use-this-subdir"),
        },
        extra_env={"AGY_HOOK_ERROR_LOG": str(err_log)},
    )
    cwd_notes = list((v / "40 Resources" / "Claude Conversations" / "Antigravity").rglob("*(2222bbbb).md"))
    c.ok(
        r_cwd.returncode == 0
        and r_cwd.stdout.decode("utf-8").strip() == "{}"
        and len(cwd_notes) == 1
        and cwd_notes[0].parent.name == "cli",
        "hook_agy_stop: never falls back to payload['cwd'] for project folder",
        f"notes={cwd_notes}",
    )

    # Subagent quiet skip: conv != root writes no note and logs no error.
    tr_sub = _make_brain_session(
        brain_root,
        "3333cccc-0000-0000-0000-000000000003",
        _sample_rows("Subagent turn that must be skipped quietly"),
    )
    err_sub = v / "tools" / "logs" / "subagent-errors.log"
    r_sub = _run_hook(
        v,
        "hook_agy_stop.py",
        {
            "conversationId": "3333cccc-0000-0000-0000-000000000003",
            "rootConversationId": "1111aaaa-0000-0000-0000-000000000001",
            "transcriptPath": str(tr_sub),
            "workspacePaths": [str(v)],
        },
        extra_env={"AGY_HOOK_ERROR_LOG": str(err_sub)},
    )
    sub_notes = list((v / "40 Resources" / "Claude Conversations" / "Antigravity").rglob("*(3333cccc).md"))
    c.ok(
        r_sub.returncode == 0
        and r_sub.stdout.decode("utf-8").strip() == "{}"
        and len(sub_notes) == 0
        and not err_sub.exists(),
        "hook_agy_stop: subagent (conv != root) quietly skips with `{}` and no error log",
        f"notes={sub_notes} err_exists={err_sub.exists()}",
    )

    # Fail-closed on missing conversationId/rootConversationId -> logs error, writes no note.
    err_miss = v / "tools" / "logs" / "missing-id-errors.log"
    r_miss = _run_hook(
        v,
        "hook_agy_stop.py",
        {"conversationId": "4444dddd-0000-0000-0000-000000000004", "transcriptPath": str(tr_sub)},
        extra_env={"AGY_HOOK_ERROR_LOG": str(err_miss)},
    )
    miss_notes = list((v / "40 Resources" / "Claude Conversations" / "Antigravity").rglob("*(4444dddd).md"))
    c.ok(
        r_miss.returncode == 0
        and r_miss.stdout.decode("utf-8").strip() == "{}"
        and len(miss_notes) == 0
        and err_miss.exists()
        and "missing conversationId/rootConversationId" in err_miss.read_text(encoding="utf-8"),
        "hook_agy_stop: fails closed on missing rootConversationId and logs to AGY_HOOK_ERROR_LOG",
        f"notes={miss_notes} err={err_miss.read_text(encoding='utf-8') if err_miss.exists() else None!r}",
    )

    # Env guards (CLAUDE_BRAIN_NO_HOOK, PALIMPSEST_NO_HOOK) and kill file (AGY_HOOKS_KILL_FILE).
    tr_skip = _make_brain_session(
        brain_root,
        "5555eeee-0000-0000-0000-000000000005",
        _sample_rows("Session blocked by env guard or kill file"),
    )
    skip_payload = {
        "conversationId": "5555eeee-0000-0000-0000-000000000005",
        "rootConversationId": "5555eeee-0000-0000-0000-000000000005",
        "transcriptPath": str(tr_skip),
        "workspacePaths": [str(v)],
    }
    kill_path = v / "tools" / "logs" / "test-kill.disabled"
    kill_path.parent.mkdir(parents=True, exist_ok=True)
    kill_path.write_text("off\n", encoding="utf-8")
    for label, extra in (
        ("CLAUDE_BRAIN_NO_HOOK", {"CLAUDE_BRAIN_NO_HOOK": "1"}),
        ("PALIMPSEST_NO_HOOK", {"PALIMPSEST_NO_HOOK": "1"}),
        ("AGY_HOOKS_KILL_FILE", {"AGY_HOOKS_KILL_FILE": str(kill_path)}),
    ):
        rs = _run_hook(v, "hook_agy_stop.py", skip_payload, extra_env=extra)
        hit = list((v / "40 Resources" / "Claude Conversations" / "Antigravity").rglob("*(5555eeee).md"))
        c.ok(
            rs.returncode == 0 and rs.stdout.decode("utf-8").strip() == "{}" and not hit,
            f"hook_agy_stop: {label} skips recording and outputs `{{}}`",
            f"rc={rs.returncode} out={rs.stdout!r} hit={hit}",
        )

    # Error log rotation at > 512 KiB.
    rot_log = v / "tools" / "logs" / "rotate-test.log"
    rot_log.write_bytes(b"x" * (512 * 1024 + 64))
    r_rot = _run_hook(v, "hook_agy_stop.py", "{not valid json", extra_env={"AGY_HOOK_ERROR_LOG": str(rot_log)})
    rot_backup = rot_log.with_suffix(".log.1")
    c.ok(
        r_rot.returncode == 0
        and r_rot.stdout.decode("utf-8").strip() == "{}"
        and rot_backup.exists()
        and rot_backup.stat().st_size > 512 * 1024
        and rot_log.exists()
        and rot_log.stat().st_size < 4096
        and "stdin_parse" in rot_log.read_text(encoding="utf-8"),
        "hook_agy_stop: rotates AGY_HOOK_ERROR_LOG to .log.1 past 512 KiB",
        f"backup={rot_backup.exists()} size={rot_log.stat().st_size if rot_log.exists() else -1}",
    )


# ---------- 3. hook_agy_start.py ----------

def _parse_start_msg(r: subprocess.CompletedProcess) -> tuple[dict | None, str]:
    raw = r.stdout.decode("utf-8", "replace").strip()
    try:
        obj = json.loads(raw)
    except Exception:
        return None, ""
    if not isinstance(obj, dict):
        return None, ""
    steps = obj.get("injectSteps") or []
    if steps and isinstance(steps, list):
        msg = steps[0].get("systemMessage", {}).get("systemMessage", "")
        return obj, msg if isinstance(msg, str) else ""
    return obj, ""


def check_hook_agy_start(c: Checks) -> None:
    top_payload = {
        "conversationId": "9999aaaa-0000-0000-0000-000000000009",
        "rootConversationId": "9999aaaa-0000-0000-0000-000000000009",
    }

    # Unconfigured vault -> emits FIRST_RUN in valid AGY protojson format.
    v_new = make_vault()
    r0 = _run_hook(v_new, "hook_agy_start.py", top_payload)
    obj0, msg0 = _parse_start_msg(r0)
    c.ok(
        r0.returncode == 0
        and obj0 is not None
        and "first run" in msg0.lower()
        and "SETUP.md" in msg0
        and "<!-- agy-opener -->" in msg0,
        "hook_agy_start: unconfigured vault emits FIRST_RUN in AGY protojson",
        f"rc={r0.returncode} stdout={r0.stdout.decode('utf-8', 'replace')[:300]!r}",
    )

    # Unreadable palimpsest.json -> still emits valid protojson with Config warning.
    v_bad = make_vault()
    # Pre-touch stamp so detached refresh debounces cleanly in this sub-test.
    write(v_bad, "tools/logs/agy_start_stamp", "")
    write(v_bad, "palimpsest.json", '{"steps": {"pull": false},}\n')
    r_bad = _run_hook(v_bad, "hook_agy_start.py", top_payload)
    obj_bad, msg_bad = _parse_start_msg(r_bad)
    c.ok(
        r_bad.returncode == 0
        and obj_bad is not None
        and "**Config:**" in msg_bad
        and "palimpsest.json" in msg_bad
        and "Brain session" in msg_bad,
        "hook_agy_start: surfaces Config warning on unreadable palimpsest.json",
        f"rc={r_bad.returncode} msg={msg_bad[:400]!r}",
    )

    # Configured vault WITHOUT State/entities.json: no State warning, does not create State/,
    # and refreshes briefing.py when pull is off.
    v_nostate = make_vault()
    write(v_nostate, "tools/logs/agy_start_stamp", "")
    write(v_nostate, "palimpsest.json", json.dumps({"version": 1, "steps": {"pull": False, "state": False}}))
    r_ns = _run_hook(v_nostate, "hook_agy_start.py", top_payload)
    obj_ns, msg_ns = _parse_start_msg(r_ns)
    today_str = date.today().isoformat()
    c.ok(
        r_ns.returncode == 0
        and obj_ns is not None
        and "**State:**" not in msg_ns
        and not (v_nostate / "State").exists()
        and (v_nostate / "Daily" / f"{today_str}.md").exists(),
        "hook_agy_start: skips state.py when State/entities.json is absent and refreshes briefing when pull is off",
        f"rc={r_ns.returncode} state_exists={(v_nostate / 'State').exists()} msg={msg_ns[:300]!r}",
    )

    # Configured vault with pull=True pointing at a missing remote -> pull fails, briefing NOT refreshed.
    v_pullfail = make_vault()
    write(v_pullfail, "tools/logs/agy_start_stamp", "")
    write(
        v_pullfail,
        "palimpsest.json",
        json.dumps({"version": 1, "push_remote": "nonexistent", "steps": {"pull": True, "state": False}}),
    )
    r_pf = _run_hook(v_pullfail, "hook_agy_start.py", top_payload)
    obj_pf, msg_pf = _parse_start_msg(r_pf)
    c.ok(
        r_pf.returncode == 0
        and obj_pf is not None
        and "briefing not refreshed" in msg_pf
        and not (v_pullfail / "Daily" / f"{today_str}.md").exists(),
        "hook_agy_start: failed pull skips briefing refresh and reports warning",
        f"rc={r_pf.returncode} msg={msg_pf[:400]!r}",
    )

    # Configured vault with briefing + state + cached health + hooks drift warning.
    v = make_vault()
    write(v, "tools/logs/agy_start_stamp", "")
    write(v, "palimpsest.json", json.dumps({"version": 1, "steps": {"pull": False, "state": False}}))
    write(v, "Reviews/Vault Health.md", "# Vault Health\n*Generated 2026-12-28 08:00 by `tools/maintenance.py`.*\n")
    # Register a hot entity in State ledger.
    run(v, "state.py", "register", "demo-svc", "--kind", "service", "--hot")
    run(v, "state.py", "add", "demo-svc", "status", "healthy", "--source", "[[Ops]]")
    # Add drifted .agents/hooks.json vs reviewed copy.
    ref_rel = f"tools/agy-hooks.reviewed.{sys.platform}.json"
    write(v, ref_rel, json.dumps({"vault-stop-record": {"Stop": []}}, indent=2) + "\n")
    write(v, ".agents/hooks.json", json.dumps({"vault-stop-record": {"Stop": []}, "extra-hook": {"Stop": []}}, indent=2) + "\n")

    r_ok = _run_hook(v, "hook_agy_start.py", top_payload)
    obj_ok, msg_ok = _parse_start_msg(r_ok)
    c.ok(
        r_ok.returncode == 0
        and obj_ok is not None
        and "Brain session" in msg_ok
        and "[[Vault Health]]" in msg_ok
        and "demo-svc" in msg_ok
        and "**AGY hook file:**" in msg_ok
        and "extra-hook" in msg_ok
        and len(msg_ok) <= 9500,
        "hook_agy_start: includes briefing, state, cached health, and hooks drift warning",
        f"rc={r_ok.returncode} len={len(msg_ok)} msg={msg_ok[:600]!r}",
    )

    # Bounded opener (<9,500 chars) with explicit truncation notice when briefing + state are huge.
    v_big = make_vault()
    write(v_big, "tools/logs/agy_start_stamp", "")
    write(v_big, "palimpsest.json", json.dumps({"version": 1, "steps": {"pull": False, "state": False}}))
    # Stub briefing.py to keep our huge Daily/<today>.md intact.
    write(v_big, "tools/briefing.py", "print('stub')\n")
    today = date.today().isoformat()
    many_tasks = "\n".join(f"- [ ] Task number {i}: " + ("detail " * 25) for i in range(60))
    huge_projects = "\n".join(f"- [[Project {i}]] — " + ("milestone " * 20) for i in range(40))
    huge_note = "Paragraph of note of the day. " * 200
    huge_daily = (
        "<!-- briefing:start -->\n"
        "### ↩️ Rolled-over tasks\n" + many_tasks + "\n\n"
        "### 🚧 Active projects\n" + huge_projects + "\n\n"
        "### 🎲 Note of the day\n" + huge_note + "\n"
        "<!-- briefing:end -->\n"
    )
    write(v_big, f"Daily/{today}.md", huge_daily)
    run(v_big, "state.py", "register", "big-svc", "--kind", "service", "--hot")
    for k in range(15):
        run(v_big, "state.py", "add", "big-svc", f"attr{k}", ("val " * 120) + f"#{k}")
    r_big = _run_hook(v_big, "hook_agy_start.py", top_payload)
    obj_big, msg_big = _parse_start_msg(r_big)
    u16_len = len(msg_big.encode("utf-16-le", "surrogatepass")) // 2
    c.ok(
        r_big.returncode == 0
        and obj_big is not None
        and len(msg_big) <= 9500
        and u16_len <= 9500
        and ("Opener cut to fit" in msg_big or "truncated" in msg_big or "capped" in msg_big),
        "hook_agy_start: caps huge opener under 9,500 chars with explicit truncation note",
        f"len={len(msg_big)} u16={u16_len} head={msg_big[:400]!r}",
    )

    # Kill file, subagent skip, missing IDs, and env skip all return strictly `{}`.
    kill_f = v / "tools" / "logs" / "start-kill.disabled"
    kill_f.write_text("off\n", encoding="utf-8")
    for label, pl, extra in (
        ("kill file", top_payload, {"AGY_HOOKS_KILL_FILE": str(kill_f)}),
        ("CLAUDE_BRAIN_NO_HOOK", top_payload, {"CLAUDE_BRAIN_NO_HOOK": "1"}),
        ("PALIMPSEST_NO_HOOK", top_payload, {"PALIMPSEST_NO_HOOK": "1"}),
        (
            "subagent",
            {"conversationId": "sub-1", "rootConversationId": "root-1"},
            {},
        ),
        ("missing IDs", {"conversationId": "only-one"}, {"AGY_HOOK_ERROR_LOG": str(v / "tools" / "logs" / "s-err.log")}),
    ):
        rs = _run_hook(v, "hook_agy_start.py", pl, extra_env=extra)
        c.ok(
            rs.returncode == 0 and rs.stdout.decode("utf-8", "replace").strip() == "{}",
            f"hook_agy_start: {label} returns strictly `{{}}`",
            f"rc={rs.returncode} stdout={rs.stdout!r}",
        )

    # Windows atomic lockfile fallback unit test (exercising the non-fcntl path directly).
    lock_driver = UTF8_STDIO + (
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, 'tools')\n"
        "import hook_agy_start as hs\n"
        "hs.fcntl = None\n"
        "d = Path(sys.argv[1])\n"
        "lock = d / 'agy_start_stamp.lock'\n"
        "stamp = d / 'agy_start_stamp'\n"
        "r1 = hs._claim_refresh_slot(lock, stamp, debounce_s=120, stale_s=300)\n"
        "lock_cleaned_1 = not lock.exists()\n"
        "stamp_created = stamp.exists()\n"
        "r2 = hs._claim_refresh_slot(lock, stamp, debounce_s=120, stale_s=300)\n"
        "stamp.unlink()\n"
        "# Fresh lockfile held by another process must block without deleting it.\n"
        "lock.write_text('pid 99999\\n', encoding='ascii')\n"
        "r3 = hs._claim_refresh_slot(lock, stamp, debounce_s=120, stale_s=300)\n"
        "lock_preserved = lock.exists() and 'pid 99999' in lock.read_text(encoding='ascii')\n"
        "# Stale lockfile older than stale_s must be reclaimed and claim succeeds.\n"
        "old = time.time() - 600\n"
        "os.utime(lock, (old, old))\n"
        "r4 = hs._claim_refresh_slot(lock, stamp, debounce_s=120, stale_s=300)\n"
        "lock_cleaned_4 = not lock.exists()\n"
        "print(json.dumps({\n"
        "  'r1': r1, 'lock_cleaned_1': lock_cleaned_1, 'stamp_created': stamp_created,\n"
        "  'r2_debounced': r2, 'r3_held': r3, 'lock_preserved': lock_preserved,\n"
        "  'r4_reclaimed': r4, 'lock_cleaned_4': lock_cleaned_4,\n"
        "}))\n"
    )
    lock_dir = tempdir("palimpsest-win-lock-")
    rl = subprocess.run(
        [sys.executable, "-c", lock_driver, str(lock_dir)],
        cwd=v,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    got = json.loads(rl.stdout) if rl.returncode == 0 and rl.stdout.strip() else {}
    c.ok(
        got == {
            "r1": True,
            "lock_cleaned_1": True,
            "stamp_created": True,
            "r2_debounced": False,
            "r3_held": False,
            "lock_preserved": True,
            "r4_reclaimed": True,
            "lock_cleaned_4": True,
        },
        "hook_agy_start: Windows atomic lockfile fallback claims, debounces, respects held lock, reclaims stale lock",
        f"rc={rl.returncode} got={got!r} err={rl.stderr}",
    )

    # gemini_rules_warning_line(): checks both AGENTS.md and GEMINI.md and names the offending file.
    rules_driver = UTF8_STDIO + (
        "import json, sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, 'tools')\n"
        "import hook_agy_start as hs\n"
        "base = Path(sys.argv[1])\n"
        "out = {}\n"
        "# (a) both under warn_bytes -> empty string\n"
        "d_ok = base / 'ok'; d_ok.mkdir()\n"
        "(d_ok / 'AGENTS.md').write_text('a' * 100, encoding='utf-8')\n"
        "(d_ok / 'GEMINI.md').write_text('g' * 100, encoding='utf-8')\n"
        "out['clean'] = hs.gemini_rules_warning_line(d_ok, warn_bytes=200, cap_bytes=300)\n"
        "# (b1) AGENTS.md over warn_bytes (under cap_bytes) -> warns naming AGENTS.md\n"
        "d_aw = base / 'agents_warn'; d_aw.mkdir()\n"
        "(d_aw / 'AGENTS.md').write_text('a' * 250, encoding='utf-8')\n"
        "(d_aw / 'GEMINI.md').write_text('g' * 50, encoding='utf-8')\n"
        "out['agents_warn'] = hs.gemini_rules_warning_line(d_aw, warn_bytes=200, cap_bytes=300)\n"
        "# (b2) AGENTS.md over cap_bytes -> warns naming AGENTS.md\n"
        "d_ac = base / 'agents_cap'; d_ac.mkdir()\n"
        "(d_ac / 'AGENTS.md').write_text('a' * 350, encoding='utf-8')\n"
        "(d_ac / 'GEMINI.md').write_text('g' * 50, encoding='utf-8')\n"
        "out['agents_cap'] = hs.gemini_rules_warning_line(d_ac, warn_bytes=200, cap_bytes=300)\n"
        "# (c) GEMINI.md over cap_bytes -> warns naming GEMINI.md, never hardcoding CLAUDE.md\n"
        "d_gc = base / 'gemini_cap'; d_gc.mkdir()\n"
        "(d_gc / 'AGENTS.md').write_text('a' * 50, encoding='utf-8')\n"
        "(d_gc / 'GEMINI.md').write_text('g' * 350, encoding='utf-8')\n"
        "out['gemini_cap'] = hs.gemini_rules_warning_line(d_gc, warn_bytes=200, cap_bytes=300)\n"
        "print(json.dumps(out))\n"
    )
    rules_dir = tempdir("palimpsest-rules-size-")
    rr = subprocess.run(
        [sys.executable, "-c", rules_driver, str(rules_dir)],
        cwd=v,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    rgot = json.loads(rr.stdout) if rr.returncode == 0 and rr.stdout.strip() else {}
    c.ok(
        rr.returncode == 0 and rgot.get("clean") == "",
        "hook_agy_start: gemini_rules_warning_line returns empty string when AGENTS.md and GEMINI.md are under warn_bytes",
        f"rc={rr.returncode} got={rgot!r} err={rr.stderr}",
    )
    c.ok(
        "AGENTS.md" in rgot.get("agents_warn", "")
        and "CLAUDE.md" not in rgot.get("agents_warn", "")
        and "GEMINI.md" not in rgot.get("agents_warn", ""),
        "hook_agy_start: gemini_rules_warning_line warns on AGENTS.md over warn_bytes and names AGENTS.md",
        f"got={rgot.get('agents_warn')!r}",
    )
    c.ok(
        "AGENTS.md" in rgot.get("agents_cap", "")
        and "exceeds" in rgot.get("agents_cap", "")
        and "CLAUDE.md" not in rgot.get("agents_cap", ""),
        "hook_agy_start: gemini_rules_warning_line warns on AGENTS.md over cap_bytes and names AGENTS.md",
        f"got={rgot.get('agents_cap')!r}",
    )
    c.ok(
        "GEMINI.md" in rgot.get("gemini_cap", "")
        and "exceeds" in rgot.get("gemini_cap", "")
        and "CLAUDE.md" not in rgot.get("gemini_cap", ""),
        "hook_agy_start: gemini_rules_warning_line warns on GEMINI.md over cap_bytes and names GEMINI.md (not CLAUDE.md)",
        f"got={rgot.get('gemini_cap')!r}",
    )


# ---------- 4. agy_hooks_guard.py + maintenance.py ----------

def check_hooks_guard_and_maintenance(c: Checks) -> None:
    no_mem = _clean_env({"PALIMPSEST_MEMORY_DIR": "/nonexistent/palimpsest-test-memory"})
    plat = sys.platform
    ref_rel = f"tools/agy-hooks.reviewed.{plat}.json"

    # Absent: both guard and maintenance.py are completely silent.
    v = make_vault()
    r_m0 = run(v, "maintenance.py", env=no_mem)
    vh0 = (v / "Reviews" / "Vault Health.md").read_text(encoding="utf-8")
    c.ok(
        r_m0.returncode == 0
        and "agy-hooks=" not in r_m0.stdout
        and "Antigravity hook file" not in vh0,
        "agy_hooks_guard + maintenance: completely silent when no hook file or reviewed copy exists",
        f"stdout={r_m0.stdout!r}",
    )

    # Exercise verdicts directly via agy_hooks_guard.
    verdict_driver = UTF8_STDIO + (
        "import json, sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, 'tools')\n"
        "import agy_hooks_guard as g\n"
        "v = Path(sys.argv[1])\n"
        "ver = g.check(v)\n"
        "tok, sec = g.health_token(v)\n"
        "print(json.dumps({'state': ver.state, 'detail': ver.detail, 'opener': g.opener_line(v), 'token': tok, 'has_sec': bool(sec)}))\n"
    )

    def probe_guard(vault: Path) -> dict:
        rp = subprocess.run(
            [sys.executable, "-c", verdict_driver, str(vault)],
            cwd=vault,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return json.loads(rp.stdout) if rp.returncode == 0 and rp.stdout.strip() else {"err": rp.stderr}

    g_abs = probe_guard(v)
    c.ok(
        g_abs.get("state") == "absent" and g_abs.get("opener") == "" and g_abs.get("token") == "" and not g_abs.get("has_sec"),
        "agy_hooks_guard: verdict is absent with empty opener/token/section",
        str(g_abs),
    )

    # noref: hooks.json exists without a reviewed copy.
    sample = json.dumps({"vault-stop-record": {"Stop": []}}, indent=2) + "\n"
    write(v, ".agents/hooks.json", sample)
    g_noref = probe_guard(v)
    c.ok(
        g_noref.get("state") == "noref" and g_noref.get("token") == "agy-hooks=noref" and "no reviewed copy" in g_noref.get("opener", ""),
        "agy_hooks_guard: noref verdict when hooks.json has no reviewed copy",
        str(g_noref),
    )

    # ok: matching reviewed copy (committed so ref-uncommitted is clear).
    write(v, ref_rel, sample)
    git(v, "add", ref_rel)
    git(v, "commit", "-q", "-m", "add reviewed copy")
    g_ok = probe_guard(v)
    r_mok = run(v, "maintenance.py", env=no_mem)
    vh_ok = (v / "Reviews" / "Vault Health.md").read_text(encoding="utf-8")
    c.ok(
        g_ok.get("state") == "ok"
        and g_ok.get("opener") == ""
        and g_ok.get("token") == "agy-hooks=ok"
        and "agy-hooks=ok" in r_mok.stdout
        and "Antigravity hook file" in vh_ok,
        "agy_hooks_guard + maintenance: ok verdict emits agy-hooks=ok token and Vault Health section",
        f"guard={g_ok} stdout={r_mok.stdout!r}",
    )

    # drift: modified hooks.json + kill file adds ,off.
    write(v, ".agents/hooks.json", json.dumps({"vault-stop-record": {"Stop": []}, "rogue": {"Stop": []}}, indent=2) + "\n")
    write(v, "tools/logs/agy-hooks.disabled", "off\n")
    g_drift = probe_guard(v)
    r_mdrift = run(v, "maintenance.py", env=no_mem)
    c.ok(
        g_drift.get("state") == "drift"
        and "rogue" in g_drift.get("detail", "")
        and g_drift.get("token") == "agy-hooks=drift,off"
        and "agy-hooks=drift,off" in r_mdrift.stdout,
        "agy_hooks_guard + maintenance: drift + kill file reports agy-hooks=drift,off",
        f"guard={g_drift} stdout={r_mdrift.stdout!r}",
    )
    (v / "tools" / "logs" / "agy-hooks.disabled").unlink()

    # missing: reviewed copy exists, .agents/hooks.json removed.
    (v / ".agents" / "hooks.json").unlink()
    g_miss = probe_guard(v)
    c.ok(
        g_miss.get("state") == "missing" and g_miss.get("token") == "agy-hooks=missing",
        "agy_hooks_guard: missing verdict when hooks.json is deleted while reviewed copy exists",
        str(g_miss),
    )

    # unreadable: hooks.json larger than 64 KiB (works identically on POSIX and Windows without chmod quirks).
    (v / ".agents" / "hooks.json").write_bytes(b"{" + b" " * (65 * 1024) + b"}")
    g_unr = probe_guard(v)
    c.ok(
        g_unr.get("state") == "unreadable" and g_unr.get("token") == "agy-hooks=unreadable",
        "agy_hooks_guard: unreadable verdict when hooks.json exceeds 64 KiB cap",
        str(g_unr),
    )

    # maintenance.py skips GEMINI.md in skip_src so example wikilinks are not flagged as broken.
    v_skip = make_vault()
    write(v_skip, "GEMINI.md", "# Antigravity Harness Mapping\nSee [[nonexistent-example]] for syntax.\n")
    r_mskip = run(v_skip, "maintenance.py", env=no_mem)
    vh_skip = (v_skip / "Reviews" / "Vault Health.md").read_text(encoding="utf-8")
    c.ok(
        r_mskip.returncode == 0
        and "broken=0" in r_mskip.stdout
        and "nonexistent-example" not in vh_skip,
        "maintenance.py: skips GEMINI.md in skip_src so example wikilinks are not reported as broken",
        f"stdout={r_mskip.stdout!r}\nvh={vh_skip[:400]!r}",
    )


# ---------- 5. sync.py + agy-hooks.example.json ----------

def check_sync_and_example(c: Checks) -> None:
    v = make_vault()
    brain = tempdir("palimpsest-sync-agy-")
    _make_brain_session(
        brain,
        "7777ffff-0000-0000-0000-000000000007",
        _sample_rows("Sync step test conversation for this vault"),
        workspace_uri=v.resolve().as_uri(),
    )
    # Disable all other steps so sync.py is fast and hermetic.
    off_steps = {
        k: False
        for k in (
            "pull", "import", "state", "extract", "skills", "link",
            "maintenance", "dedupe", "triage", "weekly", "embed", "briefing", "push",
        )
    }

    # Default (import_agy omitted -> False): skipped.
    write(v, "palimpsest.json", json.dumps({"version": 1, "steps": off_steps}))
    r_def = run(v, "sync.py", env=_clean_env({"AGY_BRAIN_DIR": str(brain)}))
    notes_def = list((v / "40 Resources" / "Claude Conversations").rglob("*(7777ffff).md"))
    c.ok(
        r_def.returncode == 0 and "import_agy:" not in r_def.stdout and len(notes_def) == 0,
        "sync.py: import_agy step is skipped by default",
        f"rc={r_def.returncode} stdout={r_def.stdout!r} notes={notes_def}",
    )

    # Enabled (steps.import_agy = true): runs and imports this vault's transcript.
    on_steps = {**off_steps, "import_agy": True}
    write(v, "palimpsest.json", json.dumps({"version": 1, "steps": on_steps}))
    r_on = run(v, "sync.py", env=_clean_env({"AGY_BRAIN_DIR": str(brain)}))
    notes_on = list((v / "40 Resources" / "Claude Conversations" / "Antigravity").rglob("*(7777ffff).md"))
    c.ok(
        r_on.returncode == 0 and "import_agy: done" in r_on.stdout and len(notes_on) == 1,
        "sync.py: runs import_agy step when enabled in palimpsest.json",
        f"rc={r_on.returncode} stdout={r_on.stdout!r} notes={notes_on}",
    )

    # Verify setup.py prints Antigravity hint without altering the 5 interactive prompts.
    v_setup = make_vault()
    r_setup = subprocess.run(
        [sys.executable, str(v_setup / "tools" / "setup.py")],
        cwd=v_setup,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        input="n\n\n\n\nn\n",
        env=_clean_env(),
    )
    c.ok(
        r_setup.returncode == 0
        and "SETUP.md" in r_setup.stdout
        and "tools/agy-hooks.example.json" in r_setup.stdout,
        "setup.py: prints Antigravity hint line while preserving the 5 prompts unchanged",
        f"rc={r_setup.returncode} tail={r_setup.stdout[-300:]!r}",
    )

    # Verify tools/agy-hooks.example.json structure.
    ex_path = v / "tools" / "agy-hooks.example.json"
    ex = json.loads(ex_path.read_text(encoding="utf-8")) if ex_path.exists() else {}
    stop_cmd = ex.get("vault-stop-record", {}).get("Stop", [{}])[0]
    start_cmd = ex.get("vault-session-start", {}).get("SessionStart", [{}])[0]
    c.ok(
        set(ex.keys()) == {"vault-stop-record", "vault-session-start"}
        and stop_cmd.get("command") == "python3 ../tools/hook_agy_stop.py"
        and stop_cmd.get("timeout") == 20
        and start_cmd.get("command") == "python3 ../tools/hook_agy_start.py"
        and start_cmd.get("timeout") == 55,
        "tools/agy-hooks.example.json: defines clean two-hook Stop + SessionStart config",
        repr(ex),
    )


def main() -> int:
    c = Checks("antigravity integration")
    check_import_agy(c)
    check_hook_agy_stop(c)
    check_hook_agy_start(c)
    check_hooks_guard_and_maintenance(c)
    check_sync_and_example(c)
    return c.done()


if __name__ == "__main__":
    raise SystemExit(main())
