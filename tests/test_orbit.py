#!/usr/bin/env python3
"""Comprehensive end-to-end tests for Orbit (P0 proxy/unknown/drift/upload + P1 4-state/secrets/hooks + P2 lint)."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.server
import importlib.util
import io
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
ORBIT_SCRIPT = REPO_ROOT / "skills" / "orbit" / "scripts" / "orbit.py"
HOOK_SCRIPT = REPO_ROOT / "scripts" / "orbit_hook.py"
SKILL_MD = REPO_ROOT / "skills" / "orbit" / "SKILL.md"
PLUGIN_JSON = REPO_ROOT / "plugin.json"

spec = importlib.util.spec_from_file_location("orbit_mod", ORBIT_SCRIPT)
assert spec and spec.loader
orbit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(orbit)


class MockCDPServer:
    """In-process Chrome CDP HTTP + RFC 6455 WebSocket mock server."""

    def __init__(self) -> None:
        self.tabs: Dict[str, Dict[str, Any]] = {}
        self.reply_queue: List[str] = []
        self.default_reply: str = "[VERDICT]: PASS_DONE\n\n## 1. 审阅建议\nClean.\n\n## 2. 复核标准\nOK.\n\n## 3. 下一步规划\nDone."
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
        self.available_models: List[str] = ["Carbon", "Neon"]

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
                else:
                    self.send_error(404)

            def do_PUT(self) -> None:
                if self.path.startswith("/json/new?"):
                    raw_url = urllib.parse.unquote(self.path.split("/json/new?", 1)[1])
                    idx = len(parent.tabs) + 1
                    tab_id = f"tab-{idx:04d}"
                    tab = {
                        "id": tab_id,
                        "type": "page",
                        "url": raw_url,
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

        import urllib.parse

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
        try:
            self._ws_sock.close()
        except Exception:
            pass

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
                    tab["url"] = url
                    self.navigated_urls.append(url)
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
                elif method == "DOM.getDocument":
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {"root": {"nodeId": 1}}}))
                elif method == "DOM.querySelector":
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {"nodeId": self.query_selector_node_id}}))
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
                    cur_buf.append(params.get("text", ""))
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
                elif method == "Input.dispatchKeyEvent":
                    if params.get("type") == "keyDown" and params.get("modifiers") == 8:
                        cur_buf.append("\n")
                    self._ws_send(conn, json.dumps({"id": req_id, "result": {}}))
                elif method == "Runtime.evaluate":
                    expr = params.get("expression", "")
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
        if "document.execCommand" in expr:
            return False
        if "composerProbes" in expr:
            return {
                "pathPattern": "/app/<REDACTED_THREAD_ID>",
                "composerProbes": [{"selector": "div.ql-editor", "totalMatches": 1, "visibleMatches": 1}],
                "activeModel": self.active_model,
                "fileInputCount": 1 if self.query_selector_node_id else 0,
            }
        if "hasComposer" in expr and "responseCount" in expr:
            resps: List[str] = tab["_responses"]
            return {
                "href": tab["url"],
                "signedOut": False,
                "hasComposer": True,
                "isGenerating": False,
                "hasStopButton": False,
                "hasProgress": False,
                "responseCount": len(resps),
                "lastResponse": resps[-1] if resps else "",
                "activeModel": self.active_model,
                "approvalPrompt": self.approval_keyword,
                "errorBanner": self.error_banner,
            }
        if ("Upload" in expr and "aria-label" in expr) or "Upload files" in expr:
            return True
        if "mat-button-toggle" in expr:
            self.mode_switches.append("task" if '"Task"' in expr else "chat")
            return True
        if "bard-mode-menu-button" in expr:
            return True
        if "chosen.click()" in expr:
            m = re.search(r'const wanted = "([^"]+)"', expr)
            wanted = (m.group(1) if m else "").lower()
            for candidate in self.available_models:
                if wanted and wanted in candidate.lower():
                    self.active_model = candidate
                    self.model_switches.append(candidate)
                    return candidate
            return ""
        if "selectAllChildren" in expr:
            cur_buf.clear()
            return True
        if "send-button" in expr:
            self.submitted_chunks.append("".join(cur_buf))
            cur_buf.clear()
            if not orbit.extract_thread_id(tab["url"]):
                tab["url"] = f"https://gemini.google.com/app/threadid_{tab['id'].replace('-', '')}"
            reply = self.reply_queue.pop(0) if self.reply_queue else self.default_reply
            tab["_responses"].append(reply)
            return True
        return None


class OrbitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = MockCDPServer()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmpdir.name) / "orbit-data"
        self.orig_env = {k: os.environ.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")}
        # Poison proxy variables to guarantee P0-1 proxy bypass is always active!
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:1"
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:1"
        os.environ["ALL_PROXY"] = "socks5://127.0.0.1:1"

        self._orig_poll = orbit.poll_for_response

        def fast_poll(*args: Any, **kwargs: Any) -> Any:
            kwargs["poll_interval"] = 0.03
            return self._orig_poll(*args, **kwargs)

        orbit.poll_for_response = fast_poll  # type: ignore[assignment]

    def tearDown(self) -> None:
        orbit.poll_for_response = self._orig_poll  # type: ignore[assignment]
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

    def test_proxy_bypass_four_states_anti_spin_tab_drift_and_decision_resume(self) -> None:
        # Round 1: NEEDS_REVISION -> exit 10
        self.server.reply_queue.append(
            "[VERDICT]: NEEDS_REVISION\n\n## 1. 审阅建议\nFix ts.\n\n## 2. 复核标准\ncargo test\n\n## 3. 下一步规划\nUse arrival_ts."
        )
        rc1 = orbit.main([*self._base_args(), "--commit", "c111111", "--summary", "Initial vwap impl"])
        self.assertEqual(rc1, orbit.EXIT_NEEDS_REVISION)
        self.assertEqual(len(self.server.tabs), 1)

        # Duplicate call with identical commit/diff -> blocked by Anti-Spin (exit 16)
        rc_spin = orbit.main([*self._base_args(), "--commit", "c111111", "--summary", "Spinning without edits"])
        self.assertEqual(rc_spin, orbit.EXIT_NO_CHANGES)

        # Simulate user manually drifting the bound tab to another URL
        only_tab = next(iter(self.server.tabs.values()))
        bound_url = only_tab["url"]
        only_tab["url"] = "https://gemini.google.com/app/drifted_other_thread_999"

        # Round 2: new commit c222222 -> recovers drifted tab via Page.navigate and returns PASS_CONTINUE (20)
        self.server.reply_queue.append(
            "[VERDICT]: PASS_CONTINUE\n\n## 1. 审阅建议\nClean.\n\n## 2. 复核标准\nin-sample\n\n## 3. 下一步规划\nRun walk-forward."
        )
        rc2 = orbit.main([*self._base_args(), "--commit", "c222222", "--summary", "Fixed arrival_ts"])
        self.assertEqual(rc2, orbit.EXIT_PASS_CONTINUE)
        self.assertIn(bound_url, self.server.navigated_urls)
        self.assertEqual(len(self.server.tabs), 1)

        # Round 3: hits holdout boundary -> NEEDS_HUMAN_DECISION (14) + writes decision-brief.md
        self.server.reply_queue.append(
            "[VERDICT]: NEEDS_HUMAN_DECISION\n\n## 4. 决策选项与建议\nOption A vs Option B."
        )
        rc3 = orbit.main([*self._base_args(), "--commit", "c333333", "--summary", "Ready for locked-holdout"])
        self.assertEqual(rc3, orbit.EXIT_NEEDS_HUMAN_DECISION)
        brief = self.data_dir / "logs" / "conv_uuid-1234" / "decision-brief.md"
        self.assertTrue(brief.exists())

        # Round 4: human supplies --decision -> resumes cleanly and hits PASS_DONE (0)
        self.server.reply_queue.append("[VERDICT]: PASS_DONE\n\n## 1. 审阅建议\nAll verified.")
        rc4 = orbit.main(
            [
                *self._base_args(),
                "--commit",
                "c333333",
                "--decision",
                "Use Option B first",
                "--summary",
                "Applied Option B",
            ]
        )
        self.assertEqual(rc4, orbit.EXIT_PASS_DONE)
        self.assertIn("Use Option B first", self.server.submitted_chunks[-1])

    def test_unknown_verdict_auto_retries_and_never_false_passes(self) -> None:
        # Both initial reply and format-retry reply lack [VERDICT] -> MUST return 13, NEVER 0!
        self.server.reply_queue.extend(
            [
                "Sorry, I could not access that repository (404).",
                "Still unable to provide a structured verdict.",
            ]
        )
        rc = orbit.main([*self._base_args("conv:unknown-test"), "--commit", "a1", "--summary", "Test unknown"])
        self.assertEqual(rc, orbit.EXIT_VERDICT_UNKNOWN)
        self.assertEqual(len(self.server.submitted_chunks), 2)

        # Format-retry succeeds on second attempt -> returns proper verdict!
        self.server.reply_queue.extend(
            [
                "Analysis without header.",
                "[VERDICT]: PASS_DONE\n\n## 1. 审阅建议\nFixed header.",
            ]
        )
        rc_ok = orbit.main([*self._base_args("conv:retry-ok"), "--commit", "a2", "--summary", "Test retry success"])
        self.assertEqual(rc_ok, orbit.EXIT_PASS_DONE)

    def test_secret_scanner_blocks_and_redact_allows(self) -> None:
        fake_key = "sk-proj-" + ("A1b2C3d4" * 4)
        rc_blocked = orbit.main(
            [
                *self._base_args("conv:sec"),
                "--dry-run",
                "--summary",
                f"Config uses token {fake_key}",
            ]
        )
        self.assertEqual(rc_blocked, orbit.EXIT_SECRET_BLOCKED)

        rc_redacted = orbit.main(
            [
                *self._base_args("conv:sec"),
                "--dry-run",
                "--redact",
                "--summary",
                f"Config uses token {fake_key}",
            ]
        )
        self.assertEqual(rc_redacted, orbit.EXIT_PASS_DONE)

    def test_cdp_attachment_upload_mode(self) -> None:
        self.server.reply_queue.append("[VERDICT]: PASS_DONE\n\n## 1. Review Findings\nBundle read.")
        rc = orbit.main(
            [
                *self._base_args("conv:upload-test"),
                "--context",
                "upload",
                "--lang",
                "en",
                "--preset",
                "plan-grill",
                "--commit",
                "b123",
                "--summary",
                "Large patch uploaded via CDP DOM.setFileInputFiles",
            ]
        )
        self.assertEqual(rc, orbit.EXIT_PASS_DONE)
        self.assertEqual(len(self.server.uploaded_files), 1)
        self.assertTrue(self.server.uploaded_files[0][0].endswith("orbit-bundle-r01.md"))

    def test_stop_hook_lifecycle(self) -> None:
        env = {**os.environ, "ORBIT_DATA_DIR": str(self.data_dir)}
        ws = Path(self.tmpdir.name) / "mock-ws"
        ws.mkdir()

        # 1. SessionStart records workspace -> conversationId
        p_start = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(
                {
                    "hookEventName": "SessionStart",
                    "conversationId": "uuid-hook-1",
                    "cwd": str(ws),
                    "workspacePaths": [str(ws)],
                }
            ),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(json.loads(p_start.stdout), {})

        # 2. Stop when autopilot is OFF -> allows stop ({})
        stop_payload = {
            "hookEventName": "Stop",
            "conversationId": "uuid-hook-1",
            "cwd": str(ws),
            "fullyIdle": True,
            "terminationReason": "NO_TOOL_CALL",
            "continuationActive": False,
        }
        p_off = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(stop_payload),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(json.loads(p_off.stdout), {})

        # 3. Enable autopilot for uuid-hook-1 -> Stop hook returns {"decision": "continue", ...}
        orbit.main(["auto", "on", "--data-dir", str(self.data_dir), "--session", "conv:uuid-hook-1"])
        p_on = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(stop_payload),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        decision_on = json.loads(p_on.stdout)
        self.assertEqual(decision_on.get("decision"), "continue")

        # 4. Once NEEDS_HUMAN_DECISION is recorded, Stop hook returns {} immediately!
        orbit.LockedJsonStore(self.data_dir / "sessions.json").upsert(
            "conv:uuid-hook-1",
            {"last_verdict": "NEEDS_HUMAN_DECISION", "last_fingerprint": "non-git"},
        )
        p_halt = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(stop_payload),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(json.loads(p_halt.stdout), {})

    def test_plugin_manifest_and_skill_md_strict_compliance(self) -> None:
        manifest = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
        self.assertRegex(manifest["name"], r"^[a-z0-9]+(-[a-z0-9]+)*$")
        for forbidden in ("antigravity", "gemini", "claude", "cursor"):
            self.assertFalse(manifest["name"].startswith(forbidden))
            self.assertFalse(manifest["displayName"].lower().startswith(forbidden))
        self.assertTrue((REPO_ROOT / manifest["logo"]).exists())
        self.assertLessEqual(len(manifest.get("suggestedPrompts", [])), 3)

        skill_text = SKILL_MD.read_text(encoding="utf-8")
        self.assertNotIn("~/.gemini/config/skills", skill_text)
        self.assertNotIn("\u2014", skill_text)
        self.assertNotIn("\u2013", skill_text)
        self.assertLess(len(skill_text.splitlines()), 500)

        for doc_rel in ("README.md", "docs/README.zh-CN.md"):
            doc_text = (REPO_ROOT / doc_rel).read_text(encoding="utf-8")
            self.assertNotIn("<your-org>", doc_text)

    def test_unknown_verdict_is_terminal_in_stop_hook(self) -> None:
        ws = Path(self.tmpdir.name) / "non-git-ws"
        ws.mkdir()
        self.server.reply_queue.extend(
            [
                "No verdict here.",
                "Still malformed output.",
            ]
        )
        rc = orbit.main([*self._base_args("conv:uuid-unknown-hook"), "--cwd", str(ws), "--summary", "Trigger unknown"])
        self.assertEqual(rc, orbit.EXIT_VERDICT_UNKNOWN)

        rec = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:uuid-unknown-hook")
        assert rec is not None
        self.assertEqual(rec["last_verdict"], "VERDICT_UNKNOWN")

        orbit.main(["auto", "on", "--data-dir", str(self.data_dir), "--cwd", str(ws), "--session", "conv:uuid-unknown-hook"])
        env = {**os.environ, "ORBIT_DATA_DIR": str(self.data_dir)}
        p = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(
                {
                    "hookEventName": "Stop",
                    "conversationId": "uuid-unknown-hook",
                    "cwd": str(ws),
                    "fullyIdle": True,
                    "terminationReason": "NO_TOOL_CALL",
                    "continuationActive": False,
                }
            ),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(json.loads(p.stdout), {})

    def test_stop_hook_real_git_subdir_untracked_and_resume_after_decision(self) -> None:
        repo = Path(self.tmpdir.name) / "real-repo"
        sub = repo / "sub" / "nested"
        sub.mkdir(parents=True)
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
        (repo / "main.py").write_text("print('v1')\n", encoding="utf-8")
        subprocess.run(["git", "add", "main.py"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

        env = {**os.environ, "ORBIT_DATA_DIR": str(self.data_dir)}
        orbit.main(["auto", "on", "--data-dir", str(self.data_dir), "--cwd", str(repo), "--session", "conv:git-hook-1"])

        stop_sub_payload = {
            "hookEventName": "Stop",
            "conversationId": "git-hook-2",
            "cwd": str(sub),
            "fullyIdle": True,
            "terminationReason": "NO_TOOL_CALL",
            "continuationActive": False,
        }
        # Subdirectory cwd must match ws:<repo_root> autopilot config
        p1 = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(stop_sub_payload),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(json.loads(p1.stdout).get("decision"), "continue")

        # Record NEEDS_HUMAN_DECISION at current fingerprint -> Stop hook must halt ({})
        fp1 = orbit.collect_git_snapshot(sub)["fingerprint"]
        orbit.LockedJsonStore(self.data_dir / "sessions.json").upsert(
            "conv:git-hook-2",
            {"last_verdict": "NEEDS_HUMAN_DECISION", "last_fingerprint": fp1},
        )
        p2 = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(stop_sub_payload),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(json.loads(p2.stdout), {})

        # Create a brand-new untracked file in sub/ -> fingerprint must change and hook must resume!
        new_mod = sub / "new_module.py"
        new_mod.write_text("def hello():\n    return 'world'\n", encoding="utf-8")
        snap2 = orbit.collect_git_snapshot(sub)
        self.assertNotEqual(snap2["fingerprint"], fp1)
        self.assertIn("sub/nested/new_module.py", snap2["diff_patch"])

        p3 = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(stop_sub_payload),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(json.loads(p3.stdout).get("decision"), "continue")

        # Modifying the untracked file must change fingerprint again (no false ANTI_SPIN)
        new_mod.write_text("def hello():\n    return 'orbit'\n", encoding="utf-8")
        snap3 = orbit.collect_git_snapshot(sub)
        self.assertNotEqual(snap3["fingerprint"], snap2["fingerprint"])

    def test_upload_fallback_never_leaks_unredacted_secrets(self) -> None:
        repo = Path(self.tmpdir.name) / "leak-repo"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
        (repo / "app.py").write_text("TOKEN = 'none'\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

        fake_secret = "sk-proj-" + ("Z9y8X7w6" * 4)
        (repo / "app.py").write_text(f"TOKEN = '{fake_secret}'\n", encoding="utf-8")

        self.server.query_selector_node_id = 0
        self.server.emit_file_chooser_backend_id = None
        self.server.reply_queue.append("[VERDICT]: PASS_DONE\n\n## 1. 审阅建议\nOK.")

        rc = orbit.main(
            [
                *self._base_args("conv:fallback-redact"),
                "--cwd",
                str(repo),
                "--context",
                "upload",
                "--redact",
                "--summary",
                "Upload fallback security check",
            ]
        )
        self.assertEqual(rc, orbit.EXIT_PASS_DONE)
        sent = self.server.submitted_chunks[-1]
        self.assertNotIn(fake_secret, sent)
        self.assertIn("[REDACTED:", sent)

    def test_file_chooser_interception_upload(self) -> None:
        self.server.query_selector_node_id = 0
        self.server.emit_file_chooser_backend_id = 777
        self.server.reply_queue.append("[VERDICT]: PASS_DONE\n\n## 1. Review Findings\nAttached via FileChooser.")

        rc = orbit.main(
            [
                *self._base_args("conv:chooser-upload"),
                "--context",
                "upload",
                "--lang",
                "en",
                "--commit",
                "f777",
                "--summary",
                "Upload via intercepted file chooser",
            ]
        )
        self.assertEqual(rc, orbit.EXIT_PASS_DONE)
        self.assertEqual(self.server.intercept_file_chooser_history, [True, False])
        self.assertEqual(len(self.server.upload_calls), 1)
        self.assertEqual(self.server.upload_calls[0]["backendNodeId"], 777)
        self.assertTrue(self.server.upload_calls[0]["files"][0].endswith("orbit-bundle-r01.md"))

    def test_secret_glob_precision(self) -> None:
        ws = Path(self.tmpdir.name) / "glob-ws"
        ws.mkdir()
        _, findings_ok = orbit.scan_outbound_payload(
            texts=["clean summary"],
            changed_files=["src/secret_scanner.py", "tests/test_secrets.py"],
            repo_root=ws,
            redact=False,
        )
        self.assertEqual(findings_ok, [])

        _, findings_bad = orbit.scan_outbound_payload(
            texts=["clean summary"],
            changed_files=[".env.local", "config/prod.secret"],
            repo_root=ws,
            redact=False,
        )
        self.assertEqual(len(findings_bad), 2)

        (ws / ".orbitignore").write_text("INTERNAL_NOTES.md\n", encoding="utf-8")
        _, findings_custom = orbit.scan_outbound_payload(
            texts=["clean summary"],
            changed_files=["INTERNAL_NOTES.md"],
            repo_root=ws,
            redact=False,
        )
        self.assertEqual(len(findings_custom), 1)

    def test_doctor_reuses_existing_gemini_tab_and_reports_active_model(self) -> None:
        self.server.active_model = "Gemini 4 Neon"
        rc1 = orbit.main([*self._base_args("conv:doc1"), "--doctor", "--expect-model", "Neon"])
        rc2 = orbit.main([*self._base_args("conv:doc2"), "--doctor", "--expect-model", "Neon"])
        self.assertEqual(rc1, orbit.EXIT_PASS_DONE)
        self.assertEqual(rc2, orbit.EXIT_PASS_DONE)
        self.assertEqual(len(self.server.tabs), 1)

    def test_install_sh_syntax_and_worktree_exclude(self) -> None:
        main_repo = Path(self.tmpdir.name) / "main-repo"
        worktree_dir = Path(self.tmpdir.name) / "wt-branch"
        main_repo.mkdir()
        subprocess.run(["git", "init"], cwd=main_repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=main_repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=main_repo, check=True, capture_output=True)
        (main_repo / "README.md").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=main_repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=main_repo, check=True, capture_output=True)
        subprocess.run(["git", "worktree", "add", str(worktree_dir), "-b", "wt-feat"], cwd=main_repo, check=True, capture_output=True)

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
            subprocess.run(
                ["bash", "-n", str(REPO_ROOT / "scripts" / "install.sh")],
                check=True,
            )
            subprocess.run(
                ["bash", "-n", str(REPO_ROOT / "skills" / "orbit" / "scripts" / "launch_reviewer_chrome.sh")],
                check=True,
            )
            subprocess.run(
                ["bash", str(REPO_ROOT / "scripts" / "install.sh"), "--skill-only", "--attach-repo", str(worktree_dir)],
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

    def test_redact_strips_sensitive_file_diffs_completely(self) -> None:
        repo = Path(self.tmpdir.name) / "redact-files-repo"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        (repo / ".orbitignore").write_text("INTERNAL_NOTES.md\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py", ".orbitignore"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

        (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
        (repo / ".env").write_text("DB_PASS=plain_env_secret_999\n", encoding="utf-8")
        (repo / "INTERNAL_NOTES.md").write_text("strategy_weight = 0.87\n", encoding="utf-8")

        rc_block = orbit.main(
            [*self._base_args("conv:redact-file"), "--cwd", str(repo), "--dry-run", "--summary", "Check secrets"]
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
                    "--summary",
                    "Check redacted dry run",
                ]
            )
        self.assertEqual(rc_dry, orbit.EXIT_PASS_DONE)
        dry_out = buf.getvalue()
        self.assertNotIn("plain_env_secret_999", dry_out)
        self.assertNotIn("strategy_weight = 0.87", dry_out)
        self.assertIn("[REDACTED_SENSITIVE_FILE:", dry_out)
        self.assertIn("+x = 2", dry_out)

        self.server.reply_queue.append("[VERDICT]: PASS_DONE\n\n## 1. Review Findings\nClean.")
        rc_up = orbit.main(
            [
                *self._base_args("conv:redact-file-up"),
                "--cwd",
                str(repo),
                "--context",
                "upload",
                "--redact",
                "--summary",
                "Check redacted bundle",
            ]
        )
        self.assertEqual(rc_up, orbit.EXIT_PASS_DONE)
        bundle = self.data_dir / "logs" / "conv_redact-file-up" / "orbit-bundle-r01.md"
        bundle_txt = bundle.read_text(encoding="utf-8")
        self.assertNotIn("plain_env_secret_999", bundle_txt)
        self.assertNotIn("strategy_weight = 0.87", bundle_txt)
        self.assertIn("[REDACTED_SENSITIVE_FILE:", bundle_txt)
        self.assertIn("+x = 2", bundle_txt)

    def test_parse_verdict_strict_line_anchor(self) -> None:
        self.assertEqual(
            orbit.parse_verdict("- `[VERDICT]: PASS_DONE` — contract bullet item\nNo actual header."),
            "UNKNOWN",
        )
        self.assertEqual(
            orbit.parse_verdict("* `[VERDICT]: PASS_DONE` — asterisk bullet item\nNo actual header."),
            "UNKNOWN",
        )
        self.assertEqual(
            orbit.parse_verdict("The contract requires [VERDICT]: PASS_DONE on line 1."),
            "UNKNOWN",
        )
        self.assertEqual(
            orbit.parse_verdict("`[VERDICT]: NEEDS_REVISION`\n\n## 1. 审阅建议\nBug."),
            "NEEDS_REVISION",
        )
        self.assertEqual(
            orbit.parse_verdict("[VERDICT]: NEEDS_REVISION\n\n## 1. Review Findings\nBug."),
            "NEEDS_REVISION",
        )
        self.assertEqual(
            orbit.parse_verdict("**[VERDICT]: PASS_CONTINUE**\n\nNext step."),
            "PASS_CONTINUE",
        )
        self.assertEqual(
            orbit.parse_verdict("## [VERDICT]: NEEDS_HUMAN_DECISION\n\nChoose."),
            "NEEDS_HUMAN_DECISION",
        )

    def test_live_dom_calibration_selectors_and_privacy_filters(self) -> None:
        self.assertIn("对话", orbit.DEFAULT_SELECTORS["chat_toggle_keywords"])
        src = (REPO_ROOT / "skills" / "orbit" / "scripts" / "orbit.py").read_text(encoding="utf-8")
        self.assertIn("hasSignInBtn", src)
        self.assertIn("bard-sidenav", src)

    def test_default_task_mode_and_neon_model_auto_switch(self) -> None:
        ws = Path(self.tmpdir.name) / "neon-ws"
        ws.mkdir()
        self.server.active_model = "Carbon"
        self.server.available_models = ["Carbon", "Neon"]
        self.server.reply_queue.append("[VERDICT]: PASS_DONE\n\n## 1. Review Findings\nClean.")

        rc = orbit.main([*self._base_args("conv:task-neon"), "--cwd", str(ws), "--summary", "Default task+neon"])
        self.assertEqual(rc, orbit.EXIT_PASS_DONE)
        self.assertEqual(self.server.mode_switches, ["task"])
        self.assertEqual(self.server.model_switches, ["Neon"])
        rec = orbit.LockedJsonStore(self.data_dir / "sessions.json").get("conv:task-neon")
        assert rec is not None
        self.assertEqual(rec["mode"], "task")
        self.assertEqual(rec["last_model"], "Neon")

        # --model auto keeps current browser model without switching
        self.server.active_model = "Carbon"
        self.server.reply_queue.append("[VERDICT]: PASS_DONE\n\n## 1. Review Findings\nClean.")
        rc_auto = orbit.main(
            [*self._base_args("conv:model-auto"), "--cwd", str(ws), "--model", "auto", "--summary", "Keep current model"]
        )
        self.assertEqual(rc_auto, orbit.EXIT_PASS_DONE)
        self.assertEqual(self.server.model_switches, ["Neon"])

        # Unavailable target model warns gracefully without failing
        err_buf = io.StringIO()
        self.server.reply_queue.append("[VERDICT]: PASS_DONE\n\n## 1. Review Findings\nClean.")
        with contextlib.redirect_stderr(err_buf):
            rc_missing = orbit.main(
                [
                    *self._base_args("conv:model-missing"),
                    "--cwd",
                    str(ws),
                    "--model",
                    "NonExistentModel",
                    "--summary",
                    "Missing model graceful warning",
                ]
            )
        self.assertEqual(rc_missing, orbit.EXIT_PASS_DONE)
        self.assertIn("[MODEL_WARNING]", err_buf.getvalue())

    def test_auto_on_defaults_to_autopilot_preset_and_rebuttal_bypasses_anti_spin(self) -> None:
        ws = Path(self.tmpdir.name) / "rebuttal-ws"
        ws.mkdir()
        rc_auto = orbit.main(
            ["auto", "on", "--data-dir", str(self.data_dir), "--cwd", str(ws), "--session", "conv:auto-default"]
        )
        self.assertEqual(rc_auto, orbit.EXIT_PASS_DONE)
        cfg = orbit.LockedJsonStore(self.data_dir / "autopilot.json").get("conv:auto-default")
        assert cfg is not None
        self.assertEqual(cfg["preset"], "autopilot")
        self.assertEqual(cfg["mode"], "task")
        self.assertEqual(cfg["model"], "Neon")

        self.server.reply_queue.extend(
            [
                "[VERDICT]: NEEDS_REVISION\n\n## 1. Review Findings\nFalse positive.",
                "[VERDICT]: PASS_DONE\n\n## 1. Review Findings\nAccepted rebuttal.",
            ]
        )
        rc1 = orbit.main([*self._base_args("conv:reb"), "--cwd", str(ws), "--summary", "Round 1"])
        self.assertEqual(rc1, orbit.EXIT_NEEDS_REVISION)

        rc_spin = orbit.main([*self._base_args("conv:reb"), "--cwd", str(ws), "--summary", "No changes"])
        self.assertEqual(rc_spin, orbit.EXIT_NO_CHANGES)

        rc_reb = orbit.main(
            [*self._base_args("conv:reb"), "--cwd", str(ws), "--rebuttal", "--summary", "Counter-evidence: test proves invariant"]
        )
        self.assertEqual(rc_reb, orbit.EXIT_PASS_DONE)

    def test_decision_brief_contains_absolute_orbit_path_and_cwd(self) -> None:
        ws = Path(self.tmpdir.name) / "brief-ws"
        ws.mkdir()
        self.server.reply_queue.append("[VERDICT]: NEEDS_HUMAN_DECISION\n\n## 4. Decision Options & Recommendation\nPick A or B.")
        rc = orbit.main([*self._base_args("conv:brief-path"), "--cwd", str(ws), "--summary", "Hit fork"])
        self.assertEqual(rc, orbit.EXIT_NEEDS_HUMAN_DECISION)
        brief = self.data_dir / "logs" / "conv_brief-path" / "decision-brief.md"
        txt = brief.read_text(encoding="utf-8")
        self.assertIn(str(ORBIT_SCRIPT.resolve()), txt)
        self.assertIn(f'--cwd "{ws.resolve()}"', txt)

    def test_resolve_session_key_is_relative_cross_platform(self) -> None:
        ws = Path(self.tmpdir.name) / "cross-ws"
        nested = ws / "packages" / "core"
        nested.mkdir(parents=True)
        orbit.LockedJsonStore(self.data_dir / "active_conversations.json").upsert(
            str(ws.resolve()),
            {"conversationId": "conv-cross-123"},
        )
        orig_env = os.environ.pop("ORBIT_CONVERSATION_ID", None)
        orig_agy = os.environ.pop("ANTIGRAVITY_CONVERSATION_ID", None)
        try:
            key = orbit.resolve_session_key(None, nested, "cross-ws", "main", self.data_dir)
            self.assertEqual(key, "conv:conv-cross-123")
        finally:
            if orig_env is not None:
                os.environ["ORBIT_CONVERSATION_ID"] = orig_env
            if orig_agy is not None:
                os.environ["ANTIGRAVITY_CONVERSATION_ID"] = orig_agy


if __name__ == "__main__":
    unittest.main()
