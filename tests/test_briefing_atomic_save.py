"""A briefing save cut short never leaves today's note empty or partial.

briefing.py wrote the daily note with Path.write_text, which empties the file and then fills it. A
run killed between the two (a start hook's time limit, a sync step's timeout) or one whose write
raised partway left Daily/<today>.md empty or cut short, and the next sync committed it. The note
is now written to a temp file in the gitignored tools/logs/ and renamed over the note in one step,
so at every instant it is the old text whole or the new text whole.

1. A refresh killed mid-save (the kernel stops the process once it has written 64 bytes: a file
   size limit with SIGXFSZ at its default action) leaves the note byte for byte as it was.
2. A create killed mid-save leaves no note, not an empty or partial one.
3. What a killed save leaves behind is not in Daily/ and not named *.md, so neither the sync, nor
   Obsidian, nor the next briefing reads it as a note; the next plain run renders a whole note
   that keeps the user's text.
4. A refresh whose write raises partway (an unencodable character in the block) leaves the note
   byte for byte as it was, and a create that raises leaves no note.
5. A save that raises, and a normal create and refresh, leave no temp file behind.
6. A refresh keeps the note's mode, and a create gives the mode a plain write gives.

1-3 need a POSIX file size limit and are skipped on Windows; 4 and 5 run everywhere. With
PALIMPSEST_TOOLS pointed at tools/ from before this change, every check fails except those marked
"(held before)".
"""
import os, signal, stat, subprocess, sys
from datetime import date, timedelta
from pathlib import Path
from _util import UTF8_STDIO, Checks, make_vault, run, write

TODAY = date.today().isoformat()
NOTE = f"Daily/{TODAY}.md"
PAST = f"Daily/{(date.today() - timedelta(days=1)).isoformat()}.md"
MINE = "My own log line that must survive the refresh."

# Runs briefing.py as __main__ under a 64-byte file size limit, with SIGXFSZ at its default action
# (Python ignores it at startup, which turns the kill into an OSError), and no core file.
KILL_DRIVER = ("import resource, runpy, signal, sys\n"
               "resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
               "signal.signal(signal.SIGXFSZ, signal.SIG_DFL)\n"
               "resource.setrlimit(resource.RLIMIT_FSIZE, (64, 64))\n"
               "sys.argv = [sys.argv[1]]\n"
               "runpy.run_path(sys.argv[0], run_name='__main__')\n")

# Runs briefing.main() with a lone surrogate after the block: no codec the save uses can write it
# ("surrogateescape" writes back only U+DC80-U+DCFF), so the write raises partway.
RAISE_DRIVER = ("import sys\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import briefing\n"
                "_orig = briefing.build_block\n"
                "briefing.build_block = lambda: _orig() + '\\ud800'\n"
                "briefing.main()\n")


def drive(v: Path, driver: str, arg: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", "-c", UTF8_STDIO + driver, arg], cwd=v, capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})


def files(v: Path) -> set[str]:
    """Every file in the vault but git's and Python's own."""
    return {p.relative_to(v).as_posix() for p in v.rglob("*")
            if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts}


def refreshed_vault() -> tuple[Path, Path, bytes]:
    """A vault whose note for today was rendered once and then written in by the user."""
    v = make_vault()
    write(v, PAST, "- [ ] carry this task\n")
    run(v, "briefing.py")
    note = v / NOTE
    with note.open("a", encoding="utf-8") as fh:
        fh.write(MINE + "\n")
    return v, note, note.read_bytes()


def plain_mode() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


def check_kill(c: Checks) -> None:
    if os.name == "nt":
        for what in ("1. a refresh killed mid-save leaves the note byte for byte as it was",
                     "2. a create killed mid-save leaves no note",
                     "3. what a killed save leaves is not in Daily/ and not named *.md (held before)",
                     "3. ...and the next run renders a whole note that keeps the user's text"):
            c.skip(what, "needs a POSIX file size limit (resource.RLIMIT_FSIZE)")
        return
    v, note, before = refreshed_vault()
    listed = files(v)
    r = drive(v, KILL_DRIVER, str(v / "tools" / "briefing.py"))
    c.ok(r.returncode == -signal.SIGXFSZ, "the kill driver stops briefing.py mid-save (harness)",
         f"exit {r.returncode}: {r.stderr[-300:]}")
    c.ok(note.read_bytes() == before, "1. a refresh killed mid-save leaves the note byte for byte as it was",
         f"{len(before)} bytes before, {len(note.read_bytes())} after")
    left = files(v) - listed
    c.ok(not any(p.startswith("Daily/") or p.endswith(".md") for p in left),
         "3. what a killed save leaves is not in Daily/ and not named *.md (held before)", str(sorted(left)))
    r2 = run(v, "briefing.py")
    t = note.read_text(encoding="utf-8")
    c.ok(r2.returncode == 0 and MINE in t and t.count("<!-- briefing:start -->") == 1
         and "carry this task" in t and t.rstrip().endswith(MINE),
         "3. ...and the next run renders a whole note that keeps the user's text", r2.stderr + t[-400:])

    v = make_vault()
    write(v, PAST, "- [ ] carry this task\n")
    r = drive(v, KILL_DRIVER, str(v / "tools" / "briefing.py"))
    c.ok(not (v / NOTE).exists(), "2. a create killed mid-save leaves no note",
         f"exit {r.returncode}; note holds {(v / NOTE).stat().st_size if (v / NOTE).exists() else 0} bytes")


def check_raise(c: Checks) -> None:
    v, note, before = refreshed_vault()
    listed = files(v)
    r = drive(v, RAISE_DRIVER, str(v / "tools"))
    c.ok(r.returncode != 0 and "UnicodeEncodeError" in r.stderr, "the raise driver makes the save raise (harness)",
         f"exit {r.returncode}: {r.stderr[-300:]}")
    c.ok(note.read_bytes() == before, "4. a refresh whose write raises partway leaves the note byte for byte as it was",
         f"{len(before)} bytes before, {len(note.read_bytes())} after")
    c.ok(files(v) == listed, "5. a refresh that raises leaves no temp file behind (held before)",
         str(sorted(files(v) ^ listed)))

    v = make_vault()
    listed = files(v)
    r = drive(v, RAISE_DRIVER, str(v / "tools"))
    c.ok(not (v / NOTE).exists(), "4. a create that raises leaves no note",
         f"exit {r.returncode}; note holds {(v / NOTE).stat().st_size if (v / NOTE).exists() else 0} bytes")
    c.ok(files(v) - listed <= {NOTE}, "5. a create that raises leaves no temp file behind (held before)",
         str(sorted(files(v) ^ listed)))


def check_normal(c: Checks) -> None:
    v = make_vault()
    write(v, PAST, "- [ ] carry this task\n")
    listed = files(v)
    r1 = run(v, "briefing.py")
    note = v / NOTE
    after_create = files(v)
    r2 = run(v, "briefing.py")
    c.ok(r1.returncode == 0 and r2.returncode == 0 and after_create == listed | {NOTE} and files(v) == after_create,
         "5. a normal create and refresh leave the note and nothing else (held before)",
         r1.stdout + r1.stderr + r2.stdout + r2.stderr + str(sorted(files(v) - listed)))
    c.ok("Created" in r1.stdout and "Refreshed" in r2.stdout,
         "the create and the refresh print what they did (held before)", r1.stdout + r2.stdout)
    if os.name == "nt":
        c.skip("6. a refresh keeps the note's mode, a create gives a plain write's", "POSIX modes")
        return
    c.ok(stat.S_IMODE(note.stat().st_mode) == plain_mode(),
         "6. a create gives the note the mode a plain write gives (held before)", oct(note.stat().st_mode))
    note.chmod(0o640)
    run(v, "briefing.py")
    c.ok(stat.S_IMODE(note.stat().st_mode) == 0o640, "6. a refresh keeps the note's mode (held before)",
         oct(note.stat().st_mode))


def main() -> int:
    c = Checks("briefing: the daily note is saved in one step")
    check_kill(c)
    check_raise(c)
    check_normal(c)
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
