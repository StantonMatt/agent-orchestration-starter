---
name: hill-climb
description: Use when the user says 'hill climb …' or asks to iteratively improve a measurable target through a bounded, measured keep-or-revert loop.
---

# Hill climb

Turn the request into one approved contract, then run measured rounds unattended
within it. Ask again only for a decision or the final handback.

Follow [CLAUDE.md](../../instructions/CLAUDE.md) for orchestration, scouts and
advisor triggers, [AGENTS.md](../../instructions/AGENTS.md) for worktrees, heavy
jobs and CI-unavailable checks, and [delegate-work](../delegate-work/SKILL.md) for
briefing, verification and tweak-versus-feature sizing. In T3, use its
[delegate route](../delegate-work/references/t3-code.md), including live model and
instance selection. Neon owns measured performance in T3. The implementation owner handles other changes and the orchestrator owns the loop and review.
Apply the current provider mode.

Read the relevant mode: [performance](references/perf.md), [UI](references/ui.md), or [eval](references/eval.md).

## Contract

Inspect the checkout and existing measurements. Profile/diagnose before proposing
fixes. Use a climb worktree under `~/.worktrees/<repo>/<climb>` through the host's
workspace route. Preserve inherited work; record the exact original baseline as a
SHA plus any inherited diff and untracked source snapshot, not a moving branch.

Write `docs/hill-climb/<name>.md` in the target project, or reuse an existing climb
log. It holds the contract and the per-round score table and is committed with the
final change. Write round patches, round JSON, snapshots and raw results outside the
worktree, in `~/.cache/agent-scratch/<project>/hill-climb/<name>/`, so they never
enter the review or PR/MR. Propose concrete values and get the user's approval once:

- Goal metric, direction and threshold; primary score, checked to measure what
  the user actually cares about; minimum useful effect in units or percent;
  secondary metrics and allowed regression bounds.
- Editable paths; frozen harness, fixtures, checks, benchmark data and lockfiles;
  correctness, visible-work and animation gates; exact commands and environment.
- Baseline identity; A/A and A/B repetitions, warmups, spread/interval method,
  keep rule, periodic confirmation cadence and a larger final-confirm sample.
- Round/time budget, any paid-call ceiling, confirmation reserve and stop rule.
- Mode decisions, including UI references/council or eval split; final user trial,
  review and publication scope. Approval covers this contract, not a deployment.

Prefer real inputs (recorded production cases, traffic or workloads) over invented
ones where the mode's isolation rules allow; label a synthetic-only eval set as
happy-path coverage.
If no harness exists, include harness preparation in the contract. Assign the harness to the implementation owner using the mode reference. Validate and calibrate it, then record
its hashes and freeze it before round 1. Never touch frozen paths or live services.
A necessary harness repair or scope change is a decision for the user; stop,
show the diff and propose re-baselining. Do not silently amend the experiment.

## Calibrate

Run the original baseline against itself (A/A), alternating arms under identical
conditions. Save raw samples, medians, spread and the identical-code delta.
Prefer deterministic counters as the primary score; verify their stability.
Treat timings as secondary where possible. A proxy cannot prove the user's goal:
keep a requested latency threshold as an explicit metric and confirm it directly.

Refuse to climb while noise exceeds the minimum useful effect. Fix measurement
first within the approved preparation scope; otherwise stop for a decision.
Do not raise the minimum useful effect or swap scores to make noise disappear.
Do not label a min/max range a confidence interval. Pin the calibrated harness
and environment; drift invalidates comparisons and requires a fresh A/A check.

## Rounds

1. Read the last kept result. Diagnose from profiles/traces, council critique or
   failing development cases. Write **"X should cut Y because Z"**, with evidence,
   the expected score change and a separate leading indicator of the mechanism.
2. Snapshot the last kept source state, including new files, into the scratch climb
   directory; exclude the climb log and measurement outputs. Give the selected owner one hypothesis, permitted and
   frozen paths, and focused checks. No commits, pushes or nested orchestration.
3. Verify the actual diff and checks. Prove the mechanism engaged; record that
   indicator separately from whether it helped. An unexplained score jump calls
   for diagnosis, not another change stacked on top.
4. Score alternating A/B: **A = last kept state, B = candidate**, using the same
   frozen harness. Read complete structured results; partial runs or broken gates
   are invalid. Count failures and spend, not just successful samples.
5. Keep only when the mechanism engaged, all gates and secondary bounds pass,
   and the predeclared evidence rule supports the minimum useful effect. Otherwise
   revert only this round to its snapshot; preserve inherited and earlier kept work.
6. Save each kept incremental diff in the scratch climb directory as
   `rounds/NN.patch` with `NN.json` for its score, parent-state fingerprint, samples and evidence
   paths. Include new/deleted/binary files; verify replay reconstructs the state.
   Use patches and snapshots, never intermediate commits or stash entries.
7. Append a log row for every attempt, including rejected and invalid attempts.
   Give a concise progress update, then continue within the contract.

Label round scores exploratory until confirmed; add mode columns as needed:

| Round | Hypothesis | Mechanism | A → B score | Spread/interval, n | Guards/secondary | Keep/revert/invalid; why | Patch/evidence |
| --- | --- | --- | --- | --- | --- | --- | --- |

A revert whose interval still includes the minimum useful effect is **no evidence**,
not **no effect**. Do not reroll a verdict until it wins. Additional samples must
follow the approved sampling rule and budget, with all runs retained.

## Stop and confirm

Stop on goal attainment, **2 consecutive valid rounds** below the minimum useful
effect, budget exhaustion, or a needed decision. Invalid attempts consume time/spend
but do not establish a plateau. Reserve confirmation budget; never extend it or change the target unattended.

At the agreed cadence and at the end, compare the kept state against the
**original baseline** on fresh alternating runs. Final confirmation uses more
iterations than a round, all guards and, for evals, the untouched held-out set.
Report only confirmed gains, never a raw best. If confirmation fails, restore
the last confirmed source state, or the original baseline if none; retain the
patches and report the uncertainty. Do not tune further on confirmation data.

## Hand back

Show the per-round score table, confirmed baseline-to-final delta, spread/interval,
sample counts, stop reason, applied patches, evidence and coverage limits.
Give the user the reproduction command/checklist and let them try it themselves.
After their feedback, complete applicable checks and run [review-fix-loop](../review-fix-loop/SKILL.md)
on the final integrated diff before any commit or push. Follow its outcome and AGENTS.md's CI-unavailable rule.
If feedback or review fixes change behavior, the confirmation no longer applies:
re-confirm the exact final state against the original baseline before publishing
scores, or stop for a decision if budget or untouched held-out cases are gone.
Open a PR/MR on AGENTS.md's active host within the approved publication scope;
include the table and review result. On GitLab, use `glab mr create` (check for
an existing MR first). If that host is unavailable, skip push/PR/MR and say so;
preserve the uncommitted worktree for handback. Stop temporary task processes/tabs;
report any server left for the user's trial and its port. Clean up finished
worktrees per AGENTS.md.

Sources: [tstack council / sol-loop](https://github.com/t3dotgg/tstack), [HillClimbAnything](https://github.com/JaiS1/HillClimbAnything), [Anthropic eval hill-climb](https://github.com/anthropics/skills/blob/main/skills/claude-api/shared/evals/eval-hillclimb.md).
