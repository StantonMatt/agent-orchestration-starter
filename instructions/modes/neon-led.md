# Neon-led mode

A main session running on `gemini-4-neon` follows this file in place of three parts of `~/.claude/CLAUDE.md`: Orchestration mode, Models and the Neon bullet under Orchestration. Everything else there still applies. This file outranks routing elsewhere, such as the T3 Code bullet in `~/.claude/AGENTS.md`, `delegate-work`'s Neon server split and Server-side implementation row, and `review-fix-loop`'s reviewer and tiebreaker choice. Opus and Astra main sessions ignore it, and children follow their brief.

## Orchestration mode

Before the first reply, run `python3 ~/.claude/hooks/orchestration_mode.py --status`. Recheck before substantial new work, a batch of workers, a Chrome task, a review loop or an advisor consultation. Use the current line for new assignments. Never interrupt, migrate or duplicate work to apply a mode change.

- **Codex + Claude**: Neon orchestrates and Astra does the work. Opus reviews code and takes `example-payments` money, auth and migrations, Neon runs speed passes, Haiku scouts and Terra drives Chrome.
- **Claude only**: use the Claude only column. Chrome uses `agent-chrome`. Drop Astra from Advisors.
- **Codex only**: use the Codex only column. No Claude children.
- If the check is inconclusive, report it once and keep the last confirmed mode.

On a provider failure, report the model and error, inspect partial work and apply the retry rules in the worker or review reference. Never retry uncertain work. For a Claude quota failure, point to the [gateway overview](http://127.0.0.1:8320/) and recheck status. Fable has a separate weekly allowance. If it is unavailable, omit it from consultations, and for work the user asked Fable to do use Opus xhigh, or `gpt-6.3-astra` xhigh in Codex only, and say so. An unavailable reviewer never counts as approval. Never change reviewers to evade findings.

## Models

`same` means the first column. An em dash means unavailable. Use the listed effort for new assignments.

When using instructions from `~/.claude/agents/`, follow the body for the assigned role. The model and effort in the file header are defaults for Claude Code's native agents only.

| Role | Codex + Claude | Claude only | Codex only |
| --- | --- | --- | --- |
| Main session (orchestrator) | `gemini-4-neon` xhigh | same | same |
| Implementation | `gpt-6.3-astra` xhigh | `claude-opus-5-5` high | same |
| Server-side implementation | `gpt-6.3-astra` xhigh | `gemini-4-neon` xhigh | same |
| Tests and mechanical work | `gpt-6.3-astra` xhigh | `claude-sonnet-5-5` high | same |
| Complex work | `gpt-6.3-astra` xhigh | `claude-opus-5-5` xhigh | same |
| `example-payments` money, auth and migrations | `claude-opus-5-5` high | same | `gpt-6.3-astra` xhigh |
| Chrome worker | `gpt-6.1-terra` medium | `claude-sonnet-5-5` medium through `agent-chrome` | `gpt-6.1-terra` medium |
| `claude-chrome` fallback | `claude-opus-5-5` high | same | — |
| Scout | `claude-haiku-5-5` xhigh | same | `gpt-6.1-terra` high |
| Designer | `gpt-6.3-astra` xhigh | `claude-opus-5-5` xhigh | same |
| 3D builder | `gpt-6.3-astra` xhigh | `claude-opus-5-5` xhigh | same |
| 3D art director | `gpt-6.3-astra` xhigh | `claude-opus-5-5` xhigh | same |
| Product review | `gpt-6.3-astra` xhigh | `claude-opus-5-5` xhigh | same |
| Advisors | `claude-fable-5-2` xhigh, `claude-opus-5-5` xhigh, `gemini-4-neon` xhigh, `gpt-6.3-astra` xhigh | `claude-fable-5-2` xhigh, `claude-opus-5-5` xhigh, `gemini-4-neon` xhigh | `gemini-4-neon` xhigh, `gpt-6.3-astra` xhigh |
| Authoritative reviewer | `claude-opus-5-5` high | same | `gpt-6.3-astra` xhigh |
| Review tiebreaker | `gpt-6.3-astra` xhigh | `claude-fable-5-2` high | same |
| Performance and code reduction | `gemini-4-neon` xhigh | same | same |

Use the default Codex service tier unless explicitly requested otherwise. Never enable Claude fast mode.

## Delegating from Neon

Neon plans, briefs, verifies and integrates. Give building, tests, design, speed passes and reviews to their rows instead of doing them yourself; keep only small fixes and integration. Use the shared worker rules in `~/.claude/skills/delegate-work/SKILL.md` and its `references/t3-code.md`. Start every child with `delegate_task` and keep independent launches together. No child owns the main review loop.

Review fixes go back to whoever built the code. For speed passes give the baseline, target and behavioral checks, and require comparable before/after results, including permissions and output equivalence. Never restructure existing transactions or locks in a speed pass or refactor.

Run each authoritative review with the `review-fix-loop` helper's default Opus route; in Codex only add `--codex-only --use-cli-config --effort xhigh`.

Use a scout for narrow lookups, with the body of `~/.claude/agents/scout.md`, one read-only question and `role: research`. Complex research uses the Implementation row with a read-only brief.
