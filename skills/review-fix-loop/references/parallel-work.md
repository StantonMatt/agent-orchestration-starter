# Parallel work

Read when advisory triage or disjoint fixes would save time. Use the working task's inherited settings unless its orchestration mode or reviewer route specifies a named agent and settings.

Choose parallel help only when there are at least two useful, non-overlapping scopes and the expected saving exceeds startup and integration cost. Coupled backend/frontend changes or distinct data, permissions, and test concerns can qualify. Keep small single-scope changes and shared-schema work serial. If a requested parallel split is unsafe, explain briefly and proceed serially.

## Advisory triage

Use this as preparation before authoritative round 1: required for a large change, optional for a smaller sensitive or multi-area one (see the main skill). It does not consume or extend the authoritative round budget.

Launch only the read-only agents needed for coherent path scopes, usually two to four, plus one cross-cutting reviewer for auth, permissions, security, and data integrity when those are touched. Give each the main skill's review policy, its scope, and an explicit prohibition on edits, staging, generation, and deletion. They gather evidence while the implementation agent owns scope and mutation/cache decisions.

Ask each to list every finding within its scope with stable ids, the main skill's grades, file, line, trigger and evidence. Hold to the smallest change and skip style unless it hides a bug. The authoritative round-1 reviewer receives no advisory history. Run advisory reviews as read-only agents with written area briefs (built from the round-1 brief, under the same intent rule) rather than extra authoritative CLI rounds: in Claude only mode, fresh read-only Claude reviewers; otherwise in Claude Code, read-only implementation workers through the `delegate-work` skill when it is available; elsewhere, fresh native read-only agents.

Collect results, validate them centrally, and integrate agreed fixes before authoritative round 1. Advisory agents cannot advance the authoritative loop or declare it approved.

## Fixes after an authoritative round

Use workers only for genuinely disjoint findings. Give each an exact file allowlist and one finding or tightly coupled group. Request the smallest fix; siblings qualify only when the same defect is in changed code, and add one focused regression test only when the intent needs it. Keep shared schemas, generated files, lockfiles, migrations, and cross-cutting fixes with one integrator. Workers must preserve unrelated changes and stay within their allowlists.

In Claude only mode, scoped fixes use T3-owned Claude workers in T3 and native `worker` agents outside T3, following the `delegate-work` host rules; reviewers follow the main skill’s Opus route.

After all workers finish, inspect the integrated diff, resolve overlaps centrally, refresh affected preflight decisions, and verify the changes. Check diff size including untracked files; cut growth first. Then freeze the tree and, if the budget and main skill require it, start a new reviewer with the round-1 brief, ledger and delta. Later rounds check only open ids and changed code. Never run fix workers during an authoritative review or substitute sharded approvals for the authoritative outcome.
