# Agent orchestration starter

A starter trimmed from a real working setup for Claude Code, Codex CLI and T3 Code.
Astra can take a feature from the first design through verification. Bring in
specialists where they help and get an independent review before committing.
Read the rules and adapt them before installing.

## Roles

| Role | Codex + Claude (default) | Claude only | Codex only |
|---|---|---|---|
| Main session in T3 | `gpt-6.3-astra` at xhigh | `claude-opus-5-5` at xhigh | same |
| Workers | `gpt-6.3-astra` at high | `claude-opus-5-5` at high | same |
| Complex work and 3D builds | `gpt-6.3-astra` at xhigh | `claude-opus-5-5` at xhigh | same |
| Performance and code reduction (optional, T3) | `gemini-4-neon` at xhigh | same | same |
| Chrome | `gpt-6.1-terra` at medium with the Chrome plugin | `worker` with Claude in Chrome | same |
| Scouts | `claude-haiku-5-5` at xhigh | same | `gpt-6.1-terra` at high |
| Designer | `gpt-6.3-astra` at xhigh | `claude-opus-5-5` at xhigh | same |
| Fable design on request | `claude-fable-5-2` at xhigh | same | unavailable |
| Product review and 3D art direction | `claude-opus-5-5` at xhigh | same | `gpt-6.3-astra` at xhigh |
| Advisors (all xhigh) | `claude-fable-5-2`, `claude-opus-5-5`, optional `gemini-4-neon` | same | optional `gemini-4-neon` |
| Authoritative reviewer | `claude-opus-5-5` at high | same | `gpt-6.3-astra` at high |
| Review tiebreak | `claude-fable-5-2` at high | same | `gpt-6.3-astra` at xhigh |

“Same” refers to the first setup. Choose the active setup near the top of
[instructions/CLAUDE.md](instructions/CLAUDE.md). It governs which of Codex
and Claude can run. Neon is an independent option when enabled in T3.
Product and code reviews always use a fresh reviewer.
The table recommends defaults for new work. Existing sessions keep their
model and effort. The installer doesn't change your model selections.
Codex's Persistent reasoning is opt-in for a single task. Children never inherit it.

Outside T3, start Claude Code for the combined and Claude-only setups, or
Codex CLI for Codex only. Install and authenticate the CLIs your setup uses.
Confirm your plans support the models and efforts you select.

## How a task flows

1. Keep one owner for a feature, including the API, UI and tests. Get approval
   for new designs before building.
2. Delegate independent parts when parallel work saves time. Give optimization
   work a baseline, target and checks for equivalent results.
3. Verify the integrated change and walk real UI flows. Check delegated work
   against its estimates before review.
4. Run `review-fix-loop` with a fresh reviewer each round. Allow up to three
   rounds, extending to five only for substantive findings on changes beyond
   presentation alone.
5. Commit approved changes when authorized. Let CI run the full suites and
   merge only when checks are green and the user has authorized it.

## Files

- [instructions/CLAUDE.md](instructions/CLAUDE.md): global orchestration and working rules.
- [agents/](agents/): the five role definitions and their model defaults.
- [skills/delegate-work/](skills/delegate-work/SKILL.md): briefs, parallel work, verification and Codex children.
- [T3 reference](skills/delegate-work/references/t3-code.md): delegated threads, workspaces, waits, browser tools and thread cleanup.
- [compute_pool.py](skills/delegate-work/scripts/compute_pool.py): optional read-only Linux/macOS host telemetry.
- [compute-pool.json](skills/delegate-work/config/compute-pool.json): role limits and an empty host list; add only your own authorized hosts.
- [test_compute_pool.py](skills/delegate-work/tests/test_compute_pool.py): telemetry, limits and SSH fixtures without remote access.
- [T3 review runtime](skills/review-fix-loop/references/t3-runtime.md): authoritative review routes and tracked waits.
- [Chrome reference](skills/delegate-work/references/chrome.md): startup, profiles, redaction and tab ownership.
- [open_agent_chrome.py](skills/delegate-work/scripts/open_agent_chrome.py): open a named Chrome profile on Linux or macOS, once, and only inside the desktop session.
- [agent-chrome.mjs](skills/delegate-work/scripts/agent-chrome.mjs): one-call Codex Chrome startup, plus tab, native-dialog, pointer-click, page-look, checkbox-CAPTCHA and end-of-turn cleanup helpers (`openAgentTab`, `clickWithDialog`, `clickLikeAPerson`, `lookAtPage`, `passHumanCheck`, `finishAgentChrome`).
- [human-input.mjs](skills/delegate-work/scripts/human-input.mjs): human-like pacing, curved pointer paths, frame-relative placement and CAPTCHA frame detection for browser input.
- [type-fill.mjs](skills/delegate-work/scripts/type-fill.mjs): types credentials and codes key by key, one character per box for split code fields, and refuses control characters.
- [chrome-output.mjs](skills/delegate-work/scripts/chrome-output.mjs): redact browser text and data at the output boundary. Best-effort tidying of what agents print, not a security boundary: unusual formats can slip through.
- [test_open_agent_chrome.py](skills/delegate-work/tests/test_open_agent_chrome.py): isolated profile-launcher checks.
- [agent-chrome.test.mjs](skills/delegate-work/tests/agent-chrome.test.mjs): startup, profile selection, grouping, cleanup and human-check checks.
- [chrome-output.test.mjs](skills/delegate-work/tests/chrome-output.test.mjs): redaction and runtime-wrapper checks.
- [human-input.test.mjs](skills/delegate-work/tests/human-input.test.mjs) and [type-fill.test.mjs](skills/delegate-work/tests/type-fill.test.mjs): input pacing, pointer path and key-by-key typing checks.
- [skills/review-fix-loop/](skills/review-fix-loop/SKILL.md): bounded review loop, reviewer routes and tree fingerprints.
- [bin/heavy](bin/heavy): optional gate for finite resource-intensive commands.
- [background_job_guard.py](hooks/background_job_guard.py): Claude Bash detachment check.
- [orchestration_mode.py](hooks/orchestration_mode.py): configured setup at session start.
- [signin_handoff_check.py](hooks/signin_handoff_check.py): optional sign-in handoff nudge.
- [chrome_tab_cleanup_check.py](hooks/chrome_tab_cleanup_check.py): optional Codex Stop hook that reminds a Chrome worker to close its own tabs at the end of a turn.
- [codex-hooks.json](hooks/codex-hooks.json): Codex hook registration template.
- [install_hooks.py](hooks/install_hooks.py): preserve and merge client hook settings.
- Hook regressions: [background jobs](hooks/tests/test_background_job_guard.py), [setup selection](hooks/tests/test_orchestration_mode.py), [sign-in handoffs](hooks/tests/test_signin_handoff_check.py), [Chrome tab cleanup](hooks/tests/test_chrome_tab_cleanup_check.py).
- [install.sh](install.sh): symlink installer; [tests/](tests/test_install.py): isolated installer checks.
- [test_model_table.py](tests/test_model_table.py): checks each `agents/*.md` default `model` and `effort` against the Roles table.
- [LICENSE](LICENSE): MIT license for this repo.
- [.gitignore](.gitignore): local generated files.

## Install

Requires Bash and Python 3, plus Claude Code for Claude only, Codex CLI for
Codex only, or both for Codex + Claude. Linux and macOS are supported; the
installer uses Bash 3.2-compatible syntax. Choose models available on your plan
before use. Keep this checkout in place: installed files link back to it.

```sh
./install.sh --dry-run
./install.sh --codex
```

Codex + Claude and Codex only use `./install.sh --codex`; Claude only can use
`./install.sh`. The installer always links skills into `~/.claude/skills/`, agent definitions into
`~/.claude/agents/`, and instructions into `~/.claude/CLAUDE.md`. Existing regular
files or directories are renamed to `<path>.bak-<UTC stamp>` (with a counter on
collision). Existing destination symlinks are replaced; their targets are untouched.
Symlinked parent directories are refused. Correct links print `ok` on rerun.
It checks all selected sources before writing. By default it does not edit
`settings.json`; `--with-hooks` and `--t3` merge hook registrations as described below.
Read any existing global instructions and merge rules you need before replacing them.

Whole skill directories are linked, including their references, scripts and
tests. Chrome helpers land in `~/.claude/skills/delegate-work/scripts/`, and
also in `~/.agents/skills/delegate-work/scripts/` with `--codex`; no separate
script installation is needed.

Flags may be combined:

- `--dry-run`: show planned changes without writing anything.
- `--codex`: also link skills into `~/.agents/skills/` and instructions into
  `~/.codex/AGENTS.md`. This does not install Claude's named agents into Codex.
- `--with-hooks`: install and register the optional hooks.
- `--t3` includes `--codex`, `--with-hooks`, T3’s default Codex-home instructions
  and hooks, and Gemini instructions. Check any existing `~/.gemini/GEMINI.md`
  before upgrading, even if you don’t use Neon.
- `--with-heavy`: also link `bin/heavy` into `~/.local/bin/heavy`.

Run installer checks with:

```sh
python3 -m unittest discover -s tests
```

Tests use a fixture repo and a throwaway home directory, not your configuration.

## T3 Code

Keep the main thread's selected model. Follow the host's instructions for
native children. Use `delegate_task` for cross-provider work and separate
checkouts. Choose supported provider instances, models and options from
`orchestrator_capabilities`. Include each role's instructions in its brief.
Children do their assignment themselves.

Install the required CLIs and authenticate them, then clone this repo to a
stable location, choose `Active setup` in `instructions/CLAUDE.md` and review
existing global instructions before installing:

```sh
./install.sh --t3 --dry-run
./install.sh --t3
```

This links instructions to `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`,
`~/.gemini/GEMINI.md` and `~/.t3/codex-home/AGENTS.md`, skills to `~/.claude/skills/` and
`~/.agents/skills/`, role definitions to `~/.claude/agents/`, and hook scripts
to `~/.claude/hooks/`. It merges registrations into `~/.claude/settings.json`,
`~/.codex/hooks.json` and `~/.t3/codex-home/hooks.json`. If your T3 provider
uses a custom Codex home, merge the same instructions and hook template into
that home too; discover the provider's actual configuration rather than guessing.
T3's Codex home also needs your Codex config and plugins before `@Chrome` works;
see step 3 of [Chrome setup](#chrome-setup).
Restart sessions to load the installed instructions and hooks. The installer
does not install T3, subscriptions, browser integrations or credentials.

Existing configuration keys and hooks are preserved; changed JSON files get
byte-for-byte timestamped backups, and reruns add no duplicate registrations.
Malformed JSON and configuration symlinks are refused before installation;
merge those manually. Dry-run validates and describes changes without writing.
The default non-T3 install is unchanged; `--with-hooks` enables hook wiring
separately, with `--codex` adding the normal Codex home.

The hooks are small checks, not a sandbox:

- `background_job_guard.py` blocks recognized Claude Bash review/worker,
  CI-watch and `heavy` commands detached with shell operators. Use tracked
  Bash background jobs so completion wakes the session. It inspects command
  text and cannot recognize every shell construction.
- `orchestration_mode.py` reports the configured `Active setup` on Claude
  session start (`--status` also works). It makes no network calls, probes no
  accounts and does not infer quota or change setups.
- `signin_handoff_check.py` gives one Stop-hook nudge for likely avoidable
  website handoffs. It is disabled unless the session environment explicitly
  sets `STARTER_SIGNIN_TOOLS=1` after authorized credential tools are connected.
  It is a text heuristic, grants no permission and never fetches credentials.
  Missing tools, ambiguous accounts and human-only challenges still need you.
  It supports Claude and Codex hook payloads; client hook support must be enabled.
- `chrome_tab_cleanup_check.py` is an optional Codex Stop hook: when a turn ran
  Chrome code without a later `finishAgentChrome()` call, it gives one reminder
  to close the worker's own tabs before ending. It is a text heuristic.

Use `isolation: worktree` for a child's separate checkout; T3 prepares it from
the parent's commit and excludes uncommitted edits. Keep shared work limited to
explicit disjoint scopes. Async children wake the parent on completion; follow
returned continuations rather than polling. Tracked CLI work uses the runtime's
background wait when offered. In T3 use the local Claude CLI for Opus review
or Codex CLI in Codex only. Each round requires a fresh read-only process and
matching tree fingerprints. Advisory reviews cannot approve the loop.

Use available `pull_request_*` tools for PR operations and `ci_logs`/`ci_rerun`
for checks. Link created, taken-over or pushed PRs with `link_pull_request`
(`pull_request_create` links automatically). Only the orchestrator watches PRs.
An ordinary watch covers pending checks or reviews. If you ask the agent to follow
a PR through merge or closure, it keeps watching across updates and requests for decisions.
It stops watching when its responsibility ends. Watching never authorizes
merging. The conversation stays open unless you ask the agent to settle it.

For requested browser work, collaborative `preview_*` tools handle local apps
and public pages; they do not inherit your Chrome logins. Real Chrome and
existing tabs use the role table's Chrome worker and the Chrome reference,
after the one-time [Chrome setup](#chrome-setup), including the Agent Use profile.
Requested inline visuals use `html_preview` then `html_render`. Multi-host
placement is optional: the bundled telemetry helper has an empty host list,
configurable role limits and no account or machine provisioning. Keep private
host configuration outside this public checkout with its `--config` option.
See the T3 reference's compute-pool rules before enabling it. New top-level
threads require an explicit request; ordinary delegated work stays in children.
Track task-owned processes and tabs, preserve other sessions and clean up
finished resources. Separate scheduled follow-ups from decisions the user needs to make.

Read the [T3 reference](skills/delegate-work/references/t3-code.md) for failure
recovery and workspace rules, and [T3 review runtime](skills/review-fix-loop/references/t3-runtime.md)
for review limits. Run the hook checks with:

```sh
python3 -m unittest discover -s hooks/tests
```

## Chrome setup

The installer links the Chrome helpers but not the browser integrations. Do
these steps once yourself. Agents never close or restart Chrome, so the restarts
below are yours.

### 1. Create the Agent Use profile

Create a Chrome profile named `Agent Use` with only the agent extensions:
Codex/ChatGPT, Claude in Chrome, or both for your setup. Install and sign in to
those extensions in that profile, then restart Chrome. Keep an Agent Use window
open so agents can connect. Agents use your personal profile only for tasks that
name a tab there or need your open tabs.

### 2. Connect Claude in Chrome (Claude only or Codex + Claude)

Run `claude` in a terminal, type `/chrome` and enable it, then restart Chrome.
This registers the connector Claude Code uses to reach the extension.

### 3. Give T3's Codex the Chrome plugin (T3 only)

T3 runs Codex with its own home folder, so `@Chrome` and `node_repl` are missing
there until that folder has the Chrome plugin. Install and enable the Chrome
plugin in the Codex or ChatGPT app first, so `~/.codex` has it.

**Find T3's Codex home.** The folder name varies between installs, so read it
from T3's settings rather than assuming one:

```sh
grep -oE '"homePath": ?"[^"]+"' ~/.t3/userdata/settings.json
```

With `jq` installed, `jq -r '.. | .homePath? // empty' ~/.t3/userdata/settings.json`
prints just the path. Set it for the commands below:

```sh
T3_CODEX_HOME="/path/from/homePath"
```

**Recommended: give T3 its own small config.** `~/.codex/config.toml` belongs to
the Codex or ChatGPT app, with its own default model, desktop settings and
plugins, and it may hold API keys: don't print it whole, copy it or share it.
Instead, list only the section headers you need:

```sh
grep -nE '^\[(marketplaces\.openai-bundled|plugins\."chrome@|mcp_servers\.node_repl)' ~/.codex/config.toml
```

Copy those sections, each with the lines under it up to the next header, into
`$T3_CODEX_HOME/config.toml`, creating it if needed. If T3's file already has
one of those headers, add only the missing lines under the existing header;
a header may appear only once in the file. They are usually:

- `[marketplaces.openai-bundled]`: where the bundled plugins come from.
- `[plugins."chrome@openai-bundled"]`: turns the Chrome plugin on.
- `[mcp_servers.node_repl]`: the `node_repl` tool `@Chrome` runs in, with its `command` path.

Then link the plugin folder, so T3 uses the same installed plugin (its `latest`
folder follows app updates). This adds missing links only and never replaces
anything:

```sh
mkdir -p "$T3_CODEX_HOME"
for name in plugins rules; do
  if [ -e "$T3_CODEX_HOME/$name" ] || [ -L "$T3_CODEX_HOME/$name" ]; then
    echo "exists, check by hand: $T3_CODEX_HOME/$name"
  elif [ -e "$HOME/.codex/$name" ]; then
    ln -s "$HOME/.codex/$name" "$T3_CODEX_HOME/$name" && echo "linked $name"
  fi
done
```

If a new T3 Codex thread can't find the `delegate-work` skill, link it in too:

```sh
mkdir -p "$T3_CODEX_HOME/skills"
[ -e "$T3_CODEX_HOME/skills/delegate-work" ] || ln -s "$HOME/.agents/skills/delegate-work" "$T3_CODEX_HOME/skills/delegate-work"
```

**Alternative: share one config.** If you'd rather T3 use exactly your Codex
setup, link `config.toml`, `plugins`, `skills`, `rules`, `AGENTS.md` and
`hooks.json` from `~/.codex` into `$T3_CODEX_HOME` instead, again only where
nothing exists yet. The trade-off: T3 then gets the app's default model,
reasoning effort and every plugin, and both apps write to the same file.

`./install.sh --t3` writes `AGENTS.md` and `hooks.json` only into
`~/.t3/codex-home`. If your `homePath` is different, link or merge those two
there as well. Open a new T3 thread afterwards; threads that are already open
keep the old setup. Chrome's Codex connector works without the ChatGPT desktop
app running.

### Opening the profile

Open the Agent Use profile manually, or run the installed opener:

```sh
python3 ~/.agents/skills/delegate-work/scripts/open_agent_chrome.py
```

For Claude only, use `~/.claude/skills/delegate-work/scripts/open_agent_chrome.py`
instead. `--name 'Custom profile'` selects another configured profile name.
The Codex startup helper opens the requested profile automatically when it
is disconnected; if its runtime cannot spawn processes, run the opener in the shell.
See the [Chrome quick start](skills/delegate-work/references/chrome.md), including
custom profile names and the default Codex plugin path. The Codex helper needs
Node.js and the Chrome plugin's `node_repl` tool; Claude only uses Claude in Chrome.

Run the Chrome helper checks with:

```sh
python3 -m unittest discover -s skills/delegate-work/tests
node --test skills/delegate-work/tests/*.test.mjs
```

## Website sign-ins

Credential tools are optional and are not bundled. Explicitly connect a password
manager or email tool for agent sign-ins if you want the browser worker to sign in itself;
it may use them for signing in only, within your approval and the tool's rules.
Otherwise it asks you to sign in. Passwords and codes go straight into forms,
never chat, reports, briefs, files, commits or memory. Ambiguous accounts and
tool refusals or failures stop the sign-in.

Agents complete simple human checks on any page, such as a checkbox or
press-and-hold, and never use CAPTCHA-solving services. Image, audio or puzzle
challenges need you: they leave that tab open for you.
For two-factor prompts, they check alternative methods and use only one you
have authorized and equipped them to complete. For provider sign-ins, they use
only the provider and account named by your saved login; they continue through
a consent screen that asks only for basic sign-in info and stop for anything
more. They accept updated terms-of-service dialogs (required agreement only,
optional choices off) and reject non-essential cookies. Creating accounts, changing passwords or account settings, purchases,
messages and posts still need your approval in chat. See the full
[Website sign-ins rules](instructions/CLAUDE.md#website-sign-ins).

## Adapt it

Give your agent this prompt:

> Read this repo, ask me which tools, models and subscriptions I have, choose
> Codex + Claude, Claude only or Codex only, then adapt the role split and review loop.

Start small: one worker, a read-only scout, and a fresh reviewer before commits.
Add rules when real problems show up. Keep project-specific requirements in each
project, and remove integrations you do not use.

Change `model` and `effort` in [agents/](agents/) for Claude children and the
[Codex role defaults](skills/delegate-work/references/codex-workers.md) for Codex children
to fit your plans. Update the role table and instruction defaults to match;
`tests/test_model_table.py` fails when an agent file and the table disagree.
The Claude `designer` agent handles product reviews in the combined setup
and both design and product review in Claude only. Use a fresh instance
for the independent review. The Claude `advisor` defaults to Fable. Override
its model for an Opus opinion.

See [Codex children](skills/delegate-work/references/codex-workers.md) and
[T3 delegation](skills/delegate-work/references/t3-code.md) for launches.
Use [Opus review](skills/review-fix-loop/references/native-reviewer.md)
with Claude available and [Astra review](skills/review-fix-loop/references/codex-reviewer.md)
in Codex only. Installing `--codex` makes skills discoverable. It does not
give Codex Claude Code's Agent tool.

If installed, use `~/.local/bin/heavy <command> ...` for full suites, builds and
whole-project type checks. Focused tests and development servers run directly.
It is a command gate, not a sandbox; see [bin/heavy](bin/heavy) for its limits.

## License

MIT. See [LICENSE](LICENSE).
