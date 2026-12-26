"""Flask entry point for the upgraded Bilibili Recommendation Viewer.

Run with:
    python blibili_by_ai_newer.py
Then open http://127.0.0.1:5000 in your browser.
"""

from __future__ import annotations

import json
import os
import re
import socket
import threading
import webbrowser
from flask import Flask, Response, jsonify, make_response, redirect, render_template, request, stream_with_context, url_for

from access_gate import (
    GATE_COOKIE_NAME,
    REMOTE_TOKEN_TTL_SEC,
    SESSION_TTL_DAYS,
    SESSION_TTL_SEC,
    check_rate_limit,
    clear_failures,
    is_gate_enabled,
    make_token,
    record_failure,
    verify_password,
    verify_token,
)
from app_paths import AUTH_STATE_PATH, COOKIE_PATH, USER_DATA_PATH, migrate_legacy_private_files
from bili_client import BiliApiError, BiliClient
from discovery import DiscoveryEngine, TOPIC_POOLS
from feed_manager import FeedManager
from qr_svg import encode_qr_svg
from remote_hub import RemoteHub
from user_store import UserDataStore

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "Templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)
app.json.ensure_ascii = False
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

_migrated_files = migrate_legacy_private_files()
if _migrated_files:
    print(f"[Storage] 已将个人数据迁移至 private/: {', '.join(_migrated_files)}")

bili_client = BiliClient(cookie_path=COOKIE_PATH, auth_state_path=AUTH_STATE_PATH)
remote_hub = RemoteHub()
feed_manager = FeedManager(
    client=bili_client,
    pages_per_batch=3,
    ps=30,
    on_initial_ready=remote_hub.notify_feed_ready,
)
discovery_engine = DiscoveryEngine(client=bili_client)
user_store = UserDataStore(path=USER_DATA_PATH)

CLOUD_MODE = os.environ.get("BILIFEED_CLOUD_MODE", "0") in ("1", "true", "yes")
_bg_lock = threading.Lock()
_bg_started = False

_BVID_RE = re.compile(r"^BV[0-9A-Za-z]{6,20}$")
_ALLOWED_REMOTE_ACTIONS = {
    "up",
    "down",
    "left",
    "right",
    "open",
    "preview",
    "summary",
    "close",
    "next",
    "prev",
    "watch_later",
    "hide",
    "channel",
    "preview_prev",
    "preview_next",
    "scroll_top",
}


def _safe_next_url(raw: str) -> str:
    target = (raw or "").strip()
    if target.startswith("/") and not target.startswith("//"):
        return target
    return "/"


@app.before_request
def _enforce_access_gate():
    if not is_gate_enabled():
        return None
    if request.path in ("/login", "/logout", "/healthz", "/manifest.webmanifest", "/static/icon.svg"):
        return None

    # Seamless QR handoff for /remote?token=...
    if request.path == "/remote":
        qr_token = (request.args.get("token") or "").strip()
        if qr_token and verify_token(qr_token, "remote_qr"):
            resp = make_response(redirect(url_for("remote_page")))
            resp.set_cookie(
                GATE_COOKIE_NAME,
                make_token("session", SESSION_TTL_SEC),
                max_age=SESSION_TTL_SEC,
                httponly=True,
                samesite="Lax",
                secure=request.is_secure,
            )
            return resp

    if verify_token(request.cookies.get(GATE_COOKIE_NAME, ""), "session"):
        return None

    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "未通过门禁认证", "auth_required": True}), 401

    next_path = request.full_path.rstrip("?") if request.query_string else request.path
    return redirect(url_for("login_page", next=_safe_next_url(next_path)))


@app.route("/healthz", methods=["GET"])
def healthz():
    return jsonify({"ok": True, "cloud_mode": CLOUD_MODE})


@app.route("/manifest.webmanifest", methods=["GET"])
def web_manifest():
    return Response(
        json.dumps(
            {
                "name": "BiliFeed · B站推荐流",
                "short_name": "BiliFeed",
                "start_url": "/",
                "scope": "/",
                "display": "standalone",
                "background_color": "#0e1015",
                "theme_color": "#0e1015",
                "icons": [
                    {
                        "src": "/static/icon.svg",
                        "sizes": "any",
                        "type": "image/svg+xml",
                        "purpose": "any maskable",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        mimetype="application/manifest+json",
    )


@app.route("/login", methods=["GET", "POST"])
def login_page():
    if not is_gate_enabled():
        return redirect("/")
    next_url = _safe_next_url(request.values.get("next") or "/")
    if request.method == "GET":
        if verify_token(request.cookies.get(GATE_COOKIE_NAME, ""), "session"):
            return redirect(next_url)
        return render_template("login.html", error="", next_url=next_url, session_days=SESSION_TTL_DAYS)

    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(client_ip):
        return render_template(
            "login.html", error="尝试次数过多，请 10 分钟后再试", next_url=next_url, session_days=SESSION_TTL_DAYS
        ), 429

    pwd = request.form.get("password") or ""
    if not verify_password(pwd):
        record_failure(client_ip)
        return render_template(
            "login.html", error="访问密码错误，请重试", next_url=next_url, session_days=SESSION_TTL_DAYS
        ), 401

    clear_failures(client_ip)
    resp = make_response(redirect(next_url))
    resp.set_cookie(
        GATE_COOKIE_NAME,
        make_token("session", SESSION_TTL_SEC),
        max_age=SESSION_TTL_SEC,
        httponly=True,
        samesite="Lax",
        secure=request.is_secure,
    )
    return resp


@app.route("/logout", methods=["GET", "POST"])
def logout_page():
    resp = make_response(redirect("/login" if is_gate_enabled() else "/"))
    resp.delete_cookie(GATE_COOKIE_NAME)
    return resp


@app.route("/")
def index():
    asset_v = 0
    for rel in ("static/css/app.css", "static/js/app.js"):
        try:
            asset_v = max(asset_v, int(os.path.getmtime(os.path.join(BASE_DIR, rel))))
        except OSError:
            pass
    return render_template("index.html", asset_v=asset_v)


@app.route("/api/status", methods=["GET"])
def api_status():
    return jsonify(feed_manager.get_status())


@app.route("/api/feed/current", methods=["GET"])
def api_feed_current():
    wait = request.args.get("wait", "0") in ("1", "true", "yes")
    return jsonify(feed_manager.get_current(wait_timeout=4.0 if wait else 0.0))


@app.route("/api/feed/peek-next", methods=["GET"])
def api_feed_peek_next():
    return jsonify(feed_manager.peek_next())


@app.route("/api/feed/next", methods=["POST"])
def api_feed_next():
    result = feed_manager.next_batch()
    status_code = 200 if result.get("ok") else 503
    return jsonify(result), status_code


@app.route("/api/feed/prev", methods=["POST"])
def api_feed_prev():
    result = feed_manager.prev_batch()
    status_code = 200 if result.get("ok") else 400
    return jsonify(result), status_code


@app.route("/api/feed/preload", methods=["POST"])
def api_feed_preload():
    return jsonify(feed_manager.retry_if_needed())


@app.route("/api/settings", methods=["POST"])
def api_settings():
    body = request.get_json(silent=True) or {}
    pages = body.get("pages_per_batch")
    reset_seen = bool(body.get("reset_seen", False))
    try:
        pages_int = int(pages) if pages is not None else None
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "pages_per_batch 必须是 1 到 6 的整数"}), 400
    if reset_seen:
        discovery_engine.reset_seen()
    return jsonify(feed_manager.update_settings(pages_per_batch=pages_int, reset_seen=reset_seen))


@app.route("/api/auth/status", methods=["GET"])
def api_auth_status():
    live = request.args.get("live", "0") in ("1", "true", "yes")
    try:
        info = bili_client.check_auth(force=True) if live else bili_client.get_cached_auth_info()
        if not info.get("checked_at"):
            info = bili_client.check_auth(force=False)
        return jsonify({"ok": True, "auth": info})
    except BiliApiError as exc:
        return jsonify({"ok": False, "error": str(exc), "auth": bili_client.get_cached_auth_info()}), 502


@app.route("/api/auth/cookie", methods=["POST"])
def api_auth_cookie():
    body = request.get_json(silent=True) or {}
    raw_cookie = (body.get("cookie") or "").strip()
    refresh_token = (body.get("refresh_token") or "").strip()
    if not raw_cookie:
        return jsonify({"ok": False, "error": "请粘贴 Cookie 内容"}), 400
    try:
        auth = bili_client.update_cookie_string(raw_cookie, refresh_token=refresh_token)
        feed_manager.on_auth_changed()
        return jsonify({"ok": True, "auth": auth, "status": feed_manager.get_status()})
    except BiliApiError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/auth/refresh-check", methods=["POST"])
def api_auth_refresh_check():
    body = request.get_json(silent=True) or {}
    force = bool(body.get("force", True))
    res = bili_client.check_and_refresh_cookie(force=force)
    return jsonify(res), 200 if res.get("ok") else 400


@app.route("/api/auth/qr/generate", methods=["POST"])
def api_auth_qr_generate():
    try:
        data = bili_client.generate_qr_login()
        return jsonify({"ok": True, **data})
    except BiliApiError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.route("/api/auth/qr/poll", methods=["GET"])
def api_auth_qr_poll():
    qrcode_key = (request.args.get("qrcode_key") or "").strip()
    if not qrcode_key:
        return jsonify({"ok": False, "error": "缺少 qrcode_key"}), 400
    try:
        res = bili_client.poll_qr_login(qrcode_key)
        if res.get("status") == "success":
            feed_manager.on_auth_changed()
            res["app_status"] = feed_manager.get_status()
        return jsonify({"ok": True, **res})
    except BiliApiError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.route("/api/watch-later/sync", methods=["POST"])
def api_watch_later_sync():
    body = request.get_json(silent=True) or {}
    bvid = (body.get("bvid") or "").strip()
    if not bvid or not bvid.startswith("BV"):
        return jsonify({"ok": False, "error": "无效的 BV 号"}), 400
    try:
        res = bili_client.add_to_watch_later(bvid)
        return jsonify(res)
    except BiliApiError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), 400


@app.route("/api/watch-later/remove", methods=["POST"])
def api_watch_later_remove():
    body = request.get_json(silent=True) or {}
    bvid = (body.get("bvid") or "").strip()
    aid = body.get("aid") or 0
    try:
        res = bili_client.remove_from_watch_later(aid=int(aid or 0), bvid=bvid)
        return jsonify(res)
    except (BiliApiError, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


# ==================== Multi-Channel & Anti-Echo-Chamber Discovery ====================


@app.route("/api/channel/following", methods=["GET"])
def api_channel_following():
    offset = (request.args.get("offset") or "").strip()
    try:
        data = bili_client.fetch_following_videos(offset=offset)
        return jsonify({"ok": True, **data})
    except BiliApiError as exc:
        code = 401 if exc.code == -101 else 502
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), code


@app.route("/api/channel/popular", methods=["GET"])
def api_channel_popular():
    try:
        pn = max(1, int(request.args.get("pn", "1")))
        ps = max(10, min(50, int(request.args.get("ps", "24"))))
    except ValueError:
        return jsonify({"ok": False, "error": "无效的分页参数"}), 400
    try:
        data = bili_client.fetch_popular_videos(pn=pn, ps=ps)
        return jsonify({"ok": True, **data})
    except BiliApiError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.route("/api/channel/toview", methods=["GET"])
def api_channel_toview():
    try:
        data = bili_client.fetch_official_watch_later()
        return jsonify({"ok": True, **data})
    except BiliApiError as exc:
        code = 401 if exc.code == -101 else 502
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), code


@app.route("/api/channel/discovery", methods=["GET"])
def api_channel_discovery():
    track = (request.args.get("track") or "all").strip().lower()
    sort_mode = (request.args.get("sort") or "smart").strip().lower()
    custom_q = (request.args.get("q") or "").strip()
    try:
        days = int(request.args.get("days", "365"))
        min_duration = max(0, int(request.args.get("min_duration", "180")))
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        return jsonify({"ok": False, "error": "参数格式无效"}), 400

    try:
        data = discovery_engine.fetch_curated_batch(
            track=track,
            days=days,
            sort_mode=sort_mode,
            custom_keyword=custom_q,
            min_duration=min_duration,
            page=page,
        )
        return jsonify({"ok": True, **data})
    except (BiliApiError, RuntimeError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.route("/api/channel/discovery/reset", methods=["POST"])
def api_channel_discovery_reset():
    discovery_engine.reset_seen()
    return jsonify({"ok": True, "message": "已重置破茧探索去重记录"})


@app.route("/api/channel/discovery/meta", methods=["GET"])
def api_channel_discovery_meta():
    return jsonify(
        {
            "ok": True,
            "tracks": {
                k: {"label": v["label"], "short_label": v["short_label"], "topic_count": len(v["queries"])}
                for k, v in TOPIC_POOLS.items()
            },
        }
    )


# ==================== AI Video Summary & Storyboard Videoshot ====================


@app.route("/api/video/summary", methods=["GET"])
def api_video_summary():
    bvid = (request.args.get("bvid") or "").strip()
    try:
        cid = int(request.args.get("cid") or 0)
        up_mid = int(request.args.get("up_mid") or 0)
    except ValueError:
        cid, up_mid = 0, 0

    try:
        data = bili_client.fetch_video_summary(bvid=bvid, cid=cid, up_mid=up_mid)
        return jsonify(data)
    except BiliApiError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/video/videoshot", methods=["GET"])
def api_video_videoshot():
    bvid = (request.args.get("bvid") or "").strip()
    try:
        data = bili_client.fetch_videoshot(bvid=bvid)
        return jsonify(data)
    except BiliApiError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


# ==================== Cross-Browser Local User Data ====================


@app.route("/api/user-data", methods=["GET"])
def api_get_user_data():
    return jsonify({"ok": True, "data": user_store.get_all()})


@app.route("/api/user-data", methods=["POST"])
def api_save_user_data():
    body = request.get_json(silent=True) or {}
    merge = bool(body.get("merge", False))
    payload = body.get("data") if isinstance(body.get("data"), dict) else body
    saved = user_store.update(payload, merge=merge)
    return jsonify({"ok": True, "data": saved})


# ==================== Coordinate-Free LAN Mobile Remote (/remote) ====================


@app.route("/remote")
def remote_page():
    return render_template("remote.html")


@app.route("/api/remote/info", methods=["GET"])
def api_remote_info():
    lan_ip = _detect_lan_ip()
    host_header = request.host or ""
    is_local_host = host_header.startswith("127.0.0.1") or host_header.startswith("localhost")
    if is_local_host and lan_ip:
        port = host_header.rsplit(":", 1)[-1] if ":" in host_header else os.environ.get("PORT", "5000")
        origin = f"http://{lan_ip}:{port}"
    else:
        origin = f"{request.scheme}://{host_header}" if host_header else f"http://{lan_ip or '127.0.0.1'}:5000"

    remote_url = f"{origin}/remote"
    if is_gate_enabled():
        remote_url = f"{remote_url}?token={make_token('remote_qr', REMOTE_TOKEN_TTL_SEC)}"

    return jsonify(
        {
            "ok": True,
            "remote_url": remote_url,
            "lan_ip": lan_ip,
            "qr_svg": encode_qr_svg(remote_url),
            "state": remote_hub.get_state(),
        }
    )


@app.route("/api/remote/stream", methods=["GET"])
def api_remote_stream():
    role = (request.args.get("role") or "desktop").strip().lower()
    if role not in ("desktop", "remote"):
        role = "desktop"
    headers = {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    }
    return Response(stream_with_context(remote_hub.stream(role=role)), headers=headers)


@app.route("/api/remote/command", methods=["POST"])
def api_remote_command():
    body = request.get_json(silent=True) or {}
    action = (body.get("action") or "").strip().lower()
    value = body.get("value")
    if action not in _ALLOWED_REMOTE_ACTIONS:
        return jsonify({"ok": False, "error": f"不支持的遥控指令: {action}"}), 400
    res = remote_hub.send_command(action=action, value=value)
    return jsonify(res)


@app.route("/api/remote/state", methods=["POST"])
def api_remote_state():
    body = request.get_json(silent=True) or {}
    snapshot = remote_hub.update_desktop_state(body)
    return jsonify({"ok": True, "state": snapshot})


@app.route("/api/remote/open-bili", methods=["POST"])
def api_remote_open_bili():
    """Open a verified Bilibili video directly in the PC browser (bypasses popup blockers)."""
    if CLOUD_MODE:
        return (
            jsonify({"ok": False, "cloud_mode": True, "error": "云端模式下请使用站内预览或在电脑端直接点击打开"}),
            400,
        )
    body = request.get_json(silent=True) or {}
    bvid = (body.get("bvid") or "").strip()
    if not _BVID_RE.match(bvid):
        return jsonify({"ok": False, "error": "无效的 BV 号"}), 400
    url = f"https://www.bilibili.com/video/{bvid}"
    try:
        webbrowser.open(url, new=2)
        return jsonify({"ok": True, "url": url})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"打开浏览器失败: {exc}"}), 500


def _start_cookie_refresh_daemon() -> None:
    """Silently check cookie/info on startup and every 12h if kept running."""
    stop_event = threading.Event()

    def worker() -> None:
        # Check once shortly after startup (respects 12h interval via auth_state.json)
        try:
            res = bili_client.check_and_refresh_cookie(force=False)
            if res.get("refreshed"):
                print(f"[Auth] 启动自动续期完成: {res.get('message')}")
            elif res.get("expired"):
                print(f"[Auth] {res.get('message')}")
        except Exception as exc:
            print(f"[Auth] 自动续期检测异常: {exc}")

        while not stop_event.wait(12 * 3600):
            try:
                res = bili_client.check_and_refresh_cookie(force=False)
                if res.get("refreshed"):
                    print(f"[Auth] 定时自动续期完成: {res.get('message')}")
            except Exception as exc:
                print(f"[Auth] 定时续期检测异常: {exc}")

    threading.Thread(target=worker, name="bili-cookie-refresh", daemon=True).start()


def _detect_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return ""


def init_background_services() -> None:
    """Idempotently start cookie auto-refresh daemon and initial feed preload once per process."""
    global _bg_started
    with _bg_lock:
        if _bg_started:
            return
        _bg_started = True
    _start_cookie_refresh_daemon()
    feed_manager.start_initial_preload()


def main() -> None:
    init_background_services()

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    lan_ip = _detect_lan_ip()

    print("=" * 64)
    print(f"BiliFeed 服务已启动 (本机): http://127.0.0.1:{port}")
    if lan_ip:
        print(f"局域网访问 (手机/平板同WiFi): http://{lan_ip}:{port}")
        print(f"手机免坐标遥控器 (同WiFi):   http://{lan_ip}:{port}/remote")
    print("快捷键: 1-5 切频道 | 方向键移动 | Enter 打开 | Space/P 预览 | I AI速览 | Alt+M 下一批")
    print("=" * 64)

    app.run(host=host, port=port, debug=debug, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
