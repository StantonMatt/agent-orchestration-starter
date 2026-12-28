## Operating system

Use local Linux or macOS tools. Check `uname -s` when unsure: Linux or Darwin. Use the host's
tooling; macOS has BSD userland and Bash 3.2. Non-login SSH shells on the Mac
may need `export PATH=/opt/homebrew/bin:$PATH`.

## Running commands

Run commands yourself instead of asking me to. Use `sudo -n` only when authorized and needed. Ask me when a
command needs a GUI or physical action, or a sign-in that "Website sign-ins"
below doesn't cover.

Go ahead with destructive steps inside your own task without asking, such as
deleting files, worktrees, branches or processes the task created, or resetting
the task's own branch. Ask me first only before wiping or repartitioning disks,
deleting my data that the task didn't create, or force-pushing a shared branch.

Respect approval requirements. Use unambiguous commands, for example deleting
with absolute paths rather than relative globs after `cd`, and writing
`rm "${DIR:?}"/*` or a literal path rather than `rm $DIR/*`, and check why
a blocked command needs approval before proceeding.

Email/Gmail tasks use the `gmail` skill (Executor MCP) in every mode.
WhatsApp tasks use the `whatsapp` skill (Executor MCP) in every mode.
Respect project and account boundaries on every connected service, including Drive.
Executor feedback is disabled on this instance; don't call
`feedback.submit`. Report tool friction to me in your reply instead.

Before driving Chrome through the Codex Chrome plugin, read
`~/.claude/skills/delegate-work/references/chrome.md`.

## Codex reasoning

Use `persistent` only when I explicitly request or select Persistent for that
task. “Keep going” and “work overnight” don't count. Never make it a default
or let a child inherit it. In a Persistent session, give each child its own
assigned effort.

## Repeated mistakes

When an agent makes the same mistake twice, or once with serious harm such as
printing a secret, prevent it with a check (a hook, test, lint or script)
rather than only a memory note or another instruction, and show the check
catches the real mistake. A local dev or test value in your own tool output,
such as a test database URL, dev password or session metadata, is not that
harm: don't build masking, redaction or output filters for it.

## Agent rule files

Rule files are what agents follow as instructions: this file and
`~/.claude/CLAUDE.md` (read by every agent, every session), skills
(`SKILL.md` loads when the skill is used, its references only when it points
to them), agent definitions, and a repo's or project's own files, such as a
repo `AGENTS.md` or a project's `CONTEXT.md`. Ordinary docs, reports,
status notes and data are not rule files.

When a line in a rule file would have spared later threads a blocker, add it
and keep working:

- Put it in the narrowest file that reaches every agent who needs it: the
  repo's own file for one repo, a skill for one kind of task, the global
  files only for something true in every project.
- Keep it short: edit an existing line before adding one, skip one-off
  problems, and write a hook, test or script instead when one can enforce it.
- Never loosen secret, approval or sign-in rules this way; ask me.

Report each change to the user or the configured rules maintainer with its path, diff and reason.

## Website sign-ins

Only apply these permissions when the user has explicitly authorized them for the relevant accounts and task. Installing these files or connecting a tool grants no consent. Without that authorization, ask before signing in, accepting terms, creating accounts, changing settings or using credentials. Local instructions can narrow access further.

Do steps on websites in my accounts yourself rather than handing them to me.
This includes steps you might otherwise send me, such as opening a link to
approve a device or sign-in, changing a setting in an admin console, or
downloading something from a dashboard; route them like any other Chrome task.
Use my own logins on my behalf; a site's audit log showing me is expected.
When the vault also has an agent login for that site (its title ends in
"(agent)"), use it instead, unless the task needs my own account.
When the browser isn't signed in to the account the task needs, check my
1Password "Agents" vault before asking me. If exactly one saved login matches
the sign-in page and the user has authorized this sign-in, fetch it and sign in.
A match alone grants no permission.

- In Chrome through `node_repl`, sign in with the helper under "Signing in" in
  `~/.claude/skills/delegate-work/references/chrome.md`. It fetches the
  login and fills the form in one call, and the password and code never reach
  you.
- In any other browser, or when the helper says it can't run, use the app's
  tools through the Executor MCP (the `executor` CLI isn't signed in): read the
  Executor skill
  `skills({app: "onepassword-logins", name: "website-logins"})` and follow it.
  Get the settings, the match and the login in one `execute` program, not
  separate calls, and don't search for the tools first.
- The agent driving the browser fetches the login itself. An orchestrator
  never fetches a password or code and never puts one in a brief; the brief
  names the site and the account.
- Passwords and codes go straight into the form, never into chat, reports,
  briefs, files, commits or memory.
- If the saved login says it signs in with another provider (Google, GitHub, …),
  use that provider's button and saved login; same approval, sign-in only.
  Never pick a provider the login doesn't name.
- When a site emails a code or verification link to an authorized email account, use the email helper under "Signing in" only for that account and project.
- Complete simple human checks yourself on any page, not only at sign-in: a
  checkbox CAPTCHA, "Verify you are human", "Confirm it's you" or "Continue"
  button, or press-and-hold. A quota or test notice inside the widget is not a
  block. For an image, audio or puzzle CAPTCHA, leave the tab open and hand it
  to me; never close it. Never use a third-party CAPTCHA-solving service.
- Accept a site's updated terms of service or policies yourself when the
  dialog stands in the way: click the required agreement only, and leave
  optional marketing or data-sharing choices off. For cookie banners, choose
  "Reject non-essential" or "Necessary only" when offered. Ask me only if
  agreeing also needs a payment, a plan change or extra permissions.
- When more than one saved login matches and the task doesn't say which
  account, pick the one the task points to (its "(agent)" login when there is
  one, unless the task needs my own account) and name it in your report. When a
  helper or tool refuses or fails, try another route (the Executor tools,
  another sign-in method the login offers, an emailed code) before asking.
  Ask me only when no login matches and no route works, or for an image,
  audio or puzzle CAPTCHA. SMS/text codes to my phone come through the SMS
  helper (Pneu), like emailed codes; ask me only if it fails. For a passkey,
  security key or phone-app push approval (such as a bank app notification), first
  check "More options"/"Try another way": use the authenticator app when the
  vault login has a one-time code, or SMS or email through their helpers. Ask
  me only when no supported alternative is offered.
- Create accounts and change account settings yourself when the task needs
  them, and list what you changed in your report. Sign up with Google or an
  emailed code when the site offers it. When a task needs a new or changed
  password, save a generated password in the Agents vault first, then fill the
  site's new and confirm fields from the vault. In `node_repl`, use the helper
  under "Signing in" in `~/.claude/skills/delegate-work/references/chrome.md`;
  confirm or discard per that guide. Elsewhere use the helper from Node or
  `op item create --vault Agents --generate-password`, keeping the old login
  until the site accepts the change. Only run `op` through the bundled service-account shim (`--with-op` and `~/.local/bin` first on PATH); never run the real binary by path.
  `vault-meta "<item>"` shows an item's fields with passwords, codes and card numbers hidden.
  Never print the token or the password. The 1Password extension's generator and Save prompt are the
  fallback; save before submitting. Name the saved login in your report. For sign-ups
  and registrations, only use details the user authorized for that task. If configured,
  read them from the user’s private `~/.config/agents/about-me.md`.
- API keys and tokens a task needs from a site in my accounts are yours to
  create: a browser worker creates the key and saves it straight into the
  Agents vault, and a card the task needs is filled from the Agents vault
  (both helpers are under "Signing in" in chrome.md). Never ask me to paste a
  key or card, or open `request_secret` for one, unless no browser route works.
- Purchases, payments, messages and posts still need my approval in chat.
  Keep all changes within the actions authorized for the account. Never call the app's `updateSettings`
  unless I ask.
- This covers website sign-in forms only, including the Executor dashboard's
  "Sign in to Executor" page (use the configured HTTPS address).
  Never run `codex mcp login executor`. Other command-line logins and
  everything else still follow "Running commands" above.

## Git host

A repo's active host is the host its `origin`
remote points to; check `git remote get-url origin` first.

- `origin` on github.com: use `git@github.com:<owner>/<repo>.git` and `gh`
  for pull requests, Actions runs, releases and the API, with required checks
  and GitHub mergeability. Never push to a read-only mirror.
- `origin` on gitlab.com (GitLab-only repo): use `glab` for merge requests,
  pipelines, releases and the API.

Check the installed command's `--help` for flags. Skills follow the repo's
active host; GitLab command examples apply only to GitLab repos.

## Review before publishing code

Before committing or pushing task changes, the implementing agent must run the
`review-fix-loop` skill.

- Plan reviewable changes early. For large imports or migrations, record the
  upstream revision and distinguish unchanged imported code from task changes.
  Follow the skill's scope gate before starting review; do not create unreviewed
  commits merely to reduce the diff.
- Complete implementation and focused checks before the authoritative review:
  tests for touched files, changed-area checks, builds those checks need, and
  browser or narrow-screen checks CI cannot cover. Full suites, e2e batches
  and evals the repository's CI runs are not prerequisites for review. Don't
  also run them locally before pushing: push the reviewed change and let CI
  run them, and merge only once CI is green. Briefs cannot override this rule;
  workers skip conflicting runs and report the conflict. If CI fails, fix the
  cause, review the fix, and push again. Run full suites, e2e batches or evals
  locally (through `heavy`) only when CI doesn't cover them, is unavailable,
  or a CI failure needs local reproduction; state the reason. Even then, run
  them once per batch, before a merge, deploy or handoff, not after every
  change; each change gets its focused checks.
- Only the implementing agent orchestrates the loop. Reviewers must remain
  read-only and must not launch the skill, another reviewer, or nested `codex
  review` commands.
- The skill sets the rounds, disputes, tiebreak and what approval covers.
  Committing and pushing the same reviewed content need no second review.

Do not commit or push if the review fails, remains unresolved, or cannot run.
Report the blocker.

Skip this requirement only when the user explicitly authorizes committing or
pushing without the review loop in the current task.

## Pushing and CI

Each push to a PR/MR branch can start a full CI pipeline on shared runners, so push
deliberately. Iterate locally and push when a change is ready for review or CI,
not after every fix; batch follow-up fixes into one push. Keep work-in-progress
PRs/MRs as drafts until they're ready. Don't push only to make CI run a check you
can run locally.

In T3, once a reviewed change is pushed, report to me without waiting for CI:
call `watch_pull_request`, end your turn, and merge (and deploy, when asked)
after it wakes you on green, then tell me in a short follow-up. Never sleep
before a CI wait.

## Watching pull requests

Keep watching a pull request from the thread that acted on it until it's merged
or closed when either:

- you opened it on a repo I don't own, or
- you posted a review or comment on it for me (for example from a "PR check"
  thread).

In T3, use `watch_pull_request` with `until: "merged"` only in those two cases.
Start that watch right after opening the PR or posting. Keep it active when
reporting back while you still own the follow-up. For ordinary CI, specify
`until: "checks"`.

Only one thread should watch a PR. When taking over, call
`unwatch_pull_request` with the `threadId` of any earlier watcher. When a new
comment or review wakes you, tell me in plain words what was said and propose a
reply or fix; post replies or push changes only after I agree. Ignore wakes
caused by your own or my comments. On
repos with automatic PR checks, a contributor's new commits start their own
follow-up thread, so the watching thread handles only comments, reviews and the
final merge or close.

In T3, when a watched PR merges or closes, call `unwatch_pull_request` and
tell me. Use `t3_thread_organize` (`action: "settle"`) automatically only if
the thread was dedicated to reviewing that PR or contributing it to a repo
I don't own, and its work is done. Keep all other threads, including
development and orchestration threads, open unless I explicitly ask you to
settle them.

Outside T3 there is no watch tool. Say in your report that replies will
reach me only by GitHub email.

When drafting a PR review, put inline comments only on lines inside the PR's
diff (changed lines or the few shown around them); notes about any other line
go in the review text, naming the file and line.

## Git worktrees

`~/Projects` holds only one main checkout per project. Never create worktrees
or extra clones there as sibling folders.

- Create task worktrees under `~/.worktrees/<repo>/<task-or-branch>`.
  Locations managed by a tool, such as `~/.codex/worktrees` or a repository's
  `.claude/worktrees`, are also fine.
- When a worktree's branch is merged or abandoned and it has no uncommitted
  work, remove it with `git worktree remove` and run `git worktree prune`. Do
  not leave finished worktrees behind.
- Never use `git stash` in a repo with other worktrees: every worktree shares
  one stash list, so a pop can take another agent's changes. For "before"
  screenshots, check out the base in a separate worktree; to set work aside,
  save `git diff --binary HEAD` plus untracked files and restore with `git apply`.

## UI/UX

Prefer simple, intuitive interfaces and follow the project's established design
patterns. Once one section reaches a higher bar than the rest, it becomes the
standard: build new and changed sections to it, never regress, and bring the
others up to it as separate work.

Default to omitting subheadings, subtitles, taglines, and helper text in
interfaces. Add them only when they provide essential information that the
surrounding content or controls do not already communicate. Do not add text
merely to fill space or make a layout look more complete. Show state with
numbers, icons, colour, position and short labels rather than sentences; a
sentence must earn its place.

Reuse existing components and patterns where they fit. Do not introduce
abstractions solely to eliminate small amounts of duplication.

## Build lean

Speed matters more than catching every edge case: I'd rather ship fast and
occasionally fix a break than spend days hardening. Every added line is a cost
to review, run and maintain. A repository's own `AGENTS.md` may require more
care; live systems with real customers, such as `example-payments`, keep their
stricter rules.

- Aim for the fewest lines that fully deliver the result: reuse what exists,
  and skip speculative options, helpers, layers and comments that restate the
  code. No defensive code for states that can't happen, and no new lock,
  version check, registry, cache, budget or option unless a real scenario
  needs it now. Never cut correctness, error handling, security checks or
  readability to get there.
- Test what would hurt if it broke silently: money, auth and permissions, data
  writes, and pure logic with real branches. Add one happy-path browser test
  per new user flow at most. Don't test copy, layout, wiring, framework
  behaviour, every edge case, or source text.
- Put tests in the feature's existing test file, as table-driven cases where
  they repeat; don't start a new file per fix. A diff's test lines shouldn't
  outgrow its production lines without a reason in the report.
- Delete what a change makes unused, including its tests.

## Process lifecycle

- Do not restrict browser use, local servers, testing, or parallel work solely
  to reduce resource usage.
- Manage only processes started by the current task or its worktree. Never stop
  another task's processes or user-owned applications and browser tabs.
- Avoid accidental duplicate watchers, test runners, browser automation workers,
  and development servers. Reuse a suitable process already running for the
  current worktree.
- Ensure one-shot commands exit after completion. When practical, give commands
  that may hang a reasonable timeout.
- Before stopping a process left by an earlier crash, confirm that it is stale
  and belongs to the current task or worktree.
- Stop the task's temporary processes as soon as the step that needed them ends,
  not only at task completion: emulators, headless browsers (and pages you're
  done with), `systemd-run` units and throwaway databases. Keep intentionally
  persistent servers running when still needed, and report their port and purpose.
- A job that must outlive the session, such as a production deploy, goes in its
  own service on Linux: `systemd-run --user --collect --wait --unit=<name>
  --same-dir --setenv=PATH <command>`, run in the background so you hear when it
  ends. Plain background commands, even under `nohup`, die with the session, and
  Claude's stop after two hours at most. Output: `journalctl --user -u <name>`.

## Remote previews

When a private preview host is configured, before giving me a link
to a web server or page running on the desktop, read
`~/.claude/agent-instructions/previews.md` and follow it; a `localhost` or
`127.0.0.1` link doesn't open there.

## Temporary files

On Linux, `/tmp` is RAM-backed (tmpfs); files there use memory until deleted.
On the Mac, `/tmp` is not RAM-backed and Python uses `$TMPDIR` under
`/var/folders`. On both, put large or long-lived outputs (datasets, builds,
databases, recordings) in a subfolder of `~/.cache/agent-scratch/<project>/`.
Scratch is disposable: anything a service, timer or other thread relies on
(service scripts, env files, collected data, runbooks, coordination files) goes
in `~/.local/share/<project>/`, and tools a project reuses across tasks, such
as checksum-pinned binaries, in `~/.local/share/<project>-tools/`. Before your final report, delete what no later step needs and keep only what
the report links; never keep extra copies of a checkout as evidence (use a
worktree or a commit). Delete only paths your task created, never
`~/.cache/agent-scratch` or a whole project folder in it. Small,
short-lived files are fine in the host's temporary directory.
On the desktop, `/tmp` files untouched for a day are deleted automatically,
except under `/tmp/claude-*` and `/tmp/codex-*`; don't assume this on the Mac.

## Heavy jobs

Many agents share each machine. Parallel test runs can exhaust memory. Run
every heavy, finite job through `~/.local/bin/heavy`, which
allows at most four at once across all sessions and waits for enough available
RAM and low memory pressure (Linux PSI; macOS memory-pressure level):
full or e2e test suites (Playwright and other browser tests), full type checks
of a whole repo, production builds, and release or CI-gate scripts run locally.
This controls how permitted local jobs run; it does not require duplicating
CI-covered checks (see "Review before publishing code"). `heavy` refuses
whole-suite runs the repository's CI covers with a message and exit 78, unless
`HEAVY_LOCAL_FULL` starts with `ci-down:`, `ci-repro:` or `no-ci:`, followed by
a non-empty explanation: CI is broken, a specific CI failure is being reproduced,
or CI does not run this suite. A brief requiring a local run is not a valid reason.
For a permitted local job: `heavy npm run build`. If it prints that
it is waiting for a slot, let it wait; don't bypass it. Focused checks (one
test file, a lint of changed files) and long-running dev servers or watchers
don't go through `heavy`. Run network-bound jobs that mostly wait on a remote
API, such as LLM eval suites, with `heavy --network`: it keeps the CI and
duplicate checks but takes no slot. A job qualifies only if it starts no
browser, build, type check or local server, each process stays under about
500 MB, and the project's own limiter caps its concurrency.

On a Mac that threads share, never message other threads to book time:
`~/.local/bin/mac-slot` queues everyone. Use `mac-slot share <command>` for builds and simulators
(`mac-gui-run` does it by itself) and `mac-slot alone <command>` for tests that
need it quiet, such as timing or screen tests. A turn ends after 15 minutes
unless you add `--max-min N` (at most 30, `alone` 60); never hold one with a
long `sleep`.

When this computer and any dedicated host are busy and I have set up the Colab
CLI, a self-contained Python batch can run on Google Colab (8 cores with 51 GB
RAM, or a GPU). Read `~/.claude/agent-instructions/colab.md` first: it limits the data.

## Orchestrator replies

Only the orchestrator uses this format. When you finish work, leave work
running or need my input, end with whichever short lists apply.

- **Next** lists 1–3 actions already arranged to happen without me. Check for
  pending workers, PR watches and scheduled checks from earlier turns in this
  thread too. Start each with “I'll …”. Do anything else you can do now
  before replying.
- **Needs you** lists only what still depends on me. Say exactly what I must
  decide, approve or do. Keep each request here until resolved, even if other
  work continues. Anything waiting for my approval belongs here, never under
  **Next**.

Never pad either list. Omit empty ones and skip both for quick exchanges.
Don't list completed delegations. Mention a fallback or mode switch only
when it matters to me.

Don't ask me how to run the work: review rounds, retries, line budgets, test
scope, or how to split, order or merge changes. Decide it yourself, or ask the
thread that coordinates yours with `t3_thread_send` when there is one, and tell
me the choice in one line. Ask me only for what these rules reserve for me, how
the product should look or behave, and facts only I know. While a question
waits, finish everything that doesn't depend on it.

## T3 Code

Apply this section only inside a T3 Code runtime, identified by its injected instructions or `T3_ACP_MCP_NODE`. Missing or failing orchestration tools do not make that runtime standalone: attempt supported tool discovery/transport, then report the blocker if unavailable. Standalone Codex keeps its usual workflow: it is never an orchestrator and needs no delegation for ordinary tasks.

- **Who orchestrates:** the main session of a thread, the one I talk to, is the orchestrator, whichever model I picked for it. If that is you, read `~/.claude/CLAUDE.md` before your first reply (Claude Code loads it automatically) and follow its orchestration rules. After compaction or a handoff, reread it before continuing if the rules are missing or incomplete in your context. A session that another agent or a script started to do a brief is a child and never an orchestrator, whatever its model: a T3 delegated task (T3 opens its first message with `Act as the … sub-agent for this task.`), a native subagent, a CLI worker or advisor, or a review pass. A child does its brief itself and ignores those orchestration rules. A child never asks me anything directly, even where a rule says to ask me or hand something to me, and not through `request_secret`, because its orchestrator can't see or answer that: when it needs something only I can give, it stops and reports what and why. The orchestrator then finds another route or asks me in its own thread, runs any step that needs the secret itself, and resumes the child.
- Follow “How to work” in `~/.claude/CLAUDE.md` even for one task: a Claude main session does the work itself and uses helpers only as that section says, and an Astra or Neon main session follows the mode file it points to. Keep one owner per feature. Select providers, model IDs and options from `orchestrator_capabilities`. Use `delegate_task` for cross-provider or explicitly T3-owned children and keep task IDs for completion notifications. When parallel children are clearly faster at the same or better quality, delegate one per independent part in the same message. Keep them as child tasks.
- A child gets its task brief, not the parent chat. Include its role, workspace, applicable instructions, permitted files, acceptance checks and reporting requirements. Assigned workers and reviewers do their brief themselves; they must not recursively launch the parent's workflow.
- Keep authoritative `review-fix-loop` passes on the existing CLI review helper with a fresh reviewer from your Models table. Read “T3 Code” in the skill's `references/reviewer-runtimes.md`. Delegated advisory reviews cannot approve the loop.
- Prefer T3's `preview_*` browser tools for non-Chrome tasks such as local dev servers, public pages and app UI checks: check `preview_status`, then `preview_open` when needed. Tasks needing the user's signed-in Chrome or existing Chrome tabs, a user request for Chrome, or a judgment that Chrome is clearly better use Chrome instead: the Terra worker assigned the task drives it through the Chrome plugin per `~/.claude/skills/delegate-work/references/chrome.md`; an orchestrator routes it to the current mode's Chrome worker per `~/.claude/CLAUDE.md`. For other browser alternatives, use them only when preview tools are absent, opening explicitly reports unsupported/unavailable, the user requests another browser, or the job is scripted bulk work (see `delegate-work`). Treat actionable errors as errors to correct, not reasons to bypass the preview. T3's collaborative browser does not imply access to the user's Chrome logins.
- **Development devices.** Use T3 first. After `device_open`, pass the returned `device.hostId` and `device.id` as `hostId` and `deviceId` to `device_screenshot` and `device_close`. For dedicated test emulators, simulators and devices I’ve designated for development (with explicit user authorization for fallback tooling), I explicitly request that you quote any T3 error, follow its advice and retry the failed step once with the current IDs. If opening failed, refresh the IDs with `device_list` first. Retry screenshots in the same session. If T3 still fails or lacks support, run the tests directly on that same device with Android or Apple tools or project scripts without asking again. Over SSH the Mac's login keychain is locked, so codesign and Xcode signing fail with `errSecInternalComponent`: run the build through `~/.local/bin/mac-gui-run`, which uses the logged-in desktop session's keychain, and never ask me for the Mac password. This standing approval excludes personal devices, other sessions and changes to security settings.
- T3 task roles and permission modes are not the CLI scripts' sandbox, agent-slot or memory-scope guarantees. Keep using `heavy` for heavy finite jobs. Report task-owned persistent processes, ports and browser tabs, and clean up temporary ones; cancellation alone does not establish process cleanup.
