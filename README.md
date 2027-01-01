<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/banner-dark.svg">
    <img src=".github/assets/banner-light.svg" alt="Palimpsest" width="640">
  </picture>
</h1>

<p align="center">
  <em>Conversations in, atomic notes out — a self-distilling Obsidian vault for Claude Code,
  Antigravity, and other <code>AGENTS.md</code>-aware agents, plus several months of notes on everything that went wrong building it.</em>
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-c8623a?style=flat-square&labelColor=3a2717"></a>
  <img alt="Tested on macOS and Windows 11" src="https://img.shields.io/badge/tested%20on-macOS%20%C2%B7%20Windows%2011-b9995c?style=flat-square&labelColor=3a2717">
  <img alt="No API key: model calls go through the local claude CLI" src="https://img.shields.io/badge/API%20key-none%20needed-b9995c?style=flat-square&labelColor=3a2717">
</p>

A palimpsest is a manuscript scraped down and written over, the earlier text still faintly
readable underneath. That is what this does to a working log: sessions are captured verbatim,
distilled into atomic notes, linked into maps of content, deduplicated, reviewed weekly, and
surfaced back to the agent that produced them.

It runs against a real vault, daily, and has done since June 2026.

## What it actually does

A `Stop` hook records every Claude Code session into the vault as a conversation note, live,
after each turn. A nightly pipeline then distils those transcripts into **atomic notes** (one
idea, in your own words, with frontmatter and tags), wires each new note into the relevant map
of content and its nearest siblings, proposes reusable **skills** — "when X, do Y, because Z" —
into a review queue, regenerates a vault-health report, flags likely duplicate notes, writes a
weekly review, and refreshes the daily briefing. A `SessionStart` hook feeds that briefing back
in, so the next session opens already knowing what is stale, what rolled over, and what you
were last working on. `AGENTS.md` holds the shared operating contract so multiple harnesses
(Claude Code via a thin `@AGENTS.md` shim in `CLAUDE.md`, Antigravity via native `AGENTS.md`
loading alongside `GEMINI.md`, plus Codex, OpenCode, and Cursor) share the same vault rules
without Git symlinks (which Windows checks out as plain text without Developer Mode).
Antigravity (`agy`) also ships per-machine hooks (`hook_agy_start.py`, `hook_agy_stop.py`) for
session open and live turn recording, and `import_agy.py` backfills transcripts when enabled.

Two ways to ask it things. `ask.py` ranks every note twice — by keyword overlap and by a local
multilingual embedding model — fuses the two rankings by rank position, feeds the best handful
to a model and answers with citations; right for lookups, and it works in a second language
because the embedding half does. A cross-encoder then rereads the top 100 against the question
and reorders them — English and multilingual models, picked by the question's script. That
whole half is opt-in (`pip install sentence-transformers`, CPU only, nothing leaves the
machine) and without it `ask.py` is plain keyword search. A question that names something the
State ledger tracks gets the ledger's dated facts first, before any note. `rlm.py` is the other shape: the corpus
stays a *variable* in a sandboxed Python REPL, and a root model that never sees the vault
writes code to slice it and fans stateless sub-agents out over the slices. Context cost stays
flat in corpus size, so it answers questions whose evidence is spread across hundreds of
transcripts — "how did my thinking on X change", "audit every claim of type Y". The idea is
borrowed from Prime Intellect's Prime Agent; the self-modifying half of that design is
deliberately *not* borrowed, for reasons in the notes.

No API key. Every model call shells out to the local `claude` CLI under your existing login.

## Why it is shaped this way

The code is a few thousand lines of Python and you could write something like it in a weekend.
What took months was learning which of the obvious designs are wrong. Those are in
[`notes/`](notes/), each one written the day something broke:

- **The skills loop proposes; a human promotes.** An agent that reads its own trajectory and
  edits its own prompts is a proposal queue with the promotion gate deleted, and the gate is
  the only part that was load-bearing.
- **Extraction quality collapses under naive volume**, and deduplication is a judgment call —
  so the dedupe step *flags* candidates instead of merging them.
- **Redaction is deny-list-only on purpose**, because blanket email and number scrubbing
  shreds real content — and that choice leaks unless every variant is listed.
- **A deny list that only runs in one writer is not a policy.** Redaction lived inside the
  transcript recorder, so hand-written notes walked straight past it. Enforcement moved to the
  commit hook, the one chokepoint every writer crosses.
- **A sandbox that can call an LLM has egress**, so read scope is send scope. Blocking sockets
  contains nothing when the harness itself hands the sandboxed code a model call.
- **A Python audit hook is not a boundary against code in the same interpreter.** Model-written
  code rebound the hook's allowed roots and read outside the vault. On macOS the REPL now runs
  under `sandbox-exec` (no network, no reads under `/Users` beyond the vault and the Python
  install, no writes outside scratch); on Linux and Windows the hook — hardened, but in-process —
  is all there is, and `rlm.py` says so when it starts.
- **Generated blocks are not durable state.** The daily briefing is regenerated output; a
  checkbox ticked inside it is silently overwritten on the next run.
- **A task has more than one copy, and nothing links them.** A ledger fact, a line in a tracker
  note and the daily checkbox can each record the same intention; update one and the other two
  still read as open. An email sent one evening was reported as unsent the same night, from the
  two copies nobody had touched, and the rolled-over list had carried finished items for weeks.
  The copies are not kept in step. They say when they have gone stale: the briefing marks a
  rolled-over task whose day has passed or that is a week old, and the ledger flags a `next` or
  `deadline` whose date has passed, in `state.py lint`, in the State Register and in the opener.
- **Word overlap cannot see a reworded duplicate.** "GramJS FloodWaitError carries the wait
  duration on `.seconds`" and "…carries the wait on `.seconds`" are the same note twice and
  score 0.13 lexically. `semantic.py` compares meaning instead — TF-IDF plus a truncated SVD,
  on numpy alone, no model download — and similarity turns out *not* to be monotonic in
  usefulness, so the rule is a semantic threshold **plus** a lexical floor.
- **Max over chunks favours long documents.** Scoring a file by its best chunk's cosine hands a
  1,000-chunk transcript a thousand draws at the noise ceiling and a one-paragraph note a single
  draw. The first embedding benchmark on this vault put 230 of 320 top-8 slots on raw
  transcripts and ranked the notes distilled from them around 200th, *below keyword search*.
  A penalty in ln(chunks) took English recall@8 from 0.23 to 0.48 by itself.
- **Rank fusion with a noise list loses to the good list alone.** Reciprocal rank fusion needs no
  calibration between a term count and a cosine, but it gives every list an equal vote. A
  Russian question against English notes yields a keyword list that is noise, and equal-weight
  fusion scored below embeddings alone. Weighting the keyword lane at 0.3 keeps its wins on
  exact identifiers: recall@8 of 0.58 English / 0.25 Russian against 0.31 / 0.02 for keyword
  search, on 150 notes × two languages of synthetic questions (`bench_retrieval.py` regenerates
  the whole table on your own notes).
- **A reranker beat a whole memory server** — on retrieval over already-distilled notes, a 291-note
  subset and synthetic questions, one run. Hindsight — LLM fact extraction, background
  consolidation, four-way recall and a reranker — put the right note first more often than plain hybrid did. A per-stage
  look showed the win was its reranker, and its default one sank Russian recall@8 to 0.12. The
  same class of model on `ask.py`'s own candidates, routed by language, scored recall@1 0.67
  against its 0.51, with no LLM calls, at a tenth of the latency. On the full vault, reranking
  20 / 100 candidates gives recall@8 0.46 / 0.59, against 0.38 for hybrid alone.
- **State belongs in dated facts, not prose.** A months-old paragraph in an always-loaded file
  said a service was down and outranked two current notes. `state.py` keeps where-things-run as
  append-only facts with two clocks and a deterministic fold, and probes that append only on
  change. Its own first audit found it lying three ways — each machine read the other as stale,
  the git probe said "level" over unpushed work, and a laptop's DNS outage became "server
  unreachable" — and the fix for the last had to be a verified TLS handshake, because behind a
  TUN proxy a TCP connect to nowhere succeeds.
- **A union merge never fails, so it never tells you.** Two machines rendered the same daily
  note, a union merge kept both briefing blocks, and nothing complained. Union is for
  append-only files whose readers ignore order; everything regenerated gets a pull-first guard
  and byte-identical renders instead — or, like `Reviews/Vault Health.md`, which carries one
  machine's counts and a timestamp, is per-machine and never auto-committed.
- **Notes rarely rot; memory does.** Extraction already discards temporary state, so shelf-life
  labelling finds little in `10 Notes/`. The perishable claims live in Claude's memory
  directory, which is loaded into context every session and asserts deployment state as fact —
  one entry insisted its author was abroad for 47 days after they came home.
- **Verification expires too.** Confirming a claim still true resets its clock rather than
  exempting it forever; "still live" is itself perishable.

## Quickstart

The clone is a working vault. `AGENTS.md` holds the shared operating contract, and `CLAUDE.md`,
`.claude/settings.json`, and `GEMINI.md` ship configured, so opening a Claude Code, Antigravity,
or other `AGENTS.md`-aware session in it walks you through setup on the first turn.

```bash
git clone <this repo> && cd palimpsest
git config core.hooksPath tools/githooks     # secret + PII commit guards, per clone: without it
                                              # vault_push runs both scans itself; a hand commit, none
claude                                        # first session: it will offer setup

# or just double-click the launcher in the vault root:
#   Claude Code.cmd   (Windows)      ./claude-code.sh   (macOS / Linux)
# both cd to the vault from their own location, so they survive it being moved

python tools/setup.py                      # five decisions; prints your OS's scheduler command
python tools/sync.py                       # the whole pipeline, idempotent
python tools/ask.py "what did I decide about X?"
python tools/rlm.py --steps 8 --subagents 20 "how has my thinking on X changed?"

pip install sentence-transformers          # optional: local embeddings for ask.py (~1 GB, CPU)
python tools/embed.py                      # build the index once; later runs embed only what changed
python tools/bench_retrieval.py --gen 100 --run   # keyword vs embeddings vs hybrid (+rerank), on YOUR notes

python tools/state.py register my-api --kind service --hot   # the State ledger: what is true right now
python tools/state.py add my-api host server-1 --source "[[Deploy notes]]"
python tools/state.py show my-api                  # current value, when, who, why, what it superseded
python tools/state.py probe                         # built-in probes + any declared in palimpsest.json
python tools/state.py lint                          # contradictions, stale observations, overdue next/deadline

python tests/run_all.py                    # regression tests: throwaway vaults, no claude calls;
                                           # run on macOS and Windows 11, not yet on Linux. With
                                           # sentence-transformers installed, one test loads real
                                           # embedding and rerank models (~1 GB on first run; set
                                           # HF_HUB_OFFLINE=1 once they are cached to stay offline)
```

You can skip `setup.py` entirely: with the hooks registered, an unconfigured vault makes the
SessionStart hook hand the *agent* the same five questions, and it walks you through them
conversationally and writes `palimpsest.json` for you. That is the intended path — the
interface to this thing is a conversation, so onboarding may as well be one. The five choices
are the extraction model (the recurring nightly cost), whether the skills proposer runs in the
pipeline, when the sync fires, whether to back up nightly to a remote you name, and what
goes in the redaction deny list; each default is
argued rather than assumed, in `tools/config.py`.

`sync.py` runs each step under a hard timeout, records `ok`/`failures` to
`.sync_status.json` (an unreadable `palimpsest.json` is a `config` failure: that run fell back to
defaults, with pull, push and state off), and is safe to run repeatedly — every step no-ops when
nothing changed.
Drive it from a real daily scheduled job, not a logon-triggered shortcut.

**Nightly backup is opt-in.** With `steps.push` enabled, the pipeline ends by committing the
night's content and pushing it, so a vault that syncs automatically stops drifting from its
remote. It never uses `--no-verify` (the secret and PII guards run exactly as on a human
commit, and a block aborts the push), never force-pushes or resolves divergence, and never
auto-commits anything under `tools/` — a 06:00 job should not immortalise a half-finished edit.
On a clone where `core.hooksPath` is not `tools/githooks` (it is per-clone config, so a second
machine starts without it) it runs the two scans itself before committing and says so.
`Reviews/Vault Health.md` is rendered per machine and never auto-committed. A change outside the
content folders, `tools/` and the root config — a note at the vault root, Obsidian's pasted
attachments — is never staged; each run lists it as not backed up (move it into a content
folder, commit it by hand, or gitignore it).

**Two machines on one vault** work since 2026-09: turn on `steps.pull` as well, and each run
starts by rebasing onto the remote, skips the briefing if that pull failed (so neither machine
renders today's note on a stale tree), and ends by committing, rebasing again and pushing. A
conflict is aborted and reported, never resolved; a per-machine lock keeps the session-start
pull and the scheduled run from racing. `state.py station take` / `release` records which
machine is working by hand, if you want that convention.

Set `push_remote` in `palimpsest.json` to your own vault's remote. It is deliberately not
inferred: if you cloned this repo and are using the clone as your vault, `origin` points at
*this* project, and an unconfigured push would publish your private notes here. For that same
reason a clone-as-vault should un-ignore `Daily/` and `Reviews/` — they are gitignored so the
harness does not ship generated notes, and `vault_push` will tell you it is skipping them.

## Layout

`tools/` holds the pipeline: `import_claude.py`, `hook_record.py`, `import_agy.py` and
`hook_agy_stop.py` capture, `extract_notes.py` and `extract_skills.py` distil, `link_notes.py`
wires, `maintenance.py`, `dedupe.py` and `weekly_review.py` report, `briefing.py`,
`hook_session_start.py` and `hook_agy_start.py` close the loop, `agy_hooks_guard.py` (with
`agy-hooks.example.json` as the per-machine template) guards Antigravity's hook config against
drift, `ask.py`, `embed.py` and `rlm.py`/`rlm_worker.py` retrieve (`bench_retrieval.py` scores the
first two), `state.py` keeps the State ledger, `vault_push.py` backs up and syncs machines,
and `redact.py`, `scan_secrets.py` and `scan_pii.py`
keep private strings out of git — in file names as well as contents. `tests/` holds
regression scripts that need only the standard library and git, plus numpy for the three that drive embed.py (test_embed_pick_model.py, test_review_0930_retrieval.py, test_review_1002_embed.py; test_ask_rerank.py runs only with sentence-transformers installed and skips otherwise); most build throwaway git vaults, and none calls claude. `templates/` holds the note schemas. `AGENTS.md` is the canonical operating protocol — the part that makes an agent behave like the
vault's brain rather than a chatbot standing next to it (with `SETUP.md` holding the one-time
onboarding, so it costs no context once configured). It is read natively by Antigravity, Codex,
OpenCode, and Cursor; `CLAUDE.md` is a thin Claude Code shim (`@AGENTS.md` plus Claude Code
notes), and `GEMINI.md` is a thin Antigravity mapping loaded alongside `AGENTS.md` (with no
`@[AGENTS.md]` include that would double-load, and no Git symlinks since Windows checks them out
as text files). `.agents/rules/hook-guard.md` keeps agents off Antigravity's per-machine hook
config.

## Limitations, honestly

Built for Windows with Obsidian and a PARA layout, so paths and a couple of process details
assume that. This release was tested on macOS and on Windows 11 (Python 3.13, Git for Windows,
`core.autocrlf=true`, a Cyrillic user profile); it has not been run on Linux. On Windows the
suite passed both as installed — UTF-8 mode off, a cp1251 code page, no Unix tools on PATH — and
from Git Bash: 39 of its 40 scripts on commit `4d039f6` (2026-10-04), and the fortieth, the
reranker test, a few commits earlier (the test machine no longer had the models cached);
`ask.py` has since changed in how it starts the model and in its STATE block, not in how it
ranks, and that test has not been rerun there. The commits since were run there as they landed,
in cmd with and without UTF-8 mode: every script but the reranker test passed on the trees of
`3a4b668` (42 scripts) and `c67aa5f` (43); under Git Bash only the tests new in each. The
fresh-clone checks are from that earlier run too, before the last changes to the backup, the
extractors, `rlm.py`, the briefing and the ledger: the git hook blocked a staged key; the commit guards blocked a deny-listed name appended to
a UTF-16 note in UTF-8 (by `cmd`) and to a UTF-8 note in cp1251 (by PowerShell's `Add-Content`),
and the cp866 reading with hand-built bytes only; and the ledger, a lexical `ask.py`, the redact
CLI and the line-ending repair ran.
Some checks cannot run on Windows: the symlink checks skip unless the account may create symlinks
(admin or Developer Mode; no account tested had that right), the lock-takeover check skips because
Windows will not delete a file its holder keeps open, one TLS check skips without the `openssl`
CLI (Git Bash has it), two code-page checks of `config.py --check` skip because `LC_ALL` does not
pick the code page on Windows (their `PYTHONIOENCODING` cases run instead), and the checks of
POSIX- and macOS-only pieces — the hook's fresh-clone commit, file modes and the executable bit,
the cron line, `claude-code.sh`, `rlm.py`'s sandbox — are not run there (a few such checks report
a pass without that part). Not run on Windows yet: the scheduled nightly sync with its hidden
console windows, any real `claude` call (an `ask.py` answer, extraction, `rlm.py`,
`bench_retrieval.py --gen`; the tests stand in a stub for it), an embedding index build over a
real vault (the reranker test builds one over a handful of notes), and a live push and pull
between two machines (the suite's two-machine checks use local remotes).

The commit guards (`scan_secrets.py`, `scan_pii.py`) and the redact CLI read clean UTF-8 (valid,
no control byte but tab, form feed and line ends) one way. Anything else is also read as UTF-8
without its NULs, cp1251, cp1252, cp866, and UTF-16 in both byte orders from byte 0 and byte 1;
there only credentials and block-tier deny entries count (a `re:` pattern, an address, a 7+ digit
number, an alphabetic term of 5+ characters), not short terms or the scanner's warn-tier rules.
Not read: KOI8-R, ISO-8859-5, Mac Cyrillic/Roman, cp437/cp850/cp855 and other code pages;
code-page or BOM-less UTF-16 text whose bytes happen to be valid UTF-8 (a short CJK string can
be; about a quarter of CJK characters are, alone); a value split across two encodings; in BOM-less
UTF-16, a listed number or a token directly followed by U+0000 and then a digit or letter; a
UTF-16 character with byte 0x0A in it where a 1 MB run ends. A file that starts as a known binary format does (PNG, JPEG,
GIF, PDF, ZIP, MP4 and the like; the list is in `scan_secrets.py`) is read the usual way alone,
as is a text file that begins with such a header; binary formats not on the list (TIFF, WebM, old
Office files) are read every way, about six times slower, and a long Cyrillic term can match
their bytes by chance. One false alarm is possible in UTF-16 text: a listed number matches digits
followed by a Cyrillic letter whose low byte is a digit. And one miss: a line the allow list
exempts is exempt in every reading of its bytes, so a key that only another reading shows there
passes. One control character (a terminal colour code) makes a note not clean, which costs time:
the run of up to 1 MB that holds it is read eight more ways, so the guards take up to about six
times as long on a 1 MB note (half a second to a second more on a laptop) and about twice as long
on a 5 MB one; the redact CLI re-reads all of its output and takes three to seven times as long. A deny list that cannot be read, or holds a line that is not clean UTF-8 or
UTF-16 or a pattern that does not compile, blocks every commit and the redact CLI; the session
recorder still writes its note (credentials masked; with an unreadable list, terms not) and says
so on stderr. A FIFO in the deny list's place hangs all three. `briefing.py` and
`weekly_review.py` read a task line up to where UTF-16 begins: after a UTF-16 append to a line
with no line end, one stray character can stay on the task and the appended task is not listed.

A declared probe whose command prints in a Windows code page needs that code page named as its
`"encoding"` (default UTF-8; the format is in `tools/state.py`): a first line that does not decode
is recorded as a probe error, not as a garbled value. A vault cloned before `.gitattributes` pinned
the hook and shell scripts to LF keeps a CRLF `pre-commit`, which refuses every commit on
Windows: after pulling those rules, run `python tools/setup.py --fix-line-endings` once (every
`setup.py` run also does it). It rewrites only files pinned to `text eol=lf` — the hook and
`*.sh` — and only their line endings. Notes are left alone: an older checkout's CRLF notes
already read as unchanged to git, since their blobs are LF, and rewriting them would make the
embedding index re-embed the whole vault. A file already committed with CRLF stays CRLF; do not
renormalize `State/facts.jsonl` while another machine may append to it, because `merge=union`
then keeps both versions of every line. `rlm.py`'s read confinement is
OS-enforced on macOS only; elsewhere, treat the REPL as able to read what your user can. The skills extractor is disabled in the default pipeline — it burned most of a
sync window and failed most of its inputs without checkpointing, which is documented in
`sync.py` rather than quietly fixed. Extraction runs on a wall-clock timeout, so a long
absence takes several nightly runs to drain. That timeout stops the step, not what the step
started: a `claude` call in flight when the limit falls runs to its end, one call and minutes at
most, after the sync has reported the step TIMED OUT. Killing the step's whole process tree was
tried (2026-10-07) and withdrawn: the same kill reaches `git` in the pull and push steps, and a
`git` killed in the middle of a rebase leaves the rebase open with the uncommitted work parked
in its autostash, which the backup then refuses to touch until someone repairs it by hand.
Embeddings are opt-in and CPU-bound. The default
model, multilingual-e5-base, closes most of the cross-language gap (recall@8 with the rerank on
the full source vault: 0.78 English, 0.63 Russian, against 0.73 / 0.45 for e5-small), but its
first index over a large vault takes hours on a laptop CPU; until it covers 95% of the vault,
`ask.py` answers with the small model and says so, and the nightly sync builds the big one a
slice at a time. Russian still trails English. The rerank adds about a second per question and a
~0.5 GB model download on first use. Antigravity hooks (`hook_agy_start.py`, `hook_agy_stop.py`)
have been proven on macOS; the Windows atomic-lockfile fallback is unit-tested in the suite and
awaits a native Windows Antigravity run. Session openers (`hook_session_start.py`,
`hook_agy_start.py`) cap their output under 9,500 chars and `ask.py` caps injected State ledger
facts at 24,000 chars, each stating explicitly when trimmed. When the active interpreter lacks `sentence-transformers`, `ask.py` re-executes under another
Python holding it (or the interpreter in `PALIMPSEST_EMBED_PYTHON`) only when the embedding index
is ready (covering at least 95% of the vault); otherwise it prints a hint and answers by keyword
rather than stalling mid-question. Setting `"require_dot": true` on an entity in
`State/entities.json` keeps plain-word entity IDs from matching everyday prose in `ask.py` (the ID
then matches only as `<id>.<attr>`, while aliases match normally). None of this is a product; it
is one person's working system, published because the failure log is more useful than the code.

## Credit

Written by runa-tic. Claude Code was the environment it was built in and the subject it was built
around, which is also why the failure log exists.

MIT.
