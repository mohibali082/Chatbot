"""The Creative Copilot LangGraph.

    START -> guard_input --(blocked)--> finalize -> END
                  \\--(allowed)--> prepare -> agent --(tool calls?)--> tools -> track_results -> agent ...
                                                \\--(no tool calls)--> finalize -> END

* guard_input    input guardrail: blocks prompt injection, model-disclosure probes, off-topic and
                 harmful requests with a fixed reply; the main model is not called.
* prepare        loads per-turn context (date, data overview, the user's uploads).
* agent          the LLM with the tools bound. It decides to query the ad data, search
                 the uploads, or both. It is made to answer after N tool rounds.
* tools          runs the tool calls (ToolNode); tool errors are returned to the model.
* track_results  remembers the ad IDs of the latest result set for follow-ups.
* finalize       output guardrail (no model/prompt/key leaks), then checks every number in the
                 answer against the tool outputs.

State is checkpointed in Postgres per conversation (thread_id), so a
conversation survives a server restart.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from app.agent.context import build_turn_context
from app.agent.grounding import check_numbers
from app.agent.guardrails import Classifier, check_input, check_output, reply_for
from app.agent.prompts import FORCE_ANSWER_NOTE, build_system_prompt
from app.agent.state import AgentState
from app.agent.tools import ALL_TOOLS
from app.agent.tools.common import today_from, user_id_from
from app.core.config import get_settings
from app.core.llm import chat_model


def message_text(message: AnyMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    return "".join(parts)


def current_turn(messages: list[AnyMessage]) -> list[AnyMessage]:
    """Messages from the latest human message onwards."""
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], HumanMessage):
            return messages[i:]
    return list(messages)


def sanitize_history(messages: list[AnyMessage]) -> list[AnyMessage]:
    """Drop tool calls that never got a result (e.g. a turn that crashed) and orphaned tool results.

    Providers reject histories where an assistant tool call has no matching tool message.
    """
    answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
    kept: list[AnyMessage] = []
    valid_calls: set[str] = set()
    for m in messages:
        if isinstance(m, AIMessage) and m.tool_calls:
            if all(tc["id"] in answered for tc in m.tool_calls):
                kept.append(m)
                valid_calls.update(tc["id"] for tc in m.tool_calls)
        elif isinstance(m, ToolMessage):
            if m.tool_call_id in valid_calls:
                kept.append(m)
        else:
            kept.append(m)
    return kept


def recent_history(messages: list[AnyMessage], max_turns: int) -> list[AnyMessage]:
    """The last ``max_turns`` human turns, cut at a human message so tool pairs stay intact."""
    human_positions = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if len(human_positions) > max_turns:
        messages = messages[human_positions[-max_turns]:]
    return sanitize_history(messages)


def tool_rounds(messages: list[AnyMessage]) -> int:
    return sum(1 for m in current_turn(messages) if isinstance(m, AIMessage) and m.tool_calls)


def build_graph(checkpointer: Any, model_factory: Callable[[], BaseChatModel] = chat_model,
                input_classifier: Classifier | None = None):
    """``input_classifier`` adds the LLM check to the input guardrail (patterns always run)."""
    settings = get_settings()
    models: dict[str, Any] = {}

    def llm(with_tools: bool):
        # Created lazily so the API can start (and serve uploads/status) before a key is configured.
        if "base" not in models:
            base = model_factory()
            models["base"] = base
            models["tools"] = base.bind_tools(ALL_TOOLS)
        return models["tools"] if with_tools else models["base"]

    async def guard_input(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        messages = state["messages"]
        text = message_text(messages[-1]) if messages and isinstance(messages[-1], HumanMessage) else ""
        result = await check_input(text, input_classifier, config)
        update: dict[str, Any] = {"guardrail": result.to_dict(), "grounding": {}}
        if result.blocked:
            update["messages"] = [AIMessage(reply_for(result))]
        return update

    def after_guard(state: AgentState) -> str:
        return "finalize" if (state.get("guardrail") or {}).get("blocked") else "prepare"

    async def prepare(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        context = await build_turn_context(user_id_from(config), today_from(config))
        return {"context": context, "grounding": {}}

    async def agent(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        messages = state["messages"]
        system = build_system_prompt(state.get("context", ""), state.get("last_ad_ids"))
        history = recent_history(messages, settings.agent_history_turns)
        out_of_budget = tool_rounds(messages) >= settings.agent_max_tool_rounds
        if out_of_budget:
            system += "\n\n" + FORCE_ANSWER_NOTE
        response = await llm(with_tools=not out_of_budget).ainvoke([SystemMessage(system), *history], config)
        return {"messages": [response]}

    def track_results(state: AgentState) -> dict[str, Any]:
        latest: list[str] | None = None
        trailing: list[ToolMessage] = []
        for m in reversed(state["messages"]):
            if not isinstance(m, ToolMessage):
                break
            trailing.append(m)
        for m in reversed(trailing):  # chronological order; the last ad result set wins
            artifact = m.artifact if isinstance(m.artifact, dict) else {}
            if artifact.get("kind") == "ads" and artifact.get("ad_ids"):
                latest = list(artifact["ad_ids"])
        return {"last_ad_ids": latest} if latest is not None else {}

    def finalize(state: AgentState) -> dict[str, Any]:
        if (state.get("guardrail") or {}).get("blocked"):
            return {"grounding": {}}  # a fixed guardrail reply: nothing to check
        messages = state["messages"]
        last = messages[-1] if messages else None
        answer = message_text(last) if last else ""
        turn_tool_outputs = [message_text(m) for m in current_turn(messages) if isinstance(m, ToolMessage)]
        leak = check_output(answer, turn_tool_outputs)
        if leak.blocked and isinstance(last, AIMessage):
            # Same message id: the checkpointed answer is replaced, not appended to.
            return {"messages": [AIMessage(reply_for(leak), id=last.id)], "guardrail": leak.to_dict(),
                    "grounding": {}}
        tool_outputs = [message_text(m) for m in messages if isinstance(m, ToolMessage)]
        user_texts = [message_text(m) for m in messages if isinstance(m, HumanMessage)]
        return {"grounding": check_numbers(answer, tool_outputs, user_texts)}

    graph = StateGraph(AgentState)
    graph.add_node("guard_input", guard_input)
    graph.add_node("prepare", prepare)
    graph.add_node("agent", agent)
    graph.add_node("tools", ToolNode(ALL_TOOLS, handle_tool_errors=True))
    graph.add_node("track_results", track_results)
    graph.add_node("finalize", finalize)

    graph.add_edge(START, "guard_input")
    graph.add_conditional_edges("guard_input", after_guard, {"prepare": "prepare", "finalize": "finalize"})
    graph.add_edge("prepare", "agent")
    graph.add_conditional_edges("agent", tools_condition, {"tools": "tools", END: "finalize"})
    graph.add_edge("tools", "track_results")
    graph.add_edge("track_results", "agent")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer, name="creative_copilot")
