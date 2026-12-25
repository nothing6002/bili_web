"""Thread-safe Server-Sent Events (SSE) hub linking mobile /remote controllers and desktop viewers."""

from __future__ import annotations

import json
import queue
import threading
import time
from typing import Any, Dict, Generator, Set


class RemoteHub:
    """Broadcasts remote commands to desktop viewers and mirrors desktop focus state back to phones."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._desktop_queues: Set["queue.Queue[Dict[str, Any]]"] = set()
        self._remote_queues: Set["queue.Queue[Dict[str, Any]]"] = set()
        self._desktop_state: Dict[str, Any] = {
            "channel": "rcmd",
            "batch_meta": "",
            "focused_index": -1,
            "total_videos": 0,
            "focused_video": None,
            "preview_open": False,
            "summary_open": False,
            "updated_at": 0,
        }

    def counts(self) -> Dict[str, int]:
        with self._lock:
            return {
                "desktop_count": len(self._desktop_queues),
                "remote_count": len(self._remote_queues),
            }

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            st = dict(self._desktop_state)
            st["desktop_count"] = len(self._desktop_queues)
            st["remote_count"] = len(self._remote_queues)
            return st

    def _enqueue_many(self, queues: Set["queue.Queue[Dict[str, Any]]"], event: Dict[str, Any]) -> int:
        delivered = 0
        for q in list(queues):
            try:
                q.put_nowait(event)
                delivered += 1
            except queue.Full:
                # Drop oldest item if a client is lagging so it stays fresh
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                    delivered += 1
                except queue.Empty:
                    pass
        return delivered

    def send_command(self, action: str, value: Any = None) -> Dict[str, Any]:
        event = {
            "type": "command",
            "action": str(action or "").strip(),
            "value": value,
            "ts": int(time.time() * 1000),
        }
        with self._lock:
            delivered = self._enqueue_many(self._desktop_queues, event)
            desktop_count = len(self._desktop_queues)
        return {"ok": True, "delivered": delivered, "desktop_count": desktop_count}

    def notify_feed_ready(self) -> int:
        event = {"type": "feed_ready", "ts": int(time.time() * 1000)}
        with self._lock:
            return self._enqueue_many(self._desktop_queues, event)

    def update_desktop_state(self, state_patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if isinstance(state_patch, dict):
                for key in (
                    "channel",
                    "batch_meta",
                    "focused_index",
                    "total_videos",
                    "focused_video",
                    "preview_open",
                    "summary_open",
                ):
                    if key in state_patch:
                        self._desktop_state[key] = state_patch[key]
                self._desktop_state["updated_at"] = int(time.time())
            snapshot = dict(self._desktop_state)
            snapshot["desktop_count"] = len(self._desktop_queues)
            snapshot["remote_count"] = len(self._remote_queues)
            self._enqueue_many(self._remote_queues, {"type": "state", "state": snapshot})
        return snapshot

    def _broadcast_presence_locked(self) -> None:
        snapshot = dict(self._desktop_state)
        snapshot["desktop_count"] = len(self._desktop_queues)
        snapshot["remote_count"] = len(self._remote_queues)
        self._enqueue_many(self._remote_queues, {"type": "state", "state": snapshot})
        self._enqueue_many(
            self._desktop_queues,
            {
                "type": "presence",
                "desktop_count": snapshot["desktop_count"],
                "remote_count": snapshot["remote_count"],
            },
        )

    def stream(self, role: str = "desktop", ping_interval: float = 20.0) -> Generator[str, None, None]:
        """Yield SSE-formatted lines for either 'desktop' or 'remote' subscribers."""
        q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=64)
        is_remote = role == "remote"

        with self._lock:
            target_set = self._remote_queues if is_remote else self._desktop_queues
            target_set.add(q)
            self._broadcast_presence_locked()
            init_payload = (
                {"type": "state", "state": self._desktop_state | {
                    "desktop_count": len(self._desktop_queues),
                    "remote_count": len(self._remote_queues),
                }}
                if is_remote
                else {
                    "type": "presence",
                    "desktop_count": len(self._desktop_queues),
                    "remote_count": len(self._remote_queues),
                }
            )

        try:
            yield f"data: {json.dumps(init_payload, ensure_ascii=False)}\n\n"
            while True:
                try:
                    evt = q.get(timeout=ping_interval)
                    yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                except queue.Empty:
                    yield ": ping\n\n"
        finally:
            with self._lock:
                target_set.discard(q)
                self._broadcast_presence_locked()
