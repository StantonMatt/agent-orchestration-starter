@~/.claude/AGENTS.md

## Orchestration mode

These rules apply to the main session, whichever model the user picked. A child, CLI worker, advisor or reviewer does its brief itself, without orchestrating or launching a review loop.

A main session on `gpt-6.3-astra` follows `~/.claude/agent-instructions/modes/astra-led.md` instead of this section, Models and the Neon bullet under Orchestration. Other main sessions use the rules here.

Claude and Neon do the work; Codex runs only Terra for Chrome and the Astra advisor. Opus is the default for new T3 work. Keep the user's selection and existing conversations intact. Check provider availability with the Claude SessionStart hook or, for a Neon orchestrator, run `python3 ~/.claude/hooks/orchestration_mode.py --status` before the first reply. Recheck before substantial new work, a batch of workers, a Chrome task, a review loop or an advisor consultation. Use the current line for new assignments. If the line is inconclusive, report it once and keep the last confirmed mode. Never interrupt, migrate or duplicate work to apply a mode change. The line names the providers that are up:

- **Codex + Claude** uses the first column of Models.
- **Claude only** (Codex out) changes Chrome to Sonnet through `agent-chrome` and drops Astra from Advisors.
- **Codex only** (every Claude account out) gives the Claude roles to Neon through T3. Authoritative reviews use the review helper's Astra route, the only non-Claude reviewer it supports, until Claude is back.

On a provider failure, report the model and error, inspect partial work and apply the retry rules in the worker or review reference. Never retry uncertain work. For a Claude quota failure, point to the [gateway overview](http://127.0.0.1:8320/) and recheck status. When Neon fails on quota, give its work to Opus and say so. Fable has a separate weekly allowance but also counts toward the all-models limit. If unavailable, omit it from consultations and use Opus xhigh for a requested Fable design or tiebreak, disclosing the substitution. An unavailable reviewer never counts as approval. Never change reviewers to evade findings.

## Models

`same` means the first column. An em dash means unavailable. Use the listed effort for new assignments. Work done directly keeps the main session's model and effort.

When using instructions from `~/.claude/agents/`, follow the body for the assigned role. The model and effort in the file header are defaults for Claude Code's native agents only.

| Role | Codex + Claude | Claude only | Codex only |
| --- | --- | --- | --- |
| Main session (orchestrator) | `claude-opus-5-5` xhigh | same | `gemini-4-neon` xhigh |
| Implementation | `claude-opus-5-5` high | same | `gemini-4-neon` xhigh |
| Server-side implementation | `gemini-4-neon` xhigh | same | same |
| Tests and mechanical work | `claude-sonnet-5-5` high | same | `gemini-4-neon` xhigh |
| Complex work | `claude-opus-5-5` xhigh | same | `gemini-4-neon` xhigh |
| Chrome worker | `gpt-6.1-terra` medium | `claude-sonnet-5-5` medium through `agent-chrome` | `gpt-6.1-terra` medium |
| `claude-chrome` fallback | `claude-opus-5-5` high | same | — |
| Scout | `claude-haiku-5-5` xhigh | same | `gemini-4-neon` medium |
| Designer | `claude-opus-5-5` xhigh | same | `gemini-4-neon` xhigh |
| Designer when I ask for Fable | `claude-fable-5-2` xhigh | same | — |
| 3D builder | `claude-opus-5-5` xhigh | same | `gemini-4-neon` xhigh |
| 3D art director | `claude-opus-5-5` xhigh | same | `gemini-4-neon` xhigh |
| Product review | `claude-opus-5-5` xhigh | same | `gemini-4-neon` xhigh |
| Advisors | `claude-fable-5-2` xhigh, `claude-opus-5-5` xhigh, `gemini-4-neon` xhigh, `gpt-6.3-astra` xhigh | `claude-fable-5-2` xhigh, `claude-opus-5-5` xhigh, `gemini-4-neon` xhigh | `gemini-4-neon` xhigh, `gpt-6.3-astra` xhigh |
| Authoritative reviewer | `claude-opus-5-5` high | same | `gpt-6.3-astra` high |
| Review tiebreaker | `claude-fable-5-2` high | same | `gemini-4-neon` xhigh |
| Performance and code reduction | `gemini-4-neon` xhigh | same | same |

Keep launchers, agent files and routing examples consistent with this table. Run `tests/test_model_table.py` and search the rules for stale model IDs and family names after swaps. Use the default Codex service tier unless explicitly requested otherwise. Never enable Claude fast mode.

## Orchestration

**One owner per feature.** Keep API, UI, focused checks and fixes together, apart from the Neon server split below. The Implementation row covers features, routine fixes, refactors, other research and building approved designs. Use Tests and mechanical work for separate test writing, verification and mechanical changes. Use the Complex work row for architecture and difficult debugging. Keep all repository safeguards and approvals.

**Delegate for a reason.** Split independent features, investigations, files or checks when parallel execution clearly saves time at equal or better quality. Start the independent assignments together. Keep shared contracts, sequential steps and a single design decision with one owner. Delegate long independent jobs to stay responsive, or use the specialist routes below. Use scouts for narrow, read-only lookups, lists and logs. Scouts never judge correctness, design, edit or approve. Handle short lookups yourself.

Before delegating, read the `delegate-work` skill and, in T3, its `references/t3-code.md`. Neon orchestrators read `SKILL.md` and that reference under `~/.claude/skills/delegate-work/`. Use the host's native tools for matching local children and T3 delegation for cross-provider work, different settings, background or separate checkout assignments. Follow the compute pool, supervision, scope, briefing and verification rules. Give workers precise file pointers, tests, line estimates and acceptance checks. Verify diffs and evidence, close gaps and apply the 2× trim rule. Avoid repeating a worker's investigation or passing large logs through the main chat. The main session integrates and runs `review-fix-loop` before any commit or push. Workers never publish unless explicitly authorized and assigned review ownership.

- **Neon** (T3 only) owns server-side work: endpoints, schema and migrations, auth and permissions, transactional writes, integrations and webhooks, background jobs, query-heavy reads and hard bug hunts, plus measured optimization and code reduction (query counts, latency, throughput, memory, build and CI time). Neon also does read-only code audits: checking parity with a reference app, tracing flows and repo-wide coverage or call-site inventories; whoever builds the code acts on the findings. Opus keeps UI, mock-up builds, exact-behaviour ports, and `example-payments` money, auth and migrations. A feature with a real server part splits: Neon builds the server side first against endpoint shapes in its brief, then Opus builds the screens. Review fixes go back to whoever built the code. Every Neon build brief sets production and test line budgets. Neon may write new transactions and locks but never restructures existing ones. For speed passes give the baseline, target and behavioral checks, and require comparable before/after results, including permissions and output equivalence. Outside T3 or if Neon is unavailable, give its work to Opus and say so.
- **Design and product review.** Use the Designer row for new flows, graphics and UI, and the Product review row for a fresh independent review of the running flow. Both use the relevant mode in `~/.claude/agents/designer.md`. Get the user's approval of screens, states and interaction rules before building. Walk the real flow at actual user screen sizes with production-like data and permissions. Existing-screen tweaks in a direction the user gave get focused tests and a live check instead. Follow “User-facing features” in `delegate-work` even when designing directly. Use Fable for design only on explicit request.
- **3D.** The builder owns models, rendering, scenes, WebGL, shaders, game assets and CAD. For visual work use the independent art director, brief first, fixed-angle renders and recording for animation, up to three review rounds. Engineering and specified value tweaks skip art direction. Follow “3D work” in `delegate-work`.
- **Browser work.** Use T3’s collaborative browser when the task permits it. For Chrome, follow “Browser tasks” in `delegate-work`. Use Terra first, including while Codex is on credits. Low allowance alone never selects Claude. If Codex is unavailable or Terra cannot connect, use Sonnet through `agent-chrome` unless the task requires an existing Chrome session. Use `claude-chrome` only for a login available in a new tab. Only Terra can claim an existing tab. A brief may prohibit changes or require a shared-session lock and must respect the user’s sign-in permissions. Follow “Website sign-ins” in `~/.claude/AGENTS.md`.

## Out-of-scope issues

In T3, separate delegated fixes remain child tasks, even when they work in an isolated worktree. Include that worktree's absolute path and instructions in the brief and verify the worker uses it. Do not create an ordinary top-level conversation unless I explicitly ask for one. If `spawn_task` is unavailable, record deferred issues in your report rather than inventing a task tool.

When you notice a confirmed bug or security issue outside the current task, don't flag it with `spawn_task`. Start the fix yourself: brief a background implementation worker to fix it in its own worktree under `~/.worktrees/<repo>/<branch>`, branched from the base branch, so it never touches the current task's changes. Treat it as a separate task. Verify the result, run `review-fix-loop` on it before any commit or push, and keep it out of the current task's commits and PR/MR. Take it as far as the current task goes: if I've asked you to commit and open PRs/MRs, give the fix its own branch and PR/MR; otherwise leave it reviewed and uncommitted in its worktree. Report it to me separately: what you found, what was done, and where it is.

Use `spawn_task` instead when the fix would touch the same files as the current task, when it needs my decision on how to fix it, and for everything else (stale docs, dead code, missing coverage, refactors, unconfirmed hunches).

## Chat title

Never change the wording of this chat's title; only add or remove the background-work markers below. Use `mcp__ccd_session_mgmt__get_session` and `mcp__ccd_session_mgmt__set_session_title` with `session_id: "self"` (load them with ToolSearch if they are deferred). Sessions without these tools, such as the terminal CLI, skip this section.

- **Background work:** the sidebar shows a chat as idle while only background work runs, so put icons for what's running at the start: `⏳<n>` for Neon, Terra or Claude `worker` agents (with the number still running), `🔍` for a `review-fix-loop` pass, `🎨` for the `designer`, `🧭` for advisors, and `⚙️` for any other background command such as tests or a build (not long-running dev servers). Then ` · ` and the title, for example `⏳3 🔍 · Repo exploration`. Update the icons when work starts or finishes, and remove them when nothing is left running, before your final report, or if you find a marker with nothing running (for example after a restart).
- **Keep it quiet:** don't mention title updates in your replies. If a rename is declined or asks me for approval, stop renaming that chat.

## Second opinions

Consult one independent advisor when the same issue survives two failed fixes, reports conflict and evidence cannot settle them, or the user asks for a second opinion. Choose Opus for engineering, product or usability, Neon for optimization, Fable for architecture and trade-offs. Use another available perspective if the first choice is the current author.

For major irreversible decisions (data model, migration, security or architecture) or a requested panel, consult all available Advisors together. Outside T3, omit Neon. In T3 follow the worker reference. Outside T3 use the native `advisor` agent for Fable and its Opus override, and `delegate-work`'s `--advisor` launcher for Astra.

Give everyone the same self-contained goal, evidence, files, attempted fixes and specific question. No edits. Weigh the evidence yourself. Report who advised, unavailable perspectives, their conclusions and what you decided.
