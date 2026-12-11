#!/usr/bin/env python3
"""Orbit CLI entrypoint delegating to the modular `orbit_lib` package."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from orbit_lib.browser import (  # noqa: E402
    import_github_repo_via_cdp,
    inspect_dom_diagnostics,
    inspect_page_state,
    poll_for_response,
    submit_prompt,
    switch_gemini_mode,
    switch_gemini_model,
    switch_thinking_level,
    upload_attachment_via_cdp,
    wait_for_composer,
)
from orbit_lib.cdp import (  # noqa: E402
    CDPError,
    CDPSession,
    WebSocketConnection,
    cdp_http_json,
    close_tab,
    count_matching_thread_tabs,
    create_new_tab,
    ensure_reviewer_browser,
    extract_thread_id,
    find_bound_tab_ws_url,
    find_chrome_binary,
    open_or_reuse_tab,
    prune_duplicate_zombie_tabs,
)
from orbit_lib.cli import build_arg_parser, ensure_utf8_stdio  # noqa: E402
from orbit_lib.cli import main as _cli_main  # noqa: E402
from orbit_lib.config import (  # noqa: E402
    OrbitConfig,
    default_config_dir,
    default_config_path,
    default_data_dir,
    load_config,
    load_selectors,
    save_config,
)
from orbit_lib.constants import (  # noqa: E402
    DEFAULT_CDP_PORT,
    DEFAULT_CONFIG,
    DEFAULT_SELECTORS,
    DEFAULT_SENSITIVE_GLOBS,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_SECRET_BLOCKED,
    GEMINI_APP_URL,
    SECRET_PATTERNS,
)
from orbit_lib.git_context import (  # noqa: E402
    collect_committed_range_diff,
    collect_git_snapshot,
    normalize_github_url,
    run_git,
)
from orbit_lib.payload import build_payload, extract_verdict  # noqa: E402
from orbit_lib.security import (  # noqa: E402
    load_orbitignore_globs,
    scan_outbound_payload,
    strip_sensitive_file_diffs,
)
from orbit_lib.store import LockedJsonStore, resolve_session_key, safe_slug  # noqa: E402

__all__ = [
    "CDPError",
    "CDPSession",
    "DEFAULT_CDP_PORT",
    "DEFAULT_CONFIG",
    "DEFAULT_SELECTORS",
    "DEFAULT_SENSITIVE_GLOBS",
    "EXIT_ERROR",
    "EXIT_OK",
    "EXIT_SECRET_BLOCKED",
    "GEMINI_APP_URL",
    "LockedJsonStore",
    "OrbitConfig",
    "SECRET_PATTERNS",
    "WebSocketConnection",
    "build_arg_parser",
    "build_payload",
    "cdp_http_json",
    "close_tab",
    "collect_committed_range_diff",
    "collect_git_snapshot",
    "count_matching_thread_tabs",
    "create_new_tab",
    "default_config_dir",
    "default_config_path",
    "default_data_dir",
    "ensure_reviewer_browser",
    "ensure_utf8_stdio",
    "extract_thread_id",
    "extract_verdict",
    "find_bound_tab_ws_url",
    "find_chrome_binary",
    "import_github_repo_via_cdp",
    "inspect_dom_diagnostics",
    "inspect_page_state",
    "load_config",
    "load_orbitignore_globs",
    "load_selectors",
    "main",
    "normalize_github_url",
    "open_or_reuse_tab",
    "poll_for_response",
    "prune_duplicate_zombie_tabs",
    "resolve_session_key",
    "run_git",
    "safe_slug",
    "scan_outbound_payload",
    "save_config",
    "strip_sensitive_file_diffs",
    "submit_prompt",
    "switch_gemini_mode",
    "switch_gemini_model",
    "switch_thinking_level",
    "upload_attachment_via_cdp",
    "wait_for_composer",
]


def main(argv: Optional[List[str]] = None) -> int:
    """Invoke Orbit CLI."""
    return _cli_main(argv)


if __name__ == "__main__":
    sys.exit(main())
