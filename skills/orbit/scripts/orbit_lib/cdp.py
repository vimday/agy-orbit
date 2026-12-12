"""Pure-stdlib Chrome DevTools Protocol (HTTP + RFC 6455 WebSocket) client."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import platform
import shutil
import socket
import struct
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .constants import GEMINI_APP_URL, THREAD_URL_RE

NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class CDPError(RuntimeError):
    """Raised when Chrome DevTools Protocol communication fails."""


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

        try:
            self._sock = socket.create_connection((host, port), timeout=timeout)
            self._buffer = bytearray()
            self._handshake(host, port, path)
        except CDPError:
            raise
        except OSError as exc:
            raise CDPError(f"Failed to connect to CDP WebSocket {ws_url}: {exc}") from exc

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
            except OSError as exc:
                raise CDPError(f"WebSocket read failed: {exc}") from exc
            if not chunk:
                raise CDPError("WebSocket connection closed unexpectedly")
            self._buffer.extend(chunk)
        out = bytes(self._buffer[:n])
        del self._buffer[:n]
        return out

    def set_timeout(self, timeout: Optional[float]) -> None:
        """Set underlying socket timeout in seconds."""
        self._sock.settimeout(timeout)

    def get_timeout(self) -> Optional[float]:
        """Return underlying socket timeout in seconds."""
        return self._sock.gettimeout()

    def send_text(self, text: str) -> None:
        """Send a masked RFC 6455 text frame."""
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
        try:
            self._sock.sendall(bytes(header) + masked)
        except OSError as exc:
            raise CDPError(f"WebSocket send failed: {exc}") from exc

    def _send_control(self, opcode: int, payload: bytes = b"") -> None:
        mask_key = os.urandom(4)
        header = bytearray([0x80 | (opcode & 0x0F), 0x80 | min(len(payload), 125)])
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload[:125]))
        try:
            self._sock.sendall(bytes(header) + masked)
        except OSError as exc:
            raise CDPError(f"WebSocket control frame send failed: {exc}") from exc

    def recv_text(self) -> str:
        """Read next complete text frame, transparently replying to Ping frames."""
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
        """Send WebSocket close frame and close underlying socket."""
        with contextlib.suppress(Exception):
            self._send_control(0x8)
        with contextlib.suppress(Exception):
            self._sock.close()


class CDPSession:
    """JSON-RPC session over a Chrome DevTools WebSocket with async event buffering."""

    def __init__(self, ws_url: str, timeout: float = 30.0) -> None:
        self._ws = WebSocketConnection(ws_url, timeout=timeout)
        self._next_id = 1
        self._events: List[Dict[str, Any]] = []

    def _push_event(self, data: Dict[str, Any]) -> None:
        self._events.append(data)
        if len(self._events) > 200:
            self._events = self._events[-200:]

    def call(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Invoke a CDP JSON-RPC method and return its result dictionary."""
        req_id = self._next_id
        self._next_id += 1
        message: Dict[str, Any] = {"id": req_id, "method": method}
        if params:
            message["params"] = params
        self._ws.send_text(json.dumps(message))

        while True:
            try:
                raw = self._ws.recv_text()
            except socket.timeout as exc:
                raise CDPError(f"CDP {method} timed out waiting for browser response") from exc
            data = json.loads(raw)
            if not isinstance(data, dict):
                continue
            if "method" in data and "id" not in data:
                self._push_event(data)
                continue
            if data.get("id") == req_id:
                if "error" in data:
                    raise CDPError(f"CDP {method} error: {data['error']}")
                result = data.get("result", {})
                return result if isinstance(result, dict) else {}

    def wait_for_event(self, method: str, timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        """Wait for a buffered or incoming CDP event matching method name."""
        for idx, ev in enumerate(self._events):
            if ev.get("method") == method:
                self._events.pop(idx)
                params = ev.get("params", {})
                return params if isinstance(params, dict) else {}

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
                if isinstance(data, dict) and "method" in data and "id" not in data:
                    if data.get("method") == method:
                        params = data.get("params", {})
                        return params if isinstance(params, dict) else {}
                    self._push_event(data)
        finally:
            self._ws.set_timeout(orig_timeout)

    def eval_js(self, expression: str) -> Any:
        """Evaluate a JS expression via Runtime.evaluate and return its deserialized value."""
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
        result_obj = res.get("result", {})
        return result_obj.get("value") if isinstance(result_obj, dict) else None

    def set_focus_emulation(self, enabled: bool = True) -> None:
        """Enable Chromium focus emulation so background tabs handle edits/clicks reliably."""
        with contextlib.suppress(CDPError):
            self.call("Emulation.setFocusEmulationEnabled", {"enabled": enabled})

    def close(self) -> None:
        """Close the underlying WebSocket connection."""
        self._ws.close()

    def __enter__(self) -> CDPSession:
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
    """Locate Chromium-based browser binary across macOS, Linux, and Windows."""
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
        linux_bins = [
            "google-chrome",
            "google-chrome-stable",
            "chromium",
            "chromium-browser",
            "brave-browser",
            "microsoft-edge",
            "microsoft-edge-stable",
        ]
        candidates = [f"/usr/bin/{name}" for name in linux_bins]
        for name in linux_bins:
            found = shutil.which(name)
            if found and found not in candidates:
                candidates.append(found)
    elif sys_name == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        prog = os.environ.get("PROGRAMFILES", r"C:\Program Files").strip()
        prog_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)").strip()
        win_specs = [
            (prog, r"Google\Chrome\Application\chrome.exe"),
            (prog_x86, r"Google\Chrome\Application\chrome.exe"),
            (local_app, r"Google\Chrome\Application\chrome.exe"),
            (prog, r"Microsoft\Edge\Application\msedge.exe"),
            (prog_x86, r"Microsoft\Edge\Application\msedge.exe"),
            (local_app, r"Microsoft\Edge\Application\msedge.exe"),
            (prog, r"BraveSoftware\Brave-Browser\Application\brave.exe"),
            (prog_x86, r"BraveSoftware\Brave-Browser\Application\brave.exe"),
            (local_app, r"BraveSoftware\Brave-Browser\Application\brave.exe"),
        ]
        candidates = [os.path.join(base, rel) for base, rel in win_specs if base]
    for path in candidates:
        if path and Path(path).exists():
            return path
    return None


def ensure_reviewer_browser(port: int, profile_dir: Path, auto_launch: bool = True) -> Dict[str, Any]:
    """Verify CDP port is listening or launch an isolated Reviewer Chrome profile."""
    try:
        info = cdp_http_json(port, "/json/version", timeout=2.0)
        return info if isinstance(info, dict) else {}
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
    if platform.system() == "Windows":
        creation_flags = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
        startupinfo: Any = None
        if startupinfo_cls is not None:
            startupinfo = startupinfo_cls()
            startupinfo.dwFlags |= int(getattr(subprocess, "STARTF_USESHOWWINDOW", 1))
            startupinfo.wShowWindow = 1  # SW_SHOWNORMAL
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
            startupinfo=startupinfo,
        )
    else:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    deadline = time.monotonic() + 15.0
    last_err: Optional[Exception] = None
    while time.monotonic() < deadline:
        time.sleep(0.4)
        try:
            info = cdp_http_json(port, "/json/version", timeout=2.0)
            return info if isinstance(info, dict) else {}
        except CDPError as exc:
            last_err = exc
    raise CDPError(f"Launched Chrome, but CDP port {port} did not become ready: {last_err}")


def extract_thread_id(url: str) -> Optional[str]:
    """Extract persistent Gemini Web `/app/<thread_id>` token from URL."""
    match = THREAD_URL_RE.match(url.strip())
    return match.group(1) if match else None


def create_new_tab(port: int, url: str) -> Dict[str, Any]:
    """Open a new Chrome tab via CDP HTTP PUT or Target.createTarget fallback."""
    encoded = urllib.parse.quote(url, safe=":/?&=#")
    try:
        created = cdp_http_json(port, f"/json/new?{encoded}", method="PUT")
        if isinstance(created, dict):
            return created
    except CDPError:
        pass

    version_info = cdp_http_json(port, "/json/version")
    browser_ws = version_info.get("webSocketDebuggerUrl") if isinstance(version_info, dict) else None
    if not isinstance(browser_ws, str) or not browser_ws:
        raise CDPError("Unable to open new Chrome tab via /json/new or browser WebSocket")
    with CDPSession(browser_ws) as browser_cdp:
        res = browser_cdp.call("Target.createTarget", {"url": url})
        target_id = res.get("targetId")
    targets = cdp_http_json(port, "/json/list")
    if isinstance(targets, list):
        for page in targets:
            if isinstance(page, dict) and page.get("id") == target_id:
                return page
    raise CDPError("Created target via browser CDP, but target was not found in /json/list")


def _is_generic_gemini_title(title: str) -> bool:
    """Return True for placeholder/unhydrated Gemini tab titles."""
    cleaned = title.strip().lower()
    return cleaned in ("", "google gemini", "gemini")


def _select_best_matching_tab(
    pages: List[Dict[str, Any]],
    saved_tid: str,
    saved_tab_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Prefer hydrated exact tab match when multiple Chrome tabs share the same thread URL."""
    matching = [p for p in pages if extract_thread_id(str(p.get("url", ""))) == saved_tid]
    if not matching:
        return None
    if len(matching) == 1:
        return matching[0]

    def _rank(item: Tuple[int, Dict[str, Any]]) -> Tuple[int, int, int]:
        idx, page = item
        hydrated_title = 0 if not _is_generic_gemini_title(str(page.get("title") or "")) else 1
        same_id = 0 if (saved_tab_id and page.get("id") == saved_tab_id) else 1
        return (hydrated_title, same_id, idx)

    return min(enumerate(matching), key=_rank)[1]


def close_tab(port: int, tab_id: str) -> bool:
    """Close a Chrome tab by target ID via direct local CDP HTTP or Target.closeTarget."""
    clean_id = tab_id.strip()
    if not clean_id:
        return False
    url = f"http://127.0.0.1:{port}/json/close/{urllib.parse.quote(clean_id, safe='')}"
    req = urllib.request.Request(url, method="GET")
    try:
        with NO_PROXY_OPENER.open(req, timeout=3.0) as resp:
            status = getattr(resp, "status", 200)
            if 200 <= int(status) < 300:
                return True
    except (urllib.error.URLError, TimeoutError, OSError):
        pass

    try:
        version_info = cdp_http_json(port, "/json/version", timeout=3.0)
        browser_ws = version_info.get("webSocketDebuggerUrl") if isinstance(version_info, dict) else None
        if isinstance(browser_ws, str) and browser_ws:
            with CDPSession(browser_ws, timeout=5.0) as browser_cdp:
                res = browser_cdp.call("Target.closeTarget", {"targetId": clean_id})
                return bool(res.get("success", True))
    except CDPError:
        return False
    return False


def prune_duplicate_zombie_tabs(
    port: int,
    thread_url: Optional[str],
    keep_tab_id: Optional[str],
) -> int:
    """Close duplicate unloaded/placeholder tabs ('Google Gemini') sharing the same thread ID."""
    tid = extract_thread_id(thread_url or "")
    if not tid:
        return 0
    try:
        raw_targets = cdp_http_json(port, "/json/list", timeout=3.0)
    except CDPError:
        return 0
    if not isinstance(raw_targets, list):
        return 0
    matching = [
        t
        for t in raw_targets
        if isinstance(t, dict) and t.get("type") == "page" and extract_thread_id(str(t.get("url", ""))) == tid
    ]
    if len(matching) <= 1:
        return 0

    kept = next((p for p in matching if keep_tab_id and p.get("id") == keep_tab_id), None)
    if kept is None:
        kept = _select_best_matching_tab(matching, tid, keep_tab_id)
    if kept is None:
        return 0
    kept_id = str(kept.get("id") or "")
    has_hydrated_peer = any(not _is_generic_gemini_title(str(p.get("title") or "")) for p in matching)
    if not has_hydrated_peer and not kept_id:
        return 0

    closed = 0
    for page in matching:
        pid = str(page.get("id") or "")
        if not pid or pid == kept_id:
            continue
        if _is_generic_gemini_title(str(page.get("title") or "")) and close_tab(port, pid):
            closed += 1
    return closed


def count_matching_thread_tabs(port: int, thread_url: Optional[str]) -> int:
    """Return number of open Chrome page tabs pointing to the same Gemini thread ID."""
    tid = extract_thread_id(thread_url or "")
    if not tid:
        return 0
    try:
        raw_targets = cdp_http_json(port, "/json/list", timeout=3.0)
    except CDPError:
        return 0
    if not isinstance(raw_targets, list):
        return 0
    return sum(
        1
        for t in raw_targets
        if isinstance(t, dict) and t.get("type") == "page" and extract_thread_id(str(t.get("url", ""))) == tid
    )


def find_bound_tab_ws_url(
    port: int,
    saved_tab_id: Optional[str],
    thread_url: Optional[str],
) -> Optional[str]:
    """Re-discover WebSocket URL for a bound tab after a transient CDP disconnect."""
    try:
        raw_targets = cdp_http_json(port, "/json/list", timeout=5.0)
    except CDPError:
        return None
    if not isinstance(raw_targets, list):
        return None
    pages = [t for t in raw_targets if isinstance(t, dict) and t.get("type") == "page"]
    saved_tid = extract_thread_id(thread_url or "")
    if saved_tid:
        best = _select_best_matching_tab(pages, saved_tid, saved_tab_id)
        if best and isinstance(best.get("webSocketDebuggerUrl"), str):
            return str(best["webSocketDebuggerUrl"])
    if saved_tab_id:
        for page in pages:
            if page.get("id") == saved_tab_id and isinstance(page.get("webSocketDebuggerUrl"), str):
                return str(page["webSocketDebuggerUrl"])
    return None


def open_or_reuse_tab(
    port: int,
    existing_record: Optional[Dict[str, Any]],
    *,
    reuse_any_gemini: bool = False,
) -> Tuple[Dict[str, Any], bool, Optional[str]]:
    """Return (target_dict, is_new_conversation, expected_thread_url)."""
    raw_targets = cdp_http_json(port, "/json/list")
    pages = [t for t in raw_targets if isinstance(t, dict) and t.get("type") == "page"]

    if existing_record:
        saved_tab_id = existing_record.get("tab_id")
        saved_url = str(existing_record.get("thread_url") or "")
        saved_tid = extract_thread_id(saved_url)

        if saved_tid:
            best = _select_best_matching_tab(
                pages,
                saved_tid,
                str(saved_tab_id) if isinstance(saved_tab_id, str) else None,
            )
            if best is not None:
                return best, False, saved_url
            for page in pages:
                if page.get("id") == saved_tab_id and "gemini.google.com" in str(page.get("url", "")):
                    return page, False, saved_url
            return create_new_tab(port, saved_url), False, saved_url

    if reuse_any_gemini:
        gemini_pages = [p for p in pages if "gemini.google.com" in str(p.get("url", ""))]
        if gemini_pages:
            gemini_pages.sort(
                key=lambda p: 0 if not _is_generic_gemini_title(str(p.get("title") or "")) else 1
            )
            return gemini_pages[0], False, None

    return create_new_tab(port, GEMINI_APP_URL), True, None
