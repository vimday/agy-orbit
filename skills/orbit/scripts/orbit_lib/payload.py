"""Context payload assembly and attachment bundle generation for Orbit."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional, Tuple

from .constants import PROMPT_PRESETS, TASK_SANDBOX_HYGIENE_RULE
from .git_context import GitSnapshot
from .security import scan_outbound_payload

VERDICT_LINE_RE = re.compile(
    r"(?i)^\s*(?:[-*]\s*)?(?:\*\*)?verdict(?:\*\*)?\s*[:：]\s*`?([A-Z][A-Z0-9_-]{2,40})`?",
)


def extract_verdict(reply_text: str) -> str:
    """Extract a machine-readable VERDICT token from the header or tail of a Gemini reply."""
    lines = [ln.strip() for ln in reply_text.splitlines() if ln.strip()]
    if not lines:
        return ""
    sample = lines[:12] + lines[-6:]
    for line in sample:
        m = VERDICT_LINE_RE.match(line)
        if m:
            return m.group(1).upper()
    return ""


def build_payload(
    *,
    round_num: int,
    context_mode: str,
    git_snap: GitSnapshot,
    message: str,
    mention_github: bool,
    log_dir: Path,
    redact: bool,
    preset: str = "none",
    mode: str = "task",
) -> Tuple[str, Optional[Path], List[str], str]:
    """Construct (outgoing_prompt, optional_bundle_path, security_findings, clean_diff)."""
    diff_patch = str(git_snap["diff_patch"] or "")
    effective_mode = context_mode
    if effective_mode == "auto":
        if not diff_patch:
            effective_mode = "none"
        elif len(diff_patch) > 5000:
            effective_mode = "upload"
        else:
            effective_mode = "diff"

    include_diff = effective_mode in ("diff", "upload")
    changed_files = git_snap["changed_files"] if include_diff else []
    texts_to_scan = [message]
    diff_idx: Optional[int] = None
    if include_diff:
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

    clean_message = sanitized[0].strip()
    clean_diff = sanitized[1] if len(sanitized) > 1 else ""

    gh_prefix = "@GitHub " if (effective_mode == "github" and mention_github and git_snap["repo_url"]) else ""
    parts: List[str] = [f"{gh_prefix}{clean_message}"]

    repo_suffix = f" ({git_snap['repo_url']})" if effective_mode == "github" and git_snap["repo_url"] else ""
    meta_lines = [
        f"- **Workspace**: `{git_snap['repo_name']}`{repo_suffix}",
        f"- **Branch**: `{git_snap['branch']}`",
        f"- **Commit**: `{git_snap['commit']}`",
        f"- **Round**: `{round_num}`",
    ]
    diff_range = str(git_snap.get("diff_range") or "")
    if diff_range:
        meta_lines.insert(3, f"- **Diff Range**: `{diff_range}`")
    if effective_mode != "none" and (git_snap["is_git"] or clean_diff):
        parts.append("\n".join(meta_lines))

    clean_preset = preset.strip().lower()
    if clean_preset in PROMPT_PRESETS:
        proto_lines = [
            f'<orbit_protocol preset="{clean_preset}">',
            PROMPT_PRESETS[clean_preset],
        ]
        if git_snap["is_git"]:
            proto_lines.append(f"EXPECTED_COMMIT: {git_snap['commit']}")
            if diff_range:
                proto_lines.append(f"DIFF_RANGE: {diff_range}")
        if mode.strip().lower() == "task":
            proto_lines.append(TASK_SANDBOX_HYGIENE_RULE)
        proto_lines.append("</orbit_protocol>")
        parts.append("\n".join(proto_lines))

    bundle_path: Optional[Path] = None
    if effective_mode == "upload":
        log_dir.mkdir(parents=True, exist_ok=True)
        bundle_name = f"orbit-bundle-r{round_num:02d}.md"
        bundle_path = log_dir / bundle_name
        bundle_content = (
            f"# Orbit Context Bundle (Round {round_num})\n\n"
            + "\n".join(meta_lines)
            + f"\n\n## Git Status\n```\n{git_snap['status_short'] or '(clean)'}\n```\n"
            + f"\n## Diff Stat\n```\n{git_snap['diff_stat'] or '(no stat)'}\n```\n"
            + f"\n## Message\n{clean_message}\n"
            + f"\n## Unified Diff\n```diff\n{clean_diff or '(empty diff)'}\n```\n"
        )
        bundle_path.write_text(bundle_content, encoding="utf-8")
        parts.append(f"*(Full local diff attached as `{bundle_name}`.)*")
    elif effective_mode == "diff" and (git_snap["diff_stat"] or clean_diff):
        trimmed_diff = clean_diff[:12000]
        if len(clean_diff) > 12000:
            trimmed_diff += "\n... [diff truncated; use --context upload for full patch]"
        parts.append(f"### Local Changes\n```\n{git_snap['diff_stat']}\n```\n```diff\n{trimmed_diff}\n```")

    return "\n\n".join(parts) + "\n", bundle_path, findings, clean_diff
