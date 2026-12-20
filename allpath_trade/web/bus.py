"""In-process event bus feeding `/api/v1/stream` (V2 Track A).

Publishers run on worker threads (a chat turn in the threadpool, the
Telegram poller's turn); subscribers are SSE connections. Each subscriber
owns a bounded `queue.Queue`; a slow or stalled client loses its OLDEST
events rather than blocking a publisher or growing without bound -- the same
drop-oldest posture as the Telegram mirror queue (web/app.py). A client that
missed chat deltas still converges, because `chat.done` carries the full
reply and the page refetches history on it.
"""

from __future__ import annotations

import contextlib
import queue
import threading
from itertools import count

_SUB_MAXSIZE = 1000


class Subscription:
    def __init__(self, account: str | None) -> None:
        self.account = account
        self.queue: queue.Queue = queue.Queue(maxsize=_SUB_MAXSIZE)

    def drain(self, limit: int = 200) -> list[dict]:
        out = []
        while len(out) < limit:
            try:
                out.append(self.queue.get_nowait())
            except queue.Empty:
                break
        return out


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: set[Subscription] = set()
        self._seq = count(1)

    def subscribe(self, account: str | None = None) -> Subscription:
        sub = Subscription(account)
        with self._lock:
            self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            self._subs.discard(sub)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def publish(self, event: dict) -> None:
        event = {**event, "seq": next(self._seq)}
        with self._lock:
            targets = [s for s in self._subs
                       if s.account is None or event.get("account") in (None, s.account)]
        for sub in targets:
            try:
                sub.queue.put_nowait(event)
            except queue.Full:
                with contextlib.suppress(queue.Empty):
                    sub.queue.get_nowait()
                with contextlib.suppress(queue.Full):
                    sub.queue.put_nowait(event)
