"""Test doubles: a scripted chat model and a deterministic embedder (no network, no API key)."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class ScriptedChatModel(BaseChatModel):
    """Returns the queued AIMessages in order and records the prompts it received."""

    responses: list[AIMessage]
    seen: list[list[Any]] = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedChatModel:
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.seen.append(list(messages))
        if not self.responses:
            raise RuntimeError("ScriptedChatModel ran out of responses")
        message = self.responses.pop(0)
        message = message.model_copy(update={
            "usage_metadata": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
            "response_metadata": {"model_name": "gemini-flash-test"},
        })
        return ChatResult(generations=[ChatGeneration(message=message)])


def tool_call(name: str, args: dict[str, Any], call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}])


class HashEmbedder:
    """Bag-of-words hashing embedder: texts sharing words get similar vectors."""

    model = "hash-embedding"
    dim = 768

    def _vec(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            h = int(hashlib.md5(word.encode()).hexdigest(), 16)
            vec[h % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed_documents(self, texts: list[str], tracker=None) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    async def embed_query(self, text: str, tracker=None) -> list[float]:
        return self._vec(text)
