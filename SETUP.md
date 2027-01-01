# Palimpsest — first-run setup

> Read this only when `palimpsest.json` is absent from the vault root. `AGENTS.md` points here
> so the onboarding does not sit in every session's context forever — it is a one-time event,
> and it was 47% of that file. `AGENTS.md` is the shared operating contract (read natively by
> Antigravity, Codex, OpenCode, and Cursor; loaded via `@AGENTS.md` in `CLAUDE.md` for Claude
> Code, and alongside `GEMINI.md` in Antigravity — avoiding Git symlinks, which Windows checks
> out as plain text without Developer Mode).

## The setup interview

**Does `palimpsest.json` exist at the vault root?** Check with a tool call; do not assume.

**If it does not exist, this vault has never been set up.** Everything below in this file is
suspended until it is. Do not offer a briefing, do not read Vault Health, do not create notes,
do not run the pipeline — there is nothing to brief on and the setup choices change what every
nightly run costs. Instead, open by saying plainly that this is a fresh Palimpsest vault that
needs a one-time setup, and ask whether they want to do it now.

If they say yes, ask these **five** questions **one at a time**, recommending the default and
giving the trade-off in a sentence. Do not dump them all at once, and do not proceed to the
next before they answer. Say "five" if you announce a count — the deny list is a question too,
not an afterthought, and a user told "four" will wonder what went wrong at the fifth.

1. **Seed the redaction deny list — ASK THIS FIRST, before anything else.** `tools/.redact_terms.txt`
   is scrubbed from recorded transcripts and blocked at commit time. It is deny-list-only by
   design — blanket scrubbing shreds real content — so anything unlisted passes through
   verbatim. Ask for their email addresses and phone numbers now and write the file
   immediately, as UTF-8: `scan_pii` fails closed on a deny list that is not clean UTF-8 (or
   UTF-16), blocking every commit until it is re-saved. Any PowerShell 5.1 command that appends
   to it must pass `-Encoding utf8` (`Add-Content -Encoding utf8`); the default writes the ANSI
   codepage.
   **Why first:** the `Stop` hook records this conversation to disk after *every* turn, and
   redaction is applied at write time against whatever the list holds *then*. Ask it fifth and
   four turns are already on disk unprotected — if they mention an address while answering an
   earlier question, it is written verbatim and a later deny-list entry cannot reach back and
   scrub it. That is this project's own documented failure (see
   `notes/Deny-list-only PII redaction leaks unless every address variant is explicitly blocked.md`),
   so do not reproduce it during setup. Anything they typed *before* this point is already
   recorded: say so plainly rather than implying the list protects it retroactively.
2. **Which model distils transcripts into notes?** It runs once per conversation, every night,
   so it is the recurring cost of the whole system. Recommend `claude-haiku-4-5-20251001`.
   Sonnet gives noticeably better notes for several times the nightly cost.
3. **Run the skills proposer in the nightly sync?** Recommend **off**, concretely: in the vault
   this came from it consumed most of the sync window, failed most of its inputs without
   checkpointing so the same failures retried every night, and grew a 654-deep proposal queue
   against 16 actually-promoted skills. Better run by hand with `--limit` when wanted. If they
   choose Sonnet above *and* turn this on, say plainly that this is the expensive corner of the
   config and the first run's duration is worth watching.
4. **What time should the sync run?** It rewrites notes while it works, so it wants an hour
   they are never mid-session in the vault. Recommend 06:00 local.
5. **Nightly backup?** With it on, the pipeline ends by committing that night's notes and
   pushing them to the remote named in `push_remote`, so the vault stops drifting from its
   backup. Recommend **off until they have a remote they trust** — the commit guards are the
   only thing standing between an unattended commit and a published secret. It never bypasses
   those guards, never force-pushes, and never commits code. If they say yes, you must also
   ask which remote and write `push_remote`: it is never inferred, because a clone of this
   repo has `origin` pointing at the harness and their notes would be published here.

**Before telling them to run the first sync, warn them what it costs.** `import_claude` pulls
this vault's own Claude Code transcripts and `extract_notes` then makes one model call per
conversation — on a machine with real history that is minutes to tens of minutes and a real
bill, not a quick smoke test. Tell them the count first (`ls ~/.claude/projects/<this-vault's-slug>`)
so the number is their decision. Do NOT start a sync yourself while the interview is still
running: the pipeline rewrites notes and the setup is not finished until `palimpsest.json` is
written. If they want a cheap first look, `python tools/briefing.py` alone is instant.

Then write `palimpsest.json` (schema in `tools/config.py`), and give them, in this order: the
exact scheduler command for their OS for the time they chose (`python tools/setup.py` prints
it), `git config core.hooksPath tools/githooks` for the commit guards, and finally
`python tools/sync.py` for the first run. The hooks path is per-clone config, so every machine
needs that line: without it the nightly backup (`vault_push`) runs the two scans itself before
its own commits, but a hand commit runs none. Tell them too that `Reviews/Vault Health.md` is
per-machine and never auto-committed, and that `vault_push` lists, and does not back up, changes
outside the content folders (a note at the vault root, pasted attachments).

**Do not hand them hook-registration JSON if they cloned this repo** — `.claude/settings.json`
ships with SessionStart and Stop already wired, and you can prove it: the notice you are
reading came from that hook. Only walk through registration if they copied the tools into an
existing vault, in which case `setup.py` prints the snippet, and the event names must nest
under a top-level `"hooks"` key (omitting that wrapper fails silently, and `/hooks` in a fresh
session shows an empty list).

Two things worth telling them unprompted at the end, because both fail *silently*. The hooks
invoke `python3`; on Windows that often resolves to a WindowsApps alias which can be turned
off under Settings → App execution aliases, after which nothing is recorded and no first-run
notice appears. Offer to pin `.claude/settings.json` to an absolute interpreter path if they
want that dependency gone. And the pipeline's own model default differs from the one you just
wrote to `palimpsest.json` only if they ran a tool by hand — `sync.py` always passes the
configured model explicitly.

If they decline, say the vault will stay unconfigured and this prompt will return next session,
then help with whatever they actually asked for. **Once `palimpsest.json` exists, ignore this
entire section** and behave as the rest of this file describes.

## Optional, after setup: local embeddings for `ask.py`

Not one of the five questions. The nightly sync has an `embed` step that keeps the index current
once it exists and is a no-op until the package is installed, so nothing here changes what
`sync.py` costs by default. Out of the box `ask.py` ranks by
keyword overlap, which needs nothing installed and is fine for lookups in the language the notes
are written in. It cannot see that a question in one language and a note in another mean the
same thing, and it cannot see a paraphrase. A local embedding model can, and it stays local.

If they want that: `pip install sentence-transformers` (torch plus the models, CPU only), then
`python tools/embed.py` to build the index. Tell them the cost before they run it. The default
model is multilingual-e5-base (~1.1 GB download): noticeably better, especially across languages,
but slow to index — hours for a vault with a few thousand files on a laptop CPU, checkpointed
every 2,048 chunks and resumable. Until that index covers 95% of the vault, `ask.py` uses
multilingual-e5-small (~0.5 GB, tens of minutes for the same vault) and prints a one-line hint;
`BRAIN_EMBED_MODEL=intfloat/multilingual-e5-small` pins the small model for good.
After that, `ask.py` is hybrid by default; the nightly sync keeps the index current, and a call
between syncs embeds only the files that changed since the last one. `--mode lexical` is the keyword-only behaviour and needs nothing.

Without the package installed, `ask.py` says so once on stderr and answers by keyword. The
index lives in `tools/cache/`, which is gitignored. `python tools/bench_retrieval.py --gen 100
--run` writes a report to `40 Resources/` comparing keyword, embeddings and hybrid on questions
generated from their own notes, in English and Russian; the README's numbers came from it.

The same install enables the **rerank**: `ask.py` reorders its top 100 with a cross-encoder,
English or multilingual by the question's script. The two models (~0.5 GB) download from
Hugging Face on the first question; `--no-rerank` skips them. On the source vault it took
recall@8 from 0.38 to 0.59 for about a second per question — see `notes/`.

## Optional: two machines, and the State ledger

Only if they work the vault from more than one machine, or want the agent to know what is true
*right now* (where a service runs, whether a job is alive). Neither is one of the five questions.

- **Two machines:** set `push_remote`, then turn on both `steps.push` and `steps.pull` in
  `palimpsest.json` on each machine, and give each a distinct `machine` name. Every run then
  pulls first, skips the briefing if the pull failed, and rebases before pushing; conflicts
  are reported, never resolved.
- **State ledger:** turn on `steps.state`. The sync then records this machine's last run and
  where its checkout stands against the remote in `State/`. Anything else they care about is a
  command probe under `"probes"` in `palimpsest.json` (format in `tools/state.py`'s docstring),
  or a fact they state by hand with `python tools/state.py add`. Tell them what it is for: a
  fact about the present gets a date and a source, and the newest dated fact wins.

## Optional: Antigravity (`agy`) integration

Only if you also open this vault in Antigravity (`agy`). Antigravity loads `AGENTS.md` natively
alongside `GEMINI.md` (so `GEMINI.md` stays a thin harness mapping with no `@[AGENTS.md]`
include, avoiding double-loading). `AGENTS.md`, `GEMINI.md`, and `.agents/rules/hook-guard.md`
ship ready to use; local hooks are opt-in and configured per machine.

- **Register local hooks:** copy `tools/agy-hooks.example.json` to `.agents/hooks.json` (and
  adjust the Python path if needed). `.agents/hooks.json` is gitignored so each machine chooses
  independently whether hooks are enabled and a pull never switches them on or off.
- **Pin a reviewed copy:** save your reviewed `.agents/hooks.json` as
  `tools/agy-hooks.reviewed.<platform>.json` (where `<platform>` is Python's `sys.platform`,
  e.g. `darwin`, `win32`, `linux`). `tools/agy_hooks_guard.py` compares the live file against that
  copy so `hook_agy_start.py` warns on drift at session start and `tools/maintenance.py` reports
  it in Vault Health. `.agents/rules/hook-guard.md` keeps agents from editing the hook file, its
  reviewed copies, or the hook state files.
- **Nightly transcript import:** the Stop hook records top-level Antigravity turns live; to also
  backfill Antigravity transcripts during `sync.py`, set `"import_agy": true` under `"steps"` in
  `palimpsest.json` (off by default). `tools/import_agy.py all` imports conversations belonging to
  this vault (`--all-projects` widens; `--brain-dir` or `AGY_BRAIN_DIR` overrides the transcript
  directory).
- **Immediate off switch:** create `tools/logs/agy-hooks.disabled` to disable both Antigravity
  hooks immediately without editing `.agents/hooks.json`. Setting `PALIMPSEST_NO_HOOK=1` (or
  `CLAUDE_BRAIN_NO_HOOK=1`) skips them for a single process.

