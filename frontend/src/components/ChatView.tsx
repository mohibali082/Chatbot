import { useEffect, useRef, useState } from "react";
import { tokens, usd } from "../format";
import type { ConversationDetail, PendingTurn } from "../types";
import { PendingTurnView, TurnView } from "./TurnView";

const SUGGESTIONS = [
  "What are the main rules in the brand guide I uploaded?",
  "Which five ads had the best ROAS last month?",
  "Do the hooks of our five ads with the highest CTR follow the brand guide? Point to the rules they break.",
  "What does the brand guide say about discounts?",
];

interface Props {
  conversation: ConversationDetail | null;
  pending: PendingTurn | null;
  error: string | null;
  onSend: (text: string) => void;
  devDetails: boolean;
}

export function ChatView({ conversation, pending, error, onSend, devDetails }: Props) {
  const [text, setText] = useState("");
  const bottom = useRef<HTMLDivElement>(null);
  const busy = pending !== null;

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [conversation?.turns.length, pending?.text, pending?.steps.length]);

  function submit(value: string) {
    const trimmed = value.trim();
    if (!trimmed || busy) return;
    onSend(trimmed);
    setText("");
  }

  const empty = !conversation || (conversation.turns.length === 0 && !pending);
  return (
    <main className="chat">
      <div className="chat-head">
        <div>
          <h1>{conversation?.title ?? "New conversation"}</h1>
          {conversation && (
            <span className="muted small">
              Conversation cost {usd(conversation.total_cost_usd)}
              {devDetails && ` · ${tokens(conversation.total_tokens ?? 0)}`}
            </span>
          )}
        </div>
        {devDetails && conversation?.session_url && (
          <a className="small" href={conversation.session_url} target="_blank" rel="noreferrer">
            All traces for this conversation ↗
          </a>
        )}
      </div>

      <div className="messages">
        {empty && (
          <div className="empty">
            <p>Ask about your ad performance, your uploaded material, or both.</p>
            <div className="suggestions">
              {SUGGESTIONS.map((s) => (
                <button key={s} onClick={() => submit(s)} disabled={busy}>
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}
        {conversation?.turns.map((t) => <TurnView key={t.id} turn={t} devDetails={devDetails} />)}
        {pending && <PendingTurnView pending={pending} devDetails={devDetails} />}
        {error && <p className="error">{error}</p>}
        <div ref={bottom} />
      </div>

      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          submit(text);
        }}
      >
        <textarea
          value={text}
          placeholder={busy ? "Answering…" : "Ask a question (Enter to send, Shift+Enter for a new line)"}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submit(text);
            }
          }}
          rows={2}
          maxLength={4000}
          disabled={busy}
        />
        <button type="submit" disabled={busy || !text.trim()}>
          Send
        </button>
      </form>
    </main>
  );
}
