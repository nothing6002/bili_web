"""Thread-safe local JSON store for cross-browser user data (watched, watch-later, blocklist, prefs)."""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, List

from app_paths import USER_DATA_PATH

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_USER_DATA_PATH = USER_DATA_PATH

MAX_WATCHED = 2000
MAX_WATCH_LATER = 300


def _default_data() -> Dict[str, Any]:
    return {
        "version": 1,
        "updated_at": 0,
        "watched": [],
        "watchLater": [],
        "blockKeywords": [],
        "blockUps": [],
        "minDurationExemptTags": [],
        "prefs": {
            "theme": "dark",
            "density": "medium",
            "clickMode": "external",
            "storyboardEnabled": True,
            "minDurationMinutes": 2,
            "minDurationActive": False,
        },
    }


def _dedup_list_keep_order(items: List[str], max_len: int) -> List[str]:
    seen = set()
    out: List[str] = []
    for x in items:
        s = str(x or "").strip()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    if len(out) > max_len:
        out = out[-max_len:]
    return out


class UserDataStore:
    """Persists user history, blocklists, watch-later queue, and UI preferences to user_data.json."""

    def __init__(self, path: str = DEFAULT_USER_DATA_PATH):
        self.path = path
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = _default_data()
        self._load()

    def _load(self) -> None:
        with self._lock:
            base = _default_data()
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    base.update({k: loaded[k] for k in ("updated_at", "watched", "watchLater", "blockKeywords", "blockUps", "minDurationExemptTags") if k in loaded})
                    if isinstance(loaded.get("prefs"), dict):
                        base["prefs"].update(loaded["prefs"])
            except (OSError, ValueError):
                pass
            self._data = base

    def _save_locked(self) -> None:
        self._data["updated_at"] = int(time.time())
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def get_all(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data))

    def update(self, patch: Dict[str, Any], merge: bool = False) -> Dict[str, Any]:
        """Replace or merge user data fields and persist atomically."""
        if not isinstance(patch, dict):
            return self.get_all()

        with self._lock:
            if "watched" in patch and isinstance(patch["watched"], list):
                incoming = [str(x).strip() for x in patch["watched"] if x]
                combined = (self._data["watched"] + incoming) if merge else incoming
                self._data["watched"] = _dedup_list_keep_order(combined, MAX_WATCHED)

            if "watchLater" in patch and isinstance(patch["watchLater"], list):
                cleaned: List[Dict[str, Any]] = []
                seen_bv = set()
                source_list = (patch["watchLater"] + self._data["watchLater"]) if merge else patch["watchLater"]
                for item in source_list:
                    if not isinstance(item, dict):
                        continue
                    bvid = str(item.get("bvid") or "").strip()
                    if not bvid or bvid in seen_bv:
                        continue
                    seen_bv.add(bvid)
                    cleaned.append(
                        {
                            "bvid": bvid,
                            "title": str(item.get("title") or "").strip(),
                            "uri": str(item.get("uri") or f"https://www.bilibili.com/video/{bvid}").strip(),
                            "pic_thumb": str(item.get("pic_thumb") or "").strip(),
                            "duration_str": str(item.get("duration_str") or "").strip(),
                            "owner_name": str(item.get("owner_name") or "").strip(),
                            "saved_at": int(item.get("saved_at") or int(time.time() * 1000)),
                        }
                    )
                self._data["watchLater"] = cleaned[:MAX_WATCH_LATER]

            if "blockKeywords" in patch and isinstance(patch["blockKeywords"], list):
                incoming_kw = [str(x).strip() for x in patch["blockKeywords"] if str(x).strip()]
                combined_kw = (self._data["blockKeywords"] + incoming_kw) if merge else incoming_kw
                self._data["blockKeywords"] = _dedup_list_keep_order(combined_kw, 500)

            if "minDurationExemptTags" in patch and isinstance(patch["minDurationExemptTags"], list):
                incoming_ex = [str(x).strip() for x in patch["minDurationExemptTags"] if str(x).strip()]
                combined_ex = (self._data["minDurationExemptTags"] + incoming_ex) if merge else incoming_ex
                self._data["minDurationExemptTags"] = _dedup_list_keep_order(combined_ex, 500)

            if "blockUps" in patch and isinstance(patch["blockUps"], list):
                cleaned_ups: List[Dict[str, Any]] = []
                seen_up = set()
                src_ups = (self._data["blockUps"] + patch["blockUps"]) if merge else patch["blockUps"]
                for u in src_ups:
                    if not isinstance(u, dict):
                        continue
                    name = str(u.get("name") or "").strip()
                    mid = int(u.get("mid") or 0)
                    key = f"mid:{mid}" if mid else f"name:{name.lower()}"
                    if not name or key in seen_up:
                        continue
                    seen_up.add(key)
                    cleaned_ups.append({"mid": mid, "name": name})
                self._data["blockUps"] = cleaned_ups[:500]

            if "prefs" in patch and isinstance(patch["prefs"], dict):
                prefs = self._data["prefs"]
                p = patch["prefs"]
                if p.get("theme") in ("dark", "light"):
                    prefs["theme"] = p["theme"]
                if p.get("density") in ("large", "medium", "compact"):
                    prefs["density"] = p["density"]
                if p.get("clickMode") in ("external", "preview"):
                    prefs["clickMode"] = p["clickMode"]
                if isinstance(p.get("storyboardEnabled"), bool):
                    prefs["storyboardEnabled"] = p["storyboardEnabled"]
                if isinstance(p.get("minDurationActive"), bool):
                    prefs["minDurationActive"] = p["minDurationActive"]
                if "minDurationMinutes" in p and not isinstance(p["minDurationMinutes"], bool):
                    try:
                        val = float(p["minDurationMinutes"])
                        if 0 <= val <= 600:
                            rounded = round(val, 1)
                            prefs["minDurationMinutes"] = int(rounded) if rounded.is_integer() else rounded
                    except (TypeError, ValueError):
                        pass

            self._save_locked()
            return json.loads(json.dumps(self._data))
