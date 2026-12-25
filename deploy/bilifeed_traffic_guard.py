#!/usr/bin/env python3
"""System-level daily outbound NIC traffic hard circuit-breaker for BiliFeed.

Tracks real Linux kernel tx_bytes per UTC+8 calendar day, stops Caddy & BiliFeed
if daily outbound traffic exceeds `BILIFEED_DAILY_TX_LIMIT_GB` (default 3.0 GiB),
and automatically resets & recovers services at 00:00 Beijing time (UTC+8).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
import sys
from typing import Any, Dict, List

STATE_FILE = "/var/lib/bilifeed/traffic_state.json"
ENV_FILE = "/etc/bilifeed.env"
CST = timezone(timedelta(hours=8))
DEFAULT_LIMIT_GB = 3.0
SERVICES_STOP = ["caddy", "bilifeed"]
SERVICES_START = ["bilifeed", "caddy"]


def _read_limit_gb() -> float:
    raw = (os.environ.get("BILIFEED_DAILY_TX_LIMIT_GB") or "").strip()
    if not raw and os.path.isfile(ENV_FILE):
        try:
            with open(ENV_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    if k.strip() == "BILIFEED_DAILY_TX_LIMIT_GB":
                        raw = v.strip().strip('"').strip("'")
                        break
        except OSError:
            pass
    try:
        val = float(raw) if raw else DEFAULT_LIMIT_GB
        return max(0.05, val)
    except ValueError:
        return DEFAULT_LIMIT_GB


def _detect_primary_iface() -> str:
    env_iface = (os.environ.get("BILIFEED_NET_IFACE") or "").strip()
    if env_iface:
        return env_iface

    try:
        proc = subprocess.run(
            ["ip", "route", "show", "default"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        parts = proc.stdout.split()
        if "dev" in parts:
            idx = parts.index("dev")
            if idx + 1 < len(parts):
                return parts[idx + 1]
    except Exception:
        pass

    try:
        for name in sorted(os.listdir("/sys/class/net")):
            if name != "lo":
                return name
    except OSError:
        pass
    return "eth0"


def _read_tx_bytes(iface: str) -> int:
    path = f"/sys/class/net/{iface}/statistics/tx_bytes"
    with open(path, "r", encoding="utf-8") as f:
        return int(f.read().strip())


def _load_state() -> Dict[str, Any]:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _save_state(state: Dict[str, Any]) -> None:
    parent = os.path.dirname(os.path.abspath(STATE_FILE))
    os.makedirs(parent, exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


def _any_service_active(services: List[str]) -> bool:
    for svc in services:
        try:
            proc = subprocess.run(
                ["systemctl", "is-active", "--quiet", svc],
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                return True
        except Exception:
            pass
    return False


def _systemctl(action: str, services: List[str]) -> None:
    subprocess.run(["systemctl", action, *services], check=False, timeout=20)


def _now_cst() -> datetime:
    return datetime.now(CST)


def _compute_updated_state(
    existing: Dict[str, Any],
    today: str,
    now_str: str,
    iface: str,
    cur_tx: int,
    limit_bytes: int,
) -> Dict[str, Any]:
    if not existing or "last_raw_tx" not in existing:
        return {
            "date": today,
            "iface": iface,
            "last_raw_tx": cur_tx,
            "daily_tx_bytes": 0,
            "limit_bytes": limit_bytes,
            "tripped": False,
            "tripped_at": "",
            "recovered_from_trip": False,
            "updated_at": now_str,
        }

    prev_date = existing.get("date")
    if prev_date != today:
        return {
            "date": today,
            "iface": iface,
            "last_raw_tx": cur_tx,
            "daily_tx_bytes": 0,
            "limit_bytes": limit_bytes,
            "tripped": False,
            "tripped_at": "",
            "recovered_from_trip": bool(existing.get("tripped")),
            "updated_at": now_str,
        }

    last_raw = int(existing.get("last_raw_tx") or 0)
    daily_tx = int(existing.get("daily_tx_bytes") or 0)
    if existing.get("iface") == iface:
        delta = (cur_tx - last_raw) if cur_tx >= last_raw else cur_tx
    else:
        delta = 0

    daily_tx += max(0, delta)
    return {
        "date": today,
        "iface": iface,
        "last_raw_tx": cur_tx,
        "daily_tx_bytes": daily_tx,
        "limit_bytes": limit_bytes,
        "tripped": bool(existing.get("tripped")),
        "tripped_at": existing.get("tripped_at") or "",
        "recovered_from_trip": False,
        "updated_at": now_str,
    }


def run_check(dry_run: bool = False) -> Dict[str, Any]:
    now = _now_cst()
    today = now.strftime("%Y-%m-%d")
    now_str = now.strftime("%Y-%m-%d %H:%M:%S CST")
    iface = _detect_primary_iface()
    cur_tx = _read_tx_bytes(iface)
    limit_gb = _read_limit_gb()
    limit_bytes = int(limit_gb * 1024 * 1024 * 1024)

    existing = _load_state()
    state = _compute_updated_state(existing, today, now_str, iface, cur_tx, limit_bytes)

    if state.pop("recovered_from_trip", False):
        print(f"[TrafficGuard] New day {today}: resetting daily quota and restarting services.")
        if not dry_run:
            _systemctl("start", SERVICES_START)

    if state["daily_tx_bytes"] >= limit_bytes:
        if not state["tripped"]:
            state["tripped"] = True
            state["tripped_at"] = now_str
            used_gb = state["daily_tx_bytes"] / (1024 ** 3)
            print(
                f"[TrafficGuard] TRIPPED at {now_str}: {used_gb:.3f} GiB >= {limit_gb:.2f} GiB. "
                f"Stopping {', '.join(SERVICES_STOP)}."
            )
            if not dry_run:
                _systemctl("stop", SERVICES_STOP)
        elif not dry_run and _any_service_active(SERVICES_STOP):
            print(f"[TrafficGuard] Quota already tripped today ({today}); ensuring services stay stopped.")
            _systemctl("stop", SERVICES_STOP)

    _save_state(state)
    return state


def show_status() -> None:
    now = _now_cst()
    today = now.strftime("%Y-%m-%d")
    now_str = now.strftime("%Y-%m-%d %H:%M:%S CST")
    iface = _detect_primary_iface()
    cur_tx = _read_tx_bytes(iface)
    limit_gb = _read_limit_gb()
    limit_bytes = int(limit_gb * 1024 * 1024 * 1024)

    existing = _load_state()
    state = _compute_updated_state(existing, today, now_str, iface, cur_tx, limit_bytes)

    used_bytes = state["daily_tx_bytes"]
    used_mb = used_bytes / (1024 ** 2)
    used_gb = used_bytes / (1024 ** 3)
    pct = (used_bytes / limit_bytes * 100.0) if limit_bytes > 0 else 0.0

    svc_states = {}
    for svc in SERVICES_START:
        proc = subprocess.run(["systemctl", "is-active", svc], capture_output=True, text=True, check=False)
        svc_states[svc] = (proc.stdout or proc.stderr or "unknown").strip()

    print(f"Date (CST):  {state['date']}")
    print(f"Interface:   {iface}")
    print(f"Used Today:  {used_mb:.2f} MiB ({used_gb:.3f} / {limit_gb:.2f} GiB, {pct:.1f}%)")
    print(f"Tripped:     {state['tripped']}" + (f" (at {state['tripped_at']})" if state["tripped_at"] else ""))
    print(f"Services:    bilifeed={svc_states['bilifeed']}, caddy={svc_states['caddy']}")


def reset_quota() -> None:
    now = _now_cst()
    today = now.strftime("%Y-%m-%d")
    now_str = now.strftime("%Y-%m-%d %H:%M:%S CST")
    iface = _detect_primary_iface()
    cur_tx = _read_tx_bytes(iface)
    limit_gb = _read_limit_gb()
    limit_bytes = int(limit_gb * 1024 * 1024 * 1024)

    state = {
        "date": today,
        "iface": iface,
        "last_raw_tx": cur_tx,
        "daily_tx_bytes": 0,
        "limit_bytes": limit_bytes,
        "tripped": False,
        "tripped_at": "",
        "updated_at": now_str,
    }
    _save_state(state)
    _systemctl("start", SERVICES_START)
    print(f"[TrafficGuard] Quota reset for {today} ({iface}); started {', '.join(SERVICES_START)}.")


def main() -> int:
    parser = argparse.ArgumentParser(description="BiliFeed daily NIC outbound traffic circuit-breaker")
    parser.add_argument("--status", action="store_true", help="Show today's outbound traffic & service status")
    parser.add_argument("--reset", action="store_true", help="Reset today's counter and restart services")
    args = parser.parse_args()

    if args.status:
        show_status()
        return 0
    if args.reset:
        reset_quota()
        return 0

    run_check()
    return 0


if __name__ == "__main__":
    sys.exit(main())
