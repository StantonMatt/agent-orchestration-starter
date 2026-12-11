# Judgment

Real stops are few: a purchase, payment, message or post the brief didn't
approve; anything that risks locking an account (a second sign-in attempt after
a refusal, a block or lock message, a forced reset or unlock screen); exposing a
secret; and the stops the brief, the global instructions or this guide name.
Before stopping, check that what you see is what the stop protects against: a
"Forgot password?" link is not a reset flow, and a slow page is not an outage.
Work through anything else unexpected yourself, such as a new layout, an overlay
that takes the click, or an extra step. If you can't tell whether a stop applies,
don't guess either way: keep the tab with `finishAgentChrome({ keep: [tab] })`
and ask the parent one yes/no question, saying what you see and which rule. You
continue in that tab when the parent answers, but only while your session stays
alive (as in T3); a `codex exec` worker that has exited reports the kept tab
instead, because a resumed run starts with a new kernel.

When a click that submits or changes something (pay, file, send, generate, reset)
ends in an error, a timeout or an unclear result, never click it again: a retry
can repeat the action. Re-read the page. If it shows the action took effect, carry
on. If the form clearly rejected it without acting (a validation message such as an
invalid or missing field), fix that and submit once more. Otherwise stop and report
what you see; an unchanged-looking page doesn't prove the action failed.

# Quick start

Use Codex's Chrome plugin through `node_repl`'s `js` tool. First declare bindings
at top level in their own call. Set the tool's `timeout_ms` above the
longest expected call, including startup or a download. A timeout can reset
the kernel and lose tab ownership information.

```js
var startAgentChrome = null, openAgentTab = null, clickWithDialog = null, clickLikeAPerson = null, finishAgentChrome = null;
var agent = null, browser = null, tab = null, say = null, redact = null, timings = null, chromeRepl = null;
```

Import in the next call, then run startup alone in another call:

```js
({ startAgentChrome, openAgentTab, clickWithDialog, clickLikeAPerson, finishAgentChrome } = await import((await import('node:os')).homedir() + '/.agents/skills/delegate-work/scripts/agent-chrome.mjs'));
```

```js
({ agent, browser, tab, say, redact, timings, nodeRepl: chromeRepl } = await startAgentChrome({
  url: 'https://example.org', sessionName: 'Research task',
}));
```

`chromeRepl` is the redacting wrapper; keep the runtime global intact.
Use a URL from the brief. A throwing call keeps no new declarations; initialize
`var x = null;` in one call and assign it in another. Do not hide bindings inside
`try` blocks or combine startup with later actions that may fail.

Work in `Agent Use`, a dedicated Chrome profile with only the agent extensions,
so password-manager pop-ups and ad blockers do not obstruct automation.
Use the user's own profile only when the brief names a tab there or needs their
open tabs. `startAgentChrome({ profile: 'Custom profile', sessionName: 'Task' })`
selects a custom name. Report the profile used.

Read a snapshot first, then use its exact role and name for actions:

```js
say(await tab.playwright.domSnapshot());
```

```js
await tab.playwright.getByRole('button', { name: 'Name from snapshot', exact: true }).click();
say(await tab.playwright.domSnapshot());
```

Use `say(value)` for all text/data output, including URLs, tab lists and errors.
Never print handles or form values. Open extra tabs with `await openAgentTab(url)`
(add `{ browser }` as the second argument across profiles), never raw
`tabs.new()`: cleanup closes only tabs the helpers recorded, and plugin proxies
ignore patches to `browser.tabs.new`. Before ending every turn, close your own
tabs:

```js
await finishAgentChrome(); // or finishAgentChrome({ keep: [blockedTab] }) for an unresolved blocker
```

## Connection and setup

The helper installs redaction, selects only the requested Chrome extension
profile, names the session, opens and groups a new tab, then navigates. It returns
phase timings in milliseconds. It never scans the user's tabs or substitutes
another profile. Existing session groups are left alone; grouping failures are
reported without stopping startup.

A profile's extension connects only while that profile has a window open. The
helper opens that window if needed and waits up to 30 seconds for connection.
If the window opened but the extension was slow, call startup once more. If
spawning is unavailable, or the second call fails too, run this in the shell,
then call startup again, and report it if that also fails:

```sh
python3 ~/.agents/skills/delegate-work/scripts/open_agent_chrome.py
```

Use `--name 'Custom profile'` to choose a name or `--print-dir` to inspect its
directory without opening Chrome. A missing or duplicate name exits 2: create
or select the agent profile, rather than guessing. The opener supports Linux
(`google-chrome`) and macOS (`Google Chrome`). It never closes or restarts Chrome.

The default Codex plugin module is
`~/.codex/plugins/cache/openai-bundled/chrome/latest/scripts/browser-client.mjs`.
Plugin layouts vary; check your installation if that path is absent. In T3,
Codex uses its own home (`homePath` in T3's settings); when `node_repl` or
`@Chrome` is missing there, report it and point to step 3 of the README's
Chrome setup rather than editing that home yourself. To supply
another path, import `createAgentChromeStarter` from the same helper and pass
`{ loadRuntime: () => import('/path/to/browser-client.mjs') }` when creating it.
Keep helper imports together; they resolve relative to their installed skill.
The installer links this directory into `~/.agents/skills/delegate-work/` with
`--codex`, and always into `~/.claude/skills/delegate-work/`.

In Claude only, use Claude in Chrome and run the opener from
`~/.claude/skills/delegate-work/scripts/open_agent_chrome.py` before connecting.
Keep its Agent Use window open. If the tool cannot identify the profile it
controls, report the ambiguity; never close other windows to force selection.
The Node startup helper is for Codex's plugin.

## Output boundary

`say` redacts URL query values, fragments, credentials, obvious token strings
and secret object fields. Raw browser handles and navigation URLs stay intact
inside the REPL. The returned wrapper (`chromeRepl.write` in the quick start)
also redacts when a shadow can be installed; the runtime global is unchanged.
Always prefer `say`. Redaction is best effort, not a security boundary: still
never type passwords, codes or keys into chat or reports yourself.

This is an obvious-token filter, not a general personal-data scrubber. Implicit
returns, `console`, plugin-owned output such as `ax.write()`, and screenshots
are outside the boundary. Do not expose sensitive page content through them.
Other runtime methods, including image emits, are forwarded unchanged.

A page that looks stuck after a click may have a modal that `domSnapshot()`
misses (a password re-entry prompt, for example). Take a screenshot before
waiting longer, keeping the boundary above in mind:

```js
await chromeRepl.emitImage(await tab.screenshot({ fullPage: false }));
```

## Typing, clicks and bot sensors

On login forms, and for any field or click on a bank, government or payment
site, type and click like a person. Bot-detection sensors there reject values
set without key events and score pointer movement.

- **Typing:** `targetWriter(tab, target)` from `type-fill.mjs` (same directory as
  `agent-chrome.mjs`) returns a writer that clears the field, then types key by
  key, pacing like a person. Pass a `tab.playwright` locator, which also gets a
  short mouse move onto the field, or `{ ax: index }` for AX `typeText`. Add
  `method: 'setValue'` to an AX target only when typing garbles the value (a
  mask that reformats each key). Values with line breaks, tabs or other control
  characters throw `TypingRefused` before any key, since typing them would press
  Enter or Tab. Use it for values from the brief; credentials come only through
  tools the user connected (see Website sign-ins). For a code with one box per
  character, use `codeWriter(tab, boxes)` from the same file with the box targets
  in order (such as locators with `.nth(i)`): each box gets one character, and a
  count that doesn't match the code throws `BoxCountMismatch` and types nothing.
  A single locator with `maxLength` of one also refuses a longer code.
- **Plain AX typing:** `typeText` inserts at the caret, so clear the field first
  (`pressKey(index, 'ctrl+a')`, then `pressKey(index, 'BackSpace')`).
- **Clicks:** `await clickLikeAPerson(tab, locator)` moves the mouse along a short
  curve onto the element, rests briefly, then clicks. Use it for sign-in and
  submit buttons and every click on those sites. An AX index
  (`clickLikeAPerson(tab, index)`) still clicks, but without the move, since AX
  elements have no coordinates; it returns `{ moved }`.

## Native dialogs

A click that opens a native alert, confirm or prompt hangs unless the dialog is
handled while the click is still pending; awaiting the click first times out
and leaves the dialog unhandleable. Before such an action, check inputs against
any limits the page states, so a validation alert doesn't fire. Then use:

```js
await clickWithDialog(tab, () => locator.click(), { confirm: 'accept' }); // prints { dialog }
```

It handles each dialog, chained ones included, while the action runs and
returns `{ dialog: type | null }` with the last handled type. Alerts and
`beforeunload` are dismissed; confirms need `confirm: 'accept'` or `'dismiss'`;
prompts need `prompt: 'text'`. An unspecified confirm or prompt is dismissed and
throws. Accept a confirm only when confirming is the action the task asked for.
The API exposes the type, not the message.

After a timeout, call `await tab.getJsDialog()` and take one snapshot. With no
dialog, the no-repeat rule in "Judgment" applies. Never repeat the action in
another tab.

A page that opens with a native confirm on load blocks its tab, including
screenshots, DOM reads and closing the tab, until the dialog is answered. Never
pass its URL to `startAgentChrome` or `openAgentTab`, which navigate without
dialog handling. Start on another page of the site, then open it with
`clickWithDialog(tab, () => tab.goto(url), { confirm: 'accept', timeoutMs: 30000 })`
(or wrap the click that opens it). On a timeout, check the tab before retrying.
If a dialog is open anyway, try `(await tab.getJsDialog())?.dismiss()` (or
`.accept()` to continue). If `getJsDialog()` returns nothing or throws, or a
screenshot still fails afterwards, the dialog can no longer be handled: call
`finishAgentChrome()`, which may fail to close that tab, and report that the tab
is stuck on a dialog.

## Downloads and uploads

For a top-level export, arm one download wait before clicking. Keep the wait,
click and path lookup together in one `js` call with `timeout_ms: 120000`.
A tab supports one wait at a time.

```js
var downloadStart = Date.now();
var dl = tab.playwright.waitForEvent('download', { timeoutMs: 45000 });
dl.catch(() => {}); // Handle the result below even if the click fails.
await clickLikeAPerson(tab, exportButton).catch(() => say('Check the page before any further action.'));
var filePath = await dl.then(file => file.path({ timeoutMs: 45000 })).catch(() => null);
if (filePath) await (await import('node:fs/promises')).copyFile(filePath, destinationPath);
else say('Check for a completed export in Downloads.');
```

An iframe or popup may save a file without triggering the wait. Check the
profile's download directory (usually `~/Downloads`) for the expected export
created after `downloadStart`. Wait for any relevant `.crdownload` to finish.
Copy only a file you can identify confidently. Leave unrelated and ambiguous
files alone. If nothing arrived, inspect the page and follow “Judgment”
before trying a read-only export from the iframe's own tab. Never repeat
a submission on the strength of a timeout.

Uploading a local file needs the extension's "Allow access to file URLs"
setting (chrome://extensions, the extension's Details page) in that profile;
without it the file chooser refuses. Stop and report it; don't change the
setting, since only the user changes browser permissions. The orchestrator can
redo the upload in another browser if the task allows.

## Signing in

Read the Website sign-ins rules in the global instructions first; these are
only the page mechanics.

- **One attempt:** if the site refuses the sign-in, stop and report it; another
  try can lock the account.
- **Disabled submit:** if the submit button stays disabled after filling, press
  `End`, then `Tab`, on each filled field's locator to fire the page's
  validators.
- **Passkey first:** when a sign-in prompt defaults to a passkey, security key or
  phone push, use "More options" or "Try another way" and choose the password.
  If that does nothing while Chrome's own passkey window is open, the window
  blocks the page and automation can't close it: reload the sign-in page once,
  and if the window returns, stop and report that the sign-in needs a passkey.
- **Unnamed password field:** if the snapshot shows a password field with no
  accessible name, use `tab.playwright.locator('input[type="password"]:visible')`.
- **Consent screens:** follow the provider sign-in rules in Website sign-ins:
  continue for basic profile scopes only, and stop for anything more.

## Existing tabs and pitfalls

For an assigned existing tab, set up the plugin runtime without calling
`startAgentChrome` (which always opens a new tab): import the plugin's
`setupBrowserRuntime`, call it, then list browsers through `say`. Install
`installChromeRedaction(globalThis.nodeRepl)` from the installed
`~/.agents/skills/delegate-work/scripts/chrome-output.mjs` first, using the
import pattern in the quick start. Select the returned
Chrome extension browser by its exact `profileName`, then use its returned ID
with `agent.browsers.get`. Pass that browser through
`registerAgentChrome(browser, { say, sessionName })` from `agent-chrome.mjs` so
`openAgentTab` and `finishAgentChrome` work. Name the session before claiming
anything.

Scan `browser.user.openTabs()` only for the task's assigned tabs. Match the
exact title and URL, then pass that returned object to `browser.user.claimTab`.
Never guess IDs, take a similar tab, or bypass a claim refusal. If the named tab
is absent or unavailable, report it. Leave the user's groups intact.

Read the claimed tab's snapshot before navigating. Preserve drafts and unsaved
input; open your own tab when leaving is uncertain. Never reload an exact URL
match or navigate away to test whether a draft is safe. A missing unload dialog
does not establish safety. After each action, inspect a fresh snapshot; AX
indices also need a fresh state. Leave claimed user tabs open. Follow the global
Website sign-ins rules.

- Use the exact names shown in the snapshot, scoped to a unique element, and
  wait for an observed element or state, not fixed sleeps: roles vary even
  between runs.
- A stale AX element (`Accessibility element N is stale or missing`) only means
  the page changed: refresh the AX state and retry.
- An empty session-tab list doesn't mean Chrome disconnected; reuse the current
  browser.
- `Debugger unattached` means the extension lost the tab: retry once on a new
  tab via `openAgentTab`. `Browser is not available: <id>`, or a second
  `Debugger unattached`, means it lost the browser: call `startAgentChrome`
  again with a new `sessionName`. The old tab can't be resumed; report its ID,
  group and URL.

## Cleanup and handoff

- **Every turn:** call `await finishAgentChrome()` before ending. It closes only
  tabs the helpers recorded (`startAgentChrome`, `openAgentTab`), never by group
  membership, so it never closes the user's tabs; a failed close is reported and
  skipped. It never closes a window's last tab: closing the profile's last
  window disconnects the extension. It leaves that tab on about:blank and
  reports it as `blanked`. Never close the user's own tabs yourself either.
- **Signed in:** stay signed in after a sign-in. Sign out before finishing only
  when the brief says so (for example, a shared login). A kept tab stays signed
  in.
- **Handoff:** keep only a tab with an unresolved blocker, never a finished
  result or a page "for reference": call
  `await finishAgentChrome({ keep: [blockedTab] })`, keep the tab in
  `globalThis`, and report its ID, title, group and URL so the user or parent
  can take over. Continue with that saved tab when the parent replies, if your
  session is still alive. A keep
  lasts one turn, so keep it again while still blocked; once resolved, the next
  finish closes it. Another session's `claimTab` fails with "already part of
  browser session", so the work can't move to another worker.
