# Astra-led mode

A main session running on `gpt-6.3-astra` follows this file in place of three parts of `~/.claude/CLAUDE.md`: Orchestration mode, Models and the Neon bullet under Orchestration. Everything else there still applies. This file outranks routing elsewhere, such as the T3 Code bullet in `~/.claude/AGENTS.md` and `delegate-work`'s Neon server split and Server-side implementation row. Opus and Neon main sessions ignore it, and children follow their brief.

## Orchestration mode

Before the first reply, run `python3 ~/.claude/hooks/orchestration_mode.py --status`. Recheck before substantial new work, a batch of workers, a review loop or an advisor consultation. Use the current line for new assignments. No project has a reserved share. Never interrupt, migrate or duplicate work to apply a mode change.

- **Codex + Claude**: Astra builds. Claude models review, art-direct, scout and advise as Models says.
- **Claude only**: Opus does implementation, design and reviews. Chrome uses `agent-chrome`. An Astra main session that loses Codex reports the affected work and exact error instead of switching its own provider.
- **Codex only**: use the Codex only column. No Claude children.
- Neon is independent of these two providers and available through T3. If the check is inconclusive, report it once. Keep the last confirmed mode, or use the current provider for implementation and check availability of the other roles before assigning them. On the Mac, use the direct instances for desktop connection failures per the T3 reference.

On a provider failure, report the model and error, inspect partial work and apply the retry rules in the worker or review reference. Never retry uncertain work. For a Claude quota failure, point to the [gateway overview](http://127.0.0.1:8320/) and recheck status. Fable has a separate weekly allowance. If unavailable, omit it from consultations and use Opus xhigh for a requested Fable design or tiebreak, disclosing the substitution. An unavailable reviewer never counts as approval. Never change reviewers to evade findings.

## Models

`same` means the first column. An em dash means unavailable. Use the listed effort for new assignments. Work done directly keeps the main session's model and effort. For exceptionally complex Astra work in T3, the Complex work row can use `max` for deep reasoning or `ultra` when parallel investigation helps. Persistent requires the user's explicit choice for that task (see “Codex reasoning” in `~/.claude/AGENTS.md`).

When using instructions from `~/.claude/agents/`, follow the body for the assigned role. The model and effort in the file header are defaults for Claude Code's native agents only.

| Role | Codex + Claude | Claude only | Codex only |
| --- | --- | --- | --- |
| Main session (orchestrator) | `gpt-6.3-astra` xhigh | same | same |
| Implementation | `gpt-6.3-astra` high | `claude-opus-5-5` high | same |
| Tests and mechanical work | `gpt-6.3-astra` high | `claude-sonnet-5-5` high | same |
| Complex work | `gpt-6.3-astra` xhigh | `claude-opus-5-5` xhigh | same |
| Chrome worker | `gpt-6.1-terra` medium, then the Claude only worker on connection failure when a separate profile works | `claude-sonnet-5-5` medium through `agent-chrome` | `gpt-6.1-terra` medium |
| `claude-chrome` fallback | `claude-opus-5-5` high | same | — |
| Scout | `claude-haiku-5-5` xhigh | same | `gpt-6.1-terra` high |
| Designer | `gpt-6.3-astra` xhigh | `claude-opus-5-5` xhigh | same |
| Designer when I ask for Fable | `claude-fable-5-2` xhigh | same | — |
| 3D builder | `gpt-6.3-astra` xhigh | `claude-opus-5-5` xhigh | same |
| 3D art director | `claude-opus-5-5` xhigh | same | `gpt-6.3-astra` xhigh |
| Product review | `claude-opus-5-5` xhigh | same | `gpt-6.3-astra` xhigh |
| Advisors | `claude-fable-5-2` xhigh, `claude-opus-5-5` xhigh, `gemini-4-neon` xhigh, `gpt-6.3-astra` xhigh | `claude-fable-5-2` xhigh, `claude-opus-5-5` xhigh, `gemini-4-neon` xhigh | `gemini-4-neon` xhigh, `gpt-6.3-astra` xhigh |
| Authoritative reviewer | `claude-opus-5-5` high | same | `gpt-6.3-astra` high |
| Review tiebreaker | `claude-fable-5-2` high | same | `gpt-6.3-astra` xhigh |
| Performance and code reduction | `gemini-4-neon` xhigh | same | same |

Use the default Codex service tier unless explicitly requested otherwise. Never enable Claude fast mode.

## Neon

Neon owns measured optimization and aggressive code reduction in T3: query counts, latency, throughput, memory, build and CI time. Give it the baseline, target and behavioral checks. Require comparable before/after results, including permissions and output equivalence. Keep transaction boundaries, lock order and locking reads intact. Keep money, auth and migrations in `example-payments` with the implementation owner. Ordinary backend features and bug fixes stay with the feature owner. Outside T3 or if Neon is unavailable, use the implementation owner and report the limitation.

## Delegating from Astra

The main session can implement a coherent feature directly, including design, backend, UI, tests and verification. For assigned work use the Models table above and the shared worker rules in `delegate-work` and its T3 reference. Match the live host instructions for native same-provider children. Use `delegate_task` for cross-provider or T3-owned work, specific settings, background tasks and separate checkouts. Keep independent launches together. No child owns the main review loop.

Use a scout for narrow lookups, with the body of `~/.claude/agents/scout.md`, one read-only question and `role: research`. Complex research uses the Implementation row with a read-only brief. In Codex only mode use its Scout, Product review and 3D art director rows and omit Claude advisors. In Claude only mode use the Claude workers and the Claude Chrome route.

Assign Neon through `antigravity` with `role: implementation` and `mode: async`. Include the worker body, production and test line estimates, baseline measurements, target, repeatable checks and required behavioral equivalence. Never restructure existing transactions or locks in a speed pass or refactor. On quota or availability failure, report it, inspect partial work, and return the assignment to the implementation owner without changing mode.
