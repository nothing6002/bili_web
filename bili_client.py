"""Bilibili Web API client with WBI signing, cookie management, QR login, and ad filtering."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import html
import json
import os
import random
import re
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from app_paths import AUTH_STATE_PATH, COOKIE_PATH
from qr_svg import encode_qr_svg

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_COOKIE_PATH = COOKIE_PATH
DEFAULT_AUTH_STATE_PATH = AUTH_STATE_PATH

_REFRESH_CHECK_INTERVAL_SEC = 12 * 3600  # Check cookie/info at most once every 12 hours automatically

# Official Bilibili Web RSA public key for correspondPath (RSA-OAEP + SHA-256)
_BILIBILI_CORRESPOND_PUBKEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg
Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71
nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40
JNrRuoEUXpabUzGB8QIDAQAB
-----END PUBLIC KEY-----"""

_REFRESH_CSRF_RE = re.compile(r'<div[^>]*\bid=["\']1-name["\'][^>]*>\s*([^<\s]+)\s*</div>', re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def clean_html_text(raw: str) -> str:
    """Strip HTML highlight tags (e.g., <em class='keyword'>) and unescape entities."""
    if not raw:
        return ""
    return html.unescape(_HTML_TAG_RE.sub("", str(raw))).strip()


def parse_duration_text(val: Any) -> int:
    """Convert Bilibili duration ('24:16', '1:05:12', or integer seconds) to seconds."""
    if isinstance(val, (int, float)):
        return max(0, int(val))
    text = str(val or "").strip()
    if not text:
        return 0
    if text.isdigit():
        return int(text)
    parts = text.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 0
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    return 0


def parse_chinese_count(val: Any) -> int:
    """Convert numeric strings like '12.3万', '1.2亿', '48' to integer counts."""
    if isinstance(val, (int, float)):
        return max(0, int(val))
    text = str(val or "").strip().replace(",", "")
    if not text or text == "-":
        return 0
    try:
        if text.endswith("亿"):
            return int(float(text[:-1]) * 100_000_000)
        if text.endswith("万"):
            return int(float(text[:-1]) * 10_000)
        return int(float(text))
    except ValueError:
        return 0

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/136.0.0.0 Safari/537.36"
)

# WBI mixin key permutation table
_MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

_WBI_FILTER_CHARS = set("!'()*")
_WBI_KEY_TTL_SEC = 7200  # WBI keys rotate daily; refresh every 2 hours


class BiliApiError(Exception):
    """Raised when a Bilibili API call fails or is rejected."""

    def __init__(self, message: str, code: Optional[int] = None, http_status: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def get_mixin_key(orig: str) -> str:
    return "".join(orig[i] for i in _MIXIN_KEY_ENC_TAB[:32])


def enc_wbi(params: Dict[str, Any], img_key: str, sub_key: str) -> Dict[str, str]:
    """Compute Bilibili WBI signature (`wts` + `w_rid`) per official web rules."""
    mixin_key = get_mixin_key(img_key + sub_key)
    signed: Dict[str, str] = {}
    raw = dict(params)
    raw["wts"] = str(int(time.time()))

    for k in sorted(raw.keys()):
        v = str(raw[k])
        # Strip characters !'()* that JS encodeURIComponent leaves unescaped
        signed[k] = "".join(ch for ch in v if ch not in _WBI_FILTER_CHARS)

    # Space must be encoded as %20 (not '+') to match JS encodeURIComponent
    query = urllib.parse.urlencode(signed, quote_via=urllib.parse.quote)
    signed["w_rid"] = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    return signed


def has_rsa_oaep_support() -> bool:
    """Return True if cryptography or pycryptodome is available for RSA-OAEP."""
    try:
        from cryptography.hazmat.primitives.asymmetric import padding as _  # noqa: F401
        return True
    except ImportError:
        pass
    try:
        from Crypto.Cipher import PKCS1_OAEP as _  # noqa: F401
        return True
    except ImportError:
        return False


def generate_correspond_path(timestamp_ms: int) -> str:
    """Encrypt `refresh_{timestamp_ms}` with Bilibili's RSA public key (RSA-OAEP + SHA-256)."""
    message = f"refresh_{int(timestamp_ms)}".encode("utf-8")
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        pub_key = serialization.load_pem_public_key(_BILIBILI_CORRESPOND_PUBKEY_PEM)
        encrypted = pub_key.encrypt(
            message,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        return encrypted.hex()
    except ImportError:
        pass

    try:
        from Crypto.Cipher import PKCS1_OAEP
        from Crypto.Hash import SHA256
        from Crypto.PublicKey import RSA

        pub_key = RSA.import_key(_BILIBILI_CORRESPOND_PUBKEY_PEM)
        cipher = PKCS1_OAEP.new(pub_key, hashAlgo=SHA256)
        return cipher.encrypt(message).hex()
    except ImportError as exc:
        raise BiliApiError("缺少 RSA 加密库 (cryptography / pycryptodome)，无法自动续期 Cookie") from exc


def extract_refresh_csrf(html_text: str) -> str:
    """Extract `refresh_csrf` from Bilibili's /correspond/1/{path} SSR page."""
    match = _REFRESH_CSRF_RE.search(html_text or "")
    return match.group(1).strip() if match else ""


def parse_cookie_string(raw: str) -> Dict[str, str]:
    """Parse a raw Cookie header string into a clean dict."""
    text = (raw or "").strip()
    if text.lower().startswith("cookie:"):
        text = text[7:].strip()
    # Collapse accidental line breaks from DevTools copy-paste
    text = text.replace("\r", " ").replace("\n", " ")

    cookies: Dict[str, str] = {}
    for part in text.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        v = v.strip()
        if k:
            cookies[k] = v
    return cookies


def format_cookie_dict(cookies: Dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if k and v is not None)


def format_duration(seconds: int) -> str:
    try:
        total = max(0, int(seconds))
    except (TypeError, ValueError):
        return "00:00"
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def normalize_https(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://"):
        return "https://" + url[7:]
    return url


def make_webp_thumb(url: str, spec: str = "@672w_378h_1c.webp") -> str:
    clean = normalize_https(url)
    if not clean:
        return ""
    if "hdslb.com/" in clean and "@" not in clean.rsplit("/", 1)[-1]:
        return clean + spec
    return clean


def parse_video_item(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract rich video metadata and filter out ads / non-video cards."""
    if not isinstance(raw, dict):
        return None
    if raw.get("goto") != "av":
        return None
    if raw.get("business_info"):
        return None

    bvid = (raw.get("bvid") or "").strip()
    title = (raw.get("title") or "").strip()
    pic = normalize_https(raw.get("pic") or "")
    if not bvid or not title or not pic:
        return None

    owner = raw.get("owner") or {}
    stat = raw.get("stat") or {}
    rcmd_reason = raw.get("rcmd_reason") or {}
    reason_text = ""
    if isinstance(rcmd_reason, dict):
        reason_text = (rcmd_reason.get("content") or "").strip()

    owner_mid = owner.get("mid") or 0
    owner_face = make_webp_thumb(owner.get("face") or "", "@96w_96h_1c.webp")
    duration = int(raw.get("duration") or 0)
    uri = normalize_https(raw.get("uri") or "") or f"https://www.bilibili.com/video/{bvid}"

    return {
        "bvid": bvid,
        "aid": raw.get("id") or 0,
        "cid": raw.get("cid") or 0,
        "title": title,
        "uri": uri,
        "pic": pic,
        "pic_thumb": make_webp_thumb(pic, "@672w_378h_1c.webp"),
        "duration": duration,
        "duration_str": format_duration(duration),
        "pubdate": int(raw.get("pubdate") or 0),
        "owner": {
            "mid": owner_mid,
            "name": (owner.get("name") or "未知UP主").strip(),
            "face": owner_face,
            "space_url": f"https://space.bilibili.com/{owner_mid}" if owner_mid else "",
        },
        "stat": {
            "view": int(stat.get("view") or 0),
            "danmaku": int(stat.get("danmaku") or 0),
            "like": int(stat.get("like") or 0),
        },
        "rcmd_reason": reason_text,
        "is_followed": bool(raw.get("is_followed")),
    }


class BiliClient:
    """Thread-safe Bilibili API client with session pooling, WBI caching, QR login, and cookie auto-refresh."""

    def __init__(
        self,
        cookie_path: str = DEFAULT_COOKIE_PATH,
        auth_state_path: Optional[str] = None,
    ):
        self.cookie_path = cookie_path
        if auth_state_path:
            self.auth_state_path = auth_state_path
        elif os.path.abspath(cookie_path) == os.path.abspath(DEFAULT_COOKIE_PATH):
            self.auth_state_path = DEFAULT_AUTH_STATE_PATH
        else:
            self.auth_state_path = os.path.join(
                os.path.dirname(os.path.abspath(cookie_path)), "auth_state.json"
            )
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._session = self._build_session()
        self._cookies: Dict[str, str] = {}
        self._cookie_mtime: float = -1.0
        self._auth_state: Dict[str, Any] = self._default_auth_state()

        # Cached WBI keys
        self._img_key: str = ""
        self._sub_key: str = ""
        self._wbi_fetched_at: float = 0.0

        # Cached auth state from /x/web-interface/nav
        self._auth_info: Dict[str, Any] = {
            "is_login": False,
            "uname": "",
            "mid": 0,
            "face": "",
            "vip_label": "",
            "has_cookie": False,
            "cookie_keys_count": 0,
            "message": "尚未检测登录状态",
            "checked_at": 0,
        }

        # Dynamic refresh sequence counter (avoids hardcoded fresh_idx repetition!)
        self._fresh_idx: int = 0

        # Bounded in-memory LRU caches for on-demand AI summary & storyboard videoshot
        self._summary_cache: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._videoshot_cache: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()

        self.reload_cookies(force=True)
        self._load_auth_state()

    @staticmethod
    def _default_auth_state() -> Dict[str, Any]:
        return {
            "refresh_token": "",
            "source": "",
            "login_at": 0,
            "last_check_at": 0,
            "last_refresh_at": 0,
            "refresh_count": 0,
            "last_check_result": "",
        }

    def _load_auth_state(self) -> None:
        with self._lock:
            state = self._default_auth_state()
            try:
                with open(self.auth_state_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    for k in state:
                        if k in loaded:
                            state[k] = loaded[k]
            except (OSError, ValueError):
                pass
            self._auth_state = state

    def _save_auth_state(self, **updates: Any) -> None:
        with self._lock:
            for k, v in updates.items():
                if k in self._auth_state:
                    self._auth_state[k] = v
            payload = dict(self._auth_state)
            os.makedirs(os.path.dirname(os.path.abspath(self.auth_state_path)), exist_ok=True)
            tmp_path = self.auth_state_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self.auth_state_path)

    def _get_safe_refresh_meta(self) -> Dict[str, Any]:
        """Return safe auto-refresh status fields (NEVER exposes refresh_token!)."""
        with self._lock:
            has_token = bool(self._auth_state.get("refresh_token"))
            source = self._auth_state.get("source") or ""
            login_at = int(self._auth_state.get("login_at") or 0)
            last_check_at = int(self._auth_state.get("last_check_at") or 0)
            last_refresh_at = int(self._auth_state.get("last_refresh_at") or 0)
            refresh_count = int(self._auth_state.get("refresh_count") or 0)
            last_result = (self._auth_state.get("last_check_result") or "").strip()

        crypto_ok = has_rsa_oaep_support()
        return {
            "auto_refresh_enabled": bool(has_token and crypto_ok),
            "has_refresh_token": has_token,
            "crypto_available": crypto_ok,
            "auth_source": source,
            "login_at": login_at,
            "last_refresh_check_at": last_check_at,
            "last_refresh_at": last_refresh_at,
            "refresh_count": refresh_count,
            "last_refresh_result": last_result,
        }

    @staticmethod
    def _build_session() -> requests.Session:
        session = requests.Session()
        retry = Retry(
            total=2,
            backoff_factor=0.5,
            status_forcelist=(500, 502, 503, 504),
            allowed_methods=("GET",),
        )
        adapter = HTTPAdapter(pool_connections=10, pool_maxsize=10, max_retries=retry)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def _base_headers(self, include_cookie: bool = True) -> Dict[str, str]:
        headers = {
            "User-Agent": DEFAULT_UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Origin": "https://www.bilibili.com",
            "Referer": "https://www.bilibili.com/",
            "Sec-Ch-Ua": '"Chromium";v="136", "Google Chrome";v="136", "Not.A/Brand";v="99"',
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-site",
        }
        if include_cookie:
            cookie_header = self._get_cookie_header()
            if cookie_header:
                headers["Cookie"] = cookie_header
        return headers

    def reload_cookies(self, force: bool = False) -> None:
        """Reload cookie.txt if it changed on disk."""
        with self._lock:
            try:
                mtime = os.path.getmtime(self.cookie_path)
            except OSError:
                if force or self._cookies:
                    self._cookies = {}
                    self._cookie_mtime = -1.0
                return

            if not force and mtime == self._cookie_mtime:
                return

            try:
                with open(self.cookie_path, "r", encoding="utf-8") as f:
                    raw = f.read()
                self._cookies = parse_cookie_string(raw)
                self._cookie_mtime = mtime
            except OSError:
                self._cookies = {}
                self._cookie_mtime = -1.0

    def _get_cookie_header(self) -> str:
        self.reload_cookies()
        with self._lock:
            return format_cookie_dict(self._cookies)

    def ensure_buvid(self) -> None:
        """Fetch buvid3/buvid4 via official /spi endpoint if absent, preventing 412 blocks."""
        self.reload_cookies()
        with self._lock:
            if self._cookies.get("buvid3") and self._cookies.get("buvid4"):
                return
        try:
            resp = self._session.get(
                "https://api.bilibili.com/x/frontend/finger/spi",
                headers=self._base_headers(include_cookie=False),
                timeout=(5, 10),
            )
            data = resp.json()
            if data.get("code") == 0:
                payload = data.get("data") or {}
                b3 = payload.get("b_3")
                b4 = payload.get("b_4")
                with self._lock:
                    if b3 and not self._cookies.get("buvid3"):
                        self._cookies["buvid3"] = b3
                    if b4 and not self._cookies.get("buvid4"):
                        self._cookies["buvid4"] = b4
        except Exception:
            pass

    def save_cookie_dict(self, new_cookies: Dict[str, str], merge_existing: bool = True) -> None:
        """Atomically persist cookies to cookie.txt and invalidate WBI cache."""
        with self._lock:
            if merge_existing:
                merged = dict(self._cookies)
                merged.update(new_cookies)
            else:
                merged = dict(new_cookies)
            self._cookies = merged

        # Ensure buvid3/buvid4 are present
        self.ensure_buvid()

        with self._lock:
            content = format_cookie_dict(self._cookies)
            os.makedirs(os.path.dirname(os.path.abspath(self.cookie_path)), exist_ok=True)
            tmp_path = self.cookie_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(content)
            os.replace(tmp_path, self.cookie_path)
            try:
                self._cookie_mtime = os.path.getmtime(self.cookie_path)
            except OSError:
                self._cookie_mtime = -1.0
            # Reset WBI keys & fresh counter so recommendations immediately reflect the new account
            self._wbi_fetched_at = 0.0
            self._fresh_idx = 0

    def update_cookie_string(self, raw_cookie: str, refresh_token: str = "") -> Dict[str, Any]:
        """Parse, save, and immediately verify a pasted Cookie string (and optional ac_time_value)."""
        parsed = parse_cookie_string(raw_cookie)
        if not parsed:
            raise BiliApiError("Cookie 内容为空或格式无效，请粘贴完整的 Cookie 字符串")
        self.save_cookie_dict(parsed, merge_existing=False)
        clean_rt = (refresh_token or "").strip()
        now = int(time.time())
        self._save_auth_state(
            refresh_token=clean_rt,
            source="manual_cookie",
            login_at=now,
            last_check_at=0,
            last_refresh_at=0,
            refresh_count=0,
            last_check_result=(
                "已保存手动 Cookie 与 refresh_token（自动续期已开启）"
                if clean_rt
                else "手动 Cookie 未配置 refresh_token（建议使用扫码登录以开启自动续期）"
            ),
        )
        return self.check_auth(force=True)

    def _update_auth_from_nav(self, nav_json: Dict[str, Any]) -> Dict[str, Any]:
        code = nav_json.get("code")
        data = nav_json.get("data") or {}
        is_login = bool(code == 0 and data.get("isLogin"))
        vip_label = ""
        vip_info = data.get("vip_label") or {}
        if isinstance(vip_info, dict):
            vip_label = (vip_info.get("text") or "").strip()

        with self._lock:
            has_cookie = bool(self._cookies)
            has_sessdata = bool(self._cookies.get("SESSDATA"))
            key_count = len(self._cookies)

        if is_login:
            msg = f"已登录：{data.get('uname', '')}"
        elif has_sessdata:
            msg = "Cookie 中的 SESSDATA 已失效或过期，当前为游客推荐（建议重新扫码或更新 Cookie）"
        elif has_cookie:
            msg = "当前 Cookie 未包含登录态（游客模式推荐）"
        else:
            msg = "未检测到 private/cookie.txt（游客模式推荐）"

        info = {
            "is_login": is_login,
            "uname": (data.get("uname") or "").strip() if is_login else "",
            "mid": int(data.get("mid") or 0) if is_login else 0,
            "face": make_webp_thumb(data.get("face") or "", "@96w_96h_1c.webp") if is_login else "",
            "vip_label": vip_label if is_login else "",
            "has_cookie": has_cookie,
            "has_sessdata": has_sessdata,
            "has_csrf": bool(self._cookies.get("bili_jct")),
            "cookie_keys_count": key_count,
            "message": msg,
            "checked_at": int(time.time()),
        }
        with self._lock:
            self._auth_info = info
        return self.get_cached_auth_info()

    def get_cached_auth_info(self) -> Dict[str, Any]:
        with self._lock:
            merged = dict(self._auth_info)
        merged.update(self._get_safe_refresh_meta())
        return merged

    def get_wbi_keys(self, force_refresh: bool = False) -> Tuple[str, str]:
        """Return cached (img_key, sub_key), refreshing from /nav when expired."""
        now = time.time()
        with self._lock:
            if (
                not force_refresh
                and self._img_key
                and self._sub_key
                and (now - self._wbi_fetched_at) < _WBI_KEY_TTL_SEC
            ):
                return self._img_key, self._sub_key

        self.ensure_buvid()
        url = "https://api.bilibili.com/x/web-interface/nav"
        try:
            resp = self._session.get(url, headers=self._base_headers(), timeout=(5, 10))
            if resp.status_code == 412:
                raise BiliApiError("触发 B 站风控拦截 (HTTP 412)，请稍候重试或更新 Cookie", http_status=412)
            resp.raise_for_status()
            payload = resp.json()
            self._update_auth_from_nav(payload)

            wbi_img = (payload.get("data") or {}).get("wbi_img") or {}
            img_url = wbi_img.get("img_url") or ""
            sub_url = wbi_img.get("sub_url") or ""
            if not img_url or not sub_url:
                raise BiliApiError("无法从 /nav 响应中提取 WBI 密钥")

            img_key = img_url.rsplit("/", 1)[1].split(".")[0]
            sub_key = sub_url.rsplit("/", 1)[1].split(".")[0]
            with self._lock:
                self._img_key = img_key
                self._sub_key = sub_key
                self._wbi_fetched_at = time.time()
            return img_key, sub_key
        except BiliApiError:
            raise
        except requests.RequestException as exc:
            # If we already had keys from earlier in this session, degrade gracefully
            with self._lock:
                if self._img_key and self._sub_key:
                    return self._img_key, self._sub_key
            raise BiliApiError(f"获取 WBI 密钥网络失败: {exc}") from exc

    def check_auth(self, force: bool = True) -> Dict[str, Any]:
        """Verify current cookie login status against /x/web-interface/nav."""
        self.reload_cookies(force=True)
        self.get_wbi_keys(force_refresh=force)
        return self.get_cached_auth_info()

    def _next_fresh_idx(self) -> int:
        with self._lock:
            self._fresh_idx += 1
            return self._fresh_idx

    def fetch_rcmd_page(self, ps: int = 30) -> Tuple[List[Dict[str, Any]], int]:
        """Fetch a single recommended feed page.

        Returns:
            (parsed_videos, filtered_non_video_count)
        """
        self.ensure_buvid()
        idx = self._next_fresh_idx()
        base_params = {
            "web_location": "1430650",
            "y_num": "4",
            "fresh_type": "4",
            "feed_version": "V8",
            "fresh_idx_1h": str(idx),
            "fetch_row": str(idx),
            "fresh_idx": str(idx),
            "brush": str(idx),
            "homepage_ver": "1",
            "ps": str(max(8, min(30, int(ps)))),
            "last_y_num": "4",
            "screen": "1920-1080",
        }

        url = "https://api.bilibili.com/x/web-interface/wbi/index/top/feed/rcmd"

        for attempt in range(2):
            img_key, sub_key = self.get_wbi_keys(force_refresh=(attempt > 0))
            signed_params = enc_wbi(base_params, img_key, sub_key)
            try:
                resp = self._session.get(
                    url,
                    params=signed_params,
                    headers=self._base_headers(),
                    timeout=(5, 12),
                )
            except requests.RequestException as exc:
                raise BiliApiError(f"请求推荐接口网络异常: {exc}") from exc

            if resp.status_code == 412:
                raise BiliApiError(
                    "请求频率过高或风控拦截 (HTTP 412)，请降低抓取页数或重新登录 Cookie",
                    http_status=412,
                )
            if resp.status_code != 200:
                raise BiliApiError(
                    f"B站接口返回异常状态码 HTTP {resp.status_code}",
                    http_status=resp.status_code,
                )

            try:
                data = resp.json()
            except ValueError as exc:
                raise BiliApiError("B站返回了非 JSON 内容，可能触发了风控验证") from exc

            code = data.get("code")
            if code in (-403, -352) and attempt == 0:
                # Stale WBI key: refresh and retry once
                time.sleep(0.3)
                continue
            if code != 0:
                msg = data.get("message") or "未知错误"
                raise BiliApiError(f"B站推荐接口返回错误 ({code}): {msg}", code=code)

            raw_items = (data.get("data") or {}).get("item") or []
            videos: List[Dict[str, Any]] = []
            filtered = 0
            for raw_item in raw_items:
                parsed = parse_video_item(raw_item)
                if parsed:
                    videos.append(parsed)
                else:
                    filtered += 1
            return videos, filtered

        raise BiliApiError("WBI 签名校验失败，重试后仍未通过 (-403/-352)")

    def fetch_batch(
        self,
        pages: int = 3,
        ps: int = 30,
        fast_mode: bool = False,
        seen_bvids: Optional[set] = None,
    ) -> Dict[str, Any]:
        """Fetch multiple recommendation pages with polite jitter, ad filtering, and deduplication."""
        pages = max(1, min(6, int(pages)))
        collected: List[Dict[str, Any]] = []
        batch_seen: set = set()
        total_filtered_ads = 0
        total_dupes = 0
        errors: List[str] = []

        for i in range(pages):
            if i > 0:
                delay = random.uniform(0.25, 0.55) if fast_mode else random.uniform(1.0, 2.0)
                time.sleep(delay)
            try:
                page_videos, filtered = self.fetch_rcmd_page(ps=ps)
                total_filtered_ads += filtered
                for v in page_videos:
                    bvid = v["bvid"]
                    if bvid in batch_seen or (seen_bvids is not None and bvid in seen_bvids):
                        total_dupes += 1
                        continue
                    batch_seen.add(bvid)
                    collected.append(v)
            except BiliApiError as exc:
                errors.append(str(exc))
                # Stop immediately on rate limit / risk control
                if exc.http_status == 412 or exc.code in (-352, -412):
                    break

        if not collected and errors:
            raise BiliApiError(errors[0])

        return {
            "videos": collected,
            "count": len(collected),
            "filtered_ads": total_filtered_ads,
            "duplicates_skipped": total_dupes,
            "partial_error": errors[0] if errors else None,
        }

    # ==================== QR Code Login ====================

    def generate_qr_login(self) -> Dict[str, Any]:
        """Request a Bilibili Web QR code login session and render inline SVG."""
        url = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
        headers = self._base_headers(include_cookie=False)
        headers["Referer"] = "https://passport.bilibili.com/login"
        try:
            resp = self._session.get(url, headers=headers, timeout=(5, 10))
            resp.raise_for_status()
            payload = resp.json()
        except requests.RequestException as exc:
            raise BiliApiError(f"获取登录二维码失败: {exc}") from exc

        if payload.get("code") != 0:
            raise BiliApiError(f"生成二维码接口报错: {payload.get('message')}", code=payload.get("code"))

        data = payload.get("data") or {}
        qr_url = data.get("url") or ""
        qrcode_key = data.get("qrcode_key") or ""
        if not qr_url or not qrcode_key:
            raise BiliApiError("二维码数据不完整")

        return {
            "qrcode_key": qrcode_key,
            "url": qr_url,
            "svg": encode_qr_svg(qr_url),
        }

    def poll_qr_login(self, qrcode_key: str) -> Dict[str, Any]:
        """Poll Bilibili Web QR login status and save cookies automatically upon completion."""
        if not qrcode_key:
            raise BiliApiError("缺少 qrcode_key 参数")

        url = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
        headers = self._base_headers(include_cookie=False)
        headers["Referer"] = "https://passport.bilibili.com/login"

        # Use an isolated session so we capture exact Set-Cookie headers for this login
        login_session = requests.Session()
        try:
            resp = login_session.get(
                url,
                params={"qrcode_key": qrcode_key},
                headers=headers,
                timeout=(5, 10),
            )
            resp.raise_for_status()
            payload = resp.json()
        except requests.RequestException as exc:
            raise BiliApiError(f"轮询登录状态失败: {exc}") from exc

        if payload.get("code") != 0:
            raise BiliApiError(f"登录轮询报错: {payload.get('message')}", code=payload.get("code"))

        data = payload.get("data") or {}
        status_code = int(data.get("code", -1))

        if status_code == 86101:
            return {"status": "waiting", "code": status_code, "message": "请使用哔哩哔哩 App 扫码登录"}
        if status_code == 86090:
            return {"status": "scanned", "code": status_code, "message": "已扫码，请在手机上点击确认登录"}
        if status_code == 86038:
            return {"status": "expired", "code": status_code, "message": "二维码已过期，请点击刷新"}
        if status_code != 0:
            return {
                "status": "error",
                "code": status_code,
                "message": data.get("message") or f"未知状态 ({status_code})",
            }

        # Login succeeded! Extract cookies from Set-Cookie headers AND callback URL query params
        new_cookies: Dict[str, str] = {}
        for k, v in login_session.cookies.get_dict().items():
            if k and v:
                new_cookies[k] = v

        callback_url = data.get("url") or ""
        if callback_url:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(callback_url).query)
            for key in ("DedeUserID", "DedeUserID__ckMd5", "SESSDATA", "bili_jct", "sid"):
                vals = qs.get(key)
                if vals and vals[0]:
                    new_cookies[key] = vals[0]

        if not new_cookies.get("SESSDATA"):
            raise BiliApiError("扫码成功但未能提取到 SESSDATA，请尝试手动粘贴 Cookie")

        # Preserve useful device cookies (buvid3, buvid4, b_nut, _uuid) while overwriting auth keys
        keep_keys = ("buvid3", "buvid4", "b_nut", "_uuid", "buvid_fp", "LIVE_BUVID")
        with self._lock:
            preserved = {k: v for k, v in self._cookies.items() if k in keep_keys and v}
        preserved.update(new_cookies)

        refresh_token = (data.get("refresh_token") or "").strip()
        now = int(time.time())
        self.save_cookie_dict(preserved, merge_existing=False)
        self._save_auth_state(
            refresh_token=refresh_token,
            source="qr_login",
            login_at=now,
            last_check_at=now,
            last_refresh_at=0,
            refresh_count=0,
            last_check_result=(
                "扫码登录成功，已保存 refresh_token（自动续期已开启）"
                if refresh_token
                else "扫码登录成功（未返回 refresh_token）"
            ),
        )
        auth_info = self.check_auth(force=True)
        return {
            "status": "success",
            "code": 0,
            "message": f"登录成功！欢迎回来，{auth_info.get('uname') or '用户'}"
            + ("（已开启自动续期）" if refresh_token else ""),
            "auth": auth_info,
        }

    # ==================== Cookie Auto-Refresh ====================

    def check_and_refresh_cookie(self, force: bool = False) -> Dict[str, Any]:
        """Check Bilibili's /cookie/info and silently refresh SESSDATA + refresh_token when requested.

        Follows Bilibili's official 4-step web cookie rotation:
        1. GET /x/passport-login/web/cookie/info
        2. Encrypt `refresh_{timestamp}` via RSA-OAEP(SHA-256) and GET /correspond/1/{path} -> refresh_csrf
        3. POST /x/passport-login/web/cookie/refresh -> new cookies + new refresh_token (persisted atomically first)
        4. POST /x/passport-login/web/confirm/refresh -> retire old refresh_token
        """
        if not self._refresh_lock.acquire(blocking=False):
            return {
                "ok": True,
                "skipped": True,
                "refreshed": False,
                "message": "已有续期检测正在执行中",
                "auth": self.get_cached_auth_info(),
            }

        try:
            self.reload_cookies()
            with self._lock:
                sessdata = self._cookies.get("SESSDATA", "")
                old_csrf = self._cookies.get("bili_jct", "")
                old_refresh_token = (self._auth_state.get("refresh_token") or "").strip()
                last_check_at = int(self._auth_state.get("last_check_at") or 0)

            if not sessdata or not old_csrf:
                return {
                    "ok": False,
                    "refreshed": False,
                    "message": "当前未登录（缺少 SESSDATA / bili_jct），跳过续期检测",
                    "auth": self.get_cached_auth_info(),
                }

            now = int(time.time())
            if not force and last_check_at and (now - last_check_at) < _REFRESH_CHECK_INTERVAL_SEC:
                return {
                    "ok": True,
                    "skipped": True,
                    "refreshed": False,
                    "message": "距上次检测不足 12 小时，无需重复检测",
                    "auth": self.get_cached_auth_info(),
                }

            # Step 1: Query /x/passport-login/web/cookie/info
            info_url = "https://passport.bilibili.com/x/passport-login/web/cookie/info"
            try:
                resp = self._session.get(
                    info_url,
                    params={"csrf": old_csrf},
                    headers=self._base_headers(),
                    timeout=(5, 10),
                )
                resp.raise_for_status()
                info_payload = resp.json()
            except (requests.RequestException, ValueError) as exc:
                msg = f"检测 Cookie 续期状态失败: {exc}"
                self._save_auth_state(last_check_result=msg)
                return {"ok": False, "refreshed": False, "message": msg, "auth": self.get_cached_auth_info()}

            code = info_payload.get("code")
            if code == -101:
                msg = "Cookie 登录态已过期，无法自动续期，请重新扫码登录"
                self._save_auth_state(last_check_at=now, last_check_result=msg)
                try:
                    self.check_auth(force=True)
                except BiliApiError:
                    pass
                return {
                    "ok": False,
                    "refreshed": False,
                    "expired": True,
                    "message": msg,
                    "auth": self.get_cached_auth_info(),
                }

            if code != 0:
                msg = f"续期状态接口返回错误 ({code}): {info_payload.get('message', '')}"
                self._save_auth_state(last_check_at=now, last_check_result=msg)
                return {"ok": False, "refreshed": False, "message": msg, "auth": self.get_cached_auth_info()}

            data = info_payload.get("data") or {}
            need_refresh = bool(data.get("refresh"))
            server_ts_ms = int(data.get("timestamp") or int(time.time() * 1000))

            if not need_refresh:
                msg = "Cookie 状态正常，暂不需要续期"
                self._save_auth_state(last_check_at=now, last_check_result=msg)
                return {
                    "ok": True,
                    "refreshed": False,
                    "need_refresh": False,
                    "message": msg,
                    "auth": self.get_cached_auth_info(),
                }

            if not old_refresh_token:
                msg = "B 站提示当前 Cookie 需要续期，但本地缺少 refresh_token，请通过扫码登录重新获取"
                self._save_auth_state(last_check_at=now, last_check_result=msg)
                return {
                    "ok": False,
                    "refreshed": False,
                    "need_refresh": True,
                    "missing_token": True,
                    "message": msg,
                    "auth": self.get_cached_auth_info(),
                }

            # Step 2: Compute correspondPath and fetch refresh_csrf
            try:
                correspond_path = generate_correspond_path(server_ts_ms)
                corr_headers = self._base_headers()
                corr_headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
                corr_resp = self._session.get(
                    f"https://www.bilibili.com/correspond/1/{correspond_path}",
                    headers=corr_headers,
                    timeout=(5, 10),
                )
                corr_resp.raise_for_status()
                refresh_csrf = extract_refresh_csrf(corr_resp.text)
            except (BiliApiError, requests.RequestException) as exc:
                msg = f"获取 refresh_csrf 失败: {exc}"
                self._save_auth_state(last_check_at=now, last_check_result=msg)
                return {"ok": False, "refreshed": False, "message": msg, "auth": self.get_cached_auth_info()}

            if not refresh_csrf:
                msg = "未能从 correspond 页面解析到 refresh_csrf，暂未刷新 Cookie"
                self._save_auth_state(last_check_at=now, last_check_result=msg)
                return {"ok": False, "refreshed": False, "message": msg, "auth": self.get_cached_auth_info()}

            # Step 3: POST /x/passport-login/web/cookie/refresh in isolated session to capture Set-Cookie
            refresh_session = requests.Session()
            refresh_headers = self._base_headers()
            refresh_headers["Content-Type"] = "application/x-www-form-urlencoded"
            try:
                ref_resp = refresh_session.post(
                    "https://passport.bilibili.com/x/passport-login/web/cookie/refresh",
                    data={
                        "csrf": old_csrf,
                        "refresh_csrf": refresh_csrf,
                        "source": "main_web",
                        "refresh_token": old_refresh_token,
                    },
                    headers=refresh_headers,
                    timeout=(5, 12),
                )
                ref_resp.raise_for_status()
                ref_payload = ref_resp.json()
            except (requests.RequestException, ValueError) as exc:
                msg = f"调用 cookie/refresh 接口失败: {exc}"
                self._save_auth_state(last_check_at=now, last_check_result=msg)
                return {"ok": False, "refreshed": False, "message": msg, "auth": self.get_cached_auth_info()}

            if ref_payload.get("code") != 0:
                msg = f"Cookie 续期被拒绝 ({ref_payload.get('code')}): {ref_payload.get('message', '')}"
                self._save_auth_state(last_check_at=now, last_check_result=msg)
                return {"ok": False, "refreshed": False, "message": msg, "auth": self.get_cached_auth_info()}

            new_refresh_token = ((ref_payload.get("data") or {}).get("refresh_token") or "").strip()
            new_cookies: Dict[str, str] = {}
            for k, v in refresh_session.cookies.get_dict().items():
                if k and v:
                    new_cookies[k] = v
            for k, v in ref_resp.cookies.get_dict().items():
                if k and v:
                    new_cookies[k] = v

            if not new_cookies.get("SESSDATA") or not new_cookies.get("bili_jct"):
                msg = "cookie/refresh 成功但未返回新的 SESSDATA/bili_jct，保留原 Cookie"
                self._save_auth_state(last_check_at=now, last_check_result=msg)
                return {"ok": False, "refreshed": False, "message": msg, "auth": self.get_cached_auth_info()}

            # Persist NEW cookies & NEW refresh_token atomically BEFORE confirming old token invalidation!
            self.save_cookie_dict(new_cookies, merge_existing=True)
            with self._lock:
                prev_count = int(self._auth_state.get("refresh_count") or 0)
            self._save_auth_state(
                refresh_token=new_refresh_token or old_refresh_token,
                last_check_at=now,
                last_refresh_at=now,
                refresh_count=prev_count + 1,
                last_check_result="Cookie 已自动续期成功，有效期已顺延",
            )

            # Step 4: Confirm refresh using NEW cookies + OLD refresh_token to retire old session cleanly
            confirm_warning = ""
            try:
                confirm_headers = self._base_headers()
                confirm_headers["Content-Type"] = "application/x-www-form-urlencoded"
                conf_resp = self._session.post(
                    "https://passport.bilibili.com/x/passport-login/web/confirm/refresh",
                    data={
                        "csrf": new_cookies["bili_jct"],
                        "refresh_token": old_refresh_token,
                    },
                    headers=confirm_headers,
                    timeout=(5, 10),
                )
                conf_payload = conf_resp.json()
                if conf_payload.get("code") != 0:
                    confirm_warning = f"（确认旧会话作废返回 {conf_payload.get('code')}，新 Cookie 已生效）"
            except Exception:
                confirm_warning = "（确认旧会话作废网络异常，新 Cookie 已保存并生效）"

            try:
                auth_info = self.check_auth(force=True)
            except BiliApiError:
                auth_info = self.get_cached_auth_info()

            msg = f"Cookie 自动续期成功！有效期已顺延{confirm_warning}"
            print(f"[Auth] {msg}")
            return {
                "ok": True,
                "refreshed": True,
                "message": msg,
                "auth": auth_info,
            }
        finally:
            self._refresh_lock.release()

    # ==================== Watch Later Sync ====================

    def add_to_watch_later(self, bvid: str) -> Dict[str, Any]:
        """Add a video to the user's official Bilibili Watch Later (稍后再看) list."""
        self.reload_cookies()
        with self._lock:
            csrf = self._cookies.get("bili_jct", "")
            has_sess = bool(self._cookies.get("SESSDATA"))
        if not has_sess or not csrf:
            raise BiliApiError("需要先登录有效的 B 站 Cookie 才能同步到官方「稍后再看」", code=-101)

        url = "https://api.bilibili.com/x/v2/history/toview/add"
        headers = self._base_headers()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            resp = self._session.post(
                url,
                data={"bvid": bvid, "csrf": csrf},
                headers=headers,
                timeout=(5, 10),
            )
            resp.raise_for_status()
            payload = resp.json()
        except requests.RequestException as exc:
            raise BiliApiError(f"同步稍后再看网络失败: {exc}") from exc

        code = payload.get("code")
        if code != 0:
            raise BiliApiError(payload.get("message") or f"操作失败 ({code})", code=code)
        return {"ok": True, "message": "已同步到 B 站「稍后再看」"}

    def remove_from_watch_later(self, aid: int = 0, bvid: str = "") -> Dict[str, Any]:
        """Remove a video from the user's official Bilibili Watch Later list."""
        self.reload_cookies()
        with self._lock:
            csrf = self._cookies.get("bili_jct", "")
            has_sess = bool(self._cookies.get("SESSDATA"))
        if not has_sess or not csrf:
            raise BiliApiError("需要先登录有效的 B 站 Cookie", code=-101)

        target_aid = int(aid or 0)
        if not target_aid and bvid:
            view = self.fetch_video_view(bvid)
            target_aid = int(view.get("aid") or 0)
        if not target_aid:
            raise BiliApiError("缺少有效的视频 aid / bvid")

        url = "https://api.bilibili.com/x/v2/history/toview/del"
        headers = self._base_headers()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            resp = self._session.post(
                url,
                data={"aid": str(target_aid), "csrf": csrf},
                headers=headers,
                timeout=(5, 10),
            )
            resp.raise_for_status()
            payload = resp.json()
        except requests.RequestException as exc:
            raise BiliApiError(f"移出稍后再看网络失败: {exc}") from exc

        code = payload.get("code")
        if code != 0:
            raise BiliApiError(payload.get("message") or f"移出失败 ({code})", code=code)
        return {"ok": True, "message": "已从 B 站「稍后再看」移除"}

    # ==================== Multi-Channel Feeds ====================

    def fetch_following_videos(self, offset: str = "") -> Dict[str, Any]:
        """Fetch latest video updates from followed UP masters (/x/polymer/web-dynamic/v1/feed/all)."""
        self.ensure_buvid()
        params: Dict[str, str] = {"type": "video", "timezone_offset": "-480"}
        if offset:
            params["offset"] = str(offset)

        try:
            resp = self._session.get(
                "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/all",
                params=params,
                headers=self._base_headers(),
                timeout=(5, 12),
            )
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise BiliApiError(f"获取关注动态失败: {exc}") from exc

        code = payload.get("code")
        if code == -101:
            raise BiliApiError("请先登录 B 站账号后再查看「关注动态」", code=-101)
        if code != 0:
            raise BiliApiError(f"获取关注动态报错 ({code}): {payload.get('message', '')}", code=code)

        data = payload.get("data") or {}
        items = data.get("items") or []
        videos: List[Dict[str, Any]] = []
        seen: set = set()

        for item in items:
            modules = (item or {}).get("modules") or {}
            author = modules.get("module_author") or {}
            dyn = modules.get("module_dynamic") or {}
            major = dyn.get("major") or {}
            archive = major.get("archive") or {}
            bvid = (archive.get("bvid") or "").strip()
            if not bvid or bvid in seen:
                continue

            pic = normalize_https(archive.get("cover") or "")
            title = (archive.get("title") or "").strip()
            if not pic or not title:
                continue

            seen.add(bvid)
            dur = parse_duration_text(archive.get("duration_text") or 0)
            stat_raw = archive.get("stat") or {}
            mod_stat = modules.get("module_stat") or {}
            like_count = int(((mod_stat.get("like") or {}).get("count")) or 0)
            mid = int(author.get("mid") or 0)

            videos.append(
                {
                    "bvid": bvid,
                    "aid": int(archive.get("aid") or 0),
                    "cid": 0,
                    "title": title,
                    "uri": normalize_https(archive.get("jump_url") or "")
                    or f"https://www.bilibili.com/video/{bvid}",
                    "pic": pic,
                    "pic_thumb": make_webp_thumb(pic, "@672w_378h_1c.webp"),
                    "duration": dur,
                    "duration_str": format_duration(dur),
                    "pubdate": int(author.get("pub_ts") or 0),
                    "owner": {
                        "mid": mid,
                        "name": (author.get("name") or "关注UP主").strip(),
                        "face": make_webp_thumb(author.get("face") or "", "@96w_96h_1c.webp"),
                        "space_url": f"https://space.bilibili.com/{mid}" if mid else "",
                    },
                    "stat": {
                        "view": parse_chinese_count(stat_raw.get("play")),
                        "danmaku": parse_chinese_count(stat_raw.get("danmaku")),
                        "like": like_count,
                    },
                    "rcmd_reason": (author.get("pub_time") or "已关注").strip(),
                    "is_followed": True,
                }
            )

        return {
            "videos": videos,
            "count": len(videos),
            "offset": data.get("offset") or "",
            "has_more": bool(data.get("has_more")),
        }

    def fetch_popular_videos(self, pn: int = 1, ps: int = 24) -> Dict[str, Any]:
        """Fetch Bilibili comprehensive popular feed (/x/web-interface/popular)."""
        self.ensure_buvid()
        pn = max(1, int(pn))
        ps = max(10, min(50, int(ps)))
        try:
            resp = self._session.get(
                "https://api.bilibili.com/x/web-interface/popular",
                params={"pn": str(pn), "ps": str(ps)},
                headers=self._base_headers(),
                timeout=(5, 12),
            )
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise BiliApiError(f"获取热门视频失败: {exc}") from exc

        if payload.get("code") != 0:
            raise BiliApiError(f"获取热门视频报错 ({payload.get('code')}): {payload.get('message', '')}")

        data = payload.get("data") or {}
        raw_list = data.get("list") or []
        videos: List[Dict[str, Any]] = []
        for raw in raw_list:
            bvid = (raw.get("bvid") or "").strip()
            pic = normalize_https(raw.get("pic") or "")
            title = (raw.get("title") or "").strip()
            if not bvid or not pic or not title:
                continue
            owner = raw.get("owner") or {}
            stat = raw.get("stat") or {}
            rcmd = raw.get("rcmd_reason") or {}
            reason = (rcmd.get("content") or "").strip() if isinstance(rcmd, dict) else ""
            if not reason and raw.get("tname"):
                reason = raw["tname"]
            dur = int(raw.get("duration") or 0)
            mid = int(owner.get("mid") or 0)
            videos.append(
                {
                    "bvid": bvid,
                    "aid": int(raw.get("aid") or 0),
                    "cid": int(raw.get("cid") or 0),
                    "title": title,
                    "uri": f"https://www.bilibili.com/video/{bvid}",
                    "pic": pic,
                    "pic_thumb": make_webp_thumb(pic, "@672w_378h_1c.webp"),
                    "duration": dur,
                    "duration_str": format_duration(dur),
                    "pubdate": int(raw.get("pubdate") or 0),
                    "typename": (raw.get("tname") or "").strip(),
                    "owner": {
                        "mid": mid,
                        "name": (owner.get("name") or "未知UP主").strip(),
                        "face": make_webp_thumb(owner.get("face") or "", "@96w_96h_1c.webp"),
                        "space_url": f"https://space.bilibili.com/{mid}" if mid else "",
                    },
                    "stat": {
                        "view": int(stat.get("view") or 0),
                        "danmaku": int(stat.get("danmaku") or 0),
                        "like": int(stat.get("like") or 0),
                        "favorite": int(stat.get("favorite") or 0),
                    },
                    "rcmd_reason": reason,
                    "is_followed": False,
                }
            )

        return {
            "videos": videos,
            "count": len(videos),
            "pn": pn,
            "has_more": not bool(data.get("no_more")),
        }

    def fetch_official_watch_later(self) -> Dict[str, Any]:
        """Fetch the logged-in user's official Bilibili Watch Later list."""
        self.ensure_buvid()
        try:
            resp = self._session.get(
                "https://api.bilibili.com/x/v2/history/toview/web",
                headers=self._base_headers(),
                timeout=(5, 12),
            )
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise BiliApiError(f"获取官方稍后再看失败: {exc}") from exc

        code = payload.get("code")
        if code == -101:
            raise BiliApiError("请先登录 B 站账号后再查看「官方稍后再看」", code=-101)
        if code != 0:
            raise BiliApiError(f"获取官方稍后再看报错 ({code}): {payload.get('message', '')}", code=code)

        raw_list = (payload.get("data") or {}).get("list") or []
        videos: List[Dict[str, Any]] = []
        for raw in raw_list:
            bvid = (raw.get("bvid") or "").strip()
            pic = normalize_https(raw.get("pic") or "")
            title = (raw.get("title") or "").strip()
            if not bvid or not pic or not title:
                continue
            owner = raw.get("owner") or {}
            stat = raw.get("stat") or {}
            dur = int(raw.get("duration") or 0)
            mid = int(owner.get("mid") or 0)
            progress = int(raw.get("progress") or 0)
            reason = ""
            if progress == -1:
                reason = "已看完"
            elif progress > 0 and dur > 0:
                pct = min(99, max(1, int(progress * 100 / dur)))
                reason = f"看到 {pct}%"
            elif raw.get("tname"):
                reason = raw["tname"]

            videos.append(
                {
                    "bvid": bvid,
                    "aid": int(raw.get("aid") or 0),
                    "cid": int(raw.get("cid") or 0),
                    "title": title,
                    "uri": f"https://www.bilibili.com/video/{bvid}",
                    "pic": pic,
                    "pic_thumb": make_webp_thumb(pic, "@672w_378h_1c.webp"),
                    "duration": dur,
                    "duration_str": format_duration(dur),
                    "pubdate": int(raw.get("pubdate") or 0),
                    "typename": (raw.get("tname") or "").strip(),
                    "owner": {
                        "mid": mid,
                        "name": (owner.get("name") or "未知UP主").strip(),
                        "face": make_webp_thumb(owner.get("face") or "", "@96w_96h_1c.webp"),
                        "space_url": f"https://space.bilibili.com/{mid}" if mid else "",
                    },
                    "stat": {
                        "view": int(stat.get("view") or 0),
                        "danmaku": int(stat.get("danmaku") or 0),
                        "like": int(stat.get("like") or 0),
                        "favorite": int(stat.get("favorite") or 0),
                    },
                    "rcmd_reason": reason,
                    "is_followed": False,
                    "is_toview": True,
                }
            )

        return {"videos": videos, "count": len(videos)}

    def search_videos_wbi(
        self,
        keyword: str,
        order: str = "stow",
        page: int = 1,
        page_size: int = 20,
        pubtime_begin_s: int = 0,
        pubtime_end_s: int = 0,
    ) -> List[Dict[str, Any]]:
        """WBI-signed video search used by DiscoveryEngine and global keyword exploration."""
        self.ensure_buvid()
        kw = (keyword or "").strip()
        if not kw:
            return []

        base_params: Dict[str, str] = {
            "search_type": "video",
            "keyword": kw,
            "order": order or "stow",
            "page": str(max(1, int(page))),
            "page_size": str(max(10, min(42, int(page_size)))),
        }
        if pubtime_begin_s and pubtime_end_s:
            base_params["pubtime_begin_s"] = str(int(pubtime_begin_s))
            base_params["pubtime_end_s"] = str(int(pubtime_end_s))

        url = "https://api.bilibili.com/x/web-interface/wbi/search/type"
        headers = self._base_headers()
        headers["Referer"] = "https://search.bilibili.com/"

        for attempt in range(2):
            img_key, sub_key = self.get_wbi_keys(force_refresh=(attempt > 0))
            signed = enc_wbi(base_params, img_key, sub_key)
            try:
                resp = self._session.get(url, params=signed, headers=headers, timeout=(5, 12))
            except requests.RequestException as exc:
                raise BiliApiError(f"搜索接口网络异常: {exc}") from exc

            if resp.status_code == 412:
                raise BiliApiError("搜索触发 B 站频控 (HTTP 412)，请稍候再试", http_status=412)
            if resp.status_code != 200:
                raise BiliApiError(f"搜索接口状态异常 HTTP {resp.status_code}", http_status=resp.status_code)

            try:
                payload = resp.json()
            except ValueError as exc:
                raise BiliApiError("搜索返回非 JSON 数据") from exc

            code = payload.get("code")
            if code in (-403, -352) and attempt == 0:
                time.sleep(0.3)
                continue
            if code != 0:
                raise BiliApiError(f"搜索接口报错 ({code}): {payload.get('message', '')}", code=code)

            raw_results = (payload.get("data") or {}).get("result") or []
            videos: List[Dict[str, Any]] = []
            for raw in raw_results:
                if not isinstance(raw, dict):
                    continue
                bvid = (raw.get("bvid") or "").strip()
                title = clean_html_text(raw.get("title") or "")
                pic = normalize_https(raw.get("pic") or "")
                if not bvid or not title or not pic:
                    continue
                dur = parse_duration_text(raw.get("duration") or 0)
                mid = int(raw.get("mid") or 0)
                videos.append(
                    {
                        "bvid": bvid,
                        "aid": int(raw.get("aid") or raw.get("id") or 0),
                        "cid": 0,
                        "title": title,
                        "description": clean_html_text(raw.get("description") or ""),
                        "uri": f"https://www.bilibili.com/video/{bvid}",
                        "pic": pic,
                        "pic_thumb": make_webp_thumb(pic, "@672w_378h_1c.webp"),
                        "duration": dur,
                        "duration_str": format_duration(dur),
                        "pubdate": int(raw.get("pubdate") or raw.get("senddate") or 0),
                        "typename": (raw.get("typename") or "").strip(),
                        "tag": (raw.get("tag") or "").strip(),
                        "owner": {
                            "mid": mid,
                            "name": (raw.get("author") or "未知UP主").strip(),
                            "face": make_webp_thumb(raw.get("upic") or "", "@96w_96h_1c.webp"),
                            "space_url": f"https://space.bilibili.com/{mid}" if mid else "",
                        },
                        "stat": {
                            "view": parse_chinese_count(raw.get("play")),
                            "danmaku": parse_chinese_count(raw.get("video_review") or raw.get("danmaku")),
                            "like": parse_chinese_count(raw.get("like")),
                            "favorite": parse_chinese_count(raw.get("favorites")),
                        },
                        "rcmd_reason": "",
                        "is_followed": False,
                    }
                )
            return videos

        raise BiliApiError("搜索 WBI 签名重试失败")

    # ==================== AI Video Summary & Videoshot ====================

    def fetch_video_view(self, bvid: str) -> Dict[str, Any]:
        """Fetch basic video detail (/x/web-interface/view) to resolve cid, up_mid, desc, and full stats."""
        self.ensure_buvid()
        try:
            resp = self._session.get(
                "https://api.bilibili.com/x/web-interface/view",
                params={"bvid": bvid},
                headers=self._base_headers(),
                timeout=(5, 10),
            )
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise BiliApiError(f"获取视频详情失败: {exc}") from exc

        if payload.get("code") != 0:
            raise BiliApiError(f"获取视频详情失败 ({payload.get('code')}): {payload.get('message', '')}")
        return payload.get("data") or {}

    def fetch_video_summary(self, bvid: str, cid: int = 0, up_mid: int = 0) -> Dict[str, Any]:
        """Fetch Bilibili official AI Video Summary (/x/web-interface/view/conclusion/get) with LRU cache."""
        clean_bvid = (bvid or "").strip()
        if not clean_bvid or not clean_bvid.startswith("BV"):
            raise BiliApiError("无效的 BV 号")

        with self._lock:
            cached = self._summary_cache.get(clean_bvid)
            if cached is not None:
                self._summary_cache.move_to_end(clean_bvid)
                return dict(cached)

        view_data = self.fetch_video_view(clean_bvid)
        resolved_cid = int(cid or view_data.get("cid") or 0)
        owner = view_data.get("owner") or {}
        resolved_mid = int(up_mid or owner.get("mid") or 0)
        stat = view_data.get("stat") or {}

        result: Dict[str, Any] = {
            "ok": True,
            "bvid": clean_bvid,
            "aid": int(view_data.get("aid") or 0),
            "cid": resolved_cid,
            "title": (view_data.get("title") or "").strip(),
            "desc": (view_data.get("desc") or "").strip(),
            "tname": (view_data.get("tname") or "").strip(),
            "duration": int(view_data.get("duration") or 0),
            "owner": {
                "mid": resolved_mid,
                "name": (owner.get("name") or "").strip(),
                "face": make_webp_thumb(owner.get("face") or "", "@96w_96h_1c.webp"),
                "space_url": f"https://space.bilibili.com/{resolved_mid}" if resolved_mid else "",
            },
            "stat": {
                "view": int(stat.get("view") or 0),
                "like": int(stat.get("like") or 0),
                "coin": int(stat.get("coin") or 0),
                "favorite": int(stat.get("favorite") or 0),
                "danmaku": int(stat.get("danmaku") or 0),
                "reply": int(stat.get("reply") or 0),
            },
            "has_summary": False,
            "summary": "",
            "outline": [],
            "unavailable_reason": "",
        }

        if not resolved_cid or not resolved_mid:
            result["unavailable_reason"] = "未能解析视频 cid / UP 主信息，已展示视频简介"
            return result

        url = "https://api.bilibili.com/x/web-interface/view/conclusion/get"
        base_params = {
            "bvid": clean_bvid,
            "cid": str(resolved_cid),
            "up_mid": str(resolved_mid),
        }

        try:
            payload: Dict[str, Any] = {}
            for attempt in range(2):
                img_key, sub_key = self.get_wbi_keys(force_refresh=(attempt > 0))
                signed = enc_wbi(base_params, img_key, sub_key)
                resp = self._session.get(url, params=signed, headers=self._base_headers(), timeout=(5, 10))
                resp.raise_for_status()
                payload = resp.json()
                if payload.get("code") in (-403, -352) and attempt == 0:
                    continue
                break

            top_code = payload.get("code")
            if top_code == -101:
                result["unavailable_reason"] = "登录后即可查看 B 站官方 AI 视频摘要（当前已展示视频简介）"
            elif top_code != 0:
                result["unavailable_reason"] = f"AI 摘要接口返回异常 ({top_code})，已展示视频简介"
            else:
                data = payload.get("data") or {}
                d_code = int(data.get("code", -1))
                mr = data.get("model_result") or {}
                summary_text = (mr.get("summary") or "").strip()
                raw_outline = mr.get("outline") or []

                parsed_outline: List[Dict[str, Any]] = []
                for sec in raw_outline:
                    if not isinstance(sec, dict):
                        continue
                    sec_ts = int(sec.get("timestamp") or 0)
                    parts = []
                    for p in sec.get("part_outline") or []:
                        if not isinstance(p, dict):
                            continue
                        p_ts = int(p.get("timestamp") or 0)
                        content = (p.get("content") or "").strip()
                        if content:
                            parts.append(
                                {
                                    "timestamp": p_ts,
                                    "time_str": format_duration(p_ts),
                                    "content": content,
                                }
                            )
                    parsed_outline.append(
                        {
                            "title": (sec.get("title") or "").strip(),
                            "timestamp": sec_ts,
                            "time_str": format_duration(sec_ts),
                            "parts": parts,
                        }
                    )

                if d_code == 0 and (summary_text or parsed_outline):
                    result["has_summary"] = True
                    result["summary"] = summary_text
                    result["outline"] = parsed_outline
                elif d_code == 1:
                    result["unavailable_reason"] = "B 站暂未为该视频生成 AI 摘要（常见于纯音乐、无口播或刚发布的视频）"
                elif d_code == -1:
                    result["unavailable_reason"] = "该视频不支持 AI 摘要生成，已为您展示视频原简介"
                else:
                    result["unavailable_reason"] = "该视频暂无可用 AI 摘要，已为您展示视频原简介"
        except Exception as exc:
            result["unavailable_reason"] = f"请求 AI 摘要出错（{exc}），已为您展示视频简介"

        # Cache successful lookups (including "no summary available" so we don't spam)
        with self._lock:
            self._summary_cache[clean_bvid] = dict(result)
            while len(self._summary_cache) > 150:
                self._summary_cache.popitem(last=False)

        return result

    def fetch_videoshot(self, bvid: str) -> Dict[str, Any]:
        """Fetch storyboard sprite sheet metadata (/x/player/videoshot) with LRU cache."""
        clean_bvid = (bvid or "").strip()
        if not clean_bvid or not clean_bvid.startswith("BV"):
            raise BiliApiError("无效的 BV 号")

        with self._lock:
            cached = self._videoshot_cache.get(clean_bvid)
            if cached is not None:
                self._videoshot_cache.move_to_end(clean_bvid)
                return dict(cached)

        self.ensure_buvid()
        try:
            resp = self._session.get(
                "https://api.bilibili.com/x/player/videoshot",
                params={"bvid": clean_bvid, "index": "1"},
                headers=self._base_headers(),
                timeout=(5, 10),
            )
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise BiliApiError(f"获取预览雪碧图失败: {exc}") from exc

        data = payload.get("data") or {}
        images = [normalize_https(u) for u in (data.get("image") or []) if u]
        x_len = int(data.get("img_x_len") or 10)
        y_len = int(data.get("img_y_len") or 10)
        x_size = int(data.get("img_x_size") or 160)
        y_size = int(data.get("img_y_size") or 90)
        raw_index = data.get("index") or []
        index_list = [int(t) for t in raw_index if isinstance(t, (int, float))]

        max_frames = len(images) * x_len * y_len
        total_frames = min(len(index_list), max_frames) if index_list else max_frames

        result = {
            "ok": True,
            "bvid": clean_bvid,
            "available": bool(images and total_frames > 0),
            "images": images,
            "x_len": x_len,
            "y_len": y_len,
            "x_size": x_size,
            "y_size": y_size,
            "index": index_list[:total_frames],
            "total_frames": total_frames,
        }

        with self._lock:
            self._videoshot_cache[clean_bvid] = dict(result)
            while len(self._videoshot_cache) > 250:
                self._videoshot_cache.popitem(last=False)

        return result
