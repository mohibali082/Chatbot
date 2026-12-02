import { useCallback, useEffect, useRef, useState } from "react";
import { api, sendMessage, setApiUser } from "./api";
import { ChatView } from "./components/ChatView";
import { ConversationList } from "./components/ConversationList";
import { DocumentsPanel } from "./components/DocumentsPanel";
import type { ConversationDetail, ConversationSummary, DocumentItem, Health, PendingTurn, User } from "./types";

const readStored = (key: string, fallback: string) => {
  try {
    return localStorage.getItem(key) ?? fallback;
  } catch {
    return fallback;
  }
};
const store = (key: string, value: string) => {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* storage unavailable */
  }
};

export default function App() {
  const [users, setUsers] = useState<User[]>([]);
  const [userId, setUserId] = useState(() => readStored("cc.user", "demo"));
  const [health, setHealth] = useState<Health | null>(null);
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [conversation, setConversation] = useState<ConversationDetail | null>(null);
  const [pending, setPending] = useState<PendingTurn | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Developer details (model name, tokens, trace links) are hidden by default; cost stays visible.
  const [devDetails, setDevDetails] = useState(() => readStored("cc.dev", "0") === "1");
  const toggleDev = (on: boolean) => {
    setDevDetails(on);
    store("cc.dev", on ? "1" : "0");
  };

  setApiUser(userId);

  const loadDocuments = useCallback(() => api.documents().then(setDocuments).catch((e) => setError(e.message)), []);
  const loadConversations = useCallback(() => api.conversations().then(setConversations).catch((e) => setError(e.message)), []);
  const loadConversation = useCallback(async (id: string) => {
    try {
      setConversation(await api.conversation(id));
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    api.users().then(setUsers).catch(() => setUsers([]));
    api.health().then(setHealth).catch(() => setHealth(null));
  }, []);

  // Switching user resets the view: every request is scoped to the selected user.
  useEffect(() => {
    setApiUser(userId);
    store("cc.user", userId);
    setActiveId(null);
    setConversation(null);
    setPending(null);
    setError(null);
    loadDocuments();
    loadConversations();
  }, [userId, loadDocuments, loadConversations]);

  // Serverless hosts have no background worker: while uploads are pending, ask the API to process
  // them, one request at a time (each request processes one upload, then returns).
  const jobRunning = useRef(false);
  const inlineJobs = Boolean(health?.inline_jobs);
  const runJobs = useCallback(async () => {
    if (jobRunning.current) return;
    jobRunning.current = true;
    try {
      for (;;) {
        const { processed } = await api.runJob();
        await loadDocuments();
        if (!processed) break;
      }
    } catch {
      /* tried again on the next poll */
    } finally {
      jobRunning.current = false;
    }
  }, [loadDocuments]);

  // Poll while any upload is still being processed.
  const processing = documents.some((d) => d.status === "queued" || d.status === "processing");
  useEffect(() => {
    if (!processing) return;
    if (inlineJobs) runJobs();
    const timer = setInterval(() => {
      loadDocuments();
      if (inlineJobs) runJobs();
    }, 2000);
    return () => clearInterval(timer);
  }, [processing, inlineJobs, loadDocuments, runJobs]);

  async function selectConversation(id: string) {
    setActiveId(id);
    setError(null);
    await loadConversation(id);
  }

  async function newConversation() {
    const conv = await api.createConversation();
    await loadConversations();
    setActiveId(conv.id);
    setConversation({ ...conv, turns: [], total_tokens: 0, total_cost_usd: 0, turn_count: 0 });
    return conv.id;
  }

  async function send(text: string) {
    setError(null);
    let id = activeId;
    try {
      if (!id) id = await newConversation();
    } catch (e) {
      setError((e as Error).message);
      return;
    }
    const convId = id;
    setPending({ question: text, text: "", steps: [], traceUrl: null });
    await sendMessage(convId, text, {
      onTrace: (url) => setPending((p) => (p ? { ...p, traceUrl: url } : p)),
      onToolCall: (name) => setPending((p) => (p ? { ...p, steps: [...p.steps, { name, detail: "" }] } : p)),
      onToolResult: (name, summary) =>
        setPending((p) => {
          if (!p) return p;
          const steps = [...p.steps];
          const idx = steps.findIndex((s) => s.name === name && !s.detail);
          if (idx >= 0) steps[idx] = { name, detail: summary };
          return { ...p, steps };
        }),
      onToken: (t) => setPending((p) => (p ? { ...p, text: p.text + t } : p)),
      onDone: () => undefined,
      onError: (message) => setError(message),
    }).catch((e) => setError((e as Error).message));
    setPending(null);
    await loadConversation(convId);
    await loadConversations();
  }

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <strong>Creative Copilot</strong>
          {health && (
            <span className="muted small">
              {devDetails ? `${health.chat_model} · ` : ""}today {health.today}
            </span>
          )}
        </div>
        <div className="topbar-right">
          <label className="user-select" title="Show model, tokens and trace links">
            <input type="checkbox" checked={devDetails} onChange={(e) => toggleDev(e.target.checked)} />
            Developer details
          </label>
          {devDetails && health?.phoenix_url && (
            <a href={health.phoenix_url} target="_blank" rel="noreferrer">
              Traces ↗
            </a>
          )}
          <label className="user-select">
            User
            <select value={userId} onChange={(e) => setUserId(e.target.value)} disabled={pending !== null}>
              {(users.length ? users : [{ id: userId, display_name: userId }]).map((u) => (
                <option key={u.id} value={u.id}>
                  {u.display_name}
                </option>
              ))}
            </select>
          </label>
        </div>
      </header>
      {health && !health.llm_configured && (
        <div className="banner">GEMINI_API_KEY is not set on the server: uploads will fail to process and chat will not answer.</div>
      )}
      <div className="layout">
        <aside className="sidebar">
          <ConversationList conversations={conversations} activeId={activeId} onSelect={selectConversation} onNew={newConversation} />
          <DocumentsPanel
            documents={documents}
            ensureConversation={async () => activeId ?? (await newConversation())}
            onChanged={loadDocuments}
            devDetails={devDetails}
            maxUploadMb={health?.max_upload_mb}
            maxVideoMb={health?.max_video_mb}
          />
        </aside>
        <ChatView conversation={conversation} pending={pending} error={error} onSend={send} devDetails={devDetails} />
      </div>
    </div>
  );
}
