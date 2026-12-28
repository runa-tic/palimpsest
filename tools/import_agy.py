#!/usr/bin/env python3
"""Import Antigravity (`agy`) CLI conversations into the Obsidian vault.

Reuses `import_claude.py`'s hardened atomic writer, redaction, and filename invariants
while adapting to Antigravity's JSONL transcript schema.

Notes land under:
  40 Resources/Claude Conversations/Antigravity/<project>/<date> <title> (<sid>).md

Using the same body structure as `import_claude.py` (`### 🧑 **Me**` /
`### 🤖 **Antigravity**` joined by `\\n\\n---\\n\\n`) keeps `extract_notes.py`,
`embed.py`, `ask.py`, `rlm.py`, `briefing.py`, and Obsidian queries working without changes.

Usage (from vault root):
  python3 tools/import_agy.py all                        # import this vault's AGY transcripts
  python3 tools/import_agy.py all --all-projects         # widen to every AGY project on this machine
  python3 tools/import_agy.py all --brain-dir <dir>      # override brain root (or set AGY_BRAIN_DIR)
  python3 tools/import_agy.py file <path> [--conversation-id ID] [--workspace DIR]
"""
from __future__ import annotations

import argparse
import base64
import glob
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

try:
    # UTF-8 whatever the code page, as callers read it, and backslashreplace: under "strict" a
    # surrogate (argv or a path that is not UTF-8) crashed the very error that carried it.
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
except Exception:
    pass

TOOLS = Path(__file__).resolve().parent
VAULT = TOOLS.parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import import_claude as ic  # noqa: E402

AGY_OUT_BASE = ic.OUT_BASE / "Antigravity"
DEFAULT_BRAIN_DIR = Path.home() / ".gemini" / "antigravity-cli" / "brain"
ERROR_LOG = TOOLS / "logs" / "agy-hook-errors.log"
ERROR_LOG_MAX_BYTES = 512 * 1024

# XML wrapper tags emitted inside Antigravity USER_INPUT rows.
_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_STRIP_TAGS = [
    re.compile(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", re.DOTALL),
    re.compile(r"<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>", re.DOTALL),
]

# Peer message blocks emitted inside Antigravity SYSTEM_MESSAGE rows (supports multiple blocks per row).
_PEER_MSG_RE = re.compile(
    r"\[Message\]\s+timestamp=(\S+)\s+sender=(\S+)\s+priority=\S+\s+content=(.*?)"
    r"(?=(?:\r?\n)+\[Message\]\s+timestamp=|\s*</SYSTEM_MESSAGE>\s*$|$)",
    re.DOTALL,
)

# Characters that are legal in filenames on some filesystems but break Obsidian [[wikilinks]].
_WIKILINK_UNSAFE = re.compile(r"[\[\]#^]")
_WIN_DRIVE_URI_RE = re.compile(r"^/([A-Za-z]:)(/|$)")
_WIN_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[/\\]")

# Trivial opening greetings that should not permanently freeze a note's filename on turn 1.
_TRIVIAL_GREETINGS = frozenset({
    "hi", "hey", "hello", "yo", "sup", "ping", "test", "ok", "okay", "k", ".", "..", "...",
    "gm", "morning", "go", "go ahead", "start", "continue", "привет", "ку", "ок",
})
MIN_TITLE_CHARS = 20

# Shrink guard thresholds: block partial/truncated overwrites, and only enter
# compaction-continuation mode when frontmatter explicitly records `continued_from` + `continuation_id`.
SHRINK_RATIO = 0.80
SHRINK_MIN_LOSS_CHARS = 500
CONTINUATION_CALLOUT = "> [!note] Transcript compacted — earlier turns preserved above"


def default_brain_dir() -> Path:
    """Resolve default Antigravity brain root, honoring AGY_BRAIN_DIR when set."""
    override = os.environ.get("AGY_BRAIN_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".gemini" / "antigravity-cli" / "brain"


def _resolve_error_log(error_log: Path | None = None) -> Path:
    if error_log is not None:
        return error_log
    override = os.environ.get("AGY_HOOK_ERROR_LOG")
    if override:
        return Path(override)
    return ERROR_LOG


def _log_issue(msg: str, error_log: Path | None = None) -> None:
    try:
        log_path = _resolve_error_log(error_log)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.exists() and log_path.stat().st_size > ERROR_LOG_MAX_BYTES:
            log_path.replace(log_path.with_suffix(log_path.suffix + ".1"))
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] import_agy: {msg}\n")
    except Exception:
        pass


def _sanitize_name(name: str, maxlen: int = 80) -> str:
    """Sanitize a filename/folder component and strip Obsidian wikilink-breaking chars ([ ] # ^)."""
    cleaned = _WIKILINK_UNSAFE.sub(" ", name or "")
    return ic.sanitize(cleaned, maxlen=maxlen)


def _safe_title_stem(title: str) -> str:
    """Turn a redacted title into a wikilink-safe filename stem (no [ ] # ^ or raw redaction brackets)."""
    return _sanitize_name(ic.title_stem(title), maxlen=80)


def _uri_to_path_str(uri: str) -> str:
    """Decode a file:// URI into a cross-platform path string (POSIX and Windows drive URIs)."""
    parsed = urlparse(uri)
    p = unquote(parsed.path, encoding="utf-8", errors="replace")
    if parsed.netloc and parsed.netloc.lower() not in ("", "localhost"):
        p = f"//{parsed.netloc}{p}"
    elif _WIN_DRIVE_URI_RE.match(p):
        p = p[1:]
    return p


def _path_basename(raw_path: str) -> str:
    """Return the final directory/file component for either POSIX or Windows path strings."""
    s = str(raw_path or "").strip().rstrip("/\\")
    if not s:
        return ""
    parts = [part for part in re.split(r"[/\\]+", s) if part]
    if not parts:
        return ""
    if len(parts) == 1 and re.fullmatch(r"[A-Za-z]:", parts[0]):
        return ""
    return parts[-1]


def _path_is_in_vault(candidate: str, vault_root: Path = VAULT) -> bool:
    """True when `candidate` is `vault_root` itself or a path inside it."""
    if not candidate:
        return False
    if os.name != "nt" and _WIN_DRIVE_PATH_RE.match(candidate):
        return False
    p = Path(candidate)
    if not p.is_absolute():
        return False
    try:
        v_res = vault_root.resolve()
        c_res = p.resolve()
    except OSError:
        return False
    if os.name == "nt":
        v_norm = os.path.normcase(str(v_res)).rstrip("\\/")
        c_norm = os.path.normcase(str(c_res)).rstrip("\\/")
        return c_norm == v_norm or c_norm.startswith(v_norm + os.sep)
    return c_res == v_res or v_res in c_res.parents


# ---------- protobuf wire-format string extractor (for batch workspace discovery) ----------

def _iter_protobuf_strings(buf: bytes, depth: int = 0):
    """Yield UTF-8 length-delimited strings from raw protobuf bytes (stdlib-only, no schema)."""
    if depth > 4:
        return
    i, n = 0, len(buf)
    while i < n:
        tag = 0
        shift = 0
        while i < n and shift < 35:
            b = buf[i]
            i += 1
            tag |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        else:
            break
        wire_type = tag & 0x07
        if wire_type == 0:  # varint
            while i < n and (buf[i] & 0x80):
                i += 1
            i += 1
        elif wire_type == 1:  # 64-bit
            i += 8
        elif wire_type == 2:  # length-delimited
            length = 0
            shift = 0
            while i < n and shift < 35:
                b = buf[i]
                i += 1
                length |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            else:
                break
            if length < 0 or i + length > n:
                break
            chunk = buf[i:i + length]
            i += length
            try:
                text = chunk.decode("utf-8")
                if text and all(ord(c) >= 32 or c in "\t\n\r" for c in text):
                    yield text
            except UnicodeDecodeError:
                pass
            # Always recurse (bounded by depth <= 4): a nested submessage whose first field
            # tag is 0x0a (field 1, wire type 2 == '\n') with printable length looks like UTF-8.
            yield from _iter_protobuf_strings(chunk, depth + 1)
        elif wire_type == 5:  # 32-bit
            i += 4
        else:
            break


def discover_workspace_paths(brain_dir: Path) -> list[str]:
    """Extract non-.gemini workspace/file paths from `messages/*.json` metadata or protobuf payloads."""
    msg_dir = brain_dir / ".system_generated" / "messages"
    if not msg_dir.is_dir():
        return []
    found: list[str] = []
    seen: set[str] = set()

    def _add(p: str) -> None:
        norm = p.replace("\\", "/")
        if "/.gemini/" in norm or norm.endswith("/.gemini") or not p.strip("/\\"):
            return
        if p not in seen:
            seen.add(p)
            found.append(p)

    for mf in sorted(msg_dir.glob("*.json")):
        if mf.name == "read.json":
            continue
        try:
            d = json.loads(mf.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        raw_ws = d.get("workspacePaths")
        if isinstance(raw_ws, list):
            for wp in raw_ws:
                if isinstance(wp, str) and wp.strip():
                    _add(wp.strip())
        sp = d.get("stepPayload")
        if not isinstance(sp, str) or not sp:
            continue
        try:
            raw = base64.b64decode(sp)
        except Exception:
            continue
        for s in _iter_protobuf_strings(raw):
            if s.startswith("file://"):
                p = _uri_to_path_str(s)
                if p:
                    _add(p)
    return found


def discover_workspace_from_brain(brain_dir: Path) -> str | None:
    """Extract the workspace folder name from `messages/*.json` `stepPayload` protobufs."""
    for p in discover_workspace_paths(brain_dir):
        name = _path_basename(p)
        if name:
            return name
    return None


def _has_user_message_file(brain_dir: Path) -> bool:
    """True if brain_dir has at least one `sender == 'user'` message JSON."""
    msg_dir = brain_dir / ".system_generated" / "messages"
    if not msg_dir.is_dir():
        return False
    for mf in msg_dir.glob("*.json"):
        if mf.name == "read.json":
            continue
        try:
            d = json.loads(mf.read_text(encoding="utf-8", errors="replace"))
            if isinstance(d, dict) and d.get("sender") == "user":
                return True
        except Exception:
            continue
    return False


# ---------- transcript parsing & chronological exact-duplicate dedupe ----------

def clean_user_input(raw_content: str) -> str:
    if not raw_content:
        return ""
    m = _USER_REQ_RE.search(raw_content)
    text = m.group(1) if m else raw_content
    for pat in _STRIP_TAGS:
        text = pat.sub("", text)
    return ic.clean_text(text)


def parse_peer_messages(raw_content: str) -> list[tuple[str, str, str]]:
    """Extract all (sender, timestamp, body) peer blocks from an AGY SYSTEM_MESSAGE row."""
    if not raw_content or "[Message]" not in raw_content or "sender=" not in raw_content:
        return []
    out: list[tuple[str, str, str]] = []
    for m in _PEER_MSG_RE.finditer(raw_content):
        ts, sender, body = m.group(1), m.group(2), m.group(3).strip()
        if sender.lower() == "system" or "/task-" in sender:
            continue
        if body.startswith("[Notice]"):
            continue
        cleaned = ic.clean_text(body)
        if cleaned:
            out.append((sender, ts, cleaned))
    return out


def parse_peer_message(raw_content: str) -> tuple[str, str, str] | None:
    """Return the first parsed peer message from a SYSTEM_MESSAGE row, or None."""
    msgs = parse_peer_messages(raw_content)
    return msgs[0] if msgs else None


def _row_signature(row: dict) -> str:
    """Stable hash of a step's renderable payload for exact-duplicate collapsing."""
    parts = [
        str(row.get("type") or ""),
        str(row.get("source") or ""),
        str(row.get("content") or ""),
        str(row.get("thinking") or ""),
        json.dumps([tc.get("name") for tc in (row.get("tool_calls") or []) if isinstance(tc, dict)]),
    ]
    return hashlib.sha1("\x00".join(parts).encode("utf-8", "replace")).hexdigest()


def load_agy_rows(jsonl_path: Path) -> list[dict]:
    """Read an AGY JSONL transcript, skipping GENERIC rows before JSON parsing,
    collapsing only exact duplicates `(step_index, type, signature)`, and ordering
    all surviving rows chronologically by `(created_at, file_pos)`.

    Real AGY transcripts can reuse `step_index` values hours apart for unrelated
    steps; keeping all distinct rows in chronological order preserves every turn.
    """
    raw_lines = jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
    unique: dict[tuple[int | None, str, str], tuple[str, int, dict]] = {}

    for pos, line in enumerate(raw_lines):
        s = line.strip()
        if not s:
            continue
        # Fast pre-filter: skip tool-output GENERIC lines before json.loads.
        if '"type":"GENERIC"' in s or '"type": "GENERIC"' in s:
            continue
        try:
            d = json.loads(s)
        except json.JSONDecodeError:
            continue
        if not isinstance(d, dict):
            continue
        rtype = str(d.get("type") or "")
        if rtype == "GENERIC":
            continue

        si = d.get("step_index")
        si_key = si if isinstance(si, int) else None
        sig = _row_signature(d)
        dedup_key = (si_key, rtype, sig)
        ts = str(d.get("created_at") or "")
        if dedup_key not in unique:
            unique[dedup_key] = (ts, pos, d)
        else:
            old_ts, old_pos, _ = unique[dedup_key]
            if (ts, pos) < (old_ts, old_pos):
                unique[dedup_key] = (ts, pos, d)

    ordered = sorted(unique.values(), key=lambda item: (item[0], item[1]))
    return [item[2] for item in ordered]


def extract_turns(
    rows: list[dict],
    include_thinking: bool = False,
    include_tools: bool = False,
) -> tuple[list[tuple[str, str]], str | None, str | None, str | None]:
    """Convert resolved AGY rows into (turns, first_ts, last_ts, model)."""
    turns: list[tuple[str, str]] = []
    first_ts = last_ts = model = None

    for d in rows:
        t = d.get("type")
        src = d.get("source")
        ts = d.get("created_at")

        if t == "USER_INPUT" and src == "USER_EXPLICIT":
            txt = clean_user_input(str(d.get("content") or ""))
            if txt:
                if ts:
                    first_ts = first_ts or ts
                    last_ts = ts
                turns.append(("user", txt))

        elif t == "PLANNER_RESPONSE" and src == "MODEL":
            model = model or d.get("model")
            parts: list[str] = []
            if include_thinking:
                th = str(d.get("thinking") or "").strip()
                if th:
                    parts.append("> [!note]- 💭 Reasoning\n> " + th.replace("\n", "\n> "))
            content = ic.clean_text(str(d.get("content") or ""))
            if content:
                parts.append(content)
            if include_tools:
                tcs = d.get("tool_calls") or []
                names = [f"`🔧 {tc.get('name', 'tool')}`" for tc in tcs if isinstance(tc, dict) and tc.get("name")]
                if names:
                    parts.append(" ".join(names))
            rendered = "\n\n".join(p for p in parts if p)
            if rendered:
                if ts:
                    first_ts = first_ts or ts
                    last_ts = ts
                turns.append(("assistant", rendered))

        elif t == "SYSTEM_MESSAGE":
            # Drop SessionStart hook injections.
            if src == "SYSTEM_SDK":
                continue
            raw_c = str(d.get("content") or "")
            if "<!-- agy-opener" in raw_c or "injected by a SessionStart hook" in raw_c:
                continue
            if src == "SYSTEM":
                for sender, pts, pbody in parse_peer_messages(raw_c):
                    if ts:
                        first_ts = first_ts or ts
                        last_ts = ts
                    sender_short = sender[:8] if len(sender) > 16 else sender
                    quoted = pbody.replace("\n", "\n> ")
                    callout = f"> [!info]- From `{sender_short}` ({ic.iso_to_dt(pts) or pts})\n> {quoted}"
                    turns.append((f"peer:{sender_short}", callout))

    return turns, first_ts, last_ts, model


# ---------- note discovery, guards & title selection ----------

def find_existing_agy_note(sid: str, preferred_folder: Path, out_base: Path = AGY_OUT_BASE) -> tuple[Path, str] | None:
    """Locate an existing AGY note for `sid` in `preferred_folder` or any sibling project folder."""
    if not sid:
        return None
    hit = ic.existing_note(preferred_folder, sid)
    if hit:
        return preferred_folder, hit
    if out_base.exists():
        matches = sorted(
            out_base.glob(f"*/* ({glob.escape(sid)}).md"),
            key=lambda q: q.stat().st_mtime,
            reverse=True,
        )
        if matches:
            return matches[0].parent, matches[0].name
    return None


def _read_existing_meta_and_body(path: Path) -> dict:
    """Return parsed frontmatter fields and body without frontmatter for an existing note."""
    meta = {
        "truncated": False,
        "started": "",
        "ended": "",
        "continued_from": "",
        "continuation_id": "",
        "body": "",
    }
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    except OSError:
        return meta
    if raw.startswith("---\n"):
        end = raw.find("\n---\n", 4)
        if end != -1:
            fm_txt = raw[4:end]
            meta["body"] = raw[end + 5:].strip()
            meta["truncated"] = bool(re.search(r"^truncated:\s*true\s*$", fm_txt, re.M | re.I))
            for key in ("started", "ended", "continued_from", "continuation_id"):
                m = re.search(rf"^{key}:\s*(.+?)\s*$", fm_txt, re.M)
                if m:
                    meta[key] = m.group(1).strip()
            return meta
    meta["body"] = raw.strip()
    return meta


def _is_substantive_title_source(text: str) -> bool:
    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if not first_line:
        return False
    norm = re.sub(r"[^\w\s.]", "", first_line.lower()).strip()
    if norm in _TRIVIAL_GREETINGS:
        return False
    return len(first_line) >= MIN_TITLE_CHARS or len(first_line.split()) >= 3


def pick_title(turns: list[tuple[str, str]], has_existing: bool, allow_short: bool = False) -> str | None:
    """Choose a durable title. Returns None to delay first write on a trivial turn-1 greeting."""
    user_texts = [txt for role, txt in turns if role == "user"]
    for txt in user_texts:
        if _is_substantive_title_source(txt):
            first_line = next((ln.strip() for ln in txt.splitlines() if ln.strip()), txt)
            return ic.cut_title(ic.redact_title(first_line))

    for role, txt in turns:
        if role.startswith("peer:"):
            lines = [ln.lstrip("> ").strip() for ln in txt.splitlines()[1:] if ln.lstrip("> ").strip()]
            if lines:
                return ic.cut_title(ic.redact_title(lines[0]))

    if not has_existing and not allow_short and len(turns) <= 2:
        return None

    if user_texts:
        best = max(user_texts, key=len)
        first_line = next((ln.strip() for ln in best.splitlines() if ln.strip()), best)
        return ic.cut_title(ic.redact_title(first_line))
    return "Untitled"


def infer_conversation_id(transcript_path: Path, explicit_id: str | None = None) -> str:
    if explicit_id:
        return explicit_id.strip()
    parts = transcript_path.resolve().parts
    for i, part in enumerate(parts):
        if part == "brain" and i + 1 < len(parts):
            return parts[i + 1]
    return transcript_path.parent.parent.parent.name or transcript_path.stem


def infer_brain_dir(transcript_path: Path) -> Path | None:
    p = transcript_path.resolve()
    for parent in p.parents:
        if (parent / ".system_generated").is_dir():
            return parent
    return None


def resolve_transcript_source(
    transcript_path: Path,
    existing_path: Path | None,
    existing_truncated: bool,
    *,
    error_log: Path | None = None,
) -> tuple[Path | None, bool]:
    """Choose transcript_full.jsonl over transcript.jsonl; never downgrade an existing full note."""
    full_path = transcript_path.with_name("transcript_full.jsonl")
    compact_path = transcript_path.with_name("transcript.jsonl")

    if full_path.is_file() and full_path.stat().st_size > 0:
        return full_path, False

    if transcript_path.name not in ("transcript_full.jsonl", "transcript.jsonl") and transcript_path.is_file():
        return transcript_path, False

    if existing_path is not None and not existing_truncated:
        _log_issue(f"skipping downgrade for {existing_path.name}: transcript_full.jsonl unavailable", error_log)
        return None, True

    if compact_path.is_file() and compact_path.stat().st_size > 0:
        return compact_path, True
    return None, False


def _render_turn_blocks(turns: list[tuple[str, str]]) -> list[str]:
    blocks: list[str] = []
    for role, txt in turns:
        if role == "user":
            who = "🧑 **Me**"
        elif role == "assistant":
            who = "🤖 **Antigravity**"
        elif role.startswith("peer:"):
            who = f"📨 **Agent ({role.split(':', 1)[1]})**"
        else:
            who = "🤖 **Antigravity**"
        blocks.append(f"### {who}\n\n{txt}")
    return blocks


def _continuation_id(conv_id: str, continued_from: str, prefix_len: int) -> str:
    raw = f"{conv_id}|{continued_from}|{prefix_len}".encode("utf-8", "replace")
    return hashlib.sha1(raw).hexdigest()[:12]


def _continuation_separator(cont_id: str) -> str:
    return f"\n\n---\n\n<!-- agy-continuation:{cont_id} -->\n{CONTINUATION_CALLOUT}\n\n"


def _merge_continuation(prefix: str, turn_blocks: list[str], cont_id: str) -> str:
    tail = "\n\n---\n\n".join(turn_blocks)
    return f"{prefix.rstrip()}{_continuation_separator(cont_id)}{tail}"


# ---------- main processor ----------

def process_agy_transcript(
    transcript_path: Path,
    *,
    conversation_id: str | None = None,
    workspace_paths: list[str] | None = None,
    include_thinking: bool = False,
    include_tools: bool = False,
    out_base: Path = AGY_OUT_BASE,
    allow_short_title: bool = False,
    require_user_turn: bool = False,
    force: bool = False,
    error_log: Path | None = None,
) -> Path | None:
    """Convert one AGY JSONL transcript into or update its vault conversation note."""
    conv_id = infer_conversation_id(transcript_path, conversation_id)
    sid = conv_id[:8]
    if not sid:
        return None

    brain_dir = infer_brain_dir(transcript_path)

    proj_raw = None
    if workspace_paths:
        for wp in workspace_paths:
            if wp:
                name = _path_basename(wp)
                if name:
                    proj_raw = name
                    break
    if not proj_raw and brain_dir is not None:
        proj_raw = discover_workspace_from_brain(brain_dir)
    proj_label = _sanitize_name(proj_raw or "cli", maxlen=60)

    preferred_folder = out_base / proj_label
    found = find_existing_agy_note(sid, preferred_folder, out_base=out_base)
    existing_path = (found[0] / found[1]) if found else None
    existing_meta = (
        _read_existing_meta_and_body(existing_path)
        if existing_path
        else {"truncated": False, "started": "", "ended": "", "continued_from": "", "continuation_id": "", "body": ""}
    )
    existing_truncated = existing_meta["truncated"]
    existing_started = existing_meta["started"]
    existing_ended = existing_meta["ended"]
    existing_continued_from = existing_meta["continued_from"]
    existing_continuation_id = existing_meta["continuation_id"]
    existing_body = existing_meta["body"]

    src_path, used_fallback = resolve_transcript_source(
        transcript_path, existing_path, existing_truncated, error_log=error_log
    )
    if src_path is None:
        return None

    try:
        rows = load_agy_rows(src_path)
    except OSError as e:
        _log_issue(f"unreadable {src_path}: {e}", error_log)
        return None

    has_truncated_fields = any(bool(r.get("truncated_fields")) for r in rows)
    turns, first_ts, last_ts, model = extract_turns(
        rows, include_thinking=include_thinking, include_tools=include_tools
    )
    if not turns:
        return None

    if require_user_turn and not any(role == "user" for role, _ in turns):
        if brain_dir is None or not _has_user_message_file(brain_dir):
            return None

    title = pick_title(turns, has_existing=existing_path is not None, allow_short=allow_short_title)
    if title is None:
        return None

    date = ic.iso_to_date(first_ts)
    if found:
        folder, fname = found
        proj_label = folder.name
    else:
        folder = preferred_folder
        fname = f"{date} {_safe_title_stem(title)} ({sid}).md"

    turn_blocks = _render_turn_blocks(turns)
    body = "\n\n---\n\n".join([f"# {title}\n"] + turn_blocks)
    new_started = ic.iso_to_dt(first_ts)
    new_ended = ic.iso_to_dt(last_ts)
    out_started = new_started
    out_continued_from = ""
    out_continuation_id = ""

    # Shrink guard + frontmatter-gated compaction continuation:
    # - Continuation state lives in YAML frontmatter (`continued_from` + `continuation_id`),
    #   never inferred from plain marker text inside user/assistant turns.
    # - Uncompacted notes that shrink significantly only enter continuation mode when both
    #   `started` and `ended` advance on a full, non-truncated transcript; partial rewrites
    #   keeping the original start timestamp are blocked by the shrink guard.
    # - Already-compacted notes split only on the exact separator tied to their frontmatter
    #   `continuation_id`, preserving the archived prefix and refreshing the tail.
    if existing_path is not None and not existing_truncated and not force and existing_body:
        if existing_continued_from and existing_continuation_id:
            sep = _continuation_separator(existing_continuation_id)
            if sep not in existing_body:
                _log_issue(
                    f"continuation separator missing for {existing_path.name} "
                    f"(continuation_id={existing_continuation_id}); refusing overwrite",
                    error_log,
                )
                return None
            archived_prefix, prev_tail = existing_body.split(sep, 1)
            candidate_tail = "\n\n---\n\n".join(turn_blocks)
            if used_fallback or has_truncated_fields:
                _log_issue(
                    f"shrink guard blocked continuation overwrite of {existing_path.name}: "
                    f"fallback={used_fallback} truncated_fields={has_truncated_fields}",
                    error_log,
                )
                return None
            tail_shrank = (
                len(candidate_tail) < int(len(prev_tail) * SHRINK_RATIO)
                and (len(prev_tail) - len(candidate_tail)) > SHRINK_MIN_LOSS_CHARS
            )
            if tail_shrank:
                second_compaction = (
                    bool(new_ended)
                    and bool(existing_ended)
                    and new_ended > existing_ended
                    and bool(new_started)
                    and new_started > existing_ended
                )
                if second_compaction:
                    out_started = existing_started or new_started
                    out_continued_from = existing_ended
                    out_continuation_id = _continuation_id(conv_id, out_continued_from, len(existing_body))
                    body = _merge_continuation(existing_body, turn_blocks, out_continuation_id)
                else:
                    _log_issue(
                        f"shrink guard blocked continuation overwrite of {existing_path.name}: "
                        f"prev_tail={len(prev_tail)}B new_tail={len(candidate_tail)}B",
                        error_log,
                    )
                    return None
            else:
                out_started = existing_started or new_started
                out_continued_from = existing_continued_from
                out_continuation_id = existing_continuation_id
                body = _merge_continuation(archived_prefix, turn_blocks, out_continuation_id)
        elif (
            len(body) < int(len(existing_body) * SHRINK_RATIO)
            and (len(existing_body) - len(body)) > SHRINK_MIN_LOSS_CHARS
        ):
            genuine_compaction = (
                not used_fallback
                and not has_truncated_fields
                and bool(new_started)
                and bool(existing_started)
                and new_started > existing_started
                and bool(new_ended)
                and bool(existing_ended)
                and new_ended > existing_ended
            )
            if genuine_compaction:
                out_started = existing_started
                out_continued_from = existing_ended
                out_continuation_id = _continuation_id(conv_id, out_continued_from, len(existing_body))
                body = _merge_continuation(existing_body, turn_blocks, out_continuation_id)
            else:
                _log_issue(
                    f"shrink guard blocked overwrite of {existing_path.name}: "
                    f"existing={len(existing_body)}B new={len(body)}B",
                    error_log,
                )
                return None

    out_date = out_started[:10] if (out_continued_from and len(out_started) >= 10) else date
    fm: dict = {
        "type": "claude-conversation",
        "source": "antigravity",
        "project": proj_label,
        "date": out_date,
        "started": out_started,
        "ended": new_ended,
        "session_id": conv_id,
        "model": model or "",
        "tags": [
            "claude/conversation",
            "agy/cli",
            f"project/{_sanitize_name(proj_label).replace(' ', '-')}",
        ],
    }
    if out_continued_from and out_continuation_id:
        fm["continued_from"] = out_continued_from
        fm["continuation_id"] = out_continuation_id
    if used_fallback:
        fm["truncated"] = "true"

    written = ic.write_note(folder, fname, fm, body)
    return written if isinstance(written, Path) else (folder / fname)


# ---------- CLI ----------

def cmd_all(args: argparse.Namespace) -> int:
    brain_root = Path(args.brain_dir).expanduser() if args.brain_dir else default_brain_dir()
    all_projects = bool(getattr(args, "all_projects", False))
    scope = "ALL projects on this machine" if all_projects else f"this vault only ({VAULT.name})"
    print(f"  import scope: {scope}" + ("" if all_projects else " — use --all-projects to widen"))

    if not brain_root.is_dir():
        print(f"No AGY brain directory found at {brain_root} — nothing to import.")
        return 0

    candidates = sorted(brain_root.glob("*/.system_generated/logs/transcript_full.jsonl"))
    seen_brains = {c.parents[2] for c in candidates}
    for c in sorted(brain_root.glob("*/.system_generated/logs/transcript.jsonl")):
        if c.parents[2] not in seen_brains:
            candidates.append(c)

    count, failed = 0, []
    for f in candidates:
        brain_dir = f.parents[2]
        ws_override: list[str] | None = None
        if not all_projects:
            ws_paths = discover_workspace_paths(brain_dir)
            if not any(_path_is_in_vault(wp, VAULT) for wp in ws_paths):
                continue
            ws_override = [str(VAULT)]
        try:
            res = process_agy_transcript(
                f,
                workspace_paths=ws_override,
                include_thinking=args.include_thinking,
                include_tools=args.include_tools,
                allow_short_title=True,
                require_user_turn=not args.include_subagents,
                force=args.force,
            )
            count += bool(res)
        except Exception as e:
            _log_issue(f"batch error on {f}: {type(e).__name__}: {e}")
            failed.append(f"{brain_dir.name[:8]}: {e}")

    print(f"Imported {count} Antigravity conversation(s) into {AGY_OUT_BASE}")
    if failed:
        print(f"FAILED on {len(failed)}: " + "; ".join(failed[:5]))
        return 1
    return 0


def cmd_file(args: argparse.Namespace) -> int:
    ws = [args.workspace] if args.workspace else None
    res = process_agy_transcript(
        Path(args.path),
        conversation_id=args.conversation_id,
        workspace_paths=ws,
        include_thinking=args.include_thinking,
        include_tools=args.include_tools,
        allow_short_title=args.allow_short_title,
        force=args.force,
    )
    print(f"recorded: {res}" if res else "skipped")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Import Antigravity (agy) conversations into Obsidian.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pa = sub.add_parser("all", help="batch-import local Antigravity CLI transcripts")
    pa.add_argument(
        "--brain-dir",
        default=None,
        help="Antigravity brain root (default: $AGY_BRAIN_DIR or ~/.gemini/antigravity-cli/brain)",
    )
    pa.add_argument(
        "--all-projects",
        action="store_true",
        help="import EVERY Antigravity project on this machine, not just this vault's. Off by default.",
    )
    pa.add_argument("--include-thinking", action="store_true")
    pa.add_argument("--include-tools", action="store_true")
    pa.add_argument("--include-subagents", action="store_true")
    pa.add_argument("--force", action="store_true")

    pf = sub.add_parser("file", help="import a single transcript file")
    pf.add_argument("path", help="path to transcript_full.jsonl or transcript.jsonl")
    pf.add_argument("--conversation-id", default=None)
    pf.add_argument("--workspace", default=None)
    pf.add_argument("--include-thinking", action="store_true")
    pf.add_argument("--include-tools", action="store_true")
    pf.add_argument("--allow-short-title", action="store_true")
    pf.add_argument("--force", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "all":
        return cmd_all(args)
    return cmd_file(args)


if __name__ == "__main__":
    raise SystemExit(main())
