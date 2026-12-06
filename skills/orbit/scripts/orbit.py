#!/usr/bin/env python3
"""Orbit: Zero-dependency closed-loop bridge between Antigravity (agy) and Gemini Web (Chat & Task).

Key guarantees:
- Pure Python 3.9+ standard library (RFC 6455 WebSocket + proxy-bypassing CDP HTTP client).
- Strict 1-to-1 session mapping prioritizing Antigravity conversationId (with repo:branch fallback).
- 4-state autonomy contract: PASS_DONE (0), PASS_CONTINUE (20), NEEDS_REVISION (10), NEEDS_HUMAN_DECISION (14).
- Zero forced git push: supports --context diff, --context upload (CDP DOM.setFileInputFiles), and --context github.
- Pre-flight secret & sensitive-path scanner, --dry-run preview, anti-spin fingerprint guard, and Markdown audit logs.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import fnmatch
import hashlib
import json
import os
import platform
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

EXIT_PASS_DONE = 0
EXIT_CDP_ERROR = 2
EXIT_NEEDS_REVISION = 10
EXIT_MAX_ROUNDS = 11
EXIT_NEEDS_USER_ACTION = 12
EXIT_VERDICT_UNKNOWN = 13
EXIT_NEEDS_HUMAN_DECISION = 14
EXIT_SECRET_BLOCKED = 15
EXIT_NO_CHANGES = 16
EXIT_PASS_CONTINUE = 20

TERMINAL_VERDICTS = {
    "PASS_DONE",
    "NEEDS_HUMAN_DECISION",
    "MAX_ROUNDS",
    "NEEDS_USER_ACTION",
    "VERDICT_UNKNOWN",
    "UNKNOWN",
}

DEFAULT_CDP_PORT = 9222
GEMINI_APP_URL = "https://gemini.google.com/app"
THREAD_URL_RE = re.compile(r"^https://gemini\.google\.com/app/([a-zA-Z0-9_-]{8,})(?:[/?#].*)?$")

# Always bypass HTTP_PROXY / HTTPS_PROXY / ALL_PROXY when talking to local 127.0.0.1 CDP
NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
PROMPTS_DIR = SKILL_DIR / "assets" / "prompts"

DEFAULT_SENSITIVE_GLOBS = [
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.secret",
    "*.keystore",
    "*.jks",
    "*id_rsa*",
    "*id_ed25519*",
    "keys/*",
    "*/keys/*",
    "*credentials*.json",
    "*secrets.json",
    "*secrets.yaml",
    "*secrets.yml",
    "*secrets.toml",
]

SECRET_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("PEM Private Key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PGP |DSA )?PRIVATE KEY-----")),
    ("Google API Key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("OpenAI / Standard Secret Key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{24,}\b")),
    ("Anthropic API Key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{24,}\b")),
    ("GitHub Token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("AWS Access Key ID", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{20,}\b")),
    (
        "Generic Secret Assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?secret|secret[_-]?key|private[_-]?key|access[_-]?token|mnemonic)\s*[:=]\s*['\"][A-Za-z0-9+/=_\-]{20,}['\"]"
        ),
    ),
]

DEFAULT_SELECTORS: Dict[str, Any] = {
    "composer": [
        'rich-textarea div.ql-editor[contenteditable="true"]',
        'div.ql-editor.textarea[contenteditable="true"]',
        'div[role="textbox"][contenteditable="true"]',
        'div[contenteditable="true"][aria-label*="prompt" i]',
        'div[contenteditable="true"]',
    ],
    "send_button": [
        "button.send-button",
        'button[data-testid="send-button"]',
        'button[aria-label*="Send" i]',
        'button[aria-label*="发送"]',
        'button[aria-label*="傳送"]',
        'button[aria-label*="送信"]',
    ],
    "stop_button": [
        'button[aria-label*="Stop" i]',
        'button[aria-label*="停止"]',
        'button[aria-label*="回答を停止"]',
        'button[data-testid="stop-button"]',
    ],
    "progress_indicators": [
        "mat-progress-bar",
        "mat-spinner",
        '[role="progressbar"]',
        ".thinking-progress",
        '[data-test-id*="progress" i]',
    ],
    "response_containers": [
        "model-response message-content",
        "model-response .model-response-text",
        '[data-message-author-role="model"] message-content',
        '[data-message-author-role="model"]',
        "model-response",
        "message-content",
    ],
    "thought_containers": [
        "model-thoughts",
        ".thought-container",
        '[data-test-id*="thought" i]',
        ".thoughts-wrapper",
    ],
    "upload_menu_triggers": [
        'button[aria-label*="Upload" i]',
        'button[aria-label*="Add files" i]',
        'button[aria-label*="上传"]',
        'button[aria-label*="アップロード"]',
    ],
    "upload_menu_items": [
        "Upload files",
        "Upload file",
        "上传文件",
        "ファイルをアップロード",
    ],
    "model_selector": [
        '[data-test-id="bard-mode-menu-button"]',
        'button[data-test-id*="model" i]',
        "button.logo-pill-btn",
        'button[aria-label*="model" i]',
        'button[aria-label*="模型"]',
        'button[aria-label*="模式选择器"]',
    ],
    "model_menu_items": [
        'button[role="menuitem"]',
        'button[role="menuitemradio"]',
        '[role="menuitem"]',
        '[role="menuitemradio"]',
        '[role="option"]',
        ".mat-mdc-menu-item",
        ".cdk-overlay-pane button",
    ],
    "task_toggle_keywords": ["Task", "Tasks", "任务", "タスク"],
    "chat_toggle_keywords": ["Chat", "对话", "對話", "聊天", "チャット"],
    "approval_keywords": [
        "Allow once",
        "Always allow",
        "Approve",
        "Confirm and continue",
        "Take over browser",
        "始终允许",
        "允许一次",
        "确认并继续",
        "接管浏览器",
        "常に許可",
        "今回のみ許可",
    ],
    "error_banners": [
        "Something went wrong",
        "reached your usage limit",
        "You've reached your limit",
        "try again later",
        "出了点问题",
        "已达到使用上限",
        "問題が発生しました",
    ],
}


class CDPError(RuntimeError):
    """Raised when Chrome DevTools Protocol communication fails."""


def _ensure_utf8_stdio() -> None:
    """Reconfigure stdout/stderr to UTF-8 on Windows cp1252 consoles."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _is_path_within(child: Path, parent: Path) -> bool:
    try:
        return child == parent or child.is_relative_to(parent)
    except AttributeError:  # pragma: no cover - Python <3.9 safety fallback
        c_str = str(child)
        p_str = str(parent).rstrip("/\\")
        return c_str == p_str or c_str.startswith(p_str + os.sep)


def default_data_dir() -> Path:
    env_dir = os.environ.get("ORBIT_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".local" / "share" / "agy-orbit"


class WebSocketConnection:
    """Pure-stdlib RFC 6455 WebSocket client bypassing HTTP proxies on local sockets."""

    def __init__(self, ws_url: str, timeout: float = 30.0) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        if parsed.scheme != "ws":
            raise CDPError(f"Only ws:// local CDP endpoints are supported, got: {ws_url}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._handshake(host, port, path)

    def _handshake(self, host: str, port: int, path: str) -> None:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(request.encode("ascii"))

        header_bytes = b""
        while b"\r\n\r\n" not in header_bytes:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise CDPError("EOF during WebSocket HTTP upgrade handshake")
            header_bytes += chunk

        header_text, leftover = header_bytes.split(b"\r\n\r\n", 1)
        self._buffer = bytearray(leftover)
        status_line = header_text.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
        if "101" not in status_line:
            raise CDPError(f"WebSocket upgrade rejected: {status_line}")

        expected_accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept.lower() not in header_text.decode("latin1", errors="replace").lower():
            raise CDPError("Invalid Sec-WebSocket-Accept header from CDP server")

    def _read_exact(self, n: int) -> bytes:
        while len(self._buffer) < n:
            try:
                chunk = self._sock.recv(max(4096, n - len(self._buffer)))
            except socket.timeout:
                raise
            if not chunk:
                raise CDPError("WebSocket connection closed unexpectedly")
            self._buffer.extend(chunk)
        out = bytes(self._buffer[:n])
        del self._buffer[:n]
        return out

    def set_timeout(self, timeout: Optional[float]) -> None:
        self._sock.settimeout(timeout)

    def get_timeout(self) -> Optional[float]:
        return self._sock.gettimeout()

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask_key = os.urandom(4)
        header = bytearray([0x81])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _send_control(self, opcode: int, payload: bytes = b"") -> None:
        mask_key = os.urandom(4)
        header = bytearray([0x80 | (opcode & 0x0F), 0x80 | min(len(payload), 125)])
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload[:125]))
        self._sock.sendall(bytes(header) + masked)

    def recv_text(self) -> str:
        fragments: List[bytes] = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", self._read_exact(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._read_exact(8))
            mask_key = self._read_exact(4) if masked else b""
            payload = self._read_exact(length)
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:
                raise CDPError("CDP WebSocket closed by browser")
            if opcode == 0x9:
                self._send_control(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x0):
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", errors="replace")

    def close(self) -> None:
        try:
            self._send_control(0x8)
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass


class CDPSession:
    """JSON-RPC session over a Chrome DevTools WebSocket."""

    def __init__(self, ws_url: str, timeout: float = 30.0) -> None:
        self._ws = WebSocketConnection(ws_url, timeout=timeout)
        self._next_id = 1
        self._events: List[Dict[str, Any]] = []

    def _push_event(self, data: Dict[str, Any]) -> None:
        self._events.append(data)
        if len(self._events) > 200:
            self._events = self._events[-200:]

    def call(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        message: Dict[str, Any] = {"id": req_id, "method": method}
        if params:
            message["params"] = params
        self._ws.send_text(json.dumps(message))

        while True:
            raw = self._ws.recv_text()
            data = json.loads(raw)
            if "method" in data and "id" not in data:
                self._push_event(data)
                continue
            if data.get("id") == req_id:
                if "error" in data:
                    raise CDPError(f"CDP {method} error: {data['error']}")
                return data.get("result", {})

    def wait_for_event(self, method: str, timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        for idx, ev in enumerate(self._events):
            if ev.get("method") == method:
                self._events.pop(idx)
                return ev.get("params", {})

        deadline = time.monotonic() + timeout
        orig_timeout = self._ws.get_timeout()
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._ws.set_timeout(min(remaining, 0.5))
                try:
                    raw = self._ws.recv_text()
                except socket.timeout:
                    continue
                data = json.loads(raw)
                if "method" in data and "id" not in data:
                    if data.get("method") == method:
                        return data.get("params", {})
                    self._push_event(data)
        finally:
            self._ws.set_timeout(orig_timeout)

    def eval_js(self, expression: str) -> Any:
        res = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        if "exceptionDetails" in res:
            details = res["exceptionDetails"]
            raise CDPError(f"JS evaluation exception: {details.get('text', details)}")
        return res.get("result", {}).get("value")

    def close(self) -> None:
        self._ws.close()

    def __enter__(self) -> "CDPSession":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def cdp_http_json(port: int, path: str, method: str = "GET", timeout: float = 5.0) -> Any:
    """Perform a direct local HTTP call to 127.0.0.1 bypassing all environment/system proxies."""
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, method=method)
    try:
        with NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return json.loads(body) if body.strip() else {}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        raise CDPError(f"Unable to reach Chrome CDP at {url} (direct, proxy bypassed): {exc}") from exc


def find_chrome_binary() -> Optional[str]:
    env_bin = os.environ.get("ORBIT_CHROME_BIN") or os.environ.get("GEMINI_REVIEW_CHROME_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin

    sys_name = platform.system()
    candidates: List[str] = []
    if sys_name == "Darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    elif sys_name == "Linux":
        candidates = [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/brave-browser",
        ]
    elif sys_name == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        prog_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        candidates = [
            os.path.join(prog, r"Google\Chrome\Application\chrome.exe"),
            os.path.join(prog_x86, r"Google\Chrome\Application\chrome.exe"),
            os.path.join(local_app, r"Google\Chrome\Application\chrome.exe"),
            os.path.join(prog, r"Microsoft\Edge\Application\msedge.exe"),
        ]
    for path in candidates:
        if path and Path(path).exists():
            return path
    return None


def ensure_reviewer_browser(port: int, profile_dir: Path, auto_launch: bool = True) -> Dict[str, Any]:
    try:
        return cdp_http_json(port, "/json/version", timeout=2.0)
    except CDPError:
        if not auto_launch:
            raise

    chrome_bin = find_chrome_binary()
    if not chrome_bin:
        raise CDPError(
            f"Port {port} is not listening and no Chrome/Brave/Edge binary was found. "
            "Set ORBIT_CHROME_BIN or start Chrome with --remote-debugging-port."
        )

    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        chrome_bin,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        GEMINI_APP_URL,
    ]
    popen_kwargs: Dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if platform.system() == "Windows":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    subprocess.Popen(cmd, **popen_kwargs)

    deadline = time.monotonic() + 15.0
    last_err: Optional[Exception] = None
    while time.monotonic() < deadline:
        time.sleep(0.4)
        try:
            return cdp_http_json(port, "/json/version", timeout=2.0)
        except CDPError as exc:
            last_err = exc
    raise CDPError(f"Launched Chrome, but CDP port {port} did not become ready: {last_err}")


def normalize_github_url(raw_url: str) -> str:
    cleaned = raw_url.strip()
    if not cleaned:
        return ""
    ssh_match = re.match(r"^git@([^:]+):(.+?)(?:\.git)?$", cleaned)
    if ssh_match:
        host, repo_path = ssh_match.groups()
        return f"https://{host}/{repo_path}"
    ssh_proto = re.match(r"^ssh://git@([^/]+)/(.+?)(?:\.git)?$", cleaned)
    if ssh_proto:
        host, repo_path = ssh_proto.groups()
        return f"https://{host}/{repo_path}"
    if cleaned.startswith(("http://", "https://")) and cleaned.endswith(".git"):
        return cleaned[:-4]
    return cleaned


def run_git(args: List[str], cwd: Optional[Path] = None) -> str:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd) if cwd else None,
            check=True,
            capture_output=True,
            text=True,
        )
        return res.stdout.strip()
    except Exception:
        return ""


def collect_git_snapshot(cwd: Optional[Path] = None) -> Dict[str, Any]:
    base_dir = (cwd or Path.cwd()).resolve()
    top = run_git(["rev-parse", "--show-toplevel"], cwd=base_dir)
    if not top:
        return {
            "is_git": False,
            "root": base_dir,
            "repo_name": base_dir.name or "workspace",
            "repo_url": "",
            "branch": "HEAD",
            "commit": "UNCOMMITTED",
            "status_short": "",
            "diff_stat": "",
            "diff_patch": "",
            "changed_files": [],
            "diff_hash": "non-git",
            "fingerprint": "non-git",
        }

    root_path = Path(top).resolve()
    remote = normalize_github_url(run_git(["remote", "get-url", "origin"], cwd=root_path))
    branch = run_git(["branch", "--show-current"], cwd=root_path) or "HEAD"
    commit = run_git(["rev-parse", "--short", "HEAD"], cwd=root_path) or "UNCOMMITTED"
    repo_name = root_path.name if top else (remote.rstrip("/").split("/")[-1] if remote else "workspace")

    status_short = run_git(["status", "--short"], cwd=root_path)
    diff_stat = run_git(["diff", "HEAD", "--stat"], cwd=root_path) or run_git(["diff", "--stat"], cwd=root_path)
    diff_patch = run_git(["diff", "HEAD"], cwd=root_path) or run_git(["diff"], cwd=root_path)
    if not diff_patch and commit != "UNCOMMITTED":
        # Working tree is clean (e.g. local agent already committed): capture latest commit diff
        diff_stat = run_git(["show", "--stat", "--format=", "HEAD"], cwd=root_path)
        diff_patch = run_git(["show", "--format=", "HEAD"], cwd=root_path)

    changed_files: List[str] = []
    tracked_names = run_git(["diff", "--name-only", "HEAD"], cwd=root_path) or run_git(
        ["show", "--name-only", "--format=", "HEAD"], cwd=root_path
    )
    for line in tracked_names.splitlines():
        if line.strip():
            changed_files.append(line.strip())

    untracked_raw = run_git(["ls-files", "--others", "--exclude-standard"], cwd=root_path)
    untracked_hasher = hashlib.sha256()
    untracked_diffs: List[str] = []
    untracked_diff_budget = 65536
    for rel in untracked_raw.splitlines()[:50]:
        rel_clean = rel.strip().strip('"')
        if not rel_clean:
            continue
        if rel_clean not in changed_files:
            changed_files.append(rel_clean)
        file_path = root_path / rel_clean
        if not file_path.is_file():
            continue
        try:
            raw_bytes = file_path.read_bytes()[:65536]
        except OSError:
            continue
        untracked_hasher.update(f"{rel_clean}\0".encode("utf-8", errors="replace"))
        untracked_hasher.update(raw_bytes)
        if b"\x00" not in raw_bytes[:4096] and untracked_diff_budget > 0:
            text_chunk = raw_bytes[:32768].decode("utf-8", errors="replace")
            if len(text_chunk) > untracked_diff_budget:
                text_chunk = text_chunk[:untracked_diff_budget]
            untracked_diff_budget -= len(text_chunk)
            text_lines = text_chunk.splitlines()
            body = "\n".join(f"+{ln}" for ln in text_lines)
            untracked_diffs.append(
                f"diff --git a/{rel_clean} b/{rel_clean}\n"
                f"new file mode 100644\n"
                f"--- /dev/null\n"
                f"+++ b/{rel_clean}\n"
                f"@@ -0,0 +1,{len(text_lines)} @@\n"
                f"{body}"
            )

    if untracked_diffs:
        joined_untracked = "\n".join(untracked_diffs)
        diff_patch = f"{diff_patch}\n{joined_untracked}".strip() if diff_patch else joined_untracked
        if not diff_stat:
            diff_stat = f"{len(untracked_diffs)} untracked file(s)"

    for line in status_short.splitlines():
        parts = line.strip().split(maxsplit=1)
        if len(parts) == 2 and parts[1].strip('"') not in changed_files:
            changed_files.append(parts[1].strip('"'))

    diff_hash = hashlib.sha256(
        (status_short + "\n" + diff_patch + "\n" + untracked_hasher.hexdigest()).encode("utf-8", errors="replace")
    ).hexdigest()[:16]
    fingerprint = f"{commit}:{diff_hash}"
    return {
        "is_git": True,
        "root": root_path,
        "repo_name": repo_name,
        "repo_url": remote,
        "branch": branch,
        "commit": commit,
        "status_short": status_short,
        "diff_stat": diff_stat,
        "diff_patch": diff_patch,
        "changed_files": changed_files,
        "diff_hash": diff_hash,
        "fingerprint": fingerprint,
    }


class LockedJsonStore:
    """Crash-safe atomic JSON dictionary store with POSIX flock serialization."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_path = self.path.with_suffix(self.path.suffix + ".lock")

    def _with_lock(self, fn: Any) -> Any:
        with open(self._lock_path, "a+", encoding="utf-8") as lock_file:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                return fn()
            finally:
                if fcntl is not None:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _read_unlocked(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _write_unlocked(self, data: Dict[str, Any]) -> None:
        fd, tmp_name = tempfile.mkstemp(dir=str(self.path.parent), prefix=f".{self.path.stem}_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                json.dump(data, tmp_file, indent=2, ensure_ascii=False, sort_keys=True)
                tmp_file.write("\n")
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        return self._with_lock(lambda: self._read_unlocked().get(key))

    def upsert(self, key: str, record: Dict[str, Any]) -> Dict[str, Any]:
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
        def _op() -> bool:
            all_data = self._read_unlocked()
            if key in all_data:
                del all_data[key]
                self._write_unlocked(all_data)
                return True
            return False

        return self._with_lock(_op)

    def list_all(self) -> Dict[str, Any]:
        return self._with_lock(self._read_unlocked)


def resolve_session_key(
    explicit_session: Optional[str],
    cwd: Path,
    repo_name: str,
    branch: str,
    data_dir: Path,
) -> str:
    if explicit_session:
        return explicit_session
    env_conv = os.environ.get("ORBIT_CONVERSATION_ID") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
    if env_conv:
        return f"conv:{env_conv}"

    active_map = LockedJsonStore(data_dir / "active_conversations.json").list_all()
    resolved_cwd = cwd.resolve()
    best_conv_id: Optional[str] = None
    best_len = -1
    for ws_path, meta in active_map.items():
        if isinstance(meta, dict) and meta.get("conversationId"):
            ws_resolved = Path(ws_path).resolve()
            if _is_path_within(resolved_cwd, ws_resolved):
                ws_len = len(str(ws_resolved))
                if ws_len > best_len:
                    best_len = ws_len
                    best_conv_id = str(meta["conversationId"])
    if best_conv_id:
        return f"conv:{best_conv_id}"
    return f"{repo_name}:{branch}"


def extract_thread_id(url: str) -> Optional[str]:
    match = THREAD_URL_RE.match(url.strip())
    return match.group(1) if match else None


def load_orbitignore_globs(repo_root: Path) -> List[str]:
    globs = list(DEFAULT_SENSITIVE_GLOBS)
    ignore_file = repo_root / ".orbitignore"
    if ignore_file.exists():
        for raw in ignore_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if line and not line.startswith("#"):
                globs.append(line)
    return globs


def _parse_git_diff_header_paths(header_line: str) -> Tuple[str, str]:
    rest = header_line[len("diff --git "):].strip()
    m = re.match(r'^"?a/(.+?)"?\s+"?b/(.+?)"?$', rest)
    if m:
        return m.group(1), m.group(2)
    return "", ""


def strip_sensitive_file_diffs(diff_patch: str, sensitive_files: List[str]) -> str:
    """Replace full diff hunks for matched sensitive files with redaction placeholders."""
    if not diff_patch or not sensitive_files:
        return diff_patch

    sensitive_set = {f.replace("\\", "/").strip('"') for f in sensitive_files}
    sections: List[str] = []
    cur_lines: List[str] = []

    for line in diff_patch.splitlines(keepends=True):
        if line.startswith("diff --git "):
            if cur_lines:
                sections.append("".join(cur_lines))
            cur_lines = [line]
        else:
            cur_lines.append(line)
    if cur_lines:
        sections.append("".join(cur_lines))

    out: List[str] = []
    for sec in sections:
        first_line = sec.splitlines()[0] if sec else ""
        if first_line.startswith("diff --git "):
            p1, p2 = _parse_git_diff_header_paths(first_line)
            if p1 in sensitive_set or p2 in sensitive_set:
                display = p2 or p1
                out.append(
                    f"diff --git a/{display} b/{display}\n"
                    f"# [REDACTED_SENSITIVE_FILE: {display} — contents stripped by Orbit security scanner]\n"
                )
                continue
        out.append(sec)
    return "".join(out)


def scan_outbound_payload(
    *,
    texts: List[str],
    changed_files: List[str],
    repo_root: Path,
    redact: bool = False,
    diff_text_index: Optional[int] = None,
) -> Tuple[List[str], List[str]]:
    """Return (sanitized_texts, findings). If redact=False and findings non-empty, caller must block."""
    globs = load_orbitignore_globs(repo_root)
    findings: List[str] = []
    matched_sensitive_files: List[str] = []

    for rel_file in changed_files:
        norm = rel_file.replace("\\", "/")
        base = Path(norm).name
        for pat in globs:
            if fnmatch.fnmatch(norm, pat) or fnmatch.fnmatch(base, pat):
                findings.append(f"Sensitive file touched in diff: '{norm}' (matched '{pat}')")
                matched_sensitive_files.append(norm)
                break

    working_texts = list(texts)
    if redact and matched_sensitive_files and diff_text_index is not None and 0 <= diff_text_index < len(working_texts):
        working_texts[diff_text_index] = strip_sensitive_file_diffs(
            working_texts[diff_text_index],
            matched_sensitive_files,
        )

    sanitized: List[str] = []
    for text in working_texts:
        updated = text
        for label, regex in SECRET_PATTERNS:
            matches = list(regex.finditer(updated))
            if matches:
                findings.append(f"Detected {label} ({len(matches)} match(es))")
                if redact:
                    updated = regex.sub(f"[REDACTED:{label.upper().replace(' ', '_')}]", updated)
        sanitized.append(updated)

    return sanitized, findings


def load_prompt_pack(lang: str) -> Dict[str, Any]:
    lang_code = "zh" if lang.lower().startswith("zh") else "en"
    pack_path = PROMPTS_DIR / f"{lang_code}.json"
    if not pack_path.exists():
        raise CDPError(f"Prompt template file missing: {pack_path}")
    return json.loads(pack_path.read_text(encoding="utf-8"))


def build_prompt_and_bundle(
    *,
    lang: str,
    preset: str,
    round_num: int,
    context_mode: str,
    git_snap: Dict[str, Any],
    summary: str,
    decision: Optional[str],
    mention_github: bool,
    log_dir: Path,
    redact: bool,
) -> Tuple[str, Optional[Path], List[str], str]:
    """Construct (composer_prompt, optional_bundle_file_path, security_findings, clean_diff)."""
    pack = load_prompt_pack(lang)
    presets = pack["presets"]
    preset_cfg = presets.get(preset) or presets["code-review"]

    effective_mode = context_mode
    diff_patch = str(git_snap["diff_patch"] or "")
    if effective_mode == "auto":
        effective_mode = "upload" if len(diff_patch) > 5000 else "diff"

    changed_files = git_snap["changed_files"] if effective_mode in ("diff", "upload") else []
    texts_to_scan = [summary, decision or ""]
    diff_idx: Optional[int] = None
    if effective_mode in ("diff", "upload"):
        diff_idx = len(texts_to_scan)
        texts_to_scan.append(diff_patch)

    sanitized, findings = scan_outbound_payload(
        texts=texts_to_scan,
        changed_files=changed_files,
        repo_root=git_snap["root"],
        redact=redact,
        diff_text_index=diff_idx,
    )
    if findings and not redact:
        return "", None, findings, ""

    clean_summary = sanitized[0]
    clean_decision = sanitized[1]
    clean_diff = sanitized[2] if len(sanitized) > 2 else ""

    gh_prefix = "@GitHub " if (effective_mode == "github" and mention_github and git_snap["repo_url"]) else ""
    if round_num <= 1:
        intro = pack["round_first_header"].format(
            gh_prefix=gh_prefix,
            role_intro=preset_cfg["role_intro"],
            focus_points=preset_cfg["focus_points"],
        )
    else:
        intro = pack["round_followup_header"].format(
            gh_prefix=gh_prefix,
            round_num=round_num,
            focus_points=preset_cfg["focus_points"],
        )

    meta_lines = [
        f"- Workspace / Repo: `{git_snap['repo_name']}`" + (f" ({git_snap['repo_url']})" if effective_mode == "github" and git_snap["repo_url"] else ""),
        f"- Branch: `{git_snap['branch']}`",
        f"- Commit: `{git_snap['commit']}`",
        f"- Context Delivery: `{effective_mode}` | Preset: `{preset}` | Round: `{round_num}`",
    ]
    meta_block = f"\n\n{pack['target_section_title']}\n" + "\n".join(meta_lines)

    decision_section = (
        pack["human_decision_block"].format(decision=clean_decision.strip())
        if clean_decision.strip()
        else ""
    )
    summary_section = f"\n\n{pack['summary_section_title']}\n{clean_summary.strip()}\n"

    bundle_path: Optional[Path] = None
    context_section = ""
    if effective_mode == "upload":
        log_dir.mkdir(parents=True, exist_ok=True)
        bundle_name = f"orbit-bundle-r{round_num:02d}.md"
        bundle_path = log_dir / bundle_name
        bundle_content = (
            f"# Orbit Context Bundle (Round {round_num})\n\n"
            + "\n".join(meta_lines)
            + f"\n\n## Git Status\n```\n{git_snap['status_short'] or '(clean)'}\n```\n"
            + f"\n## Diff Stat\n```\n{git_snap['diff_stat'] or '(no stat)'}\n```\n"
            + f"\n## Local Summary\n{clean_summary.strip()}\n"
            + f"\n## Unified Diff\n```diff\n{clean_diff or '(empty diff)'}\n```\n"
        )
        bundle_path.write_text(bundle_content, encoding="utf-8")
        context_section = "\n" + pack["upload_note"].format(bundle_name=bundle_name) + "\n"
    elif effective_mode == "diff" and (git_snap["diff_stat"] or clean_diff):
        trimmed_diff = clean_diff[:12000]
        if len(clean_diff) > 12000:
            trimmed_diff += "\n... [diff truncated; use --context upload for full patch]"
        context_section = (
            f"\n{pack['diff_section_title']}\n"
            f"```\n{git_snap['diff_stat']}\n```\n"
            f"```diff\n{trimmed_diff}\n```\n"
        )

    full_prompt = intro + meta_block + decision_section + summary_section + context_section + pack["contract"]
    return full_prompt, bundle_path, findings, clean_diff


def parse_verdict(response_text: str) -> str:
    match = re.search(
        r"(?m)^\s*(?:#{1,3}\s+)?(?:\*\*|`)?\[VERDICT\]\s*:\s*(PASS_DONE|PASS_CONTINUE|NEEDS_REVISION|NEEDS_HUMAN_DECISION|PASS)\b",
        response_text,
        re.IGNORECASE,
    )
    if match:
        raw = match.group(1).upper()
        return "PASS_DONE" if raw == "PASS" else raw
    return "UNKNOWN"


def load_selectors(custom_path: Optional[Path] = None) -> Dict[str, Any]:
    selectors = json.loads(json.dumps(DEFAULT_SELECTORS))
    cfg_path = custom_path or (
        Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        / "agy-orbit"
        / "selectors.json"
    )
    if cfg_path.exists():
        try:
            overrides = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(overrides, dict):
                selectors.update(overrides)
        except json.JSONDecodeError:
            pass
    return selectors


def create_new_tab(port: int, url: str) -> Dict[str, Any]:
    encoded = urllib.parse.quote(url, safe=":/?&=#")
    try:
        return cdp_http_json(port, f"/json/new?{encoded}", method="PUT")
    except CDPError:
        version_info = cdp_http_json(port, "/json/version")
        browser_ws = version_info.get("webSocketDebuggerUrl")
        if not browser_ws:
            raise
        with CDPSession(browser_ws) as browser_cdp:
            created = browser_cdp.call("Target.createTarget", {"url": url})
            target_id = created.get("targetId")
        for page in cdp_http_json(port, "/json/list"):
            if page.get("id") == target_id:
                return page
        raise CDPError("Created target via browser CDP, but target was not found in /json/list")


def open_or_reuse_tab(
    port: int,
    existing_record: Optional[Dict[str, Any]],
    *,
    reuse_any_gemini: bool = False,
) -> Tuple[Dict[str, Any], bool, Optional[str]]:
    """Return (target_dict, is_new_conversation, expected_thread_url)."""
    targets = cdp_http_json(port, "/json/list")
    pages = [t for t in targets if t.get("type") == "page"]

    if existing_record:
        saved_tab_id = existing_record.get("tab_id")
        saved_url = str(existing_record.get("thread_url") or "")
        saved_tid = extract_thread_id(saved_url)

        if saved_tid:
            for page in pages:
                if extract_thread_id(page.get("url", "")) == saved_tid:
                    return page, False, saved_url
            for page in pages:
                if page.get("id") == saved_tab_id and "gemini.google.com" in page.get("url", ""):
                    # Same tab, but user navigated elsewhere: caller will Page.navigate back to saved_url
                    return page, False, saved_url
            return create_new_tab(port, saved_url), False, saved_url

    if reuse_any_gemini:
        for page in pages:
            if "gemini.google.com" in page.get("url", ""):
                return page, False, None

    return create_new_tab(port, GEMINI_APP_URL), True, None


def inspect_page_state(cdp: CDPSession, selectors: Dict[str, Any]) -> Dict[str, Any]:
    """Extract clean Markdown response text (stripping Thinking drawers & Copy buttons) without mutating DOM."""
    js = f"""
    (() => {{
      const cfg = {json.dumps(selectors)};
      const isVisible = (el) => {{
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      }};
      const pickVisible = (sels) => {{
        for (const sel of sels) {{
          for (const n of document.querySelectorAll(sel)) {{
            if (isVisible(n)) return n;
          }}
        }}
        return null;
      }};

      const isInsideExcluded = (node, root) => {{
        let cur = node;
        while (cur && cur !== root) {{
          if (cur.nodeType === 1) {{
            for (const tSel of cfg.thought_containers) {{
              if (cur.matches && cur.matches(tSel)) return true;
            }}
            const tag = cur.tagName.toLowerCase();
            if (tag === "button" || tag === "svg" || tag === "style" || tag === "script") return true;
            const cls = (cur.className || "").toString().toLowerCase();
            if (cls.includes("code-block-decoration") || cls.includes("copy-button")) return true;
          }}
          cur = cur.parentNode;
        }}
        return false;
      }};

      const extractCleanMarkdown = (root) => {{
        const out = [];
        const walk = (node) => {{
          if (!node || isInsideExcluded(node, root)) return;
          if (node.nodeType === 3) {{
            out.push(node.nodeValue || "");
            return;
          }}
          if (node.nodeType !== 1) return;
          const tag = node.tagName.toLowerCase();
          if (tag === "pre") {{
            const codeEl = node.querySelector("code");
            const cls = codeEl ? (codeEl.className || "") : "";
            const langMatch = cls.match(/language-([a-zA-Z0-9_+-]+)/);
            const lang = langMatch ? langMatch[1] : "";
            const codeText = (codeEl || node).textContent || "";
            out.push("\\n```" + lang + "\\n" + codeText.replace(/\\n+$/, "") + "\\n```\\n");
            return;
          }}
          if (tag === "code") {{
            out.push("`" + (node.textContent || "") + "`");
            return;
          }}
          if (tag === "br") {{
            out.push("\\n");
            return;
          }}
          if (/^h[1-6]$/.test(tag)) {{
            const level = parseInt(tag[1], 10);
            out.push("\\n" + "#".repeat(level) + " ");
            for (const c of node.childNodes) walk(c);
            out.push("\\n");
            return;
          }}
          if (tag === "li") {{
            out.push("\\n- ");
            for (const c of node.childNodes) walk(c);
            return;
          }}
          if (tag === "table") {{
            const rows = Array.from(node.querySelectorAll("tr"));
            const mdRows = [];
            let headerEmitted = false;
            for (const tr of rows) {{
              const cells = Array.from(tr.querySelectorAll("th, td")).map(c =>
                (c.innerText || c.textContent || "").trim().replace(/\\s+/g, " ").replace(/\\|/g, "\\\\|")
              );
              if (cells.length === 0) continue;
              mdRows.push("| " + cells.join(" | ") + " |");
              if (!headerEmitted) {{
                mdRows.push("| " + cells.map(() => "---").join(" | ") + " |");
                headerEmitted = true;
              }}
            }}
            if (mdRows.length > 0) {{
              out.push("\\n" + mdRows.join("\\n") + "\\n");
            }}
            return;
          }}
          const blockTags = new Set(["p", "div", "section", "article", "blockquote", "tr"]);
          const skipLeadingNewline = tag === "p" && node.parentNode && node.parentNode.tagName &&
            node.parentNode.tagName.toLowerCase() === "li";
          if (blockTags.has(tag) && !skipLeadingNewline) out.push("\\n");
          for (const c of node.childNodes) walk(c);
          if (blockTags.has(tag)) out.push("\\n");
        }};
        walk(root);
        const joined = out.join("").replace(/\\n{{3,}}/g, "\\n\\n").trim();
        return joined || (root.innerText || "").trim();
      }};

      const href = location.href;
      const bodyText = document.body ? document.body.innerText : "";
      const hasSignInBtn = Array.from(
        document.querySelectorAll("button, a[role='button'], a[href*='ServiceLogin']")
      ).some(el => {{
        if (!isVisible(el)) return false;
        const txt = (el.innerText || "").trim();
        return /^(Sign in|登录|登入|ログイン)$/i.test(txt);
      }});
      const signedOut = href.includes("accounts.google.com") ||
        hasSignInBtn ||
        /Sign in to continue|登录以继续|ログインして続行/.test(bodyText.slice(0, 1500));

      const composer = pickVisible(cfg.composer);
      const stopBtn = pickVisible(cfg.stop_button);
      const progressNode = pickVisible(cfg.progress_indicators);
      let activeModel = "";
      for (const sel of (cfg.model_selector || [])) {{
        for (const el of document.querySelectorAll(sel)) {{
          if (!isVisible(el)) continue;
          const txt = (el.innerText || el.getAttribute("aria-label") || "").trim().replace(/\\s+/g, " ");
          if (txt && txt.length <= 60) {{
            activeModel = txt;
            break;
          }}
        }}
        if (activeModel) break;
      }}

      let responses = [];
      for (const sel of cfg.response_containers) {{
        const found = Array.from(document.querySelectorAll(sel))
          .filter(el => !el.closest('user-query, [data-message-author-role="user"]'))
          .map(el => extractCleanMarkdown(el))
          .filter(Boolean);
        if (found.length > 0) {{
          responses = found;
          break;
        }}
      }}

      const buttons = Array.from(document.querySelectorAll("button, [role='button'], [role='tab'], [role='radio']"));
      let approvalPrompt = null;
      for (const b of buttons) {{
        if (!isVisible(b)) continue;
        const label = ((b.innerText || "") + " " + (b.getAttribute("aria-label") || "")).trim();
        for (const kw of cfg.approval_keywords) {{
          if (label && label.toLowerCase().includes(kw.toLowerCase())) {{
            approvalPrompt = kw;
            break;
          }}
        }}
        if (approvalPrompt) break;
      }}

      let errorBanner = null;
      const recentTail = bodyText.slice(-2000);
      for (const errKw of cfg.error_banners) {{
        if (recentTail.toLowerCase().includes(errKw.toLowerCase())) {{
          errorBanner = errKw;
          break;
        }}
      }}

      return {{
        href,
        signedOut,
        hasComposer: Boolean(composer),
        isGenerating: Boolean(stopBtn) || Boolean(progressNode),
        hasStopButton: Boolean(stopBtn),
        hasProgress: Boolean(progressNode),
        responseCount: responses.length,
        lastResponse: responses.length > 0 ? responses[responses.length - 1] : "",
        activeModel,
        approvalPrompt,
        errorBanner
      }};
    }})()
    """
    state = cdp.eval_js(js)
    if not isinstance(state, dict):
        raise CDPError(f"Unexpected page state payload: {state}")
    return state


def inspect_dom_diagnostics(cdp: CDPSession, selectors: Dict[str, Any]) -> Dict[str, Any]:
    js = f"""
    (() => {{
      const cfg = {json.dumps(selectors)};
      const probe = (sels) => sels.map(sel => ({{
        selector: sel,
        totalMatches: document.querySelectorAll(sel).length,
        visibleMatches: Array.from(document.querySelectorAll(sel)).filter(el => {{
          const r = el.getBoundingClientRect();
          return r.width > 0 && r.height > 0;
        }}).length
      }}));
      const fileInputs = document.querySelectorAll('input[type="file"]').length;
      let activeModel = "";
      for (const sel of (cfg.model_selector || [])) {{
        for (const el of document.querySelectorAll(sel)) {{
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) continue;
          const txt = (el.innerText || el.getAttribute("aria-label") || "").trim().replace(/\\s+/g, " ");
          if (txt && txt.length <= 60) {{
            activeModel = txt;
            break;
          }}
        }}
        if (activeModel) break;
      }}
      const visibleButtons = Array.from(document.querySelectorAll("button"))
        .filter(b => b.getBoundingClientRect().width > 0)
        .filter(b => !b.closest('bard-sidenav, side-navigation-content, [role="navigation"], nav, aside'))
        .slice(0, 25)
        .map(b => ({{
          className: (b.className || "").toString().slice(0, 60),
          ariaLabel: (b.getAttribute("aria-label") || "").slice(0, 50),
          dataTestId: (b.getAttribute("data-testid") || "").slice(0, 50),
          textPreview: (b.innerText || "").trim().slice(0, 30)
        }}));
      return {{
        pathPattern: location.pathname.replace(/\\/app\\/[a-zA-Z0-9_-]+/, "/app/<REDACTED_THREAD_ID>"),
        composerProbes: probe(cfg.composer),
        sendButtonProbes: probe(cfg.send_button),
        stopButtonProbes: probe(cfg.stop_button),
        responseProbes: probe(cfg.response_containers),
        activeModel,
        fileInputCount: fileInputs,
        visibleButtonsSample: visibleButtons
      }};
    }})()
    """
    res = cdp.eval_js(js)
    return res if isinstance(res, dict) else {}


def wait_for_composer(cdp: CDPSession, selectors: Dict[str, Any], timeout: float = 30.0) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_state: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        last_state = inspect_page_state(cdp, selectors)
        if last_state.get("signedOut"):
            raise CDPError(
                "Dedicated Reviewer Chrome is not signed into Google. "
                "Sign into https://gemini.google.com/app once in the Reviewer Chrome window."
            )
        if last_state.get("hasComposer"):
            return last_state
        time.sleep(0.5)
    raise CDPError(f"Timed out waiting for Gemini composer at {last_state.get('href', GEMINI_APP_URL)}")


def switch_gemini_mode(cdp: CDPSession, selectors: Dict[str, Any], mode: str) -> bool:
    keywords = (
        selectors["task_toggle_keywords"]
        if mode == "task"
        else selectors["chat_toggle_keywords"]
    )
    js = f"""
    (() => {{
      const kws = {json.dumps(keywords)}.map(s => s.toLowerCase());
      const candidates = Array.from(
        document.querySelectorAll("button, [role='tab'], [role='radio'], mat-button-toggle button")
      );
      for (const el of candidates) {{
        const rect = el.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) continue;
        const text = (el.innerText || "").trim().toLowerCase();
        const aria = (el.getAttribute("aria-label") || "").trim().toLowerCase();
        if (kws.some(k => text === k || aria === k || aria.includes(k))) {{
          const pressed = el.getAttribute("aria-pressed") === "true" ||
                          el.getAttribute("aria-selected") === "true" ||
                          el.classList.contains("mat-button-toggle-checked");
          if (!pressed) el.click();
          return true;
        }}
      }}
      return false;
    }})()
    """
    result = bool(cdp.eval_js(js))
    if result:
        time.sleep(0.6)
    return result


def switch_gemini_model(cdp: CDPSession, selectors: Dict[str, Any], target_model: str) -> Tuple[bool, str]:
    """Ensure the active Gemini web model matches target_model (e.g., 'Neon')."""
    wanted = (target_model or "").strip()
    if not wanted or wanted.lower() in ("auto", "default", "none"):
        return True, ""

    cur_state = inspect_page_state(cdp, selectors)
    cur_model = str(cur_state.get("activeModel") or "")
    if cur_model and wanted.lower() in cur_model.lower():
        return True, cur_model

    open_menu_js = f"""
    (() => {{
      for (const sel of {json.dumps(selectors.get("model_selector", []))}) {{
        for (const el of document.querySelectorAll(sel)) {{
          const r = el.getBoundingClientRect();
          if (r.width > 0 && r.height > 0) {{
            el.click();
            return true;
          }}
        }}
      }}
      return false;
    }})()
    """
    if not cdp.eval_js(open_menu_js):
        return False, cur_model

    time.sleep(0.45)

    pick_model_js = f"""
    (() => {{
      const wanted = {json.dumps(wanted.lower())};
      const itemSels = {json.dumps(selectors.get("model_menu_items", []))};
      const seen = new Set();
      const matches = [];
      for (const sel of itemSels) {{
        for (const el of document.querySelectorAll(sel)) {{
          if (seen.has(el)) continue;
          seen.add(el);
          if (el.closest('bard-sidenav, side-navigation-content, [role="navigation"], nav, aside')) continue;
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) continue;
          const txt = (el.innerText || "").trim().replace(/\\s+/g, " ");
          const aria = (el.getAttribute("aria-label") || "").trim().replace(/\\s+/g, " ");
          const combined = (txt + " " + aria).toLowerCase();
          if (combined.includes(wanted)) {{
            matches.push({{ el, score: (txt || aria).length }});
          }}
        }}
      }}
      if (matches.length === 0) return "";
      matches.sort((a, b) => a.score - b.score);
      const chosen = matches[0].el;
      chosen.click();
      return (chosen.innerText || chosen.getAttribute("aria-label") || "").trim();
    }})()
    """
    clicked_label = str(cdp.eval_js(pick_model_js) or "")
    if not clicked_label:
        cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27},
        )
        cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27},
        )
        return False, cur_model

    time.sleep(0.5)
    new_state = inspect_page_state(cdp, selectors)
    new_model = str(new_state.get("activeModel") or clicked_label)
    return (wanted.lower() in new_model.lower()), new_model


def upload_attachment_via_cdp(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    file_path: Path,
) -> bool:
    """Attach a local file via Shadow-DOM query or Page.setInterceptFileChooserDialog."""
    resolved_file = str(file_path.resolve())
    cdp.call("DOM.enable")
    try:
        doc = cdp.call("DOM.getDocument", {"depth": -1, "pierce": True})
    except CDPError:
        doc = cdp.call("DOM.getDocument", {"depth": 1})
    root_id = doc.get("root", {}).get("nodeId")
    if not root_id:
        return False

    q = cdp.call("DOM.querySelector", {"nodeId": root_id, "selector": 'input[type="file"]'})
    node_id = q.get("nodeId", 0)
    if node_id:
        cdp.call("DOM.setFileInputFiles", {"nodeId": node_id, "files": [resolved_file]})
        time.sleep(1.0)
        return True

    intercepted = False
    try:
        try:
            cdp.call("Page.setInterceptFileChooserDialog", {"enabled": True})
            intercepted = True
        except CDPError:
            intercepted = False

        click_trigger_js = f"""
        (() => {{
          for (const sel of {json.dumps(selectors.get("upload_menu_triggers", []))}) {{
            for (const btn of document.querySelectorAll(sel)) {{
              const r = btn.getBoundingClientRect();
              if (r.width > 0 && r.height > 0) {{ btn.click(); return true; }}
            }}
          }}
          return false;
        }})()
        """
        if cdp.eval_js(click_trigger_js):
            time.sleep(0.35)
            # If clicking '+' opened a menu instead of immediate chooser, click the upload menu item
            click_item_js = f"""
            (() => {{
              const items = {json.dumps(selectors.get("upload_menu_items", []))}.map(s => s.toLowerCase());
              const nodes = Array.from(document.querySelectorAll("button, [role='menuitem'], [role='option'], mat-list-item"));
              for (const n of nodes) {{
                const r = n.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) continue;
                const txt = ((n.innerText || "") + " " + (n.getAttribute("aria-label") || "")).trim().toLowerCase();
                if (items.some(it => txt.includes(it))) {{
                  n.click();
                  return true;
                }}
              }}
              return false;
            }})()
            """
            cdp.eval_js(click_item_js)

        if intercepted:
            ev = cdp.wait_for_event("Page.fileChooserOpened", timeout=3.0)
            if isinstance(ev, dict) and ev.get("backendNodeId"):
                cdp.call(
                    "DOM.setFileInputFiles",
                    {"backendNodeId": ev["backendNodeId"], "files": [resolved_file]},
                )
                time.sleep(1.0)
                return True

        # Final fallback: re-query DOM after menu opened
        try:
            doc = cdp.call("DOM.getDocument", {"depth": -1, "pierce": True})
        except CDPError:
            doc = cdp.call("DOM.getDocument", {"depth": 1})
        root_id = doc.get("root", {}).get("nodeId", 0)
        if root_id:
            q = cdp.call("DOM.querySelector", {"nodeId": root_id, "selector": 'input[type="file"]'})
            node_id = q.get("nodeId", 0)
            if node_id:
                cdp.call("DOM.setFileInputFiles", {"nodeId": node_id, "files": [resolved_file]})
                time.sleep(1.0)
                return True
        return False
    finally:
        if intercepted:
            try:
                cdp.call("Page.setInterceptFileChooserDialog", {"enabled": False})
            except CDPError:
                pass


def submit_prompt(cdp: CDPSession, selectors: Dict[str, Any], prompt_text: str) -> None:
    """Focus Quill/rich-textarea, inject text atomically (execCommand) or via batched Input.insertText, and submit."""
    focus_js = f"""
    (() => {{
      const sels = {json.dumps(selectors["composer"])};
      for (const sel of sels) {{
        for (const el of document.querySelectorAll(sel)) {{
          const rect = el.getBoundingClientRect();
          if (rect.width > 0 && rect.height > 0) {{
            el.focus();
            const selObj = window.getSelection();
            if (selObj) {{
              selObj.selectAllChildren(el);
              selObj.deleteFromDocument();
            }}
            return true;
          }}
        }}
      }}
      return false;
    }})()
    """
    if not cdp.eval_js(focus_js):
        raise CDPError("Could not focus Gemini prompt editor")

    exec_insert_js = f"""
    (() => {{
      const sels = {json.dumps(selectors["composer"])};
      const text = {json.dumps(prompt_text)};
      for (const sel of sels) {{
        for (const el of document.querySelectorAll(sel)) {{
          const rect = el.getBoundingClientRect();
          if (rect.width > 0 && rect.height > 0) {{
            el.focus();
            const ok = document.execCommand && document.execCommand("insertText", false, text);
            if (!ok) return false;
            const actualLen = (el.innerText || "").trim().length;
            const expectedMin = Math.min(20, Math.floor(text.trim().length * 0.5));
            return actualLen >= expectedMin;
          }}
        }}
      }}
      return false;
    }})()
    """
    injected_atomically = False
    try:
        injected_atomically = bool(cdp.eval_js(exec_insert_js))
    except CDPError:
        injected_atomically = False

    if not injected_atomically:
        lines = prompt_text.split("\n")
        if len(lines) <= 60:
            for idx, line in enumerate(lines):
                if line:
                    cdp.call("Input.insertText", {"text": line})
                if idx < len(lines) - 1:
                    cdp.call(
                        "Input.dispatchKeyEvent",
                        {
                            "type": "keyDown",
                            "modifiers": 8,
                            "key": "Enter",
                            "code": "Enter",
                            "windowsVirtualKeyCode": 13,
                        },
                    )
                    cdp.call(
                        "Input.dispatchKeyEvent",
                        {
                            "type": "keyUp",
                            "modifiers": 8,
                            "key": "Enter",
                            "code": "Enter",
                            "windowsVirtualKeyCode": 13,
                        },
                    )
        else:
            chunk_size = 20
            for idx in range(0, len(lines), chunk_size):
                chunk_text = "\n".join(lines[idx : idx + chunk_size])
                if chunk_text:
                    cdp.call("Input.insertText", {"text": chunk_text})
                if idx + chunk_size < len(lines):
                    cdp.call(
                        "Input.dispatchKeyEvent",
                        {
                            "type": "keyDown",
                            "modifiers": 8,
                            "key": "Enter",
                            "code": "Enter",
                            "windowsVirtualKeyCode": 13,
                        },
                    )
                    cdp.call(
                        "Input.dispatchKeyEvent",
                        {
                            "type": "keyUp",
                            "modifiers": 8,
                            "key": "Enter",
                            "code": "Enter",
                            "windowsVirtualKeyCode": 13,
                        },
                    )
    time.sleep(0.4)

    click_send_js = f"""
    (() => {{
      const sels = {json.dumps(selectors["send_button"])};
      for (const sel of sels) {{
        for (const btn of document.querySelectorAll(sel)) {{
          const rect = btn.getBoundingClientRect();
          const disabled = btn.disabled || btn.getAttribute("aria-disabled") === "true";
          if (rect.width > 0 && rect.height > 0 && !disabled) {{
            btn.click();
            return true;
          }}
        }}
      }}
      return false;
    }})()
    """
    if not cdp.eval_js(click_send_js):
        cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
        )
        cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
        )


def poll_for_response(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    *,
    baseline_count: int,
    baseline_last_text: str,
    mode: str,
    timeout_sec: float,
    poll_interval: float = 2.0,
) -> Tuple[str, str, Optional[str], Optional[str]]:
    """Return (final_response_text, current_href, approval_kw, error_banner)."""
    # Task mode can pause 15-25s between cloud VM steps; wait longer unless [VERDICT] is already present
    ticks_with_verdict = 3 if mode == "task" else 2
    ticks_without_verdict = 12 if mode == "task" else 4

    stable_ticks = 0
    last_candidate = ""
    current_href = GEMINI_APP_URL
    deadline = time.monotonic() + timeout_sec

    time.sleep(min(1.5, poll_interval * 2))

    while time.monotonic() < deadline:
        state = inspect_page_state(cdp, selectors)
        current_href = state.get("href") or current_href

        if state.get("approvalPrompt"):
            return state.get("lastResponse", ""), current_href, str(state["approvalPrompt"]), None

        count = int(state.get("responseCount", 0))
        latest = str(state.get("lastResponse") or "").strip()
        is_generating = bool(state.get("isGenerating"))
        err_banner = state.get("errorBanner")

        has_new_output = bool(latest) and (
            count > baseline_count or latest != baseline_last_text.strip()
        )

        if err_banner and not is_generating and not has_new_output:
            return latest, current_href, None, str(err_banner)

        if has_new_output and not is_generating:
            if latest == last_candidate:
                stable_ticks += 1
                has_verdict = parse_verdict(latest) != "UNKNOWN"
                needed = ticks_with_verdict if has_verdict else ticks_without_verdict
                if stable_ticks >= needed:
                    return latest, current_href, None, (str(err_banner) if err_banner else None)
            else:
                last_candidate = latest
                stable_ticks = 1
        else:
            if latest:
                last_candidate = latest
            stable_ticks = 0

        time.sleep(poll_interval)

    raise CDPError(
        f"Timed out after {int(timeout_sec)}s waiting for Gemini {mode} response at {current_href}"
    )


def safe_slug(session_key: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", session_key).strip("_")[:80] or "default"


def write_decision_brief(
    log_dir: Path,
    *,
    work_dir: Path,
    session_key: str,
    round_num: int,
    verdict: str,
    thread_url: str,
    reply_text: str,
) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    brief_path = log_dir / "decision-brief.md"
    script_abs = str(Path(__file__).resolve())
    content = (
        f"# Orbit Decision Brief (`{session_key}`)\n\n"
        f"- **Status**: `{verdict}` (Round {round_num})\n"
        f"- **Gemini Web Thread**: {thread_url}\n"
        f"- **Resume Command**:\n"
        f"  ```bash\n"
        f"  python3 \"{script_abs}\" --cwd \"{work_dir}\" --session \"{session_key}\" --decision \"<Your ruling here>\" --summary \"Resuming after human decision\"\n"
        f"  ```\n\n"
        f"## Gemini Co-Pilot Analysis\n\n{reply_text}\n"
    )
    brief_path.write_text(content, encoding="utf-8")
    return brief_path


def handle_auto_toggle(args: argparse.Namespace, data_dir: Path) -> int:
    store = LockedJsonStore(data_dir / "autopilot.json")
    cwd = (args.cwd or Path.cwd()).resolve()
    git_snap = collect_git_snapshot(cwd)
    session_key = resolve_session_key(args.session, cwd, git_snap["repo_name"], git_snap["branch"], data_dir)
    effective_preset = args.preset or "autopilot"

    action = args.auto_action
    if action == "on":
        rec = store.upsert(
            session_key,
            {
                "enabled": True,
                "workspace": str(git_snap["root"]),
                "mode": args.mode,
                "model": args.model,
                "preset": effective_preset,
                "lang": args.lang,
                "consecutive_hook_nudges": 0,
            },
        )
        # Also record workspace fallback key so Stop hook finds it even if session_key resolved before SessionStart
        store.upsert(
            f"ws:{git_snap['root']}",
            {
                "enabled": True,
                "session_key": session_key,
                "mode": args.mode,
                "model": args.model,
                "preset": effective_preset,
                "lang": args.lang,
            },
        )
        print(
            f"[ORBIT_AUTOPILOT]: ENABLED for session='{session_key}' "
            f"(mode={rec['mode']}, model={rec['model']}, preset={rec['preset']})"
        )
        return EXIT_PASS_DONE

    if action == "off":
        store.upsert(session_key, {"enabled": False})
        store.delete(f"ws:{git_snap['root']}")
        print(f"[ORBIT_AUTOPILOT]: DISABLED for session='{session_key}'")
        return EXIT_PASS_DONE

    print(json.dumps(store.list_all(), indent=2, ensure_ascii=False))
    return EXIT_PASS_DONE


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Orbit: 1-to-1 Antigravity <-> Gemini Web (Chat/Task) closed-loop collaboration engine."
    )
    parser.add_argument(
        "auto_cmd",
        nargs="?",
        choices=["auto"],
        help="Optional 'auto' subcommand: orbit.py auto on|off|status",
    )
    parser.add_argument(
        "auto_action",
        nargs="?",
        choices=["on", "off", "status"],
        help="Autopilot state when using 'orbit.py auto'",
    )
    parser.add_argument("--session", help="Explicit 1-to-1 session key (defaults to active conversationId or <repo>:<branch>)")
    parser.add_argument("--mode", choices=["task", "chat"], default="task", help="Gemini Web mode (default: task)")
    parser.add_argument(
        "--model",
        default="Neon",
        help="Target Gemini Web model to auto-select (default: Neon; pass 'auto' to keep browser default)",
    )
    parser.add_argument(
        "--context",
        choices=["auto", "diff", "upload", "github"],
        default="auto",
        help="Context delivery mode (default: auto = inline diff <=5KB, CDP file upload >5KB, zero forced push)",
    )
    parser.add_argument(
        "--preset",
        choices=["code-review", "plan-grill", "research-audit", "autopilot"],
        default=None,
        help="Prompt role preset (defaults to 'autopilot' for `auto on`, 'code-review' for one-shot)",
    )
    parser.add_argument("--lang", choices=["zh", "en"], default="zh", help="Prompt template language (default: zh)")
    parser.add_argument("--repo", help="Override repository HTTPS URL (used with --context github)")
    parser.add_argument("--branch", help="Override Git branch name")
    parser.add_argument("--commit", help="Override commit SHA")
    parser.add_argument("--summary", help="Local agent summary text (reads stdin if omitted)")
    parser.add_argument("--summary-file", type=Path, help="Read summary text from file")
    parser.add_argument("--decision", help="Authoritative human decision to resume a paused NEEDS_HUMAN_DECISION thread")
    parser.add_argument("--max-rounds", type=int, default=8, help="Safety max rounds before halting (default: 8)")
    parser.add_argument("--redact", action="store_true", help="Strip sensitive file diffs and redact inline secrets instead of blocking")
    parser.add_argument("--force", action="store_true", help="Bypass duplicate (commit, diff_hash) anti-spin guard")
    parser.add_argument("--rebuttal", action="store_true", help="Submit counter-evidence without modifying files (bypasses anti-spin guard)")
    parser.add_argument("--dry-run", action="store_true", help="Run secret scan and print full outgoing prompt without touching Chrome")
    parser.add_argument("--no-format-retry", action="store_true", help="Disable 1x automatic retry when [VERDICT] tag is missing")
    parser.add_argument("--no-github-mention", action="store_true", help="Omit @GitHub prefix in --context github mode")
    parser.add_argument("--no-auto-launch", action="store_true", help="Do not auto-launch Chrome if CDP port is closed")
    parser.add_argument("--collect-only", action="store_true", help="Collect latest reply from bound tab after manual browser confirmation")
    parser.add_argument("--reset-session", action="store_true", help="Clear stored binding & round counter for --session")
    parser.add_argument("--list-sessions", action="store_true", help="Print all bound 1-to-1 sessions as JSON and exit")
    parser.add_argument("--inspect-dom", action="store_true", help="Output redacted DOM selector diagnostics for the active Gemini tab")
    parser.add_argument("--doctor", action="store_true", help="Verify Chrome CDP connectivity (proxy-bypassed) & Gemini Web sign-in")
    parser.add_argument("--port", type=int, default=int(os.environ.get("ORBIT_CDP_PORT", DEFAULT_CDP_PORT)))
    parser.add_argument(
        "--profile-dir",
        type=Path,
        default=Path(os.environ.get("ORBIT_PROFILE_DIR", Path.home() / ".gemini-task-reviewer")),
    )
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    parser.add_argument("--cwd", type=Path, default=None, help="Target workspace directory (defaults to current working directory)")
    parser.add_argument("--expect-model", help="Warn on stderr if active Gemini web model does not match this substring")
    parser.add_argument("--timeout", type=float, default=900.0, help="Max wait seconds for Gemini response (default: 900)")
    return parser


def verdict_to_exit_code(verdict: str) -> int:
    mapping = {
        "PASS_DONE": EXIT_PASS_DONE,
        "PASS_CONTINUE": EXIT_PASS_CONTINUE,
        "NEEDS_REVISION": EXIT_NEEDS_REVISION,
        "NEEDS_HUMAN_DECISION": EXIT_NEEDS_HUMAN_DECISION,
    }
    return mapping.get(verdict, EXIT_VERDICT_UNKNOWN)


def main(argv: Optional[List[str]] = None) -> int:
    _ensure_utf8_stdio()
    args = build_arg_parser().parse_args(argv)
    data_dir: Path = args.data_dir
    store = LockedJsonStore(data_dir / "sessions.json")
    selectors = load_selectors()
    effective_preset = args.preset or "code-review"

    if args.auto_cmd == "auto":
        if not args.auto_action:
            args.auto_action = "status"
        return handle_auto_toggle(args, data_dir)

    if args.list_sessions:
        print(json.dumps(store.list_all(), indent=2, ensure_ascii=False))
        return EXIT_PASS_DONE

    work_dir = (args.cwd or Path.cwd()).resolve()
    git_snap = collect_git_snapshot(work_dir)
    if args.repo is not None:
        git_snap["repo_url"] = normalize_github_url(args.repo)
    if args.branch:
        git_snap["branch"] = args.branch
    if args.commit:
        git_snap["commit"] = args.commit
        git_snap["fingerprint"] = f"{args.commit}:{git_snap.get('diff_hash', 'manual')}"

    session_key = resolve_session_key(
        args.session,
        work_dir,
        git_snap["repo_name"],
        git_snap["branch"],
        data_dir,
    )
    log_dir = data_dir / "logs" / safe_slug(session_key)

    if args.reset_session:
        removed = store.delete(session_key)
        print(f"Session '{session_key}' reset (existed={removed}).")
        if not (args.summary or args.summary_file or args.decision):
            return EXIT_PASS_DONE

    try:
        if args.doctor or args.inspect_dom:
            info = ensure_reviewer_browser(args.port, args.profile_dir, auto_launch=not args.no_auto_launch)
            target, _, _ = open_or_reuse_tab(args.port, None, reuse_any_gemini=True)
            ws_url = target.get("webSocketDebuggerUrl")
            if not ws_url:
                raise CDPError("No webSocketDebuggerUrl on target page")
            with CDPSession(ws_url) as cdp:
                cdp.call("Page.enable")
                if args.inspect_dom:
                    diag = inspect_dom_diagnostics(cdp, selectors)
                    print(json.dumps(diag, indent=2, ensure_ascii=False))
                    return EXIT_PASS_DONE
                state = wait_for_composer(cdp, selectors, timeout=20.0)
                active_model = str(state.get("activeModel") or "unknown")
                print(f"[1/2] Connected to {info.get('Browser', 'Chromium')} on 127.0.0.1:{args.port} (proxy bypassed)")
                print(f"[2/2] Composer ready at {state.get('href')} (signed in: OK, active_model={active_model})")
                if args.expect_model and active_model != "unknown" and args.expect_model.lower() not in active_model.lower():
                    print(
                        f"[MODEL_WARNING]: Active Gemini web model '{active_model}' does not match --expect-model '{args.expect_model}'.",
                        file=sys.stderr,
                    )
            return EXIT_PASS_DONE

        existing = store.get(session_key) or {}
        current_round = int(existing.get("round", 0))

        # Unlock round cap or decision pause when human supplies an authoritative --decision
        if args.decision and existing.get("last_verdict") in ("NEEDS_HUMAN_DECISION", "MAX_ROUNDS"):
            current_round = max(0, min(current_round, args.max_rounds - 1))

        summary_text = ""
        prompt_text = ""
        clean_diff = ""
        bundle_path: Optional[Path] = None

        if not args.collect_only:
            if current_round >= args.max_rounds and not args.decision:
                brief = write_decision_brief(
                    log_dir,
                    work_dir=work_dir,
                    session_key=session_key,
                    round_num=current_round,
                    verdict="MAX_ROUNDS",
                    thread_url=str(existing.get("thread_url", GEMINI_APP_URL)),
                    reply_text="Reached configured --max-rounds safety cap.",
                )
                store.upsert(
                    session_key,
                    {"last_verdict": "MAX_ROUNDS", "last_fingerprint": git_snap["fingerprint"]},
                )
                print(
                    f"[CIRCUIT_BREAKER]: Session '{session_key}' reached max_rounds={args.max_rounds}.\n"
                    f"Decision brief written to: {brief}"
                )
                return EXIT_MAX_ROUNDS

            if (
                not args.force
                and not args.rebuttal
                and not args.decision
                and not args.dry_run
                and existing.get("last_fingerprint") == git_snap["fingerprint"]
                and existing.get("last_verdict") in ("NEEDS_REVISION", "PASS_DONE")
            ):
                print(
                    f"[ANTI_SPIN]: Workspace fingerprint ({git_snap['fingerprint']}) is unchanged since round {current_round}. "
                    "Apply code/test updates first, or pass --rebuttal / --decision / --force."
                )
                return EXIT_NO_CHANGES

            if args.summary_file:
                summary_text = args.summary_file.read_text(encoding="utf-8")
            elif args.summary is not None:
                summary_text = args.summary
            elif not sys.stdin.isatty():
                summary_text = sys.stdin.read()
            elif args.decision:
                summary_text = "Applying authoritative human decision."
            else:
                raise CDPError("Missing summary: pass --summary, --summary-file, --decision, or pipe via stdin.")

            if not summary_text.strip():
                raise CDPError("Summary text cannot be empty.")

            next_round = current_round + 1
            prompt_text, bundle_path, security_findings, clean_diff = build_prompt_and_bundle(
                lang=args.lang,
                preset=effective_preset,
                round_num=next_round,
                context_mode=args.context,
                git_snap=git_snap,
                summary=summary_text,
                decision=args.decision,
                mention_github=not args.no_github_mention,
                log_dir=log_dir,
                redact=args.redact,
            )
            if security_findings and not args.redact:
                print("[SECRET_SCAN_BLOCKED]: Outbound review blocked by sensitive content check:", file=sys.stderr)
                for item in security_findings:
                    print(f"  - {item}", file=sys.stderr)
                print(
                    "Remove/exclude sensitive files or secrets, or pass --redact to strip sensitive file diffs and mask inline secrets.",
                    file=sys.stderr,
                )
                return EXIT_SECRET_BLOCKED

            if args.dry_run:
                print(f"=== ORBIT DRY RUN (session={session_key}, round={next_round}) ===")
                if bundle_path:
                    print(f"[Attachment Bundle]: {bundle_path} ({bundle_path.stat().st_size} bytes)")
                print(prompt_text)
                return EXIT_PASS_DONE

            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / f"round-{next_round:02d}-prompt.md").write_text(prompt_text, encoding="utf-8")
        else:
            next_round = max(1, current_round)

        ensure_reviewer_browser(args.port, args.profile_dir, auto_launch=not args.no_auto_launch)
        target, is_new_thread, expected_thread_url = open_or_reuse_tab(
            args.port, existing if existing else None
        )
        ws_url = target.get("webSocketDebuggerUrl")
        if not ws_url:
            raise CDPError(f"Target {target.get('id')} has no webSocketDebuggerUrl (close DevTools on that tab).")

        with CDPSession(ws_url, timeout=30.0) as cdp:
            cdp.call("Page.enable")
            pre_state = wait_for_composer(cdp, selectors, timeout=30.0)

            # Guard against tab drift: if user navigated the bound tab away from expected thread ID, navigate back
            if expected_thread_url:
                expected_tid = extract_thread_id(expected_thread_url)
                live_tid = extract_thread_id(str(pre_state.get("href") or ""))
                if expected_tid and live_tid != expected_tid:
                    cdp.call("Page.navigate", {"url": expected_thread_url})
                    time.sleep(1.0)
                    pre_state = wait_for_composer(cdp, selectors, timeout=30.0)

            baseline_count = int(pre_state.get("responseCount", 0))
            baseline_last = str(pre_state.get("lastResponse") or "")

            if args.collect_only:
                baseline_count = max(0, baseline_count - 1)
                baseline_last = ""
            else:
                if is_new_thread:
                    if switch_gemini_mode(cdp, selectors, args.mode):
                        pre_state = inspect_page_state(cdp, selectors)
                        baseline_count = int(pre_state.get("responseCount", 0))
                        baseline_last = str(pre_state.get("lastResponse") or "")
                target_model = (args.model or "").strip()
                if target_model and target_model.lower() not in ("auto", "default", "none"):
                    switched_ok, switched_model = switch_gemini_model(cdp, selectors, target_model)
                    if not switched_ok:
                        print(
                            f"[MODEL_WARNING]: Could not switch Gemini web model to '{target_model}' (active='{switched_model or 'unknown'}').",
                            file=sys.stderr,
                        )
                    pre_state = inspect_page_state(cdp, selectors)
                    baseline_count = int(pre_state.get("responseCount", 0))
                    baseline_last = str(pre_state.get("lastResponse") or "")
                active_model = str(pre_state.get("activeModel") or "")
                if args.expect_model and active_model and args.expect_model.lower() not in active_model.lower():
                    print(
                        f"[MODEL_WARNING]: Active Gemini web model '{active_model}' does not match --expect-model '{args.expect_model}'.",
                        file=sys.stderr,
                    )
                if bundle_path is not None:
                    uploaded = upload_attachment_via_cdp(cdp, selectors, bundle_path)
                    if not uploaded:
                        # Graceful fallback if page has no file input: inline sanitized diff (never raw diff_patch!)
                        fallback_diff = clean_diff[:8000]
                        if fallback_diff:
                            prompt_text += f"\n```diff\n{fallback_diff}\n```\n"
                submit_prompt(cdp, selectors, prompt_text)

                live_href = str(pre_state.get("href") or GEMINI_APP_URL)
                for _ in range(16):
                    time.sleep(0.5)
                    candidate_href = str(cdp.eval_js("location.href") or "")
                    if extract_thread_id(candidate_href):
                        live_href = candidate_href
                        break

                store.upsert(
                    session_key,
                    {
                        "mode": args.mode,
                        "preset": effective_preset,
                        "tab_id": target.get("id"),
                        "thread_url": live_href,
                        "round": next_round,
                        "repo": git_snap["repo_url"],
                        "branch": git_snap["branch"],
                        "last_commit": git_snap["commit"],
                        "last_fingerprint": git_snap["fingerprint"],
                    },
                )

            reply_text, final_href, approval_kw, err_banner = poll_for_response(
                cdp,
                selectors,
                baseline_count=baseline_count,
                baseline_last_text=baseline_last,
                mode=args.mode,
                timeout_sec=args.timeout,
            )

            verdict = parse_verdict(reply_text)
            # P0 Fix: Never treat UNKNOWN as PASS. Auto-retry once in the same thread if no error banner
            if verdict == "UNKNOWN" and not approval_kw and not err_banner and not args.no_format_retry:
                pack = load_prompt_pack(args.lang)
                retry_baseline_state = inspect_page_state(cdp, selectors)
                submit_prompt(cdp, selectors, pack["format_retry_prompt"])
                reply_text, final_href, approval_kw, err_banner = poll_for_response(
                    cdp,
                    selectors,
                    baseline_count=int(retry_baseline_state.get("responseCount", 0)),
                    baseline_last_text=str(retry_baseline_state.get("lastResponse") or ""),
                    mode=args.mode,
                    timeout_sec=min(180.0, args.timeout),
                )
                verdict = parse_verdict(reply_text)

        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / f"round-{next_round:02d}-reply.md").write_text(reply_text, encoding="utf-8")

        effective_thread_url = final_href if extract_thread_id(final_href) else str(existing.get("thread_url") or final_href)

        if approval_kw:
            store.upsert(
                session_key,
                {
                    "tab_id": target.get("id"),
                    "thread_url": effective_thread_url,
                    "round": next_round,
                    "last_verdict": "NEEDS_USER_ACTION",
                    "last_fingerprint": git_snap["fingerprint"],
                },
            )
            print(
                f"[NEEDS_USER_APPROVAL]: Gemini {args.mode} paused on browser confirmation ('{approval_kw}').\n"
                f"Thread URL: {effective_thread_url}\n"
                "Approve in Reviewer Chrome, then resume with --collect-only."
            )
            return EXIT_NEEDS_USER_ACTION

        if err_banner and verdict == "UNKNOWN":
            store.upsert(
                session_key,
                {
                    "tab_id": target.get("id"),
                    "thread_url": effective_thread_url,
                    "round": next_round,
                    "last_verdict": "VERDICT_UNKNOWN",
                    "last_fingerprint": git_snap["fingerprint"],
                },
            )
            print(f"[GEMINI_WEB_ERROR]: Detected web error banner ('{err_banner}') at {effective_thread_url}", file=sys.stderr)
            return EXIT_VERDICT_UNKNOWN

        stored_verdict = "VERDICT_UNKNOWN" if verdict == "UNKNOWN" else verdict
        active_model = str(pre_state.get("activeModel") or existing.get("last_model") or "")
        record = store.upsert(
            session_key,
            {
                "mode": args.mode,
                "preset": effective_preset,
                "tab_id": target.get("id"),
                "thread_url": effective_thread_url,
                "round": next_round,
                "last_verdict": stored_verdict,
                "last_model": active_model,
                "last_commit": git_snap["commit"],
                "last_fingerprint": git_snap["fingerprint"],
            },
        )
        # Reset Stop-hook nudge counter whenever orbit.py actually runs
        auto_store = LockedJsonStore(data_dir / "autopilot.json")
        if auto_store.get(session_key):
            auto_store.upsert(session_key, {"consecutive_hook_nudges": 0})

        if verdict == "NEEDS_HUMAN_DECISION":
            brief = write_decision_brief(
                log_dir,
                work_dir=work_dir,
                session_key=session_key,
                round_num=next_round,
                verdict=verdict,
                thread_url=effective_thread_url,
                reply_text=reply_text,
            )
            print(reply_text)
            print(f"\n[DECISION_BRIEF]: {brief}")
            print(
                f"<!-- orbit: session={session_key} round={record['round']}/{args.max_rounds} "
                f"verdict={verdict} thread={effective_thread_url} -->"
            )
            return EXIT_NEEDS_HUMAN_DECISION

        print(reply_text)
        print(
            f"\n<!-- orbit: session={session_key} round={record['round']}/{args.max_rounds} "
            f"verdict={verdict} thread={effective_thread_url} -->"
        )
        return verdict_to_exit_code(verdict)

    except CDPError as exc:
        print(f"[CDP_ERROR]: {exc}", file=sys.stderr)
        return EXIT_CDP_ERROR


if __name__ == "__main__":
    sys.exit(main())
