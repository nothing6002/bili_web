"""Thread-safe batch feed manager with background preloading, deduplication, and history stack."""

from __future__ import annotations

from collections import deque
from datetime import datetime
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Set

from bili_client import BiliApiError, BiliClient

MAX_HISTORY = 12
MAX_SEEN_BVIDS = 600


class FeedManager:
    """Manages current batch, preloaded next batch, batch history, and dedup cache."""

    def __init__(
        self,
        client: BiliClient,
        pages_per_batch: int = 3,
        ps: int = 30,
        on_initial_ready: Optional[Callable[[], None]] = None,
    ):
        self.client = client
        self._on_initial_ready = on_initial_ready
        self._cond = threading.Condition()

        self._pages_per_batch = max(1, min(6, int(pages_per_batch)))
        self._ps = max(8, min(30, int(ps)))

        self._history: List[Dict[str, Any]] = []
        self._cursor: int = -1
        self._next_batch: Optional[Dict[str, Any]] = None

        self._seen_order: Deque[str] = deque()
        self._seen_set: Set[str] = set()

        self._batch_seq: int = 0
        self._generation: int = 0

        self._is_initializing: bool = False
        self._is_preloading: bool = False
        self._last_error: Optional[str] = None

    def _record_seen_locked(self, videos: List[Dict[str, Any]]) -> None:
        for v in videos:
            bvid = v.get("bvid")
            if not bvid or bvid in self._seen_set:
                continue
            self._seen_set.add(bvid)
            self._seen_order.append(bvid)
            while len(self._seen_order) > MAX_SEEN_BVIDS:
                oldest = self._seen_order.popleft()
                self._seen_set.discard(oldest)

    def _build_batch_locked(self, raw_result: Dict[str, Any]) -> Dict[str, Any]:
        self._batch_seq += 1
        videos = raw_result["videos"]
        self._record_seen_locked(videos)
        return {
            "id": self._batch_seq,
            "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "timestamp": int(time.time()),
            "videos": videos,
            "count": len(videos),
            "filtered_ads": raw_result.get("filtered_ads", 0),
            "duplicates_skipped": raw_result.get("duplicates_skipped", 0),
            "partial_error": raw_result.get("partial_error"),
        }

    def start_initial_preload(self) -> None:
        """Fast initial preload on startup (or after re-login), then warm up next batch."""
        with self._cond:
            if self._is_initializing:
                return
            self._is_initializing = True
            self._last_error = None
            gen = self._generation
            pages = self._pages_per_batch
            ps = self._ps
            seen_snapshot = set(self._seen_set)

        def worker() -> None:
            print("[Init] 正在执行首次极速预加载...")
            try:
                result = self.client.fetch_batch(
                    pages=pages,
                    ps=ps,
                    fast_mode=True,
                    seen_bvids=seen_snapshot,
                )
                with self._cond:
                    if gen != self._generation:
                        return
                    batch = self._build_batch_locked(result)
                    self._history.append(batch)
                    if len(self._history) > MAX_HISTORY:
                        self._history.pop(0)
                    self._cursor = len(self._history) - 1
                    self._last_error = batch.get("partial_error")
                    print(
                        f"[Init] 首次预热完成：加载 {batch['count']} 个视频 "
                        f"(过滤广告 {batch['filtered_ads']}，去重 {batch['duplicates_skipped']})"
                    )
            except BiliApiError as exc:
                with self._cond:
                    if gen == self._generation:
                        self._last_error = str(exc)
                print(f"[Init] 首次抓取失败: {exc}")
            except Exception as exc:
                with self._cond:
                    if gen == self._generation:
                        self._last_error = f"未知异常: {exc}"
                print(f"[Init] 首次抓取异常: {exc}")
            finally:
                should_preload = False
                ready_now = False
                with self._cond:
                    if gen == self._generation:
                        self._is_initializing = False
                        ready_now = self._cursor >= 0
                        should_preload = ready_now and self._next_batch is None
                    self._cond.notify_all()
                if ready_now and self._on_initial_ready:
                    try:
                        self._on_initial_ready()
                    except Exception:
                        pass
                if should_preload:
                    self.trigger_preload()

        threading.Thread(target=worker, name="bili-init-preload", daemon=True).start()

    def trigger_preload(self, fast_mode: bool = False) -> bool:
        """Start background preload for `_next_batch` if not already loaded or in flight."""
        with self._cond:
            if self._is_preloading or self._next_batch is not None:
                return False
            self._is_preloading = True
            self._last_error = None
            gen = self._generation
            pages = self._pages_per_batch
            ps = self._ps
            seen_snapshot = set(self._seen_set)

        def worker() -> None:
            mode_label = "快速" if fast_mode else "常规安全速率"
            print(f"[Preload] 后台开始备货 ({mode_label})...")
            try:
                result = self.client.fetch_batch(
                    pages=pages,
                    ps=ps,
                    fast_mode=fast_mode,
                    seen_bvids=seen_snapshot,
                )
                with self._cond:
                    if gen != self._generation:
                        return
                    batch = self._build_batch_locked(result)
                    self._next_batch = batch
                    self._last_error = batch.get("partial_error")
                    print(
                        f"[Preload] 后台备货完成：{batch['count']} 个视频待命 "
                        f"(过滤广告 {batch['filtered_ads']}，去重 {batch['duplicates_skipped']})"
                    )
            except BiliApiError as exc:
                with self._cond:
                    if gen == self._generation:
                        self._last_error = str(exc)
                print(f"[Preload] 后台备货失败: {exc}")
            except Exception as exc:
                with self._cond:
                    if gen == self._generation:
                        self._last_error = f"后台抓取异常: {exc}"
                print(f"[Preload] 后台备货异常: {exc}")
            finally:
                with self._cond:
                    if gen == self._generation:
                        self._is_preloading = False
                    self._cond.notify_all()

        threading.Thread(target=worker, name="bili-bg-preload", daemon=True).start()
        return True

    def _get_status_locked(self) -> Dict[str, Any]:
        current = self._history[self._cursor] if 0 <= self._cursor < len(self._history) else None
        has_history_forward = 0 <= self._cursor < len(self._history) - 1
        return {
            "initializing": self._is_initializing,
            "is_preloading": self._is_preloading,
            "has_current": current is not None,
            "has_next": has_history_forward or (self._next_batch is not None),
            "next_ready_in_buffer": self._next_batch is not None,
            "next_count": (
                self._history[self._cursor + 1]["count"]
                if has_history_forward
                else (self._next_batch["count"] if self._next_batch else 0)
            ),
            "has_prev": self._cursor > 0,
            "history_position": self._cursor + 1 if self._cursor >= 0 else 0,
            "history_total": len(self._history),
            "batch_id": current["id"] if current else 0,
            "total_seen": len(self._seen_set),
            "pages_per_batch": self._pages_per_batch,
            "last_error": self._last_error,
            "auth": self.client.get_cached_auth_info(),
        }

    def get_status(self) -> Dict[str, Any]:
        with self._cond:
            return self._get_status_locked()

    def get_current(self, wait_timeout: float = 0.0) -> Dict[str, Any]:
        deadline = time.monotonic() + max(0.0, float(wait_timeout))
        with self._cond:
            while wait_timeout > 0 and self._cursor < 0 and self._is_initializing:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)
            current = self._history[self._cursor] if 0 <= self._cursor < len(self._history) else None
            initializing = self._is_initializing
            status = self._get_status_locked()
        return {
            "initializing": initializing,
            "batch": current,
            "status": status,
        }

    def peek_next(self) -> Dict[str, Any]:
        """Return the preloaded next batch without advancing the server cursor."""
        with self._cond:
            if 0 <= self._cursor < len(self._history) - 1:
                nxt = self._history[self._cursor + 1]
                return {"ok": True, "ready": True, "batch": nxt}
            if self._next_batch is not None:
                return {"ok": True, "ready": True, "batch": self._next_batch}
        return {"ok": True, "ready": False, "batch": None}

    def next_batch(self, wait_timeout: float = 20.0) -> Dict[str, Any]:
        """Advance to the next batch (instant if in history or preloaded buffer)."""
        need_bg_preload = False
        chosen: Optional[Dict[str, Any]] = None
        err: Optional[str] = None

        with self._cond:
            # 1) Stepping forward inside already fetched history
            if 0 <= self._cursor < len(self._history) - 1:
                self._cursor += 1
                chosen = self._history[self._cursor]
                need_bg_preload = self._next_batch is None and not self._is_preloading
            else:
                # 2) Need the preloaded buffer (start fast preload if idle & empty)
                if self._next_batch is None and not self._is_preloading:
                    # Trigger fast preload outside/via helper after releasing lock?
                    # Start directly while holding condition is safe since trigger_preload uses reentrant logic,
                    # but cleaner to spawn here with lock held:
                    pass

        if chosen is not None:
            if need_bg_preload:
                self.trigger_preload(fast_mode=False)
            return {"ok": True, "batch": chosen, "status": self.get_status()}

        # Ensure a preload is running if buffer is empty
        with self._cond:
            should_trigger = self._next_batch is None and not self._is_preloading
        if should_trigger:
            self.trigger_preload(fast_mode=True)

        deadline = time.monotonic() + wait_timeout
        with self._cond:
            while self._next_batch is None and self._is_preloading:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)

            if self._next_batch is not None:
                chosen = self._next_batch
                self._next_batch = None
                self._history.append(chosen)
                if len(self._history) > MAX_HISTORY:
                    self._history.pop(0)
                self._cursor = len(self._history) - 1
                need_bg_preload = True
            else:
                err = self._last_error or "获取下一批视频超时，请稍后重试"

        if chosen is not None:
            if need_bg_preload:
                self.trigger_preload(fast_mode=False)
            return {"ok": True, "batch": chosen, "status": self.get_status()}

        return {
            "ok": False,
            "error": err,
            "batch": None,
            "status": self.get_status(),
        }

    def prev_batch(self) -> Dict[str, Any]:
        with self._cond:
            if self._cursor > 0:
                self._cursor -= 1
                chosen = self._history[self._cursor]
                return {"ok": True, "batch": chosen, "status": self.get_status()}
        return {
            "ok": False,
            "error": "已经是历史记录中的第一批视频了",
            "batch": None,
            "status": self.get_status(),
        }

    def retry_if_needed(self) -> Dict[str, Any]:
        """Retry initial load or background preload."""
        with self._cond:
            no_current = self._cursor < 0
            is_init = self._is_initializing
        if no_current and not is_init:
            self.start_initial_preload()
        else:
            self.trigger_preload(fast_mode=False)
        return {"ok": True, "status": self.get_status()}

    def on_auth_changed(self) -> None:
        """Invalidate stale batches after login/cookie change and immediately reload personalized feed."""
        with self._cond:
            self._generation += 1
            self._history.clear()
            self._cursor = -1
            self._next_batch = None
            self._seen_order.clear()
            self._seen_set.clear()
            self._is_initializing = False
            self._is_preloading = False
            self._last_error = None
            self._cond.notify_all()
        self.start_initial_preload()

    def update_settings(
        self,
        pages_per_batch: Optional[int] = None,
        reset_seen: bool = False,
    ) -> Dict[str, Any]:
        with self._cond:
            if pages_per_batch is not None:
                self._pages_per_batch = max(1, min(6, int(pages_per_batch)))
            if reset_seen:
                self._seen_order.clear()
                self._seen_set.clear()
        return {"ok": True, "status": self.get_status()}
