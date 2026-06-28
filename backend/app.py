"""FastAPI server for the Agent SDK chat prototype.

Endpoints
---------
GET    /sessions              list sessions (for the sidebar)
POST   /sessions              create a new session
GET    /sessions/{id}         load one session (meta + files)
DELETE /sessions/{id}         delete a session and its files
POST   /sessions/{id}/upload  upload a file into that session's uploads/
POST   /sessions/{id}/chat    stream an agent turn as SSE

Run locally:
    cd backend
    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    export ANTHROPIC_API_KEY=sk-ant-...
    uvicorn app:app --reload --port 8000
"""

from __future__ import annotations

import json
from pathlib import Path

# Load backend/.env (e.g. ANTHROPIC_API_KEY) before anything reads the env.
# python-dotenv ships as a transitive dep; the SDK picks up ANTHROPIC_API_KEY
# from the process environment automatically once it's loaded here.
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

from fastapi import FastAPI, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, PlainTextResponse
from pydantic import BaseModel

import sessions as store
from agent import run_turn

app = FastAPI(title="Agent SDK Chat Prototype")

# Local dev: allow the Vite frontend origin.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---- session management ----------------------------------------------------

class CreateSession(BaseModel):
    title: str | None = None


@app.get("/sessions")
def list_sessions():
    return store.list_sessions()


@app.post("/sessions")
def create_session(body: CreateSession):
    return store.create_session(title=body.title)


@app.get("/sessions/{session_id}")
def get_session(session_id: str):
    try:
        return store.load_meta(session_id)
    except KeyError:
        raise HTTPException(404, "session not found")


@app.delete("/sessions/{session_id}")
def delete_session(session_id: str):
    store.delete_session(session_id)
    return {"deleted": session_id}


# ---- file upload (scoped to a session) -------------------------------------

@app.post("/sessions/{session_id}/upload")
async def upload(session_id: str, file: UploadFile = File(...)):
    try:
        udir = store.uploads_dir(session_id)
    except KeyError:
        raise HTTPException(404, "session not found")

    safe_name = Path(file.filename or "upload").name
    dest = udir / safe_name
    data = await file.read()
    dest.write_bytes(data)

    rel_path = f"uploads/{safe_name}"  # how the agent references it (cwd-relative)
    store.register_file(session_id, safe_name, rel_path, len(data))
    return {"name": safe_name, "path": rel_path, "size": len(data)}


@app.delete("/sessions/{session_id}/files/{name}")
def delete_file(session_id: str, name: str):
    try:
        store.session_dir(session_id)
    except KeyError:
        raise HTTPException(404, "session not found")
    meta = store.remove_file(session_id, name)
    return {"removed": name, "files": meta["files"]}


# ---- chat (SSE stream) -----------------------------------------------------

class ChatBody(BaseModel):
    message: str
    files: list[str] | None = None  # filenames attached to THIS turn (optional)


@app.post("/sessions/{session_id}/chat")
async def chat(session_id: str, body: ChatBody):
    try:
        meta = store.load_meta(session_id)
        sdir = store.session_dir(session_id)
    except KeyError:
        raise HTTPException(404, "session not found")

    # If the session still has its default title, name it from the first message.
    if meta.get("title") in (None, "New chat"):
        store.update_meta(session_id, title=body.message[:48])

    # Resolve the files attached to THIS turn (by name) to their registry entries.
    all_files = meta.get("files") or []
    if body.files:
        turn_files = [f for f in all_files if f.get("name") in set(body.files)]
    else:
        turn_files = []

    # Persist the user's turn immediately (append-only transcript). The attached
    # files ride along on the turn so they render as chips on reload. The files
    # manifest added to the prompt below is not shown back as text.
    user_blocks = [{"block_type": "text", "content": body.message}]
    if turn_files:
        user_blocks.append({
            "block_type": "files",
            "files": [{"name": f["name"], "path": f["path"], "size": f.get("size")}
                      for f in turn_files],
        })
    store.append_turn(session_id, {"role": "user", "blocks": user_blocks})

    # Surface ONLY files newly attached to this turn, and instruct the agent to
    # Read them now. The user attached them to be used, so reading is the intent
    # — going through the Read tool (rather than us injecting text) means the
    # SDK's type-aware readers handle PDFs/images/etc. correctly. Files attached
    # on EARLIER turns are intentionally NOT re-listed: their contents are
    # already in the resumed session context, so re-listing would just trigger
    # redundant re-reads (wasted latency + tokens).
    prompt = body.message
    if turn_files:
        listing = "\n".join(
            f"- {f['path']} ({f.get('size', '?')} bytes)" for f in turn_files
        )
        prompt = (
            "[The user just attached the following file(s) for this message. Read "
            "each one with the Read tool (use exactly these session-relative paths; "
            "do not look elsewhere on disk) before responding, so your answer "
            "reflects their contents.]\n"
            f"{listing}\n\n"
            f"{body.message}"
        )

    async def event_stream():
        captured_id = meta.get("sdk_session_id")
        agent_blocks: list[dict] = []  # coalesced final blocks for persistence
        async for event in run_turn(
            prompt,
            session_dir=sdir,
            sdk_session_id=meta.get("sdk_session_id"),
        ):
            bt = event["block_type"]
            if bt == "result" and event.get("sdk_session_id"):
                captured_id = event["sdk_session_id"]
            else:
                _coalesce(agent_blocks, event)
            yield f"data: {json.dumps(event)}\n\n"

        # Persist the agent's coalesced turn so reload can rehydrate it.
        if agent_blocks:
            store.append_turn(session_id, {"role": "agent", "blocks": agent_blocks})

        # Persist the SDK session id so the next turn resumes with full context.
        if captured_id and captured_id != meta.get("sdk_session_id"):
            store.update_meta(session_id, sdk_session_id=captured_id)
        yield "data: {\"block_type\": \"done\"}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _coalesce(blocks: list[dict], event: dict) -> None:
    """Fold a streamed event into the persisted block list, merging consecutive
    text/thinking deltas into one block (so the saved transcript matches what the
    user saw, not hundreds of token fragments)."""
    bt = event.get("block_type")
    if bt in ("text", "thinking"):
        last = blocks[-1] if blocks else None
        if last and last["block_type"] == bt:
            last["content"] += event.get("content", "")
        else:
            blocks.append({"block_type": bt, "content": event.get("content", "")})
    elif bt == "tool_use":
        blocks.append({"block_type": "tool_use", "tool": event.get("tool"),
                       "input": event.get("input", {})})
    elif bt == "tool_result":
        blocks.append({"block_type": "tool_result", "tool": event.get("tool"),
                       "content": event.get("content")})
    elif bt == "artifact":
        blocks.append({"block_type": "artifact", "artifact": event.get("artifact")})
    elif bt == "error":
        blocks.append({"block_type": "error", "content": event.get("content")})


# ---- artifact content (for the viewer panel) -------------------------------

@app.get("/sessions/{session_id}/artifacts/{name}")
def get_artifact(session_id: str, name: str):
    try:
        path = store.artifact_path(session_id, name)
    except KeyError:
        raise HTTPException(404, "artifact not found")
    return PlainTextResponse(path.read_text(errors="replace"))


@app.get("/")
def health():
    return {"ok": True, "service": "agent-sdk-chat"}
