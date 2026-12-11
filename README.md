# Orbit (`agy-orbit`)

**Local Antigravity builds. Gemini Web steers. Orbit until human decision.**

[**简体中文文档**](./docs/README.zh-CN.md) | **English**

**Orbit** is a zero-dependency **Antigravity Plugin & Agent Skill** (`/orbit`) that pairs each local coding session **1-to-1** with a persistent **Gemini Web (`gemini.google.com` Task or Chat)** thread over native Chrome DevTools Protocol (`127.0.0.1:9222`).

Instead of burning your Antigravity weekly quota or AI Studio API credits on deep architectural reviews and research audits, Orbit lets your local agent use your signed-in Gemini Web subscription as a second brain—uploading local diffs quietly without `git push`, scrubbing secrets pre-flight, and returning clean Markdown until work converges or needs a human decision.

## Prerequisites & One-Time Sign-In

| Requirement | Details |
| :--- | :--- |
| **Antigravity** | `agy` CLI, Antigravity App, or Antigravity IDE |
| **Python 3.9+** | 100% standard library only—no `pip install`, Node.js, or Playwright required |
| **Chromium Browser** | Google Chrome (136+), Brave, or Edge; Orbit launches an isolated profile at `~/.gemini-task-reviewer` (`127.0.0.1:9222`) so your daily browser stays untouched |
| **Google Account Sign-In** | Sign into `https://gemini.google.com/app` **once** inside the Reviewer Chrome window (session cookies persist in `~/.gemini-task-reviewer`). Google AI Pro/Ultra unlocks **Task** mode & **Neon**; standard accounts work with `--mode chat --model auto` |
| **GitHub App (Optional)** | Only needed when using `--context github` on private repos (enable **GitHub** under Gemini **Settings > Connected Apps**). Default `--context auto` sends local diffs/bundles directly with **zero `git push`** |
| **Proxy / VPN Friendly** | `127.0.0.1:9222` CDP traffic bypasses `HTTP_PROXY`/`HTTPS_PROXY` automatically, while Reviewer Chrome uses your system proxy normally for `gemini.google.com` |

## Installation

### Option 1: One-Prompt Installation (Recommended)

Paste this prompt directly into **Antigravity (`agy` CLI or App)** and it will install and verify everything for you:

```text
Clone https://github.com/vimday/agy-orbit.git to ~/.local/share/agy-orbit-src, run `agy plugin validate --strict .` and `agy plugin install .`, then run `python3 ~/.gemini/config/plugins/orbit/skills/orbit/scripts/orbit.py --doctor` so I can sign into Google once in the Reviewer Chrome window.
```

### Option 2: Terminal Commands

```bash
git clone https://github.com/vimday/agy-orbit.git
cd agy-orbit

# Validate strictly and install the Antigravity plugin (/orbit)
agy plugin validate --strict .
agy plugin install .

# Launch Reviewer Chrome and verify readiness (sign into gemini.google.com once when it opens)
python3 skills/orbit/scripts/orbit.py --doctor
```

*(Standalone skill install: `./scripts/install.sh --skill-only`. Optional repo gate hidden via `.git/info/exclude`: `./scripts/install.sh --attach-repo /path/to/repo`. Windows PowerShell: `powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Plugin`.)*

## Configuration (Mode, Model & Thinking Level)

Nothing is hardcoded—Orbit resolves settings across **4 layered levels** (`CLI flags > Environment variables > <repo>/.orbit.json > ~/.config/agy-orbit/config.json > defaults`):

| Setting | Default | Env Var | Options / Notes |
| :--- | :--- | :--- | :--- |
| `--mode` | `task` | `ORBIT_MODE` | `task` (cloud sandbox / deep review) or `chat` (fast interactive chat) |
| `--model` | `Neon` | `ORBIT_MODEL` | Any model label in Gemini Web's menu (e.g. `Hydrogen`, `Neon`, `Carbon`), or `auto` |
| `--thinking` | `auto` | `ORBIT_THINKING` | Chat mode nested Thinking level (`auto`, `low`, `medium`, `high`); Task mode keeps default |
| `--context` | `auto` | `ORBIT_CONTEXT` | `auto` (`<=5KB` inline, `>5KB` CDP file upload), `diff`, `upload`, `github` (via Import Code dialog + safe committed-diff fallback), `none` |
| `--preset` | `none` | `ORBIT_PRESET` | Optional structured review protocol (`none`, `audit`, `recheck`, `premortem`, `research`) with Zero-Trust commit anchor, falsification-first rubric, and Task sandbox hygiene |
| `--base` | *(unset)* | *(CLI)* | Git base ref/range for delta diffs (`origin/main`, `a..b`, or `auto` for `last_commit..HEAD`) |

```bash
# Inspect effective resolved configuration
python3 skills/orbit/scripts/orbit.py config show

# Persist your preferred defaults globally (or add --scope workspace to save <repo>/.orbit.json)
python3 skills/orbit/scripts/orbit.py config set --mode task --model Neon --thinking high

# Or override per-project / per-run without touching saved defaults
python3 skills/orbit/scripts/orbit.py --mode chat --model Carbon --thinking low -m "Quick sanity check"
```

## Real Closed-Loop Walkthrough (Sanitized Quantitative Engine Session)

```text
[Local agy]  Implemented rolling vwap signal & updated backtest runner (cargo test: 42 passed).
             ──► Orbit Round 1 (--mode task --model Neon --context auto)

[Gemini Web] - [Critical] crates/alpha/src/vwap.rs:84 — Window reset uses bar close_ts instead of
               arrival_ts, leaking 2-4ms of future tick state across bucket boundaries.
             - [Minor] Consider renaming BucketAcc -> RollingBucket.

[Local agy]  Verified Critical finding (reproduced with synthetic out-of-order tick test);
             fixed timestamp anchor to arrival_ts; skipped stylistic rename to keep diff minimal.
             ──► Orbit Round 2 (same Gemini thread, incremental diff uploaded)

[Gemini Web] Verified arrival_ts fix. Next, run walk-forward validation on the in-sample split
             and report the Sharpe and turnover delta.

[Local agy]  Completed in-sample walk-forward (+0.18 Sharpe, +4% turnover). Next experiment
             script references the locked holdout split and live turnover caps.
             ──► Orbit Round 3 (same Gemini thread, --context none)

[Gemini Web] Stop here and ask the operator before touching the one-shot holdout split:
             - Option A (Recommended): Freeze hyperparameters now and run single holdout evaluation.
             - Option B: Add an L1 turnover penalty on the in-sample split first.

[Local agy]  Presents Options A / B to the user and waits for sign-off.
```

## Key Architecture Highlights

- **Pure Transport Primitive, Zero State-Machine Bloat**: Only 3 exit codes (`0` reply returned, `2` browser/CDP/approval pause, `15` secret blocked). `agy` reads clean Markdown directly and decides when to fix, rebut (`--context none`), or escalate.
- **Zero External Dependencies, Proxy-Immune CDP**: Pure Python 3.9+ standard library (`orbit_lib/` package, `socket` RFC 6455 WebSocket + `ProxyHandler({})` direct `127.0.0.1` HTTP). Resilient when Clash, Surge, Mihomo, or corporate `HTTP_PROXY` variables are active.
- **Silent CDP File Upload (Zero Forced `git push`)**: `--context auto` packages status, diff stat, unified diff (including untracked files), and message into `orbit-bundle-rNN.md` when `>5KB` and uploads it silently via `DOM.setFileInputFiles` + `Page.setInterceptFileChooserDialog`.
- **Pre-Flight Secret Scanner & `--redact`**: Blocks `.env*`, `*.pem`, `*.key`, `*.secret`, `keys/*`, `*credentials*.json`, API tokens, and custom `.orbitignore` globs (`exit 15`); `--redact` physically strips matched sensitive file diffs and masks inline secrets.
- **1-to-1 Session Binding & Human Mid-Thread Takeover**: Automatically binds `ANTIGRAVITY_CONVERSATION_ID` (`conv:<uuid>`) to one `gemini.google.com/app/<id>` tab. `--mode`, `--model`, and `--thinking` configure the thread on Round 1; follow-up rounds respect manual browser switches (e.g., `Neon -> Carbon`) without resetting them (`--apply-settings` overrides explicitly).
- **Focus-Emulated Background Execution & Self-Healing Transport**: Uses `Emulation.setFocusEmulationEnabled` + Quill-safe draft clearing so hidden tabs submit reliably without stealing desktop focus; separates Send vs. Stop controls to prevent aborting active runs; recovers cleanly from stuck Stop buttons via response action-bar signals, duplicate thread tabs, and transient WebSocket disconnects; extracts KaTeX math losslessly to `$...$` / `$$...$$`.
- **Advanced Structured Protocols (`--preset` & `prompt-recipes.md`)**: Opt-in `audit`, `recheck`, `premortem`, and `research` presets enforce Zero-Trust commit anchoring (`BLOCKED_STALE_SNAPSHOT`), falsification-first critique, Task read-only sandbox hygiene, and machine-readable `VERDICT:` headers alongside `--base auto` multi-commit delta diffs and `round >= 12` thread health rollover nudges.

## Quality & Tests

```bash
ruff check .
ruff format --check .
mypy skills/orbit/scripts tests
HTTP_PROXY=http://127.0.0.1:1 HTTPS_PROXY=http://127.0.0.1:1 python3 -m unittest discover -s tests -v
```

## License

MIT
