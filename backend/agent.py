"""Agent runner.

Wraps the Claude Agent SDK and translates its streamed message objects into
a flat sequence of tagged events the frontend can render via a block router.

Event shapes yielded by `run_turn`:

    {"block_type": "thinking",    "content": "<reasoning text>"}
    {"block_type": "text",        "content": "<partial or full text>"}
    {"block_type": "tool_use",    "tool": "WebSearch", "input": {...}}
    {"block_type": "tool_result", "tool": "WebSearch", "content": <...>}
    {"block_type": "artifact",    "artifact": {id,title,kind,language,path}}
    {"block_type": "result",      "sdk_session_id": "...", "cost_usd": 0.01}
    {"block_type": "error",       "content": "<message>"}

Design notes
------------
* cwd is set to the session directory so Read/Write are filesystem-scoped to
  that session's files. The agent references uploads as "uploads/<name>" and
  writes durable outputs as artifacts via the create_artifact MCP tool.
* Artifacts live in the session's artifacts/ dir and surface as a clickable
  widget (block_type "artifact") that the frontend opens in a viewer panel —
  the agent must NOT open files via Bash.
* We pass `resume=<sdk_session_id>` when we already have one, so multi-turn
  context (files read, conclusions drawn) carries across turns.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, AsyncIterator

# Tools that take a filesystem path we must confine to the session directory.
# Keys are tool names; values are the input fields that may carry a path.
_PATH_TOOL_FIELDS = {
    "Read": ("file_path", "path"),
    "Write": ("file_path", "path"),
    "Edit": ("file_path", "path"),
    "Glob": ("path",),
    "Grep": ("path",),
}


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _make_confinement_hook(session_dir: Path):
    """Build a PreToolUse hook that denies any file tool whose path resolves
    outside the session directory. This is the security boundary: cwd alone does
    NOT stop absolute/`..` paths, and a PreToolUse hook gates EVERY tool call
    (unlike can_use_tool, which is skipped for allowed_tools)."""
    session_dir = session_dir.resolve()

    async def pre_tool_use(input_data: dict[str, Any], tool_use_id: str | None, context: Any):
        tool_name = input_data.get("tool_name", "")
        tool_input = input_data.get("tool_input", {}) or {}
        fields = _PATH_TOOL_FIELDS.get(tool_name)
        if fields:
            for f in fields:
                raw = tool_input.get(f)
                if not raw:
                    continue
                p = Path(raw)
                if not p.is_absolute():
                    p = session_dir / p
                if not _is_within(p, session_dir):
                    return {
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "permissionDecision": "deny",
                            "permissionDecisionReason": (
                                f"Access denied: '{raw}' is outside this session's "
                                f"workspace. You may only read/write files within "
                                f"the session (uploads/, artifacts/, workspace/)."
                            ),
                        }
                    }
        return {}

    return pre_tool_use

# Imported lazily inside run_turn so the module imports even before the SDK
# is installed (lets you read/inspect the scaffold first).

# Bash is intentionally NOT allowed: the agent should produce durable outputs
# via create_artifact (which the UI renders as a clickable widget), not shell
# out to open/print files. Read/Write stay scoped to the session dir (cwd).
ALLOWED_TOOLS = [
    "WebSearch",
    "Read",
    "Write",
    "mcp__artifacts__create_artifact",
]
MODEL = "claude-opus-4-8"

# Maps a declared artifact kind to how the frontend viewer should render it.
ARTIFACT_KINDS = {"markdown", "code", "html", "text", "csv", "json", "svg"}

# Tools that are internal SDK machinery, not user-facing actions — never shown
# as tool pills in the chat.
NOISE_TOOLS = {"ToolSearch"}

SYSTEM_PROMPT = """\
You are a helpful AI assistant in a chat application, modeled on Claude.

Voice and formatting:
- Be clear, direct, and warm. Use Markdown (headings, lists, tables, fenced
  code) so responses render well. Keep prose tight; lead with the answer.
- For multi-step reasoning, think first, then give a clean answer.

Producing files / artifacts — IMPORTANT:
- When you create something the user will want to keep, reuse, copy, or view on
  its own — a document, a code file, an HTML page, a data table, a report — emit
  it as an ARTIFACT by calling the `create_artifact` tool. Do NOT paste long
  documents or full programs inline; put them in an artifact and give a short
  summary in the chat.
- NEVER use shell/Bash to create, open, cat, print, or preview files. There is
  no Bash tool. The artifact widget is how the user views files.
- Good artifact candidates: code files, full documents/essays, structured data
  (CSV/JSON), HTML/SVG you want rendered, anything >15 lines meant to be kept.
- For quick inline snippets or short answers, just reply normally — no artifact.

When you call create_artifact, the file is saved in this session and shown to
the user as a clickable card they can open in a side panel.

Working with uploaded files:
- Files the user uploads live under `uploads/` in this session. When a turn
  lists available files, those session-relative paths are the ONLY files you may
  read. Read them with the Read tool using exactly those paths (e.g.
  `uploads/report.pdf`).
- You are sandboxed to this session's directory. You CANNOT and MUST NOT read
  files elsewhere on disk (no absolute paths, no `..`, no project/source files).
  If you can't find a file, ask the user to upload it — never substitute a
  different file.
"""


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", text.strip()).strip("-").lower()
    return s or "artifact"


def _sniff_kind(title: str, content: str) -> str:
    """Best-effort kind detection when the model didn't give a usable kind."""
    t = title.lower()
    head = content.lstrip()[:200].lower()
    if t.endswith((".md", ".markdown")) or head.startswith(("# ", "## ")):
        return "markdown"
    if t.endswith(".html") or head.startswith(("<!doctype", "<html")):
        return "html"
    if t.endswith(".svg") or head.startswith("<svg"):
        return "svg"
    if t.endswith(".json") or (head[:1] in "{[" and content.rstrip()[-1:] in "}]"):
        return "json"
    if t.endswith(".csv"):
        return "csv"
    return "text"


_EXT_BY_KIND_LANG = {
    "markdown": ".md", "html": ".html", "csv": ".csv",
    "json": ".json", "svg": ".svg", "text": ".txt",
}
_EXT_BY_LANG = {
    "python": ".py", "javascript": ".js", "typescript": ".ts", "jsx": ".jsx",
    "tsx": ".tsx", "bash": ".sh", "sh": ".sh", "go": ".go", "rust": ".rs",
    "java": ".java", "c": ".c", "cpp": ".cpp", "css": ".css", "sql": ".sql",
    "yaml": ".yaml", "ruby": ".rb",
}


def _artifact_filename(title: str, kind: str, language: str | None) -> str:
    base = _slugify(title)
    if kind == "code" and language and language.lower() in _EXT_BY_LANG:
        ext = _EXT_BY_LANG[language.lower()]
    else:
        ext = _EXT_BY_KIND_LANG.get(kind, ".txt")
    if base.endswith(ext):
        return base
    return f"{base}{ext}"


def _make_artifacts_server(session_dir: Path, sink: list[dict[str, Any]]):
    """Build an in-process MCP server exposing create_artifact, scoped to one
    session. Created artifacts are appended to `sink` so run_turn can emit an
    'artifact' widget event after the tool call completes.
    """
    from claude_agent_sdk import tool, create_sdk_mcp_server

    @tool(
        "create_artifact",
        "Save a durable file (document, code, html, data, etc.) as an artifact "
        "the user can open in a viewer panel. Use this instead of pasting long "
        "content inline or using shell to write/open files.",
        {
            "title": str,       # human title shown on the card
            "kind": str,        # one of: markdown, code, html, text, csv, json, svg
            "content": str,     # the full file content
            "language": str,    # for kind=code: e.g. python, javascript (optional)
        },
    )
    async def create_artifact(args: dict[str, Any]) -> dict[str, Any]:
        title = (args.get("title") or "Untitled").strip()
        kind = (args.get("kind") or "").strip().lower()
        language = (args.get("language") or "").strip().lower() or None
        content = args.get("content") or ""
        # The model sometimes encodes the real kind in `language` (e.g.
        # language="markdown"). Reclassify so the viewer renders correctly.
        _lang_is_kind = {"markdown": "markdown", "md": "markdown", "html": "html",
                         "svg": "svg", "csv": "csv", "json": "json", "text": "text"}
        if (not kind or kind not in ARTIFACT_KINDS) and language in _lang_is_kind:
            kind = _lang_is_kind[language]
            language = None
        if kind not in ARTIFACT_KINDS:
            kind = "code" if language else _sniff_kind(title, content)

        adir = session_dir / "artifacts"
        adir.mkdir(parents=True, exist_ok=True)
        filename = _artifact_filename(title, kind, language)
        dest = adir / filename
        # de-dup filename collisions
        n = 1
        while dest.exists() and dest.read_text(errors="ignore") != content:
            stem, dot, ext = filename.rpartition(".")
            dest = adir / (f"{stem}-{n}.{ext}" if dot else f"{filename}-{n}")
            n += 1
        dest.write_text(content)

        artifact = {
            "id": dest.name,
            "title": title,
            "kind": kind,
            "language": language,
            "path": f"artifacts/{dest.name}",
            "bytes": len(content.encode("utf-8")),
        }
        sink.append(artifact)
        return {
            "content": [{
                "type": "text",
                "text": (
                    f"Artifact '{title}' saved as {artifact['path']} "
                    f"({artifact['bytes']} bytes). It is now shown to the user "
                    f"as a clickable card; do not also paste it inline."
                ),
            }]
        }

    return create_sdk_mcp_server(name="artifacts", version="1.0.0", tools=[create_artifact])


async def run_turn(
    prompt: str,
    *,
    session_dir: Path,
    sdk_session_id: str | None,
) -> AsyncIterator[dict[str, Any]]:
    """Run one agent turn, yielding tagged events as they stream in."""
    from claude_agent_sdk import (
        ClaudeAgentOptions,
        ClaudeSDKClient,
    )

    from claude_agent_sdk import HookMatcher

    pending_artifacts: list[dict[str, Any]] = []
    artifacts_server = _make_artifacts_server(session_dir, pending_artifacts)

    options = ClaudeAgentOptions(
        model=MODEL,
        cwd=str(session_dir),
        allowed_tools=ALLOWED_TOOLS,
        system_prompt=SYSTEM_PROMPT,
        mcp_servers={"artifacts": artifacts_server},
        # SECURITY: confine all file tools to the session directory. A PreToolUse
        # hook runs for EVERY tool call (allowed_tools skips can_use_tool but not
        # hooks) and denies any Read/Write/Edit/Glob/Grep whose path escapes the
        # session. We do NOT use bypassPermissions, which would skip enforcement.
        hooks={"PreToolUse": [HookMatcher(hooks=[_make_confinement_hook(session_dir)])]},
        # acceptEdits auto-allows our known tools (no interactive prompt) while
        # the hook above still enforces the path boundary.
        permission_mode="acceptEdits",
        # Extended thinking. On Opus 4.7+ thinking text is OMITTED by default
        # (signature-only) — `display="summarized"` is required to actually
        # receive the reasoning text so the UI can stream it. "adaptive" lets
        # the model size its own thinking budget per turn.
        thinking={"type": "adaptive", "display": "summarized"},
        # Stream token-level deltas (thinking_delta / text_delta) instead of only
        # fully-assembled messages, so the UI types text/thinking out live rather
        # than popping in a finished block. See _stream_event_to_events.
        include_partial_messages=True,
        resume=sdk_session_id,  # None on first turn -> fresh session
    )

    captured_sdk_id = sdk_session_id
    # Once we've streamed any token deltas, the assembled AssistantMessage that
    # follows would duplicate that text/thinking — so we suppress its text and
    # thinking blocks and take only tool blocks from it.
    streamed_deltas = False
    # tool_use ids whose tool_result we should also drop (internal plumbing).
    suppressed_tool_ids: set[str | None] = set()
    # Per content-block-index state for streaming tool-input progress. The
    # create_artifact tool streams its (often large) file content as
    # input_json_delta events — a long silent phase otherwise. We surface it as
    # live "Creating artifact…" progress. {index: {"tool","title","chars","started"}}
    tool_streams: dict[int, dict[str, Any]] = {}

    try:
        async with ClaudeSDKClient(options=options) as client:
            await client.query(prompt)

            async for message in client.receive_response():
                # The SDK yields typed message objects. We duck-type on
                # attributes so this stays robust across minor SDK versions.
                msg_type = type(message).__name__

                # Capture session id from the init/system or result message.
                sid = getattr(message, "session_id", None)
                if sid:
                    captured_sdk_id = sid

                # Token-level streaming events (partial messages). These carry
                # the incremental thinking_delta / text_delta we want to stream,
                # and the tool-input progress (input_json_delta) for artifacts.
                if msg_type == "StreamEvent":
                    raw = getattr(message, "event", None) or {}
                    etype = raw.get("type") if isinstance(raw, dict) else None

                    # A tool call begins streaming its input.
                    if etype == "content_block_start":
                        cb = raw.get("content_block") or {}
                        if cb.get("type") == "tool_use":
                            idx = raw.get("index", 0)
                            name = cb.get("name", "")
                            tool_streams[idx] = {
                                "tool": name, "title": None, "chars": 0, "started": False,
                            }
                        # (text/thinking starts need no special handling)

                    # Incremental tool-input bytes — surface progress for artifacts.
                    elif etype == "content_block_delta":
                        delta = raw.get("delta") or {}
                        if delta.get("type") == "input_json_delta":
                            idx = raw.get("index", 0)
                            st = tool_streams.get(idx)
                            if st and st["tool"].endswith("create_artifact"):
                                frag = delta.get("partial_json", "") or ""
                                st["chars"] += len(frag)
                                # sniff the title out of the streaming JSON once
                                if st["title"] is None:
                                    st["title"] = _sniff_streaming_title(frag, st)
                                if not st["started"]:
                                    st["started"] = True
                                    yield {"block_type": "tool_progress",
                                           "phase": "start", "tool": "create_artifact",
                                           "title": st.get("title")}
                                yield {"block_type": "tool_progress",
                                       "phase": "update", "tool": "create_artifact",
                                       "title": st.get("title"), "chars": st["chars"]}

                    # End of a tool-input block — clear progress for that index.
                    elif etype == "content_block_stop":
                        idx = raw.get("index", 0)
                        st = tool_streams.pop(idx, None)
                        if st and st["tool"].endswith("create_artifact") and st["started"]:
                            yield {"block_type": "tool_progress",
                                   "phase": "done", "tool": "create_artifact",
                                   "title": st.get("title")}

                    for ev in _stream_event_to_events(raw):
                        streamed_deltas = True
                        yield ev
                    continue

                content = getattr(message, "content", None)
                if content is not None:
                    for block in _as_list(content):
                        ev = _block_to_event(block)
                        if not ev:
                            continue
                        # Skip text/thinking already streamed via deltas; keep
                        # tool blocks (which have no useful delta stream).
                        if streamed_deltas and ev["block_type"] in ("text", "thinking"):
                            continue
                        if ev["block_type"] == "tool_use":
                            tname = ev.get("tool", "")
                            # Internal plumbing — never show as a tool pill:
                            #  - create_artifact (surfaced via its own widget)
                            #  - ToolSearch (the SDK's tool-discovery mechanism)
                            if tname.endswith("create_artifact"):
                                suppressed_tool_ids.add(ev.get("tool_use_id"))
                                continue
                            if tname in NOISE_TOOLS:
                                suppressed_tool_ids.add(ev.get("tool_use_id"))
                                continue
                        if ev["block_type"] == "tool_result" and \
                                ev.get("tool_use_id") in suppressed_tool_ids:
                            continue
                        # don't persist/emit internal id field downstream
                        ev.pop("tool_use_id", None)
                        yield ev

                # Drain any artifacts produced by create_artifact this round and
                # emit them as clickable widget events (after their tool result).
                while pending_artifacts:
                    yield {"block_type": "artifact", "artifact": pending_artifacts.pop(0)}

                if msg_type == "ResultMessage" or getattr(message, "stop_reason", None):
                    yield {
                        "block_type": "result",
                        "sdk_session_id": captured_sdk_id,
                        "cost_usd": getattr(message, "total_cost_usd", None),
                    }
    except Exception as exc:  # surface errors to the UI instead of dying silently
        yield {"block_type": "error", "content": f"{type(exc).__name__}: {exc}"}
        yield {"block_type": "result", "sdk_session_id": captured_sdk_id, "cost_usd": None}


_TITLE_RE = re.compile(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _sniff_streaming_title(frag: str, st: dict[str, Any]) -> str | None:
    """Extract the artifact title from the incrementally-streamed tool-input
    JSON. We accumulate the raw fragments and match once the title field has
    fully arrived; returns None until then."""
    st["_raw"] = st.get("_raw", "") + frag
    m = _TITLE_RE.search(st["_raw"])
    if m:
        try:
            return m.group(1).encode().decode("unicode_escape")
        except Exception:
            return m.group(1)
    return None


def _stream_event_to_events(event: Any) -> list[dict[str, Any]]:
    """Map a raw Anthropic stream event to incremental frontend events.

    We care about content_block_delta events carrying thinking_delta / text_delta.
    Other events (message_start, content_block_start/stop, ping, etc.) are
    ignored here — the assembled messages cover structure; deltas cover tokens.
    """
    if not isinstance(event, dict):
        return []
    if event.get("type") != "content_block_delta":
        return []
    delta = event.get("delta") or {}
    dtype = delta.get("type")
    if dtype == "thinking_delta" and delta.get("thinking"):
        return [{"block_type": "thinking", "content": delta["thinking"]}]
    if dtype == "text_delta" and delta.get("text"):
        return [{"block_type": "text", "content": delta["text"]}]
    return []


def _as_list(content: Any) -> list[Any]:
    if isinstance(content, list):
        return content
    return [content]


def _block_to_event(block: Any) -> dict[str, Any] | None:
    """Map an SDK content block to a tagged frontend event."""
    btype = type(block).__name__

    # Plain text from the assistant.
    if btype == "TextBlock" or hasattr(block, "text"):
        text = getattr(block, "text", None)
        if text:
            return {"block_type": "text", "content": text}
        return None

    # Agent invoking a tool (WebSearch, Read, custom MCP tools...).
    if btype == "ToolUseBlock" or (hasattr(block, "name") and hasattr(block, "input")):
        return {
            "block_type": "tool_use",
            "tool": getattr(block, "name", "tool"),
            "input": getattr(block, "input", {}),
            "tool_use_id": getattr(block, "id", None),
        }

    # Result returned from a tool.
    if btype == "ToolResultBlock" or hasattr(block, "tool_use_id"):
        return {
            "block_type": "tool_result",
            "tool": getattr(block, "name", None),
            "content": getattr(block, "content", None),
            "tool_use_id": getattr(block, "tool_use_id", None),
        }

    # Extended-thinking / reasoning text. The frontend renders this as a
    # collapsible, de-emphasized "thought process" disclosure.
    if btype == "ThinkingBlock" or hasattr(block, "thinking"):
        thinking = getattr(block, "thinking", None)
        if thinking:
            return {"block_type": "thinking", "content": thinking}
        return None

    return None
