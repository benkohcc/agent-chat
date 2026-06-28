import React, { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

/*
 * Single place markdown is rendered, so GFM support (tables, strikethrough,
 * task lists, autolinks) is consistent everywhere. react-markdown does NOT
 * render tables without remark-gfm — that was why a requested table showed up
 * as raw pipes. Content is coerced to a string so a null/undefined block can
 * never throw and blank the transcript.
 */
export function MD({ children }) {
  const text = typeof children === "string" ? children : (children == null ? "" : String(children));
  return <Markdown remarkPlugins={[remarkGfm]}>{text}</Markdown>;
}

/*
 * BlockRenderer is the widget router.
 *
 * Every event streamed from the backend carries a `block_type`. This component
 * maps each type to a UI component. To add a new widget later (e.g. a chart the
 * agent emits via a custom `show_chart` MCP tool), add one case here and one
 * component — nothing else in the app changes.
 */

function ThinkingBlock({ content, live }) {
  // Design intent: reasoning is secondary to the answer. While the model is
  // actively thinking we auto-expand and stream it (with a live indicator);
  // once the answer begins we collapse it into a quiet, on-demand disclosure
  // so it never competes with the response. The user can still re-open it.
  const [open, setOpen] = useState(live);
  const userToggled = useRef(false);
  const bodyRef = useRef(null);

  // Follow the live state unless the user has explicitly toggled this block.
  useEffect(() => {
    if (!userToggled.current) setOpen(live);
  }, [live]);

  // Keep the streaming reasoning scrolled to the latest line while live + open.
  useEffect(() => {
    if (live && open && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
    }
  }, [content, live, open]);

  return (
    <div className={`thinking-block ${live ? "live" : "settled"}`}>
      <button
        className="thinking-head"
        onClick={() => { userToggled.current = true; setOpen((o) => !o); }}
        aria-expanded={open}
      >
        <span className="thinking-icon" aria-hidden="true" />
        <span className="thinking-label">{live ? "Thinking" : "Thought process"}</span>
        {live && <span className="thinking-ellipsis" aria-hidden="true" />}
        <span className="thinking-chevron" data-open={open} aria-hidden="true">›</span>
      </button>
      {open && (
        <div className="thinking-body" ref={bodyRef}>
          <MD>{content}</MD>
        </div>
      )}
    </div>
  );
}

function ToolUsePill({ tool, input, running }) {
  const label = describeTool(tool, input);
  // friendly name: strip mcp__server__ prefix from in-process tools
  const name = String(tool || "tool").replace(/^mcp__[^_]+__/, "");
  return (
    <div className={`tool-pill ${running ? "running" : "done"}`}>
      <span className="tool-dot" />
      <span className="tool-name">{name}</span>
      <span className="tool-detail">{label}</span>
    </div>
  );
}

function ToolResult({ tool, content }) {
  // WebSearch results often arrive as a list of {title,url,...}. Render as cards
  // when we can; fall back to a collapsed mono block otherwise.
  const cards = extractSearchCards(content);
  if (cards.length) {
    return (
      <div className="result-cards">
        {cards.map((c, i) => (
          <a key={i} className="result-card" href={c.url} target="_blank" rel="noreferrer">
            <div className="result-title">{c.title}</div>
            {c.url && <div className="result-url">{hostOf(c.url)}</div>}
          </a>
        ))}
      </div>
    );
  }
  return null; // non-search tool results stay quiet in the prototype UI
}

const KIND_ICON = {
  markdown: "¶", text: "¶", code: "{ }", html: "</>",
  csv: "▦", json: "{ }", svg: "◐",
};

function ArtifactProgress({ title, chars, done }) {
  // Live status while create_artifact streams its content (the formerly-silent
  // phase). Shows the title once known and an animated, climbing char count so
  // the UI never looks stuck.
  return (
    <div className={`artifact-progress ${done ? "done" : ""}`} role="status" aria-live="polite">
      <span className="ap-spinner" aria-hidden="true" />
      <span className="ap-text">
        <span className="ap-label">
          {done ? "Finalizing artifact" : "Creating artifact"}
          {title ? <> · <strong>{title}</strong></> : null}
        </span>
        {chars > 0 && (
          <span className="ap-bytes">{chars.toLocaleString()} chars written</span>
        )}
      </span>
      <span className="ap-bar" aria-hidden="true"><span /></span>
    </div>
  );
}

function ArtifactWidget({ artifact, onOpenArtifact }) {
  const icon = KIND_ICON[artifact.kind] || "◰";
  const subtitle = [
    artifact.language || artifact.kind,
    artifact.bytes != null ? `${formatBytes(artifact.bytes)}` : null,
  ].filter(Boolean).join(" · ");
  return (
    <button className="artifact-card" onClick={() => onOpenArtifact?.(artifact)}>
      <span className="artifact-icon" data-kind={artifact.kind}>{icon}</span>
      <span className="artifact-meta">
        <span className="artifact-title">{artifact.title}</span>
        <span className="artifact-sub">{subtitle}</span>
      </span>
      <span className="artifact-open">Open ›</span>
    </button>
  );
}

export default function BlockRenderer({ block, onOpenArtifact }) {
  switch (block.block_type) {
    case "thinking":
      return <ThinkingBlock content={block.content} live={block.live} />;
    case "text":
      return (
        <div className="agent-text">
          <MD>{block.content}</MD>
        </div>
      );
    case "tool_use":
      return <ToolUsePill tool={block.tool} input={block.input} running={block.running} />;
    case "tool_result":
      return <ToolResult tool={block.tool} content={block.content} />;
    case "tool_progress":
      return <ArtifactProgress title={block.title} chars={block.chars} done={block.done} />;
    case "artifact":
      return <ArtifactWidget artifact={block.artifact} onOpenArtifact={onOpenArtifact} />;
    case "error":
      return <div className="agent-error">{block.content}</div>;
    // ---- add future widget types here -------------------------------------
    // case "chart":  return <ChartWidget spec={block.spec} />;
    default:
      return null;
  }
}

// ---- helpers ---------------------------------------------------------------

function describeTool(tool, input = {}) {
  if (tool === "WebSearch") return input.query || "";
  if (tool === "Read") return prettyPath(input.file_path || input.path);
  if (tool === "Write") return prettyPath(input.file_path || input.path);
  return "";
}

function prettyPath(p) {
  if (!p) return "";
  return String(p).split("/").pop();
}

function formatBytes(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function extractSearchCards(content) {
  try {
    const items = Array.isArray(content) ? content : [];
    const out = [];
    for (const it of items) {
      const text = typeof it === "string" ? it : it?.text;
      if (!text) continue;
      // tolerate JSON-encoded result lists
      try {
        const parsed = JSON.parse(text);
        if (Array.isArray(parsed)) {
          for (const r of parsed) {
            if (r?.title) out.push({ title: r.title, url: r.url });
          }
        }
      } catch {
        /* not JSON — ignore for card view */
      }
    }
    return out;
  } catch {
    return [];
  }
}

function hostOf(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}
