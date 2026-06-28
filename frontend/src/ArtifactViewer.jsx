import React, { useEffect, useState } from "react";
import { MD } from "./BlockRenderer.jsx";

/*
 * ArtifactViewer — a Claude-style side panel for viewing a single artifact.
 *
 * It fetches the artifact's text from the backend and renders it according to
 * its `kind`: markdown rendered, code in a mono block, html in a sandboxed
 * iframe preview (with a source toggle), svg inline, csv as a table, json
 * pretty-printed. Includes copy + download.
 */
export default function ArtifactViewer({ artifact, onClose }) {
  const [text, setText] = useState(null);
  const [error, setError] = useState(null);
  const [showSource, setShowSource] = useState(false);
  const [copied, setCopied] = useState(false);

  const url = `/sessions/${artifact.sessionId}/artifacts/${encodeURIComponent(artifact.id)}`;

  useEffect(() => {
    let alive = true;
    setText(null); setError(null); setShowSource(false);
    fetch(url)
      .then((r) => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.text(); })
      .then((t) => { if (alive) setText(t); })
      .catch((e) => { if (alive) setError(String(e)); });
    return () => { alive = false; };
  }, [url]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text || "");
      setCopied(true);
      setTimeout(() => setCopied(false), 1200);
    } catch { /* clipboard may be blocked; ignore */ }
  }

  const previewable = artifact.kind === "html" || artifact.kind === "svg";

  return (
    <aside className="panel">
      <header className="panel-head">
        <div className="panel-titles">
          <div className="panel-title">{artifact.title}</div>
          <div className="panel-sub">{artifact.language || artifact.kind}</div>
        </div>
        <div className="panel-actions">
          {previewable && (
            <button className="panel-btn" onClick={() => setShowSource((s) => !s)}>
              {showSource ? "Preview" : "Source"}
            </button>
          )}
          <button className="panel-btn" onClick={copy} disabled={text == null}>
            {copied ? "Copied" : "Copy"}
          </button>
          <a className="panel-btn" href={url} download={artifact.id}>Download</a>
          <button className="panel-btn close" onClick={onClose} aria-label="Close">×</button>
        </div>
      </header>

      <div className="panel-body">
        {error && <div className="agent-error">Couldn’t load artifact: {error}</div>}
        {text == null && !error && <div className="panel-loading">Loading…</div>}
        {text != null && (
          <ArtifactBody artifact={artifact} text={text} showSource={showSource} />
        )}
      </div>
    </aside>
  );
}

function ArtifactBody({ artifact, text, showSource }) {
  const { kind, language } = artifact;

  if (kind === "html" && !showSource) {
    return (
      <iframe
        className="artifact-frame"
        sandbox="allow-scripts"
        srcDoc={text}
        title={artifact.title}
      />
    );
  }
  if (kind === "svg" && !showSource) {
    return <div className="artifact-svg" dangerouslySetInnerHTML={{ __html: text }} />;
  }
  if (kind === "markdown" || kind === "text") {
    return (
      <div className="artifact-doc">
        <MD>{text}</MD>
      </div>
    );
  }
  if (kind === "csv") {
    return <CsvTable text={text} />;
  }
  if (kind === "json") {
    let pretty = text;
    try { pretty = JSON.stringify(JSON.parse(text), null, 2); } catch { /* keep raw */ }
    return <pre className="artifact-code"><code>{pretty}</code></pre>;
  }
  // code (and html/svg source view)
  return (
    <pre className="artifact-code" data-lang={language || ""}>
      <code>{text}</code>
    </pre>
  );
}

function CsvTable({ text }) {
  const rows = text.trim().split(/\r?\n/).map(splitCsvLine);
  if (!rows.length) return null;
  const [head, ...body] = rows;
  return (
    <div className="artifact-table-wrap">
      <table className="artifact-table">
        <thead><tr>{head.map((c, i) => <th key={i}>{c}</th>)}</tr></thead>
        <tbody>
          {body.map((r, i) => (
            <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// minimal CSV line splitter that tolerates quoted fields with commas
function splitCsvLine(line) {
  const out = [];
  let cur = "", inQ = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (inQ) {
      if (ch === '"' && line[i + 1] === '"') { cur += '"'; i++; }
      else if (ch === '"') inQ = false;
      else cur += ch;
    } else if (ch === '"') inQ = true;
    else if (ch === ",") { out.push(cur); cur = ""; }
    else cur += ch;
  }
  out.push(cur);
  return out;
}
