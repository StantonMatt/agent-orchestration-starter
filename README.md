# Agent orchestration starter

A sanitized copy of a working agent setup for Claude Code, Codex and T3 Code on Linux and macOS. The Opus-, Astra- and Neon-led orchestration modes use the same shared rules, skills, hooks, launchers and review process. The main session's model selects the mode.

## Roles

- **[Opus-led sessions](instructions/CLAUDE.md#how-to-work)** use the default table. Opus does the work itself and uses a helper only when it earns its cost. Astra reviews sensitive changes and drafts a second design direction, and Neon builds separate server parts, checks sound and video, and does read-only research and audits in T3.
- **[Astra-led sessions](instructions/modes/astra-led.md#models)** keep implementation, backend, tests, design and complex research with Astra. Neon handles measured optimization and code reduction. Claude supplies independent review, art direction and scouting when available.
- **[Neon-led sessions](instructions/modes/neon-led.md#models)** have Neon plan, brief, verify and integrate while Astra builds, tests, designs and reviews the product. Opus reviews code, Neon runs speed passes, Haiku scouts and Terra drives Chrome.

Astra- and Neon-led sessions share the [delegation rules](instructions/modes/orchestration.md). Each mode's table lists every role, model and effort for Codex + Claude and Claude only; the Astra and Neon tables also cover Codex only. The [shared instructions](instructions/AGENTS.md#t3-code) direct T3 orchestrators to load the applicable rules. Five reusable [agent definitions](agents/) serve multiple roles. Existing sessions keep their selected model and effort. Persistent reasoning requires explicit opt-in for each task.

## Install or upgrade

Review the global instructions, especially account permissions, before installing. Keep this checkout in place. Use Bash, Python 3, Git and the CLIs for your providers. Browser helpers also need Node.js. Install and sign in to your own providers.

**Upgrading from the old starter?** Save your previous `Active setup` value before updating. Without a local dashboard or snapshot, set `ORCHESTRATION_MODE` to that value in the environment that launches T3 or your CLI, then restart it. For example, use `export ORCHESTRATION_MODE='Codex + Claude'` when both providers are available. You can also choose `Claude only` or `Codex only`. Keep this setting outside the checkout so future pulls preserve it.

From the checkout root for a new T3 install or after updating an older starter, run

```sh
./install.sh --t3 --dry-run
./install.sh --t3
python3 ~/.claude/hooks/orchestration_mode.py --status
```

Start a fresh session. To check the setup, ask the agent to report the main model, active provider state and every row in the applicable Models table, including fallback roles. If you used a custom T3 Codex home, merge the installed rules and hook registrations there too.

- `--t3` includes `--codex --with-hooks --with-heavy`. It also installs the utilities and links shared rules into T3's Codex home. For Neon it writes the same rules to `~/.gemini/GEMINI.md` and `~/.gemini/AGENTS.md` in two parts (Antigravity cuts each rule file at 24,000 bytes; Neon's Stop hook rewrites them after rule edits, so don't edit them by hand), and links both parts, the Neon hooks and the shared skills into existing T3 Antigravity homes. Rerun after adding a provider. Only use `--with-codex-rules` to opt into sharing local command rules with T3.
- For standalone Claude, run `./install.sh --with-hooks --with-heavy`. Add `--codex` for Codex. Claude imports the same shared rules via `~/.claude/AGENTS.md`. Installed paths resolve back to the checkout even if it has a different name.
- The installer backs up conflicting regular files and directories, replaces destination links without changing their targets, and merges hook registrations into existing JSON with backups. Review the dry run and preserve your own settings. Codex silently skips a new or changed hook until it is trusted, so with `--codex --with-hooks` the installer trusts the starter's own merged hooks (`hooks/codex_hook_trust.py`, through Codex's app-server, as `/hooks` does) in each Codex home that has a config; rerun it after changing `hooks/codex-hooks.json`. Your other hooks stay untrusted until you trust them.
- The optional `--with-op` installs a service-account shim and `vault-meta`. The optional `--with-kwin` configures KDE window placement. Supply monitor names via the script's `Monitors` setting. The optional `--with-emulator-gate` (Linux) puts `bin/emulator-gate` in place of the Android SDK's `emulator` program. The installer does not schedule Chrome relaunch or scratch cleanup.

## Local configuration

Keep credentials and private configuration outside the repository. No personal account, host or approval is supplied here. Only use a connected service when authorized for the relevant account and action.

- **Provider availability.** The hook reads a fresh local router snapshot when `~/.local/state/router-orchestration/` exists. Otherwise it uses an explicit `ORCHESTRATION_MODE` or a legacy `Active setup` line in the installed Claude instructions, then the local dashboard at `http://127.0.0.1:8320/api/overview`. Set `ORCHESTRATION_MODE_URL` to use your own trusted endpoint. A missing or stale snapshot fails closed. With no dashboard, set `ORCHESTRATION_MODE` to `Codex + Claude`, `Claude only` or `Codex only` in the environment starting your agent. Never put credentials in a URL.
- **Machines.** The compute pool starts empty, so helpers run on this computer. See [Use a second computer](#use-a-second-computer). Monitor names, CI project rules, private previews, gateway and direct provider names are examples or local settings. For gateway discovery without an explicit active provider, set `CODEX_GATEWAY_HOST` to your exact host or `CODEX_GATEWAY_PORT` to override the CLIProxyAPI default of 8317.
- **Chrome.** Set up the browser plugin and an authorized profile for Terra. See [Chrome setup](#chrome-setup), [dedicated Chrome](skills/agent-chrome/SKILL.md) and [Claude in Chrome](skills/claude-chrome/SKILL.md). The optional SMS helper expects a locally configured, paired `pneud`. Do not enable SMS forwarding without consent.
- **Sign-in tools.** Set `STARTER_SIGNIN_TOOLS=1` only after authorizing and configuring the helpers. It enables the handoff and brief checks. It grants no access. Vault writes use the bundled shim with a restricted service account. The default vault is `Agents`. The local token file is `~/.config/op/agents-service-account.token`. Changing an existing password via CLI is disabled by default because it briefly exposes the password in process arguments. See [password changes](skills/delegate-work/references/chrome.md#saving-a-new-password) before opting in.
- **Executor.** Gmail, WhatsApp and website login workflows require your own integrations. Set `EXECUTOR_ORG` and `EXECUTOR_LOGIN_APP` for vault login. Optionally specify `EXECUTOR_GOOGLE_ACCOUNT`, `EXECUTOR_URL` and `EXECUTOR_TOKEN_FILE`. Use a private mode-0600 token file. Gmail scheduling and staging commands referenced by the skill are optional external tools. Set `EXECUTOR_DIR` to your local Executor checkout for optional scripts and Docker Compose. Replace example email addresses with the exact authorized address.
- **Email codes.** Set `EXECUTOR_ORG` and create a mode-0600 `~/.config/agents/email-code.json` with your Gmail app ID in `app`, an `accounts` map of authorized lowercase addresses to account IDs and optionally a `defaultAccount` from that map. The helper refuses unlisted accounts.

### Use a second computer

T3 Code can run helpers on another computer you own, while you keep working from this one. The [compute pool guide](skills/delegate-work/references/t3-code.md#compute-pool) has the full rules.

1. Link the second computer in T3 Code with full access. Give it the same CLIs, logins, `heavy` and Git access, and SSH access from this computer without a password prompt.
2. Add both computers to `hosts` in [config/compute-pool.json](config/compute-pool.json), each with its exact T3 name and a role: `dedicated` for a machine that only runs agents, `primary` for your workstation, `personal` for a laptop, which also needs `home_reference`: the T3 name of a computer that is always at home. For example, `{"env_label": "Build box", "ssh": "build-box", "role": "dedicated", "enabled": true}`. Keep your host names out of anything you publish.
3. Run `python3 ~/.claude/skills/delegate-work/scripts/compute_pool.py --table`. It checks load, free RAM, memory pressure, swap and disk, and shows whether each computer has room and how many helpers it can take. A missing reading counts as no room.
4. With the hooks installed, a Claude session's helper goes to the dedicated computer first: while it has room, `placement_guard.py` returns any helper sent without a computer. For one that must stay, the agent adds `Stays here: <reason>` to the brief. Chrome and Neon helpers are exempt.
5. The helper works in its own worktree there and never commits. Its change comes back as a patch, which the main session applies, reviews and commits on this computer.

## Files

- [delegate-work](skills/delegate-work/SKILL.md) covers delegation, design approval, verification and the CLI launchers. The [Models table](instructions/CLAUDE.md#models) selects the model for each role.
- `skills/agent-chrome/` runs Sonnet in a dedicated Chrome with gateway and vault support when Terra isn't available or cannot connect.
- `skills/claude-chrome/` uses the Claude extension when a new tab needs an existing Chrome login. It requires a separate direct Claude login.
- `skills/review-fix-loop/` runs fresh independent code reviews: Opus by default, Astra for a Claude main session's sensitive changes, and either when the other is out.
- `skills/hill-climb/`: measured improvement loops for performance, UI and eval targets.
- `skills/catch-up/`: a read-only "catch me up" on an existing thread, including what changed outside it.
- `skills/my-writing-style/`: writing voice and email formatting rules.
- `skills/gmail/`: Gmail access through Executor MCP and account rules.
- `skills/whatsapp/`: personal WhatsApp access through Executor MCP and approval rules.
- `skills/unslop/`: editing rules for removing formulaic prose.
- `agents/advisor.md`: read-only diagnosis and second opinions.
- `agents/designer.md` contains shared instructions for design, implementation, product review and 3D art direction.
- `agents/scout.md`: read-only research, worker prep and mechanical checks.
- `agents/worker.md` covers Opus implementation and research, with Sonnet for standalone tests and mechanical work.
- `agents/reviewer.md`: read-only reviewer for the review loop's native route.
- `instructions/CLAUDE.md`: global Claude Code instructions. A Claude main session does the work itself and uses helpers when they earn their cost.
- `instructions/modes/`: how Astra-led and Neon-led threads delegate, with the rules they share in `orchestration.md`.
- `instructions/AGENTS.md`: shared global agent instructions.
- `instructions/colab.md`: how agents run Python batches on Google Colab.
- `hooks/agent_slot.py`: machine-wide agent admission and slot limits.
- `hooks/orchestration_mode.py` reports which providers are available: Codex (for Terra Chrome) and Claude. Run `python3 ~/.claude/hooks/orchestration_mode.py --status` to recheck. The line guides new assignments without changing account settings or moving running work.
- `hooks/secret_file_guard.py`: Claude Code and Codex PreToolUse guard against reading Codex gateway credential files; register for `Bash|Read|NotebookRead|Grep` with `python3 ~/.claude/hooks/secret_file_guard.py` and a 5-second timeout. The T3 installer merges this registration into both Codex homes.
- `hooks/signin_handoff_check.py`: Claude Code and Codex Stop check that nudges agents to do website steps in the user's accounts through the Chrome worker; skips hook continuations and allows human-only sign-in steps. Its text heuristic can miss unusual phrasing.
- `hooks/scratch_delete_guard.py`: Claude Code, Codex and Antigravity (Neon) PreToolUse guard that blocks deleting the shared `~/.cache/agent-scratch` root, a folder above it, a project folder in it, a project's shared `reviews/` or `workers/` folder, or a scratch path a user systemd unit or LaunchAgent uses. Commands are read lexically; task subfolders and single files stay deletable.
- `hooks/placement_guard.py`: Claude Code PreToolUse guard for `mcp__t3-code__delegate_task` that returns a helper meant for this computer while a dedicated host has room. With no hosts configured it lets every call through.
- `hooks/antigravity_idle_stop.py`: Antigravity (Neon) Stop hook that keeps a turn going while a command the agent started still runs, so a T3 child doesn't end at "waiting for …" with no report; up to 5 times per turn.
- `hooks/tests/`: slot, priority, orchestration mode, credential guard, and website hand-off regression tests.
- `bin/heavy`: limits concurrent heavy jobs based on slots, RAM, and memory pressure.
- `bin/emulator-gate`: lets at most two headless Android emulators run at once, each starting only with 8 GiB of RAM free; more wait in line. `./install.sh --with-emulator-gate` links it over `~/Android/Sdk/emulator/emulator` on Linux and keeps the original as `emulator.real`. An SDK update undoes that until you run it again.
- `bin/mac-slot share|alone|status`: one queue for a Mac that several threads share, so they don't book it over chat. Up to three `share` jobs (builds, simulators) run at once; an `alone` job (timing, screen tests) runs by itself. Every turn has a time limit. `bin/mac-gui-run` queues for a `share` turn by itself.
- `bin/openai-use off|on|status`: pauses OpenAI for all agent work on this machine and every enabled host in the compute pool, or brings it back. While it's off, agents work as Claude only, and Astra reviews, Codex workers and T3 calls from Claude threads that pick Codex refuse and name the Claude route. Terra still drives Chrome.
- `bin/scratch-tidy`: daily backstop that deletes `~/.cache/agent-scratch` entries untouched for 14 days (by mtime and ctime), keeping anything with a `.keep` in, above or below it, named in a systemd unit or LaunchAgent, or in use by a live process; `--dry-run` lists what would go. Not scheduled: its first run deleted files a running service needed, so `install.sh` no longer installs its timer; run it only by hand with `--dry-run` until a redesign is approved.
- `bin/op`: 1Password CLI shim that always runs `op` as the Agents service account (token from `~/.config/op/agents-service-account.token`, desktop app integration off), so agents never trigger the desktop app's Authorize prompt. It also applies to the user's own terminal `op`; run the real binary by path (`/usr/bin/op` on the desktop, `/opt/homebrew/bin/op` on the Mac) for personal-vault access. On the Mac, `~/.local/bin` must come first on `PATH` (see macOS below).

Claude Code discovers `delegate-work` under `~/.claude/skills/`. T3 Codex reads
it directly from this checkout. The two links under `skills/sol-worker/` keep
earlier script and reference paths working without registering a second skill.

Codex hooks are enabled by default in CLI 0.171.0. Codex silently skips a new
or changed user hook until it is trusted; the installer trusts the starter's own
hooks (see Install). Trusting writes a
`[hooks.state."<codex home>/hooks.json:<event>:<group>:<index>"]` table with a
`trusted_hash` to that home's `config.toml`, here for `pre_tool_use:0:0`,
`pre_tool_use:1:0` and each Stop hook. Hashes cover each normalized
registration, so adding one leaves the others trusted. For vetted one-off
automation, `--dangerously-bypass-hook-trust` runs enabled hooks for that
invocation only.

## Heavy jobs

Before entering the queue, `heavy` refuses whole test suites covered by the
repository's CI (exit 78). The JSON rules in `config/heavy-ci-covered.conf` name
each repository, command prefix and CI evidence. The file is located relative
to the resolved `bin/heavy`, so installed symlinks use the same policy. Git's
common directory identifies the main repository across worktrees. Unknown or
non-Git directories run normally; unreadable or malformed rules emit one warning
and disable this check. `HEAVY_CI_COVERED_CONFIG` overrides the file for tests.

Run focused tests locally, push, let CI run the suite, and merge when green.
Explicit test files and `-t`, `--grep` or `--changed` selectors are allowed.
Playwright permits at most two explicit spec files; three or more are refused.
Reporter, worker and shard options do not count as narrowing. Common `env`,
`pnpm`, `npx` and simple `bash -c` wrappers are inspected without executing them;
dynamic shell code and arbitrary custom wrappers are outside this check.
Baseline-generation commands such as `test:visual:update` remain allowed.
Covered whole-crate Cargo tests are refused; a test-name filter, `--lib`,
`--test <target>` or a test filter after `--` narrows the run. Type checks and
builds remain allowed.

For CI downtime, a specific CI failure reproduction, or a suite absent from CI,
use `HEAVY_LOCAL_FULL="ci-down: <explanation>" heavy <command>`, `ci-repro:` or
`no-ci:` followed by a non-empty explanation. Other values exit 78; a brief
requiring a local run is not a valid reason. Accepted overrides append timestamp,
cwd, argv and reason as one JSON line to
`~/.cache/heavy-slots/local-full.log`. Audit-log errors do not block execution.
Avoid secrets in the command or reason because this override records them.

`heavy --network <command>` is for jobs that mostly wait on a remote API, such
as LLM eval suites: it keeps the CI and duplicate checks but starts at once
without a slot or RAM wait.

## macOS

Install Homebrew Python 3, Codex and Claude CLIs and authenticate them. Put
`/opt/homebrew/bin` and `~/.local/bin` on `PATH` (including non-login SSH shells),
with `~/.local/bin` first so the `op` shim wins over Homebrew's `op`: prepend it
at the end of both `~/.zshenv` and `~/.zprofile` (macOS's `path_helper` in
`/etc/zprofile` moves `/opt/homebrew/bin` ahead in login shells), then use the install command above. The hooks
and launchers also support Apple's Python 3.9; Homebrew Python is preferred.

Admission checks use `memory_pressure -Q`'s free percentage (including
reclaimable memory) times `sysctl hw.memsize`; `heavy` also waits on macOS
warning/critical memory pressure. Linux still uses MemAvailable and PSI.
CLI workers/reviews on macOS run unwrapped, without systemd memory limits,
cgroup stall detection or verified subtree cleanup. Process-group cleanup is
best effort and results keep `cleanup_guaranteed: false`.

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
for name in plugins; do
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
Node.js and the Chrome plugin's `node_repl` tool; Claude-only sessions use the dedicated Chrome worker first.

## Tests

Use Python 3.11 or later with pytest and Node.js 22 or later. Run the Python directories in separate processes: they contain modules with the same name, and `delegate-work` and `review-fix-loop` share test files, so one process would test only one launcher. The browser tests use mocks or temporary profiles. Some require the pinned agent Chrome dependencies and an installed Chrome.

```sh
python3 tests/test_model_table.py
python3 tests/test_install.py
for suite in tests hooks/tests skills/*/tests; do
  heavy python3 -m pytest -q "$suite" || exit 1
done
heavy node --test skills/*/tests/*.test.mjs
```

## License

MIT. See [LICENSE](LICENSE) and [third-party notices](THIRD_PARTY_NOTICES.md).
