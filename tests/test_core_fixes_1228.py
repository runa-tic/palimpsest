"""Core reliability fixes ported from the source vault (2026-12-28).

1. briefing.py: a rolled-over task ticked in any earlier daily note stays closed both on an
   initial briefing build and when keep_ticks refreshes an existing daily note.
2. scan_secrets.py: a signed JWT is blocked as a HIGH-tier credential, without false-positiving
   on normal text or a single base64url segment.
3. import_claude.py and extract_notes.py: `[ ] # ^` are stripped from generated note filenames
   so Obsidian [[wikilinks]] to those notes remain valid.

With PALIMPSEST_TOOLS pointed at the tree before this change, every check fails except the
controls marked "(held before)".
"""
import json, re, sys
from datetime import date, timedelta
from pathlib import Path
from _util import Checks, git, make_vault, run, stub, stub_path, write

TODAY = date.today()
D = lambda n: (TODAY + timedelta(days=n)).isoformat()
ROLLED = "### ↩️ Rolled-over tasks"

# Synthetic signed JWT built from parts so this test file itself never carries a literal token.
JWT_HDR = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
JWT_PAY = "eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IlRlc3QgVXNlciJ9"
JWT_SIG = "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
FAKE_JWT = ".".join((JWT_HDR, JWT_PAY, JWT_SIG))


def rolled(v: Path) -> list[str]:
    text = (v / "Daily" / f"{D(0)}.md").read_text(encoding="utf-8")
    a = text.index(ROLLED) + len(ROLLED)
    b = re.search(r"^(###|<!-- briefing:end -->)", text[a:], re.M)
    return [l for l in text[a:a + b.start() if b else None].splitlines() if l.startswith("- [")]


def check_briefing(c: Checks) -> None:
    v = make_vault()
    write(v, f"Daily/{D(-5)}.md",
          "# five days ago\n\n"
          "- [x] Send the quarterly summary\n"
          "- [X] Archive the draft ledger\n"
          "- [ ] Renew the domain registration\n"
          "- [ ] Verify backup checksum\n")
    write(v, f"Daily/{D(-1)}.md",
          "# yesterday\n\n"
          "- [ ] Send the quarterly summary\n"
          "- [ ] Archive the draft ledger\n"
          "- [ ] Renew the domain registration\n"
          "- [ ] Verify backup checksum\n")

    r = run(v, "briefing.py")
    ls = rolled(v) if r.returncode == 0 else []
    c.ok(r.returncode == 0
         and not any("quarterly summary" in l for l in ls)
         and not any("Archive the draft ledger" in l for l in ls),
         "1. briefing build_block omits rolled-over tasks ticked (- [x] or - [X]) in an earlier daily note",
         f"rc={r.returncode} {ls} {r.stderr[-200:]}")
    c.ok(any("Renew the domain registration" in l and l.startswith("- [ ] ") for l in ls)
         and any("Verify backup checksum" in l and l.startswith("- [ ] ") for l in ls),
         "1. briefing build_block still rolls over tasks not ticked earlier (held before)",
         str(ls))

    # Now tick "Verify backup checksum" in the older note (not in today's) and refresh today.
    old = v / "Daily" / f"{D(-5)}.md"
    old.write_text(old.read_text(encoding="utf-8").replace(
        "- [ ] Verify backup checksum", "- [x] Verify backup checksum"), encoding="utf-8")
    r2 = run(v, "briefing.py")
    ls2 = rolled(v) if r2.returncode == 0 else []
    closed = next((l for l in ls2 if "Verify backup checksum" in l), "")
    still_open = next((l for l in ls2 if "Renew the domain registration" in l), "")
    c.ok(r2.returncode == 0 and closed == "- [x] Verify backup checksum"
         and still_open.startswith("- [ ] ") and len(ls2) == 2,
         "1. briefing keep_ticks closes a task in today's block when an earlier daily note ticked it",
         f"rc={r2.returncode} {ls2} {r2.stderr[-200:]}")


def check_jwt(c: Checks) -> None:
    v = make_vault()
    write(v, "10 Notes/session.md", f"auth header: Bearer {FAKE_JWT}\n")
    git(v, "add", "-A")
    r = run(v, "scan_secrets.py")
    c.ok(r.returncode == 1 and "JWT" in r.stdout and FAKE_JWT not in r.stdout,
         "2. scan_secrets blocks a signed JWT at HIGH severity and masks it in output",
         f"rc={r.returncode} {r.stdout[-300:]} {r.stderr[-200:]}")

    v2 = make_vault()
    write(v2, "10 Notes/prose.md",
          f"normal prose about auth tokens and a single segment {JWT_HDR}\n"
          f"unsigned two-part example {JWT_HDR}.{JWT_PAY}\n")
    git(v2, "add", "-A")
    r2 = run(v2, "scan_secrets.py")
    c.ok(r2.returncode == 0 and "JWT" not in r2.stdout,
         "2. scan_secrets does not false-positive on normal text or incomplete base64url segments (held before)",
         f"rc={r2.returncode} {r2.stdout[-300:]}")


def check_wikilink_filenames(c: Checks) -> None:
    v = make_vault()
    bad_chars = set("[]#^")

    rows = [
        {"type": "user", "timestamp": "2026-11-13T10:00:00Z", "version": "x",
         "message": {"role": "user", "content": "Fix [4295] issue #191 and ref^2 in parser"}},
        {"type": "assistant", "timestamp": "2026-11-13T10:00:05Z",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "done"}]}},
    ]
    tr = write(v, "fixture/proj-demo/dddd1111-0000.jsonl", "\n".join(json.dumps(r) for r in rows) + "\n")
    r = run(v, "import_claude.py", "file", str(tr))
    notes = list((v / "40 Resources" / "Claude Conversations" / "Claude Code").rglob("*.md"))
    c.ok(r.returncode == 0 and len(notes) == 1
         and not (bad_chars & set(notes[0].name))
         and "4295" in notes[0].name and "191" in notes[0].name,
         "3. import_claude (file): strips [ ] # ^ from conversation filenames",
         f"rc={r.returncode} {[n.name for n in notes]} {r.stderr[-200:]}")

    export = [{"name": "Notes [alpha] #7 ^blk", "created_at": "2026-11-13T09:00:00Z", "uuid": "eeee2222-x",
               "chat_messages": [{"sender": "human", "text": "hello"}, {"sender": "assistant", "text": "hi"}]}]
    ex = write(v, "fixture/conversations.json", json.dumps(export))
    rw = run(v, "import_claude.py", "web", str(ex))
    web = list((v / "40 Resources" / "Claude Conversations" / "claude.ai").glob("*.md"))
    c.ok(rw.returncode == 0 and len(web) == 1
         and not (bad_chars & set(web[0].name))
         and "alpha" in web[0].name and "7" in web[0].name,
         "3. import_claude (web): strips [ ] # ^ from conversation filenames",
         f"rc={rw.returncode} {[w.name for w in web]} {rw.stderr[-200:]}")

    # extract_notes.py with a stubbed claude CLI returning a title carrying all four characters.
    v_ext = make_vault()
    stub(v_ext / "fakebin", "claude",
         "import json\n"
         "print(json.dumps([{\n"
         "    'title': 'Cache [v2] handles #12 and ^blk cleanly',\n"
         "    'body': 'Stripping wikilink punctuation keeps note links resolvable.',\n"
         "    'tags': ['obsidian'],\n"
         "    'volatility': 'timeless',\n"
         "}]))\n")
    write(v_ext, "40 Resources/Claude Conversations/Claude Code/demo/2026-11-13 cache (ffff3333).md",
          "---\ntype: claude-conversation\n---\n\n# cache\n\nUser: discuss cache keys\n")
    rext = run(v_ext, "extract_notes.py", env={"PATH": stub_path(v_ext / "fakebin")})
    extracted = list((v_ext / "10 Notes").glob("*.md"))
    c.ok(rext.returncode == 0 and len(extracted) == 1
         and not (bad_chars & set(extracted[0].name))
         and "v2" in extracted[0].name and "12" in extracted[0].name and "blk" in extracted[0].name,
         "3. extract_notes: strips [ ] # ^ from atomic note filenames",
         f"rc={rext.returncode} {[p.name for p in extracted]} {rext.stdout[-200:]} {rext.stderr[-200:]}")


def main() -> int:
    c = Checks("core fixes (2026-12-28): briefing ticked_before, JWT scan, wikilink-safe filenames")
    check_briefing(c)
    check_jwt(c)
    check_wikilink_filenames(c)
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
