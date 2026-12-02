import { useRef, useState } from "react";
import { api } from "../api";
import { bytes, usd } from "../format";
import type { DocumentItem } from "../types";

interface Props {
  documents: DocumentItem[];
  /** Returns the open conversation, creating one if needed, so an upload and the chat
   *  that follows share one conversation (and one trace session in Phoenix). */
  ensureConversation: () => Promise<string>;
  devDetails: boolean;
  onChanged: () => void;
  /** Server limits (from /api/health); checked before uploading for a clear message. */
  maxUploadMb?: number;
  maxVideoMb?: number;
}

const ACCEPT = ".pdf,.txt,.md,.markdown,.mp4,.mov,.m4v,.webm";
const VIDEO = /\.(mp4|mov|m4v|webm)$/i;

export function DocumentsPanel({ documents, ensureConversation, onChanged, devDetails, maxUploadMb, maxVideoMb }: Props) {
  const input = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function upload(files: FileList | null) {
    if (!files?.length) return;
    for (const file of Array.from(files)) {
      const limitMb = VIDEO.test(file.name) ? maxVideoMb : maxUploadMb;
      if (limitMb && file.size > limitMb * 1024 * 1024) {
        setError(`${file.name} is ${bytes(file.size)}. The maximum on this server is ${limitMb} MB.`);
        if (input.current) input.current.value = "";
        return;
      }
    }
    setUploading(true);
    setError(null);
    try {
      const conversationId = await ensureConversation();
      for (const file of Array.from(files)) {
        await api.upload(file, conversationId);
      }
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setUploading(false);
      if (input.current) input.current.value = "";
    }
  }

  async function remove(doc: DocumentItem) {
    if (!confirm(`Delete ${doc.filename}? Its chunks and rules are removed too.`)) return;
    try {
      await api.deleteDocument(doc.id);
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Uploaded material</h2>
      </div>
      <label
        className={`dropzone ${uploading ? "busy" : ""}`}
        onDragOver={(e) => e.preventDefault()}
        onDrop={(e) => {
          e.preventDefault();
          upload(e.dataTransfer.files);
        }}
      >
        <input ref={input} type="file" accept={ACCEPT} multiple hidden onChange={(e) => upload(e.target.files)} />
        {uploading ? "Uploading…" : "Drop a PDF, text or video file, or click to choose"}
      </label>
      {error && <p className="error small">{error}</p>}
      {documents.length === 0 && <p className="muted small">Nothing uploaded yet. Try sample_docs/lumen_brand_guide.pdf.</p>}
      <ul className="doc-list">
        {documents.map((d) => (
          <li key={d.id} className="doc">
            <div className="doc-row">
              <span className="doc-name" title={d.filename}>
                {d.filename}
              </span>
              <span className={`badge ${d.status}`}>{d.status}</span>
            </div>
            {(d.status === "queued" || d.status === "processing") && (
              <>
                <div className="progress">
                  <div style={{ width: `${Math.max(4, d.progress)}%` }} />
                </div>
                <div className="muted small">{d.stage}</div>
              </>
            )}
            {d.status === "failed" && <div className="error small">{d.error}</div>}
            <div className="doc-meta muted small">
              {d.doc_type ?? d.kind} · {bytes(d.size_bytes)}
              {d.status === "ready" && <> · {usd(d.cost_usd)}</>}
              {devDetails && d.trace_url && (
                <>
                  {" · "}
                  <a href={d.trace_url} target="_blank" rel="noreferrer">
                    trace ↗
                  </a>
                </>
              )}
              {" · "}
              <button className="link" onClick={() => remove(d)}>
                delete
              </button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
