---
name: orbit
description: Closed-loop dual-engine collaboration bridging Antigravity (agy) 1-to-1 with Gemini Web (Chat or Task mode) over local Chrome CDP. Use when reviewing diffs or experiments, stress-testing plans, running continuous autopilot milestones until a human decision is needed, or when the user invokes /orbit.
---

# Orbit

Pair local Antigravity (`agy` CLI, App, or IDE) **1-to-1** with a persistent `gemini.google.com` **Task** or **Chat** thread over native Chrome DevTools Protocol (`127.0.0.1:9222`, proxy-bypassed). Orbit handles thread binding, quiet attachment uploads, secret scanning, and clean Markdown extraction; you drive the reasoning loop directly.

Resolve `ORBIT_PY` to `scripts/orbit.py` inside this skill directory (`skills/orbit/`), and always run commands with `--cwd "$PWD"` from the target repository root.

## Quick Commands

```bash
# 1. Verify Reviewer Chrome CDP connection, Google sign-in, and active model
python3 "$ORBIT_PY" --cwd "$PWD" --doctor

# 2. Inspect or persist layered config (CLI > Env > .orbit.json > ~/.config/agy-orbit/config.json)
python3 "$ORBIT_PY" --cwd "$PWD" config show
python3 "$ORBIT_PY" --cwd "$PWD" config set --mode task --model Neon --thinking high --scope workspace

# 3. Preview outbound payload and run pre-flight secret scan without touching Chrome
python3 "$ORBIT_PY" --cwd "$PWD" --dry-run -m "Review state transitions and edge cases."

# 4. Send local diff/bundle to the bound Gemini Web thread (override mode/model/thinking anytime)
python3 "$ORBIT_PY" --cwd "$PWD" --mode task --model Neon --thinking auto <<'EOF'
Please audit the attached changes for logic bugs, race conditions, and missing test coverage.
EOF

# 5. Send follow-up rebuttal or planning prompt without re-attaching diffs
python3 "$ORBIT_PY" --cwd "$PWD" --context none -m "Checked line 84 locally; test X proves invariant Y."
```

## Closed-Loop Workflow (LLM-Driven)

Run `orbit.py` asynchronously via `run_command` (with `--cwd "$PWD"`) so multi-minute Task or Deep Think runs do not time out:

1. **Strict 1-to-1 binding (omit `--session` inside Antigravity)**: Orbit automatically binds via `ANTIGRAVITY_CONVERSATION_ID` (`conv:<uuid>`) so every Antigravity conversation (even after `/compact`) stays paired with one Gemini Web thread. Never pass custom `--session` names unless intentionally spawning a separate side-thread outside the primary conversation.
2. **Create-once settings & human takeover**: `--mode`, `--model`, and `--thinking` take effect when creating a new thread. On follow-up rounds of an existing thread, Orbit **preserves whatever model/thinking level the browser currently has**—if the human manually switches `Neon -> Carbon` in Chrome, Orbit continues on `Carbon` without resetting it (pass `--apply-settings` only if explicitly asked to force an override).
3. **Verify & iterate**: Verify every Gemini critique locally before editing; fix valid bugs and re-test; rebut inaccuracies via `--context none`. Halt immediately for human sign-off on architectural forks, risk boundaries, or diminishing returns (~6–8 rounds).

## Exit Codes & Context Modes

- **`0`**: Reply received and printed to stdout (archived under `~/.local/share/agy-orbit/logs/`).
- **`2`**: CDP / sign-in / web error banner or browser approval pause (check stderr; if Gemini is still generating or after browser approval, re-run with `--collect-only`; `--prompt` and `--prompt-file` work as aliases for `-m` and `--message-file`).
- **`15`**: Outbound secret or `.orbitignore` match blocked transmission. Remove secrets or pass `--redact` to strip matched file diffs completely and mask inline tokens.

Context modes (`--context`, never runs `git push`): `auto` *(omits empty diff, embeds `<=5KB` inline, uploads `>5KB` silently via CDP)*, `upload`, `diff`, `github` *(imports the pushed GitHub repo/branch snapshot via Gemini's **Import Code** dialog — works with private repos once GitHub is connected in Gemini)*, `none` *(text-only follow-up)*.

## Configuration & Gotchas

- **4-layer precedence**: `CLI flags > Environment variables (ORBIT_MODE, ORBIT_MODEL, ORBIT_THINKING, ORBIT_CONTEXT, ORBIT_TIMEOUT, ORBIT_EXPECT_MODEL) > <repo>/.orbit.json > ~/.config/agy-orbit/config.json > defaults (mode=task, model=Neon, thinking=auto)`.
- **Mode vs. Thinking controls**: Task mode supports `Hydrogen` / `Neon` / `Carbon` models (`thinking=auto` leaves Task defaults intact). Chat mode exposes nested `Thinking level` tiers (`low`, `medium`, `high`) inside the model menu. Missing controls emit non-blocking warnings on stderr without aborting.
- **Isolated Chrome (`Chrome 136+`)**: `--remote-debugging-port=9222` requires a separate `--user-data-dir` (`~/.gemini-task-reviewer`). Do not open DevTools on the active Gemini tab while Orbit is attached. Run `--inspect-dom` to troubleshoot changed UI selectors (`references/selector-troubleshooting.md`).
