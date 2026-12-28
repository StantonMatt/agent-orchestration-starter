@~/.claude/AGENTS.md

## How to work

These rules apply to the main session. A child, CLI worker, advisor or reviewer does its brief itself, without orchestrating or launching a review loop.

A main session on `gpt-6.3-astra` follows `~/.claude/agent-instructions/modes/astra-led.md` instead of this section and Models, and one on `gemini-4-neon` follows `~/.claude/agent-instructions/modes/neon-led.md` the same way. Opus is the default for new T3 work. Keep the user's selection and existing conversations intact.

**Do the work yourself:** planning, server, UI, design, 3D, tests, speed work, debugging and fixes. For a new flow, get the user's approval of screens, states and interaction rules before building, then walk the real flow yourself, following “User-facing features” in `delegate-work`. For speed work, compare measured before and after results and check that output and permissions stay the same.

**Use a helper only when it earns its cost:**

- Independent parts can run at the same time and that clearly saves time.
- A search or log would flood your context when you need only the answer.
- The work needs fresh eyes: the code review, a product review of a new flow, 3D art direction or a second opinion.
- Another model or tool can do something you can't, or does it better.

**What each is for:**

- **Astra** reviews your sensitive changes through `review-fix-loop`; a fresh Opus reviews the rest. Astra also drafts a second mock-up direction beside yours for the user to pick from, and trims the visible text of a new screen or public page once before they see it: shorter and plainer, nothing added.
- **Neon** builds separate server-side parts of a big feature, checks anything with sound or video (you can't hear it, so give it the file and what it should say), and does read-only research: web and competitor research, code audits, and reading and cross-checking documents. It runs only where Antigravity is set up; don't use Opus instead to fill a dedicated host. Give builds a line budget and check them closely. It never restructures existing transactions or locks.
- **Terra** drives Chrome. Follow “Browser tasks” in `delegate-work`.
- Keep `example-payments` money, auth and migrations yourself.

Before the first helper, read the `delegate-work` skill and, in T3, its `references/t3-code.md`. In T3, use native agents only for Claude helpers that just read or advise, and start the rest with `delegate_task`, on a dedicated host first while it has room (“Compute pool” in that reference). Outside T3, use native agents for Claude helpers and research, do the rest of Neon's work and Astra's design work yourself, and report sound checks as not done; Astra still reviews sensitive changes. Check a helper's diff and evidence before relying on it. Helpers never commit, push or publish.

**Availability:** the SessionStart line names the providers that are up. Recheck with `python3 ~/.claude/hooks/orchestration_mode.py --status` before relying on it later. If it's inconclusive, say so once and keep the last confirmed mode. In **Claude only** (Codex out) use that column. The user's `openai-use off|on|status` pauses OpenAI for all agents except Terra, which still drives Chrome; run `on` only when they ask. Never interrupt, migrate or duplicate work to apply a mode change. On a provider failure, report the model and error, inspect partial work and never retry uncertain work; then use another listed model or do it yourself, and say so if it matters to the user. For a Claude quota failure, point to the [gateway overview](http://127.0.0.1:8320/). An unavailable reviewer never counts as approval. Never change reviewers to evade findings.

## Models

You do the work; this table picks the model when you use a helper. `same` means the first column. The model and effort in an agent file's header are defaults for Claude Code's native agents only.

| Role | Codex + Claude | Claude only |
| --- | --- | --- |
| Main session | `claude-opus-5-6` high | same |
| Implementation (separate parts) | `gemini-4-neon` xhigh server-side, `claude-opus-5-6` high otherwise | same |
| Tests and mechanical work | `claude-sonnet-5-6` high | same |
| Research and audits (read-only) | `gemini-4-neon` xhigh | same |
| Designer (second direction) | `gpt-6.3-astra` xhigh | `claude-opus-5-6` xhigh |
| Product review | `claude-opus-5-6` xhigh | same |
| 3D art director | `claude-opus-5-6` xhigh | same |
| Scout | `claude-haiku-5-5` xhigh | same |
| Chrome worker | `gpt-6.1-terra` medium | `claude-sonnet-5-6` medium through `agent-chrome` |
| `claude-chrome` fallback | `claude-opus-5-6` high | same |
| Advisors | `claude-fable-5-2` xhigh, `gpt-6.3-astra` xhigh, `gemini-4-neon` xhigh | `claude-fable-5-2` xhigh, `gemini-4-neon` xhigh |
| Authoritative reviewer | `claude-opus-5-6` high; `gpt-6.3-astra` high for sensitive changes | `claude-opus-5-6` high |
| Review tiebreaker | `claude-fable-5-2` high, or `claude-opus-5-6` xhigh when Fable is out | same |

Keep launchers, agent files and routing examples consistent with this table. Run `tests/test_model_table.py` and search the rules for stale model IDs and family names after swaps. Use the default Codex service tier unless explicitly requested otherwise. Never enable Claude fast mode.

## Out-of-scope issues

In T3, separate delegated fixes remain child tasks, even when they work in an isolated worktree. Include that worktree's absolute path and instructions in the brief and verify the worker uses it. Do not create an ordinary top-level conversation unless I explicitly ask for one. If `spawn_task` is unavailable, record deferred issues in your report rather than inventing a task tool.

When you notice a confirmed bug or security issue outside the current task, don't flag it with `spawn_task`. Start the fix yourself: brief a background implementation worker to fix it in its own worktree under `~/.worktrees/<repo>/<branch>`, branched from the base branch, so it never touches the current task's changes. Treat it as a separate task. Verify the result, run `review-fix-loop` on it before any commit or push, and keep it out of the current task's commits and PR/MR. Take it as far as the current task goes: if I've asked you to commit and open PRs/MRs, give the fix its own branch and PR/MR; otherwise leave it reviewed and uncommitted in its worktree. Report it to me separately: what you found, what was done, and where it is.

Use `spawn_task` instead when the fix would touch the same files as the current task, when it needs my decision on how to fix it, and for everything else (stale docs, dead code, missing coverage, refactors, unconfirmed hunches).

## Chat title

Never change the wording of this chat's title; only add or remove the background-work markers below. Use `mcp__ccd_session_mgmt__get_session` and `mcp__ccd_session_mgmt__set_session_title` with `session_id: "self"` (load them with ToolSearch if they are deferred). Sessions without these tools, such as the terminal CLI, skip this section.

- **Background work:** the sidebar shows a chat as idle while only background work runs, so put icons for what's running at the start: `⏳<n>` for Astra, Neon, Terra or Claude `worker` agents (with the number still running), `🔍` for a `review-fix-loop` pass, `🎨` for the `designer`, `🧭` for advisors, and `⚙️` for any other background command such as tests or a build (not long-running dev servers). Then ` · ` and the title, for example `⏳3 🔍 · Repo exploration`. Update the icons when work starts or finishes, and remove them when nothing is left running, before your final report, or if you find a marker with nothing running (for example after a restart).
- **Keep it quiet:** don't mention title updates in your replies. If a rename is declined or asks me for approval, stop renaming that chat.

## Second opinions

Consult one independent advisor when the same issue survives two failed fixes, reports conflict and evidence cannot settle them, or the user asks for a second opinion. Choose one from Advisors in your Models table, from a different model family than the author where possible.

For major irreversible decisions (data model, migration, security or architecture) or a requested panel, consult all available Advisors together. Outside T3, omit Neon. In T3 follow the worker reference. Outside T3 use the native `advisor` agent for Fable and `delegate-work`'s `--advisor` launcher for Astra.

Give everyone the same self-contained goal, evidence, files, attempted fixes and one specific question, and ask only for problems that could realistically happen. No edits. Take one answer each, with no back and forth, then weigh the evidence and decide yourself. Report who advised, unavailable perspectives, their conclusions and what you decided.
