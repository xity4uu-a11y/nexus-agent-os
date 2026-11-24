"""Thread-safe in-memory pub/sub event bus powering real-time SSE run streams."""

from __future__ import annotations

import asyncio
import threading
import time
from collections import defaultdict, deque
from typing import Any


class EventBus:
    """Broadcasts structured workflow execution events to active SSE subscribers."""

    def __init__(self, history_limit: int = 200) -> None:
        self._lock = threading.Lock()
        self._history: dict[str, deque[dict[str, Any]]] = defaultdict(lambda: deque(maxlen=history_limit))
        self._subscribers: dict[str, list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]]] = defaultdict(list)

    def publish(self, run_id: str, event_type: str, data: dict[str, Any]) -> dict[str, Any]:
        """Record and push an execution event to all listeners subscribed to run_id."""
        event = {
            "event": event_type,
            "run_id": run_id,
            "timestamp_ms": round(time.time() * 1000.0, 2),
            "data": data,
        }
        with self._lock:
            self._history[run_id].append(event)
            subs = list(self._subscribers.get(run_id, []))

        for loop, q in subs:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(q.put_nowait, event)
            except RuntimeError:
                pass
        return event

    def get_history(self, run_id: str) -> list[dict[str, Any]]:
        """Return buffered historical events for late-joining SSE clients."""
        with self._lock:
            return list(self._history.get(run_id, ()))

    def subscribe(self, run_id: str) -> tuple[asyncio.Queue[dict[str, Any]], list[dict[str, Any]]]:
        """Subscribe the active asyncio loop to events for run_id and return (queue, history)."""
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        with self._lock:
            history = list(self._history.get(run_id, ()))
            self._subscribers[run_id].append((loop, q))
        return q, history

    def unsubscribe(self, run_id: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove an SSE subscriber cleanly on disconnect."""
        with self._lock:
            subs = self._subscribers.get(run_id)
            if not subs:
                return
            self._subscribers[run_id] = [(lp, queue_obj) for lp, queue_obj in subs if queue_obj is not q]
            if not self._subscribers[run_id]:
                self._subscribers.pop(run_id, None)


EVENT_BUS = EventBus()
