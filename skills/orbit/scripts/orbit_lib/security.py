"""Pre-flight sensitive path scanning, diff stripping, and secret redaction."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import List, Optional, Tuple

from .constants import DEFAULT_SENSITIVE_GLOBS, SECRET_PATTERNS


def load_orbitignore_globs(repo_root: Path) -> List[str]:
    """Load default sensitive globs extended by `<repo_root>/.orbitignore`."""
    globs = list(DEFAULT_SENSITIVE_GLOBS)
    ignore_file = repo_root / ".orbitignore"
    if ignore_file.exists():
        for raw in ignore_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if line and not line.startswith("#"):
                globs.append(line)
    return globs


def _parse_git_diff_header_paths(header_line: str) -> Tuple[str, str]:
    rest = header_line[len("diff --git ") :].strip()
    match = re.match(r'^"?a/(.+?)"?\s+"?b/(.+?)"?$', rest)
    if match:
        return match.group(1), match.group(2)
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
    """Scan outbound text and file paths; strip sensitive files and redact inline secrets when redact=True."""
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
    if (
        redact
        and matched_sensitive_files
        and diff_text_index is not None
        and 0 <= diff_text_index < len(working_texts)
    ):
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
