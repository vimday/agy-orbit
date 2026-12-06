# Orbit Four-State Protocol, Exit Codes, and Audit Artifacts

## Exit Code Matrix

| Exit Code | Constant | Verdict / Trigger | Local Agent Action |
| :--- | :--- | :--- | :--- |
| `0` | `EXIT_PASS_DONE` | `[VERDICT]: PASS_DONE` | Converged; report final outcome to user |
| `20` | `EXIT_PASS_CONTINUE` | `[VERDICT]: PASS_CONTINUE` | Advance to the next clear milestone in `Next-Step Plan` |
| `10` | `EXIT_NEEDS_REVISION` | `[VERDICT]: NEEDS_REVISION` | Verify findings locally, fix valid defects, satisfy `Verification Criteria`, re-submit |
| `14` | `EXIT_NEEDS_HUMAN_DECISION` | `[VERDICT]: NEEDS_HUMAN_DECISION` | Halt immediately; present `Decision Brief` options to human |
| `11` | `EXIT_MAX_ROUNDS` | Reached `--max-rounds` cap | Halt automatic loop; escalate remaining trade-offs |
| `12` | `EXIT_NEEDS_USER_ACTION` | Browser confirmation card | Ask human to click allow in Reviewer Chrome, then `--collect-only` |
| `13` | `EXIT_VERDICT_UNKNOWN` | Missing verdict after 1x retry or web quota/error banner | Halt safely (never false-pass); inspect stderr / tab |
| `15` | `EXIT_SECRET_BLOCKED` | Secret regex or `.orbitignore` match | Strip sensitive material or run `--dry-run` / `--redact` |
| `16` | `EXIT_NO_CHANGES` | Duplicate `(commit, diff_hash)` | Prevent empty spin; edit files first, or pass `--rebuttal` / `--force` |
| `2` | `EXIT_CDP_ERROR` | CDP / sign-in error | Run `python3 scripts/orbit.py --doctor` |

## Local Audit Trail Layout

All per-session state and full Markdown transcripts live outside your repository under `~/.local/share/agy-orbit/` (override via `ORBIT_DATA_DIR`):

- `sessions.json`: Crash-safe `conversationId` (or `<repo>:<branch>`) $\leftrightarrow$ `https://gemini.google.com/app/<thread_id>` bindings, round counts, and last fingerprints.
- `autopilot.json`: Per-conversation `auto on|off` state read by `scripts/orbit_hook.py`.
- `logs/<session_slug>/round-NN-prompt.md`: Exact outbound prompt sent in round `NN`.
- `logs/<session_slug>/orbit-bundle-rNN.md`: Full diff attachment uploaded when `--context upload` (or `auto` > 5KB) is used.
- `logs/<session_slug>/round-NN-reply.md`: Clean Markdown reply extracted from Gemini Web (Thinking blocks and UI chrome stripped).
- `logs/<session_slug>/decision-brief.md`: Structured handoff generated automatically on `NEEDS_HUMAN_DECISION` or `MAX_ROUNDS`, including the exact one-line `--decision` resume command.
