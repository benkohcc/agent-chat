# CLAUDE.md — Handoff: Agent Console (Claude Agent SDK chat prototype)

You are picking up a working prototype. This file is your operating brief. Read
it fully before running anything. Do the verification gates in order; do not
skip ahead. Where a step is destructive or side-effectful (installs, network
calls that spend API tokens), pause and confirm with the user first.

---

## 0. What this project is

A local, single-user chat UI powered by the **Claude Agent SDK** (the Python
package `claude-agent-sdk`, which bundles the Claude Code CLI). It has:

- FastAPI backend that wraps `ClaudeSDKClient`, streams turns as SSE, and stores
  files per session.
- React (Vite) frontend with a session sidebar, file drop, and a block-type
  "widget router."

The prototype is verified to import (backend) and build (frontend). It has NOT
been run end-to-end against the live API yet — that requires the user's
`ANTHROPIC_API_KEY`. Your first real-run job is to close that gap.

## 1. Layout

```
backend/
  app.py            FastAPI: sessions CRUD, /upload, SSE /chat
  agent.py          SDK wrapper -> tagged event stream (cwd-scoped, resumable)
  sessions.py       per-session storage + meta.json registry
  requirements.txt
frontend/
  src/App.jsx           sidebar + chat + file drop + SSE consumer
  src/BlockRenderer.jsx the widget router  <-- the extension point
  src/styles.css
  vite.config.js        dev proxy: /sessions -> :8000
README.md
```

## 2. Critical gotchas (read before touching code)

These are real and will cost you a debugging loop if ignored:

1. **Package names.** The SDK is `claude-agent-sdk` / `ClaudeAgentOptions`.
   The old `claude-code-sdk` / `ClaudeCodeOptions` names are dead — if you see
   them anywhere or in a tutorial, they will not run.
2. **The SDK API surface drifts between minor versions.** `agent.py` duck-types
   on block attributes (`hasattr(block, "text")` etc.) on purpose. Before
   assuming a field name (`message.content`, `block.name`, `total_cost_usd`),
   VERIFY against the installed version: run
   `python -c "import claude_agent_sdk, inspect; print(claude_agent_sdk.__version__)"`
   and check the message/option class signatures. Do not hardcode field names
   from memory — confirm them.
3. **Auth precedence.** If both `ANTHROPIC_API_KEY` and an OAuth token are set,
   they can shadow each other. For this prototype use a single API key from
   console.anthropic.com. Never commit it. Never echo it to logs.
4. **`permission_mode="bypassPermissions"` is currently set** in `agent.py`.
   Bash is unrestricted. This is acceptable ONLY because it's local single-user.
   Do not carry this setting into anything multi-user or networked without
   replacing it with scoped tools + hooks.
5. **SSE buffering.** The chat endpoint sets `X-Accel-Buffering: no`. If you put
   any proxy in front, make sure it doesn't re-buffer the stream or tokens will
   arrive in one lump.
6. **node version.** Frontend expects Node 18+. SDK Python path expects 3.10+.

## 3. Verification gates (do in order)

### Gate A — Backend imports (no API key needed)
```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -c "import app; print('routes:', sorted({r.path for r in app.app.routes if hasattr(r,'path')}))"
```
PASS = prints the route list including `/sessions/{session_id}/chat`.

### Gate B — Storage layer (no API key)
```bash
python -c "
import sessions as s
m=s.create_session(); sid=m['session_id']
s.register_file(sid,'f.pdf','uploads/f.pdf',10)
s.update_meta(sid, sdk_session_id='x', title='t')
assert s.load_meta(sid)['sdk_session_id']=='x'
s.delete_session(sid); print('storage OK')
"
```

### Gate C — Live agent turn (SPENDS TOKENS — confirm with user first)
```bash
export ANTHROPIC_API_KEY=...        # user provides
uvicorn app:app --reload --port 8000 &
SID=$(curl -s -X POST localhost:8000/sessions -H 'content-type: application/json' -d '{}' | python -c 'import sys,json;print(json.load(sys.stdin)["session_id"])')
curl -N -X POST localhost:8000/sessions/$SID/chat -H 'content-type: application/json' \
  -d '{"message":"say hello in one sentence"}'
```
PASS = you see `data: {"block_type":"text",...}` events stream, then `done`.
If the stream errors, the event payload will contain `block_type:"error"` with
the exception — read it; it's most likely an SDK field-name mismatch (gotcha #2)
or an auth issue (gotcha #3).

### Gate D — Frontend
```bash
cd frontend && npm install && npm run dev
```
Open http://localhost:5173. New chat -> type -> confirm streaming + tool pills.
Drop a file -> confirm it appears in the file strip and the agent can read it
(ask: "summarize uploads/yourfile.pdf").

## 4. Likely first tasks the user will want

Pick up whichever the user names. Each is self-contained.

**(a) Make the live turn actually work.** Run Gate C. If block events come back
empty or mis-tagged, the SDK's actual message/block class names differ from what
`_block_to_event` duck-types. Fix by inspecting a real message:
add a temporary `print(type(message).__name__, repr(message))` loop in
`agent.run_turn`, run one turn, then map the real types into `_block_to_event`.
Remove the debug print after.

**(b) Persist + restore the visible transcript on reload.** Today the UI
transcript starts empty on reload (the SDK keeps context, but the UI doesn't
replay it). Mirror each turn's events into `meta.json` (append to a `turns`
array in `sessions.py`), and have `GET /sessions/{id}` return them so `App.jsx`
can rehydrate. Keep it append-only.

**(c) Add a real widget via custom MCP tool.** This is the headline extension.
Define an in-process MCP tool `show_chart(spec)` in the SDK options, intercept
its `tool_use` event in `BlockRenderer.jsx`, and render a Recharts component.
Steps:
  1. In `agent.py`, add an in-process MCP server exposing `show_chart` and add
     it to `allowed_tools`. Verify the tool registration shape against the
     installed SDK version (it has changed across versions — check the docs for
     `create_sdk_mcp_server` / in-process tool decorators before writing it).
  2. The agent calling `show_chart` will surface as a `tool_use` event with
     `tool:"show_chart"` and your spec in `input`.
  3. In `BlockRenderer.jsx`, add `if (block.tool === "show_chart") return
     <ChartWidget spec={block.input} />;` inside the `tool_use` case.
  4. Add `recharts` to `frontend/package.json` and build `ChartWidget`.
Nothing else changes — the router is the contract.

**(d) Harden.** Replace `bypassPermissions` with scoped tools + a hook that
blocks dangerous Bash; add `max_turns` and a cost cap to `ClaudeAgentOptions`;
put auth in front of FastAPI; move session state to SQLite/Postgres.

## 5. Rules of engagement

- VERIFY SDK specifics against the installed version before writing SDK code —
  do not trust memory for `claude-agent-sdk` field/function names. When unsure,
  read the installed package or the docs at code.claude.com/docs/en/agent-sdk.
- Confirm before any step that spends API tokens or installs system packages.
- Never print, log, or commit the API key.
- After any change, re-run the relevant gate (A/B for backend, D for frontend)
  before declaring done.
- Keep `BlockRenderer.jsx` as the single place new output types are rendered.
- Keep edits minimal and reversible; this is a prototype the user is iterating
  on, not a rewrite target.

## 6. Definition of done for the handoff

The user can: start a new session, send a message and watch it stream, see tool
pills fire on web search, drop a file and have the agent read it from that
session's `uploads/`, and switch between sessions in the sidebar — all against
the live API.
