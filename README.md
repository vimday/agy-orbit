# Orbit (`agy-orbit`)

**Local Antigravity builds. Gemini Web steers. Orbit until human decision.**

[**简体中文文档**](./docs/README.zh-CN.md) | **English**

**Orbit** is a zero-dependency **Antigravity Plugin & Agent Skill** (`/orbit`) that pairs each local coding conversation **1-to-1** with a persistent **Gemini Web (`gemini.google.com` Chat or Task)** thread over native Chrome DevTools Protocol (`127.0.0.1:9222`).

Instead of burning your Antigravity weekly model quota or AI Studio API credits on deep architectural reviews and multi-round research audits, Orbit drives your signed-in Gemini Web subscription in an isolated Chrome profile—looping autonomously across milestones until work converges (`PASS_DONE`) or reaches a genuine architectural/risk fork (`NEEDS_HUMAN_DECISION`).

## Real Closed-Loop Walkthrough (Sanitized Quantitative Engine Session)

```text
[Local agy]  Implemented rolling vwap signal & updated backtest runner (cargo test: 42 passed).
             ──► Orbit Round 1 (--mode chat --context upload --preset research-audit)

[Gemini Web] [VERDICT]: NEEDS_REVISION
             ## 1. Review Findings
             - [Critical] crates/alpha/src/vwap.rs:84 — Window reset uses bar close_ts instead of
               arrival_ts, leaking 2-4ms of future tick state across bucket boundaries.
             - [Minor] Consider renaming BucketAcc -> RollingBucket (stylistic).

[Local agy]  Verified Critical finding (reproduced with synthetic out-of-order tick test);
             fixed timestamp anchor to arrival_ts; skipped stylistic rename to keep diff minimal.
             ──► Orbit Round 2 (same Gemini thread, incremental diff uploaded)

[Gemini Web] [VERDICT]: PASS_CONTINUE
             ## 3. Next-Step Plan
             - Run walk-forward validation on the in-sample split and report Sharpe / turnover delta.

[Local agy]  Completed in-sample walk-forward (+0.18 Sharpe, +4% turnover). Next script step
             references the locked holdout split and live risk limits.
             ──► Orbit Round 3 (same Gemini thread)

[Gemini Web] [VERDICT]: NEEDS_HUMAN_DECISION
             ## 4. Decision Options & Recommendation
             - Automation halted: the locked holdout split is one-shot and live turnover cap
               requires operator sign-off.
             - Option A (Recommended): Freeze parameters now and run single holdout evaluation.
             - Option B: Add L1 turnover penalty on the in-sample split first before touching holdout.

[Orbit]      Exit 14 -> Wrote ~/.local/share/agy-orbit/logs/.../decision-brief.md & halted cleanly.
```

## Key Capabilities

- **Zero External Dependencies, Proxy-Immune CDP**: 100% Python 3.9+ standard library (`socket` RFC 6455 WebSocket + `ProxyHandler({})` direct `127.0.0.1` HTTP). Works reliably even when Clash, Surge, Mihomo, or corporate `HTTP_PROXY` variables are active.
- **Four-State Autonomy Protocol**:
  - `PASS_DONE` (`exit 0`): Converged and verified; deliver to user.
  - `PASS_CONTINUE` (`exit 20`): Current milestone passed; advance automatically to the next clear low-risk step.
  - `NEEDS_REVISION` (`exit 10`): Concrete bug or test gap; local agent verifies counter-evidence or fixes and re-submits.
  - `NEEDS_HUMAN_DECISION` (`exit 14`): Architectural fork or risk boundary; writes a `decision-brief.md` and stops immediately.
- **Three Context Modes (Zero Forced `git push`)**:
  - `--context auto` *(default)*: Inline diff when `<= 5KB`, silent CDP file upload (`DOM.setFileInputFiles` + `Page.setInterceptFileChooserDialog` with `orbit-bundle-rNN.md`) when `> 5KB`—respecting *"commit/push only when requested"* rules.
  - `--context upload`: Always attach full patch & status bundle (including untracked files) as a file in Chat or Task mode.
  - `--context github`: Let cloud Gemini Task pull an already-pushed GitHub branch (`@GitHub`).
- **Native Antigravity `Stop` Hook + `conversationId` Isolation**: Optional plugin mode (`agy plugin install ./agy-orbit`) binds 1-to-1 to Antigravity's `conversationId` UUID and enforces `/orbit auto on|off` via a `<50ms` non-blocking `Stop` hook—completely invisible to **Claude Code** and **ChatGPT (Codex)** in shared repositories.
- **Pre-Flight Secret Scanner, Model Check & Audit Trail**: Blocks private keys, API tokens, `.env*`, `*.pem`, `*.key`, `*.secret`, `keys/*`, `*credentials*.json`, and custom `.orbitignore` globs (see `.orbitignore.example`) with `exit 15` before anything leaves localhost, supports `--dry-run` and `--expect-model`, prevents duplicate-diff empty spins (`exit 16`), and archives clean Markdown transcripts (stripping Thinking drawers and UI chrome).

## Installation

```bash
git clone https://github.com/vimday/agy-orbit.git
cd agy-orbit
```

### Option A: Native Antigravity Plugin (Includes `/orbit` Skill + `Stop` Hook Autopilot)

```bash
# Validate manifest, hooks, and skill structure strictly
agy plugin validate --strict .

# Install into Antigravity App, CLI, and IDE
agy plugin install .
```

*(Or run `./scripts/install.sh --plugin` on macOS/Linux, `powershell -File .\scripts\install.ps1 -Plugin` on Windows.)*

### Option B: Standalone `/orbit` Skill Only (or Shared-Repo `GEMINI.md` Gate)

```bash
# Install only ~/.gemini/config/skills/orbit
./scripts/install.sh --skill-only

# Optional: attach a zero-push GEMINI.md gate hidden in git's info/exclude (worktree-safe)
./scripts/install.sh --attach-repo /path/to/shared-repo
```

## One-Time Browser Setup

```bash
python3 skills/orbit/scripts/orbit.py --doctor
```

1. Automatically launches a dedicated Chrome instance on `127.0.0.1:9222` with `--user-data-dir=~/.gemini-task-reviewer` (required by Chrome 136+ security policy; isolated from your daily browser).
2. Sign into `https://gemini.google.com/app` once in that window (pick **Gemini 4 Neon** or **Carbon**, and connect **GitHub** under Connected Apps if using `--context github`).
3. Minimize the Reviewer Chrome window.

## Everyday Commands

```bash
# Verify Reviewer Chrome and active Gemini model
python3 skills/orbit/scripts/orbit.py --doctor --expect-model "Neon"

# Enable Stop-hook autopilot for the current Antigravity session (defaults: --mode task --model Neon --preset autopilot)
python3 skills/orbit/scripts/orbit.py auto on

# Run a single review or research audit (defaults: --mode task --model Neon; override with --mode chat --model auto)
python3 skills/orbit/scripts/orbit.py --preset code-review --lang en --summary "Added backpressure queue"

# Preview outgoing prompt & secret scan without touching Chrome
python3 skills/orbit/scripts/orbit.py --dry-run --summary "Check payload"

# Resume after a NEEDS_HUMAN_DECISION pause
python3 skills/orbit/scripts/orbit.py --decision "Adopt Option B" --summary "Resuming with Option B"

# Inspect live DOM selectors if Gemini Web updates its UI
python3 skills/orbit/scripts/orbit.py --inspect-dom
```

## Running Tests

```bash
HTTP_PROXY=http://127.0.0.1:1 HTTPS_PROXY=http://127.0.0.1:1 python3 -m unittest discover -s tests -v
```

## License

MIT
