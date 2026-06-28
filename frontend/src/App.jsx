import React, { useEffect, useRef, useState } from "react";
import BlockRenderer from "./BlockRenderer.jsx";
import ArtifactViewer from "./ArtifactViewer.jsx";
import ErrorBoundary from "./ErrorBoundary.jsx";

const API = ""; // same-origin via Vite proxy

export default function App() {
  const [sessions, setSessions] = useState([]);
  const [activeId, setActiveId] = useState(null);
  const [meta, setMeta] = useState(null);
  const [turns, setTurns] = useState([]); // [{role, blocks:[]}]
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [viewing, setViewing] = useState(null); // artifact being viewed, or null
  const [uploading, setUploading] = useState([]); // [{name, status:'uploading'|'error'}]
  const [pending, setPending] = useState([]); // files attached to the composer, not yet sent
  const scrollRef = useRef(null);
  const pinnedToBottom = useRef(true);

  useEffect(() => { refreshSessions(); }, []);
  useEffect(() => { if (activeId) loadSession(activeId); }, [activeId]);

  // Scroll-follow: while streaming, keep the view pinned to the latest content,
  // but respect the user scrolling up to read history (Claude-like behaviour).
  useEffect(() => {
    const el = scrollRef.current;
    if (el && pinnedToBottom.current) el.scrollTop = el.scrollHeight;
  }, [turns]);

  function onScroll() {
    const el = scrollRef.current;
    if (!el) return;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    pinnedToBottom.current = nearBottom;
  }

  async function refreshSessions() {
    const r = await fetch(`${API}/sessions`);
    const list = await r.json();
    setSessions(list);
    if (!activeId && list.length) setActiveId(list[0].session_id);
  }

  async function loadSession(id) {
    setViewing(null);
    setUploading([]);
    setPending([]);
    const r = await fetch(`${API}/sessions/${id}`);
    const m = await r.json();
    setMeta(m);
    // Rehydrate the visible transcript from the persisted turns so switching
    // sessions / reloading shows the prior conversation (not an empty pane).
    setTurns(Array.isArray(m.turns) ? m.turns : []);
    pinnedToBottom.current = true;
  }

  async function newSession() {
    const r = await fetch(`${API}/sessions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const m = await r.json();
    await refreshSessions();
    setActiveId(m.session_id);
  }

  async function deleteSession(id, e) {
    e.stopPropagation();
    await fetch(`${API}/sessions/${id}`, { method: "DELETE" });
    if (id === activeId) { setActiveId(null); setMeta(null); setTurns([]); setViewing(null); }
    refreshSessions();
  }

  async function uploadFiles(fileList) {
    if (!activeId) return;
    const files = Array.from(fileList);
    // show an in-progress chip per file immediately
    setUploading((u) => [...u, ...files.map((f) => ({ name: f.name, status: "uploading" }))]);

    for (const file of files) {
      const fd = new FormData();
      fd.append("file", file);
      try {
        const r = await fetch(`${API}/sessions/${activeId}/upload`, { method: "POST", body: fd });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const info = await r.json(); // {name, path, size}
        // success: clear its progress chip, add it to the composer's pending tray
        setUploading((u) => u.filter((x) => x.name !== file.name));
        setPending((p) => [...p.filter((x) => x.name !== info.name), info]);
      } catch {
        setUploading((u) =>
          u.map((x) => (x.name === file.name ? { ...x, status: "error" } : x)));
      }
    }
  }

  async function removeFile(name) {
    if (!activeId) return;
    // drop from the composer tray (pending) and any error chip immediately
    setPending((p) => p.filter((f) => f.name !== name));
    setUploading((u) => u.filter((x) => x.name !== name));
    try {
      await fetch(`${API}/sessions/${activeId}/files/${encodeURIComponent(name)}`, { method: "DELETE" });
    } catch { /* best-effort */ }
  }

  function openArtifact(artifact) {
    setViewing({ ...artifact, sessionId: activeId });
  }

  async function send() {
    const text = input.trim();
    if (!text || !activeId || busy) return;
    setInput("");
    setBusy(true);
    pinnedToBottom.current = true;

    // Files attached in the composer ride along with THIS turn, then clear from
    // the input (they appear as chips on the sent user message instead).
    const attached = pending.map((f) => ({ name: f.name, path: f.path, size: f.size }));
    const userBlocks = [{ block_type: "text", content: text }];
    if (attached.length) userBlocks.push({ block_type: "files", files: attached });
    setTurns((t) => [...t, { role: "user", blocks: userBlocks }]);
    setTurns((t) => [...t, { role: "agent", blocks: [] }]);
    setPending([]); // clear the composer's attachment tray

    let res;
    try {
      res = await fetch(`${API}/sessions/${activeId}/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, files: attached.map((f) => f.name) }),
      });
    } catch (err) {
      applyEvent({ block_type: "error", content: String(err) });
      setBusy(false);
      return;
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop();
      for (const part of parts) {
        const line = part.replace(/^data: /, "").trim();
        if (!line) continue;
        let ev;
        try { ev = JSON.parse(line); } catch { continue; }
        applyEvent(ev);
      }
    }
    setBusy(false);
    refreshSessions(); // title may have been set from first message
  }

  function applyEvent(ev) {
    if (ev.block_type === "done" || ev.block_type === "result") {
      // mark tool pills finished, settle thinking, and drop any leftover
      // progress block (e.g. if the turn ended without an artifact event)
      setTurns((t) => mutateLast(t, (blocks) =>
        blocks
          .filter((b) => b.block_type !== "tool_progress")
          .map((b) => {
            if (b.block_type === "tool_use") return { ...b, running: false };
            if (b.block_type === "thinking" && b.live) return { ...b, live: false };
            return b;
          })));
      return;
    }
    setTurns((t) => mutateLast(t, (blocks) => {
      // stream thinking into a single growing, live block (collapsed once the
      // answer or a tool call begins — see `live`/`done` handling below)
      if (ev.block_type === "thinking") {
        const last = blocks[blocks.length - 1];
        if (last && last.block_type === "thinking" && last.live) {
          const copy = blocks.slice(0, -1);
          return [...copy, { ...last, content: last.content + ev.content }];
        }
        return [...blocks, { block_type: "thinking", content: ev.content, live: true }];
      }
      // stream text into a single growing text block for smooth token rendering
      if (ev.block_type === "text") {
        const settled = settleThinking(blocks);
        const last = settled[settled.length - 1];
        if (last && last.block_type === "text") {
          const copy = settled.slice(0, -1);
          return [...copy, { ...last, content: last.content + ev.content }];
        }
        return [...settled, { block_type: "text", content: ev.content }];
      }
      if (ev.block_type === "tool_use") {
        return [...settleThinking(blocks), { ...ev, running: true }];
      }
      // Live "Creating artifact…" progress: one growing block, updated in place.
      if (ev.block_type === "tool_progress") {
        const settled = settleThinking(blocks);
        const last = settled[settled.length - 1];
        if (last && last.block_type === "tool_progress") {
          const copy = settled.slice(0, -1);
          return [...copy, { ...last, title: ev.title ?? last.title, chars: ev.chars ?? last.chars, done: ev.phase === "done" }];
        }
        return [...settled, { block_type: "tool_progress", tool: ev.tool, title: ev.title, chars: ev.chars || 0, done: ev.phase === "done" }];
      }
      if (ev.block_type === "artifact") {
        // the artifact is ready — drop the transient progress block, add the card
        const cleaned = settleThinking(blocks).filter((b) => b.block_type !== "tool_progress");
        return [...cleaned, { block_type: "artifact", artifact: ev.artifact }];
      }
      return [...blocks, ev];
    }));
  }

  const showWelcome = activeId && turns.length === 0 && !busy;

  return (
    <div className={`app ${viewing ? "with-panel" : ""}`}>
      <aside className="sidebar">
        <div className="brand">Agent Console</div>
        <button className="new-btn" onClick={newSession}>+ New chat</button>
        <div className="session-list">
          {sessions.map((s) => (
            <div
              key={s.session_id}
              className={`session-item ${s.session_id === activeId ? "active" : ""}`}
              onClick={() => setActiveId(s.session_id)}
            >
              <span className="session-title">{s.title}</span>
              <span className="session-meta">{s.files?.length || 0} files</span>
              <button className="del" onClick={(e) => deleteSession(s.session_id, e)}>×</button>
            </div>
          ))}
        </div>
      </aside>

      <main
        className={`chat ${dragging ? "dragging" : ""}`}
        onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault(); setDragging(false);
          if (e.dataTransfer.files?.length) uploadFiles(e.dataTransfer.files);
        }}
      >
        {!activeId ? (
          <div className="empty">
            <p>No session selected.</p>
            <button className="new-btn" onClick={newSession}>Start a new chat</button>
          </div>
        ) : (
          <>
            <div className="transcript" ref={scrollRef} onScroll={onScroll}>
              {showWelcome && (
                <div className="welcome">
                  <h1>How can I help?</h1>
                  <p>Ask a question, drop a file, or request a document — I’ll
                     save anything substantial as an artifact you can open.</p>
                </div>
              )}
              {/* key includes activeId so switching sessions remounts turns
                  cleanly instead of reusing stale stateful children by index */}
              {turns.map((turn, i) => {
                const streaming = busy && turn.role === "agent" && i === turns.length - 1;
                return (
                <div key={`${activeId}:${i}`} className={`turn ${turn.role} ${streaming ? "streaming" : ""}`}>
                  {turn.role === "user" ? (
                    <div className="user-turn">
                      {(() => {
                        const fb = turn.blocks.find((b) => b.block_type === "files");
                        const tb = turn.blocks.find((b) => b.block_type === "text");
                        return (
                          <>
                            {fb?.files?.length > 0 && (
                              <div className="user-files">
                                {fb.files.map((f, k) => (
                                  <TurnFileCard key={k} file={f} />
                                ))}
                              </div>
                            )}
                            {tb?.content && <div className="user-bubble">{tb.content}</div>}
                          </>
                        );
                      })()}
                    </div>
                  ) : (
                    <div className="agent-stack">
                      {turn.blocks.map((b, j) => (
                        <ErrorBoundary key={j} resetKey={activeId}>
                          <BlockRenderer block={b} onOpenArtifact={openArtifact} />
                        </ErrorBoundary>
                      ))}
                      {busy && i === turns.length - 1 && turn.blocks.length === 0 && (
                        <div className="thinking-dots"><span /><span /><span /></div>
                      )}
                    </div>
                  )}
                </div>
                );
              })}
            </div>

            <div className="composer-wrap">
              <div className="composer">
                {(pending.length > 0 || uploading.length > 0) && (
                  <div className="composer-files">
                    {pending.map((f, i) => (
                      <FileChip key={`f${i}`} name={f.name} meta={fileMeta(f)}
                        state="done" onRemove={() => removeFile(f.name)} />
                    ))}
                    {uploading.map((u, i) => (
                      <FileChip key={`u${i}`} name={u.name}
                        meta={u.status === "uploading" ? "uploading…" : "failed"}
                        state={u.status} onRemove={() => removeFile(u.name)} />
                    ))}
                  </div>
                )}

                <textarea
                  className="composer-input"
                  value={input}
                  rows={1}
                  placeholder="Write a message…"
                  onChange={(e) => setInput(e.target.value)}
                  onInput={(e) => { e.target.style.height = "auto"; e.target.style.height = Math.min(e.target.scrollHeight, 200) + "px"; }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
                  }}
                />

                <div className="composer-toolbar">
                  <div className="toolbar-left">
                    <label className="icon-btn" title="Attach files">
                      <input type="file" multiple hidden
                        onChange={(e) => e.target.files && uploadFiles(e.target.files)} />
                      <PlusIcon />
                    </label>
                  </div>
                  <div className="toolbar-right">
                    <span className="model-label">Opus 4.8</span>
                    <button
                      className="send-circle"
                      onClick={send}
                      disabled={busy || !input.trim()}
                      title="Send"
                      aria-label="Send message"
                    >
                      {busy ? <span className="send-spinner" /> : <ArrowUpIcon />}
                    </button>
                  </div>
                </div>
              </div>
              <div className="composer-hint">Enter to send · Shift+Enter for newline</div>
            </div>
          </>
        )}
      </main>

      {viewing && (
        <ArtifactViewer artifact={viewing} onClose={() => setViewing(null)} />
      )}
    </div>
  );
}

function settleThinking(blocks) {
  return blocks.map((b) =>
    b.block_type === "thinking" && b.live ? { ...b, live: false } : b);
}

// ---- composer subcomponents ------------------------------------------------

const IMG_EXT = /\.(png|jpe?g|gif|webp|svg|bmp)$/i;

function fileMeta(f) {
  const ext = (f.name.split(".").pop() || "").toUpperCase();
  const size = f.size != null ? humanSize(f.size) : null;
  return [ext, size].filter(Boolean).join(" · ");
}

function humanSize(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

// Card shown on a sent user turn (the reference's top-right attachment card).
function TurnFileCard({ file }) {
  const ext = (file.name.split(".").pop() || "?").slice(0, 4).toUpperCase();
  const sub = file.size != null ? humanSize(file.size) : null;
  return (
    <div className="turn-file" title={file.name}>
      <div className="tf-name">{file.name}</div>
      {sub && <div className="tf-sub">{sub}</div>}
      <div className="tf-badge">{ext}</div>
    </div>
  );
}

function FileChip({ name, meta, state, onRemove }) {
  const isImg = IMG_EXT.test(name);
  const ext = (name.split(".").pop() || "?").slice(0, 4).toUpperCase();
  return (
    <div className={`f-chip ${state}`} title={name}>
      <span className={`f-thumb ${isImg ? "img" : ""}`} aria-hidden="true">
        {state === "uploading"
          ? <span className="f-spin" />
          : isImg ? <ImageIcon /> : <span className="f-ext">{ext}</span>}
      </span>
      <span className="f-info">
        <span className="f-name">{name}</span>
        {meta && <span className="f-meta">{meta}</span>}
      </span>
      <button className="f-remove" onClick={onRemove} aria-label={`Remove ${name}`}>
        <XIcon />
      </button>
    </div>
  );
}

function PlusIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" strokeLinecap="round"><path d="M12 5v14M5 12h14" /></svg>
  );
}
function ArrowUpIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 19V5M5 12l7-7 7 7" /></svg>
  );
}
function XIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2.2" strokeLinecap="round"><path d="M18 6 6 18M6 6l12 12" /></svg>
  );
}
function ImageIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <rect x="3" y="3" width="18" height="18" rx="2" />
      <circle cx="8.5" cy="8.5" r="1.5" /><path d="m21 15-5-5L5 21" /></svg>
  );
}

function mutateLast(turns, fn) {
  if (!turns.length) return turns;
  const copy = turns.slice();
  const last = copy[copy.length - 1];
  copy[copy.length - 1] = { ...last, blocks: fn(last.blocks) };
  return copy;
}
