"""Scale ceilings and ledger links (2026-12-28 port):

1. state.py:
   - State/Register.md carries `aliases: [State Register]` in YAML frontmatter.
   - Ledger sources stay [[wikilinked]] only when the target exists as a vault note (or State Register);
     free-text session labels lose their brackets and survive as plain text.
   - Opener clips values to 200 chars, shows standing attributes only (+ `+N more` hint), and still
     surfaces hidden conflicts/overdue warnings.
   - `show <entity>` switches to a compact view when full output overflows SHOW_BUDGET (notice on
     stdout and stderr); `show <entity> <attr>` (with wildcards) prints full value(s); `--full` prints
     every value whole.
2. hook_session_start.py:
   - Keeps additionalContext under 9,500 chars (UTF-16 units) even when the daily briefing and ledger
     are huge, caps rolled-over tasks to 8 with counts (due-passed first), and prints an explicit
     truncation notice near the top when sections or State are trimmed.
3. ask.py:
   - Caps ledger injection at STATE_BUDGET (24,000 chars), chooses facts via IDF-weighted fit_facts
     (standing and flagged first, then rarer query-word matches at 1,500 chars, then newest at 300
     chars), and appends the "more facts did not fit" note pointing to `tools/state.py`.
   - Honors `"require_dot": true` in State/entities.json (id matches only as `<id>.<attr>`, aliases
     still match normally).
   - Handles `PALIMPSEST_EMBED_PYTHON` and `PALIMPSEST_ASK_RERUN`: falls back with a `tools/embed.py`
     hint when the index is not ready, reruns under the configured Python when ready, stops on
     `PALIMPSEST_ASK_RERUN=1`, and ignores a nonexistent interpreter cleanly.
"""
from __future__ import annotations
import json, os, re, subprocess, sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from _util import UTF8_STDIO, Checks, make_vault, run, stub, write


def st(v: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return run(v, "state.py", *args, env={"PALIMPSEST_MACHINE": "alpha", **(env or {})})


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def seed_huge_entity(v: Path, eid: str = "worker", n_extra: int = 80, val_len: int = 600) -> None:
    """Register a hot entity and write standing + many verbose dated facts directly to facts.jsonl."""
    st(v, "register", eid, "--kind", "service", "--hot", "--desc", "background job worker")
    facts = []
    base = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    standing_val = "running on cluster-west with " + ("verbose configuration details " * 15)
    facts.append({
        "t": "2026-12-01T00:00:00Z", "valid_from": "2026-12-01T00:00:00Z",
        "entity": eid, "attr": "status", "value": standing_val,
        "kind": "asserted", "by": "test", "source": ["[[Existing Note]]"], "id": "std000000001", "note": "",
    })
    facts.append({
        "t": "2026-12-01T00:00:00Z", "valid_from": "2026-12-01T00:00:00Z",
        "entity": eid, "attr": "host", "value": "node-1",
        "kind": "decided", "by": "test", "source": ["[[Existing Note]]"], "id": "std000000002", "note": "",
    })
    for i in range(n_extra):
        ts = (base + timedelta(days=i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        marker = f"ENDMARKER_{i:03d}"
        body = (f"log entry {i:03d} " + ("x" * val_len) + f" {marker}")
        facts.append({
            "t": ts, "valid_from": ts,
            "entity": eid, "attr": f"run_{i:03d}", "value": body,
            "kind": "asserted", "by": "test", "source": [], "id": f"ext{i:09d}", "note": "",
        })
    # One rare-keyword fact buried early in time, to verify IDF matching in ask.py
    facts.append({
        "t": "2026-01-10T00:00:00Z", "valid_from": "2026-01-10T00:00:00Z",
        "entity": eid, "attr": "quartz_calibration",
        "value": "oscillator drift fixed at 42ppm " + ("q" * 700) + " QUARTZ_TAIL_OK",
        "kind": "asserted", "by": "test", "source": [], "id": "rare00000001", "note": "",
    })
    # One flagged (future-dated) non-standing fact so fit_facts / compact view must keep it
    ahead = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    facts.append({
        "t": "2026-12-02T00:00:00Z", "valid_from": ahead,
        "entity": eid, "attr": "planned_cutover",
        "value": "scheduled move to cluster-east",
        "kind": "decided", "by": "test", "source": [], "id": "fut000000001", "note": "",
    })
    # One overdue non-standing fact for opener warning check
    past_day = (date.today() - timedelta(days=5)).isoformat()
    facts.append({
        "t": "2026-12-01T00:00:00Z", "valid_from": "2026-12-01T00:00:00Z",
        "entity": eid, "attr": "next",
        "value": f"rotate signing key by {past_day}",
        "kind": "asserted", "by": "test", "source": [], "id": "ovd000000001", "note": "",
    })
    write(v, "State/facts.jsonl", "".join(json.dumps(f) + "\n" for f in facts))


def check_state(c: Checks) -> None:
    v = make_vault()
    write(v, "10 Notes/Existing Note.md", "# Existing Note\n\nreal note\n")
    st(v, "register", "svc", "--kind", "service", "--hot")
    st(v, "add", "svc", "host", "node-a",
       "--source", "[[Existing Note]]", "--source", "[[session status check, read-only]]")
    st(v, "add", "svc", "role", "ingress",
       "--source", "[[Existing Note|alias]]", "--source", "[[State Register]]")
    r = st(v, "fold")
    reg = (v / "State" / "Register.md").read_text(encoding="utf-8") if (v / "State" / "Register.md").exists() else ""
    fm = reg.split("---", 2)[1] if reg.startswith("---") and reg.count("---") >= 2 else ""

    c.ok(r.returncode == 0 and re.search(r"(?m)^aliases:\s*\n\s*-\s*State Register\b", fm) is not None,
         "state: Register.md frontmatter declares State Register alias", fm[:300])
    c.ok("[[Existing Note]]" in reg and "[[Existing Note|alias]]" in reg and "[[State Register]]" in reg,
         "state: sources pointing to existing notes and State Register keep wikilink brackets", reg[:1200])
    c.ok("[[session status check, read-only]]" not in reg and "session status check, read-only" in reg,
         "state: free-text session label source is rendered as plain text without brackets", reg[:1200])

    # Scale ceilings on state.py opener + show
    v2 = make_vault()
    write(v2, "10 Notes/Existing Note.md", "# Existing Note\n\nreal note\n")
    seed_huge_entity(v2, "worker", n_extra=80, val_len=600)

    op = st(v2, "show", "--hot", "--opener").stdout
    c.ok("status: running on cluster-west" in op and "[+" in op and "chars]" in op
         and "run_000" not in op and "+83 more: `state.py show worker`" in op,
         "state opener: clips values at 200 chars, shows standing attrs only, and prints +N more hint", op[:600])
    c.ok("next ⏰ overdue" in op,
         "state opener: still surfaces overdue warning on a hidden attribute", op[:600])

    sh = st(v2, "show", "worker")
    c.ok(sh.returncode == 0 and "SHORT VIEW of worker" in sh.stdout and "SHORT VIEW of worker" in sh.stderr
         and len(sh.stdout) < 28_000 and "older," in sh.stdout and "by name:" in sh.stdout,
         "state show <entity>: switches to compact view with stdout+stderr notice when over budget",
         f"rc={sh.returncode} len={len(sh.stdout)} err={sh.stderr[:200]!r} out={sh.stdout[:300]!r}")

    one = st(v2, "show", "worker", "run_005")
    c.ok(one.returncode == 0 and "ENDMARKER_005" in one.stdout and "SHORT VIEW" not in one.stdout
         and "run_006" not in one.stdout,
         "state show <entity> <attr>: prints one attribute's full unclipped value",
         f"rc={one.returncode} out={one.stdout[:300]!r} err={one.stderr[:200]!r}")

    wild = st(v2, "show", "worker", "run_00[12]")
    c.ok(wild.returncode == 0 and "ENDMARKER_001" in wild.stdout and "ENDMARKER_002" in wild.stdout
         and "ENDMARKER_003" not in wild.stdout,
         "state show <entity> <glob>: wildcard attribute filter returns full matching values",
         f"rc={wild.returncode} out={wild.stdout[:300]!r} err={wild.stderr[:200]!r}")

    miss = st(v2, "show", "worker", "no_such_attr_xyz")
    c.ok(miss.returncode == 2 and "no attribute matching" in miss.stdout,
         "state show <entity> <missing-attr>: exits 2 and says no attribute matched",
         f"rc={miss.returncode} out={miss.stdout[:200]!r}")

    full = st(v2, "show", "worker", "--full")
    c.ok(full.returncode == 0 and "SHORT VIEW" not in full.stdout and "ENDMARKER_000" in full.stdout
         and "ENDMARKER_079" in full.stdout and len(full.stdout) > 40_000,
         "state show <entity> --full: returns every attribute whole past the compact budget",
         f"rc={full.returncode} len={len(full.stdout)} err={full.stderr[:200]!r}")


def check_hook_session_start(c: Checks) -> None:
    v = make_vault()
    write(v, "palimpsest.json", json.dumps({"version": 1, "steps": {"pull": False}}))
    # Stub briefing.py and maintenance.py so our hand-built huge daily briefing stays intact
    write(v, "tools/briefing.py", "print('ok')\n")
    write(v, "tools/maintenance.py", "print('inbox=0 orphans=0 broken=0')\n")
    today = date.today().isoformat()
    old_day = (date.today() - timedelta(days=45)).isoformat()
    recent_day = (date.today() - timedelta(days=3)).isoformat()
    past_day = (date.today() - timedelta(days=2)).isoformat()

    # Many hot entities so the State block itself is large (~8 KB even with 200-char clipping)
    ents = {"kinds": {"service": {"stale_after_h": 24}}, "entities": {}}
    facts = []
    for i in range(25):
        eid = f"service-{i:02d}"
        ents["entities"][eid] = {"kind": "service", "hot": True}
        for attr in ("host", "status", "role"):
            facts.append({
                "t": "2026-12-01T00:00:00Z", "valid_from": "2026-12-01T00:00:00Z",
                "entity": eid, "attr": attr, "value": f"{eid}-{attr}-" + ("v" * 240),
                "kind": "asserted", "by": "test", "source": [], "id": f"s{i:02d}{attr[:4]}0001", "note": "",
            })
    write(v, "State/entities.json", json.dumps(ents))
    write(v, "State/facts.jsonl", "".join(json.dumps(f) + "\n" for f in facts))

    # Huge daily briefing: 20 rolled-over tasks (2 due-passed, 12 old, 6 recent), huge projects, huge note of day
    task_lines = [
        f"- [ ] urgent renewal task alpha ⏰ *due {past_day} passed*",
        f"- [ ] urgent renewal task beta ⏰ *due {past_day} passed*",
    ]
    for i in range(12):
        task_lines.append(f"- [ ] old task {i:02d} " + ("detail " * 40) + f" ⏰ *open since {old_day}*")
    for i in range(6):
        task_lines.append(f"- [ ] fresh task {i:02d} ⏰ *open since {recent_day}*")
    projects = "\n".join(f"- [[Project {i:02d} — long active initiative name]]" for i in range(60))
    convs = "\n".join(f"- [[2026-12-27 session {i:02d} long conversation title]]" for i in range(40))
    note_day = "\n".join(f"- [[Random Note {i:02d}]] " + ("summary text " * 40) for i in range(20))

    daily_text = (
        f"# {today}\n\n"
        "<!-- briefing:start -->\n"
        f"## 🌅 Briefing — {today}\n\n"
        "### ↩️ Rolled-over tasks\n" + "\n".join(task_lines) + "\n\n"
        "### 🎯 Active projects\n" + projects + "\n\n"
        "### 💬 Recent conversations\n" + convs + "\n\n"
        "### 💡 Note of the day\n" + note_day + "\n"
        "<!-- briefing:end -->\n"
    )
    write(v, f"Daily/{today}.md", daily_text)

    env = {k: val for k, val in os.environ.items() if k != "CLAUDE_BRAIN_NO_HOOK"}
    r = subprocess.run([sys.executable, str(v / "tools" / "hook_session_start.py")], cwd=v,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=60)
    ctx = ""
    try:
        ctx = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    except Exception:
        pass
    c.ok(r.returncode == 0 and bool(ctx) and utf16_len(ctx) <= 9_500,
         "hook_session_start: stays under 9,500 UTF-16 chars when briefing and ledger are huge",
         f"rc={r.returncode} len={len(ctx)} utf16={utf16_len(ctx)} err={r.stderr[:200]!r}")
    notice_pos = ctx.find("Opener cut to fit")
    c.ok(0 <= notice_pos < 300 and "⚠️" in ctx[:300],
         "hook_session_start: emits explicit truncation notice near the top when trimmed",
         ctx[:400])

    # Moderate ledger + 20 tasks so Rolled-over tasks survives and we can verify the 8-task cap & ordering
    v2 = make_vault()
    write(v2, "palimpsest.json", json.dumps({"version": 1, "steps": {"pull": False}}))
    write(v2, "tools/briefing.py", "print('ok')\n")
    write(v2, "tools/maintenance.py", "print('inbox=0 orphans=0 broken=0')\n")
    write(v2, f"Daily/{today}.md",
          f"# {today}\n<!-- briefing:start -->\n## 🌅 Briefing\n\n### ↩️ Rolled-over tasks\n"
          + "\n".join(task_lines) + "\n\n### 🎯 Active projects\n- [[Alpha]]\n- [[Beta]]\n<!-- briefing:end -->\n")
    r2 = subprocess.run([sys.executable, str(v2 / "tools" / "hook_session_start.py")], cwd=v2,
                        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=60)
    ctx2 = json.loads(r2.stdout)["hookSpecificOutput"]["additionalContext"] if r2.stdout.strip() else ""
    shown_tasks = [l for l in ctx2.splitlines() if l.startswith("- [ ] ")]
    c.ok(len(shown_tasks) == 8 and "20 open, 12 of them for 30 days or more" in ctx2
         and "urgent renewal task alpha" in shown_tasks[0] and "urgent renewal task beta" in shown_tasks[1]
         and "[[Alpha]] · [[Beta]]" in ctx2,
         "hook_session_start: caps tasks to 8 (due-passed first, with overflow count) and joins projects",
         f"shown={len(shown_tasks)} ctx={ctx2[:700]!r}")


def check_ask_state_budget_and_require_dot(c: Checks) -> None:
    v = make_vault()
    seed_huge_entity(v, "worker", n_extra=80, val_len=600)
    code = UTF8_STDIO + (
        "import json, sys; sys.path.insert(0, 'tools'); import ask\n"
        "ctx, hits = ask.state_context('what happened with worker quartz calibration?')\n"
        "print(json.dumps({'len': len(ctx), 'hits': hits, 'ctx': ctx}))\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=v, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    data = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {}
    ctx = data.get("ctx", "")
    c.ok(r.returncode == 0 and 0 < data.get("len", 0) <= 24_000,
         "ask state_context: caps huge entity ledger output within STATE_BUDGET (24,000 chars)",
         f"rc={r.returncode} len={data.get('len')} err={r.stderr[:200]!r}")
    c.ok("worker.status =" in ctx and "worker.host =" in ctx and "worker.planned_cutover =" in ctx
         and "FUTURE-DATED" in ctx and "worker.run_000 =" not in ctx,
         "ask state_context: keeps standing attributes and flagged facts first while trimming oldest fillers",
         ctx[:800])
    c.ok("worker.quartz_calibration =" in ctx and "QUARTZ_TAIL_OK" in ctx
         and "ENDMARKER_079" not in ctx and "[+" in ctx,
         "ask state_context: IDF fit_facts picks rare query-matching fact at STATE_MATCH_CHARS while clipping non-matches",
         ctx[:1200])
    c.ok("more facts did not fit" in ctx and "python tools/state.py show worker" in ctx,
         "ask state_context: appends 'more facts did not fit' note referencing tools/state.py",
         ctx[-500:])

    # require_dot in State/entities.json
    v2 = make_vault()
    write(v2, "State/entities.json", json.dumps({
        "kinds": {"service": {"stale_after_h": 24}},
        "entities": {
            "build": {"kind": "service", "aliases": ["ci-runner"], "require_dot": True},
            "mailer": {"kind": "service", "aliases": ["mail-bot"]},
        },
    }))
    st(v2, "add", "build", "status", "green")
    st(v2, "add", "mailer", "status", "ok")
    dot_code = UTF8_STDIO + (
        "import json, sys; sys.path.insert(0, 'tools'); import ask\n"
        "qs = [\n"
        "  ('plain', 'how long does a build take on average?'),\n"
        "  ('sentence_end', 'what can we build. next week?'),\n"
        "  ('dotted', 'what is build.status right now?'),\n"
        "  ('alias', 'where does ci-runner live?'),\n"
        "  ('normal', 'is mailer healthy?'),\n"
        "]\n"
        "out = {k: ask.state_context(q)[1] for k, q in qs}\n"
        "print(json.dumps(out))\n"
    )
    r2 = subprocess.run([sys.executable, "-c", dot_code], cwd=v2, capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    got = json.loads(r2.stdout) if r2.returncode == 0 and r2.stdout.strip() else {}
    c.ok(got == {"plain": [], "sentence_end": [], "dotted": ["build"], "alias": ["build"], "normal": ["mailer"]},
         "ask state_context: require_dot matches entity id only as <id>.<attr> while aliases match normally",
         f"got={got} err={r2.stderr[:200]!r}")


def check_ask_embed_python(c: Checks) -> None:
    v = make_vault()
    write(v, "10 Notes/Zebra.md", "# Zebra\n\nZebras have stripes for camouflage.\n")
    rerun_log = v / "rerun.log"
    # A fake Python executable that passes the sentence_transformers probe (`-c ...`) and logs any
    # re-invocation of ask.py with PALIMPSEST_ASK_RERUN.
    fake_py = stub(v / "fakebin", "fake-embed-py",
                   "import json, os, sys\n"
                   "if len(sys.argv) >= 2 and sys.argv[1] == '-c':\n"
                   "    sys.exit(0)\n"
                   "with open(os.environ['FAKE_RERUN_LOG'], 'w', encoding='utf-8') as fh:\n"
                   "    fh.write(json.dumps({'argv': sys.argv[1:], 'rerun': os.environ.get('PALIMPSEST_ASK_RERUN')}))\n"
                   "print('RERUN-OK')\n"
                   "sys.exit(0)\n")

    # Driver that hides sentence_transformers in the outer process (even if installed on the host)
    # and runs ask.main() with the given CLI args.
    hide_and_run = UTF8_STDIO + (
        "import importlib.util, sys\n"
        "sys.path.insert(0, 'tools')\n"
        "_orig = importlib.util.find_spec\n"
        "importlib.util.find_spec = lambda name, *a, **k: None if name == 'sentence_transformers' else _orig(name, *a, **k)\n"
        "import ask\n"
        "sys.argv = ['ask.py', *sys.argv[1:]]\n"
        "ask.main()\n"
    )

    # 1. Index NOT ready (no manifest -> 0%): falls back to keyword search with tools/embed.py hint
    env_base = {**os.environ, "PALIMPSEST_EMBED_PYTHON": str(fake_py), "FAKE_RERUN_LOG": str(rerun_log),
                "CLAUDE_BRAIN_NO_HOOK": "1"}
    env_base.pop("PALIMPSEST_ASK_RERUN", None)
    r1 = subprocess.run([sys.executable, "-c", hide_and_run, "--retrieve-only", "zebra stripes"],
                        cwd=v, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_base)
    c.ok(r1.returncode == 0 and not rerun_log.exists()
         and "tools/embed.py" in r1.stderr and "covers 0%" in r1.stderr
         and "sentence-transformers is not installed" not in r1.stderr
         and "Zebra" in r1.stdout,
         "ask PALIMPSEST_EMBED_PYTHON: when index is not ready, warns with tools/embed.py and runs lexical",
         f"rc={r1.returncode} rerun={rerun_log.exists()} out={r1.stdout[:200]!r} err={r1.stderr[:300]!r}")

    # 2. Index READY (manifest covers 100% of vault files): reruns ask.py under PALIMPSEST_EMBED_PYTHON
    rel = (v / "10 Notes" / "Zebra.md").resolve().relative_to(v.resolve()).as_posix()
    write(v, "tools/cache/embed-intfloat-multilingual-e5-base/manifest.json", json.dumps({
        "model": "intfloat/multilingual-e5-base", "chunk_chars": 1100,
        "files": {rel: {"sha": "abc", "spans": [[0, 10]]}}, "rows": [],
    }))
    r2 = subprocess.run([sys.executable, "-c", hide_and_run, "--retrieve-only", "zebra stripes"],
                        cwd=v, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_base)
    logged = json.loads(rerun_log.read_text(encoding="utf-8")) if rerun_log.exists() else {}
    c.ok(r2.returncode == 0 and "RERUN-OK" in r2.stdout
         and logged.get("rerun") == "1"
         and bool(logged.get("argv")) and logged["argv"][0].endswith("ask.py")
         and logged["argv"][1:] == ["--retrieve-only", "zebra stripes"],
         "ask PALIMPSEST_EMBED_PYTHON: when index is ready, reruns ask.py with PALIMPSEST_ASK_RERUN=1",
         f"rc={r2.returncode} logged={logged} out={r2.stdout[:200]!r} err={r2.stderr[:200]!r}")

    # 3. PALIMPSEST_ASK_RERUN=1 already set: does NOT loop or re-exec
    rerun_log.unlink(missing_ok=True)
    r3 = subprocess.run([sys.executable, "-c", hide_and_run, "--retrieve-only", "zebra stripes"],
                        cwd=v, capture_output=True, text=True, encoding="utf-8", errors="replace",
                        env={**env_base, "PALIMPSEST_ASK_RERUN": "1"})
    c.ok(r3.returncode == 0 and not rerun_log.exists() and "Zebra" in r3.stdout,
         "ask PALIMPSEST_ASK_RERUN=1: stops rerun recursion and falls back to keyword search",
         f"rc={r3.returncode} rerun={rerun_log.exists()} out={r3.stdout[:200]!r} err={r3.stderr[:200]!r}")

    # 4. Nonexistent PALIMPSEST_EMBED_PYTHON: returns None and falls back cleanly
    r4 = subprocess.run([sys.executable, "-c", hide_and_run, "--retrieve-only", "zebra stripes"],
                        cwd=v, capture_output=True, text=True, encoding="utf-8", errors="replace",
                        env={**env_base, "PALIMPSEST_EMBED_PYTHON": "palimpsest-no-such-python-xyz"})
    c.ok(r4.returncode == 0 and "sentence-transformers is not installed" in r4.stderr and "Zebra" in r4.stdout,
         "ask PALIMPSEST_EMBED_PYTHON: nonexistent interpreter falls back cleanly to keyword search",
         f"rc={r4.returncode} out={r4.stdout[:200]!r} err={r4.stderr[:200]!r}")

    # 5. Outer Python lacking numpy too (stock Python without scientific packages): still checks manifest
    #    and re-execs under PALIMPSEST_EMBED_PYTHON without importing embed/numpy.
    no_np = v / "no_numpy"
    write(v, "no_numpy/numpy.py", "raise ModuleNotFoundError('numpy blocked')\n")
    rerun_log.unlink(missing_ok=True)
    r5 = subprocess.run([sys.executable, "-c", hide_and_run, "--retrieve-only", "zebra stripes"],
                        cwd=v, capture_output=True, text=True, encoding="utf-8", errors="replace",
                        env={**env_base, "PYTHONPATH": str(no_np)})
    logged5 = json.loads(rerun_log.read_text(encoding="utf-8")) if rerun_log.exists() else {}
    c.ok(r5.returncode == 0 and "RERUN-OK" in r5.stdout and logged5.get("rerun") == "1"
         and "index not readable" not in r5.stderr,
         "ask PALIMPSEST_EMBED_PYTHON: outer Python without numpy still checks manifest and reruns",
         f"rc={r5.returncode} logged={logged5} out={r5.stdout[:200]!r} err={r5.stderr[:200]!r}")


def main() -> int:
    c = Checks("scale ceilings and ledger links (2026-12-28)")
    for fn in (check_state, check_hook_session_start, check_ask_state_budget_and_require_dot,
               check_ask_embed_python):
        try:
            fn(c)
        except Exception as e:
            c.ok(False, f"{fn.__name__} raised", f"{type(e).__name__}: {e}")
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
