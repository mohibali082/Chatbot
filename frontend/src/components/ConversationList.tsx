import { usd } from "../format";
import type { ConversationSummary } from "../types";

interface Props {
  conversations: ConversationSummary[];
  activeId: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
}

export function ConversationList({ conversations, activeId, onSelect, onNew }: Props) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Conversations</h2>
        <button className="small-btn" onClick={onNew}>
          + New
        </button>
      </div>
      {conversations.length === 0 && <p className="muted small">No conversations yet.</p>}
      <ul className="conv-list">
        {conversations.map((c) => (
          <li key={c.id}>
            <button className={`conv ${c.id === activeId ? "active" : ""}`} onClick={() => onSelect(c.id)}>
              <span className="conv-title">{c.title ?? "New conversation"}</span>
              <span className="muted small">
                {c.turn_count} turns · {usd(c.total_cost_usd)}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
