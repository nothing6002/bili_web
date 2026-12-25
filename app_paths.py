"""Centralized path management and automatic migration for local personal/sensitive data."""

from __future__ import annotations

import os
import shutil
from typing import List

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PRIVATE_DIR = os.path.abspath(
    os.environ.get("BILIFEED_DATA_DIR") or os.path.join(BASE_DIR, "private")
)

COOKIE_PATH = os.path.join(PRIVATE_DIR, "cookie.txt")
AUTH_STATE_PATH = os.path.join(PRIVATE_DIR, "auth_state.json")
USER_DATA_PATH = os.path.join(PRIVATE_DIR, "user_data.json")

_LEGACY_FILES = ("cookie.txt", "auth_state.json", "user_data.json")


def ensure_private_dir() -> str:
    """Create the private data directory if it does not exist."""
    os.makedirs(PRIVATE_DIR, exist_ok=True)
    return PRIVATE_DIR


def migrate_legacy_private_files() -> List[str]:
    """Move legacy root-level private files into `PRIVATE_DIR` safely without overwriting."""
    ensure_private_dir()
    migrated: List[str] = []
    for filename in _LEGACY_FILES:
        old_path = os.path.join(BASE_DIR, filename)
        new_path = os.path.join(PRIVATE_DIR, filename)
        if (
            os.path.isfile(old_path)
            and not os.path.exists(new_path)
            and os.path.abspath(old_path) != os.path.abspath(new_path)
        ):
            shutil.move(old_path, new_path)
            migrated.append(filename)
    return migrated
