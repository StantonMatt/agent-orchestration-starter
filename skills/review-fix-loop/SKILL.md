---
name: review-fix-loop
description: Scope and preflight uncommitted changes, review and fix within a bounded round budget, and reach an explicit approved outcome before committing or pushing. Use before publishing task changes or when asked to review and repair uncommitted changes.
---

# Review Fix Loop

The implementation agent owns scope, fixes, verification, the ledger and the outcome. Reviewers stay read-only and never launch agents or this loop. Only **approved** permits an otherwise-authorized commit or push.

Invocation: `$review-fix-loop` (Codex) or `/review-fix-loop` (Claude Code), optionally `serial` or `parallel`. These are agent preferences, not helper flags. `serial` disables advisory and fix workers; an independent reviewer is still required. `/path/to/review-fix-loop` means this skill's base directory.

## Budget and grades

- Default: **3 rounds total**. If round 3 ends with a blocker or should still open with evidence, decide yourself whether to extend to **5**: extend when more rounds are likely to resolve it. Don't extend a presentation-only change (layout, styling or copy on existing screens, with no data, permission or money logic). When the rounds run out without an approval, [the lead decides](#the-lead-decides). The user can also ask for more rounds. Execution failures are not completed review rounds; retain the budget and ledger when retrying.
- Stop early when a round returns only nits. Declined nits and comment/doc/format-only fixes need no new round.
- **blocker:** the intended case is wrong. **should:** a real bug callers will hit within the intent; security or data-loss defects in the changed behavior are at least should. **nit:** everything else.
- Re-grade every finding yourself. Another path, a rare case, a small cost or a missing test is a nit, whatever label it arrived with; the security/data-loss floor still applies, and so does a missing test for a change to money, auth or data writes that has none.
- Decline nits by default and list them as follow-ups; fix one only when it is a one-line, obviously right change. Follow "Build lean" in `~/.claude/AGENTS.md`.

## Reviewer route

Read [references/reviewer-runtimes.md](references/reviewer-runtimes.md) for commands, round context, native prompts and failure handling.

Use the CLI helper for each fresh read-only pass. It checks fingerprints before and after, holds a slot and manages cleanup. The Authoritative reviewer row in your Models table picks the reviewer: Opus is the helper's default; for Astra add `--astra --use-cli-config` and that row's `--effort`. A change is sensitive when it touches auth, permissions, security, money, data migrations or anything a person's safety depends on. Keep the same reviewer in every round. Use the snapshot route with a fresh Opus reviewer where the CLI lacks Claude access. When Astra can't run because Codex is out or OpenAI's safety filter stopped the round, run that round with Opus and say so. Never change providers when the user required a specific reviewer. Treat any unavailable required selection as blocked.

Otherwise never switch routes to evade findings, stale inputs (code `3`), stalls (code `5`) or other execution failures. Never substitute your own review.

## Scope and preflight

Start with `git status --short`. State intended behavior and out-of-scope work in 1–2 sentences, in terms of what the user asked for and the real constraints. Never call a design choice intended or fine unless the user said so. Record covering checks and any missing or pre-failing checks in a round-1 brief outside the repo. Estimate the whole uncommitted scope:

```bash
python3 /path/to/review-fix-loop/scripts/run_review_pass.py --repo /path/to/repo --estimate-only
```

Inspect errors, files, production/test lines and warnings. About 500 production or 1,200 total changed lines warns; about 800 production or 1,500 total deserves closer attention. These are reviewability signals, not gates. Explain why the coherent authorized change is reviewable; never stash, discard, commit or mechanically split the user's tree to meet a count. Ask only if scope or authorization is unclear.

Round 1 covers the **whole staged, unstaged and untracked tree**, including interactions; disclose unrelated changes and preserve them. Scope errors are not evidence of a small or approved diff. Before review, complete focused checks for touched code and relevant browser or narrow-screen checks CI cannot cover. CI-covered full suites, e2e batches and evals are not prerequisites for review: push the reviewed change, let CI on the pushed branch run them, and merge only once CI is green. See "Review before publishing code" and "Heavy jobs" in `~/.claude/AGENTS.md` for local exceptions. For changed writes, complete [mutation and cache preflight](references/mutation-preflight.md); refresh affected decisions after fixes.

For a large change (about 800 production or 1,500 total changed lines), run a round-1 read-only advisory sweep, unless the user asked for `serial`; later rounds review only deltas, so the sweep is the change's second full look. For a smaller change spanning several areas or touching auth, permissions, security, money or data migrations, the sweep is optional. Read [references/parallel-work.md](references/parallel-work.md), validate centrally, and integrate minimal fixes before authoritative round 1. No later trickle sweeps.

## Rounds and ledger

1. Keep a ledger **outside the repo**, in the review output directory: stable id (`S1`, `S2`, …), round, reviewer severity, implementer severity, outcome (`fixed`, `disagree: <evidence>`, or `declined: <one line>`). Retain claims, evidence, replies and open/resolved status. Declined or disputed items may be raised again only with new evidence.
2. Freeze the tree. Round 1 uses a **new reviewer with no history**, given the intent/scope/checks brief and policy below. Save its reviewed-tree state and complete final message.
3. Validate before/after fingerprints and each finding, rerunning any reproduction the reviewer gave; one that does not show the failure is evidence to disagree. Fix only what you agree with; re-grade and update the ledger. Disagree with evidence, never just to end the loop. An item still disputed after two replies goes to a [tiebreak](#tiebreak), not to the user.
4. Prefer deleting or narrowing over new locks, caches, helpers or options. Fix the case that happened; fix a sibling only when the same defect is in **changed code**. Add one focused test that fails without the fix only when the intent needs it. Decline out-of-scope work or nits in one line and list them as follow-ups.
5. Run affected checks, `git diff --shortstat`, and count untracked files/lines as well. From round 2 the helper reports `review_growth` against round 1. When it is exceeded, cut review-driven growth first, then re-measure with `--estimate-only` against `round_one_size` in the previous review state. If it still exceeds, don't start another round or extend the budget yourself: [the lead decides](#the-lead-decides), from the round-1 and current sizes and the findings that drove the growth.
6. Start another round only within budget when a blocker/should is open, behavior changed, or approval does not cover the current behavior diff. Comment/doc/format-only fixes and declined nits need none. Neither does a change of about 100 changed production lines or fewer whose round 1 found no blocker, when each should-fix stays within its finding and you verify it by rerunning its reproduction or focused test; record that in the ledger.
7. Rounds 2+ use a **new reviewer process/agent, never resumed**. Send the round-1 brief, ledger, and delta since the **previous reviewed tree**. Check open ids and changed code only; mark every old id `resolved` or `still open: <reason>`. New findings must be in changed code. Read surrounding context as needed; nested repo/submodule fallback paths are reviewed fully. Freeze and fingerprint every round.

## Review policy (both routes, every round)

Hold to the smallest change. Flag code, tests or guards the intent does not need; extra tests, defensive guards and new mechanisms are findings too. Don't ask for tests of rare paths or hypothetical cases; a missing test is a nit unless the change touches money, auth or data writes and has none. Skip style unless it hides a bug. For Astra the helper adds that a blocker or should must be something an ordinary user will reach in normal use, except for security defects and lost user data; hold its findings to that when you re-grade. Use the grades above and report every finding within the round's scope, with concrete evidence. For each blocker or should, run something that shows the failure (a test, script or command that cannot change review inputs) and quote the command and the part of its output that shows it; when nothing can be run, give the exact code path and say why. Required output:

```text
VERDICT: APPROVE or VERDICT: CHANGES
S<n> [blocker|should|nit] <file>:<line> <claim>. Fix: <suggestion>
```

The first line must choose one verdict. Keep stable ids; new ids follow the ledger's highest id. Rounds 2+ also mark each old id `S<n> resolved` or `S<n> still open: <reason>`. APPROVE means no open blocker/should; nits can accompany APPROVE. State incomplete coverage explicitly.

## Stable-tree rule

From before-fingerprint through after-fingerprint, no agent may edit, stage, generate, commit or delete review inputs; no fix workers may run. Concurrent verification needs isolated outputs, caches and databases.

Fingerprints cover repository identity, `HEAD`, staged/unstaged diffs and untracked contents, recursively including initialized submodules and untracked nested repositories. Ignored files are excluded. A changed or unreadable fingerprint invalidates the round regardless of verdict. Stop writers and rerun; repeated inability to freeze is an execution blocker. Fingerprints do not authorize concurrent writes.

The helper captures the working tree, including untracked files, via a temporary index in the output directory and loose Git objects. It never changes the real index, refs, stash or worktree. It retains the staged patch for index-only deltas and asks for full review of nested repository paths. See the runtime reference for native capture/verification.

## Tiebreak

When you and the reviewer still disagree about an item after two replies, consult the read-only Review tiebreaker (see Models in `~/.claude/CLAUDE.md`, or your mode file) once instead of asking the user. Use a new native `advisor` agent (Fable by default) with the Review tiebreaker effort from that table, or the Fable advisor route in the `delegate-work` T3 reference when you have no Agent tool; if Fable can't run, use `model: opus` at xhigh and say you fell back. In Codex only mode, or when your mode file makes Astra the tiebreaker, use that row through the advisor route in the `delegate-work` T3 reference. Give it a neutral brief: the round-1 brief, the finding, both sides' arguments and evidence, and the relevant files. Ask which side is right and what grade the item deserves.

- **Sides with the reviewer:** the item takes the tiebreaker's grade; fix a blocker/should and review again within budget.
- **Sides with you:** mark it `declined: tiebreak, <one line>` and list it with the downgraded findings in the report.
- **Unclear ruling, or no tiebreaker can run:** [the lead decides](#the-lead-decides).

A tiebreak is not a review round and cannot approve the loop. The ruling stands unless new evidence appears.

## The lead decides

Never ask the user how to continue a review, and never leave work waiting on that answer. The lead is the main session of the thread that coordinates this work, such as the one that launched your thread or gives its final OK; when there is none, it is you. Send another thread's lead both sides in 2–3 lines each, the sizes and your recommendation with `t3_thread_send`, and carry on with work that doesn't depend on the answer. If it can't be reached, decide yourself. The lead picks one:

- **Another round**, one at a time and at most two beyond the budget (one for a presentation-only change), when the open findings are fixed or a fix is clear.
- **Accept the growth** when the findings justify it, and continue within the budget.
- **Rule on a disputed finding** from the evidence, as a tiebreak would. In doubt about security, money or lost data, the finding stands.
- **Cut or split out** the part that keeps failing, and start a new loop on what is left.
- **Hold** the change and move on to other work.

The lead's decision is not an approval: nothing is committed or pushed until the change meets **approved** below. Record the decision and its reason in the ledger and the report.

## Outcomes and report

Read the **whole** final message. The helper's `clean` flag is only a heuristic; missing output, incomplete coverage, ambiguous text, execution failure or stale inputs cannot approve. Findings outrank clean-sounding prose. Legacy unformatted output needs an unambiguous reviewer approval; do not infer it from silence.

- **approved:** reviewer APPROVE covers the current behavior diff, or a small change's should-fixes were verified under Rounds step 6; either way no open blocker/should and no concern of your own. Comment/doc/format-only fixes and declined nits need no new round.
- **held:** the lead held the change. Report what is still open and where the work is; no commit/push. Budget end is not approval, and neither is a nits-only round without one: that goes to [the lead](#the-lead-decides) too.
- **execution blocked:** review cannot complete validly. Report events path, relevant error text and coverage limits; no commit/push.

Report rounds, model, diff size before/after (including untracked), fixed and declined findings with reasons, validation and outcome. List first, under its own heading, every finding the reviewer graded blocker or should that you downgraded or declined, with both grades and your evidence; in a PR/MR, add those ids to the review line as `downgraded: S<ids>`. Reviews can take minutes: run in the background, retain the handle, wait for completion, and give short milestone updates.

When filing or updating a PR/MR on AGENTS.md's active host, include this exact line with actual values:

`Reviewed with review-fix-loop: <N> rounds with <model>. Verdict: <approved | not approved — open: S<ids>>[; downgraded: S<ids>]`
