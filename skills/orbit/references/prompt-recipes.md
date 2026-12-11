# Advanced Orbit Prompt Recipes

Use `--preset <audit|recheck|premortem|research>` to inject Orbit's compact protocol envelope automatically, or adapt these structured templates directly.

## Core Design Principles

1. **Zero-Trust Snapshot Verification**: Never let the reviewer rubber-stamp from your summary. Anchor `EXPECTED_COMMIT` and `DIFF_RANGE`; require immediate `VERDICT: BLOCKED_STALE_SNAPSHOT` if the target commit is not actually visible.
2. **Falsification-First (Anti-Sycophancy)**: Never frame prompts as *"All tests pass, please confirm and APPROVE."* Instead, ask the reviewer to construct concrete counterexamples, race interleavings, or malformed inputs to break the patch before `APPROVE` is allowed.
3. **Task Sandbox Hygiene**: In `--mode task`, instruct the sandbox to use strictly read-only commands and unique directories (`mkdir -p review_<short_sha>`), avoiding `rm`/`rm -rf`/`mv` so Gemini Web never pauses on a browser safety confirmation card.
4. **Convergence Rule**: On re-verification rounds (`--preset recheck --base auto`), restrict scope to prior finding closure and direct regressions to prevent endless unrelated P2 nitpicking.
5. **Machine-Readable Header**: Always ask for a 3-line verdict block (`VERDICT`, `VERIFIED_COMMIT`, `SEVERITY_COUNTS`) so Orbit records `last_verdict` cleanly and the local agent parses status unambiguously.

---

## Recipe 1: Adversarial Diff Audit (`--preset audit`)

```bash
python3 "$ORBIT_PY" --cwd "$PWD" --context auto --base auto --preset audit <<'EOF'
<scope>
Commits: <base_sha>..<head_sha>
Files: <key_files>
Goal: <1-sentence intent of the change>
</scope>

<invariants>
- <Invariant 1 that must never be violated>
- <Invariant 2: fail-closed / atomicity / zero-leakage boundary>
</invariants>

<frozen_boundaries>
Do NOT suggest edits to: <frozen files or out-of-scope modules>
</frozen_boundaries>

<falsification_targets>
Try to break:
1. <Concurrency / crash-recovery / ordering edge case>
2. <Malformed input / boundary value / partial failure path>
</falsification_targets>
EOF
```

## Recipe 2: Fast Convergence Re-Check (`--preset recheck`)

Use after fixing P0/P1/P2 findings from the previous round. Pair with `--base auto` so only the delta since the last reviewed commit is sent:

```bash
python3 "$ORBIT_PY" --cwd "$PWD" --context auto --base auto --preset recheck <<'EOF'
<closed_findings>
- P1-1 (<file:line>): <what changed and invariant proven>
- P2-1 (<file:line>): <what changed>
</closed_findings>

Verify both fixes against the actual delta diff and check for direct regressions only.
EOF
```

## Recipe 3: Architecture / Plan Premortem (`--preset premortem`)

Pair with `--mode chat --thinking high --context none` (fast interactive design stress-test) or `--mode task`:

```bash
python3 "$ORBIT_PY" --cwd "$PWD" --mode chat --thinking high --context none --preset premortem <<'EOF'
<proposal>
<concise architecture / migration plan>
</proposal>

<constraints>
- Latency / resource / compatibility / rollback constraints
</constraints>

<open_tradeoffs>
- Decision A vs Decision B
</open_tradeoffs>
EOF
```

## Recipe 4: Experiment & Quantitative Audit (`--preset research`)

```bash
python3 "$ORBIT_PY" --cwd "$PWD" --context auto --base auto --preset research <<'EOF'
<hypothesis_and_metrics>
- Metric delta: <headline metric + uncertainty interval>
- Sample split: <train / validation / sealed holdout status>
</hypothesis_and_metrics>

<audit_focus>
Attack this result for look-ahead bias, survivorship bias, multiple-testing inflation,
cost/slippage optimism, or hidden code/data mismatches.
</audit_focus>
EOF
```

## Recipe 5: Distilled Thread Rollover Handoff (`round >= 12`)

When Orbit emits `[SESSION_HEALTH]` on long threads (where browser virtualization and context drift slow replies down), distill locked decisions into ~25 lines and roll over cleanly (prior logs are automatically archived on `--reset-session`):

```bash
python3 "$ORBIT_PY" --cwd "$PWD" --reset-session --context github --preset audit <<'EOF'
<handoff_state>
Previous thread archived after round <N>. Locked decisions still in force:
1. <Locked architectural decision & invariant>
2. <Frozen files / hard risk limits>
3. <Open milestone goal>
</handoff_state>

<current_review>
Pull <head_sha> (<base_sha>..<head_sha>) and audit <target scope>.
</current_review>
EOF
```
