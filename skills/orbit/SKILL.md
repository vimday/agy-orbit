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
python3 "$ORBIT_PY" --cwd "$PWD" --mode task --model Neon --thinking auto -m <<'EOF'
Please audit the attached changes for logic bugs, race conditions, and missing test coverage.
EOF

# 5. Send follow-up rebuttal or planning prompt without re-attaching diffs
python3 "$ORBIT_PY" --cwd "$PWD" --context none -m "Checked line 84 locally; test X proves invariant Y."
```

## Closed-Loop Workflow (LLM-Driven)

Run `orbit.py` asynchronously via `run_command` (with `--cwd "$PWD"`) so multi-minute Task or Deep Think runs do not time out:

1. **Frame your ask clearly** when piping `-m`: specify the review angle (`code-review`, `plan-grill`, `research-audit`), what local checks already ran, and what decision boundaries require human sign-off.
2. **Verify every critique locally** before editing code. Fix genuine bugs and re-test; push back with file/line/test counter-evidence (`--context none`) if Gemini Web misreads an invariant.
3. **Iterate across milestones** on the same 1-to-1 bound thread until changes converge cleanly, or **halt immediately and ask the user** when hitting an architectural fork, a high-risk boundary (production deploy, live params, destructive migration, holdout data), or diminishing returns (~6–8 rounds).

## Exit Codes & Context Modes

- **`0`**: Reply received and printed to stdout (archived under `~/.local/share/agy-orbit/logs/`).
- **`2`**: CDP / sign-in / web error banner or browser approval pause (check stderr; run `--doctor` or confirm in Reviewer Chrome then `--collect-only`).
- **`15`**: Outbound secret or `.orbitignore` match blocked transmission. Remove secrets or pass `--redact` to strip matched file diffs completely and mask inline tokens.

Context modes (`--context`, never runs `git push`): `auto` *(omits empty diff, embeds `<=5KB` inline, uploads `>5KB` silently via CDP)*, `upload`, `diff`, `github` *(imports the pushed GitHub repo/branch snapshot via Gemini's **Import Code** dialog — works with private repos once GitHub is connected in Gemini)*, `none` *(text-only follow-up)*.

## Configuration & Gotchas

- **4-layer precedence**: `CLI flags > Environment variables (ORBIT_MODE, ORBIT_MODEL, ORBIT_THINKING, ORBIT_CONTEXT, ORBIT_TIMEOUT, ORBIT_EXPECT_MODEL) > <repo>/.orbit.json > ~/.config/agy-orbit/config.json > defaults (mode=task, model=Neon, thinking=auto)`.
- **Mode vs. Thinking controls**: Task mode supports `Hydrogen` / `Neon` / `Carbon` models (`thinking=auto` leaves Task defaults intact). Chat mode exposes nested `Thinking level` tiers (`low`, `medium`, `high`) inside the model menu. Missing controls emit non-blocking warnings on stderr without aborting.
- **Isolated Chrome (`Chrome 136+`)**: `--remote-debugging-port=9222` requires a separate `--user-data-dir` (`~/.gemini-task-reviewer`). Do not open DevTools on the active Gemini tab while Orbit is attached. Run `--inspect-dom` to troubleshoot changed UI selectors (`references/selector-troubleshooting.md`).
