"""CLI argument parsing, subcommand routing, and CDP message exchange for Orbit."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import browser
from .cdp import (
    CDPError,
    CDPSession,
    count_matching_thread_tabs,
    ensure_reviewer_browser,
    extract_thread_id,
    find_bound_tab_ws_url,
    open_or_reuse_tab,
    prune_duplicate_zombie_tabs,
)
from .config import load_config, load_selectors, save_config
from .constants import (
    EXIT_ERROR,
    EXIT_OK,
    EXIT_SECRET_BLOCKED,
    GEMINI_APP_URL,
    SESSION_HEALTH_ROUND_WARN,
    VALID_CONTEXTS,
    VALID_MODES,
    VALID_PRESETS,
)
from .git_context import collect_committed_range_diff, collect_git_snapshot, normalize_github_url
from .payload import build_payload, extract_verdict
from .security import scan_outbound_payload
from .store import LockedJsonStore, resolve_session_key, safe_slug


def ensure_utf8_stdio() -> None:
    """Reconfigure stdout/stderr to UTF-8 on Windows cp1252 consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(Exception):
                reconfigure(encoding="utf-8", errors="replace")


def build_arg_parser() -> argparse.ArgumentParser:
    """Construct Orbit CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Orbit: 1-to-1 Antigravity <-> Gemini Web (Task/Chat) CDP transport primitive."
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=["config"],
        help="Optional subcommand: 'config' (show|set)",
    )
    parser.add_argument(
        "action",
        nargs="?",
        choices=["show", "set"],
        help="Subcommand action for 'config': show|set",
    )
    parser.add_argument(
        "--scope",
        choices=["global", "workspace"],
        default="global",
        help="Target scope for `config set` (default: global ~/.config/agy-orbit/config.json)",
    )
    parser.add_argument(
        "--session",
        help="Explicit 1-to-1 session key (defaults to env conversationId or <repo>:<branch>)",
    )
    parser.add_argument(
        "--mode",
        type=str.lower,
        choices=list(VALID_MODES),
        default=None,
        help="Gemini Web mode (task or chat; case-insensitive)",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Target Gemini Web model to auto-select (e.g., Neon, Carbon, or 'auto')",
    )
    parser.add_argument(
        "--thinking",
        default=None,
        help="Thinking/reasoning effort level (auto, off, low, medium, high, deep, or custom label)",
    )
    parser.add_argument(
        "--apply-settings",
        action="store_true",
        help=(
            "Force re-applying --model/--thinking on an already-bound thread "
            "instead of preserving live browser state"
        ),
    )
    parser.add_argument(
        "--context",
        type=str.lower,
        choices=list(VALID_CONTEXTS),
        default=None,
        help="Context delivery mode (auto, diff, upload, github, none; case-insensitive)",
    )
    parser.add_argument(
        "--preset",
        type=str.lower,
        choices=list(VALID_PRESETS),
        default=None,
        help="Optional structured review protocol preset (none, audit, recheck, premortem, research)",
    )
    parser.add_argument(
        "--base",
        default=None,
        help="Git base ref or commit range for delta diff (e.g. origin/main, abc..def, or 'auto')",
    )
    parser.add_argument("--repo", help="Override repository HTTPS URL (used with --context github)")
    parser.add_argument("--branch", help="Override Git branch name")
    parser.add_argument("--commit", help="Override commit SHA")
    parser.add_argument(
        "-m",
        "--message",
        "--prompt",
        "--summary",
        dest="message",
        help="Message/prompt text to send to Gemini Web (reads stdin if omitted)",
    )
    parser.add_argument(
        "--message-file",
        "--prompt-file",
        "--summary-file",
        dest="message_file",
        type=Path,
        help="Read outgoing message/prompt text from file",
    )
    parser.add_argument(
        "--redact",
        action="store_true",
        help="Strip sensitive file diffs and mask inline secrets instead of blocking",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run secret scan and print full outgoing prompt without touching Chrome",
    )
    parser.add_argument(
        "--no-github-mention",
        action="store_true",
        help="Omit @GitHub prefix in --context github mode",
    )
    parser.add_argument(
        "--no-auto-launch",
        action="store_true",
        help="Do not auto-launch Chrome if CDP port is closed",
    )
    parser.add_argument(
        "--collect-only",
        action="store_true",
        help="Collect latest reply from bound tab after manual browser confirmation",
    )
    parser.add_argument(
        "--reset-session",
        action="store_true",
        help="Clear stored binding & round counter for --session",
    )
    parser.add_argument(
        "--list-sessions",
        action="store_true",
        help="Print all bound 1-to-1 sessions as JSON and exit",
    )
    parser.add_argument(
        "--inspect-dom",
        action="store_true",
        help="Output redacted DOM selector diagnostics for the active Gemini tab",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Verify Chrome CDP connectivity (proxy-bypassed) & Gemini Web sign-in",
    )
    parser.add_argument("--port", type=int, default=None, help="Chrome remote debugging port")
    parser.add_argument("--profile-dir", type=Path, default=None, help="Isolated Chrome user-data-dir")
    parser.add_argument("--data-dir", type=Path, default=None, help="Persistent Orbit logs/state dir")
    parser.add_argument("--cwd", type=Path, default=None, help="Target workspace directory")
    parser.add_argument(
        "--expect-model",
        default=None,
        help="Warn on stderr if active Gemini web model does not match this substring",
    )
    parser.add_argument("--timeout", type=float, default=None, help="Max wait seconds for Gemini response")
    return parser


def _cli_overrides(args: argparse.Namespace) -> Dict[str, Any]:
    return {
        "mode": args.mode,
        "model": args.model,
        "thinking": args.thinking,
        "context": args.context,
        "preset": args.preset,
        "timeout": args.timeout,
        "port": args.port,
        "profile_dir": args.profile_dir,
        "data_dir": args.data_dir,
        "expect_model": args.expect_model,
    }


def _handle_config_command(args: argparse.Namespace, work_dir: Path) -> int:
    action = args.action or "show"
    if action == "set":
        updates = {k: v for k, v in _cli_overrides(args).items() if v is not None}
        if not updates:
            raise CDPError(
                "No configuration keys provided for `config set`. "
                "Pass --mode, --model, --thinking, --context, --timeout, --port, etc."
            )
        saved_path = save_config(updates, scope=args.scope, work_dir=work_dir)
        resolved = load_config(work_dir)
        print(f"[ORBIT_CONFIG]: Saved {args.scope} config to {saved_path}")
        print(json.dumps(resolved.to_display_dict(), indent=2, ensure_ascii=False))
        return EXIT_OK

    resolved = load_config(work_dir, _cli_overrides(args))
    print(json.dumps(resolved.to_display_dict(), indent=2, ensure_ascii=False))
    return EXIT_OK


def _resolve_message_text(args: argparse.Namespace) -> str:
    if args.message_file:
        text = str(args.message_file.read_text(encoding="utf-8-sig", errors="replace"))
    elif args.message is not None:
        text = str(args.message)
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        raise CDPError("Missing message: pass -m/--message, --message-file, or pipe via stdin.")

    if not text.strip():
        raise CDPError("Message text cannot be empty.")
    return text


def _reply_hash(text: str) -> str:
    """Return SHA-256 hex digest of normalized reply text, or empty string."""
    normalized = text.strip()
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _archive_session_logs(log_dir: Path) -> Optional[Path]:
    """Move prior round prompts/replies/bundles into an archive subdirectory on reset."""
    if not log_dir.is_dir():
        return None
    stale_files = [
        p
        for p in sorted(log_dir.iterdir())
        if p.is_file() and (p.name.startswith("round-") or p.name.startswith("orbit-bundle-"))
    ]
    if not stale_files:
        return None

    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    archive_dir = log_dir / f"archive-{stamp}"
    suffix = 2
    while archive_dir.exists():
        archive_dir = log_dir / f"archive-{stamp}-{suffix}"
        suffix += 1
    archive_dir.mkdir(parents=True, exist_ok=True)
    for item in stale_files:
        shutil.move(str(item), str(archive_dir / item.name))
    return archive_dir


def main(argv: Optional[List[str]] = None) -> int:
    """Execute Orbit CLI command and return exit code (0=ok, 2=error, 15=secret blocked)."""
    ensure_utf8_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    work_dir = (args.cwd or Path.cwd()).resolve()

    if args.command == "config":
        try:
            return _handle_config_command(args, work_dir)
        except CDPError as exc:
            print(f"[CONFIG_ERROR]: {exc}", file=sys.stderr)
            return EXIT_ERROR

    cfg = load_config(work_dir, _cli_overrides(args))
    store = LockedJsonStore(cfg.data_dir / "sessions.json")
    selectors = load_selectors()

    if args.list_sessions:
        print(json.dumps(store.list_all(), indent=2, ensure_ascii=False))
        return EXIT_OK

    git_snap = collect_git_snapshot(work_dir)
    if args.repo is not None:
        git_snap["repo_url"] = normalize_github_url(args.repo)
    if args.branch:
        git_snap["branch"] = args.branch
    if args.commit:
        git_snap["commit"] = args.commit
        git_snap["fingerprint"] = f"{args.commit}:{git_snap.get('diff_hash', 'manual')}"

    session_key = resolve_session_key(args.session, git_snap["repo_name"], git_snap["branch"])
    log_dir = cfg.data_dir / "logs" / safe_slug(session_key)

    if args.reset_session:
        removed = store.delete(session_key)
        archived_dir = _archive_session_logs(log_dir) if (removed or log_dir.is_dir()) else None
        arch_note = f" Archived prior logs to {archived_dir}." if archived_dir else ""
        print(f"Session '{session_key}' reset (existed={removed}).{arch_note}")
        if not (args.message or args.message_file):
            return EXIT_OK

    try:
        existing = store.get(session_key) or {}
        if args.base:
            raw_base = str(args.base).strip()
            resolved_base = (
                str(existing.get("last_commit") or "").strip() if raw_base.lower() == "auto" else raw_base
            )
            if resolved_base and resolved_base not in ("UNCOMMITTED", git_snap["commit"]):
                git_snap = collect_git_snapshot(work_dir, diff_base=resolved_base)
                if args.repo is not None:
                    git_snap["repo_url"] = normalize_github_url(args.repo)
                if args.branch:
                    git_snap["branch"] = args.branch
                if args.commit:
                    git_snap["commit"] = args.commit
                    git_snap["fingerprint"] = f"{args.commit}:{git_snap.get('diff_hash', 'manual')}"

        env_conv = os.environ.get("ORBIT_CONVERSATION_ID") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID")

        if args.doctor or args.inspect_dom:
            info = ensure_reviewer_browser(cfg.port, cfg.profile_dir, auto_launch=not args.no_auto_launch)
            target, _, expected_thread_url = open_or_reuse_tab(
                cfg.port, existing if existing else None, reuse_any_gemini=True
            )
            ws_url = target.get("webSocketDebuggerUrl")
            if not isinstance(ws_url, str) or not ws_url:
                raise CDPError("No webSocketDebuggerUrl on target page")
            with CDPSession(ws_url) as cdp:
                cdp.call("Page.enable")
                if args.doctor:
                    state = browser.wait_for_composer(
                        cdp,
                        selectors,
                        timeout=20.0,
                        expected_url=expected_thread_url or GEMINI_APP_URL,
                    )
                    active_model = str(state.get("activeModel") or "unknown")
                    stuck_stop = browser.is_stuck_stop_state(state)
                    gen_display = "False(stuck_stop)" if stuck_stop else str(bool(state.get("isGenerating")))
                    print(
                        f"[1/2] Connected to {info.get('Browser', 'Chromium')} "
                        f"on 127.0.0.1:{cfg.port} (proxy bypassed)"
                    )
                    print(
                        f"[2/2] Composer ready at {state.get('href')} "
                        f"(signed in: OK, active_model={active_model}, "
                        f"configured={{mode={cfg.mode}, model={cfg.model}, thinking={cfg.thinking}}}, "
                        f"round={existing.get('round', 0)}, "
                        f"state={existing.get('last_state') or 'NEW'}, "
                        f"generating={gen_display}, "
                        f"responses={state.get('responseCount', 0)}, "
                        f"last_actions={bool(state.get('lastResponseHasActions'))}, "
                        f"composer_chars={state.get('composerLength', 0)}, "
                        f"vis={state.get('documentVisibility') or '?'})"
                    )
                    if stuck_stop:
                        print(
                            "[COLLECT_READY]: Latest response already rendered action bar despite "
                            "Stop button — re-run with --collect-only to collect it.",
                            file=sys.stderr,
                        )
                    target_thread_url = expected_thread_url or str(state.get("href") or "")
                    pruned_zombies = prune_duplicate_zombie_tabs(
                        cfg.port,
                        target_thread_url,
                        str(target.get("id") or ""),
                    )
                    if pruned_zombies > 0:
                        print(
                            f"[TAB_CLEANUP]: Closed {pruned_zombies} duplicate unloaded Chrome tab(s) "
                            f"for {target_thread_url}.",
                            file=sys.stderr,
                        )
                    dup_tabs = count_matching_thread_tabs(cfg.port, target_thread_url)
                    if dup_tabs > 1:
                        print(
                            f"[TAB_WARNING]: Found {dup_tabs} open Chrome tabs for "
                            f"{target_thread_url}; close duplicate background tabs to avoid stale state.",
                            file=sys.stderr,
                        )
                    if not args.session and not env_conv and not existing:
                        ws_root_str = str(git_snap["root"])
                        active_convs = [
                            k
                            for k, v in store.list_all().items()
                            if k.startswith("conv:")
                            and isinstance(v, dict)
                            and str(v.get("workspace_root") or "") == ws_root_str
                        ]
                        if active_convs:
                            print(
                                "[SESSION_NOTE]: Running without ANTIGRAVITY_CONVERSATION_ID "
                                f"(e.g. inside an MCP subprocess); found bound workspace session(s): "
                                f"{', '.join(active_convs[:3])}.",
                                file=sys.stderr,
                            )
                    tooltip = str(state.get("sendButtonTooltip") or "")
                    if browser.is_failed_upload_tooltip(tooltip):
                        print(
                            f"[UPLOAD_WARNING]: Send button on active tab is disabled ({tooltip}).",
                            file=sys.stderr,
                        )
                    if cfg.expect_model:
                        expected_m = cfg.expect_model
                    elif not existing and cfg.model.lower() not in ("auto", "default", "none"):
                        expected_m = cfg.model
                    else:
                        expected_m = ""
                    if (
                        expected_m
                        and active_model != "unknown"
                        and expected_m.lower() not in active_model.lower()
                    ):
                        print(
                            f"[MODEL_WARNING]: Active Gemini web model '{active_model}' "
                            f"does not match configured target '{expected_m}'.",
                            file=sys.stderr,
                        )
                if args.inspect_dom:
                    diag = browser.inspect_dom_diagnostics(cdp, selectors)
                    print(json.dumps(diag, indent=2, ensure_ascii=False))
            return EXIT_OK

        current_round = int(existing.get("round", 0))

        if args.session and env_conv:
            bound_key = f"conv:{env_conv}"
            if session_key != bound_key and store.get(bound_key):
                print(
                    f"[SESSION_NOTE]: Using explicit --session '{session_key}' instead of bound "
                    f"Antigravity conversation '{bound_key}'. Omit --session for automatic 1-to-1 binding.",
                    file=sys.stderr,
                )

        prompt_text = ""
        clean_diff = ""
        bundle_path: Optional[Path] = None

        if not args.collect_only:
            message_text = _resolve_message_text(args)
            next_round = current_round + 1
            payload_mode = str(existing.get("mode") or cfg.mode)
            prompt_text, bundle_path, security_findings, clean_diff = build_payload(
                round_num=next_round,
                context_mode=cfg.context,
                git_snap=git_snap,
                message=message_text,
                mention_github=not args.no_github_mention,
                log_dir=log_dir,
                redact=args.redact,
                preset=cfg.preset,
                mode=payload_mode,
            )
            if security_findings and not args.redact:
                print(
                    "[SECRET_SCAN_BLOCKED]: Outbound payload blocked by sensitive content check:",
                    file=sys.stderr,
                )
                for item in security_findings:
                    print(f"  - {item}", file=sys.stderr)
                print(
                    "Remove/exclude sensitive files or secrets, "
                    "or pass --redact to strip sensitive file diffs and mask inline secrets.",
                    file=sys.stderr,
                )
                return EXIT_SECRET_BLOCKED

            if args.dry_run:
                print(
                    f"=== ORBIT DRY RUN (session={session_key}, round={next_round}, "
                    f"mode={cfg.mode}, model={cfg.model}, thinking={cfg.thinking}, preset={cfg.preset}) ==="
                )
                if bundle_path:
                    print(f"[Attachment Bundle]: {bundle_path} ({bundle_path.stat().st_size} bytes)")
                print(prompt_text)
                return EXIT_OK

            if next_round >= SESSION_HEALTH_ROUND_WARN:
                print(
                    f"[SESSION_HEALTH]: Bound thread is at round {next_round}; consider rolling over "
                    "with a distilled handoff + --reset-session if responses slow down.",
                    file=sys.stderr,
                )

            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / f"round-{next_round:02d}-prompt.md").write_text(prompt_text, encoding="utf-8")
        else:
            next_round = max(1, current_round)

        ensure_reviewer_browser(cfg.port, cfg.profile_dir, auto_launch=not args.no_auto_launch)
        target, is_new_thread, expected_thread_url = open_or_reuse_tab(
            cfg.port, existing if existing else None
        )
        if expected_thread_url:
            pruned = prune_duplicate_zombie_tabs(cfg.port, expected_thread_url, str(target.get("id") or ""))
            if pruned > 0:
                print(
                    f"[TAB_CLEANUP]: Closed {pruned} duplicate unloaded Chrome tab(s) for "
                    f"{expected_thread_url}.",
                    file=sys.stderr,
                )
        ws_url = target.get("webSocketDebuggerUrl")
        if not isinstance(ws_url, str) or not ws_url:
            raise CDPError(
                f"Target {target.get('id')} has no webSocketDebuggerUrl (close DevTools on that tab)."
            )

        with CDPSession(ws_url, timeout=30.0) as cdp:
            cdp.call("Page.enable")
            cdp.set_focus_emulation(True)
            pre_state = browser.wait_for_composer(
                cdp,
                selectors,
                timeout=30.0,
                expected_url=expected_thread_url or GEMINI_APP_URL,
            )

            if expected_thread_url:
                expected_tid = extract_thread_id(expected_thread_url)
                live_tid = extract_thread_id(str(pre_state.get("href") or ""))
                if expected_tid and live_tid != expected_tid:
                    cdp.call("Page.navigate", {"url": expected_thread_url})
                    time.sleep(1.0)
                    pre_state = browser.wait_for_composer(
                        cdp,
                        selectors,
                        timeout=30.0,
                        expected_url=expected_thread_url,
                    )

            baseline_count = int(pre_state.get("responseCount", 0))
            baseline_last = str(pre_state.get("lastResponse") or "")
            effective_mode = cfg.mode if is_new_thread else str(existing.get("mode") or cfg.mode)
            applied_thinking = cfg.thinking if is_new_thread else str(existing.get("thinking") or "auto")

            if args.collect_only:
                last_state = str(existing.get("last_state") or "")
                if last_state in ("IN_FLIGHT", "NEEDS_USER_APPROVAL") and (
                    "baseline_reply_hash" in existing or "baseline_response_count" in existing
                ):
                    saved_base_count = int(existing.get("baseline_response_count", 0))
                    saved_base_hash = str(existing.get("baseline_reply_hash") or "")
                    live_last = str(pre_state.get("lastResponse") or "").strip()
                    live_hash = _reply_hash(live_last)
                    live_count = int(pre_state.get("responseCount", 0))
                    has_newer = bool(live_last) and (
                        live_count > saved_base_count
                        or (bool(saved_base_hash) and live_hash != saved_base_hash)
                        or (not saved_base_hash and bool(live_last))
                    )
                    if has_newer:
                        baseline_count = saved_base_count
                        baseline_last = ""
                    elif pre_state.get("isGenerating") or pre_state.get("approvalPrompt"):
                        baseline_count = saved_base_count
                        baseline_last = live_last
                    else:
                        print(
                            f"[STALE_REPLY]: No new Gemini response found for round {next_round} at "
                            f"{pre_state.get('href', GEMINI_APP_URL)} "
                            "(latest reply matches previous completed round; "
                            f"composer_chars={pre_state.get('composerLength', 0)}).",
                            file=sys.stderr,
                        )
                        return EXIT_ERROR
                else:
                    live_last = str(pre_state.get("lastResponse") or "").strip()
                    if (
                        last_state == "OK"
                        and existing.get("last_reply_hash")
                        and _reply_hash(live_last) == str(existing.get("last_reply_hash"))
                    ):
                        print(
                            f"[COLLECT_NOTE]: Re-collecting already-completed round {next_round} "
                            "reply (no newer turn in browser).",
                            file=sys.stderr,
                        )
                    baseline_count = max(0, baseline_count - 1)
                    baseline_last = ""
            else:
                if (
                    browser.is_stuck_stop_state(pre_state)
                    and str(pre_state.get("sendButtonState") or "") == "stop"
                    and browser.recover_stuck_stop_state(cdp, selectors, expected_url=expected_thread_url)
                ):
                    print(
                        "[SESSION_STATE]: Reloaded bound Gemini thread to clear stuck Stop button "
                        "before sending.",
                        file=sys.stderr,
                    )
                    pre_state = browser.inspect_page_state(cdp, selectors)
                    baseline_count = int(pre_state.get("responseCount", 0))
                    baseline_last = str(pre_state.get("lastResponse") or "")
                if browser.is_failed_upload_tooltip(str(pre_state.get("sendButtonTooltip") or "")):
                    if browser.recover_failed_upload_state(cdp, selectors, expected_url=expected_thread_url):
                        print(
                            "[UPLOAD_WARNING]: Cleared stuck failed-upload state on bound Gemini thread "
                            "before sending.",
                            file=sys.stderr,
                        )
                        pre_state = browser.inspect_page_state(cdp, selectors)
                        baseline_count = int(pre_state.get("responseCount", 0))
                        baseline_last = str(pre_state.get("lastResponse") or "")
                    else:
                        print(
                            "[UPLOAD_WARNING]: Bound Gemini thread still shows a failed upload "
                            "attachment lock.",
                            file=sys.stderr,
                        )
                if is_new_thread:
                    if not browser.switch_gemini_mode(cdp, selectors, cfg.mode):
                        print(
                            f"[MODE_WARNING]: Could not switch Gemini web mode to '{cfg.mode}' "
                            "(mode toggle not found or did not activate).",
                            file=sys.stderr,
                        )
                    pre_state = browser.inspect_page_state(cdp, selectors)
                    baseline_count = int(pre_state.get("responseCount", 0))
                    baseline_last = str(pre_state.get("lastResponse") or "")

                if is_new_thread or args.apply_settings:
                    target_model = cfg.model.strip()
                    if target_model and target_model.lower() not in ("auto", "default", "none"):
                        switched_ok, switched_model = browser.switch_gemini_model(
                            cdp, selectors, target_model
                        )
                        if not switched_ok:
                            print(
                                f"[MODEL_WARNING]: Could not switch Gemini web model to '{target_model}' "
                                f"(active='{switched_model or 'unknown'}').",
                                file=sys.stderr,
                            )
                        pre_state = browser.inspect_page_state(cdp, selectors)
                        baseline_count = int(pre_state.get("responseCount", 0))
                        baseline_last = str(pre_state.get("lastResponse") or "")

                    target_thinking = cfg.thinking.strip()
                    if target_thinking and target_thinking.lower() not in ("auto", "default", "none"):
                        think_ok, think_label = browser.switch_thinking_level(cdp, selectors, target_thinking)
                        if not think_ok:
                            print(
                                f"[THINKING_WARNING]: No thinking-level control matched '{target_thinking}' "
                                "on the active Gemini Web UI.",
                                file=sys.stderr,
                            )
                        else:
                            applied_thinking = think_label
                else:
                    pre_state = browser.inspect_page_state(cdp, selectors)
                    baseline_count = int(pre_state.get("responseCount", 0))
                    baseline_last = str(pre_state.get("lastResponse") or "")
                    live_model = str(pre_state.get("activeModel") or "")
                    if (
                        args.model
                        and args.model.strip().lower() not in ("", "auto", "default", "none")
                        and live_model
                        and args.model.strip().lower() not in live_model.lower()
                    ):
                        print(
                            f"[SESSION_STATE]: Keeping live browser model '{live_model}' "
                            "on existing thread (pass --apply-settings to override).",
                            file=sys.stderr,
                        )

                if not pre_state.get("activeModel"):
                    pre_state = browser.inspect_page_state(cdp, selectors)
                active_model = str(pre_state.get("activeModel") or "")
                if cfg.expect_model and active_model and cfg.expect_model.lower() not in active_model.lower():
                    print(
                        f"[MODEL_WARNING]: Active Gemini web model '{active_model}' "
                        f"does not match --expect-model '{cfg.expect_model}'.",
                        file=sys.stderr,
                    )

                preserve_existing = False
                if cfg.context == "github" and git_snap["repo_url"]:
                    import_reasons: List[str] = []
                    repo_imported = browser.import_github_repo_via_cdp(
                        cdp,
                        selectors,
                        git_snap["repo_url"],
                        branch=git_snap["branch"],
                        reason_out=import_reasons,
                    )
                    if repo_imported:
                        preserve_existing = True
                        if prompt_text.startswith("@GitHub "):
                            prompt_text = prompt_text[len("@GitHub ") :]
                    else:
                        reason_note = f" (reason={import_reasons[-1]})" if import_reasons else ""
                        print(
                            f"[GITHUB_IMPORT_WARNING]: Could not attach GitHub repo '{git_snap['repo_url']}' "
                            f"via Import Code dialog{reason_note}; continuing with prompt text.",
                            file=sys.stderr,
                        )
                        fb_base = str(args.base or "").strip()
                        if not fb_base or fb_base.lower() == "auto":
                            fb_base = str(existing.get("last_commit") or "").strip()
                        if (
                            git_snap["is_git"]
                            and fb_base
                            and fb_base not in ("UNCOMMITTED", git_snap["commit"])
                        ):
                            fb_range, fb_stat, fb_files, fb_patch = collect_committed_range_diff(
                                git_snap["root"], fb_base
                            )
                            if fb_patch:
                                fb_sanitized, fb_findings = scan_outbound_payload(
                                    texts=[fb_patch],
                                    changed_files=fb_files,
                                    repo_root=git_snap["root"],
                                    redact=args.redact,
                                    diff_text_index=0,
                                )
                                if not fb_findings or args.redact:
                                    fb_clean = fb_sanitized[0]
                                    clean_diff = fb_clean
                                    if len(fb_clean) > 5000:
                                        log_dir.mkdir(parents=True, exist_ok=True)
                                        fb_bundle_name = f"orbit-bundle-r{next_round:02d}.md"
                                        bundle_path = log_dir / fb_bundle_name
                                        bundle_path.write_text(
                                            f"# Orbit Committed Diff Fallback ({fb_range})\n\n"
                                            f"## Diff Stat\n```\n{fb_stat or '(no stat)'}\n```\n\n"
                                            f"## Unified Diff\n```diff\n{fb_clean}\n```\n",
                                            encoding="utf-8",
                                        )
                                        prompt_text += (
                                            f"\n\n*(Committed diff `{fb_range}` attached as "
                                            f"`{fb_bundle_name}` after Import Code fallback.)*\n"
                                        )
                                    else:
                                        prompt_text += (
                                            f"\n\n### Committed Diff Fallback (`{fb_range}`)\n"
                                            f"```\n{fb_stat}\n```\n```diff\n{fb_clean}\n```\n"
                                        )
                                    print(
                                        f"[GITHUB_IMPORT_FALLBACK]: Attached committed diff ({fb_range}) "
                                        "after Import Code dialog failed.",
                                        file=sys.stderr,
                                    )

                if bundle_path is not None:
                    uploaded = browser.upload_attachment_via_cdp(cdp, selectors, bundle_path)
                    if not uploaded:
                        print(
                            f"[UPLOAD_WARNING]: Could not attach '{bundle_path.name}' via CDP; "
                            "falling back to inline diff snippet.",
                            file=sys.stderr,
                        )
                        post_upload_state = browser.inspect_page_state(cdp, selectors)
                        if browser.is_failed_upload_tooltip(
                            str(post_upload_state.get("sendButtonTooltip") or "")
                        ) and browser.recover_failed_upload_state(
                            cdp, selectors, expected_url=expected_thread_url
                        ):
                            pre_state = browser.inspect_page_state(cdp, selectors)
                            baseline_count = int(pre_state.get("responseCount", 0))
                            baseline_last = str(pre_state.get("lastResponse") or "")
                        marker = f"*(Full local diff attached as `{bundle_path.name}`.)*"
                        prompt_text = prompt_text.replace(f"\n\n{marker}", "").replace(marker, "")
                        fallback_diff = clean_diff[:8000]
                        if fallback_diff:
                            prompt_text += f"\n```diff\n{fallback_diff}\n```\n"
                browser.submit_prompt(cdp, selectors, prompt_text, preserve_existing=preserve_existing)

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
                        "mode": effective_mode,
                        "thinking": applied_thinking,
                        "tab_id": target.get("id"),
                        "thread_url": live_href,
                        "round": next_round,
                        "last_state": "IN_FLIGHT",
                        "baseline_response_count": baseline_count,
                        "baseline_reply_hash": _reply_hash(baseline_last),
                        "repo": git_snap["repo_url"],
                        "branch": git_snap["branch"],
                        "workspace_root": str(git_snap["root"]),
                        "last_commit": git_snap["commit"],
                        "last_fingerprint": git_snap["fingerprint"],
                    },
                )

            saved_after = store.get(session_key) or {}
            poll_thread_url = str(
                saved_after.get("thread_url") or expected_thread_url or pre_state.get("href") or ""
            )
            saved_tid_for_reconnect = str(target.get("id") or "")

            def _reconnect_cdp() -> Optional[CDPSession]:
                new_ws = find_bound_tab_ws_url(cfg.port, saved_tid_for_reconnect, poll_thread_url)
                if not new_ws:
                    return None
                try:
                    return CDPSession(new_ws, timeout=30.0)
                except CDPError:
                    return None

            reply_text, final_href, approval_kw, err_banner = browser.poll_for_response(
                cdp,
                selectors,
                baseline_count=baseline_count,
                baseline_last_text=baseline_last,
                mode=effective_mode,
                timeout_sec=cfg.timeout,
                reconnect_fn=_reconnect_cdp,
            )

        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / f"round-{next_round:02d}-reply.md").write_text(reply_text, encoding="utf-8")

        effective_thread_url = (
            final_href if extract_thread_id(final_href) else str(existing.get("thread_url") or final_href)
        )

        if approval_kw:
            store.upsert(
                session_key,
                {
                    "tab_id": target.get("id"),
                    "thread_url": effective_thread_url,
                    "round": next_round,
                    "last_state": "NEEDS_USER_APPROVAL",
                    "last_fingerprint": git_snap["fingerprint"],
                },
            )
            print(
                f"[NEEDS_USER_APPROVAL]: Gemini {effective_mode} paused on browser confirmation "
                f"('{approval_kw}').\n"
                f"Thread URL: {effective_thread_url}\n"
                "Approve in Reviewer Chrome, then re-run with --collect-only.",
                file=sys.stderr,
            )
            return EXIT_ERROR

        if err_banner and not reply_text.strip():
            print(
                f"[GEMINI_WEB_ERROR]: Detected web error banner ('{err_banner}') at {effective_thread_url}",
                file=sys.stderr,
            )
            return EXIT_ERROR

        active_model = str(pre_state.get("activeModel") or existing.get("last_model") or "")
        verdict = extract_verdict(reply_text)
        upsert_payload: Dict[str, Any] = {
            "mode": effective_mode,
            "thinking": applied_thinking,
            "tab_id": target.get("id"),
            "thread_url": effective_thread_url,
            "round": next_round,
            "last_state": "OK",
            "last_model": active_model,
            "last_reply_hash": _reply_hash(reply_text),
            "workspace_root": str(git_snap["root"]),
            "last_commit": git_snap["commit"],
            "last_fingerprint": git_snap["fingerprint"],
        }
        if verdict:
            upsert_payload["last_verdict"] = verdict
        record = store.upsert(session_key, upsert_payload)

        print(reply_text)
        verdict_part = f" verdict={verdict}" if verdict else ""
        print(
            f"\n<!-- orbit: session={session_key} round={record['round']} mode={effective_mode} "
            f"model={active_model or 'unknown'}{verdict_part} thread={effective_thread_url} -->"
        )
        return EXIT_OK

    except CDPError as exc:
        print(f"[CDP_ERROR]: {exc}", file=sys.stderr)
        return EXIT_ERROR
