#!/usr/bin/env python3
"""Antigravity SessionStart & Stop lifecycle hook handler for Orbit (<50ms non-blocking gate).

Reads event JSON on stdin and writes valid Antigravity hook JSON on stdout with exit code 0:
- SessionStart: binds workspace cwd -> conversationId in active_conversations.json.
- Stop: when Orbit autopilot is enabled for this conversationId (or workspace/parent repo),
  checks whether the current workspace state has reached a terminal verdict on the exact
  current (commit, diff_hash) fingerprint. If not yet reviewed, if PASS_CONTINUE /
  NEEDS_REVISION requires further work, or if code changed after a previous pause, returns
  {"decision": "continue", "reason": "..."} so Antigravity invokes orbit.py asynchronously.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
ORBIT_SCRIPT = PLUGIN_ROOT / "skills" / "orbit" / "scripts" / "orbit.py"


def _load_orbit_module() -> Any:
    spec = importlib.util.spec_from_file_location("orbit_shared", ORBIT_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load Orbit module from {ORBIT_SCRIPT}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _is_path_within(child: Path, parent: Path) -> bool:
    try:
        return child == parent or child.is_relative_to(parent)
    except AttributeError:  # pragma: no cover - Python <3.9 safety fallback
        c_str = str(child)
        p_str = str(parent).rstrip("/\\")
        return c_str == p_str or c_str.startswith(p_str + os.sep)


def _find_matching_autopilot_cfg(
    autopilot_all: Dict[str, Any],
    session_key: str,
    cwd: str,
) -> Optional[Dict[str, Any]]:
    cfg = autopilot_all.get(session_key)
    if isinstance(cfg, dict):
        return cfg

    if not cwd:
        return None

    resolved_cwd = Path(cwd).resolve()
    best_match: Optional[Dict[str, Any]] = None
    best_len = -1
    for key, val in autopilot_all.items():
        if not isinstance(key, str) or not key.startswith("ws:") or not isinstance(val, dict):
            continue
        if not val.get("enabled"):
            continue
        ws_root = Path(key[3:]).resolve()
        if _is_path_within(resolved_cwd, ws_root):
            ws_len = len(str(ws_root))
            if ws_len > best_len:
                best_len = ws_len
                best_match = val
    return best_match


def handle_session_start(payload: Dict[str, Any], base_dir: Path, orbit_mod: Any) -> Dict[str, Any]:
    conv_id = str(payload.get("conversationId") or "").strip()
    cwd = str(payload.get("cwd") or "").strip()
    ws_paths = payload.get("workspacePaths") or ([cwd] if cwd else [])
    if conv_id and ws_paths:
        active_store = orbit_mod.LockedJsonStore(base_dir / "active_conversations.json")
        for ws in ws_paths:
            if ws:
                active_store.upsert(str(Path(ws).resolve()), {"conversationId": conv_id})
    return {}


def handle_stop(payload: Dict[str, Any], base_dir: Path, orbit_mod: Any) -> Dict[str, Any]:
    if not payload.get("fullyIdle", True):
        return {}
    if payload.get("terminationReason") != "NO_TOOL_CALL":
        return {}

    conv_id = str(payload.get("conversationId") or "").strip()
    cwd = str(payload.get("cwd") or "").strip()
    if not conv_id:
        return {}

    session_key = f"conv:{conv_id}"
    auto_store = orbit_mod.LockedJsonStore(base_dir / "autopilot.json")
    autopilot_all = auto_store.list_all()

    cfg = _find_matching_autopilot_cfg(autopilot_all, session_key, cwd)
    if not isinstance(cfg, dict) or not cfg.get("enabled"):
        return {}

    # Bind workspace-level autopilot config onto this specific conversationId if not yet bound
    if session_key not in autopilot_all:
        cfg = auto_store.upsert(
            session_key,
            {
                "enabled": True,
                "workspace": cfg.get("workspace", cwd),
                "mode": cfg.get("mode", "task"),
                "model": cfg.get("model", "Neon"),
                "preset": cfg.get("preset", "autopilot"),
                "lang": cfg.get("lang", "zh"),
                "consecutive_hook_nudges": 0,
            },
        )

    nudges = 0 if not payload.get("continuationActive", False) else int(cfg.get("consecutive_hook_nudges", 0))
    if nudges >= 2:
        # Safety circuit breaker if model ignored two consecutive nudges without calling orbit.py
        auto_store.upsert(session_key, {"consecutive_hook_nudges": 0})
        return {}

    sessions = orbit_mod.LockedJsonStore(base_dir / "sessions.json").list_all()
    rec = sessions.get(session_key) or {}
    last_verdict = str(rec.get("last_verdict") or "")
    last_fp = str(rec.get("last_fingerprint") or "")
    current_fp = (
        orbit_mod.collect_git_snapshot(Path(cwd).resolve())["fingerprint"]
        if cwd and Path(cwd).exists()
        else "non-git"
    )

    if last_verdict in orbit_mod.TERMINAL_VERDICTS and last_fp == current_fp:
        return {}

    auto_store.upsert(session_key, {"consecutive_hook_nudges": nudges + 1})

    mode = cfg.get("mode", "task")
    model = str(cfg.get("model") or "Neon").strip()
    preset = cfg.get("preset", "autopilot")
    lang = cfg.get("lang", "zh")
    cwd_flag = f'--cwd "{cwd}" ' if cwd else ""
    model_flag = f'--model "{model}" ' if model else ""
    cmd_hint = (
        f'python3 "{ORBIT_SCRIPT}" {cwd_flag}--session "{session_key}" '
        f'--mode {mode} {model_flag}--preset {preset} --lang {lang} --summary "<concise summary>"'
    )

    if last_verdict == "PASS_CONTINUE" and last_fp == current_fp:
        reason = (
            "Orbit autopilot returned PASS_CONTINUE on the previous milestone. "
            "Execute the Next-Step Plan now, then invoke Orbit again via run_command: "
            + cmd_hint
        )
    elif last_verdict == "NEEDS_REVISION" and last_fp == current_fp:
        reason = (
            "Orbit autopilot has unresolved NEEDS_REVISION items. "
            "Verify the findings locally, apply valid fixes, run Verification Criteria, and invoke: "
            + cmd_hint
        )
    else:
        reason = (
            "Orbit autopilot is active for this conversation, and the current workspace state has not been verified yet. "
            "Run Orbit via run_command before stopping: "
            + cmd_hint
        )

    return {"decision": "continue", "reason": reason}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}

        orbit_mod = _load_orbit_module()
        event = payload.get("hookEventName", "")
        base = orbit_mod.default_data_dir()

        if event == "SessionStart":
            out = handle_session_start(payload, base, orbit_mod)
        elif event == "Stop":
            out = handle_stop(payload, base, orbit_mod)
        else:
            out = {}
    except Exception:
        out = {}

    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
