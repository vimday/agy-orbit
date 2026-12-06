---
name: orbit
description: Closed-loop dual-engine collaboration bridging Antigravity (agy) 1-to-1 with Gemini Web (Chat or Task mode) over local Chrome CDP. Use when reviewing diffs or experiments, stress-testing plans, running continuous autopilot milestones until a human decision is needed, or when the user invokes /orbit.
---

# Orbit

Pair local Antigravity (`agy` CLI, Antigravity App, or IDE) 1-to-1 with a persistent `gemini.google.com` **Chat** or **Task** thread over native Chrome DevTools Protocol (`127.0.0.1:9222`, proxy-bypassed). Local `agy` builds and verifies; Gemini Web steers, audits, and enforces stop conditions until work converges (`PASS_DONE`) or hits a genuine human decision point (`NEEDS_HUMAN_DECISION`).

Resolve all helper paths below relative to this skill directory (`skills/orbit/`).

## When to Use

- Auditing uncommitted or committed local diffs (`--context diff` or `--context upload`) without touching `git push` or consuming Antigravity / API quotas.
- Auditing pushed GitHub branches in Gemini Task's cloud sandbox (`--mode task --context github`).
- Driving multi-step engineering or research loops (`--preset autopilot` or `--preset research-audit`) that advance automatically on `PASS_CONTINUE` and halt immediately on `NEEDS_HUMAN_DECISION`.
- Stress-testing architectural proposals before writing code (`--preset plan-grill`).
- Handling `/orbit` commands (`doctor`, `auto on`, `auto off`, `auto status`, `--inspect-dom`, or `--decision`).

## Quick Commands

Run these commands from your **target project repository root** (never `cd` into the skill directory without passing `--cwd "$PWD"`). Resolve `ORBIT_PY` to `scripts/orbit.py` inside this skill folder:

```bash
# 1. Verify Reviewer Chrome CDP connection (bypasses HTTP_PROXY) and report active model
python3 "$ORBIT_PY" --cwd "$PWD" --doctor --expect-model "Neon"

# 2. Toggle Stop-hook autopilot for the current Antigravity conversationId (defaults: --mode task --model Neon --preset autopilot)
python3 "$ORBIT_PY" --cwd "$PWD" auto on
python3 "$ORBIT_PY" --cwd "$PWD" auto off

# 3. Preview exact outbound payload and run pre-flight secret scan without touching Chrome
python3 "$ORBIT_PY" --cwd "$PWD" --dry-run --preset code-review --summary "Refactored order state machine"

# 4. Run a local diff/attachment review (defaults to Task mode + Neon model, zero git push; pass --mode chat or --model auto to override)
python3 "$ORBIT_PY" --cwd "$PWD" --context auto --preset code-review --summary <<'EOF'
Implemented lock-free state transitions and boundary unit tests.
EOF

# 5. Resume a paused NEEDS_HUMAN_DECISION thread with the user's ruling
python3 "$ORBIT_PY" --cwd "$PWD" --decision "Use Option B and keep the locked holdout split untouched" --summary "Resuming with human ruling"
```

## Four-State Autonomy Loop

Execute `orbit.py` via `run_command` from the target repository (or with `--cwd "$PWD"`) so multi-minute thinking or Task runs execute asynchronously without hitting synchronous tool timeouts. Act strictly on its exit code:

- **Exit `0` (`[VERDICT]: PASS_DONE`)**: All objectives and verification checks succeeded. Present the final summary to the user.
- **Exit `20` (`[VERDICT]: PASS_CONTINUE`)**: Current milestone passed and the next step in `3. 下一步规划 / Next-Step Plan` is unambiguous and low-risk. Execute that next milestone locally, verify all checks, and invoke `orbit.py` again.
- **Exit `10` (`[VERDICT]: NEEDS_REVISION`)**: Concrete defects remain. Cross-check each item in `1. 审阅建议 / Review Findings` against local code and tests first (do not blindly apply invalid suggestions; if refuting an item without editing files, pass `--rebuttal` with concrete file/line/test counter-evidence), execute valid fixes in `3. 下一步规划`, satisfy every check in `2. 复核标准 / Verification Criteria`, and invoke `orbit.py` for the next round.
- **Exit `14` (`[VERDICT]: NEEDS_HUMAN_DECISION`)**: Hit an architectural fork, risk boundary (production deploy, live trading config, holdout datasets, destructive migration), or external blocker. **Stop immediately**, present the generated Decision Brief (`4. 决策选项与建议`) to the user, and wait for their ruling before resuming with `--decision`.
- **Exit `11` (`MAX_ROUNDS`)**: Safety round cap reached. Stop automatic edits and summarize remaining trade-offs for the user.
- **Exit `12` (`NEEDS_USER_ACTION`)**: Gemini Web paused on a browser confirmation card. Share the printed thread URL with the user and run `--collect-only` once confirmed.
- **Exit `13` (`VERDICT_UNKNOWN`)**: Gemini Web returned an error banner or malformed output even after 1 automatic format-repair retry. Do not treat as a pass; inspect the error or run `--doctor`.
- **Exit `15` (`SECRET_BLOCKED`)**: Outbound secret/sensitive-file scanner blocked transmission. Remove sensitive files/keys or pass `--redact` (strips sensitive file diffs completely and masks inline secrets).
- **Exit `16` (`ANTI_SPIN`)**: Workspace `(commit, diff_hash)` is identical to the previous round. Make real code/test updates before re-submitting, pass `--rebuttal` for pure counter-evidence without file edits, or pass `--force` if intentional.

## Context Delivery Modes (Respecting Repository Push Rules)

Never run `git commit` or `git push` unless the user or repository policy explicitly authorizes it:

- `--context auto` (default): Embeds unified diff inline when `<= 5KB` and automatically switches to `--context upload` when `> 5KB`. Zero `git push` required.
- `--context upload`: Packages status, diff stat, unified diff (including untracked files), and summary into `orbit-bundle-rNN.md` and attaches it silently via CDP (`DOM.setFileInputFiles` + `Page.setInterceptFileChooserDialog`). Ideal for large patches in both Chat and Task modes.
- `--context diff`: Forces inline diff snippet in the composer prompt.
- `--context github`: Use only when `--mode task` is selected and the branch has already been pushed with user authorization.

## Safety Guards & Model Checks

- **Pre-flight secret scan**: Blocks private keys, API tokens, `.env*`, `*.pem`, `*.key`, `*.secret`, `keys/*`, `*credentials*.json`, `*secrets.{json,yaml,yml,toml}`, and custom `.orbitignore` globs (`exit 15`). Copy `.orbitignore.example` to `.orbitignore` for project-specific paths (such as `INTERNAL_NOTES.md` or holdout dirs).
- **Model selection & drift warning**: By default Orbit targets **Task** mode (`--mode task`) and automatically selects **Neon** (`--model Neon`) from the Gemini Web model menu; pass `--model auto` to keep the browser's current model, or `--expect-model` to warn on stderr if a tab does not match.

## Gotchas

- **System proxies (`HTTP_PROXY` / Clash / Surge)**: `scripts/orbit.py` and `scripts/launch_reviewer_chrome.*` bypass proxies on `127.0.0.1` automatically. Never replace `cdp_http_json` with raw `urllib.request.urlopen`.
- **Isolated Chrome profile (`Chrome 136+`)**: `--remote-debugging-port=9222` only works with a non-default `--user-data-dir` (`~/.gemini-task-reviewer`). Do not open DevTools manually on the active Gemini tab while `orbit.py` is attached.
- **UI changes on `gemini.google.com`**: Run `python3 scripts/orbit.py --inspect-dom` to print a redacted selector match report and override selectors in `~/.config/agy-orbit/selectors.json` (see `references/selector-troubleshooting.md`).
