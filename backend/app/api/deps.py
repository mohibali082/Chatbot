"""FastAPI dependencies."""

from __future__ import annotations

from typing import Annotated

from fastapi import Header, HTTPException, Request

from app.data import conversations_repo


async def current_user(x_user_id: Annotated[str | None, Header()] = None) -> str:
    """Demo identity: the X-User-Id header picks one of the seeded users.

    Every query is scoped to this user. A real deployment would put an auth
    provider here and derive the user from a verified token instead.
    """
    user_id = (x_user_id or "demo").strip()
    if not await conversations_repo.user_exists(user_id):
        raise HTTPException(status_code=401, detail=f"Unknown user '{user_id}'.")
    return user_id


def get_graph(request: Request):
    return request.app.state.graph
