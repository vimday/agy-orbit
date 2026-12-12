#!/usr/bin/env bash
set -euo pipefail

PORT="${ORBIT_CDP_PORT:-9222}"
PROFILE_DIR="${ORBIT_PROFILE_DIR:-$HOME/.gemini-task-reviewer}"

if curl --noproxy '*' -fsS "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
  echo "Reviewer Chrome is already listening on 127.0.0.1:${PORT} (direct, proxy bypassed)"
  exit 0
fi

CHROME_BIN="${ORBIT_CHROME_BIN:-}"
if [[ -z "${CHROME_BIN}" ]]; then
  case "$(uname -s)" in
    Darwin)
      for candidate in \
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser" \
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"; do
        if [[ -x "${candidate}" ]]; then
          CHROME_BIN="${candidate}"
          break
        fi
      done
      ;;
    Linux)
      for candidate in google-chrome google-chrome-stable chromium chromium-browser brave-browser microsoft-edge microsoft-edge-stable; do
        if command -v "${candidate}" >/dev/null 2>&1; then
          CHROME_BIN="$(command -v "${candidate}")"
          break
        fi
      done
      ;;
  esac
fi

if [[ -z "${CHROME_BIN}" ]]; then
  echo "Error: Could not find Chrome/Brave/Edge. Set ORBIT_CHROME_BIN." >&2
  exit 1
fi

mkdir -p "${PROFILE_DIR}"
nohup "${CHROME_BIN}" \
  "--remote-debugging-port=${PORT}" \
  "--user-data-dir=${PROFILE_DIR}" \
  --no-first-run \
  --no-default-browser-check \
  "https://gemini.google.com/app" >/dev/null 2>&1 &

for _ in {1..35}; do
  if curl --noproxy '*' -fsS "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
    echo "Started Reviewer Chrome on 127.0.0.1:${PORT} (profile: ${PROFILE_DIR})"
    echo "Sign into https://gemini.google.com/app once and connect @GitHub if using --context github."
    exit 0
  fi
  sleep 0.3
done

echo "Error: Chrome started, but CDP port ${PORT} did not respond." >&2
exit 1
