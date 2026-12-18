# Eval

## Freeze the experiment

Find/reuse a runner that emits per-case results and an aggregate pass count.
If absent, have the implementation owner build it in the target project under the approved
preparation scope. Audit the scorer: once the development set is split (below),
read about 10 of its graded outputs, passes and failures, and reword any check
whose grade you disagree with. Sample baseline failures and prove the
artifact/tool/parameter being tuned actually reaches the evaluated path before
freezing the harness. Recompute the headline from raw rows; test a known pass
and fail. A runnable but disconnected evaluator cannot support a climb.

Freeze case IDs/content, expected answers, rubric/judge, denominator, repetitions,
seed/order policy, served model/options, dependencies and harness fingerprints.
Record target and secondary limits: quality pass count, latency, cost, correctness
or required safety behavior. Keep all runs within the contract's paid-call ceiling.
Use isolated fixtures, local models or already-authorized evaluation endpoints;
never touch live services. If no such route exists, stop for a decision.

Split a fixed development set from a **held-out confirmation set** before any
case-driven diagnosis. Stratify by meaningful case tags, not baseline failures;
record the seed, IDs and set sizes once. Choose sizes/reps in the contract rather
than imposing a percentage on a small suite. Never silently change "50/54" into
50 passes on a smaller denominator: specify which fixed set the goal refers to.
If 54 cases must all be used for development, obtain additional held-out cases
before claiming held-out confirmation; otherwise disclose that it is unavailable
and stop for the user's decision about a directional-only climb.

Expose only development inputs, outputs and traces to diagnosing/implementing
workers. Keep held-out inputs/results inaccessible to them until final scoring;
keep expected answers/rubrics inaccessible to the system under test at all times,
including through filesystem mounts, tools and solution-hosting network access.
Enforce that in the runner/environment; a prompt saying "do not look" is not
isolation. Do not special-case case IDs, quoted answers or benchmark phrases.

## Record enough to diagnose

For every case × repetition retain the input, output/transcript, pass/fail and
reason, latency, mechanism indicators, error class and relevant artifacts. For
model calls retain response-reported model, parameters where observable, usage,
retry attempts and billed usage, including failures. Grade the same output whose
trace is saved; do not regenerate a nicer transcript after scoring.

Report **passes / fixed case count** and, with repetitions, **passes / attempts**
plus per-case stability. Keep refusals, genuine failures, timeouts and harness/
serving errors distinct. Define retry grading and invalidation before round 1;
do not shrink the denominator or drop inconvenient failures mid-climb. An incomplete
or unhealthy run is invalid, not a quality score. Charge it to time/spend.

For latency or cost targets, retain quality as a guardrail. Freeze price sources
and report usage as well as derived cost. For model-graded outcomes, freeze the
judge and rubric and manually spot-check implausible jumps on development cases.
Do not let style or answer leakage masquerade as capability.

## Calibrate and diagnose

Run alternating development A/A at the approved repetitions; a deterministic
pass count can be primary only when identical-code reruns verify it is stable.
For stochastic outputs, report per-case flips, paired aggregate deltas and the
spread/interval method. Resample cases as units when estimating generalization;
repetitions of one case are not new independent cases.

If the tuned artifact is generated stochastically (an index, memory or corpus),
repeat its unchanged build too. Many scoring reps over one build hide build
variance. If noise exceeds the minimum useful effect, improve measurement before
climbing; more scoring reps alone cannot fix unmeasured build variance.

Read development failures before proposing a fix. Identify a repeated behavior,
cite the motivating trace paths and estimate its headroom. Write "X should cut Y
because Z" with a leading indicator: retrieval hit rate, tool-use success or
required artifact production, separate from the pass count. A single vivid case
does not justify inserting its answer into the implementation or prompt.

## Score and confirm

Run the complete fixed development set for both arms at the same rep count,
alternating A = last kept and B = candidate. Use a cheap wiring/config smoke
before an expensive pass. Reject served-model mismatches, stale artifacts,
unexpected retry/error profiles or changed evaluator fingerprints. Use `heavy`
for heavy finite runs per [AGENTS.md](../../../instructions/AGENTS.md).

Require both mechanism engagement and the contracted score improvement, with
secondary bounds passing. On a plateau, classify remaining failures as behavior,
grader, harness, structural or variance before suggesting more work. A frozen
grader repair requires a decision and re-baseline; do not edit it unattended.
Keep one mechanism per round even when several files need to change.

Periodic fresh confirmation uses development cases; keep the held-out set sealed
until final confirmation. Then evaluate the original baseline and final kept
state on the same held-out cases with more repetitions than a round, recording
aggregate pass counts/deltas and uncertainty. Also verify the user's exact goal
on its contracted set. Do not select among rounds or tune using held-out results.

Report only confirmed held-out gains as generalization evidence; label development
gains exploratory. Failed or inconclusive confirmation is not a win: restore the
last confirmed state and retain all attempt records. Do not recycle the revealed
held-out set into another climb without the user approving a new confirmation plan.
