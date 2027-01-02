"""Async-capable message bus with sync subscriber compatibility."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

_subscribers: dict[str, list[Callable[[Any], None]]] = {}
_async_subscribers: list[AsyncSubscription] = []
_lock = threading.Lock()
_seq = 0


class AsyncSubscription:
    """Queue-backed subscription created by ``subscribe_async``."""

    def __init__(
        self,
        *,
        loop: asyncio.AbstractEventLoop,
        queue: asyncio.Queue[dict[str, Any]],
        topics: set[str] | None,
    ) -> None:
        self.loop = loop
        self.queue = queue
        self.topics = topics

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        return self

    async def __anext__(self) -> dict[str, Any]:
        return await self.queue.get()

    def __len__(self) -> int:
        return self.queue.qsize()


def _iso_now() -> str:
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _deliver(queue: asyncio.Queue[dict[str, Any]], event: dict[str, Any]) -> None:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(event)
    except asyncio.QueueFull:
        pass


def publish(topic: str, payload: Any = None) -> None:
    """Publish an event to sync subscribers (payload) and async subscribers (envelope)."""
    global _seq
    with _lock:
        _seq += 1
        seq = _seq
        sync_subs = list(_subscribers.get(topic, []))
        async_subs = list(_async_subscribers)
    event = {"seq": seq, "ts": _iso_now(), "topic": topic, "payload": payload}
    for callback in sync_subs:
        callback(payload)
    for sub in async_subs:
        if sub.topics is not None and topic not in sub.topics:
            continue
        try:
            sub.loop.call_soon_threadsafe(_deliver, sub.queue, event)
        except RuntimeError:
            # Event loop already closed; drop silently.
            continue


def subscribe(topic: str, callback: Callable[[Any], None]) -> None:
    with _lock:
        _subscribers.setdefault(topic, []).append(callback)


@asynccontextmanager
async def subscribe_async(
    topics: Iterable[str] | None = None,
    *,
    maxsize: int = 256,
) -> Any:
    """Async context manager yielding an ``AsyncSubscription`` of event envelopes."""
    topic_set = set(topics) if topics is not None else None
    sub = AsyncSubscription(
        loop=asyncio.get_running_loop(),
        queue=asyncio.Queue(maxsize=maxsize),
        topics=topic_set,
    )
    with _lock:
        _async_subscribers.append(sub)
    try:
        yield sub
    finally:
        with _lock:
            if sub in _async_subscribers:
                _async_subscribers.remove(sub)


def clear_subscribers() -> None:
    with _lock:
        _subscribers.clear()
        _async_subscribers.clear()
