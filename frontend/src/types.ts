export type DocStatus = "queued" | "processing" | "ready" | "failed";

export interface DocumentItem {
  id: string;
  filename: string;
  kind: "pdf" | "text" | "video";
  status: DocStatus;
  stage: string | null;
  progress: number;
  error: string | null;
  doc_type: string | null;
  summary: string | null;
  size_bytes: number;
  cost_usd: number;
  trace_url: string | null;
  created_at: string;
}

export interface Citation {
  cite: string;
  filename: string;
  section: string | null;
  snippet: string;
  cited: boolean;
}

export interface ToolUse {
  name: string;
  args: Record<string, unknown>;
}

export interface Turn {
  id: number;
  question: string;
  answer: string | null;
  error: string | null;
  citations: Citation[];
  tools_used: ToolUse[];
  grounding: { checked: number; unsupported: string[]; ok: boolean } | null;
  trace_id: string | null;
  trace_url: string | null;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  latency_ms: number | null;
}

export interface ConversationSummary {
  id: string;
  title: string | null;
  updated_at: string;
  total_cost_usd: number;
  turn_count: number;
}

export interface ConversationDetail extends ConversationSummary {
  turns: Turn[];
  total_tokens: number;
  session_url: string | null;
}

export interface User {
  id: string;
  display_name: string;
}

/** A message being streamed, before it is stored as a Turn. */
export interface PendingTurn {
  question: string;
  text: string;
  steps: { name: string; detail: string }[];
  traceUrl: string | null;
}

export interface Health {
  llm_configured: boolean;
  chat_model: string;
  today: string;
  phoenix_url: string | null;
  max_upload_mb?: number;
  max_video_mb?: number;
  /** No background worker on the server (serverless): the UI drives processing via /api/jobs/run. */
  inline_jobs?: boolean;
}
