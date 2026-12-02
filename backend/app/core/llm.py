"""Factories for the LLM and embedding clients.

Everything that talks to a model provider is created here, so swapping the
provider is a change to this file only.
"""

from __future__ import annotations

from functools import lru_cache

from google import genai
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI

from app.core.config import get_settings
from app.core.errors import ConfigError


def _require_key() -> str:
    key = get_settings().google_api_key
    if not key:
        raise ConfigError("GEMINI_API_KEY is not set. Add it to your .env file and restart.")
    return key


def chat_model(model: str | None = None, temperature: float | None = None) -> BaseChatModel:
    settings = get_settings()
    return ChatGoogleGenerativeAI(
        model=model or settings.chat_model,
        google_api_key=_require_key(),
        temperature=settings.llm_temperature if temperature is None else temperature,
        max_retries=settings.llm_max_retries,
        timeout=settings.llm_timeout_s,
    )


@lru_cache
def genai_client() -> genai.Client:
    """Raw google-genai client, used for embeddings and video (File API)."""
    return genai.Client(api_key=_require_key())
