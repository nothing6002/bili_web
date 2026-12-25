"""Anti-echo-chamber high-signal technical discovery engine (AI / Reverse Engineering / CS).

Curates fresh, high-favorite, deep technical videos from Bilibili WBI search while
filtering out marketing clickbait, course spam, and ultra-short clips.
"""

from __future__ import annotations

from collections import deque
import math
import random
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

# Curated technical topic pools for breaking out of the homepage echo chamber
TOPIC_POOLS: Dict[str, Dict[str, Any]] = {
    "ai": {
        "label": "AI · 大模型",
        "short_label": "AI",
        "queries": [
            ("LLM 大模型 原理 架构", "AI · 大模型"),
            ("Transformer 注意力 源码 实现", "AI · Transformer"),
            ("AI Agent 智能体 工程 架构", "AI · Agent"),
            ("CUDA 算子 推理优化 GPU", "AI · 底层算力"),
            ("vLLM 量化 微调 LoRA 实战", "AI · 推理部署"),
            ("深度学习 论文精读 复现", "AI · 论文精读"),
            ("强化学习 RLHF GRPO 原理", "AI · 强化学习"),
            ("扩散模型 Diffusion 多模态 原理", "AI · 多模态"),
            ("RAG MCP 大模型 工程实战", "AI · 工程应用"),
            ("PyTorch 源码 autograd 底层", "AI · 框架原理"),
        ],
    },
    "reverse": {
        "label": "逆向 · 安全",
        "short_label": "逆向",
        "queries": [
            ("逆向工程 实战 分析", "逆向 · 实战"),
            ("IDA Pro 反编译 逆向 分析", "逆向 · IDA"),
            ("Frida Hook 安卓逆向 SO", "逆向 · Frida"),
            ("二进制安全 PWN 栈溢出 堆利用", "逆向 · 二进制安全"),
            ("汇编 x64dbg 调试 脱壳", "逆向 · 调试脱壳"),
            ("JS 逆向 AST 反混淆 补环境", "逆向 · Web/JS"),
            ("协议分析 抓包 加密算法 逆向", "逆向 · 协议加密"),
            ("恶意代码 病毒分析 样本", "逆向 · 恶意样本"),
            ("游戏逆向 CE 内存 基址", "逆向 · 内存分析"),
            ("Windows 内核 驱动 注入 Hook", "逆向 · 内核底层"),
        ],
    },
    "cs": {
        "label": "计算机 · 系统",
        "short_label": "计算机",
        "queries": [
            ("操作系统 内核 源码 原理", "计算机 · 操作系统"),
            ("计算机网络 TCP 协议 底层", "计算机 · 网络底层"),
            ("编译器 解释器 LLVM 实现", "计算机 · 编译原理"),
            ("分布式系统 Raft 共识 算法", "计算机 · 分布式"),
            ("数据库内核 存储引擎 B+树 LSM", "计算机 · 数据库"),
            ("Rust C++ 内存模型 并发 底层", "计算机 · 系统编程"),
            ("Linux 内核 eBPF 性能调优", "计算机 · Linux"),
            ("计算机体系结构 CPU 缓存 流水线", "计算机 · 体系结构"),
            ("图形学 渲染管线 Shader OpenGL", "计算机 · 图形学"),
            ("数据结构 算法 原理 可视化", "计算机 · 算法"),
        ],
    },
}

# Spam / clickbait patterns to suppress in technical discovery
SPAM_KEYWORDS = (
    "零基础月入",
    "月入过万",
    "副业变现",
    "副业赚钱",
    "小白日入",
    "日入过千",
    "私信领",
    "免费领资料",
    "免费领取",
    "一键生成爆款",
    "躺赚",
    "三天速成",
    "零基础转行高薪",
    "加微信",
    "卖课",
    "引流变现",
    "AI副业",
    "AI搞钱",
    "普通人用AI赚钱",
)

# High-signal bonus terms that strongly correlate with deep technical explanations
SIGNAL_KEYWORDS = (
    "原理",
    "源码",
    "底层",
    "实战",
    "架构",
    "实现",
    "详解",
    "精读",
    "手写",
    "从零",
    "内核",
    "汇编",
    "调试",
    "反编译",
    "paper",
    "论文",
    "源码解析",
    "深度",
    "硬核",
)

MAX_DISCOVERY_SEEN = 800


def is_low_quality_spam(video: Dict[str, Any], min_duration: int = 180) -> bool:
    """Return True if a search candidate looks like clickbait, spam, or too shallow."""
    title = (video.get("title") or "").lower()
    desc = (video.get("description") or "").lower()
    combined = f"{title} {desc}"

    for bad in SPAM_KEYWORDS:
        if bad.lower() in combined:
            return True

    duration = int(video.get("duration") or 0)
    if min_duration > 0 and 0 < duration < min_duration:
        return True

    return False


def compute_quality_score(video: Dict[str, Any]) -> float:
    """Score technical depth & signal using favorite ratio, engagement, duration sweet-spot, and freshness."""
    stat = video.get("stat") or {}
    views = max(1, int(stat.get("view") or 0))
    favs = max(0, int(stat.get("favorite") or 0))
    likes = max(0, int(stat.get("like") or 0))
    duration = int(video.get("duration") or 0)
    pubdate = int(video.get("pubdate") or 0)
    title = (video.get("title") or "").lower()

    # Bayesian-smoothed favorite ratio avoids tiny low-view videos outranking proven high-signal deep dives
    fav_ratio = min(0.30, favs / (views + 2500))
    like_ratio = min(0.25, likes / (views + 2500))

    score = 0.0
    score += math.log10(favs + 10) * 3.0
    score += math.log10(views + 10) * 1.1
    score += fav_ratio * 28.0
    score += like_ratio * 8.0

    # Deep technical duration sweet spot: 8 min ~ 90 min
    if 480 <= duration <= 5400:
        score += 2.2
    elif 240 <= duration < 480:
        score += 1.0
    elif duration > 5400:
        score += 1.5

    # Signal keyword bonus
    hits = sum(1 for kw in SIGNAL_KEYWORDS if kw in title)
    score += min(3, hits) * 0.9

    # Freshness bonus (within last 180 days)
    if pubdate > 0:
        age_days = max(0.0, (time.time() - pubdate) / 86400.0)
        if age_days <= 30:
            score += 2.0
        elif age_days <= 90:
            score += 1.3
        elif age_days <= 180:
            score += 0.6

    return round(score, 2)


class DiscoveryEngine:
    """Stateful curator that rotates across AI / Reverse / CS topics and deduplicates results."""

    def __init__(self, client: Any):
        self.client = client
        self._lock = threading.Lock()
        self._seen_order: Deque[str] = deque()
        self._seen_set: Set[str] = set()
        self._query_cursor: Dict[str, int] = {"ai": 0, "reverse": 0, "cs": 0}
        self._page_cycle: Dict[str, int] = {"ai": 1, "reverse": 1, "cs": 1}

    def reset_seen(self) -> None:
        with self._lock:
            self._seen_order.clear()
            self._seen_set.clear()
            for k in self._page_cycle:
                self._page_cycle[k] = 1

    def _record_seen(self, bvids: List[str]) -> None:
        with self._lock:
            for bvid in bvids:
                if not bvid or bvid in self._seen_set:
                    continue
                self._seen_set.add(bvid)
                self._seen_order.append(bvid)
                while len(self._seen_order) > MAX_DISCOVERY_SEEN:
                    oldest = self._seen_order.popleft()
                    self._seen_set.discard(oldest)

    def _pick_queries(self, track: str, count: int = 3) -> List[Tuple[str, str, int]]:
        """Pick (keyword, tag_label, page) tuples while rotating cleanly across topics."""
        picked: List[Tuple[str, str, int]] = []
        with self._lock:
            if track == "all":
                tracks = ["ai", "reverse", "cs"]
            elif track in TOPIC_POOLS:
                tracks = [track] * count
            else:
                tracks = ["ai", "reverse", "cs"]

            for t in tracks[:count]:
                pool = TOPIC_POOLS[t]["queries"]
                idx = self._query_cursor[t] % len(pool)
                self._query_cursor[t] += 1
                # After cycling through all queries in a track, advance search page 1 -> 2 -> 3
                page = 1 + ((self._query_cursor[t] - 1) // len(pool)) % 4
                kw, label = pool[idx]
                picked.append((kw, label, page))
        return picked

    def fetch_curated_batch(
        self,
        track: str = "all",
        days: int = 365,
        sort_mode: str = "smart",
        custom_keyword: str = "",
        min_duration: int = 180,
        page: int = 1,
    ) -> Dict[str, Any]:
        """Fetch a curated, deduplicated batch of high-quality AI / Reverse / CS videos."""
        now = int(time.time())
        pubtime_begin = (now - int(days) * 86400) if days and int(days) > 0 else 0
        pubtime_end = now if pubtime_begin else 0

        # Map sort_mode to Bilibili search order parameter
        if sort_mode == "pubdate":
            api_order = "pubdate"
        elif sort_mode == "stow":
            api_order = "stow"
        else:
            # Smart mode alternates stow (most favorited) & totalrank for depth + freshness
            api_order = "stow"

        clean_custom = (custom_keyword or "").strip()
        if clean_custom:
            query_plan = [(clean_custom, f"探索 · {clean_custom[:12]}", max(1, int(page)))]
            effective_min_dur = 0 if len(clean_custom) > 0 and min_duration == 0 else min_duration
        else:
            query_plan = self._pick_queries(track, count=3)
            effective_min_dur = min_duration

        with self._lock:
            seen_snapshot = set(self._seen_set) if not clean_custom else set()

        candidates: List[Dict[str, Any]] = []
        batch_seen: Set[str] = set()
        spam_filtered = 0
        dupes_skipped = 0
        errors: List[str] = []
        used_topics: List[str] = []

        for idx, (keyword, topic_label, q_page) in enumerate(query_plan):
            if idx > 0:
                time.sleep(random.uniform(0.35, 0.7))
            used_topics.append(topic_label)
            try:
                items = self.client.search_videos_wbi(
                    keyword=keyword,
                    order=api_order,
                    page=q_page,
                    page_size=24 if clean_custom else 20,
                    pubtime_begin_s=pubtime_begin,
                    pubtime_end_s=pubtime_end,
                )
            except Exception as exc:
                errors.append(str(exc))
                continue

            for v in items:
                bvid = v.get("bvid")
                if not bvid:
                    continue
                if bvid in batch_seen or bvid in seen_snapshot:
                    dupes_skipped += 1
                    continue
                if is_low_quality_spam(v, min_duration=effective_min_dur):
                    spam_filtered += 1
                    continue

                v["topic_label"] = topic_label
                v["quality_score"] = compute_quality_score(v)
                if not v.get("rcmd_reason"):
                    v["rcmd_reason"] = topic_label
                batch_seen.add(bvid)
                candidates.append(v)

        if not candidates and errors:
            raise RuntimeError(errors[0])

        # Rank & ensure author diversity (max 2 videos per UP in curated feed)
        if sort_mode == "pubdate":
            candidates.sort(key=lambda x: int(x.get("pubdate") or 0), reverse=True)
        elif sort_mode == "stow":
            candidates.sort(key=lambda x: int((x.get("stat") or {}).get("favorite") or 0), reverse=True)
        else:
            candidates.sort(key=lambda x: float(x.get("quality_score") or 0.0), reverse=True)

        diversified: List[Dict[str, Any]] = []
        up_counts: Dict[Any, int] = {}
        max_per_up = 3 if clean_custom else 2
        for v in candidates:
            up_key = (v.get("owner") or {}).get("mid") or (v.get("owner") or {}).get("name") or ""
            if up_key and up_counts.get(up_key, 0) >= max_per_up:
                continue
            if up_key:
                up_counts[up_key] = up_counts.get(up_key, 0) + 1
            diversified.append(v)

        # In mixed "all" mode, round-robin interleave topics so AI / Reverse / CS appear balanced on screen 1
        if track == "all" and not clean_custom and len(used_topics) > 1:
            buckets: Dict[str, List[Dict[str, Any]]] = {t: [] for t in used_topics}
            leftover: List[Dict[str, Any]] = []
            for v in diversified:
                lbl = v.get("topic_label", "")
                if lbl in buckets:
                    buckets[lbl].append(v)
                else:
                    leftover.append(v)
            interleaved: List[Dict[str, Any]] = []
            while any(buckets.values()):
                for t in used_topics:
                    if buckets[t]:
                        interleaved.append(buckets[t].pop(0))
            interleaved.extend(leftover)
            diversified = interleaved

        if not clean_custom:
            self._record_seen([v["bvid"] for v in diversified])

        return {
            "videos": diversified,
            "count": len(diversified),
            "track": track,
            "topics": used_topics,
            "days": days,
            "sort_mode": sort_mode,
            "custom_keyword": clean_custom,
            "spam_filtered": spam_filtered,
            "duplicates_skipped": dupes_skipped,
            "partial_error": errors[0] if errors else None,
        }
