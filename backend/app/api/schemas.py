"""Request bodies for the HTTP API."""

from __future__ import annotations

from pydantic import BaseModel, Field


class MessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


class ConversationIn(BaseModel):
    title: str | None = Field(default=None, max_length=200)
