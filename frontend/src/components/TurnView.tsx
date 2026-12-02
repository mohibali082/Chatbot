import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { seconds, tokens, toolLabel, usd } from "../format";
import type { PendingTurn, Turn } from "../types";

function Markdown({ text }: { text: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
    </div>
  );
}

export function TurnView({ turn, devDetails }: { turn: Turn; devDetails: boolean }) {
  const cited = turn.citations.filter((c) => c.cited);
  const sources = cited.length ? cited : [];
  const unsupported = turn.grounding?.unsupported ?? [];
  return (
    <div className="turn">
      <div className="bubble user">{turn.question}</div>
      <div className="bubble assistant">
        {turn.tools_used.length > 0 && (
          <div className="steps">
            {turn.tools_used.map((t, i) => (
              <span key={i} className="chip" title={JSON.stringify(t.args, null, 2)}>
                {toolLabel(t.name)}
              </span>
            ))}
          </div>
        )}
        {turn.error ? <p className="error">{turn.error}</p> : <Markdown text={turn.answer ?? ""} />}
        {sources.length > 0 && (
          <details className="sources">
            <summary>Sources ({sources.length})</summary>
            <ul>
              {sources.map((c) => (
                <li key={c.cite}>
                  <strong>{c.cite}</strong>
                  <div className="muted small">{c.snippet}</div>
                </li>
              ))}
            </ul>
          </details>
        )}
        {unsupported.length > 0 && (
          <p className="warning small">
            ⚠ Not found in tool results: {unsupported.join(", ")}. Check the trace before relying on these numbers.
          </p>
        )}
        <div className="meta muted small">
          {seconds(turn.latency_ms)}
          {devDetails && ` · ${tokens(turn.input_tokens + turn.output_tokens)}`} · {usd(turn.cost_usd)}
          {devDetails && turn.trace_url && (
            <>
              {" · "}
              <a href={turn.trace_url} target="_blank" rel="noreferrer">
                View trace ↗
              </a>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

export function PendingTurnView({ pending, devDetails }: { pending: PendingTurn; devDetails: boolean }) {
  return (
    <div className="turn">
      <div className="bubble user">{pending.question}</div>
      <div className="bubble assistant">
        <div className="steps">
          {pending.steps.map((s, i) => (
            <span key={i} className="chip">
              {toolLabel(s.name)}
              {s.detail ? `: ${s.detail}` : "…"}
            </span>
          ))}
        </div>
        {pending.text ? <Markdown text={pending.text} /> : <p className="muted thinking">Thinking…</p>}
        {devDetails && pending.traceUrl && (
          <div className="meta muted small">
            <a href={pending.traceUrl} target="_blank" rel="noreferrer">
              Live trace ↗
            </a>
          </div>
        )}
      </div>
    </div>
  );
}
