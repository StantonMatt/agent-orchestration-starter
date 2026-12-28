# Judgment

Require explicit authorization for the account and task before signing in, accepting terms, using personal details or making account changes. Preserve narrower limits from the user.

Real stops are few: a purchase, payment, message or post the brief didn't
approve; anything that risks locking an account (a second sign-in attempt after
a refusal, a block or lock message, a forced reset or unlock screen); exposing a
secret; and the stops the brief or this guide name. Before stopping, check that
what you see is what the stop protects against: a
"Forgot password?" link is not a reset flow, and a slow page is not an outage.
Work through anything else unexpected yourself, such as a new layout, an overlay
that takes the click, or an extra step. If you can't tell whether a stop applies,
don't guess either way: keep the tab with `finishAgentChrome({ keep: [tab] })`
and ask the parent one yes/no question, saying what you see and which rule. You
continue in that tab when the parent answers in this thread.

**Human checks.** When authorized, handle checkbox CAPTCHAs on any page, not
only at sign-in: reCAPTCHA "I'm not a robot", hCaptcha, Cloudflare Turnstile or
"Verify you are human", and a single "Confirm it's you"/"Continue" button or
press-and-hold. Before giving up on a page that shows one, call
`await passHumanCheck(tab)` with `timeout_ms: 60000`. A notice inside the
widget, such as "This site is exceeding reCAPTCHA Enterprise free quota" or
"for testing purposes only", is not a block. It returns `passed` (carry on),
`none` (no widget found; if the screenshot shows one, click its box with
`clickLikeAPerson` and look again), `challenge` (an image, audio or puzzle test)
or `failed`. On `challenge` or `failed`, never click again: keep the tab with
`finishAgentChrome({ keep: [tab] })` and report it as a handoff, so the user can
solve it in that tab. If your browser rules need a confirmation at the moment of
the click, keep the tab and ask for it the same way, naming the site and the
check; never skip a check silently. `finishAgentChrome` itself keeps any tab
still showing an unsolved check; `finishAgentChrome({ close: [tab] })` closes one
the task no longer needs. Never use a CAPTCHA-solving service: it hands the
session to a third party.

When a click that submits or changes something (pay, file, send, generate, reset)
ends in an error, a timeout or an unclear result, never click it again: a retry
can repeat the action. Re-read the page. If it shows the action took effect, carry
on. If the form clearly rejected it without acting (a validation message such as an
invalid or missing field), fix that and submit once more. Otherwise stop and report
what you see; an unchanged-looking page doesn't prove the action failed.

# Quick start

Keep the returned `say` and `nodeRepl: chromeRepl` bindings for redacted output. Never print credentials, codes, raw account data or secrets. For manual setup, call `installChromeRedaction(globalThis.nodeRepl)` from `chrome-output.mjs` and use its returned bindings.

Use @Chrome in `node_repl`'s `js` tool. Keep declarations at top level; a throwing
cell loses its bindings. Run helper acquisition alone, then inspect/fill next cell.
A call is cut at 30 s by default, which resets the kernel and loses every binding
and tab: give any call that can wait longer (email or SMS codes, downloads,
`clickLikeAPerson`, which waits up to 30 s) a `timeout_ms` above its longest wait.
Give `startAgentChrome` 60 s, or 240 s if Chrome may be relaunching overnight.

```js
var { startAgentChrome, openAgentTab, clickWithDialog, clickLikeAPerson, lookAtPage, passHumanCheck, finishAgentChrome } = await import((await import("node:os")).homedir() + "/.claude/skills/delegate-work/scripts/agent-chrome.mjs");
var { agent, browser, tab, say, timings, nodeRepl: chromeRepl } = await startAgentChrome({ url: "https://SITE_FROM_BRIEF", sessionName: "🔎 Task name" });
var { openVaultLogin, lastVaultLogin } = await import((await import("node:os")).homedir() + "/.claude/skills/delegate-work/scripts/vault-login.mjs");
var login = null, vaultError = null;
login = await openVaultLogin(tab).catch(e => (vaultError = e, null));
```

Share the Agent Use window. Leave its starter tab alone. Each task opens its
own tabs in its own group. Never close the shared window or another task's tabs.
Open extra tabs with `await openAgentTab(url)` (add `{ browser }` as the second
argument across profiles), never raw `tabs.new()`: cleanup closes only tabs it
recorded, and plugin proxies ignore patches to `browser.tabs.new`. Click with
`clickLikeAPerson(tab, locator)`, which handles native dialogs (policy below);
for any other action that may open one, use `clickWithDialog(tab, () => action)`.
Look at a page with `await lookAtPage(tab)`: it prints the DOM snapshot and the
page's frames, flags any CAPTCHA, and shows a viewport screenshot. Use it on a
new page, whenever a snapshot shows an iframe, after a click that didn't do what
you expected, and before you report a blocker or give up on a tab; a bare
`domSnapshot()` is fine for quick reads in between. `clickLikeAPerson` shows a
screenshot by itself when its click leaves the page unchanged, and
`finishAgentChrome` shows each tab it keeps.
Before ending every turn, call `await finishAgentChrome()`, or
`await finishAgentChrome({ keep: [blockedTab] })` for an unresolved blocker.
`startAgentChrome` and `openAgentTab` mark Chrome in use, and `finishAgentChrome`
clears the mark unless it keeps a tab. The overnight relaunch onto a new Chrome
version waits while a mark is under 2 hours old, and a start or new tab during
a relaunch waits for it to finish. The manual `registerAgentChrome` path marks it
only when given a `sessionName`; the `cua` fallback doesn't. When a tool refuses an outdated Chrome,
call `finishAgentChrome()`, run `~/.local/bin/chrome-relaunch-when-quiet --now`,
then start again; that is not a blocker to report. If it skips, retry later in
the task; tell the user only if the task can't wait.

If `vaultError` is set, follow its code under "Signing in". For `sign_in_with`,
click only the named provider's button, then call `openVaultLogin(tab, { account })`
on the provider's page with the same catch pattern.

```js
var { waitForEmailCode, lastEmailCode } = await import((await import("node:os")).homedir() + "/.claude/skills/delegate-work/scripts/email-code.mjs");
var since = new Date(); // immediately before the action that sends the email
// Send the email in its own cell, then acquire the handle alone:
var email = null, emailError = null;
email = await waitForEmailCode({ site: tab, since }).catch(e => (emailError = e, null));
```

Passwords, keys and codes never go into chat, reports, briefs, files, commits or
memory; the helpers fill them so they never pass through you. Snapshot before
filling. A page that looks stuck after a click may have a modal `domSnapshot()`
misses (Facebook's password re-entry did): screenshot before waiting longer. For
sign-in or two-factor prompts that default to a passkey or push, see "Signing in"; for a
new or changed password, "Saving a new password" before submitting. Read the rest
only when something fails or the task needs user tabs.

# Setup reference

Verified against plugin 26.917.62051 (`chrome/latest`; the matching
`browser/26.917.62051` package has the same API); setup, claiming, grouping and
draft loss were tested live on 2026-10-21. The quick-start helper opens, groups
and navigates a new tab in the requested profile only, returns phase `timings` in
milliseconds, and never scans user tabs. If node_repl cannot spawn the profile
opener, run the command in its error through the shell, then call it again.

Manual setup for troubleshooting follows; keep these bindings across calls:

```js
const { installChromeRedaction } = await import((await import("node:os")).homedir() + "/.claude/skills/delegate-work/scripts/chrome-output.mjs");
const { say, nodeRepl: chromeRepl } = installChromeRedaction(globalThis.nodeRepl);
const { setupBrowserRuntime } = await import((await import("node:os")).homedir() + "/.codex/plugins/cache/openai-bundled/chrome/latest/scripts/browser-client.mjs");
const agent = await setupBrowserRuntime();
const { registerAgentChrome, openAgentTab, finishAgentChrome, clickWithDialog } = await import((await import("node:os")).homedir() + "/.claude/skills/delegate-work/scripts/agent-chrome.mjs");
const browsers = await agent.browsers.list();
say(browsers);
```

Use `say` for safe summaries. Raw writes, console output, `ax.write()`, screenshots
and implicit return values bypass masking. Move a popup into a normal tab like this.

```js
const popupUrl = await popup.url();
const normalTab = await openAgentTab(popupUrl);
say({ origin: new URL(await normalTab.url()).origin });
```

Work in the agents' own Chrome profile, "Agent Use" (the `extension` browser with
`family === "chrome"` and `profileName === "Agent Use"`). It has only the agent extensions, so
password-manager pop-ups and ad blockers stay out of the way, and provider
sign-ins ("Continue with Google/GitHub") happen there too. Use the user's own
profile only when the brief names a tab there, and say which profile you used.

Uploading a local file needs the ChatGPT extension's "Allow access to file URLs"
in that profile (chrome://extensions → ChatGPT → Details); without it the file
chooser refuses, naming that setting, and `evaluate` can't inject a file. Stop
and report it; don't change the setting, since only the user changes browser
permissions; the orchestrator can redo the upload in another browser signed in
through the vault.

A profile's extension connects only while that profile has a window open.
If loading `browser-service.mjs` fails, report the missing module and version.
Opening windows cannot repair a missing plugin.
If `startAgentChrome` reports no Chrome extension after polling, report the
connection failure to the orchestrator. Don't open more windows or switch profiles.
For manual setup only, if Agent Use isn't listed and the opener hasn't run,
run `python3 ~/.claude/skills/delegate-work/scripts/open_agent_chrome.py`:
it reuses Agent Use if already open or starting, opens it if needed, and exits 2
when no Agent Use profile exists (then report Agent Use unavailable). It exits 3
rather than start Chrome outside the desktop session, where Chrome would lose
every saved sign-in: report that Chrome needs opening. Give the
extension a few seconds to connect, then list browsers again. Never close or
restart a running Chrome: it holds the user's own windows. Use the selected
browser's returned ID, not a guessed ID:

```js
const sessionName = "🔎 Task name";
const browser = registerAgentChrome(await agent.browsers.get(chromeInfo.id), { say, sessionName, profile: chromeInfo.profileName });
await browser.nameSession(sessionName); // before opening or claiming anything
const userTabs = await browser.user.openTabs(); // only for a brief naming a tab here
say(userTabs);
say(await browser.tabs.list()); // this session's tabs; may be empty
```

Look at the user's tabs only when the brief names one: scan, then claim that
exact match. Otherwise open a new Agent Use tab with the quick-start helper.
`openAgentTab` groups agent-created tabs in the plugin's assigned group or a new
one; the user's standing preference authorizes `management` for this. Claiming
changes nothing: leave claimed user tabs in their group, or ungrouped. Never
modify shared groups (other people's organization) or bypass a management
refusal (the browser's own policy).

- **Explicit mention:** it wins over the scan. Choose its exact `openTabs()` object by
  title/URL (and recency/group if needed). For a plugin tab mention, match `browserId`
  to `metadata.extensionInstanceId`, then the decoded `tabId`, title and URL to
  `providerTabId`, `title` and `url`. If no exact match remains or the claim fails,
  report it unavailable; never guess an ID or substitute a tab, since either could
  act in the wrong user tab.
- **Otherwise:** `pickTab` matches exact URL, then origin/path, then domain, newest
  `lastOpened` first, from a fresh scan. Parallel workers scan only for their assigned
  pages or sites. If `claimTab` fails (for example, another session holds the tab),
  report the error. Use the example below only when a new tab is acceptable.

```js
const management = await browser.capabilities.get("management");
const report = (message) => say(message);
const chromeTabFor = async (info) => {
  // Observed providerTabId format: JSON [browser instance, Chrome tab ID].
  const provider = JSON.parse(info.providerTabId);
  const id = Array.isArray(provider) && provider.length === 2 ? Number(provider[1]) : NaN;
  const row = (await management.tabs.query({})).find(t => t.id === id);
  if (!Number.isSafeInteger(id) || !row || row.url !== info.url || row.title !== info.title)
    throw new Error("Tab identity changed or provider format unsupported; rescan");
  return row; // never derive a Chrome ID from the opaque Tab.id
};
const openTab = (url) => openAgentTab(url, { browser });
const sameUrl = (info, url) => { try { return new URL(info.url).href === new URL(url).href; } catch { return false; } };
const pickTab = async (url) => {
  const target = new URL(url);
  const rank = (info) => {
    try {
      const u = new URL(info.url);
      return u.href === target.href ? 3 :
        u.origin === target.origin && u.pathname === target.pathname ? 2 :
        u.hostname === target.hostname ? 1 : 0;
    } catch { return 0; }
  };
  return (await browser.user.openTabs()).filter(info => rank(info) > 0)
    .sort((a, b) => rank(b) - rank(a) || (b.lastOpened || "").localeCompare(a.lastOpened || ""))[0];
};

// targetUrl comes from the brief.
const candidate = await pickTab(targetUrl);
let tab, claimed = false;
if (candidate) {
  try {
    tab = await browser.user.claimTab(candidate);
    claimed = true;
  } catch (error) {
    report(`claimTab failed (${error.message}); opening a new tab`);
  }
}
if (!claimed) tab = await openTab(targetUrl);
say(await tab.playwright.domSnapshot());
```

A claimed tab has not been navigated. If it isn't at `targetUrl`
(`!sameUrl(candidate, targetUrl)`), read that snapshot first. Look for unsaved input, a
draft or anything uncertain, then navigate in a separate call:

```js
if (unsafeToLeave) tab = await openTab(targetUrl); // leave the user's tab intact
else await tab.goto(targetUrl);
```

Never reload an exact-URL match or probe safety by navigating away: both can lose
the user's unsaved input. Live tests lost drafts both without a guard and with a
confirmed `beforeunload` handler, and `getJsDialog()` returned `undefined` both
times, so a missing dialog does not prove a tab is safe. If a `beforeunload`
prompt appears, cancel leaving and use `openTab`.

Downloads: the extension lets a tab download only while
`tab.playwright.waitForEvent("download")` is waiting. A plain click on a top-level
export saves nothing (no file in ~/Downloads, no entry in Chrome's download
history); iframe exports are different (below).
Start one wait per file before the click, then copy the file from the path it
returns, all in one `js` call with `timeout_ms: 120000` (see the 30 s cut in
"Quick start"; one bank lost two sessions to it). Never arm a wait in one
call and click in the next.

```js
var downloadStart = Date.now(); // for the fallback below; the click and wait don't throw, so it survives
var dl = tab.playwright.waitForEvent("download", { timeoutMs: 45000 });
dl.catch(() => {}); // a timeout is handled below, not as an unhandled rejection
await clickLikeAPerson(tab, EXPORT_BUTTON_LOCATOR).catch(e => say("Click failed: " + e.message)); // dialog options go third
var filePath = await dl.then(d => d.path({ timeoutMs: 45000 })).catch(() => null);
if (filePath) await (await import("node:fs/promises")).copyFile(filePath, DESTINATION_PATH);
else say("Download not claimed; check ~/Downloads (below).");
```

The tab allows one download wait at a time; the call ends only after this one
settles. If the click failed, read the page again before another try (see
"Judgment"). The wait only claims a file built in the tab's own top-level origin:
an export made inside a cross-origin iframe (or one that opens a popup tab) times
out unclaimed, but may still land in ~/Downloads. one bank's iframe exports
land there even with no wait armed (2026-12-11). When the wait isn't claimed, let
any `.crdownload` newer than `downloadStart` finish, then move the one finished
file newer than it that matches the expected export (name or extension). The
user and other workers share ~/Downloads, so report several or no matches rather
than guess. Only if none landed, open that iframe's `src` in its own tab with
`openAgentTab(src)` and arm the wait and click there; for a popup, open its
address with `openAgentTab(await popup.url())` (report it if that is a `blob:`
URL).

A click that sends the tab itself to a file (an attachment response, as RES's
"Solicitar" postback to `Certificados/Generar.aspx` does) ends on Chrome's
"… is blocked" `ERR_BLOCKED_BY_CLIENT` page: the plugin refused the download.
On RES an armed wait didn't claim it either; it timed out on
`ERR_NETWORK_CHANGED` (2026-12-13). Don't click again: report it, and the
orchestrator reruns that download through `agent-chrome`, whose own Chrome saves
every download (the same RES certificates downloaded there).

Native dialogs must be handled while the click is pending (plugin 26.1027,
tested 2026-11-26); awaiting a bare `locator.click()` leaves the dialog
unhandleable and the tab stuck (a banking site). `clickLikeAPerson(tab, target, options)`
and `clickWithDialog(tab, () => action, options)` handle each dialog, chained ones
included, while the action runs, and return `dialog`: the last handled type or
null. Alerts and `beforeunload` are dismissed (OK) and said as `{ dialog: "alert" }`;
re-read the page after one to see what the click did. Confirms
require `confirm: "accept"` or `"dismiss"`; prompts require `prompt: "text"`; an
unspecified confirm/prompt is dismissed and throws. Accept a confirm when
confirming is the action the task asked for; dismiss one that would do something
it didn't ask for. Purchases, payments, sending messages and posting still need
the user's approval in chat. The API exposes the type, not the message: when the
type alone doesn't say what's being confirmed, screenshot while the click is
pending, then handle it. To handle manually, start `var click = locator.click()`
without awaiting, poll `await tab.getJsDialog()` every 20 ms, dismiss/accept as
above, then `await click`. A timed-out action follows the no-repeat rule in
"Judgment".

`chromeTabFor` resolves a Chrome tab's group and window, which `openTabs()` doesn't
expose, and fails closed. `tabs.group` can't join a group in another window, hence
one session group per window.

With AX, use fresh indices from the current state: `await tab.ax.click(index)`,
`await tab.ax.setValue(index, "text")`, `await tab.ax.typeText(index, "text")`,
and `await tab.ax.pressKey(null, "Return")`. After actions, read a fresh DOM snapshot
or AX state. On login forms, and for any field on a bank, government or payment
site, prefer `typeText`: bot sensors reject values set without key events. `typeText` inserts at the caret, so clear the field first
(`pressKey(index, "ctrl+a")`, then `pressKey(index, "BackSpace")`).
For sign-in and submit buttons, and every click on a bank, government or payment
site, use `await clickLikeAPerson(tab, locator)`: where the tab has a mouse API
(`tab.cua`), the mouse moves along a short curve onto the element first, which
bot sensors score. Agent Use's extension tabs have none (plugin 26.1209), so
there it only paces and clicks. A locator click scrolls its target into view
itself, inside iframes too, and fails on a hidden, disabled or covered one; read
that error instead of scrolling by hand. Pass a `tab.playwright` locator; an AX index
(`clickLikeAPerson(tab, index)`) still clicks, but never with the move.
Government sites with bot firewalls, such as tax and court portals, silently
block the whole home connection for a week or more, other users included: reach them only
through the browser (no curl, scripts or direct requests to their endpoints), do one
lookup at a time and let each page load before the next, and on a "Request Rejected"
page or a timeout, stop and report.
For Playwright, first read `domSnapshot()` and replace the role/names below with observed values:

```js
const field = tab.playwright.getByRole("combobox", { name: "NAME_FROM_SNAPSHOT", exact: true });
await field.waitFor({ state: "visible", timeoutMs: 10000 });
await field.fill("query");
await field.press("Enter");
await tab.playwright.getByRole("button", { name: "NAME_FROM_SNAPSHOT", exact: true }).click();
say(await tab.playwright.domSnapshot());
say(await tab.playwright.getByRole("heading", { name: "NAME_FROM_SNAPSHOT", exact: true }).innerText());
await chromeRepl.emitImage(await tab.screenshot({ fullPage: false }));
await tab.close(); // only your own tab, when finished
```

When a locator matches several elements (`count()` > 1), find the visible one in
`domSnapshot()` or a screenshot and click it with `.nth(i)`, never `.first()`
blindly: on one bank the first "Excel" match was a hidden link, so no download
started (2026-12-14).

## Signing in

Sign in only with authorization for this task. The vault and email helpers accept only HTTPS pages without userinfo. Open the
Executor dashboard at its configured HTTPS address, not
`localhost:4788`, whose sign-in Executor's login tool refuses. On an IP address
or a one-label host, a saved website matches only that exact host and port.

When the site is signed out and the task needs the account ("Website sign-ins" in
`~/.claude/AGENTS.md`), use the vault helper. It matches the tab's address to a
login in the 1Password Agents vault and fills the form itself, so the password and
code never appear in your code, output or errors. Snapshot the sign-in page,
acquire the handle in its own non-throwing cell, then fill in a separate cell:

```js
var { openVaultLogin, lastVaultLogin } = await import((await import("node:os")).homedir() + "/.claude/skills/delegate-work/scripts/vault-login.mjs");
var login = null, vaultError = null;
login = await openVaultLogin(tab).catch(e => (vaultError = e, null));
```

If `vaultError` is non-null, follow the error rules below. Otherwise, in the next cell:

```js
say(login.info); // title, username, host, hasOneTimeCode; nothing secret
say(await login.fillUsername(tab.playwright.getByRole("textbox", { name: "NAME_FROM_SNAPSHOT", exact: true })));
say(await login.fillPassword(tab.playwright.getByRole("textbox", { name: "NAME_FROM_SNAPSHOT", exact: true })));
```

If the snapshot shows the password field with no name on the main page, use
`tab.playwright.locator('input[type="password"]:visible')` instead. When the
password fill returns `fill_failed` after the username filled, make the one retry
with that locator: a field's name can change then (a field went from
"Contraseña Contraseña Mostrar" to "Contraseña Mostrar"). Then click the site's own sign-in button yourself.

When the form needs another saved value (a company RUT, a customer number), use
`say(await login.fillField("RUT empresa", locator))` with the vault login's field
label (case insensitive). It releases only that plain labelled field for the same
item and page, never the password, one-time code, Secret Key or concealed fields.
On `missing_field`, retry once with the matching label from the error's
`fieldLabels` (labels only, never values). If none fits and the brief doesn't give
the value, report it without submitting: a guessed value would submit wrong data.
Field refusals release nothing and keep the handle.

When the 1Password web app asks for its Secret Key, use `login.fillSecretKey(target)` on the existing handle with a `tab.playwright` locator (AX/typeText targets return `secret_key_target`); it checks the same origin (scheme, hostname and port) on `1password.com`, `1password.ca` or `1password.eu` immediately before and after filling, but cannot bind the write to that document: on `fill_uncertain`, tell the user the key may have reached another page and stop without retrying.

**Provider sign-ins.** On `sign_in_with`, no secret was released: save the error's
`provider` and optional `account`, reset `vaultError`, and click only that
provider's button. Never choose a provider the login doesn't name or an account
the task doesn't point to; either could sign in as the wrong identity. With
several sign-in-with items, pass the account the brief names, else the one the
task points to, as `{ account }` on the first `openVaultLogin` call. On Google's
or Microsoft's "Choose an account" list, click that account if listed; otherwise
choose "Use another account". On the provider's own sign-in page, never type the
email yourself: call `openVaultLogin(tab, { account })` with the account from
`sign_in_with` or the brief and fill from that handle, which selects the account's
own provider login (with no account, omit it; on `no_match`, report).
On a passkey-first Google challenge, choose "Try another way" → password, then the
authenticator app with `login.fillOneTimeCode`. A redirect back is success.
If the site has no button for the named provider, stop and report it: another provider would sign in as a different identity.

**Consent screens.** Providers often show one on ordinary sign-ins (e.g. Google's
"will allow <site> to access" your name, email and profile picture). Continue when
it asks for basic sign-in info only (name, email, profile picture, or GitHub's
read-only profile/email), even with a defaulted account. Stop and report when it
asks for more (mail, files, calendar, contacts, repositories, write or admin
access): that grants access the user didn't approve. If the site then asks to
create or set up an account, do it when the task needs it.

**No password.** On `no_password`, if the site offers email sign-in (a code or
magic link, e.g. "Continue with Email"), enter `vaultError.username`, or the
authorized email address from the brief when absent.
Use only an address linked in Executor's Gmail app, since no other inbox can be
read. Record `since` immediately before sending, then use `waitForEmailCode` below
(pass `account` for another permitted account). With no email option or no
readable address, stop and report: there is no sanctioned way in.

- **Keep `login`:** acquire alone with the catch pattern above; a declaration
  inside `try` or a throwing cell is lost. `lastVaultLogin()` recovers the latest
  handle, and calling `openVaultLogin` again for the same tab, origin and login
  reuses it without another release (new releases count against vault limits).
  Recovery expires after ten minutes, an origin change or a terminal fill error.
  A handle refuses a scheme or port change on the same hostname; another hostname
  needs the same vault item to match that page. In multi-step forms, fill each
  field when it appears; `login.fillOneTimeCode(target)` fetches a fresh code, so
  call it only once the code field shows.
- **Targets:** `{ ax: index }` or a `tab.playwright` locator. Fills type with key
  events, because banks reject injected values (a business bank did): AX
  clears with `ctrl+a`/`BackSpace` and uses `typeText`; a locator clears with
  `ControlOrMeta+a`/`Backspace` and uses `pressSequentially`, injecting the value if the field
  stays empty (some sites drop the plugin's keys). Use
  `{ ax: index, method: "setValue" }` to inject only when typing garbles the value
  (a mask that reformats each key). The helpers also pace fills like a person:
  the first fill on a page (a URL in that tab) waits for it to load, then 1-2 s
  (the plugin can't tell a page's age), later fills on it pause 150-500 ms, and a locator fill moves
  the mouse onto the field first where the tab has `tab.cua`. On bank logins prefer locators. For a code with one box per digit, pass
  an array of the box targets in order (such as `tab.playwright` locators with `.nth(i)`), one per
  character; each box gets one character (boxes left filled by an earlier try are cleared first),
  and a count that doesn't match the code types nothing.
  A single locator on one digit box refuses an emailed or SMS code with `bad_target` before typing;
  call `fill` again on the same handle with every box.
- **Results:** a fill returns `{ filled: true, verified }`. `verified: false` is
  normal for passwords, which read back as `<redacted>`; `fieldChangedValue: true`
  means the site reformatted the value. Judge by whether the sign-in works. If the
  submit button stays disabled after the fills (seen on ClaveÚnica), press `End`,
  then `Tab`, on each filled field's locator to fire the page's validators. If the
  site refuses the sign-in, stop and report it; a second try can lock the account.
  Never type a password or code yourself: it would pass through your output.
- **Errors** are `VaultLoginError` with a `code`:
  - `sign_in_with`, `no_password`: follow the rules above.
  - `no_token`, `executor_unreachable`, `approval_required`: nothing was released;
    use the Executor tools as "Website sign-ins" describes.
  - `fill_failed`: snapshot again and repeat that fill once with a current target.
  - `multiple_matches`: pick the candidate the brief or task points to, call
    `openVaultLogin(tab, { account })` once with it, and name it in your report.
    Without an account, a site's single "(agent)" login is chosen over the
    user's own ("Website sign-ins"), so when the task needs the user's own
    login, pass its title as `account` on every call of that sign-in.
  - `no_match`, `unavailable`, `host_mismatch`, `upstream_error`: try once more
    through the Executor tools ("Website sign-ins"), for example with the site's
    main sign-in page URL, or another sign-in method the login or site offers.
  - `account_mismatch`, `access_off`, `rate_limited`, `release_uncertain`,
    `browser_refused` or any other fill error: stop and report without retrying.
    Each is a check (wrong account, access turned off, a limit, a release that may
    already have happened, browser safety policy) a retry would defeat.

### Saving a new password

Save to Agents before the site receives a new password. The helper runs `op` with
the service-account token in `~/.config/op/agents-service-account.token`; neither
token nor password enters the cell's output. Only the HTTPS origin is saved; reset
paths, query strings and fragments stay out of the vault and argv. For a password
change, confirmation briefly exposes the password in the process arguments of
`op item edit`. Only use `itemId` when the user has accepted that risk and set
`ALLOW_PASSWORD_ARGV=1` in the launching environment. Never enable it yourself.
Otherwise use the 1Password extension to generate and save the password before
submission, or stop if unavailable. Fill the current-password field with
`openVaultLogin` first. Then acquire the handle in its own cell.

```js
var { createVaultPassword } = await import((await import("node:os")).homedir() + "/.claude/skills/delegate-work/scripts/vault-save.mjs");
var saved = null, saveError = null;
saved = await createVaultPassword({ tab, username: "ACCOUNT_FROM_TASK", itemId: "SAVED_ITEM_ID" }).catch(e => (saveError = e, null));
```

This creates a separate login titled `<old title> (new password)`, leaving the
working login untouched. For a new account, omit `itemId` and pass
`title: "SITE_ACCOUNT"`. If `saveError` is null, fill in the next cell, then submit:

```js
say(saved.info); // itemId, title, and replaces for a change; nothing secret
say(await saved.fillPassword(tab.playwright.getByRole("textbox", { name: "NEW_PASSWORD_FROM_SNAPSHOT", exact: true })));
say(await saved.fillPassword(tab.playwright.getByRole("textbox", { name: "CONFIRM_PASSWORD_FROM_SNAPSHOT", exact: true })));
```

After the site accepts the change or sign-up, call `await saved.confirm()` and
name `saved.info.title` in the report. For a new account, the login is already
saved in Agents. `confirm()` prevents that handle from discarding the login or
regenerating its password. If the runtime resets after the site accepts the
sign-up, verify the saved login in Agents and continue without the original handle.
For a change, confirmation updates only the original login's password
(keeping its passkeys, OTP and other fields), verifies
it and deletes the temporary login; the original's live sign-in handles stop
working. On rejection or abandonment, `await saved.discard()` deletes only the
new login. Keep the handle until one of those finishes. Before submitting,
`await saved.regenerate({ recipe: "letters,digits,20" })` changes the recipe
(default `letters,digits,symbols,24`) on the new login only; refill both fields.
Outside the browser, `{ url, username, title }` creates an item without a tab;
its handle cannot fill fields.

Never discard after the site accepted a password: the new login may be its only
copy. A failed command may already have taken effect, so check Agents (and
Recently Deleted) before any retry: on `update_failed` (both logins remain; the
temporary one holds the accepted password) and `cleanup_failed`, then retry
`confirm()`; on `discard_failed`, retry cleanup; on `op_failed`, check for the
item before another create. On `verification_failed`, keep both logins and check
the original's fields and item history before recovery.

Never print the password, process arguments, raw subprocess errors, raw
`op` output or the token.

On `no_token`, `op_missing` or `child_process_unavailable`, use the 1Password
extension's generator and save to Agents from its Save prompt before submitting;
if that cannot save, stop and report rather than submit a password nobody kept.
On `browser_refused` or `fill_uncertain`, stop and report (a browser policy
refusal, or the password may have reached another page); on `fill_failed`,
snapshot again and retry that fill once.

### Saving an API key or token

Run this only when the brief says the key is to be created and saved, or the task
needs it ("Website sign-ins" in `~/.claude/AGENTS.md`). Many sites show a new key
only once: save it before closing the dialog that shows it. Point a locator at
the one element that shows only the key (an input, or a `code`/`span` with its
text), then save alone:

```js
var { saveSecretFromPage } = await import((await import("node:os")).homedir() + "/.claude/skills/delegate-work/scripts/vault-save.mjs");
var savedKey = null, keyError = null;
savedKey = await saveSecretFromPage(tab, tab.playwright.getByRole("textbox", { name: "KEY_FIELD_FROM_SNAPSHOT", exact: true }), { title: "SITE_KEY_TITLE_FROM_BRIEF" }).catch(e => (keyError = e, null));
say(savedKey ?? { code: keyError.code, message: keyError.message, itemId: keyError.itemId });
```

It creates an Agents API Credential item with the key in a concealed `credential` field and the page's HTTPS
origin as its website, reads it back, and returns `{ itemId, title, field, length }`,
never the key. The key reaches `op` on stdin, not argv. Options: `field` (another
label), `url` (save another HTTPS origin, such as the API's host), `notes`. Name
`title` in the report. Only once it returns, close the dialog.

If saving fails, don't close the dialog: the key may not be shown again. On
`hidden_value` (a password-type or redacted field), click the site's reveal
control or point at the element that shows the key, and retry; on `no_element`,
`multiple_elements`, `empty_value`, `page_changed` or `title_exists`, fix the
locator or title and retry (nothing was saved). On `op_failed` (the item may
exist), `verification_failed` (kept as `itemId`), `no_token`, `op_missing` or
`child_process_unavailable`, keep the dialog open and report.

agent-chrome workers save keys with their `vault_save_secret` tool, which wraps this helper.

A key the page only masks and hands to a Copy button (Mercado Pago's Access
Token) is out of Terra's reach: its page scope is frozen and it can't read the
clipboard or responses. Stop and report; the orchestrator reruns that step
through agent-chrome's `vault_save_secret` with `copy_button`, and if that
fails too, asks the user to paste it through `request_secret`.

### Payment cards

Adding a card or paying still needs the user's approval in chat, carried in the
brief. Terra can't fill a vault card: a snapshot or page read of the filled form
prints the number (it did on 2026-12-14), and nothing in this runtime can filter
that, so `openVaultCard` refuses here with `use_agent_chrome` before reading the
card. Stop at the card form and report it; the orchestrator reruns the card step
through `agent-chrome`'s `vault_card_fill`, whose front hides field values and
refuses screenshots of the filled page.

### Emailed codes and links

For any fresh emailed code or verification link the task needs, use the
read-only Gmail helper. Pass `sender` (its expected email host or registrable
domain) when the email comes from another company than the tab's site; a link
on the tab's own site still counts and wins over sender-domain click trackers. Record
`since` immediately before the action that sends the email, not at session
start, so older mail can't match; mail stamped up to 10 seconds earlier still
counts, because Gmail stamps whole seconds:

```js
var { waitForEmailCode, lastEmailCode } = await import((await import("node:os")).homedir() + "/.claude/skills/delegate-work/scripts/email-code.mjs");
var since = new Date();
await tab.playwright.getByRole("button", { name: "SEND_BUTTON_FROM_SNAPSHOT", exact: true }).click();
```

Acquire alone in the next cell (never combine acquisition with a later action):

```js
var email = null, emailError = null;
email = await waitForEmailCode({ site: tab, since }).catch(e => (emailError = e, null));
```

If `emailError` is non-null, follow the error rules below. Otherwise, in the next cell:

```js
say(email.info); // senderDomain, receivedAt, account, kind, dkim; no code/link
if (email.info.kind === "code") {
  say(await email.fill(tab.playwright.getByRole("textbox", { name: "CODE_FIELD_FROM_SNAPSHOT", exact: true })));
} else {
  say(await email.openLink(tab));
}
```

`lastEmailCode()` recovers the latest handle; repeating `waitForEmailCode` for
the same site, account, `since`, `sender` and `kind` reuses it without polling
again. Recovery expires after ten minutes, a host change or any fill/navigation error.

The helper never changes mail. Configure the authorized accounts in the local email-code.json described in the README. It polls for up to three minutes (`timeoutMs`, at most 180000). Pass `account` when using an authorized non-default address. Never guess the account or read an inbox outside the approved scope.

It uses the newest fresh message with a code or verification link, ignoring newer
mail without one. A code beats same-brand links; without a code there must be
exactly one link (`kind: "code"` or `kind: "link"` selects explicitly). Two
codes, several selected links or a tied newest receipt time are ambiguous.
Payment, signature, password-reset and account-change mail all qualify. Sender
and link must match `sender` when given, else the tab's brand, by the bundled
Public Suffix List (`samplebrand.co.uk` matches `samplebrand.com`;
ClaveÚnica also accepts `digital.gob.cl`, and `live.com` and `microsoftonline.com`
accept `microsoft.com`, when no `sender` is given). DKIM must
pass when Authentication-Results is exposed (Gmail's first `mx.google.com`
result, `header.d` or the `header.i` identity domain), signed by the sender's
domain or one sharing its registrable domain (`i.sii.cl` signed by `sii.cl`); report
`dkim: "unavailable"`. `site` may also be an HTTPS URL or host for links; filling
needs the original tab. Fill takes the vault helper's targets and reports
`verified: false`, so judge by the site's next state. The handle hides its
contents from inspection and JSON.

Errors are `EmailCodeError` with a `code` and a short next step. On `no_token`,
`executor_unreachable`, `upstream_error`, `no_email` after the timeout, or
`no_code_found` (brand mail arrived but nothing was recognised), only use an authorized
Gmail fallback if it can transfer the code or link directly to the form or browser
without exposing it in tool output, logs or chat. Otherwise stop and report.
Apply the helper's checks first: the newest candidate by Gmail receipt time,
one code or link by the same preference rule, arrived no earlier than 10 seconds
before `since` and within 15 minutes, matching the site's or `sender`'s brand,
with DKIM pass for the sender's registrable domain, and any link HTTPS on a matching host. If the newest
time is tied or a check fails or can't be verified, stop and report: these checks
guard against phishing and wrong codes, as do `ambiguous`, `sender_mismatch` and
`authentication_failed` (DKIM), which also mean stop and report (after
`sender_mismatch`'s one retry with `sender`, when its message applies). So do other
failures and refusals. Never resend automatically: a new code can invalidate the
first, and repeated requests can trip the site's limits.

For read-only diagnostics, `inspectSignInEmail({ site: "samplebrand.co.uk" })`
searches 30 days and returns only metadata/counts, including brand mail with zero
recognised codes or links, never a usable code/link or browser handle; historical
diagnostics do not relax the freshness check.

### SMS codes

SMS codes sent to the user's phone reach this computer through Pneu, and the SMS
helper types them into the page; you never see the code. Record `since`
immediately before the action that sends the SMS, send it in its own cell, then
acquire alone in the next cell and fill in the one after:

```js
var { waitForSmsCode, lastSmsCode } = await import((await import("node:os")).homedir() + "/.claude/skills/delegate-work/scripts/sms-code.mjs");
var since = new Date(); // then click the button that sends the SMS, in its own cell
var sms = null, smsError = null;
sms = await waitForSmsCode({ site: tab, since }).catch(e => (smsError = e, null));
```

```js
say(await sms.fill(tab.playwright.getByRole("textbox", { name: "CODE_FIELD_FROM_SNAPSHOT", exact: true })));
// { filled: true, verified: false, receivedAt }
```

It waits up to two minutes (`timeoutMs`, at most 180000) for an SMS that arrived
after `since`. pneud compares `since` with arrival time on its own clock, on this
machine, so `new Date()` right before the click is correct. Only codes from the
paired phone with SMS forwarding to this computer on are returned, and reading
doesn't consume one. Pass `sender` (part of the SMS sender's name or number) when
the site shows it. Fill takes the same targets as the email helper and requires
the original host. `lastSmsCode()` and a repeated call with the same tab, `since`
and `sender` reuse the handle for ten minutes or until a fill fails.

Errors are `SmsCodeError` with a `code`. On `sms_disabled` (Pneu's agent setting
is off), run `pneud set agent_sms_codes true`, only with explicit user approval, and retry
once. On any other code (`no_sms` after the timeout, `ambiguous` when more than
one code arrived since `since`, `pneu_unreachable`, `pneu_missing`, `pneu_failed`,
`host_mismatch`, `browser_refused` and the rest), stop and report, or ask the user
for the code. Never resend automatically, for the same reasons as email.

When the orchestrator gets the code from the user through `request_secret` and
passes you a file path, don't read the file:
`var code = await codeFromFile({ site: tab, path: "FILE_PATH" })` from the same
module, then `code.fill(...)` with the same targets, box arrays included. A fill
that works deletes the file.

### Two-factor and human checks

When a sign-in, two-factor or verification prompt defaults to a passkey, security key or
phone push (such as a bank app notification), check "More options"/"Try another way" first. On a
sign-in prompt, choose the password and fill it from the vault handle. On a two-factor
prompt, choose "Use authenticator app" when `login.info.hasOneTimeCode` is true, then use
`login.fillOneTimeCode(target)`. Otherwise choose an offered SMS or email code (or
email link) and use its helper, recording `since` before sending it. Ask the user
only when no method the helpers can complete is offered, or the SMS helper fails.
The "Agents: no passkeys" extension in the "Agent Use" profile refuses passkey requests
at once, so Chrome's own passkey window doesn't open and the site shows its other
methods. Without it that window opens over the page. It is browser UI, so it never shows in
snapshots or screenshots, and while it is open clicks on the page do nothing: a passkey
screen whose "Try another way" doesn't respond means it is open. The plugin can't close it
(raw CDP `WebAuthn` is refused): reload the page once; if it is still stuck, close the tab
(`finishAgentChrome({ close: [tab] })`) and report that the extension isn't loaded from `~/.claude/skills/agent-chrome/no-passkeys`
(chrome://extensions → Developer mode → Load unpacked, which only the user can do), not
that the user must approve on a phone. The orchestrator then reruns the sign-in through
`agent-chrome`, which refuses passkeys itself. The orchestrator never fetches codes or puts
them in a brief.

Only use client certificates for an identity the user explicitly authorized. Stop at an unexpected certificate picker. If the page opens with a native confirm ("…seleccione el botón Aceptar…") that blocks the tab,
including screenshots, DOM reads and closing the tab, until it is answered. Never
pass this URL to `startAgentChrome` or `openAgentTab`, which navigate without dialog
handling. Start on a different page on the same site, then open it with
`clickWithDialog(tab, () => tab.goto(url), { confirm: "accept", timeoutMs: 30000 })`
(or wrap the click that opens it). On a timeout, check the tab before retrying. If a
confirm is open anyway, try `(await tab.getJsDialog())?.dismiss()` (or `.accept()` to
continue). If `getJsDialog()` returns nothing, throws, or a screenshot still fails
afterwards, the dialog can no longer be handled. Then call `finishAgentChrome()`, which
closes that tab, and report that the sign-in step was stuck on a dialog. Filing,
signing or any other account change still needs approval in chat.

Human checks (CAPTCHAs) on any page follow "Human checks" under Judgment.

Accept a site's updated terms of service or policies when the dialog blocks the
task: click only the required agreement and leave optional marketing or
data-sharing choices off. For cookie banners, choose "Reject non-essential" or
"Necessary only" when offered. Stop and report only if agreeing also needs a
payment, a plan change or extra permissions, which the user must approve.

## Cleanup and pitfalls

- **Cleanup:** turn-end cleanup did not close unmarked tabs in T3 workers (tested
  2026-11-26), so call `await finishAgentChrome()` before ending every turn. It
  closes only tabs the helpers recorded (`startAgentChrome`, `openAgentTab`), never by group membership, so it never
  closes the user's tabs. When the plugin can't close a tab (a stuck dialog), it
  closes it through Chrome's `tabs.remove`; a tab neither closes is reported.
  It can close its own last tab in an extra Agent Use window when a separate
  starter tab keeps the shared window open. Otherwise it leaves that last tab
  on about:blank and reports it as `blanked`. Never close the user's own tabs yourself either: they hold
  their work. Stay signed in after a
  sign-in; sign out before closing the tab or letting finish blank it only when
  the brief says so (for example, a login someone else shares). A kept tab stays
  signed in.
- **Handoff:** keep only a tab with an unresolved blocker, never a finished result
  or a page "for reference": call `await finishAgentChrome({ keep: [blockedTab] })`,
  keep it in `globalThis`, and report its ID, title, group and URL to the parent.
  Continue with that saved tab when the parent replies (tested 2026-11-26). Marks
  last one turn, so keep it again while still blocked; once resolved, the next
  finish closes it. If your bindings are gone when the parent replies (the kernel
  reset), register the Agent Use browser as in the manual setup with your
  `sessionName`, claim the kept tab by its ID from `browser.user.openTabs()`, and
  carry on; `finishAgentChrome({ close: [tab] })` closes it when done. Another session's `claimTab` fails with "already part of
  browser session", so the work can't move to another worker.
- Snapshot first, use exact names scoped to a unique element, and wait for an observed element or state, not fixed sleeps: roles vary even between runs (Wikipedia's search field was a `combobox`, then a `searchbox`), and an unqualified heading matched 12 elements.
- An empty session-tab list doesn't mean Chrome disconnected; reuse the current browser.
- A stale AX element (`Accessibility element N is stale or missing`) only means the page changed: refresh the AX state and retry.
- `Debugger unattached` means the extension lost the tab: retry once on a new tab via `openAgentTab`. `Browser is not available: <id>`, or a second `Debugger unattached`, means it lost the browser: call `startAgentChrome` again with a new `sessionName` to reconnect or reopen the profile. The old tab can't be resumed, but a new tab shares its cookies: if the brief says to sign out, do it in the new tab (this signs out the whole Agent Use profile). Report the old tab's ID, group and URL, and whether the sign-out worked.
- On the Linux desktop, `Timed out … waiting for CDP command Input.dispatchMouseEvent` or `tab.screenshot({ fullPage: false })` timing out, or `lookAtPage` showing no image, with no dialog open can mean the Agent Use window is minimized: KWin stops rendering it, and no CDP or `setWindowBounds` call can restore it. The window goes by its active tab, usually not yours, and `browser.tabs.list()` shows only yours. Get the titles with `(await (await browser.capabilities.get("management")).tabs.query({ active: true })).map(t => t.title)`, run `chrome-show-window '<title>'` for each (shell-quoted: titles are page text), which restores the window without focusing it, and retry once. If all report `restored 0`, or the retry still times out, stop and report. Never take `fullPage: true` screenshots: on one bank one timed out on `Page.captureScreenshot` while clicks and viewport screenshots kept working (2026-12-14). To keep a long page, save the text of the frame that holds it.

If `agent.browsers` fails with `Codex auth token is unavailable`, tell the user
Codex's ChatGPT sign-in needs refreshing, then try the computer-use `cua` global in
the same `js` tool (CLI `codex exec` workers used it on 2026-10-21; T3 children
have no `cua` through 2026-12-03, so skip this there without reporting its
absence). Inspect objects from `cua.listBrowsers()`, `cua.getBrowser(...)`,
`cua.listTabs(...)` and `cua.getTab(...)`; prefer the assigned existing tab, else
`cua.createBrowserTab("chrome", url, {sessionName})`. Its Tab API differs, so
inspect metadata/AX state before `tab.getAXState()` or `tab.click(n)`. If `cua` is
absent or fails, report the blocker.
