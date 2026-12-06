#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SKILL_SRC="${REPO_DIR}/skills/orbit"
CONFIG_ROOT="${GEMINI_CONFIG_DIR:-$HOME/.gemini/config}"
SKILL_DST="${CONFIG_ROOT}/skills/orbit"
PLUGIN_DST="${CONFIG_ROOT}/plugins/orbit"

MODE="skill"
ATTACH_REPO=""
UNINSTALL=0

usage() {
  cat <<'EOF'
Usage: ./scripts/install.sh [options]

Options:
  --plugin               Activate lifecycle hooks template and install full Antigravity plugin
                         (plugin.json + Stop autopilot gate + /orbit skill).
  --skill-only           Install only the /orbit skill into ~/.gemini/config/skills/orbit (default).
  --attach-repo <path>   Optional zero-push GEMINI.md gate in <path>, hidden via
                         `git rev-parse --git-path info/exclude` (worktree-safe;
                         invisible to Claude Code & ChatGPT/Codex).
  --uninstall            Remove installed Orbit skill and plugin from ~/.gemini/config.
  -h, --help             Show this help message.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --plugin)
      MODE="plugin"
      shift
      ;;
    --skill-only)
      MODE="skill"
      shift
      ;;
    --attach-repo)
      ATTACH_REPO="${2:-}"
      if [[ -z "${ATTACH_REPO}" ]]; then
        echo "Error: --attach-repo requires a repository path." >&2
        exit 1
      fi
      shift 2
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage
      exit 1
      ;;
  esac
done

chmod +x \
  "${REPO_DIR}/scripts/orbit_hook.py" \
  "${SKILL_SRC}/scripts/orbit.py" \
  "${SKILL_SRC}/scripts/launch_reviewer_chrome.sh"

if [[ "${UNINSTALL}" -eq 1 ]]; then
  rm -rf "${SKILL_DST}" "${PLUGIN_DST}"
  rm -f "$HOME/.gemini/skills/orbit"
  echo "[OK] Removed Orbit from ${CONFIG_ROOT}"
  exit 0
fi

if [[ "${MODE}" == "plugin" ]]; then
  if command -v agy >/dev/null 2>&1 && [[ -z "${GEMINI_CONFIG_DIR:-}" ]]; then
    agy plugin install "${REPO_DIR}"
    echo "[OK] Installed Orbit plugin via 'agy plugin install'"
  else
    mkdir -p "$(dirname "${PLUGIN_DST}")"
    rm -rf "${PLUGIN_DST}"
    cp -R "${REPO_DIR}" "${PLUGIN_DST}"
    echo "[OK] Installed Orbit plugin bundle to: ${PLUGIN_DST}"
  fi
else
  mkdir -p "$(dirname "${SKILL_DST}")"
  rm -rf "${SKILL_DST}"
  cp -R "${SKILL_SRC}" "${SKILL_DST}"
  if [[ -z "${GEMINI_CONFIG_DIR:-}" && -d "$HOME/.gemini/skills" ]]; then
    if [[ -L "$HOME/.gemini/skills/orbit" && ! -e "$HOME/.gemini/skills/orbit" ]]; then
      rm -f "$HOME/.gemini/skills/orbit"
    fi
    if [[ ! -e "$HOME/.gemini/skills/orbit" ]]; then
      ln -s "${SKILL_DST}" "$HOME/.gemini/skills/orbit"
    fi
  fi
  echo "[OK] Installed /orbit skill to: ${SKILL_DST}"
fi

if [[ -n "${ATTACH_REPO}" ]]; then
  REPO_ABS="$(cd "${ATTACH_REPO}" && pwd)"
  if EXCLUDE_REL="$(git -C "${REPO_ABS}" rev-parse --git-path info/exclude 2>/dev/null)"; then
    if [[ "${EXCLUDE_REL}" = /* || "${EXCLUDE_REL}" =~ ^[A-Za-z]:[/\\] ]]; then
      EXCLUDE_FILE="${EXCLUDE_REL}"
    else
      EXCLUDE_FILE="${REPO_ABS}/${EXCLUDE_REL}"
    fi
    mkdir -p "$(dirname "${EXCLUDE_FILE}")"
    touch "${EXCLUDE_FILE}"
    if [[ -s "${EXCLUDE_FILE}" ]] && [[ "$(tail -c 1 "${EXCLUDE_FILE}" | wc -l)" -eq 0 ]]; then
      echo "" >> "${EXCLUDE_FILE}"
    fi
    if ! command grep -qxF '/GEMINI.md' "${EXCLUDE_FILE}"; then
      echo '/GEMINI.md' >> "${EXCLUDE_FILE}"
    fi
    echo "[OK] Registered /GEMINI.md in ${EXCLUDE_FILE} (worktree-safe)"
  else
    echo "Warning: ${REPO_ABS} is not a git repository; skipping info/exclude." >&2
  fi

  GEMINI_MD="${REPO_ABS}/GEMINI.md"
  MARKER="# Antigravity Exclusive: Orbit Co-Pilot Gate"
  if [[ -f "${GEMINI_MD}" ]] && command grep -qF "${MARKER}" "${GEMINI_MD}"; then
    echo "[OK] ${GEMINI_MD} already contains the Orbit gate block."
  else
    cat >> "${GEMINI_MD}" <<'EOF'

# Antigravity Exclusive: Orbit Co-Pilot Gate

When completing a coding or research milestone after local checks pass, invoke the `/orbit` skill (`orbit.py --context auto`, without committing or pushing unless explicitly requested by the user):

- `[VERDICT]: PASS_DONE` (exit `0`): Deliver final result to the user.
- `[VERDICT]: PASS_CONTINUE` (exit `20`): Advance automatically to the next milestone in `Next-Step Plan`.
- `[VERDICT]: NEEDS_REVISION` (exit `10`): Verify findings locally, fix valid defects, satisfy `Verification Criteria`, and re-run `/orbit`.
- `[VERDICT]: NEEDS_HUMAN_DECISION` (exit `14`): Halt immediately and present the Decision Brief options to the user.
EOF
    echo "[OK] Wrote zero-push Antigravity-only gate to ${GEMINI_MD}"
  fi
fi

INSTALLED_ORBIT="${SKILL_DST}/scripts/orbit.py"
if [[ "${MODE}" == "plugin" && -f "${PLUGIN_DST}/skills/orbit/scripts/orbit.py" ]]; then
  INSTALLED_ORBIT="${PLUGIN_DST}/skills/orbit/scripts/orbit.py"
fi

echo ""
echo "Verify Reviewer Chrome connection (proxy bypassed):"
echo "  python3 \"${INSTALLED_ORBIT}\" --doctor"
