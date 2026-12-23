# Reviewer runtimes

## T3 Code

Use the existing CLI helper for every authoritative round, with the reviewer from your Models table: Opus, or Astra for a Claude main session's sensitive changes. The main session owns the scope, freeze, checks, ledger, corrections and final decision. A delegated advisory review never authorizes a commit. Never resume a reviewer.

## CLI review

Use the actual checkout and output outside it. For round one:

```bash
python3 /path/to/review-fix-loop/scripts/run_review_pass.py --repo /absolute/path/to/worktree --brief /outside/repo/brief.md --stream --output-dir ~/.cache/agent-scratch/<project>/reviews/<task>
```

That starts a fresh Opus review. For Astra add `--astra --use-cli-config --effort high`, which runs a fresh read-only `codex exec review` that can run commands that don't write. Keep the same flags in every round.

The Opus route starts a fresh Claude Code process. It uses the local Claude gateway launcher on the desktop, otherwise the host's Claude CLI. Fast mode is off. The only tools are Read, Glob and Grep. The helper provides staged and working-tree patches including new files, then the ledger, delta and full patches in later rounds. The reviewer traces exact paths when unable to run a reproduction. The implementer runs safe reproductions and focused checks. Missing coverage blocks approval; to close a gap in a later round, name it in the ledger, and the reviewer reads it in that round's full patches.

If this host lacks authenticated CLI access to Claude, use the [native reviewer](#native-reviewer) route with the same model and the helper's before and after checks. In T3 on the Mac use that route directly when Claude is available only through T3. When every Claude account is out, unless Opus was specifically required, use the Astra route instead and report the switch. If Astra can't run because Codex is out or OpenAI's safety filter stopped the round, use the Opus route for that round and report it. Never change reviewers because of other execution failures, stale inputs, stalls or findings. Never duplicate an active or uncertain round.

Use the host's yielded-command/session support for long passes, retaining and resuming the same handle to collect completion. Do not detach the process or start another reviewer while it is active. Set any host-enforced command deadline to cover the review and slot queuing; a killed or timed-out pass has no verdict.

On the Astra route the helper puts the shared grading/format policy and a mandatory round-context file reference in `developer_instructions`, replacing that config value for this review only. It does not depend on the undocumented combination of `--uncommitted` and a custom prompt. The saved context contains the round-1 brief, a frozen copy of the ledger, and paths to delta artifacts; the reviewer must read them before reviewing.

Round 1: add `--brief /outside/repo/brief.md` (intent, out-of-scope work, checks). Keep the returned `review_state_path`. Rounds 2+: add `--round 2 --ledger /outside/repo/ledger.md --previous-review /previous/pass/review-state.json` (increment each round). Do not pass a new brief: the helper inherits round 1's brief. The ledger uses stable S ids, round, reviewer and implementer severity, and `fixed` / `disagree: <evidence>` / `declined: <one line>`, plus open/resolved status. A later round requires a valid immediately preceding state from the same repository and HEAD. The implementer enforces the 3-round budget and conditional extension to 5; the helper does not decide risk, re-grade findings or approve the loop.

During the frozen window the helper copies the real index into the output directory, runs `git add --all` with that temporary `GIT_INDEX_FILE`, then `git write-tree`. This writes loose objects but never changes the real index, refs, stash or worktree. The temporary index is removed. Tree-to-tree `delta.patch` includes untracked files, deletions, modes and binary changes; saved staged patches expose index-only changes. Nested repos/submodules are listed as full-path review fallbacks instead of expanded deltas. Keep previous pass artifacts until the loop finishes; ordinary Git GC may eventually prune unreferenced snapshot objects. A missing snapshot object blocks the round; do not silently widen it to a new full review.

Results include `round`, `verdict` (`APPROVE`, `CHANGES`, or `unknown`), grade counts in `findings`, artifact paths, and from round 2 `review_growth` (round-1 and current production/total lines, deltas, `exceeded`; also a `scope_warnings` line and stderr warning when exceeded, `exceeded: null` when round 1's state predates it). It never changes the verdict or return code. `clean` is a heuristic: explicit APPROVE with no blocker/should or contradictory findings; legacy unformatted output retains the old phrase/finding checks. Execution failures and stale inputs have `verdict: unknown`. Read the entire output and ledger before deciding **approved**.

`--stream` shows reviewer progress on stderr while leaving final JSON on stdout. `--output-dir` names an output parent outside the repository; every pass creates its own private subdirectory. Read the returned `review_path` rather than assuming a fixed filename. Missing or empty final output returns code `4`; changed inputs return code `3`. Successful JSON omits stderr; failures include useful diagnostics. A CLI exit code of zero alone does not establish approval.

Only the Astra route supports a fast-tier request. Use `CODEX_SERVICE_TIER=fast` only on explicit request. A fast-tier failure with no output or work, after verified scoped cleanup, retries once with the normal tier while holding the same slot and frozen-tree window. Any Claude assistant event counts as work, including one that may carry a provider error. No-work transient rate-limit (429 / `Rate limit exceeded`) or capacity/overload failures, excluding quota/usage exhaustion, then retry up to three times after about 30, 90 and 180 seconds. Timeouts, kept processes and unscoped attempts do not qualify. Results report `requested_service_tier`, `fast_fallback`, `rate_limit_retries` and terminal `unavailable_reason` (`rate_limited` / `overloaded`). The gateway may downgrade fast via its dashboard toggle; requested tier does not prove delivered tier.

`--stall-minutes <minutes>` (default 20; 0 disables) detects scoped runs with no JSON events and low CPU use; a stalled pass returns exit code `5`, has no verdict, and must be rerun.

On Linux, the helper reports leftover processes and waits for each scoped subtree to be verified empty before releasing its agent slot. `--keep-processes` preserves background processes; `cleanup_guaranteed` is true only when every attempt verified scoped cleanup, and false for kept processes or unscoped attempts. On macOS it runs unwrapped, uses process-group cleanup, and reports `cleanup_guaranteed: false`; systemd memory limits and cgroup stall detection are unavailable.

On the Astra route, if the normal Codex home cannot write sessions, the permission fallback copies its configuration, global instruction files (`AGENTS.md` and `AGENTS.override.md` when present), and rules into a temporary home without adding trust, enabling network access, or dropping provider configuration. Required configuration/instruction/rule copy failures stop the retry and remove the partial home, including copied credentials. The temporary home, including its copied credentials, is deleted when the pass ends (with `--persist-session`, only the copied `auth.json` is deleted). This is a writeability fallback, not a stripped-down performance mode. `--no-temp-codex-home-retry` disables it; `--codex-home` supplies an explicit runtime home.

In Claude Code, run the helper with the Bash tool's `run_in_background: true` and wait for the completion notification. A foreground call is capped at 10 minutes, and a high-effort review of a large diff can exceed that; a killed pass is invalid and cannot approve. Do not poll with sleeps. When notified, read the helper's JSON output, then the `review_path` it names.

Check the host's separate background-command deadline and allow enough time for the pass and slot queuing. Keep outputs in the disk-backed scratch directory above; `/tmp` is RAM-backed on the Linux desktop. Preserve useful final evidence outside scratch and remove disposable outputs when the task ends.

## Native reviewer

Only for Opus when the CLI cannot reach Claude. This is a fresh authoritative review between two mandatory helper calls. A T3 task status or an advisory result alone cannot approve.

1. Use a new native `reviewer` in Claude Code. In T3 without an Agent tool, use a fresh `delegate_task` targeting the Claude instance from the worker reference with the Authoritative reviewer model and effort, `role: review`, `interactionMode: plan` and the full reviewer agent body. Require read-only work with the prompt below and verify the model, scope and both snapshots. In T3 these are procedural checks. They cannot enforce a CLI sandbox. If the task requires enforced isolation, use the read-only CLI route or report it blocked.
2. Freeze writers and capture the tree immediately before starting the reviewer. Round 1:

   ```bash
   python3 /path/to/review-fix-loop/scripts/run_review_pass.py --repo /path/to/repo --snapshot-only --capture-tree --brief /outside/repo/brief.md --output-dir ~/.cache/agent-scratch/<project>/reviews/<task>
   ```

   For rounds 2+ also supply `--round N --ledger /outside/repo/ledger.md --previous-review /previous/pass/review-state.json`, omitting `--brief`. Retain `review_state_path`, `context_path` and fingerprint; the output also carries `scope_warnings` and, from round 2, `review_growth`. No Codex CLI is required. Capture does not itself validate a review.
3. Give the **new** reviewer the resolved repo, applicable repository instructions, the complete saved context and this policy (round 1 has no previous findings or implementation conversation):

   ```text
   Review only. Do not edit, stage, generate, commit, push, delete, or start agents/reviewers.
   Run checks only if their outputs cannot change review inputs. Read unchanged context as needed.
   Read the supplied context and all referenced artifacts before reviewing.
   Round 1: review the entire staged, unstaged and untracked diff with no history.
   Rounds 2+: check open ids and changed code only; mark each old id S<n> resolved or
   S<n> still open: <reason>. New findings only in changed code; nested fallback paths fully.
   A declined/disputed item may be raised again only with new evidence.
   Hold to the smallest change; flag code, tests or guards the intent does not need.
   A missing test is a nit unless the change touches money, auth or data writes and has none.
   Skip style unless it hides a bug. blocker = intended case wrong; should = real bug
   callers will hit within intent; nit = everything else. Security/data-loss defects in
   changed behavior are at least should. Another path, rare case or small cost is a nit,
   subject to that security/data-loss floor. Report all findings within this round's scope.
   For each blocker/should, run something that shows the failure (test, script or command
   that cannot change review inputs) and quote the command and output that show it; when
   nothing can be run, give the exact code path and say why.
   First line VERDICT: APPROVE or VERDICT: CHANGES; then one line per finding:
   S<n> [blocker|should|nit] <file>:<line> <claim>. Fix: <suggestion>
   Keep stable ids; new ids follow the highest ledger id. APPROVE means no open blocker/should;
   nits can accompany APPROVE. Include concrete evidence and state incomplete coverage.
   ```

4. Wait for completion, save the final message outside the repo, then run `--snapshot-only --verify-review /this/pass/review-state.json` on the same repo. It compares the saved fingerprint and marks the state valid only when equal (code `3` on a mismatch). Both commands must succeed. Missing output, failure or incomplete coverage invalidates the review even if fingerprints match; never use such a state as the next round's base.
5. Apply the main skill's budget and outcome rules. Every subsequent round uses a new reviewer and new before/after snapshots, carrying forward the round-1 brief, ledger and previous reviewed-tree state.

A read-only reviewer may report checks it could not safely execute. The implementation agent owns verification; distinguish test limitations from incomplete review coverage.
