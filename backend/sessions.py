"""Per-session storage and registry.

Each session owns a directory:

    ./sessions/{session_id}/
    ├── uploads/      files the user uploaded in this session
    ├── workspace/    agent scratch / output space
    └── meta.json     title, timestamps, sdk_session_id, files[]

The agent runs with cwd set to the session dir, so its Read/Bash/Write
tools are naturally scoped to that session's files only.
"""

from __future__ import annotations

import json
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent / "sessions"
ROOT.mkdir(exist_ok=True)


def _meta_path(session_id: str) -> Path:
    return ROOT / session_id / "meta.json"


def _now() -> float:
    return time.time()


def create_session(title: str | None = None) -> dict[str, Any]:
    session_id = uuid.uuid4().hex[:12]
    sdir = ROOT / session_id
    (sdir / "uploads").mkdir(parents=True, exist_ok=True)
    (sdir / "workspace").mkdir(parents=True, exist_ok=True)
    meta = {
        "session_id": session_id,
        "title": title or "New chat",
        "created_at": _now(),
        "last_active": _now(),
        "sdk_session_id": None,  # filled in after first agent turn
        "files": [],            # list of {name, path, size}
        "turns": [],            # persisted transcript: [{role, blocks:[...]}]
    }
    _write_meta(meta)
    return meta


def _write_meta(meta: dict[str, Any]) -> None:
    _meta_path(meta["session_id"]).write_text(json.dumps(meta, indent=2))


def load_meta(session_id: str) -> dict[str, Any]:
    p = _meta_path(session_id)
    if not p.exists():
        raise KeyError(session_id)
    meta = json.loads(p.read_text())
    meta.setdefault("turns", [])  # backfill for sessions created before persistence
    return meta


def append_turn(session_id: str, turn: dict[str, Any]) -> None:
    """Append one transcript turn ({role, blocks:[...]}) to the session.

    Append-only so a reload can rehydrate the visible conversation. Streaming
    deltas are coalesced by the caller into final blocks before persisting.
    """
    meta = load_meta(session_id)
    meta["turns"].append(turn)
    meta["last_active"] = _now()
    _write_meta(meta)


def artifact_path(session_id: str, name: str) -> Path:
    """Resolve an artifact file by name, guarding against path traversal."""
    adir = session_dir(session_id) / "artifacts"
    dest = (adir / Path(name).name).resolve()
    if adir.resolve() not in dest.parents and dest.parent != adir.resolve():
        raise KeyError(name)
    if not dest.exists():
        raise KeyError(name)
    return dest


def update_meta(session_id: str, **fields: Any) -> dict[str, Any]:
    meta = load_meta(session_id)
    meta.update(fields)
    meta["last_active"] = _now()
    _write_meta(meta)
    return meta


def list_sessions() -> list[dict[str, Any]]:
    """Lightweight session list for the sidebar — omits the full transcript
    (turns), which is only needed when a session is actually opened."""
    out = []
    for d in ROOT.iterdir():
        if d.is_dir() and _meta_path(d.name).exists():
            m = load_meta(d.name)
            out.append({k: v for k, v in m.items() if k != "turns"})
    out.sort(key=lambda m: m["last_active"], reverse=True)
    return out


def delete_session(session_id: str) -> None:
    sdir = ROOT / session_id
    if sdir.exists():
        shutil.rmtree(sdir)


def session_dir(session_id: str) -> Path:
    sdir = ROOT / session_id
    if not sdir.exists():
        raise KeyError(session_id)
    return sdir


def uploads_dir(session_id: str) -> Path:
    return session_dir(session_id) / "uploads"


def register_file(session_id: str, name: str, rel_path: str, size: int) -> dict[str, Any]:
    meta = load_meta(session_id)
    meta["files"].append({"name": name, "path": rel_path, "size": size})
    meta["last_active"] = _now()
    _write_meta(meta)
    return meta


def remove_file(session_id: str, name: str) -> dict[str, Any]:
    """Remove an uploaded file from disk and the registry (path-traversal safe)."""
    udir = uploads_dir(session_id)
    safe = Path(name).name
    dest = (udir / safe).resolve()
    if dest.parent == udir.resolve() and dest.exists():
        dest.unlink()
    meta = load_meta(session_id)
    meta["files"] = [f for f in meta["files"] if f.get("name") != safe]
    meta["last_active"] = _now()
    _write_meta(meta)
    return meta
