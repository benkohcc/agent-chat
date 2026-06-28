# Agent Console — Claude Agent SDK chat prototype

A local, single-user chat UI powered by the **Claude Agent SDK**. It reproduces
much of the Claude chat experience: token-by-token streaming, live extended
thinking, an artifacts side-panel, per-session file uploads, and a strict
filesystem sandbox — all driven by a single typed event stream and a block-type
"widget router" on the frontend.

```
React (Vite, :5173)  ──SSE──►  FastAPI (:8000)  ──►  Claude Agent SDK  ──►  Anthropic
  sidebar                        /sessions CRUD       ClaudeSDKClient        (Opus 4.8)
  block router                   /upload, /files      cwd = session dir      WebSearch
  artifact viewer                /chat (SSE stream)   resume = sdk_id         in-proc MCP
  composer + chips               /artifacts/{name}    PreToolUse hook         create_artifact
```

---

## Feature summary & approach

### What it can do, at a glance

| Area | Feature |
|---|---|
| **Conversation** | Streaming chat, live extended thinking, GFM markdown (incl. tables), persisted multi-session history with a sidebar |
| **Artifacts** | Agent-authored documents/code/HTML/CSV/JSON/SVG saved as files, shown as clickable cards, opened in a kind-aware side-panel viewer, with live generation progress |
| **Files** | Per-turn uploads attached to the message that uses them, read through the agent's own tools |
| **Tools** | WebSearch, Read, Write, and a custom in-process `create_artifact` MCP tool |
| **Safety** | Hard filesystem sandbox per session; no Bash; no `bypassPermissions` |
| **UX** | Claude-style composer, attachment chips, streaming caret, thinking dots, motion-reduced fallbacks, per-block error isolation |

### The approach

The prototype is built around **one organizing idea: a single typed event
stream with a block router.** Everything the agent produces — text, reasoning,
tool calls, progress, artifacts, errors — is normalized in the backend into flat
`{block_type, …}` events streamed over SSE, and the frontend maps each
`block_type` to exactly one component. Adding a new kind of output is a
one-line `case`, never a cross-cutting change. This is the contract the whole
app hangs off.

A few principles shaped the rest:

- **Lean on the SDK, don't reimplement it.** Multi-turn memory uses the SDK's
  `resume` (the CLI session holds the real context) rather than us re-sending
  history. File reading goes through the agent's `Read` tool — so PDFs, images,
  and huge files are handled by the SDK's type-aware readers, and the model
  decides how much to pull (e.g. sampling a 4.6 MB file instead of loading it
  whole). We add product behavior, not a parallel agent runtime.

- **Stream everything, including the quiet parts.** Token-level deltas
  (`include_partial_messages`) drive the typing effect for both answers *and*
  thinking. The formerly-silent artifact-generation phase is surfaced too, by
  reading the tool's `input_json_delta` stream and emitting live progress — so
  the UI never looks stuck.

- **Artifacts as a first-class output, via a custom tool.** Rather than parsing
  long content out of chat text, the agent calls an in-process `create_artifact`
  MCP tool. The file is saved server-side and referenced by a card — keeping the
  conversation readable and the output durable, copyable, and downloadable.

- **Security by construction, not by prompt.** File access is confined to the
  session directory by a `PreToolUse` hook that inspects every tool call and
  denies path escapes — enforcement that holds even if the model is adversarial,
  because it sits below the model. Bash is simply not in the toolset.

- **Separate "what the model knows" from "what the UI shows."** The SDK session
  is the source of truth for context; a per-session `meta.json` mirrors turns
  purely so the visible transcript can rehydrate on reload. Conflating the two
  was the original cause of the "switching sessions looks broken" bug.

- **Treat the chat surface as a product, not a debug log.** Internal plumbing
  (the `create_artifact` tool call, the SDK's `ToolSearch`) is hidden; one
  malformed block can't blank the transcript (per-block `ErrorBoundary`); and
  the composer/attachment/animation details aim at the real Claude UX.

The detailed feature breakdown, architecture, and implementation notes follow
below.

---

## Walkthrough

A single end-to-end example: upload a large text file (here, the ~4.6 MB
American Standard Version Bible as `asv.txt`), ask the agent about it, and have
it turn the contents into an interactive visual artifact.

### 1. Attach a file and analyze it

![Analyzing an uploaded file](docs/FileAnalysis.png)

The file is attached as a card on the user turn (top-right), not pinned in the
composer. The agent streams its **extended thinking** into collapsible "Thought
process" disclosures, then reads the file through the sandboxed `Read` tool —
and because it's large, decides on its own to *sample* the start and end rather
than load the whole thing. Tool calls surface as live pills as they run.

### 2. Rich, streaming markdown answers

![Markdown answer with a rendered table](docs/TimelineGeneration.png)

The response renders as full GFM markdown — headings, bold, and **tables**
(via `remark-gfm`) — streamed token-by-token. Here the agent has identified the
file as the ASV Bible and laid out its tab-separated `Book Chapter:Verse` format
in a rendered table.

### 3. Generate an interactive artifact

![Artifact card opening in the side-panel viewer](docs/TimelineRendered.png)

When asked to visualize the data, the agent calls the in-process
`create_artifact` MCP tool to produce a self-contained interactive HTML timeline
— "Creation to the Early Church." It lands as a **clickable card** in the chat
and opens in the **side-panel viewer**, which renders the live HTML in a
sandboxed iframe (with Source / Copy / Download). The artifact is saved under
`sessions/{id}/artifacts/`, scoped to the session.

---

## What it does

### Chat & streaming
- **Token-by-token streaming** over SSE — text renders as it's generated.
- **Live extended thinking** — the model's reasoning streams into a collapsible
  "Thinking…" disclosure that auto-collapses to "Thought process" once the
  answer begins (uses `thinking={"type":"adaptive","display":"summarized"}`,
  required on Opus 4.7+ where thinking text is otherwise omitted).
- **GFM markdown** — headings, lists, **tables**, code blocks (via `remark-gfm`).
- **Multi-turn context** via the SDK's `resume` — prior turns are reloaded by
  the CLI session, not re-sent by us.

### Artifacts (the headline widget)
- An in-process **MCP tool `create_artifact`** lets the agent save durable output
  (documents, code, HTML, CSV, JSON, SVG) instead of pasting long content inline
  or shelling out. Bash is **not** available.
- Artifacts land in `sessions/{id}/artifacts/` and surface as a **clickable card**
  in the transcript, opening in a **side panel** that renders by kind: markdown
  as a doc, code in mono, HTML in a sandboxed iframe (with source toggle), SVG
  inline, CSV as a table, JSON pretty-printed — with copy & download.
- **Live generation progress** — while the artifact's content streams (as tool
  `input_json_delta`s, a formerly silent phase), the UI shows a "Creating
  artifact · <title>" status with a climbing character count, then resolves to
  the card.

### Files & sandbox
- **Per-session uploads** — attach files in the composer; each rides along with
  the turn you send it on (shown as a card on that user message), not pinned
  forever. On the attach turn the agent is instructed to Read them; on later
  turns they're already in context, so they aren't re-listed (avoids redundant
  re-reads).
- **Strict filesystem confinement** — a `PreToolUse` hook denies any
  Read/Write/Edit/Glob/Grep whose path resolves outside the session directory
  (blocks absolute paths and `..` escapes). `bypassPermissions` is **not** used.

### Sessions & persistence
- **Sidebar** — create, switch, delete; titles auto-set from the first message.
- **Transcript persistence** — every turn is mirrored to `meta.json` and
  rehydrated on reload / session switch (the UI transcript is separate from the
  SDK's own session state, which carries the real model context).

### UI polish
- Unified rounded composer with in-box attachment chips (thumbnail, name, size,
  remove ×), a bottom toolbar, and a circular send button.
- Subtle animations: streaming caret, thinking dots, fade-in turns, upload
  spinners, artifact highlight sweep. All respect `prefers-reduced-motion`.
- An `ErrorBoundary` per block so one malformed block can't blank the transcript.

---

## Architecture

The backend wraps `ClaudeSDKClient` and translates the SDK's typed message
objects into a flat stream of tagged events. The frontend maps each
`block_type` to a component — **adding a new widget = adding one case** in
[`BlockRenderer.jsx`](frontend/src/BlockRenderer.jsx).

Event types emitted by [`agent.run_turn`](backend/agent.py):

```
{"block_type": "thinking",      "content": "<reasoning text>"}
{"block_type": "text",          "content": "<partial or full text>"}
{"block_type": "tool_use",      "tool": "WebSearch", "input": {...}}
{"block_type": "tool_result",   "tool": "...", "content": <...>}
{"block_type": "tool_progress", "phase": "start|update|done", "title": "...", "chars": N}
{"block_type": "artifact",      "artifact": {id, title, kind, language, path, bytes}}
{"block_type": "files",         "files": [{name, path, size}]}   # on the user turn
{"block_type": "result",        "sdk_session_id": "...", "cost_usd": 0.01}
{"block_type": "error",         "content": "<message>"}
```

### Layout

```
backend/
  app.py             FastAPI: sessions CRUD, upload/delete files, SSE /chat, artifact serving
  agent.py           SDK wrapper: tagged event stream, create_artifact MCP tool,
                     PreToolUse sandbox hook, system prompt, thinking + progress
  sessions.py        per-session storage + meta.json (turns[], files[], sdk_session_id)
  requirements.txt
  .env.example       copy to .env, add ANTHROPIC_API_KEY
frontend/
  src/App.jsx            sidebar, transcript, SSE consumer, composer, file/artifact state
  src/BlockRenderer.jsx  the widget router  <-- the extension point
  src/ArtifactViewer.jsx artifact side-panel (kind-aware rendering)
  src/ErrorBoundary.jsx  per-block render guard
  src/styles.css         light theme + all component styles
  vite.config.js         dev proxy: /sessions -> :8000
```

### HTTP API

| Method | Path | Purpose |
|---|---|---|
| `GET`    | `/sessions` | list sessions (lightweight, no transcript) |
| `POST`   | `/sessions` | create a session |
| `GET`    | `/sessions/{id}` | load a session incl. `turns` for rehydration |
| `DELETE` | `/sessions/{id}` | delete a session and its files |
| `POST`   | `/sessions/{id}/upload` | upload a file into `uploads/` |
| `DELETE` | `/sessions/{id}/files/{name}` | remove an uploaded file |
| `POST`   | `/sessions/{id}/chat` | stream an agent turn as SSE |
| `GET`    | `/sessions/{id}/artifacts/{name}` | fetch artifact contents (for the viewer) |

---

## Running it

Requires **Python 3.10+**, **Node 18+**, and an **`ANTHROPIC_API_KEY`** from
[console.anthropic.com](https://console.anthropic.com). The SDK uses the bundled
Claude Code CLI, which must be on `PATH`.

### Backend
```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then put your real key in .env
uvicorn app:app --reload --port 8000
```

### Frontend
```bash
cd frontend
npm install
npm run dev                   # http://localhost:5173
```

Open http://localhost:5173, start a new chat, and try:
- a normal question (watch it stream, with thinking),
- "make me a CSV of …" or "write an HTML dashboard" (see the artifact widget),
- attach a file and ask about it (it reads from the session sandbox only).

Smoke-test the backend without the UI:
```bash
SID=$(curl -s -X POST localhost:8000/sessions -H 'content-type: application/json' -d '{}' \
  | python -c 'import sys,json;print(json.load(sys.stdin)["session_id"])')
curl -N -X POST localhost:8000/sessions/$SID/chat -H 'content-type: application/json' \
  -d '{"message":"say hello in one sentence"}'
```

---

## Adding richer widgets

Two clean paths, both routed through [`BlockRenderer.jsx`](frontend/src/BlockRenderer.jsx):

**A. Custom MCP tool (how artifacts work).** Expose an in-process tool in
[`agent.py`](backend/agent.py) via `create_sdk_mcp_server`; intercept its event
and render a component. `create_artifact` is the worked example.

**B. Structured event.** Tag a new `block_type` in `agent.py` and add a `case`
in `BlockRenderer`. Nothing else changes — the router is the contract.

---

## Key implementation notes

- **SDK package is `claude-agent-sdk`** (`ClaudeAgentOptions` / `ClaudeSDKClient`),
  pinned `>=0.2.82,<0.3`. The SDK's message/block surface drifts between
  versions; [`agent.py`](backend/agent.py) duck-types on block attributes.
- **Streaming** requires `include_partial_messages=True` to get token-level
  `thinking_delta` / `text_delta` (and `input_json_delta` for artifact progress).
- **Security** is enforced by a `PreToolUse` hook, *not* `allowed_tools` — the
  SDK's `can_use_tool` is skipped for already-allowed tools, but hooks gate
  every call. `permission_mode="acceptEdits"` keeps known tools prompt-free
  while the hook enforces the session-directory boundary.
- **Two histories:** the SDK's resumed CLI session holds the real model context;
  `meta.json` `turns[]` is for UI rehydration only.

## Status

Local single-user prototype, verified end-to-end against the live API. Not
hardened for multi-user or networked deployment.

### Not done / future work
- Auth in front of FastAPI; move session state to a real DB.
- Per-file "already read" tracking (vs. the current per-turn attachment scoping).
- Real image thumbnails in chips; a model-picker dropdown (model is fixed).
- `max_turns` / cost caps on `ClaudeAgentOptions`.
