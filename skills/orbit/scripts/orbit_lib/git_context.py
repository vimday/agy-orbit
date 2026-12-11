"""Git workspace inspection, untracked diff synthesis, and fingerprint calculation."""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple, TypedDict


class GitSnapshot(TypedDict):
    """Structured snapshot of local repository status, diff, and fingerprint."""

    is_git: bool
    root: Path
    repo_name: str
    repo_url: str
    branch: str
    commit: str
    diff_range: str
    status_short: str
    diff_stat: str
    diff_patch: str
    changed_files: List[str]
    diff_hash: str
    fingerprint: str


def normalize_github_url(raw_url: str) -> str:
    """Normalize SSH or .git remote URLs into clean HTTPS GitHub URLs."""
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
    """Run a read-only git subcommand and return stripped stdout, or empty string on error."""
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd) if cwd else None,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return res.stdout.strip()
    except Exception:
        return ""


def collect_committed_range_diff(
    root_path: Path,
    base_ref: str,
    head_ref: str = "HEAD",
) -> Tuple[str, str, List[str], str]:
    """Collect tracked committed diff between base_ref and head_ref (never includes untracked files)."""
    clean_base = base_ref.strip()
    if not clean_base:
        return "", "", [], ""
    if ".." in clean_base:
        diff_range = clean_base
        diff_arg = clean_base
    else:
        resolved_base = run_git(["rev-parse", "--short", f"{clean_base}^{{commit}}"], cwd=root_path)
        resolved_head = run_git(["rev-parse", "--short", f"{head_ref}^{{commit}}"], cwd=root_path)
        if not resolved_base or not resolved_head or resolved_base == resolved_head:
            return "", "", [], ""
        diff_range = f"{resolved_base}..{resolved_head}"
        diff_arg = diff_range

    diff_stat = run_git(["diff", "--stat", diff_arg], cwd=root_path)
    diff_patch = run_git(["diff", diff_arg], cwd=root_path)
    raw_names = run_git(["diff", "--name-only", diff_arg], cwd=root_path)
    changed_files = [ln.strip() for ln in raw_names.splitlines() if ln.strip()]
    return diff_range, diff_stat, changed_files, diff_patch


def collect_git_snapshot(
    cwd: Optional[Path] = None,
    diff_base: Optional[str] = None,
) -> GitSnapshot:
    """Collect tracked and untracked changes + deterministic SHA-256 fingerprint."""
    base_dir = (cwd or Path.cwd()).resolve()
    top = run_git(["rev-parse", "--show-toplevel"], cwd=base_dir)
    if not top:
        return GitSnapshot(
            is_git=False,
            root=base_dir,
            repo_name=base_dir.name or "workspace",
            repo_url="",
            branch="HEAD",
            commit="UNCOMMITTED",
            diff_range="",
            status_short="",
            diff_stat="",
            diff_patch="",
            changed_files=[],
            diff_hash="non-git",
            fingerprint="non-git",
        )

    root_path = Path(top).resolve()
    remote = normalize_github_url(run_git(["remote", "get-url", "origin"], cwd=root_path))
    branch = run_git(["branch", "--show-current"], cwd=root_path) or "HEAD"
    commit = run_git(["rev-parse", "--short", "HEAD"], cwd=root_path) or "UNCOMMITTED"
    repo_name = root_path.name if top else (remote.rstrip("/").split("/")[-1] if remote else "workspace")

    status_short = run_git(["status", "--short"], cwd=root_path)
    diff_range = ""
    diff_stat = ""
    diff_patch = ""
    tracked_names = ""
    clean_base = (diff_base or "").strip()

    if clean_base:
        if ".." in clean_base:
            diff_range = clean_base
            diff_stat = run_git(["diff", "--stat", clean_base], cwd=root_path)
            diff_patch = run_git(["diff", clean_base], cwd=root_path)
            tracked_names = run_git(["diff", "--name-only", clean_base], cwd=root_path)
        else:
            resolved_base = run_git(["rev-parse", "--short", f"{clean_base}^{{commit}}"], cwd=root_path)
            if resolved_base:
                diff_range = f"{resolved_base}..{commit}"
                diff_stat = run_git(["diff", resolved_base, "--stat"], cwd=root_path)
                diff_patch = run_git(["diff", resolved_base], cwd=root_path)
                tracked_names = run_git(["diff", "--name-only", resolved_base], cwd=root_path)

    if not diff_range:
        diff_stat = run_git(["diff", "HEAD", "--stat"], cwd=root_path) or run_git(
            ["diff", "--stat"], cwd=root_path
        )
        diff_patch = run_git(["diff", "HEAD"], cwd=root_path) or run_git(["diff"], cwd=root_path)
        tracked_names = run_git(["diff", "--name-only", "HEAD"], cwd=root_path)
        if not diff_patch and commit != "UNCOMMITTED":
            diff_stat = run_git(["show", "--stat", "--format=", "HEAD"], cwd=root_path)
            diff_patch = run_git(["show", "--format=", "HEAD"], cwd=root_path)
            tracked_names = run_git(["show", "--name-only", "--format=", "HEAD"], cwd=root_path)
            if diff_patch:
                diff_range = commit

    changed_files: List[str] = []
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
        (status_short + "\n" + diff_patch + "\n" + untracked_hasher.hexdigest()).encode(
            "utf-8", errors="replace"
        )
    ).hexdigest()[:16]
    fingerprint = f"{commit}:{diff_hash}"
    return GitSnapshot(
        is_git=True,
        root=root_path,
        repo_name=repo_name,
        repo_url=remote,
        branch=branch,
        commit=commit,
        diff_range=diff_range,
        status_short=status_short,
        diff_stat=diff_stat,
        diff_patch=diff_patch,
        changed_files=changed_files,
        diff_hash=diff_hash,
        fingerprint=fingerprint,
    )
