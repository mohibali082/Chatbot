import type { ConversationDetail, ConversationSummary, DocumentItem, Health, Turn, User } from "./types";

// Empty: same origin (nginx proxies /api). Set VITE_API_BASE when the API is on another domain (Vercel).
const BASE = ((import.meta.env.VITE_API_BASE as string | undefined) ?? "").replace(/\/+$/, "");

let currentUser = "demo";
export const setApiUser = (id: string) => {
  currentUser = id;
};

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: { "X-User-Id": currentUser, ...(init.headers ?? {}) },
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* not JSON */
    }
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return res.status === 204 ? (undefined as T) : res.json();
}

export const api = {
  health: () => request<Health>("/api/health"),
  users: () => request<User[]>("/api/users"),
  documents: () => request<DocumentItem[]>("/api/documents"),
  deleteDocument: (id: string) => request<void>(`/api/documents/${id}`, { method: "DELETE" }),
  upload: (file: File, conversationId?: string) => {
    const form = new FormData();
    form.append("file", file);
    if (conversationId) form.append("conversation_id", conversationId);
    return request<DocumentItem>("/api/uploads", { method: "POST", body: form });
  },
  /** Process the next queued upload on the server (serverless hosts without a worker). */
  runJob: () => request<{ processed: string | null }>("/api/jobs/run", { method: "POST" }),
  conversations: () => request<ConversationSummary[]>("/api/conversations"),
  conversation: (id: string) => request<ConversationDetail>(`/api/conversations/${id}`),
  createConversation: () =>
    request<ConversationDetail>("/api/conversations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    }),
};

export interface StreamHandlers {
  onTrace: (url: string | null) => void;
  onToolCall: (name: string, args: Record<string, unknown>) => void;
  onToolResult: (name: string, summary: string) => void;
  onToken: (text: string) => void;
  onDone: (turn: Turn) => void;
  onError: (message: string, turn?: Turn) => void;
}

/** POST a message and read the Server-Sent Events stream (EventSource cannot POST). */
export async function sendMessage(conversationId: string, message: string, h: StreamHandlers): Promise<void> {
  const res = await fetch(`${BASE}/api/conversations/${conversationId}/messages`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-User-Id": currentUser },
    body: JSON.stringify({ message }),
  });
  if (!res.ok || !res.body) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* not JSON */
    }
    h.onError(String(detail));
    return;
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finished = false;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) >= 0) {
      const raw = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      let event = "message";
      const data: string[] = [];
      for (const line of raw.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      }
      if (!data.length) continue; // keep-alive ping
      const payload = JSON.parse(data.join("\n"));
      switch (event) {
        case "trace":
          h.onTrace(payload.trace_url);
          break;
        case "tool_call":
          h.onToolCall(payload.name, payload.args);
          break;
        case "tool_result":
          h.onToolResult(payload.name, payload.summary);
          break;
        case "token":
          h.onToken(payload.text);
          break;
        case "done":
          finished = true;
          h.onDone(payload.turn);
          break;
        case "error":
          finished = true;
          h.onError(payload.message, payload.turn);
          break;
      }
    }
  }
  if (!finished) h.onError("The connection closed before the answer finished. Reload to see the saved result.");
}
