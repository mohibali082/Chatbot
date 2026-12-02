export const usd = (value: number | null | undefined) => {
  const v = Number(value ?? 0);
  if (v === 0) return "$0";
  return v < 0.01 ? `$${v.toFixed(5)}` : `$${v.toFixed(4)}`;
};

export const seconds = (ms: number | null | undefined) => (ms == null ? "" : `${(ms / 1000).toFixed(1)}s`);

export const tokens = (n: number) => `${n.toLocaleString()} tokens`;

export const bytes = (n: number) =>
  n > 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;

const TOOL_LABELS: Record<string, string> = {
  query_ads: "Queried ads",
  aggregate_ads: "Aggregated ads",
  get_ads: "Looked up ads",
  search_documents: "Searched uploads",
  get_document_rules: "Read brand rules",
  get_video_analysis: "Read video analysis",
};

export const toolLabel = (name: string) => TOOL_LABELS[name] ?? name;
