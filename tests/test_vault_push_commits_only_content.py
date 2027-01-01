"""An unattended content commit must never carry code that happened to be staged.

Codex review P1: vault_push.py ran `git add -- <content dirs>` and then a bare `git commit`,
which commits the WHOLE index — so a half-finished tools/unfinished.py that someone had
staged rode along inside "vault: nightly sync". The commit is now limited to the content
paths by pathspec; anything else stays staged, uncommitted, and is reported.
"""
import sys
from _util import Checks, make_vault, git, run, write


def main() -> int:
    c = Checks("vault_push: content-only commit")
    v = make_vault()
    write(v, "10 Notes/seed.md", "seed\n")
    git(v, "add", "-A"); git(v, "commit", "-q", "-m", "seed")

    write(v, "tools/unfinished.py", "def half_done(:\n")
    git(v, "add", "tools/unfinished.py")                 # staged by hand, not meant for a sync
    write(v, "10 Notes/tonight.md", "a note the night produced\n")
    write(v, "Templates/empty-dir-marker/.keep", "")     # a content dir with nothing tracked yet
    r = run(v, "vault_push.py", "--no-push")
    c.ok(r.returncode == 0, "vault_push --no-push succeeds", r.stdout + r.stderr)

    files = git(v, "show", "--name-only", "--format=", "HEAD").stdout.split("\n")
    c.ok("10 Notes/tonight.md" in files, "the content change is committed", str(files))
    c.ok("tools/unfinished.py" not in files, "the staged code file is NOT in the sync commit", str(files))
    staged = git(v, "diff", "--cached", "--name-only").stdout.split()
    c.ok("tools/unfinished.py" in staged, "...and is still staged, untouched", str(staged))
    c.ok("tools/" in r.stdout and "uncommitted" in r.stdout, "the pending code change is reported", r.stdout)

    v2 = make_vault()
    write(v2, "10 Notes/seed.md", "seed\n")
    git(v2, "add", "-A"); git(v2, "commit", "-q", "-m", "seed")
    (v2 / "Daily").mkdir()                                # exists, but empty and untracked
    write(v2, "10 Notes/only.md", "x\n")
    r = run(v2, "vault_push.py", "--no-push")
    c.ok(r.returncode == 0 and "committed" in r.stdout, "an empty content dir does not break the pathspec commit",
         r.stdout + r.stderr)

    # AGENTS.md, GEMINI.md, and .agents/rules/hook-guard.md are CODE: skipped on content-only runs,
    # NOT reported as outside content/code folders, and committed when --code is passed.
    v3 = make_vault()
    write(v3, ".gitignore", "__pycache__/\n*.pyc\ntools/.vault_push.lock\n")
    write(v3, "10 Notes/seed.md", "seed\n")
    git(v3, "add", "-A"); git(v3, "commit", "-q", "-m", "seed")
    write(v3, "AGENTS.md", "# Canonical contract\n")
    write(v3, "GEMINI.md", "# Antigravity mapping\n")
    write(v3, ".agents/rules/hook-guard.md", "# Hook guard rule\n")
    write(v3, "10 Notes/content-note.md", "content change\n")

    r3 = run(v3, "vault_push.py", "--no-push")
    c.ok(r3.returncode == 0, "content-only run with AGENTS.md, GEMINI.md, .agents/ succeeds", r3.stdout + r3.stderr)
    files3 = git(v3, "show", "--name-only", "--format=", "HEAD").stdout.splitlines()
    c.ok("10 Notes/content-note.md" in files3, "content note is committed in content-only run", str(files3))
    code_files = ("AGENTS.md", "GEMINI.md", ".agents/rules/hook-guard.md")
    c.ok(
        all(f not in files3 for f in code_files),
        "AGENTS.md, GEMINI.md, and .agents/rules/hook-guard.md are left uncommitted on content-only run",
        str(files3),
    )
    c.ok(
        "outside the content folders" not in r3.stdout,
        "AGENTS.md, GEMINI.md, and .agents/ are NOT reported as outside content/code folders",
        r3.stdout,
    )
    c.ok(
        "3 change(s)" in r3.stdout and "uncommitted" in r3.stdout,
        "pending CODE changes in AGENTS.md, GEMINI.md, .agents/ are reported as left uncommitted",
        r3.stdout,
    )

    r3_code = run(v3, "vault_push.py", "--no-push", "--code")
    c.ok(r3_code.returncode == 0, "vault_push --no-push --code succeeds", r3_code.stdout + r3_code.stderr)
    files3_code = git(v3, "show", "--name-only", "--format=", "HEAD").stdout.splitlines()
    c.ok(
        all(f in files3_code for f in code_files),
        "AGENTS.md, GEMINI.md, and .agents/rules/hook-guard.md are committed when --code is passed",
        str(files3_code),
    )
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
