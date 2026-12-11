"""Shared constants, exit codes, secret patterns, and default DOM selectors for Orbit."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Pattern, Tuple

EXIT_OK = 0
EXIT_ERROR = 2
EXIT_SECRET_BLOCKED = 15

DEFAULT_CDP_PORT = 9222
GEMINI_APP_URL = "https://gemini.google.com/app"
THREAD_URL_RE: Pattern[str] = re.compile(r"^https://gemini\.google\.com/app/([a-zA-Z0-9_-]{8,})(?:[/?#].*)?$")

VALID_MODES: Tuple[str, ...] = ("task", "chat")
VALID_CONTEXTS: Tuple[str, ...] = ("auto", "diff", "upload", "github", "none")
VALID_PRESETS: Tuple[str, ...] = ("none", "audit", "recheck", "premortem", "research")
SESSION_HEALTH_ROUND_WARN = 12

DEFAULT_CONFIG: Dict[str, Any] = {
    "mode": "task",
    "model": "Neon",
    "thinking": "auto",
    "context": "auto",
    "preset": "none",
    "timeout": 900.0,
    "port": DEFAULT_CDP_PORT,
    "expect_model": "",
}

STOP_BUTTON_KEYWORDS: Tuple[str, ...] = (
    "stop",
    "停止",
    "中止",
    "回答を停止",
)

INLINE_APPROVAL_PHRASES: Tuple[str, ...] = (
    "this action has been flagged as potentially unsafe",
    "flagged as potentially unsafe",
    "are you sure you want to continue",
    "您确定要继续执行此操作吗",
    "您確定要繼續執行此操作嗎",
    "この操作を続行してもよろしいですか",
)

TASK_SANDBOX_HYGIENE_RULE = (
    "Sandbox hygiene: use read-only shell commands only; never run rm/rm -rf/mv or destructive writes "
    "(which trigger browser confirmation popups). Extract/inspect inside a unique new directory "
    "(e.g. `mkdir -p review_<short_sha>`) and inspect only changed files/diff ranges."
)

PROMPT_PRESETS: Dict[str, str] = {
    "audit": (
        "Protocol [Adversarial Diff Audit]:\n"
        "1. Zero-Trust Snapshot Check: verify you are reading the exact EXPECTED_COMMIT / DIFF_RANGE below. "
        "If the repository snapshot or diff does not contain the target commit, stop immediately and return "
        "`VERDICT: BLOCKED_STALE_SNAPSHOT`; never approve from author summaries alone.\n"
        "2. Falsification-First: before considering APPROVE, construct at least 2 concrete failure scenarios "
        "(edge cases, race conditions, fail-open paths, or invariant violations) and trace exact `file:line` paths "
        "to prove each is blocked or broken.\n"
        "3. Severity Rubric: P0=data/fund loss, security, crash, or broken invariant; P1=correctness/concurrency "
        "bug or regression; P2=non-blocking cleanup/observability. Cite exact `file:line`, failure mechanism, "
        "and minimal fix for every finding.\n"
        "4. Required 3-line header:\n"
        "VERDICT: APPROVE | REQUEST_CHANGES | BLOCKED_STALE_SNAPSHOT | NEEDS_HUMAN_DECISION\n"
        "VERIFIED_COMMIT: <short_sha_actually_read>\n"
        "SEVERITY_COUNTS: P0=<n> P1=<n> P2=<n>"
    ),
    "recheck": (
        "Protocol [Fast Convergence Re-Check]:\n"
        "1. Zero-Trust Snapshot Check: confirm you actually read EXPECTED_COMMIT / DIFF_RANGE; otherwise return "
        "`VERDICT: BLOCKED_STALE_SNAPSHOT`.\n"
        "2. Convergence Rule: verify ONLY whether prior findings are closed and whether the new patch introduces "
        "direct regressions or P0/P1 blockers. Do NOT expand scope with unrelated P2 nitpicks.\n"
        "3. Keep reply concise (<= 300 words) and start with:\n"
        "VERDICT: APPROVE | REQUEST_CHANGES | BLOCKED_STALE_SNAPSHOT | NEEDS_HUMAN_DECISION\n"
        "VERIFIED_COMMIT: <short_sha_actually_read>\n"
        "SEVERITY_COUNTS: P0=<n> P1=<n> P2=<n>"
    ),
    "premortem": (
        "Protocol [Architecture Premortem]:\n"
        "1. Assume this design shipped and failed painfully in production 6 months later. Derive the Top-3 "
        "most plausible failure mechanisms with concrete trigger conditions.\n"
        "2. Compare at least 2 Pareto-distinct alternatives (complexity vs. blast radius vs. reversibility).\n"
        "3. Flag explicit human decision gates where assumptions cannot be verified offline.\n"
        "4. Start with:\n"
        "VERDICT: APPROVE | REQUEST_CHANGES | NEEDS_HUMAN_DECISION\n"
        "VERIFIED_COMMIT: <short_sha_or_plan>\n"
        "SEVERITY_COUNTS: P0=<n> P1=<n> P2=<n>"
    ),
    "research": (
        "Protocol [Adversarial Experiment & Research Audit]:\n"
        "1. Zero-Trust Data/Code Check: verify exact commit/code paths read; return "
        "`VERDICT: BLOCKED_STALE_SNAPSHOT` if target changes are not visible.\n"
        "2. Hunt specifically for causal/look-ahead leakage, train/validation/holdout contamination, "
        "multiple-testing inflation, survivorship/selection bias, and alternative explanations.\n"
        "3. Distinguish blocking methodological flaws (P0/P1) from optional sensitivity checks (P2).\n"
        "4. Start with:\n"
        "VERDICT: APPROVE | REQUEST_CHANGES | BLOCKED_STALE_SNAPSHOT | NEEDS_HUMAN_DECISION\n"
        "VERIFIED_COMMIT: <short_sha_actually_read>\n"
        "SEVERITY_COUNTS: P0=<n> P1=<n> P2=<n>"
    ),
}

THINKING_LEVEL_ALIASES: Dict[str, List[str]] = {
    "off": ["Off", "Instant", "关闭", "即时", "オフ"],
    "low": ["低", "Low", "Fast", "Minimal", "快速"],
    "medium": ["中", "Medium", "Balanced", "深度适中", "均衡"],
    "high": ["高", "High", "超级详尽", "Thinking", "Pro"],
    "deep": ["Deep Think", "Deep", "深度思考", "最高", "高", "超级详尽"],
}

FAILED_UPLOAD_KEYWORDS: Tuple[str, ...] = (
    "上传失败",
    "上傳失敗",
    "failed upload",
    "remove failed",
    "couldn't upload",
    "could not upload",
    "unable to upload",
    "upload failed",
    "upload error",
    "アップロードに失敗",
)

EXACT_APPROVAL_KEYWORDS: Tuple[str, ...] = (
    "Allow",
    "Confirm",
    "Continue",
    "允许",
    "允許",
    "确认",
    "確認",
    "继续",
    "繼續",
    "許可",
)

DEFAULT_SENSITIVE_GLOBS: List[str] = [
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

SECRET_PATTERNS: List[Tuple[str, Pattern[str]]] = [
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
            r"(?i)\b(?:api[_-]?secret|secret[_-]?key|private[_-]?key|access[_-]?token|mnemonic)"
            r"\s*[:=]\s*['\"][A-Za-z0-9+/=_\-]{20,}['\"]"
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
        '[data-test-id="send-button-container"] button',
        "gem-icon-button.send-button button",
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
    "more_upload_items": [
        "更多上传选项",
        "More upload options",
        "その他のアップロード",
    ],
    "import_code_items": [
        "导入代码",
        "Import code",
        "コードをインポート",
    ],
    "import_code_inputs": [
        '.cdk-overlay-pane input[aria-label*="GitHub" i]',
        '[role="dialog"] input[aria-label*="GitHub" i]',
        '.cdk-overlay-pane input[placeholder*="github" i]',
        '[role="dialog"] input[placeholder*="github" i]',
        '.cdk-overlay-pane input[type="text"]',
        '[role="dialog"] input[type="text"]',
    ],
    "import_confirm_keywords": [
        "导入",
        "Import",
        "インポート",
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
        "gem-menu-item[role='menuitemradio']",
        "gem-menu-item[role='menuitem']",
        'button[role="menuitem"]',
        'button[role="menuitemradio"]',
        '[role="menuitem"]',
        '[role="menuitemradio"]',
        '[role="option"]',
        ".mat-mdc-menu-item",
        ".cdk-overlay-pane button",
    ],
    "thinking_selector": [
        'button[data-test-id*="thinking" i]',
        'button[data-test-id*="reasoning" i]',
        'button[aria-label*="thinking" i]',
        'button[aria-label*="reasoning" i]',
        'button[aria-label*="思考"]',
        'button[aria-label*="推理"]',
    ],
    "thinking_submenu_keywords": [
        "思考等级",
        "Thinking level",
        "Thinking effort",
        "Reasoning level",
        "思考レベル",
    ],
    "thinking_menu_items": [
        "gem-menu-item[role='menuitemradio']",
        "gem-menu-item[role='menuitem']",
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
