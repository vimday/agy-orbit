#!/usr/bin/env python3
"""Comprehensive end-to-end tests for Orbit v2.0.0 lean CDP transport core."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.server
import io
import json
import os
import platform
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
ORBIT_SCRIPTS_DIR = REPO_ROOT / "skills" / "orbit" / "scripts"
ORBIT_SCRIPT = ORBIT_SCRIPTS_DIR / "orbit.py"
SKILL_MD = REPO_ROOT / "skills" / "orbit" / "SKILL.md"
PLUGIN_JSON = REPO_ROOT / "plugin.json"

if str(ORBIT_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(ORBIT_SCRIPTS_DIR))

import orbit  # noqa: E402
from orbit_lib import browser as orbit_browser  # noqa: E402
from orbit_lib import cdp as orbit_cdp  # noqa: E402
from orbit_lib import config as orbit_config  # noqa: E402


class MockCDPServer:
    """In-process Chrome CDP HTTP + RFC 6455 WebSocket mock server."""

    def __init__(self) -> None:
        self.tabs: Dict[str, Dict[str, Any]] = {}
        self.reply_queue: List[str] = []
        self.default_reply: str = "Reviewed the patch cleanly. Ready to proceed."
        self.approval_keyword: Optional[str] = None
        self.error_banner: Optional[str] = None
        self.active_model: str = "Gemini 4 Neon"
        self.query_selector_node_id: int = 42
        self.emit_file_chooser_backend_id: Optional[int] = None
        self.intercept_file_chooser_history: List[bool] = []
        self.upload_calls: List[Dict[str, Any]] = []
        self.submitted_chunks: List[str] = []
        self.navigated_urls: List[str] = []
        self.uploaded_files: List[List[str]] = []
        self.mode_switches: List[str] = []
        self.model_switches: List[str] = []
        self.thinking_switches: List[str] = []
        self.available_models: List[str] = ["Carbon", "Neon"]
        self.available_thinking: List[str] = ["低 快速、高效", "中 深度适中", "高 超级详尽"]
        self.standalone_thinking_present: bool = True
        self.nested_thinking_present: bool = False
        self.github_import_enabled: bool = True
        self._import_dialog_open: bool = False
        self._import_input_focused: bool = False
        self._import_buf: List[str] = []
        self.imported_repo_urls: List[str] = []
        self._repo_attached: bool = False
        self.import_input_hydrate_after: int = 0
        self._import_input_polls: int = 0
        self.import_dialog_error: str = ""
        self.import_dialog_closed_count: int = 0
        self.preserved_existing_flags: List[bool] = []
        self.hydrate_after: int = 0
        self._state_polls: int = 0
        self.mode_toggle_present: bool = True
        self.active_mode: str = "chat"
        self._open_menu_kind: str = ""
        self.chrome_error_navs_remaining: int = 0
        self.chrome_error_text: str = "ERR_CONNECTION_CLOSED"
        self.upload_probe_status: str = "attached"
        self.upload_error_tooltip: str = ""
        self.clear_uploads_clears_error: bool = True
        self.send_ready_after: int = 0
        self._send_polls: int = 0
        self.send_button_disabled: bool = False
        self.send_button_tooltip: str = ""
        self.send_clicks_ignored: bool = False
        self.page_hint: str = ""
        self.file_input_nodes: Optional[List[Dict[str, Any]]] = None
        self.inspected_tab_ids: List[str] = []
        self.focus_emulation_calls: List[bool] = []
        self.bring_to_front_count: int = 0
        self.mouse_click_count: int = 0
        self.mouse_click_submits: bool = False
        self.closed_tab_ids: List[str] = []
        self.import_confirm_clicks_ignored: bool = False
        self.import_mouse_click_attaches: bool = False
        self.drop_ws_once: bool = False
        self._ws_state_eval_count: int = 0

        self._ws_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._ws_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._ws_sock.bind(("127.0.0.1", 0))
        self._ws_sock.listen(8)
        self.ws_port = self._ws_sock.getsockname()[1]
        self._stop = threading.Event()

        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path == "/json/version":
                    self._send_json(
                        {
                            "Browser": "Chrome/146.0.0.0",
                            "webSocketDebuggerUrl": f"ws://127.0.0.1:{parent.ws_port}/devtools/browser/mock",
                        }
                    )
                elif self.path == "/json/list":
                    self._send_json(
                        [{k: v for k, v in t.items() if not k.startswith("_")} for t in parent.tabs.values()]
                    )
                elif self.path.startswith("/json/close/"):
                    cid = urllib.parse.unquote(self.path.split("/json/close/", 1)[1])
                    parent.tabs.pop(cid, None)
                    parent.closed_tab_ids.append(cid)
                    body = b"Target is closing"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_error(404)

            def do_PUT(self) -> None:
                if self.path.startswith("/json/new?"):
                    raw_url = urllib.parse.unquote(self.path.split("/json/new?", 1)[1])
                    idx = len(parent.tabs) + 1
                    tab_id = f"tab-{idx:04d}"
                    init_url = (
                        "chrome-error://chromewebdata/" if parent.chrome_error_navs_remaining > 0 else raw_url
                    )
                    tab = {
                        "id": tab_id,
                        "type": "page",
                        "url": init_url,
                        "webSocketDebuggerUrl": f"ws://127.0.0.1:{parent.ws_port}/devtools/page/{tab_id}",
                        "_responses": [],
                    }
                    parent.tabs[tab_id] = tab
                    self._send_json({k: v for k, v in tab.items() if not k.startswith("_")})
                else:
                    self.send_error(404)

            def _send_json(self, obj: Any) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http_port = self._http.server_address[1]
        self._http_thread = threading.Thread(target=self._http.serve_forever, daemon=True)
        self._ws_thread = threading.Thread(target=self._accept_ws_loop, daemon=True)
        self._http_thread.start()
        self._ws_thread.start()

    def close(self) -> None:
        self._stop.set()
        self._http.shutdown()
        self._http.server_close()
        with contextlib.suppress(Exception):
            self._ws_sock.close()

    def _accept_ws_loop(self) -> None:
        self._ws_sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._ws_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_ws_client, args=(conn,), daemon=True).start()

    @staticmethod
    def _ws_send(conn: socket.socket, text: str, opcode: int = 0x1) -> None:
        data = text.encode("utf-8")
        header = bytearray([0x80 | opcode])
        n = len(data)
        if n < 126:
            header.append(n)
        elif n < 65536:
            header.append(126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", n))
        conn.sendall(bytes(header) + data)

    @staticmethod
    def _ws_recv(conn: socket.socket) -> Tuple[int, str]:
        def read_exact(size: int) -> bytes:
            buf = bytearray()
            while len(buf) < size:
                chunk = conn.recv(size - len(buf))
                if not chunk:
                    raise EOFError
                buf.extend(chunk)
            return bytes(buf)

        b1, b2 = read_exact(2)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", read_exact(2))
        elif length == 127:
            (length,) = struct.unpack("!Q", read_exact(8))
        mask = read_exact(4) if masked else b""
        payload = read_exact(length)
        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return opcode, payload.decode("utf-8", errors="replace")

    def _handle_ws_client(self, conn: socket.socket) -> None:
        try:
            req = b""
            while b"\r\n\r\n" not in req:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                req += chunk
            hdr_text = req.decode("latin1")
            path = hdr_text.split("\r\n", 1)[0].split(" ")[1]
            tab_id = path.rsplit("/", 1)[-1]
            tab = self.tabs.get(tab_id, {"id": tab_id, "url": orbit.GEMINI_APP_URL, "_responses": []})

            key_match = re.search(r"Sec-WebSocket-Key:\s*(\S+)", hdr_text, re.IGNORECASE)
            assert key_match
            accept = base64.b64encode(
                hashlib.sha1(
                    (key_match.group(1) + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                ).digest()
            ).decode("ascii")
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )

            self._ws_send(conn, "ping", opcode=0x9)
            cur_buf: List[str] = []

            while not self._stop.is_set():
                opcode, raw = self._ws_recv(conn)
                if opcode == 0x8:
                    break
                if opcode == 0xA:
                    continue
                msg = json.loads(raw)
                req_id = msg["id"]
                method = msg["method"]
                params = msg.get("params", {})

                if method == "Page.navigate":
                    url = params["url"]
                    self.navigated_urls.append(url)
                    if self.chrome_error_navs_remaining > 0:
                        self.chrome_error_navs_remaining -= 1
                    tab["url"] = (
                        "chrome-error://chromewebdata/" if self.chrome_error_navs_remaining > 0 else url
                    )
                    self.send_button_disabled = False
                    self.send_button_tooltip = ""
                    tab["_send_button_state"] = "ready"
                    tab["_is_generating"] = False
                    tab["_has_stop_button"] = False
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
                elif method == "DOM.getDocument":
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {"root": {"nodeId": 1}}}))
                elif method == "DOM.querySelectorAll":
                    ids = (
                        [int(n["nodeId"]) for n in self.file_input_nodes]
                        if self.file_input_nodes is not None
                        else []
                    )
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {"nodeIds": ids}}))
                elif method == "DOM.getAttributes":
                    nid = int(params.get("nodeId", 0))
                    attrs: List[str] = []
                    if self.file_input_nodes:
                        for node in self.file_input_nodes:
                            if int(node["nodeId"]) == nid:
                                attrs = ["accept", str(node.get("accept", ""))]
                                break
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {"attributes": attrs}}))
                elif method == "DOM.querySelector":
                    self._ws_send(
                        conn, json.dumps({"id": req_id, "result": {"nodeId": self.query_selector_node_id}})
                    )
                elif method == "Page.setInterceptFileChooserDialog":
                    self.intercept_file_chooser_history.append(bool(params.get("enabled")))
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
                elif method == "DOM.setFileInputFiles":
                    files = params.get("files", [])
                    self.uploaded_files.append(files)
                    self.upload_calls.append(
                        {
                            "files": files,
                            "nodeId": params.get("nodeId"),
                            "backendNodeId": params.get("backendNodeId"),
                        }
                    )
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
                elif method == "Input.insertText":
                    text = params.get("text", "")
                    if self._import_dialog_open and self._import_input_focused:
                        self._import_buf.append(text)
                    else:
                        cur_buf.append(text)
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
                elif method == "Input.dispatchKeyEvent":
                    if params.get("type") == "keyDown" and params.get("modifiers") == 8:
                        cur_buf.append("\n")
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
                elif method == "Emulation.setFocusEmulationEnabled":
                    self.focus_emulation_calls.append(bool(params.get("enabled")))
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
                elif method == "Page.bringToFront":
                    self.bring_to_front_count += 1
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
                elif method == "Input.dispatchMouseEvent":
                    if params.get("type") == "mouseReleased":
                        self.mouse_click_count += 1
                        if self._import_dialog_open and self.import_mouse_click_attaches:
                            self._import_dialog_open = False
                            self._import_input_focused = False
                            self.imported_repo_urls.append("".join(self._import_buf))
                            self._import_buf.clear()
                            self._repo_attached = True
                        elif self.mouse_click_submits:
                            self.submitted_chunks.append("".join(cur_buf))
                            cur_buf.clear()
                            if not orbit.extract_thread_id(tab["url"]):
                                tab["url"] = (
                                    f"https://gemini.google.com/app/threadid_{tab['id'].replace('-', '')}"
                                )
                            reply = self.reply_queue.pop(0) if self.reply_queue else self.default_reply
                            tab["_responses"].append(reply)
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
                elif method == "Runtime.evaluate":
                    expr = params.get("expression", "")
                    if (
                        self.drop_ws_once
                        and len(self.submitted_chunks) >= 2
                        and "hasComposer" in expr
                        and "responseCount" in expr
                    ):
                        self._ws_state_eval_count += 1
                        if self._ws_state_eval_count >= 2:
                            self.drop_ws_once = False
                            break
                    val = self._eval_js(tab, expr, cur_buf)
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {"result": {"value": val}}}))
                    if (
                        "Upload" in expr
                        and "aria-label" in expr
                        and self.emit_file_chooser_backend_id is not None
                        and self.intercept_file_chooser_history
                        and self.intercept_file_chooser_history[-1]
                    ):
                        self._ws_send(
                            conn,
                            json.dumps(
                                {
                                    "method": "Page.fileChooserOpened",
                                    "params": {
                                        "frameId": "main",
                                        "mode": "selectSingle",
                                        "backendNodeId": self.emit_file_chooser_backend_id,
                                    },
                                }
                            ),
                        )
                else:
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
        except Exception:
            pass
        finally:
            conn.close()

    def _eval_js(self, tab: Dict[str, Any], expr: str, cur_buf: List[str]) -> Any:
        if expr.strip() == "location.href":
            return tab["url"]
        if 'document.execCommand("insertText"' in expr:
            return False
        if "orbitImportConfirmCoords" in expr:
            return {"x": 300.0, "y": 400.0} if self._import_dialog_open else None
        if "r.left + r.width / 2" in expr:
            return {"x": 120.0, "y": 240.0} if self.mouse_click_submits else None
        if "composerProbes" in expr:
            self.inspected_tab_ids.append(str(tab.get("id", "")))
            return {
                "pathPattern": "/app/<REDACTED_THREAD_ID>",
                "composerProbes": [{"selector": "div.ql-editor", "totalMatches": 1, "visibleMatches": 1}],
                "activeModel": self.active_model,
                "sendButtonState": "disabled" if self.send_button_disabled else "ready",
                "sendButtonTooltip": self.send_button_tooltip,
                "userQueryCount": len(tab["_responses"]),
                "responseCount": len(tab["_responses"]),
                "fileInputCount": 1 if self.query_selector_node_id else 0,
            }
        if "hasComposer" in expr and "responseCount" in expr:
            self._state_polls += 1
            hydrated = self._state_polls > self.hydrate_after
            resps: List[str] = tab["_responses"]
            is_chrome_err = self.chrome_error_navs_remaining > 0 or str(tab.get("url", "")).startswith(
                "chrome-error://"
            )
            if is_chrome_err:
                return {
                    "href": "chrome-error://chromewebdata/",
                    "signedOut": False,
                    "hasComposer": False,
                    "composerLength": 0,
                    "isGenerating": False,
                    "hasStopButton": False,
                    "hasProgress": False,
                    "responseCount": len(resps),
                    "lastResponse": resps[-1] if resps else "",
                    "userQueryCount": len(resps),
                    "lastUserQuery": "",
                    "activeModel": "",
                    "sendButtonState": "missing",
                    "sendButtonTooltip": "",
                    "approvalPrompt": None,
                    "errorBanner": None,
                    "chromeError": self.chrome_error_text,
                    "pageHint": self.page_hint,
                }
            btn_state = str(
                tab.get(
                    "_send_button_state",
                    "disabled" if self.send_button_disabled else "ready",
                )
            )
            if self.send_ready_after > 0 and self._send_polls < self.send_ready_after:
                btn_state = "missing"
            return {
                "href": tab["url"],
                "signedOut": False,
                "hasComposer": True,
                "composerLength": len("".join(cur_buf).strip()),
                "isGenerating": bool(tab.get("_is_generating", False)),
                "hasStopButton": bool(tab.get("_has_stop_button", tab.get("_is_generating", False))),
                "hasProgress": False,
                "lastResponseHasActions": bool(tab.get("_last_response_has_actions", False)),
                "lastResponseHasSpinner": bool(tab.get("_last_response_has_spinner", False)),
                "lastResponseThinkingDone": bool(tab.get("_last_response_thinking_done", False)),
                "documentVisibility": str(tab.get("_document_visibility", "visible")),
                "responseCount": len(resps),
                "lastResponse": resps[-1] if resps else "",
                "userQueryCount": len(resps),
                "lastUserQuery": "",
                "activeModel": self.active_model if hydrated else "",
                "sendButtonState": btn_state,
                "sendButtonTooltip": self.send_button_tooltip,
                "approvalPrompt": self.approval_keyword,
                "errorBanner": self.error_banner,
                "chromeError": "",
                "pageHint": self.page_hint,
            }
        if "orbitClearUploads" in expr:
            if self.clear_uploads_clears_error:
                self.send_button_disabled = False
                self.send_button_tooltip = ""
            return True
        if "orbitUploadProbe" in expr:
            if self.upload_probe_status == "failed":
                self.send_button_disabled = True
                self.send_button_tooltip = self.upload_error_tooltip or "请先移除上传失败的内容再提交"
            return {"status": self.upload_probe_status, "tooltip": self.send_button_tooltip}
        if "取消代码导入" in expr:
            self._import_dialog_open = False
            self._import_input_focused = False
            self.import_dialog_closed_count += 1
            return True
        if "dialogOpen" in expr:
            return {
                "dialogOpen": self._import_dialog_open,
                "attached": self._repo_attached,
                "dialogError": self.import_dialog_error,
            }
        if "HTMLInputElement.prototype" in expr:
            self._import_input_polls += 1
            if not self.github_import_enabled or self._import_input_polls <= self.import_input_hydrate_after:
                return ""
            m_url = re.search(r"const url = (.*?);", expr)
            url_val = str(json.loads(m_url.group(1))) if m_url else ""
            self._import_buf = [url_val] if url_val else []
            self._import_input_focused = True
            return "set"
        if "kws.includes(t)" in expr:
            if not self._import_dialog_open:
                return False
            if self.import_confirm_clicks_ignored:
                return True
            if self.import_dialog_error:
                self._import_input_focused = False
                self._import_buf.clear()
                return True
            self._import_dialog_open = False
            self._import_input_focused = False
            self.imported_repo_urls.append("".join(self._import_buf))
            self._import_buf.clear()
            self._repo_attached = True
            return True
        if ("Upload" in expr and "aria-label" in expr) or "Upload files" in expr:
            self._open_menu_kind = "upload"
            return True
        if "mat-button-toggle" in expr:
            if self._state_polls <= self.hydrate_after or not self.mode_toggle_present:
                return "not_found"
            want_mode = "task" if '"Task"' in expr else "chat"
            if self.active_mode == want_mode:
                return "already"
            if "el.click()" in expr:
                self.active_mode = want_mode
                self.mode_switches.append(want_mode)
                return "clicked"
            return "inactive"
        if "bard-mode-menu-button" in expr:
            if self._state_polls <= self.hydrate_after:
                return False
            self._open_menu_kind = "model"
            return True
        if "chosen.click()" not in expr and "thinking" in expr and "reasoning" in expr:
            if not self.standalone_thinking_present or not self.available_thinking:
                return False
            self._open_menu_kind = "thinking"
            return True
        if "chosen.click()" in expr:
            m = re.search(r"const kws = (\[.*?\]);", expr)
            kws: List[str] = json.loads(m.group(1)) if m else []
            if self._open_menu_kind == "model":
                if self.nested_thinking_present and any(
                    sub in kws for sub in ("思考等级", "thinking level", "thinking effort")
                ):
                    self._open_menu_kind = "thinking"
                    return "思考等级"
                for candidate in self.available_models:
                    if any(k in candidate.lower() for k in kws):
                        self.active_model = candidate
                        self.model_switches.append(candidate)
                        return candidate
            elif self._open_menu_kind == "thinking":
                for candidate in self.available_thinking:
                    low_c = candidate.lower()
                    first_tok = low_c.split(" ")[0]
                    if any(first_tok == k or low_c.startswith(k + " ") for k in kws):
                        self.thinking_switches.append(candidate)
                        return candidate
                for candidate in self.available_thinking:
                    low_c = candidate.lower()
                    if any(k in low_c for k in kws):
                        self.thinking_switches.append(candidate)
                        return candidate
            elif self._open_menu_kind == "upload":
                if not self.github_import_enabled:
                    return ""
                if any(k in kws for k in ("更多上传选项", "more upload options")):
                    return "更多上传选项"
                if any(k in kws for k in ("导入代码", "import code")):
                    self._import_dialog_open = True
                    self._import_buf.clear()
                    return "导入代码"
            return ""
        if "selectAllChildren" in expr:
            preserve = "const preserve = true" in expr
            self.preserved_existing_flags.append(preserve)
            if not preserve:
                cur_buf.clear()
            return "nonempty" if (preserve and self._repo_attached) else "ok"
        if "dispatchEvent" in expr and "insertText" in expr and "execCommand" not in expr:
            return True
        if "send-button" in expr:
            self._send_polls += 1
            if self.send_button_disabled:
                return {"status": "disabled", "tooltip": self.send_button_tooltip}
            if self._send_polls <= self.send_ready_after:
                return {"status": "missing", "tooltip": ""}
            if self.send_clicks_ignored:
                return {"status": "clicked", "tooltip": ""}
            self.submitted_chunks.append("".join(cur_buf))
            cur_buf.clear()
            if not orbit.extract_thread_id(tab["url"]):
                tab["url"] = f"https://gemini.google.com/app/threadid_{tab['id'].replace('-', '')}"
            reply = self.reply_queue.pop(0) if self.reply_queue else self.default_reply
            tab["_responses"].append(reply)
            return {"status": "clicked", "tooltip": ""}
        return None


class OrbitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = MockCDPServer()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmpdir.name) / "orbit-data"
        self.orig_env = {
            k: os.environ.get(k)
            for k in (
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
                "XDG_CONFIG_HOME",
                "ORBIT_MODE",
                "ORBIT_MODEL",
                "ORBIT_THINKING",
                "ORBIT_CONTEXT",
                "ORBIT_PRESET",
                "ORBIT_TIMEOUT",
                "ORBIT_EXPECT_MODEL",
                "ORBIT_CDP_PORT",
            )
        }
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:1"
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:1"
        os.environ["ALL_PROXY"] = "socks5://127.0.0.1:1"
        os.environ["XDG_CONFIG_HOME"] = str(Path(self.tmpdir.name) / "xdg-cfg")
        for key in (
            "ORBIT_MODE",
            "ORBIT_MODEL",
            "ORBIT_THINKING",
            "ORBIT_CONTEXT",
            "ORBIT_PRESET",
            "ORBIT_TIMEOUT",
            "ORBIT_EXPECT_MODEL",
            "ORBIT_CDP_PORT",
        ):
            os.environ.pop(key, None)

        self._orig_poll = orbit_browser.poll_for_response
        self._orig_submit = orbit_browser.submit_prompt
        self._orig_wait = orbit_browser.wait_for_composer
        self._orig_sleep = time.sleep

        def fast_poll(*args: Any, **kwargs: Any) -> Any:
            kwargs["poll_interval"] = 0.02
            return self._orig_poll(*args, **kwargs)

        def fast_submit(*args: Any, **kwargs: Any) -> Any:
            kwargs.setdefault("send_wait", 0.5)
            kwargs.setdefault("verify_wait", 0.4)
            return self._orig_submit(*args, **kwargs)

        def fast_wait(*args: Any, **kwargs: Any) -> Any:
            if "timeout" in kwargs and float(kwargs["timeout"]) > 1.5:
                kwargs["timeout"] = 1.5
            return self._orig_wait(*args, **kwargs)

        orbit_browser.poll_for_response = fast_poll
        orbit_browser.submit_prompt = fast_submit
        orbit_browser.wait_for_composer = fast_wait
        time.sleep = lambda s: self._orig_sleep(min(float(s), 0.02))

    def tearDown(self) -> None:
        orbit_browser.poll_for_response = self._orig_poll
        orbit_browser.submit_prompt = self._orig_submit
        orbit_browser.wait_for_composer = self._orig_wait
        time.sleep = self._orig_sleep
        for k, v in self.orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.server.close()
        self.tmpdir.cleanup()

    def _base_args(self, session: str = "conv:uuid-1234") -> List[str]:
        return [
            "--port",
            str(self.server.http_port),
            "--data-dir",
            str(self.data_dir),
            "--no-auto-launch",
            "--session",
            session,
        ]

    def test_proxy_bypass_binding_tab_drift_approval_and_error_banner(self) -> None:
        ws = Path(self.tmpdir.name) / "ws-loop"
        ws.mkdir()

        # Round 1: proxy bypassed + binds session 1-to-1 to new Gemini thread
        self.server.reply_queue.append("Found edge case on line 42.")
        out1 = io.StringIO()
        with contextlib.redirect_stdout(out1):
            rc1 = orbit.main(
                [*self._base_args("conv:loop-1"), "--cwd", str(ws), "-m", "Round 1 initial review"]
            )
        self.assertEqual(rc1, orbit.EXIT_OK)
        self.assertIn("Found edge case on line 42.", out1.getvalue())
        self.assertIn("session=conv:loop-1 round=1", out1.getvalue())

        rec1 = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:loop-1")
        assert rec1 is not None
        bound_thread = str(rec1["thread_url"])
        self.assertTrue(orbit.extract_thread_id(bound_thread))

        # Round 2: simulate accidental tab navigation away from bound thread -> recovers via Page.navigate
        tab_id = str(rec1["tab_id"])
        self.server.tabs[tab_id]["url"] = "https://gemini.google.com/app/wrongtab99999"
        self.server.reply_queue.append("Confirmed fix.")
        rc2 = orbit.main([*self._base_args("conv:loop-1"), "--cwd", str(ws), "-m", "Round 2 verified fix"])
        self.assertEqual(rc2, orbit.EXIT_OK)
        self.assertIn(bound_thread, self.server.navigated_urls)

        # Approval card pauses with exit 2 and recovers with --collect-only
        self.server.approval_keyword = "Allow once"
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc_app = orbit.main(
                [*self._base_args("conv:loop-1"), "--cwd", str(ws), "-m", "Trigger browser approval"]
            )
        self.assertEqual(rc_app, orbit.EXIT_ERROR)
        self.assertIn("[NEEDS_USER_APPROVAL]", err_buf.getvalue())

        self.server.approval_keyword = None
        self.server.tabs[tab_id]["_responses"].append("Approved and completed.")
        out_col = io.StringIO()
        with contextlib.redirect_stdout(out_col):
            rc_col = orbit.main([*self._base_args("conv:loop-1"), "--cwd", str(ws), "--collect-only"])
        self.assertEqual(rc_col, orbit.EXIT_OK)
        self.assertIn("Approved and completed.", out_col.getvalue())

        # Empty reply + web error banner returns EXIT_ERROR (2)
        self.server.error_banner = "Something went wrong"
        self.server.tabs[tab_id]["_responses"] = []
        self.server.reply_queue.clear()
        self.server.reply_queue.append("")
        err_banner_buf = io.StringIO()
        with contextlib.redirect_stderr(err_banner_buf):
            rc_err = orbit.main([*self._base_args("conv:err-1"), "--cwd", str(ws), "-m", "Trigger web error"])
        self.assertEqual(rc_err, orbit.EXIT_ERROR)
        self.assertIn("[GEMINI_WEB_ERROR]", err_banner_buf.getvalue())

    def test_secret_scanner_blocks_and_redact_allows(self) -> None:
        ws = Path(self.tmpdir.name) / "sec-inline"
        ws.mkdir()
        fake_gh = "ghp_" + ("A1b2C3d4E5" * 4)
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc_block = orbit.main([*self._base_args("conv:sec"), "--cwd", str(ws), "-m", f"Token: {fake_gh}"])
        self.assertEqual(rc_block, orbit.EXIT_SECRET_BLOCKED)
        self.assertIn("[SECRET_SCAN_BLOCKED]", err_buf.getvalue())

        rc_ok = orbit.main(
            [*self._base_args("conv:sec"), "--cwd", str(ws), "--redact", "-m", f"Token: {fake_gh}"]
        )
        self.assertEqual(rc_ok, orbit.EXIT_OK)
        self.assertTrue(self.server.submitted_chunks)
        sent = self.server.submitted_chunks[-1]
        self.assertNotIn(fake_gh, sent)
        self.assertIn("[REDACTED:", sent)

    def test_redact_strips_sensitive_file_diffs_completely(self) -> None:
        repo = Path(self.tmpdir.name) / "redact-files-repo"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        (repo / ".orbitignore").write_text("INTERNAL_NOTES.md\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py", ".orbitignore"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

        (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
        (repo / ".env").write_text("DB_PASS=plain_env_secret_999\n", encoding="utf-8")
        (repo / "INTERNAL_NOTES.md").write_text("strategy_weight = 0.87\n", encoding="utf-8")

        rc_block = orbit.main(
            [*self._base_args("conv:redact-file"), "--cwd", str(repo), "--dry-run", "-m", "Check secrets"]
        )
        self.assertEqual(rc_block, orbit.EXIT_SECRET_BLOCKED)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_dry = orbit.main(
                [
                    *self._base_args("conv:redact-file"),
                    "--cwd",
                    str(repo),
                    "--dry-run",
                    "--redact",
                    "-m",
                    "Check redacted dry run",
                ]
            )
        self.assertEqual(rc_dry, orbit.EXIT_OK)
        dry_out = buf.getvalue()
        self.assertNotIn("plain_env_secret_999", dry_out)
        self.assertNotIn("strategy_weight = 0.87", dry_out)
        self.assertIn("[REDACTED_SENSITIVE_FILE:", dry_out)
        self.assertIn("+x = 2", dry_out)

        self.server.reply_queue.append("Bundle verified.")
        rc_up = orbit.main(
            [
                *self._base_args("conv:redact-file-up"),
                "--cwd",
                str(repo),
                "--context",
                "upload",
                "--redact",
                "-m",
                "Check redacted bundle",
            ]
        )
        self.assertEqual(rc_up, orbit.EXIT_OK)
        bundle = self.data_dir / "logs" / "conv_redact-file-up" / "orbit-bundle-r01.md"
        bundle_txt = bundle.read_text(encoding="utf-8")
        self.assertNotIn("plain_env_secret_999", bundle_txt)
        self.assertNotIn("strategy_weight = 0.87", bundle_txt)
        self.assertIn("[REDACTED_SENSITIVE_FILE:", bundle_txt)
        self.assertIn("+x = 2", bundle_txt)

    def test_upload_fallback_never_leaks_unredacted_secrets(self) -> None:
        ws = Path(self.tmpdir.name) / "fallback-ws"
        ws.mkdir()
        subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=ws, check=True, capture_output=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True, capture_output=True)
        (ws / "app.py").write_text("print('ok')\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=ws, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=ws, check=True, capture_output=True)

        fake_secret = "sk-" + ("Z9y8X7w6V5" * 4)
        (ws / "app.py").write_text(f"TOKEN = '{fake_secret}'\n", encoding="utf-8")

        self.server.query_selector_node_id = 0
        self.server.emit_file_chooser_backend_id = None
        rc = orbit.main(
            [
                *self._base_args("conv:fallback-redact"),
                "--cwd",
                str(ws),
                "--context",
                "upload",
                "--redact",
                "-m",
                "Check upload fallback redaction",
            ]
        )
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertTrue(self.server.submitted_chunks)
        sent = self.server.submitted_chunks[-1]
        self.assertNotIn(fake_secret, sent)
        self.assertIn("[REDACTED:", sent)

    def test_secret_glob_precision(self) -> None:
        ws = Path(self.tmpdir.name) / "glob-ws"
        ws.mkdir()
        _, findings_ok = orbit.scan_outbound_payload(
            texts=["clean message"],
            changed_files=["src/secret_scanner.py", "tests/test_secrets.py"],
            repo_root=ws,
            redact=False,
        )
        self.assertEqual(findings_ok, [])

        _, findings_bad = orbit.scan_outbound_payload(
            texts=["clean message"],
            changed_files=[".env.local", "config/prod.secret"],
            repo_root=ws,
            redact=False,
        )
        self.assertEqual(len(findings_bad), 2)

        (ws / ".orbitignore").write_text("INTERNAL_NOTES.md\n", encoding="utf-8")
        _, findings_custom = orbit.scan_outbound_payload(
            texts=["clean message"],
            changed_files=["INTERNAL_NOTES.md"],
            repo_root=ws,
            redact=False,
        )
        self.assertEqual(len(findings_custom), 1)

    def test_context_upload_and_none_modes(self) -> None:
        repo = Path(self.tmpdir.name) / "ctx-repo"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
        (repo / "lib.py").write_text("v = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "lib.py"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
        (repo / "lib.py").write_text("v = 2\n", encoding="utf-8")

        self.server.reply_queue.extend(["Uploaded bundle read.", "Rebuttal noted."])
        rc_up = orbit.main(
            [
                *self._base_args("conv:ctx-up"),
                "--cwd",
                str(repo),
                "--context",
                "upload",
                "-m",
                "Audit diff bundle",
            ]
        )
        self.assertEqual(rc_up, orbit.EXIT_OK)
        self.assertEqual(len(self.server.uploaded_files), 1)
        self.assertTrue(self.server.uploaded_files[0][0].endswith("orbit-bundle-r01.md"))

        rc_none = orbit.main(
            [
                *self._base_args("conv:ctx-up"),
                "--cwd",
                str(repo),
                "--context",
                "none",
                "-m",
                "Follow-up question without re-sending diff",
            ]
        )
        self.assertEqual(rc_none, orbit.EXIT_OK)
        self.assertEqual(len(self.server.uploaded_files), 1)
        self.assertNotIn("+v = 2", self.server.submitted_chunks[-1])
        self.assertIn("Follow-up question without re-sending diff", self.server.submitted_chunks[-1])

    def test_file_chooser_interception_upload(self) -> None:
        ws = Path(self.tmpdir.name) / "chooser-ws"
        ws.mkdir()
        self.server.query_selector_node_id = 0
        self.server.emit_file_chooser_backend_id = 777
        self.server.reply_queue.append("Attached via FileChooser.")

        rc = orbit.main(
            [
                *self._base_args("conv:chooser-upload"),
                "--cwd",
                str(ws),
                "--context",
                "upload",
                "--commit",
                "f777",
                "-m",
                "Upload via intercepted file chooser",
            ]
        )
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertEqual(self.server.intercept_file_chooser_history, [True, False])
        self.assertEqual(len(self.server.upload_calls), 1)
        self.assertEqual(self.server.upload_calls[0]["backendNodeId"], 777)
        self.assertTrue(self.server.upload_calls[0]["files"][0].endswith("orbit-bundle-r01.md"))

    def test_doctor_reuses_existing_gemini_tab_and_reports_active_model(self) -> None:
        self.server.active_model = "Gemini 4 Neon"
        out1 = io.StringIO()
        with contextlib.redirect_stdout(out1):
            rc1 = orbit.main([*self._base_args("conv:doc1"), "--doctor", "--expect-model", "Neon"])
        rc2 = orbit.main([*self._base_args("conv:doc2"), "--doctor", "--expect-model", "Neon"])
        self.assertEqual(rc1, orbit.EXIT_OK)
        self.assertEqual(rc2, orbit.EXIT_OK)
        self.assertEqual(len(self.server.tabs), 1)
        self.assertIn("active_model=Gemini 4 Neon", out1.getvalue())
        self.assertIn("configured={mode=task, model=Neon, thinking=auto}", out1.getvalue())

    def test_default_task_mode_and_neon_model_auto_switch(self) -> None:
        ws = Path(self.tmpdir.name) / "neon-ws"
        ws.mkdir()
        self.server.active_model = "Carbon"
        self.server.available_models = ["Carbon", "Neon"]
        self.server.reply_queue.append("Clean.")

        rc = orbit.main([*self._base_args("conv:task-neon"), "--cwd", str(ws), "-m", "Default task+neon"])
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertEqual(self.server.mode_switches, ["task"])
        self.assertEqual(self.server.model_switches, ["Neon"])
        rec = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:task-neon")
        assert rec is not None
        self.assertEqual(rec["mode"], "task")
        self.assertEqual(rec["last_model"], "Neon")

        # --model auto keeps current browser model without switching
        self.server.active_model = "Carbon"
        self.server.reply_queue.append("Clean.")
        rc_auto = orbit.main(
            [
                *self._base_args("conv:model-auto"),
                "--cwd",
                str(ws),
                "--model",
                "auto",
                "-m",
                "Keep current model",
            ]
        )
        self.assertEqual(rc_auto, orbit.EXIT_OK)
        self.assertEqual(self.server.model_switches, ["Neon"])

        # Unavailable target model warns gracefully without failing
        err_buf = io.StringIO()
        self.server.reply_queue.append("Clean.")
        with contextlib.redirect_stderr(err_buf):
            rc_missing = orbit.main(
                [
                    *self._base_args("conv:model-missing"),
                    "--cwd",
                    str(ws),
                    "--model",
                    "NonExistentModel",
                    "-m",
                    "Missing model graceful warning",
                ]
            )
        self.assertEqual(rc_missing, orbit.EXIT_OK)
        self.assertIn("[MODEL_WARNING]", err_buf.getvalue())

    def test_delayed_angular_hydration_switches_task_and_neon(self) -> None:
        ws = Path(self.tmpdir.name) / "hydrate-ws"
        ws.mkdir()
        self.server.hydrate_after = 3
        self.server.active_model = "Carbon"
        self.server.active_mode = "chat"
        self.server.available_models = ["Carbon", "Neon"]
        self.server.reply_queue.append("Hydrated task+neon reply.")

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = orbit.main([*self._base_args("conv:hydrate"), "--cwd", str(ws), "-m", "Hydration race test"])
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertEqual(self.server.mode_switches, ["task"])
        self.assertEqual(self.server.model_switches, ["Neon"])
        self.assertNotIn("[MODE_WARNING]", err_buf.getvalue())
        self.assertNotIn("[MODEL_WARNING]", err_buf.getvalue())
        rec = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:hydrate")
        assert rec is not None
        self.assertEqual(rec["mode"], "task")
        self.assertEqual(rec["last_model"], "Neon")

        # Missing mode toggle emits [MODE_WARNING] gracefully without failing
        self.server.mode_toggle_present = False
        self.server.hydrate_after = 0
        self.server.reply_queue.append("No toggle fallback.")
        err_warn = io.StringIO()
        with contextlib.redirect_stderr(err_warn):
            rc2 = orbit.main(
                [*self._base_args("conv:no-toggle"), "--cwd", str(ws), "-m", "Missing toggle check"]
            )
        self.assertEqual(rc2, orbit.EXIT_OK)
        self.assertIn("[MODE_WARNING]", err_warn.getvalue())

    def test_layered_config_precedence_and_config_cli(self) -> None:
        ws = Path(self.tmpdir.name) / "cfg-ws"
        sub = ws / "sub"
        sub.mkdir(parents=True)
        global_cfg = Path(self.tmpdir.name) / "global_config.json"

        orbit_config.save_config(
            {"mode": "chat", "model": "Carbon", "thinking": "low"},
            scope="global",
            global_config_path=global_cfg,
        )
        cfg1 = orbit_config.load_config(sub, global_config_path=global_cfg)
        self.assertEqual((cfg1.mode, cfg1.model, cfg1.thinking), ("chat", "Carbon", "low"))

        rc_set = orbit.main(
            [
                "config",
                "set",
                "--scope",
                "workspace",
                "--cwd",
                str(ws),
                "--mode",
                "task",
                "--model",
                "Neon",
                "--thinking",
                "deep",
            ]
        )
        self.assertEqual(rc_set, orbit.EXIT_OK)
        cfg2 = orbit_config.load_config(sub, global_config_path=global_cfg)
        self.assertEqual((cfg2.mode, cfg2.model, cfg2.thinking), ("task", "Neon", "deep"))

        orig_thinking = os.environ.get("ORBIT_THINKING")
        os.environ["ORBIT_THINKING"] = "medium"
        try:
            cfg3 = orbit_config.load_config(sub, {"thinking": "high"}, global_config_path=global_cfg)
            self.assertEqual(cfg3.thinking, "high")
            cfg4 = orbit_config.load_config(sub, global_config_path=global_cfg)
            self.assertEqual(cfg4.thinking, "medium")
        finally:
            if orig_thinking is None:
                os.environ.pop("ORBIT_THINKING", None)
            else:
                os.environ["ORBIT_THINKING"] = orig_thinking

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_show = orbit.main(["config", "show", "--cwd", str(sub), "--thinking", "low"])
        self.assertEqual(rc_show, orbit.EXIT_OK)
        shown = json.loads(buf.getvalue())
        self.assertEqual(shown["thinking"], "low")
        self.assertEqual(shown["mode"], "task")

    def test_thinking_level_selection_and_graceful_fallback(self) -> None:
        ws = Path(self.tmpdir.name) / "think-ws"
        ws.mkdir()
        orbit_config.save_config(
            {"mode": "chat", "model": "Carbon", "thinking": "high"},
            scope="workspace",
            work_dir=ws,
        )
        self.server.active_model = "Carbon"
        self.server.reply_queue.append("Thinking high OK.")
        rc_ok = orbit.main([*self._base_args("conv:think-ok"), "--cwd", str(ws), "-m", "Test thinking high"])
        self.assertEqual(rc_ok, orbit.EXIT_OK)
        self.assertEqual(self.server.thinking_switches, ["高 超级详尽"])

        self.server.available_thinking = []
        self.server.reply_queue.append("Fallback OK.")
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc_warn = orbit.main(
                [
                    *self._base_args("conv:think-warn"),
                    "--cwd",
                    str(ws),
                    "--thinking",
                    "deep",
                    "-m",
                    "Test missing thinking control",
                ]
            )
        self.assertEqual(rc_warn, orbit.EXIT_OK)
        self.assertIn("[THINKING_WARNING]", err_buf.getvalue())

    def test_chat_nested_thinking_submenu_selection(self) -> None:
        ws = Path(self.tmpdir.name) / "nested-think-ws"
        ws.mkdir()
        self.server.standalone_thinking_present = False
        self.server.nested_thinking_present = True
        self.server.active_model = "Carbon"
        self.server.reply_queue.append("Nested high thinking OK.")

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = orbit.main(
                [
                    *self._base_args("conv:nested-think"),
                    "--cwd",
                    str(ws),
                    "--mode",
                    "chat",
                    "--model",
                    "Carbon",
                    "--thinking",
                    "high",
                    "-m",
                    "Audit via nested thinking submenu",
                ]
            )
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertEqual(self.server.thinking_switches, ["高 超级详尽"])
        self.assertNotIn("[THINKING_WARNING]", err_buf.getvalue())

        # In Task mode where nested 思考等级 does not exist, warns gracefully without aborting
        self.server.nested_thinking_present = False
        self.server.reply_queue.append("Task without submenu OK.")
        err_warn = io.StringIO()
        with contextlib.redirect_stderr(err_warn):
            rc2 = orbit.main(
                [
                    *self._base_args("conv:task-no-think"),
                    "--cwd",
                    str(ws),
                    "--mode",
                    "task",
                    "--model",
                    "Neon",
                    "--thinking",
                    "high",
                    "-m",
                    "Task mode with thinking flag",
                ]
            )
        self.assertEqual(rc2, orbit.EXIT_OK)
        self.assertIn("[THINKING_WARNING]", err_warn.getvalue())

    def test_github_context_import_code_dialog_and_fallback(self) -> None:
        ws = Path(self.tmpdir.name) / "gh-import-ws"
        ws.mkdir()
        self.server.github_import_enabled = True
        self.server.active_model = "Carbon"
        self.server.reply_queue.append("Imported GitHub repo OK.")

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = orbit.main(
                [
                    *self._base_args("conv:gh-import"),
                    "--cwd",
                    str(ws),
                    "--mode",
                    "task",
                    "--model",
                    "Neon",
                    "--context",
                    "github",
                    "--repo",
                    "https://github.com/vimday/agy-orbit",
                    "--branch",
                    "main",
                    "-m",
                    "Inspect latest repo files.",
                ]
            )
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertNotIn("[GITHUB_IMPORT_WARNING]", err_buf.getvalue())
        self.assertEqual(self.server.imported_repo_urls, ["https://github.com/vimday/agy-orbit/tree/main"])
        self.assertEqual(self.server.preserved_existing_flags[-1], True)
        self.assertFalse(self.server.submitted_chunks[-1].lstrip().startswith("@GitHub "))

        # When Import Code dialog is unavailable, warns gracefully and still submits
        self.server.github_import_enabled = False
        self.server.reply_queue.append("Fallback text submit OK.")
        err_warn = io.StringIO()
        with contextlib.redirect_stderr(err_warn):
            rc2 = orbit.main(
                [
                    *self._base_args("conv:gh-fallback"),
                    "--cwd",
                    str(ws),
                    "--mode",
                    "task",
                    "--model",
                    "Neon",
                    "--context",
                    "github",
                    "--repo",
                    "https://github.com/vimday/agy-orbit",
                    "--branch",
                    "main",
                    "-m",
                    "Inspect fallback.",
                ]
            )
        self.assertEqual(rc2, orbit.EXIT_OK)
        self.assertIn("[GITHUB_IMPORT_WARNING]", err_warn.getvalue())
        self.assertEqual(self.server.preserved_existing_flags[-1], False)

    def test_import_code_delayed_dialog_and_clean_close_on_failure(self) -> None:
        ws = Path(self.tmpdir.name) / "gh-delay-ws"
        ws.mkdir()
        self.server.github_import_enabled = True
        self.server.import_input_hydrate_after = 2
        self.server.active_model = "Neon"
        self.server.reply_queue.append("Delayed import OK.")

        rc = orbit.main(
            [
                *self._base_args("conv:gh-delay"),
                "--cwd",
                str(ws),
                "--mode",
                "task",
                "--model",
                "Neon",
                "--context",
                "github",
                "--repo",
                "https://github.com/vimday/agy-orbit",
                "--branch",
                "main",
                "-m",
                "Wait for delayed dialog input.",
            ]
        )
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertEqual(self.server.imported_repo_urls, ["https://github.com/vimday/agy-orbit/tree/main"])

        # Dialog validation error closes modal via Cancel button before fallback
        self.server.import_input_hydrate_after = 0
        self.server._repo_attached = False
        self.server.import_dialog_error = "Repository access denied"
        self.server.reply_queue.append("Clean error close OK.")
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc2 = orbit.main(
                [
                    *self._base_args("conv:gh-err-close"),
                    "--cwd",
                    str(ws),
                    "--mode",
                    "task",
                    "--model",
                    "Neon",
                    "--context",
                    "github",
                    "--repo",
                    "https://github.com/AlephTX/private-repo",
                    "--branch",
                    "main",
                    "-m",
                    "Handle import dialog error.",
                ]
            )
        self.assertEqual(rc2, orbit.EXIT_OK)
        self.assertIn("[GITHUB_IMPORT_WARNING]", err_buf.getvalue())
        self.assertGreaterEqual(self.server.import_dialog_closed_count, 1)
        self.assertFalse(self.server._import_dialog_open)

    def test_live_dom_calibration_selectors_and_privacy_filters(self) -> None:
        self.assertIn("对话", orbit.DEFAULT_SELECTORS["chat_toggle_keywords"])
        src = (REPO_ROOT / "skills" / "orbit" / "scripts" / "orbit_lib" / "browser.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("hasSignInBtn", src)
        self.assertIn("bard-sidenav", src)

    def test_approval_detection_excludes_thinking_headers_and_past_tense(self) -> None:
        captured_js: List[str] = []

        class _DummyCDP:
            def eval_js(self, expr: str) -> Any:
                captured_js.append(expr)
                return {
                    "href": orbit.GEMINI_APP_URL,
                    "signedOut": False,
                    "hasComposer": True,
                    "isGenerating": False,
                    "hasStopButton": False,
                    "hasProgress": False,
                    "responseCount": 1,
                    "lastResponse": "Approved P1-E4.",
                    "activeModel": "Neon",
                    "approvalPrompt": None,
                    "errorBanner": None,
                }

        state = orbit_browser.inspect_page_state(_DummyCDP(), orbit.load_selectors())  # type: ignore[arg-type]
        self.assertIsNone(state["approvalPrompt"])
        self.assertEqual(len(captured_js), 1)
        js_code = captured_js[0]
        for marker in (
            ".thinking-header",
            ".spark-thinking-container",
            "message-content",
            "bard-sidenav",
            'b.classList.contains("done")',
            "matchesApprovalKw",
            "inDialog",
            "inViewport",
            "katex-display",
            "application/x-tex",
            "inlineApprovalPhrases",
            "lastResponseHasActions",
            "isStopControl",
        ):
            self.assertIn(marker, js_code)

        node_bin = shutil.which("node")
        if node_bin:
            subprocess.run(
                [node_bin, "-e", f"new Function({json.dumps(js_code)})"], check=True, capture_output=True
            )
            diag_js: List[str] = []

            class _DiagCDP:
                def eval_js(self, expr: str) -> Any:
                    diag_js.append(expr)
                    return {}

            orbit_browser.inspect_dom_diagnostics(_DiagCDP(), orbit.load_selectors())  # type: ignore[arg-type]
            subprocess.run(
                [node_bin, "-e", f"new Function({json.dumps(diag_js[0])})"], check=True, capture_output=True
            )
            match = re.search(
                r"const escapeRe = .*?const matchesExactApprovalKw = .*?\n      \};",
                js_code,
                re.DOTALL,
            )
            assert match is not None
            probe_js = (
                match.group(0)
                + "\n"
                + """
const assert = (cond, msg) => { if (!cond) throw new Error(msg); };
assert(!matchesApprovalKw("Approved P1-E4 implementation and finalized architectural scope locks.", "Approve"), "past tense should not match");
assert(!matchesApprovalKw("Approved P1-E4.", "Approve"), "short past tense should not match");
assert(matchesApprovalKw("Approve", "Approve"), "exact Approve should match");
assert(matchesApprovalKw("Allow once", "Allow once"), "exact Allow once should match");
assert(matchesApprovalKw("允许一次", "允许一次"), "CJK CTA should match");
assert(!matchesApprovalKw("这是一段很长很长的包含允许一次的说明文字在正文里面出现了超过二十四个字符", "允许一次"), "long prose should not match CJK CTA");
assert(matchesExactApprovalKw("Allow", "Allow"), "exact Allow button should match");
assert(matchesExactApprovalKw("允许", "允许"), "exact CJK Allow button should match");
assert(!matchesExactApprovalKw("Don't allow", "Allow"), "Don't allow must not match Allow");
assert(!matchesExactApprovalKw("Allowed execution", "Allow"), "Allowed execution must not match Allow");
assert(!matchesExactApprovalKw("Allow once", "Allow"), "Allow once must not match exact Allow helper");
"""
            )
            subprocess.run([node_bin, "-e", probe_js], check=True, capture_output=True, text=True)
        self.assertIn("input-area-v2, .input-area-container, .attachment-preview-wrapper", js_code)
        self.assertIn("bard-sidenav, side-navigation-content", js_code)

    def test_existing_thread_preserves_human_model_switch_and_apply_settings_override(self) -> None:
        ws = Path(self.tmpdir.name) / "takeover-ws"
        ws.mkdir()
        self.server.active_model = "Carbon"
        self.server.available_models = ["Carbon", "Neon"]
        self.server.reply_queue.extend(
            [
                "Round 1 created on Task + Neon.",
                "Round 2 continued on human-selected Carbon.",
                "Round 3 overridden back to Neon.",
            ]
        )

        rc1 = orbit.main(
            [
                *self._base_args("conv:human-takeover"),
                "--cwd",
                str(ws),
                "--mode",
                "task",
                "--model",
                "Neon",
                "-m",
                "Initial round creates thread",
            ]
        )
        self.assertEqual(rc1, orbit.EXIT_OK)
        self.assertEqual(self.server.mode_switches, ["task"])
        self.assertEqual(self.server.model_switches, ["Neon"])
        rec1 = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:human-takeover")
        assert rec1 is not None
        self.assertEqual(rec1["last_model"], "Neon")

        # Simulate human manually switching Chrome model from Neon -> Carbon mid-thread
        self.server.active_model = "Carbon"
        out2 = io.StringIO()
        err2 = io.StringIO()
        with contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2):
            rc2 = orbit.main(
                [
                    *self._base_args("conv:human-takeover"),
                    "--cwd",
                    str(ws),
                    "--model",
                    "Neon",
                    "--thinking",
                    "high",
                    "-m",
                    "Follow-up respects manual Carbon switch",
                ]
            )
        self.assertEqual(rc2, orbit.EXIT_OK)
        self.assertEqual(self.server.model_switches, ["Neon"])
        self.assertEqual(self.server.thinking_switches, [])
        self.assertIn("model=Carbon", out2.getvalue())
        self.assertIn("[SESSION_STATE]: Keeping live browser model 'Carbon'", err2.getvalue())
        rec2 = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:human-takeover")
        assert rec2 is not None
        self.assertEqual(rec2["last_model"], "Carbon")
        self.assertEqual(rec2["mode"], "task")

        # Passing --apply-settings explicitly overrides existing thread settings
        out3 = io.StringIO()
        with contextlib.redirect_stdout(out3):
            rc3 = orbit.main(
                [
                    *self._base_args("conv:human-takeover"),
                    "--cwd",
                    str(ws),
                    "--model",
                    "Neon",
                    "--apply-settings",
                    "-m",
                    "Explicitly switch back to Neon",
                ]
            )
        self.assertEqual(rc3, orbit.EXIT_OK)
        self.assertEqual(self.server.model_switches, ["Neon", "Neon"])
        self.assertIn("model=Neon", out3.getvalue())
        rec3 = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:human-takeover")
        assert rec3 is not None
        self.assertEqual(rec3["last_model"], "Neon")

    def test_explicit_session_warns_when_antigravity_conversation_already_bound(self) -> None:
        ws = Path(self.tmpdir.name) / "split-ws"
        ws.mkdir()
        orbit.LockedJsonStore(self.data_dir / "sessions.json").upsert(
            "conv:agy-uuid-99",
            {"thread_url": "https://gemini.google.com/app/existing9999", "mode": "task"},
        )
        orig_orbit = os.environ.pop("ORBIT_CONVERSATION_ID", None)
        orig_agy = os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = "agy-uuid-99"
        try:
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc = orbit.main(
                    [
                        *self._base_args("custom-split"),
                        "--cwd",
                        str(ws),
                        "--dry-run",
                        "-m",
                        "Check 1:1 warning",
                    ]
                )
            self.assertEqual(rc, orbit.EXIT_OK)
            self.assertIn("[SESSION_NOTE]: Using explicit --session 'custom-split'", err_buf.getvalue())
            self.assertIn("conv:agy-uuid-99", err_buf.getvalue())
        finally:
            if orig_orbit is not None:
                os.environ["ORBIT_CONVERSATION_ID"] = orig_orbit
            if orig_agy is None:
                os.environ.pop("ANTIGRAVITY_CONVERSATION_ID", None)
            else:
                os.environ["ANTIGRAVITY_CONVERSATION_ID"] = orig_agy

    def test_wait_for_composer_recovers_from_chrome_error_and_reports_persistent_error(self) -> None:
        ws = Path(self.tmpdir.name) / "chrome-err-ws"
        ws.mkdir()

        self.server.chrome_error_navs_remaining = 2
        self.server.reply_queue.append("Recovered after transient chrome-error.")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = orbit.main(
                [*self._base_args("conv:chrome-err-ok"), "--cwd", str(ws), "-m", "Transient error retry"]
            )
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertIn("Recovered after transient chrome-error.", out.getvalue())
        self.assertGreaterEqual(len(self.server.navigated_urls), 2)

        self.server.chrome_error_navs_remaining = 10
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc_fail = orbit.main(
                [*self._base_args("conv:chrome-err-fail"), "--cwd", str(ws), "-m", "Persistent chrome error"]
            )
        self.assertEqual(rc_fail, orbit.EXIT_ERROR)
        self.assertIn("reload retries", err_buf.getvalue())
        self.assertIn("ERR_CONNECTION_CLOSED", err_buf.getvalue())
        self.assertIsNone(orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:chrome-err-fail"))

    def test_submit_waits_for_delayed_send_button_and_fails_fast_when_unsent(self) -> None:
        ws = Path(self.tmpdir.name) / "send-verify-ws"
        ws.mkdir()

        self.server.send_ready_after = 2
        self.server.reply_queue.append("Delayed send button clicked OK.")
        rc_ok = orbit.main(
            [*self._base_args("conv:send-wait"), "--cwd", str(ws), "-m", "Wait for send button"]
        )
        self.assertEqual(rc_ok, orbit.EXIT_OK)
        self.assertEqual(len(self.server.submitted_chunks), 1)

        rec_before = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:send-wait")
        assert rec_before is not None
        self.assertEqual(rec_before["round"], 1)

        self.server.send_ready_after = 0
        self.server._send_polls = 0
        self.server.send_clicks_ignored = True
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc_unsent = orbit.main(
                [*self._base_args("conv:send-wait"), "--cwd", str(ws), "-m", "Silent click ignored test"]
            )
        self.assertEqual(rc_unsent, orbit.EXIT_ERROR)
        self.assertIn("could not be verified", err_buf.getvalue())
        rec_after = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:send-wait")
        assert rec_after is not None
        self.assertEqual(rec_after["round"], 1)

    def test_failed_upload_cleans_up_ghost_state_and_falls_back_inline(self) -> None:
        repo = Path(self.tmpdir.name) / "ghost-upload-repo"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
        (repo / "mod.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "mod.py"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
        (repo / "mod.py").write_text("x = 2\n", encoding="utf-8")

        self.server.reply_queue.extend(["Round 1 bound.", "Round 2 inline fallback after ghost reload."])
        rc1 = orbit.main(
            [
                *self._base_args("conv:ghost-up"),
                "--cwd",
                str(repo),
                "--context",
                "none",
                "-m",
                "Init bound tab",
            ]
        )
        self.assertEqual(rc1, orbit.EXIT_OK)

        self.server.upload_probe_status = "failed"
        self.server.clear_uploads_clears_error = False
        self.server.file_input_nodes = [
            {"nodeId": 10, "accept": "image/*,video/*"},
            {"nodeId": 42, "accept": ".txt,.md,.py"},
        ]
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc2 = orbit.main(
                [
                    *self._base_args("conv:ghost-up"),
                    "--cwd",
                    str(repo),
                    "--context",
                    "upload",
                    "-m",
                    "Send with ghost upload recovery",
                ]
            )
        self.assertEqual(rc2, orbit.EXIT_OK)
        self.assertEqual(self.server.upload_calls[0]["nodeId"], 42)
        self.assertIn("[UPLOAD_WARNING]", err_buf.getvalue())
        self.assertTrue(self.server.navigated_urls)
        sent = self.server.submitted_chunks[-1]
        self.assertNotIn("Full local diff attached as", sent)
        self.assertIn("+x = 2", sent)

    def test_collect_only_blocks_stale_reply_when_in_flight(self) -> None:
        ws = Path(self.tmpdir.name) / "stale-collect-ws"
        ws.mkdir()
        self.server.reply_queue.append("Round 1 reply.")
        rc1 = orbit.main([*self._base_args("conv:stale"), "--cwd", str(ws), "-m", "Round 1 prompt"])
        self.assertEqual(rc1, orbit.EXIT_OK)

        rec1 = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:stale")
        assert rec1 is not None
        orbit.LockedJsonStore(self.data_dir / "sessions.json").upsert(
            "conv:stale",
            {
                "round": 2,
                "last_state": "IN_FLIGHT",
                "baseline_response_count": 1,
                "baseline_reply_hash": rec1["last_reply_hash"],
            },
        )
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc_stale = orbit.main([*self._base_args("conv:stale"), "--cwd", str(ws), "--collect-only"])
        self.assertEqual(rc_stale, orbit.EXIT_ERROR)
        self.assertIn("[STALE_REPLY]", err_buf.getvalue())

    def test_doctor_and_inspect_dom_target_bound_session_tab(self) -> None:
        ws = Path(self.tmpdir.name) / "bound-diag-ws"
        ws.mkdir()
        self.server.reply_queue.extend(["Tab 1 OK.", "Tab 2 OK."])
        self.assertEqual(orbit.main([*self._base_args("conv:diag-1"), "--cwd", str(ws), "-m", "Tab 1"]), 0)
        self.assertEqual(orbit.main([*self._base_args("conv:diag-2"), "--cwd", str(ws), "-m", "Tab 2"]), 0)

        rec2 = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:diag-2")
        assert rec2 is not None
        tab2_id = str(rec2["tab_id"])

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc_dom = orbit.main([*self._base_args("conv:diag-2"), "--cwd", str(ws), "--inspect-dom"])
        self.assertEqual(rc_dom, orbit.EXIT_OK)
        self.assertEqual(self.server.inspected_tab_ids[-1], tab2_id)

        self.server.send_button_disabled = True
        self.server.send_button_tooltip = "请先移除上传失败的内容再提交"
        doc_out = io.StringIO()
        doc_err = io.StringIO()
        with contextlib.redirect_stdout(doc_out), contextlib.redirect_stderr(doc_err):
            rc_doc = orbit.main([*self._base_args("conv:diag-2"), "--cwd", str(ws), "--doctor"])
        self.assertEqual(rc_doc, orbit.EXIT_OK)
        self.assertIn(str(rec2["thread_url"]), doc_out.getvalue())
        self.assertIn("[UPLOAD_WARNING]", doc_err.getvalue())

    def test_upload_spinner_does_not_falsely_confirm_submit_and_poll_aborts_on_failed_upload(self) -> None:
        ws = Path(self.tmpdir.name) / "spinner-guard-ws"
        ws.mkdir()
        self.server.reply_queue.append("Initial bound reply.")
        rc1 = orbit.main([*self._base_args("conv:spinner"), "--cwd", str(ws), "-m", "Bind tab"])
        self.assertEqual(rc1, orbit.EXIT_OK)

        rec1 = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:spinner")
        assert rec1 is not None
        tab_id = str(rec1["tab_id"])
        self.server.tabs[tab_id]["_is_generating"] = True
        self.server.tabs[tab_id]["_has_stop_button"] = False
        self.server.send_clicks_ignored = True

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc2 = orbit.main(
                [
                    *self._base_args("conv:spinner"),
                    "--cwd",
                    str(ws),
                    "-m",
                    "This long message must not be treated as submitted while upload spinner runs.",
                ]
            )
        self.assertEqual(rc2, orbit.EXIT_ERROR)
        self.assertIn("could not be verified", err_buf.getvalue())
        rec2 = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:spinner")
        assert rec2 is not None
        self.assertEqual(rec2["round"], 1)

        self.server.tabs[tab_id]["_is_generating"] = False
        self.server.send_button_disabled = True
        self.server.send_button_tooltip = "请先移除上传失败的内容再提交"
        ws_url = str(self.server.tabs[tab_id]["webSocketDebuggerUrl"])
        with orbit.CDPSession(ws_url, timeout=5.0) as cdp, self.assertRaises(orbit.CDPError) as ctx:
            orbit_browser.poll_for_response(
                cdp,
                orbit.load_selectors(),
                baseline_count=1,
                baseline_last_text="Initial bound reply.",
                mode="task",
                timeout_sec=30.0,
                poll_interval=0.02,
            )
        self.assertIn("upload failed before generation started", str(ctx.exception))

    def test_poll_timeout_reports_generating_hint_and_doctor_respects_bound_model(self) -> None:
        ws = Path(self.tmpdir.name) / "doc-bound-ws"
        ws.mkdir()
        self.server.reply_queue.append("Initial Neon reply.")
        rc1 = orbit.main([*self._base_args("conv:bound-doc"), "--cwd", str(ws), "-m", "Init bound"])
        self.assertEqual(rc1, orbit.EXIT_OK)

        rec = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:bound-doc")
        assert rec is not None
        tab_id = str(rec["tab_id"])
        self.server.active_model = "Carbon"
        self.server.tabs[tab_id]["_is_generating"] = True

        doc_out = io.StringIO()
        doc_err = io.StringIO()
        with contextlib.redirect_stdout(doc_out), contextlib.redirect_stderr(doc_err):
            rc_doc = orbit.main(
                [*self._base_args("conv:bound-doc"), "--cwd", str(ws), "--doctor", "--inspect-dom"]
            )
        self.assertEqual(rc_doc, orbit.EXIT_OK)
        self.assertIn("Composer ready", doc_out.getvalue())
        self.assertIn('"composerProbes"', doc_out.getvalue())
        self.assertIn("generating=True", doc_out.getvalue())
        self.assertNotIn("[MODEL_WARNING]", doc_err.getvalue())

        exp_err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(exp_err):
            rc_exp = orbit.main(
                [*self._base_args("conv:bound-doc"), "--cwd", str(ws), "--doctor", "--expect-model", "Neon"]
            )
        self.assertEqual(rc_exp, orbit.EXIT_OK)
        self.assertIn("[MODEL_WARNING]", exp_err.getvalue())

        ws_url = str(self.server.tabs[tab_id]["webSocketDebuggerUrl"])
        with orbit.CDPSession(ws_url, timeout=5.0) as cdp, self.assertRaises(orbit.CDPError) as ctx:
            orbit_browser.poll_for_response(
                cdp,
                orbit.load_selectors(),
                baseline_count=1,
                baseline_last_text="Initial Neon reply.",
                mode="task",
                timeout_sec=0.2,
                poll_interval=0.02,
            )
        self.assertIn("is_generating=True", str(ctx.exception))
        self.assertIn("--collect-only", str(ctx.exception))

    def test_reset_session_archives_prior_logs_and_prompt_alias_works(self) -> None:
        ws = Path(self.tmpdir.name) / "archive-ws"
        ws.mkdir()
        self.server.reply_queue.extend(["Reply 1.", "Reply 2."])
        rc1 = orbit.main([*self._base_args("conv:archive"), "--cwd", str(ws), "--prompt", "Alias prompt 1"])
        self.assertEqual(rc1, orbit.EXIT_OK)
        self.assertIn("Alias prompt 1", self.server.submitted_chunks[-1])

        log_dir = self.data_dir / "logs" / "conv_archive"
        self.assertTrue((log_dir / "round-01-prompt.md").is_file())

        reset_out = io.StringIO()
        with contextlib.redirect_stdout(reset_out):
            rc_reset = orbit.main([*self._base_args("conv:archive"), "--cwd", str(ws), "--reset-session"])
        self.assertEqual(rc_reset, orbit.EXIT_OK)
        self.assertIn("Archived prior logs", reset_out.getvalue())
        self.assertFalse((log_dir / "round-01-prompt.md").exists())
        archives = list(log_dir.glob("archive-*"))
        self.assertEqual(len(archives), 1)
        self.assertTrue((archives[0] / "round-01-prompt.md").is_file())

    def test_websocket_socket_error_converts_to_cdp_error_and_github_import_reason(self) -> None:
        ws = Path(self.tmpdir.name) / "gh-reason-ws"
        ws.mkdir()
        self.server.github_import_enabled = False
        self.server.reply_queue.append("Fallback with reason OK.")
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = orbit.main(
                [
                    *self._base_args("conv:gh-reason"),
                    "--cwd",
                    str(ws),
                    "--context",
                    "github",
                    "--repo",
                    "https://github.com/vimday/agy-orbit",
                    "--branch",
                    "main",
                    "--prompt",
                    "Verify import reason",
                ]
            )
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertIn("[GITHUB_IMPORT_WARNING]", err_buf.getvalue())
        self.assertIn("reason=", err_buf.getvalue())

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def _silent_ws_peer() -> None:
            conn, _ = srv.accept()
            try:
                req = b""
                while b"\r\n\r\n" not in req:
                    req += conn.recv(4096)
                m = re.search(rb"Sec-WebSocket-Key:\s*(\S+)", req, re.IGNORECASE)
                assert m is not None
                accept = base64.b64encode(
                    hashlib.sha1(m.group(1) + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
                ).decode("ascii")
                conn.sendall(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii")
                )
                self._orig_sleep(0.25)
            finally:
                conn.close()

        t = threading.Thread(target=_silent_ws_peer, daemon=True)
        t.start()
        try:
            with (
                orbit.CDPSession(f"ws://127.0.0.1:{port}/devtools/page/silent", timeout=0.05) as cdp,
                self.assertRaises(orbit.CDPError) as ctx,
            ):
                cdp.call("Page.enable")
            self.assertIn("timed out", str(ctx.exception))
        finally:
            t.join(timeout=2.0)
            srv.close()

    def test_stuck_stop_button_completes_via_action_bar_and_blocks_double_submit(self) -> None:
        ws = Path(self.tmpdir.name) / "stuck-stop-ws"
        ws.mkdir()
        self.server.reply_queue.append("Initial round 1 reply.")
        rc1 = orbit.main([*self._base_args("conv:stuck-stop"), "--cwd", str(ws), "-m", "Round 1"])
        self.assertEqual(rc1, orbit.EXIT_OK)

        rec = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:stuck-stop")
        assert rec is not None
        tab_id = str(rec["tab_id"])
        tab = self.server.tabs[tab_id]
        tab["_responses"].append("Round 2 complete reply.\n\nVERDICT: APPROVE")
        tab["_is_generating"] = True
        tab["_has_stop_button"] = True
        tab["_last_response_has_actions"] = True
        tab["_last_response_has_spinner"] = False

        ws_url = str(tab["webSocketDebuggerUrl"])
        with orbit.CDPSession(ws_url, timeout=5.0) as cdp:
            reply, _, approval, err = orbit_browser.poll_for_response(
                cdp,
                orbit.load_selectors(),
                baseline_count=1,
                baseline_last_text="Initial round 1 reply.",
                mode="task",
                timeout_sec=5.0,
                poll_interval=0.01,
            )
        self.assertIn("Round 2 complete reply.", reply)
        self.assertIsNone(approval)
        self.assertIsNone(err)

        tab["_last_response_has_actions"] = False
        tab["_send_button_state"] = "stop"
        with orbit.CDPSession(ws_url, timeout=5.0) as cdp, self.assertRaises(orbit.CDPError) as ctx:
            orbit_browser.submit_prompt(cdp, orbit.load_selectors(), "Should not abort active turn")
        self.assertIn("Stop state", str(ctx.exception))

    def test_duplicate_thread_tabs_prefers_hydrated_and_doctor_warns(self) -> None:
        ws = Path(self.tmpdir.name) / "dup-tab-ws"
        ws.mkdir()
        thread_url = "https://gemini.google.com/app/dupthread12345"
        self.server.tabs["tab-zombie"] = {
            "id": "tab-zombie",
            "type": "page",
            "url": thread_url,
            "title": "Google Gemini",
            "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.server.ws_port}/devtools/page/tab-zombie",
            "_responses": [],
        }
        self.server.tabs["tab-hydrated"] = {
            "id": "tab-hydrated",
            "type": "page",
            "url": thread_url,
            "title": "Orbit Engineering Audit - Google Gemini",
            "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.server.ws_port}/devtools/page/tab-hydrated",
            "_responses": ["Hydrated response."],
        }
        orbit.LockedJsonStore(self.data_dir / "sessions.json").upsert(
            "conv:dup-tabs",
            {
                "mode": "task",
                "tab_id": "tab-hydrated",
                "thread_url": thread_url,
                "round": 3,
                "last_state": "OK",
            },
        )
        chosen, is_new, _ = orbit.open_or_reuse_tab(
            self.server.http_port,
            {"tab_id": "tab-other", "thread_url": thread_url},
        )
        self.assertFalse(is_new)
        self.assertEqual(chosen["id"], "tab-hydrated")

        doc_out = io.StringIO()
        doc_err = io.StringIO()
        with contextlib.redirect_stdout(doc_out), contextlib.redirect_stderr(doc_err):
            rc = orbit.main([*self._base_args("conv:dup-tabs"), "--cwd", str(ws), "--doctor"])
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertIn("responses=1", doc_out.getvalue())
        self.assertIn("[TAB_CLEANUP]: Closed 1 duplicate unloaded Chrome tab(s)", doc_err.getvalue())
        self.assertIn("tab-zombie", self.server.closed_tab_ids)
        self.assertNotIn("tab-zombie", self.server.tabs)

        # Two hydrated tabs with distinct titles are preserved with a warning instead of being closed
        self.server.tabs["tab-hydrated-2"] = {
            "id": "tab-hydrated-2",
            "type": "page",
            "url": thread_url,
            "title": "Orbit Engineering Audit - Google Gemini",
            "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.server.ws_port}/devtools/page/tab-hydrated-2",
            "_responses": ["Hydrated response."],
        }
        warn_err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(warn_err):
            rc2 = orbit.main([*self._base_args("conv:dup-tabs"), "--cwd", str(ws), "--doctor"])
        self.assertEqual(rc2, orbit.EXIT_OK)
        self.assertIn("[TAB_WARNING]: Found 2 open Chrome tabs", warn_err.getvalue())
        self.assertIn("tab-hydrated-2", self.server.tabs)

    def test_doctor_reports_stuck_stop_collect_ready_and_send_recovers_ghost_stop(self) -> None:
        ws = Path(self.tmpdir.name) / "ghost-stop-ws"
        ws.mkdir()
        self.server.reply_queue.extend(["Round 1 done.", "Round 2 after reload."])
        rc1 = orbit.main([*self._base_args("conv:ghost-stop"), "--cwd", str(ws), "-m", "Round 1"])
        self.assertEqual(rc1, orbit.EXIT_OK)

        rec = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:ghost-stop")
        assert rec is not None
        tab = self.server.tabs[str(rec["tab_id"])]
        tab["_is_generating"] = True
        tab["_has_stop_button"] = True
        tab["_send_button_state"] = "stop"
        tab["_last_response_has_actions"] = True
        tab["_last_response_has_spinner"] = False

        doc_out = io.StringIO()
        doc_err = io.StringIO()
        with contextlib.redirect_stdout(doc_out), contextlib.redirect_stderr(doc_err):
            rc_doc = orbit.main([*self._base_args("conv:ghost-stop"), "--cwd", str(ws), "--doctor"])
        self.assertEqual(rc_doc, orbit.EXIT_OK)
        self.assertIn("generating=False(stuck_stop)", doc_out.getvalue())
        self.assertIn("[COLLECT_READY]", doc_err.getvalue())

        send_out = io.StringIO()
        send_err = io.StringIO()
        with contextlib.redirect_stdout(send_out), contextlib.redirect_stderr(send_err):
            rc2 = orbit.main([*self._base_args("conv:ghost-stop"), "--cwd", str(ws), "-m", "Round 2"])
        self.assertEqual(rc2, orbit.EXIT_OK)
        self.assertIn("Round 2 after reload.", send_out.getvalue())
        self.assertIn("clear stuck Stop button before sending", send_err.getvalue())

    def test_import_code_dialog_retries_with_mouse_click_and_fast_aborts_when_stalled(self) -> None:
        self.server.tabs["tab-imp"] = {
            "id": "tab-imp",
            "type": "page",
            "url": "https://gemini.google.com/app",
            "title": "Google Gemini",
            "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.server.ws_port}/devtools/page/tab-imp",
            "_responses": [],
        }
        ws_url = str(self.server.tabs["tab-imp"]["webSocketDebuggerUrl"])
        self.server.import_confirm_clicks_ignored = True
        self.server.import_mouse_click_attaches = True
        with orbit.CDPSession(ws_url, timeout=5.0) as cdp:
            ok = orbit_browser.import_github_repo_via_cdp(
                cdp,
                orbit.load_selectors(),
                "https://github.com/vimday/agy-orbit",
                branch="main",
                timeout=1.5,
            )
        self.assertTrue(ok)
        self.assertGreaterEqual(self.server.bring_to_front_count, 1)
        self.assertGreaterEqual(self.server.mouse_click_count, 1)

        self.server._repo_attached = False
        self.server.import_mouse_click_attaches = False
        reasons: List[str] = []
        t0 = time.monotonic()
        with orbit.CDPSession(ws_url, timeout=5.0) as cdp:
            ok_fail = orbit_browser.import_github_repo_via_cdp(
                cdp,
                orbit.load_selectors(),
                "https://github.com/vimday/agy-orbit",
                branch="main",
                timeout=1.0,
                reason_out=reasons,
            )
        elapsed = time.monotonic() - t0
        self.assertFalse(ok_fail)
        self.assertEqual(reasons, ["timeout_dialog_still_open"])
        self.assertLess(elapsed, 0.9)
        self.assertGreaterEqual(self.server.import_dialog_closed_count, 1)

    def test_poll_auto_reconnects_after_transient_websocket_drop(self) -> None:
        ws = Path(self.tmpdir.name) / "ws-reconn-ws"
        ws.mkdir()
        self.server.reply_queue.append("Initial bound turn.")
        rc1 = orbit.main([*self._base_args("conv:reconn"), "--cwd", str(ws), "-m", "Init"])
        self.assertEqual(rc1, orbit.EXIT_OK)

        self.server.reply_queue.append("Survived WS drop cleanly.")
        self.server.drop_ws_once = True
        self.server._ws_state_eval_count = 0
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc2 = orbit.main([*self._base_args("conv:reconn"), "--cwd", str(ws), "-m", "Round 2"])
        self.assertEqual(rc2, orbit.EXIT_OK)
        self.assertIn("Survived WS drop cleanly.", out.getvalue())

    def test_background_retry_brings_to_front_and_uses_cdp_mouse_click(self) -> None:
        ws = Path(self.tmpdir.name) / "bg-click-ws"
        ws.mkdir()
        self.server.reply_queue.append("Submitted via CDP mouse retry.")
        self.server.send_clicks_ignored = True
        self.server.mouse_click_submits = True
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = orbit.main([*self._base_args("conv:bg-retry"), "--cwd", str(ws), "-m", "Background prompt"])
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertIn("Submitted via CDP mouse retry.", out.getvalue())
        self.assertTrue(self.server.focus_emulation_calls)
        self.assertGreaterEqual(self.server.bring_to_front_count, 1)
        self.assertGreaterEqual(self.server.mouse_click_count, 1)

    def test_base_delta_diff_and_github_import_committed_fallback(self) -> None:
        repo = Path(self.tmpdir.name) / "delta-repo"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "remote", "add", "origin", "https://github.com/vimday/agy-orbit.git"],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        (repo / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "alpha.py"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "c1"], cwd=repo, check=True, capture_output=True)
        c1_sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
        ).stdout.strip()

        orbit.LockedJsonStore(self.data_dir / "sessions.json").upsert(
            "conv:delta",
            {
                "mode": "task",
                "last_commit": c1_sha,
                "round": 1,
                "last_state": "OK",
            },
        )
        (repo / "alpha.py").write_text("x = 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "alpha.py"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "c2"], cwd=repo, check=True, capture_output=True)
        (repo / "beta.py").write_text("y = 3\n", encoding="utf-8")
        subprocess.run(["git", "add", "beta.py"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "c3"], cwd=repo, check=True, capture_output=True)

        dry_out = io.StringIO()
        with contextlib.redirect_stdout(dry_out):
            rc_dry = orbit.main(
                [
                    *self._base_args("conv:delta"),
                    "--cwd",
                    str(repo),
                    "--base",
                    "auto",
                    "--dry-run",
                    "-m",
                    "Check multi-commit delta",
                ]
            )
        self.assertEqual(rc_dry, orbit.EXIT_OK)
        dry_txt = dry_out.getvalue()
        self.assertIn("**Diff Range**:", dry_txt)
        self.assertIn("alpha.py", dry_txt)
        self.assertIn("beta.py", dry_txt)

        self.server.github_import_enabled = False
        self.server.reply_queue.append(
            "VERDICT: APPROVE\nVERIFIED_COMMIT: c3\nSEVERITY_COUNTS: P0=0 P1=0 P2=0"
        )
        fb_out = io.StringIO()
        fb_err = io.StringIO()
        with contextlib.redirect_stdout(fb_out), contextlib.redirect_stderr(fb_err):
            rc_fb = orbit.main(
                [
                    *self._base_args("conv:delta"),
                    "--cwd",
                    str(repo),
                    "--context",
                    "github",
                    "-m",
                    "Audit pushed commits",
                ]
            )
        self.assertEqual(rc_fb, orbit.EXIT_OK)
        self.assertIn("[GITHUB_IMPORT_FALLBACK]: Attached committed diff", fb_err.getvalue())
        self.assertIn("Committed Diff Fallback", self.server.submitted_chunks[-1])
        self.assertIn("beta.py", self.server.submitted_chunks[-1])

    def test_presets_case_insensitive_flags_verdict_parsing_and_session_health(self) -> None:
        ws = Path(self.tmpdir.name) / "preset-ws"
        ws.mkdir()
        dry_out = io.StringIO()
        with contextlib.redirect_stdout(dry_out):
            rc_dry = orbit.main(
                [
                    *self._base_args("conv:preset"),
                    "--cwd",
                    str(ws),
                    "--mode",
                    "Task",
                    "--context",
                    "None",
                    "--preset",
                    "Audit",
                    "--dry-run",
                    "-m",
                    "Audit invariants",
                ]
            )
        self.assertEqual(rc_dry, orbit.EXIT_OK)
        dry_txt = dry_out.getvalue()
        self.assertIn('<orbit_protocol preset="audit">', dry_txt)
        self.assertIn("BLOCKED_STALE_SNAPSHOT", dry_txt)
        self.assertIn("Sandbox hygiene:", dry_txt)

        orbit.LockedJsonStore(self.data_dir / "sessions.json").upsert(
            "conv:preset",
            {
                "mode": "task",
                "round": 11,
                "last_state": "OK",
            },
        )
        self.server.reply_queue.append(
            "VERDICT: APPROVE\nVERIFIED_COMMIT: abc1234\nSEVERITY_COUNTS: P0=0 P1=0 P2=0\nAll clean."
        )
        run_out = io.StringIO()
        run_err = io.StringIO()
        with contextlib.redirect_stdout(run_out), contextlib.redirect_stderr(run_err):
            rc_run = orbit.main(
                [
                    *self._base_args("conv:preset"),
                    "--cwd",
                    str(ws),
                    "--mode",
                    "Task",
                    "--context",
                    "None",
                    "--preset",
                    "Recheck",
                    "-m",
                    "Recheck round 12",
                ]
            )
        self.assertEqual(rc_run, orbit.EXIT_OK)
        self.assertIn("verdict=APPROVE", run_out.getvalue())
        self.assertIn("[SESSION_HEALTH]: Bound thread is at round 12", run_err.getvalue())
        saved = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:preset")
        assert saved is not None
        self.assertEqual(saved.get("last_verdict"), "APPROVE")
        self.assertEqual(saved.get("workspace_root"), str(ws.resolve()))

    def test_windows_browser_discovery_and_explicit_shownormal_launch(self) -> None:
        win_root = Path(self.tmpdir.name) / "win-env"
        edge_x86 = win_root / "pf86" / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        brave_local = win_root / "local" / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"
        edge_x86.parent.mkdir(parents=True)
        edge_x86.write_text("", encoding="utf-8")
        brave_local.parent.mkdir(parents=True)
        brave_local.write_text("", encoding="utf-8")

        orig_join = os.path.join

        def _win_join(base: str, *parts: str) -> str:
            return orig_join(base, *(p.replace("\\", os.sep) for p in parts))

        env_edge = {
            "PROGRAMFILES": str(win_root / "pf"),
            "PROGRAMFILES(X86)": str(win_root / "pf86"),
            "LOCALAPPDATA": "",
        }
        with (
            mock.patch.object(platform, "system", return_value="Windows"),
            mock.patch.dict(os.environ, env_edge, clear=True),
            mock.patch.object(os.path, "join", side_effect=_win_join),
        ):
            self.assertEqual(orbit_cdp.find_chrome_binary(), str(edge_x86))

        edge_x86.unlink()
        env_brave = {
            "PROGRAMFILES": str(win_root / "pf"),
            "PROGRAMFILES(X86)": str(win_root / "pf86"),
            "LOCALAPPDATA": str(win_root / "local"),
        }
        with (
            mock.patch.object(platform, "system", return_value="Windows"),
            mock.patch.dict(os.environ, env_brave, clear=True),
            mock.patch.object(os.path, "join", side_effect=_win_join),
        ):
            self.assertEqual(orbit_cdp.find_chrome_binary(), str(brave_local))

        # Verify ensure_reviewer_browser passes explicit SW_SHOWNORMAL STARTUPINFO on Windows
        class _FakeStartupInfo:
            def __init__(self) -> None:
                self.dwFlags = 0
                self.wShowWindow = 0

        popen_calls: List[Dict[str, Any]] = []

        def _fake_popen(cmd: List[str], **kwargs: Any) -> Any:
            popen_calls.append({"cmd": cmd, "kwargs": kwargs})
            return mock.MagicMock()

        cdp_calls = {"n": 0}

        def _fake_cdp_http(_port: int, _path: str, timeout: float = 5.0) -> Dict[str, Any]:
            cdp_calls["n"] += 1
            if cdp_calls["n"] == 1:
                raise orbit.CDPError("closed")
            return {"Browser": "Edg/136.0"}

        with (
            mock.patch.object(platform, "system", return_value="Windows"),
            mock.patch.object(orbit_cdp, "find_chrome_binary", return_value=str(brave_local)),
            mock.patch.object(orbit_cdp, "cdp_http_json", side_effect=_fake_cdp_http),
            mock.patch.object(subprocess, "Popen", side_effect=_fake_popen),
            mock.patch.object(subprocess, "STARTUPINFO", _FakeStartupInfo, create=True),
            mock.patch.object(subprocess, "STARTF_USESHOWWINDOW", 1, create=True),
            mock.patch.object(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True),
        ):
            info = orbit_cdp.ensure_reviewer_browser(
                9222, Path(self.tmpdir.name) / "win-prof", auto_launch=True
            )
        self.assertEqual(info["Browser"], "Edg/136.0")
        self.assertEqual(len(popen_calls), 1)
        si = popen_calls[0]["kwargs"].get("startupinfo")
        self.assertIsInstance(si, _FakeStartupInfo)
        self.assertEqual(si.dwFlags, 1)
        self.assertEqual(si.wShowWindow, 1)

    def test_run_git_utf8_decoding_and_bom_message_file(self) -> None:
        repo = Path(self.tmpdir.name) / "utf8-repo"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
        (repo / "notes.txt").write_text("中文测试 — α + β = γ\n", encoding="utf-8")
        subprocess.run(["git", "add", "notes.txt"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "feat: 支持中文 UTF-8 输出"], cwd=repo, check=True, capture_output=True
        )

        snap = orbit.collect_git_snapshot(repo)
        self.assertIn("中文测试 — α + β = γ", snap["diff_patch"])

        bom_file = Path(self.tmpdir.name) / "bom-prompt.md"
        bom_file.write_bytes("\ufeffBOM prompt check 中文\n".encode())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = orbit.main(
                [
                    *self._base_args("conv:bom"),
                    "--cwd",
                    str(repo),
                    "--context",
                    "none",
                    "--dry-run",
                    "--prompt-file",
                    str(bom_file),
                ]
            )
        self.assertEqual(rc, orbit.EXIT_OK)
        self.assertNotIn("\ufeff", out.getvalue())
        self.assertIn("BOM prompt check 中文", out.getvalue())

    def test_katex_markdown_extraction_and_atomic_store_writes(self) -> None:
        store = orbit.LockedJsonStore(self.data_dir / "concurrent.json")
        errors: List[Exception] = []

        def _worker(idx: int) -> None:
            try:
                for step in range(4):
                    store.upsert(f"k{idx}", {"step": step})
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
        self.assertEqual(errors, [])
        all_rows = store.list_all()
        for i in range(4):
            self.assertEqual(all_rows[f"k{i}"]["step"], 3)

        node_bin = shutil.which("node")
        if node_bin:
            captured_js: List[str] = []

            class _CapCDP:
                def eval_js(self, expr: str) -> Any:
                    captured_js.append(expr)
                    return {}

            orbit_browser.inspect_page_state(_CapCDP(), orbit.load_selectors())  # type: ignore[arg-type]
            m = re.search(
                r"const isInsideExcluded = .*?const extractCleanMarkdown = .*?\n      \};",
                captured_js[0],
                re.DOTALL,
            )
            assert m is not None
            katex_probe = (
                "const cfg = { thought_containers: [] };\n"
                + m.group(0)
                + """
const makeEl = (tag, classes, attrs, children, text) => {
  const el = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    className: classes.join(" "),
    classList: { contains: (c) => classes.includes(c) },
    childNodes: children || [],
    textContent: text || "",
    innerText: text || "",
    parentNode: null,
    matches: () => false,
    closest: (sel) => (classes.some(c => sel.includes(c)) ? el : null),
    querySelector: (sel) => {
      for (const ch of el.childNodes) {
        if (ch.nodeType !== 1) continue;
        if (sel.includes("annotation") && ch.tagName === "ANNOTATION") return ch;
        if (sel.includes('math[display="block"]') && ch.tagName === "MATH" && ch._display === "block") return ch;
        if (sel.includes(".katex-mathml") && ch.classList.contains("katex-mathml")) return ch;
        const deep = ch.querySelector(sel);
        if (deep) return deep;
      }
      return null;
    },
    _display: (attrs && attrs.display) || ""
  };
  for (const ch of el.childNodes) ch.parentNode = el;
  return el;
};
const makeText = (v) => ({ nodeType: 3, nodeValue: v, parentNode: null });
const inlineKatex = makeEl("span", ["katex"], {}, [
  makeEl("span", ["katex-mathml"], {}, [
    makeEl("math", [], {}, [
      makeEl("annotation", [], {}, [], "\\\\Delta \\\\text{PnL}")
    ])
  ]),
  makeEl("span", ["katex-html"], {}, [makeText("ΔPnL")])
]);
const blockKatex = makeEl("span", ["katex-display"], {}, [
  makeEl("span", ["katex"], {}, [
    makeEl("span", ["katex-mathml"], {}, [
      makeEl("math", [], { display: "block" }, [
        makeEl("annotation", [], {}, [], "a^2 + b^2 = c^2")
      ])
    ]),
    makeEl("span", ["katex-html"], {}, [makeText("a2+b2=c2")])
  ])
]);
const root = makeEl("div", [], {}, [
  makeEl("p", [], {}, [makeText("Metric "), inlineKatex, makeText(" ok.")]),
  blockKatex
]);
const md = extractCleanMarkdown(root);
if (!md.includes("$\\\\Delta \\\\text{PnL}$")) throw new Error("missing inline tex: " + md);
if (!md.includes("$$\\na^2 + b^2 = c^2\\n$$")) throw new Error("missing block tex: " + md);
if (md.includes("ΔPnL") || md.includes("a2+b2=c2")) throw new Error("duplicate katex html leaked: " + md);
"""
            )
            subprocess.run([node_bin, "-e", katex_probe], check=True, capture_output=True, text=True)

    def test_plugin_manifest_and_skill_md_strict_compliance(self) -> None:
        manifest = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"], "orbit")
        self.assertEqual(manifest["version"], "2.4.2")
        self.assertFalse(manifest["name"].startswith(("antigravity", "gemini", "claude", "cursor")))
        self.assertFalse(
            manifest["displayName"].lower().startswith(("antigravity", "gemini", "claude", "cursor"))
        )
        self.assertIn("homepage", manifest)
        self.assertIn("repository", manifest)
        self.assertFalse((REPO_ROOT / "hooks.json").exists())

        skill_txt = SKILL_MD.read_text(encoding="utf-8")
        self.assertTrue(skill_txt.startswith("---\nname: orbit\n"))
        self.assertLess(len(skill_txt.splitlines()), 100)
        self.assertTrue((REPO_ROOT / "skills" / "orbit" / "references" / "prompt-recipes.md").is_file())

    def test_install_sh_syntax_and_worktree_exclude(self) -> None:
        main_repo = Path(self.tmpdir.name) / "main-repo"
        worktree_dir = Path(self.tmpdir.name) / "wt-branch"
        main_repo.mkdir()
        subprocess.run(["git", "init"], cwd=main_repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"],
            cwd=main_repo,
            check=True,
            capture_output=True,
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=main_repo, check=True, capture_output=True)
        (main_repo / "README.md").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=main_repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=main_repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "worktree", "add", str(worktree_dir), "-b", "wt-feat"],
            cwd=main_repo,
            check=True,
            capture_output=True,
        )

        cfg_dir = Path(self.tmpdir.name) / "gem-cfg"
        if sys.platform == "win32":
            subprocess.run(
                [
                    "powershell",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(REPO_ROOT / "scripts" / "install.ps1"),
                    "-AttachRepo",
                    str(worktree_dir),
                ],
                env={**os.environ, "GEMINI_CONFIG_DIR": str(cfg_dir)},
                check=True,
                capture_output=True,
            )
        else:
            subprocess.run(["bash", "-n", str(REPO_ROOT / "scripts" / "install.sh")], check=True)
            subprocess.run(
                ["bash", "-n", str(REPO_ROOT / "skills" / "orbit" / "scripts" / "launch_reviewer_chrome.sh")],
                check=True,
            )
            subprocess.run(
                [
                    "bash",
                    str(REPO_ROOT / "scripts" / "install.sh"),
                    "--skill-only",
                    "--attach-repo",
                    str(worktree_dir),
                ],
                env={**os.environ, "GEMINI_CONFIG_DIR": str(cfg_dir)},
                check=True,
                capture_output=True,
            )

        self.assertTrue((worktree_dir / "GEMINI.md").exists())
        exclude_rel = subprocess.run(
            ["git", "-C", str(worktree_dir), "rev-parse", "--git-path", "info/exclude"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        exclude_path = Path(exclude_rel) if Path(exclude_rel).is_absolute() else (worktree_dir / exclude_rel)
        self.assertIn("/GEMINI.md", exclude_path.read_text(encoding="utf-8"))

    def test_resolve_session_key_precedence(self) -> None:
        orig_orbit = os.environ.pop("ORBIT_CONVERSATION_ID", None)
        orig_agy = os.environ.pop("ANTIGRAVITY_CONVERSATION_ID", None)
        try:
            self.assertEqual(orbit.resolve_session_key("custom:1", "repo", "main"), "custom:1")
            self.assertEqual(orbit.resolve_session_key(None, "repo", "main"), "repo:main")
            os.environ["ANTIGRAVITY_CONVERSATION_ID"] = "agy-456"
            self.assertEqual(orbit.resolve_session_key(None, "repo", "main"), "conv:agy-456")
            os.environ["ORBIT_CONVERSATION_ID"] = "orb-123"
            self.assertEqual(orbit.resolve_session_key(None, "repo", "main"), "conv:orb-123")
        finally:
            os.environ.pop("ORBIT_CONVERSATION_ID", None)
            os.environ.pop("ANTIGRAVITY_CONVERSATION_ID", None)
            if orig_orbit is not None:
                os.environ["ORBIT_CONVERSATION_ID"] = orig_orbit
            if orig_agy is not None:
                os.environ["ANTIGRAVITY_CONVERSATION_ID"] = orig_agy


if __name__ == "__main__":
    unittest.main()
