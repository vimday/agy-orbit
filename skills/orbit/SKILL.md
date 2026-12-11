---
name: orbit
description: Closed-loop dual-engine collaboration bridging Antigravity (agy) 1-to-1 with Gemini Web (Chat or Task mode) over local Chrome CDP. Use when reviewing diffs or experiments, stress-testing plans, running continuous autopilot milestones until a human decision is needed, or when the user invokes /orbit.
---

# Orbit

Pair local Antigravity (`agy` CLI, App, or IDE) **1-to-1** with a persistent `gemini.google.com` **Task** or **Chat** thread over native Chrome DevTools Protocol (`127.0.0.1:9222`, proxy-bypassed). Orbit handles thread binding, focus-emulated background submission, quiet attachment uploads, lossless KaTeX Markdown extraction, and secret scanning; you drive the reasoning loop directly.

Resolve `ORBIT_PY` to `scripts/orbit.py` inside this skill directory (plugin default: `~/.gemini/config/plugins/orbit/skills/orbit/scripts/orbit.py`), and always run commands with `--cwd "$PWD"` from the target repository root.

## Quick Commands

```bash
# 1. Verify Reviewer Chrome CDP connection, Google sign-in, active model, and duplicate-tab health
python3 "$ORBIT_PY" --cwd "$PWD" --doctor

# 2. Inspect or persist layered config (CLI > Env > .orbit.json > ~/.config/agy-orbit/config.json)
python3 "$ORBIT_PY" --cwd "$PWD" config show
python3 "$ORBIT_PY" --cwd "$PWD" config set --mode task --model Neon --thinking auto --scope workspace

# 3. Preview outbound payload, protocol block, and pre-flight secret scan without touching Chrome
python3 "$ORBIT_PY" --cwd "$PWD" --dry-run --base auto --preset audit -m "Audit state transitions."

# 4. Run adversarial diff audit (delta since last reviewed commit via --base auto)
python3 "$ORBIT_PY" --cwd "$PWD" --context auto --base auto --preset audit <<'EOF'
Audit the attached changes for fail-open paths, race conditions, and invariant breaks.
EOF

# 5. Fast convergence re-check after fixes (or text-only rebuttal via --context none)
python3 "$ORBIT_PY" --cwd "$PWD" --context auto --base auto --preset recheck -m "Closed P1-1; verify delta."
```

## Closed-Loop Workflow & High-Signal Prompting

Run `orbit.py` asynchronously via `run_command` (with `--cwd "$PWD"`) so multi-minute Task or Deep Think runs do not time out:

1. **Strict 1-to-1 binding (omit `--session` inside Antigravity)**: Orbit binds via `ANTIGRAVITY_CONVERSATION_ID` (`conv:<uuid>`) so every conversation (even after `/compact`) stays paired with one Gemini thread. Never pass custom `--session` names unless intentionally spawning a side-thread.
2. **Create-once settings & human takeover**: `--mode`, `--model`, and `--thinking` take effect on thread creation. On follow-up rounds, Orbit **preserves live browser state**—manual `Neon -> Carbon` switches stay active unless `--apply-settings` is passed.
3. **Falsification-first prompting (avoid sycophancy)**: Prefer `--preset audit|recheck|premortem|research` (see `references/prompt-recipes.md`). Never ask *"all tests pass, please APPROVE"*; anchor `EXPECTED_COMMIT`, require concrete failure counterexamples before `APPROVE`, and require `VERDICT: BLOCKED_STALE_SNAPSHOT` if target commits are not visible.
4. **Task sandbox hygiene**: In `--mode task`, instruct Gemini to use read-only commands in a unique directory (`mkdir -p review_<sha>`) and never run `rm`/`rm -rf`/`mv` (which trigger browser safety confirmation popups).
5. **Verify, converge & roll over**: Verify every critique locally before editing; fix valid bugs and re-test; rebut inaccuracies via `--context none`. Halt immediately for human sign-off on architectural forks or risk boundaries. On long threads (`round >= 12`, `[SESSION_HEALTH]`), roll over with a distilled handoff + `--reset-session` (prior logs archive automatically).

## Exit Codes & Context Modes

- **`0`**: Reply received and printed to stdout (archived under `~/.local/share/agy-orbit/logs/`, with parsed `verdict=` in trailing metadata when present).
- **`2`**: CDP / sign-in / active-generation guard / web error banner or browser approval pause (check stderr; if Gemini is still generating or after browser approval, re-run with `--collect-only`; `--prompt` and `--prompt-file` alias `-m` and `--message-file`).
- **`15`**: Outbound secret or `.orbitignore` match blocked transmission. Remove secrets or pass `--redact` to strip matched file diffs completely and mask inline tokens.

Context modes (`--context`, case-insensitive, never runs `git push`): `auto` *(omits empty diff, embeds `<=5KB` inline, uploads `>5KB` silently via CDP)*, `upload`, `diff`, `github` *(imports pushed repo/branch via **Import Code**; auto-falls back to secret-scanned committed delta when available)*, `none` *(text-only follow-up)*. Add `--base <ref|a..b|auto>` to scope diffs across multi-commit ranges.

## Configuration & Gotchas

- **4-layer precedence**: `CLI flags > Env (ORBIT_MODE, ORBIT_MODEL, ORBIT_THINKING, ORBIT_CONTEXT, ORBIT_PRESET, ORBIT_TIMEOUT, ORBIT_EXPECT_MODEL) > <repo>/.orbit.json > ~/.config/agy-orbit/config.json > defaults (mode=task, model=Neon, thinking=auto, preset=none)`.
- **Mode vs. Thinking controls**: Task mode supports `Hydrogen` / `Neon` / `Carbon` (`thinking=auto` keeps Task defaults). Chat mode exposes nested `Thinking level` tiers (`low`, `medium`, `high`). Missing controls warn on stderr without aborting.
- **Isolated Chrome (`Chrome 136+`)**: `--remote-debugging-port=9222` requires `--user-data-dir` (`~/.gemini-task-reviewer`). Do not open DevTools on the active Gemini tab while Orbit is attached, and avoid keeping duplicate tabs open for the same thread URL. Run `--inspect-dom` to troubleshoot selectors (`references/selector-troubleshooting.md`).
