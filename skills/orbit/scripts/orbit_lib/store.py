"""Crash-safe JSON ledger storage and 1-to-1 session key resolution."""

from __future__ import annotations

import contextlib
import datetime as dt
import importlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, TypeVar

_fcntl: Any
try:
    _fcntl = importlib.import_module("fcntl")
except ImportError:  # pragma: no cover - Windows fallback
    _fcntl = None

_msvcrt: Any
try:
    _msvcrt = importlib.import_module("msvcrt")
except ImportError:
    _msvcrt = None

_T = TypeVar("_T")


class LockedJsonStore:
    """Crash-safe atomic JSON dictionary store with POSIX flock serialization."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_path = self.path.with_suffix(self.path.suffix + ".lock")

    def _with_lock(self, fn: Callable[[], _T]) -> _T:
        with open(self._lock_path, "a+", encoding="utf-8") as lock_file:
            if _fcntl is not None:
                _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_EX)
                try:
                    return fn()
                finally:
                    _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_UN)
            if _msvcrt is not None:  # pragma: no cover - Windows file lock
                lock_file.seek(0, os.SEEK_END)
                if lock_file.tell() == 0:
                    lock_file.write("0")
                    lock_file.flush()
                lock_file.seek(0)
                fd = lock_file.fileno()
                locked = False
                deadline = time.monotonic() + 10.0
                while True:
                    try:
                        _msvcrt.locking(fd, _msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            break
                        time.sleep(0.05)
                try:
                    return fn()
                finally:
                    if locked:
                        with contextlib.suppress(OSError):
                            lock_file.seek(0)
                            _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
            return fn()

    def _read_unlocked(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_unlocked(self, data: Dict[str, Any]) -> None:
        fd, tmp_name = tempfile.mkstemp(dir=str(self.path.parent), prefix=f".{self.path.stem}_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                json.dump(data, tmp_file, indent=2, ensure_ascii=False, sort_keys=True)
                tmp_file.write("\n")
            for attempt in range(5):
                try:
                    os.replace(tmp_name, self.path)
                    break
                except PermissionError:  # pragma: no cover - transient Windows AV/reader lock
                    if attempt == 4:
                        raise
                    time.sleep(0.02 * (attempt + 1))
        finally:
            if os.path.exists(tmp_name):
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        """Return a stored session/config entry by key, or None."""

        def _op() -> Optional[Dict[str, Any]]:
            val = self._read_unlocked().get(key)
            return dict(val) if isinstance(val, dict) else None

        return self._with_lock(_op)

    def upsert(self, key: str, record: Dict[str, Any]) -> Dict[str, Any]:
        """Merge record fields into key atomically and stamp updated_at."""

        def _op() -> Dict[str, Any]:
            all_data = self._read_unlocked()
            existing = all_data.get(key)
            base = existing if isinstance(existing, dict) else {}
            merged = {**base, **record, "updated_at": dt.datetime.now(dt.timezone.utc).isoformat()}
            all_data[key] = merged
            self._write_unlocked(all_data)
            return merged

        return self._with_lock(_op)

    def delete(self, key: str) -> bool:
        """Delete key from store if present; return True if removed."""

        def _op() -> bool:
            all_data = self._read_unlocked()
            if key in all_data:
                del all_data[key]
                self._write_unlocked(all_data)
                return True
            return False

        return self._with_lock(_op)

    def list_all(self) -> Dict[str, Any]:
        """Return a shallow copy of all stored entries."""
        return self._with_lock(self._read_unlocked)


def resolve_session_key(
    explicit_session: Optional[str],
    repo_name: str,
    branch: str,
) -> str:
    """Resolve 1-to-1 session key (explicit > env conversationId > repo:branch)."""
    if explicit_session:
        return explicit_session
    env_conv = os.environ.get("ORBIT_CONVERSATION_ID") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
    if env_conv:
        return f"conv:{env_conv}"
    return f"{repo_name}:{branch}"


def safe_slug(session_key: str) -> str:
    """Convert session key into a filesystem-safe directory slug."""
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", session_key).strip("_")[:80] or "default"
