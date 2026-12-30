"""Long-term memory in the LangGraph store, scoped per user.

Agent Server and `langgraph dev` provide the store; tests and scripts pass an InMemoryStore.
"""

from uuid import uuid4

from langgraph.store.base import BaseStore


def user_namespace(user_id: str) -> tuple[str, ...]:
    return ("users", user_id, "memories")


async def recall(store: BaseStore | None, user_id: str, *, limit: int = 10) -> list[str]:
    """Up to `limit` stored memories for the user; empty when the graph runs without a store."""
    if store is None:
        return []
    items = await store.asearch(user_namespace(user_id), limit=limit)
    return [str(item.value["text"]) for item in items]


async def remember(store: BaseStore, user_id: str, text: str) -> str:
    """Store one memory for the user and return its key."""
    key = uuid4().hex
    await store.aput(user_namespace(user_id), key, {"text": text})
    return key
