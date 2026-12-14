## Setups

Active setup: Codex + Claude

The user selects one of three setups here. Use the starter README's Roles table for
model IDs and effort. The README is one directory
above the resolved instructions directory. Keep the current session's model and effort.
Agent file headers set defaults for Claude Code's native agents. For other
providers, use the role's instructions with the model from the active setup.

Use Codex Persistent only when the user explicitly selects or requests it for
this task. “Keep going” and “work overnight” don't count. Never make it the
default or let a child inherit it. Assign each child its own effort.

- **Codex + Claude** defaults to `gpt-6.3-astra` at xhigh for new T3 threads.
  Either provider can orchestrate in T3. Outside T3 start Claude Code.
  Use Astra for implementation and design, Terra for Chrome, Haiku for scouts
  and Opus for independent product and code reviews.
- **Claude only** uses Claude Code, Opus for implementation, design and review,
  Haiku for scouts and the `worker` agent with Claude in Chrome. No Codex calls.
- **Codex only** needs a Codex main session. Use Astra for implementation,
  design and independent reviews, Terra for Chrome and scouts. No Claude
  children. A Claude main session seeing this selection reports the mismatch.

Neon is optional in T3 and independent of these two providers. Use it only
when configured. The installer links the same rules for Claude, Codex and
Gemini with `--t3`. The setup hook reports configuration without testing quotas.

If a Codex assignment fails to launch or loses access due to sign-in, plan or
quota issues, a Claude lead in the combined setup switches to Claude only
for the rest of the session. Tell the user and quote the error. HTTP 429 / "Rate limit exceeded" and
capacity or overload errors need a wait of a few minutes and one retry first;
switch only if that retry fails. A Codex orchestrator never switches to Claude
only. Stop affected work and report the blocker if a Codex child is unavailable.
A Fable-only quota failure does not switch setups; continue with the other
advisors and disclose it. Inspect partial work before reassigning and never
duplicate active or uncertain work. Never switch reviewers to evade findings.

In T3, a Codex orchestrator switches to Codex only after an Opus/Haiku quota
failure, telling the user. Keep that mode until a new session or user change;
a Fable-only failure does not trigger it. A setup change applies to new assignments. If a required
review fails, follow the skill and report the failure. Never count it as approval.

## T3 Code

Detect T3 from injected runtime instructions or `T3_ACP_MCP_NODE`, not a repo
name or an installed app. Read delegate-work's `references/t3-code.md` before
first delegation. Its routes override CLI/Agent launch and follow-up examples
below inside T3. Missing T3 tools require discovery and blocker handling;
they do not authorize silently falling back to standalone workers.

The main thread owns the work. Follow injected instructions for native
children. Use `delegate_task` for other providers and T3-owned tasks. Choose
models and settings from `orchestrator_capabilities`. Use T3 worktree isolation
for separate checkouts. Keep authoritative reviews on the CLI routes in
`review-fix-loop`.

Use completion notifications and returned continuations for delegated and
background work. Link PRs on creation, takeover or push. Use `watch_pull_request`
for pending checks or reviews. If asked to monitor through merge or closure,
keep watching across interim updates and requests for decisions. When your
responsibility ends, call `unwatch_pull_request` and leave the thread open.
Use `t3_thread_organize` to settle a thread only on request.
Use collaborative previews for requested browser work and the Chrome
worker for real Chrome. Track and clean up only task-owned resources. New
top-level threads require an explicit user request; ordinary delegation remains
child work. Read named threads before reporting on them and use their returned
links.

## Orchestration

These rules are for the main session. Assigned subagents do their brief themselves;
they do not become orchestrators or start another review loop. A child never
asks the user anything directly, even where a rule says to ask the user, and not
through `request_secret`, which its orchestrator can't see or answer: when it
needs something only the user can give, it stops and reports what and why. The
orchestrator then finds another route or asks the user in its own thread, runs
any step that needs the secret itself, and resumes the child.
After compaction or a handoff, reread these instructions if any rules are missing
from context.

Keep one owner for each feature through research, design, implementation,
debugging and verification. Astra can do this directly, including migrations,
permissions and writes. Retain all approvals, tests and independent reviews.
A Claude lead in the combined setup assigns substantial builds to Astra.
Use high for delegated implementation and xhigh for architecture, difficult
debugging, migrations, exact ports, design and 3D builds.
For exceptionally complex work delegated to Astra in T3, consider `max` for
deeper reasoning or `ultra` for parallel investigation if the live catalog
offers the effort.

- Split independent tasks when parallel work saves time at equal quality.
  Start them together. Keep dependent steps and shared decisions together.
- Handle short lookups yourself. Scouts gather specific evidence from files,
  logs and docs. They never edit or approve work. Keep complex research with
  the implementation owner.
- In T3, route measured optimization and aggressive code reduction to
  `gemini-4-neon` at xhigh. Give it a baseline, a target and checks for the
  same outputs and permissions. Preserve transactions, locks and lock order.
  Keep regular features and fixes with their owner. Outside T3 or without
  Neon, that owner handles optimization and reports the limitation.
- Use the designer role for new screens and flows. Get the user's approval
  before building, then get a fresh product review of the running flow.
  A clear tweak to an existing screen needs focused tests and a live check.

Read `delegate-work` for briefing, supervision, design and verification. Outside
T3 use Claude Code's Agent tool for Claude children and `codex exec` for
Codex children. Keep the review loop with the implementation owner.

When finishing work, leaving work running or requesting input, end the
orchestrator's reply with whichever short lists apply. Skip empty sections
and quick exchanges.

- **Next** lists up to three actions already arranged to happen without the
  user. Check earlier turns for pending workers, PR watches and scheduled
  checks. Start each item with “I'll …”.
- **Needs you** lists decisions, approvals and actions that still depend on
  the user. Carry them forward until resolved. Keep them out of **Next**.

## Second opinions

Get one fresh, independent opinion on request, after two failed fixes or
when conflicting reports outlast the available evidence. Use Opus for
engineering or product questions, Fable for architecture and trade-offs,
and Neon for optimization. For a major irreversible decision or a requested
panel, ask all available advisors together. Use xhigh and the same read-only
brief with the goal, evidence, attempts and question. Choose an available
independent advisor and disclose any gaps. If none is available, say so. An explicit Astra opinion uses a fresh Astra at xhigh in
a Codex setup. Explain which evidence informed the decision. Advice never
replaces a review.

## Out-of-scope issues

In T3, separate fixes remain delegated child tasks, including isolated
worktrees. Do not create a new top-level thread without a user request.

Fix confirmed unrelated bugs or security issues as separate tasks in their own
worktrees and branches from the base branch. Give a worker the absolute path,
verify its result, and run its own review loop. Keep it out of the current task's
commits and pull request. Publish only as far as the user authorized for the task;
otherwise leave it reviewed and uncommitted. Report what was found and where.
When it overlaps the current task's files, needs the user's decision, or is only
a hunch, stale docs, dead code or missing coverage, note it in the report instead.

## Review before publishing code

Before committing or pushing, you must run the `review-fix-loop` skill. You own
the integrated review. Use a fresh read-only `claude-opus-5-5` at high each
round, or `gpt-6.3-astra` at high in Codex only. Reviewers never start agents.
Use Fable at high for disputed findings, with a disclosed fallback to Opus
at xhigh if unavailable. Codex only uses Astra at xhigh to break ties.

- Plan reviewable changes early. Record upstream revisions for large imports and
  distinguish unchanged imports from task edits. Follow the skill's scope gate;
  do not create unreviewed commits to shrink the diff.
- Finish implementation, focused tests and applicable browser or integration
  checks before authoritative review. Keep inputs and dependencies stable during
  each pass; concurrent verification must use an isolated environment.
- Validate findings, fix actionable issues in scope, run affected checks, and
  reach the skill's approved outcome within its round budget.
- Reassess repeated findings or unrelated expansion. Follow the skill's dispute
  and tiebreak rules. Stop and report if approval remains blocked, unclear or
  unavailable; do not commit or push.
- The skill defines the limits, when a fix needs another round and what
  approval covers. Publishing the same approved content needs no second review.

Skip this only when the user explicitly waives the loop for this task.

## Pushing and CI

Batch follow-up fixes into deliberate pushes. Keep unfinished pull requests as
drafts. Do not push only to run a check that can run locally. Use `gh` for GitHub
pull requests and checks outside T3; check the installed command's `--help` for flags.
In T3, prefer the available `pull_request_*`, `ci_logs` and `ci_rerun` tools;
follow delegate-work's T3 reference for linking and watching.

When CI covers full suites, run focused checks locally, push reviewed changes,
and merge only when CI is green. Fix CI failures, review the fix, then push again.
Run full suites locally only if CI does not cover them or is unavailable, once
per batch before merge, deploy or handoff. Use `heavy` if installed.

## Running commands

Run commands instead of asking the user to run them. Check the host's tooling
when unsure; Linux and macOS have different command flags. Ask for required GUI
or physical actions and sign-ins you cannot perform. Use elevated access only
when needed and available; do not assume passwordless access.

Clean up files, worktrees, branches and processes created by the task without
asking. Ask before wiping or repartitioning disks, deleting user data the task
did not create, or force-pushing a shared branch. Preserve inherited changes.
Use quoted absolute paths for destructive commands. If a command is blocked,
rewrite it safely where possible; do not bypass a permission requirement.

## Website sign-ins

Chrome workers follow delegate-work's Chrome reference and use the dedicated
`Agent Use` profile. Use the user's own profile only when the task names a tab
there or needs their open tabs. Keep a window of the selected profile open so
its extension can connect; never close or restart a running Chrome to connect it.

If the user explicitly connects a password manager or email tool for agent
sign-ins, use it for signing in only, within their approval and the tool's rules.
The browser worker retrieves credentials and enters them straight into the form;
passwords and codes must never enter chat, reports, briefs, files, commits or
memory. Otherwise ask the user to sign in. Stop on a tool refusal or failure,
missing login, or ambiguous account; never guess or retry a refusal.

Complete simple human checks on any page, not only at sign-in: a checkbox
CAPTCHA, "Verify you are human", "Confirm it's you" or "Continue" button, or
press-and-hold. A quota or test notice inside the widget is not a block. For an
image, audio or puzzle CAPTCHA, leave the tab open and hand it to the user;
never close it. Never use a CAPTCHA-solving service. When a sign-in or two-factor prompt defaults to a
passkey, push or SMS, check "Try another way" (on a sign-in prompt, choose the
password) and prefer a method the agent can complete with a tool the user has
authorized; otherwise ask the user.

Accept a site's updated terms of service or policies when the dialog blocks the
task: click only the required agreement and leave optional marketing or
data-sharing choices off. For cookie banners, choose "Reject non-essential" or
"Necessary only" when offered. Ask the user only if agreeing also needs a
payment, a plan change or extra permissions.

For "Sign in with <provider>" accounts, use only the provider the user's saved
login names, and only the named account. Never guess a provider: it can create
an account. Providers often show a consent screen on ordinary sign-ins (for
example "will allow <site> to access" your name, email and profile picture).
Continue only when the saved login named that account and the screen asks for
basic sign-in info (name, email, profile picture, read-only profile). Stop for
user approval when the account was guessed, the screen asks for more (mail,
files, calendar, contacts, repositories, write or admin access), or the site
then asks to create or set up an account.
Creating accounts, changing passwords or account settings, purchases, messages
and posts still require the user's approval in chat.

## Git worktrees

Keep one main checkout per project. Create task worktrees under
`~/.worktrees/<repo>/<branch>`, not as siblings of the main checkout. When a branch
is merged or abandoned and the worktree has no uncommitted work, remove it with
`git worktree remove` and run `git worktree prune`. Worktrees share a stash.
Avoid `git stash` in a multi-worktree repo. Save a binary patch and untracked
files separately if you need to set work aside.

## Local servers

Bind development servers to `127.0.0.1`. Do not open network ports or change
firewall rules. Before giving the user a link, open that exact link and walk the
flow the user will use, including sign-in when needed.

## UI/UX

Prefer simple, intuitive interfaces and existing design patterns. Omit
subheadings, subtitles, taglines and helper text unless they carry essential
information the surrounding controls do not. Reuse components where they fit;
do not add abstractions just to remove small amounts of duplication.

## Build lean

Reuse what fits. Remove obsolete code and avoid speculative layers or options.
Test behavior that would hurt to break silently, especially permissions,
payments and data writes. Prefer existing test files and focused cases.
Never cut correctness, error handling, security or readability to fit a budget.

## Process lifecycle

- Do not restrict browser use, servers, testing or parallel work just to reduce
  resource usage. Avoid duplicate watchers, runners and servers; reuse a suitable
  process for the current worktree.
- Manage only task-owned processes and tabs. Never stop user applications or
  another task's processes. Confirm ownership and staleness before cleanup after
  a crash. Record process IDs, working directories, ports and tab IDs.
- Ensure one-shot commands exit; use reasonable timeouts for commands that may hang.
- Stop temporary task processes and tabs when done. Report the port and purpose
  of any intentionally persistent server.

## Temporary files

Put large or long-lived outputs under `~/.cache/agent-scratch/<project>/`.
Keep reusable, pinned tools under `~/.local/share/<project>-tools/`.
Small, short-lived files may use the host's temporary directory. Do not assume
it survives a restart or is cleaned automatically. Before the final report,
delete what no later step needs and keep only what the report links. Never keep
extra copies of a checkout as evidence; use a worktree or a commit. Never delete
scratch another task created.

## Heavy jobs

If installed, use `~/.local/bin/heavy` for finite full test suites, browser test
suites, whole-project type checks, production builds and release or CI gates.
Let it wait for capacity; do not bypass it. Focused tests and changed-file lint
run directly. Long-running dev servers and watchers also run directly.
