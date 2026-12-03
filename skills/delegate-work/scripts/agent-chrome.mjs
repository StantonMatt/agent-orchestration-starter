import { homedir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';
import { installChromeRedaction, redact } from './chrome-output.mjs';
import { between } from './human-input.mjs';
import { pluginMouse } from './type-fill.mjs';

const opener = fileURLToPath(new URL('./open_agent_chrome.py', import.meta.url));
const MANUAL_OPEN = 'Chrome profile is not connected. Run python3 ~/.agents/skills/delegate-work/scripts/open_agent_chrome.py (with --name for a custom profile), then call startAgentChrome again.';
// The opener ran, but the profile's extension didn't connect in time.
const SLOW_CONNECT = 'Opened the Chrome profile window, but its extension did not connect in time. Call startAgentChrome again once; if it still fails, run python3 ~/.agents/skills/delegate-work/scripts/open_agent_chrome.py from the shell, call startAgentChrome again, and report it if that fails too.';
const sessions = new Map();
let activeSession;

// Redacting output for helpers used without startAgentChrome's say.
function defaultSay(...values) {
  const output = values.map(value => redact(value));
  const runtime = globalThis.nodeRepl;
  return typeof runtime?.write === 'function' ? runtime.write(...output) : console.log(...output);
}

async function withTimeout(action, timeoutMs, message) {
  let timer;
  try {
    return await Promise.race([
      Promise.resolve().then(action),
      new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(message)), timeoutMs); }),
    ]);
  } finally { clearTimeout(timer); }
}

// Records which tabs this kernel created, so finishAgentChrome closes only
// those. Plugin proxies ignore method assignments; keep ownership outside them.
export function registerAgentChrome(browser, { say, created = new Set(), sessionName } = {}) {
  const key = browser.browserId ?? browser;
  if (!sessions.has(key)) sessions.set(key, { browser, created, say: say ?? defaultSay });
  const session = sessions.get(key);
  session.browser = browser;
  if (say) session.say = say;
  if (sessionName !== undefined) session.sessionName = sessionName;
  activeSession = session;
  return browser;
}

export function createAgentTabOpener({ getSession = browser => browser ? sessions.get(browser.browserId ?? browser) : activeSession,
  timeoutMs = 10000 } = {}) {
  return async function openAgentTab(url, { browser } = {}) {
    const session = getSession(browser);
    if (!session) throw new Error('Start or register Agent Chrome before opening a tab.');
    const selected = browser ?? session.browser;
    const tab = await withTimeout(() => selected.tabs.new(), timeoutMs, 'Chrome tab creation timed out.');
    session.created.add(tab.id); // Record before grouping/navigation can fail.
    await groupNewTab(selected, tab, session.sessionName, session.say, timeoutMs);
    if (url !== undefined) await withTimeout(() => tab.goto(url), timeoutMs, 'Chrome navigation timed out.');
    return tab;
  };
}

// A click that opens alert/confirm/prompt/beforeunload hangs unless the dialog
// is handled while the click is still pending, so this polls for dialogs while
// the action runs. Confirms and prompts need an explicit choice.
export function createDialogClicker({ wait = delay, say = defaultSay } = {}) {
  return async function clickWithDialog(tab, action, { confirm, prompt, timeoutMs = 10000 } = {}) {
    if (confirm !== undefined && !['accept', 'dismiss'].includes(confirm))
      throw new Error('confirm must be accept or dismiss.');
    if (prompt !== undefined && typeof prompt !== 'string') throw new Error('prompt must be a string.');
    if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) throw new Error('Provide a positive timeoutMs.');
    let stopped = false;
    const pending = Promise.resolve().then(action).then(
      () => ({ done: true }), error => ({ failed: true, error }));
    const handled = new Set();
    let lastDialog = null, refused;
    const completed = () => {
      if (refused) throw new Error(refused);
      return { dialog: lastDialog };
    };
    try {
      const result = await withTimeout(async () => {
        while (!stopped) {
          const result = await Promise.race([
            pending,
            Promise.resolve().then(() => tab.getJsDialog()).then(dialog => ({ dialog })),
          ]);
          if (result.failed) throw result.error;
          if (result.done) return completed();
          if (stopped) return;
          const dialog = result.dialog;
          const identity = dialog?.dialogId ?? dialog;
          if (dialog && !handled.has(identity)) {
            handled.add(identity);
            lastDialog = dialog.type;
            if (dialog.type === 'confirm') {
              if (confirm === 'accept') await dialog.accept();
              else {
                await dialog.dismiss();
                if (confirm === undefined) refused ??= 'Confirm dismissed: no confirm choice was provided.';
              }
            } else if (dialog.type === 'prompt') {
              if (prompt !== undefined) await dialog.accept(prompt);
              else {
                await dialog.dismiss();
                refused ??= 'Prompt dismissed: no prompt text was provided.';
              }
            } else if (['alert', 'beforeunload'].includes(dialog.type)) await dialog.dismiss();
            else throw new Error('Unsupported JavaScript dialog type.');
            continue;
          }
          const next = await Promise.race([pending, wait(20).then(() => ({}))]);
          if (next.failed) throw next.error;
          if (next.done) return completed();
        }
      }, timeoutMs, 'Chrome action/dialog timed out; inspect the tab before retrying.');
      say(result);
      return result;
    } finally { stopped = true; }
  };
}

// Closing a window's last tab closes the window, and with the profile's last
// window the extension (and with Chrome's last window, Chrome). Such a tab is
// left on about:blank instead; unknown window state counts as last.
export function createAgentChromeFinisher({ getSessions = () => sessions.values(), timeoutMs = 1000 } = {}) {
  const call = action => withTimeout(action, timeoutMs, 'Chrome cleanup call timed out.');
  const lastInWindow = async (browser, info) => {
    try {
      const id = chromeTabId(info);
      const management = await call(() => browser.capabilities.get('management'));
      const rows = await call(() => management.tabs.query({}));
      const row = rows.find(row => row.id === id);
      if (!row || !Number.isSafeInteger(row.windowId)) return true;
      return rows.filter(other => other.windowId === row.windowId).length < 2;
    } catch { return true; }
  };
  return async function finishAgentChrome({ keep = [] } = {}) {
    const keepIds = new Set(keep.map(tab => typeof tab === 'string' ? tab : tab.id));
    const counts = { closed: 0, kept: 0, failed: 0 };
    const reporters = new Set();
    for (const { browser, created, say } of getSessions()) {
      reporters.add(say);
      if (!created.size && !keepIds.size) continue;
      let tabs;
      try { tabs = await call(() => browser.tabs.list()); }
      catch { counts.failed++; continue; }
      for (const info of tabs) {
        if (!created.has(info.id) && !keepIds.has(info.id)) continue;
        try {
          const tab = await call(() => browser.tabs.get(info.id));
          if (keepIds.has(info.id)) {
            await call(() => tab.markHandoff());
            counts.kept++;
          } else if (await lastInWindow(browser, info)) {
            await call(() => tab.goto('about:blank'));
            counts.blanked = (counts.blanked ?? 0) + 1;
            created.delete(info.id);
          } else {
            await call(() => tab.close());
            counts.closed++;
            created.delete(info.id);
          }
        } catch {
          counts.failed++;
          try { say(`Chrome cleanup could not close or keep tab ${info.id}.`); }
          catch { /* Best effort reporting. */ }
        }
      }
    }
    for (const say of reporters) say(counts);
    return counts;
  };
}

function chromeTabId(info) {
  const provider = JSON.parse(info.providerTabId);
  const mapped = Array.isArray(provider) && provider.length === 2 ? provider[1] : undefined;
  const id = typeof mapped === 'number' || (typeof mapped === 'string' && /^\d+$/.test(mapped)) ? Number(mapped) : NaN;
  if (!Number.isSafeInteger(id) || id < 0) throw new Error('Unsupported tab identity');
  return id;
}

/*
 * A click like a person's: the mouse moves along a short curve onto a random
 * spot in the element, rests 60-180 ms, then clicks. For sign-in and submit
 * buttons, and every click on bank, government and payment sites, where
 * bot-detection sensors score pointer movement. Targets: a tab.playwright
 * locator, or an AX index (number or { ax }). The plugin gives AX elements no
 * coordinates, so those click without the move. Returns { moved } so a caller
 * can tell.
 */
export function createPersonClicker({ mouse = pluginMouse, sleep = ms => delay(ms), random = Math.random } = {}) {
  return async function clickLikeAPerson(tab, target) {
    const index = typeof target === 'number' ? target : target?.ax;
    if (Number.isSafeInteger(index) && index >= 0) {
      if (typeof tab?.ax?.click !== 'function') throw new Error('This tab has no AX click.');
      await tab.ax.click(index);
      return { moved: false };
    }
    if (typeof target?.click !== 'function') throw new Error('clickLikeAPerson needs a tab.playwright locator or an AX index.');
    const point = await mouse.moveTo(tab, target);
    if (point) await sleep(between([60, 180], random));
    await target.click();
    return { moved: Boolean(point) };
  };
}

export const clickLikeAPerson = createPersonClicker();
export const clickWithDialog = createDialogClicker();
export const finishAgentChrome = createAgentChromeFinisher();
export const openAgentTab = createAgentTabOpener();

async function openProfile(profile) {
  try {
    // Dynamic import: some node_repl runtimes forbid child_process. No shell,
    // and no subprocess output/errors cross the public boundary.
    const { execFile } = await import('node:child_process');
    await new Promise((resolve, reject) => execFile('python3', [opener, '--name', profile],
      { timeout: 10000, maxBuffer: 16384 }, error => error ? reject(error) : resolve()));
  } catch {
    throw new Error(MANUAL_OPEN);
  }
}

async function groupNewTab(browser, tab, sessionName, say, timeoutMs = 1000) {
  const call = action => withTimeout(action, timeoutMs, 'Chrome grouping call timed out.');
  try {
    const management = await call(() => browser.capabilities.get('management'));
    const info = (await call(() => browser.tabs.list())).find(info => info.id === tab.id);
    const id = chromeTabId(info);
    const row = (await call(() => management.tabs.query({}))).find(row => row.id === id);
    if (!row || row.url !== info.url || row.title !== info.title) throw new Error('Tab identity changed');
    // tabs.new already joins the plugin's session group. Never modify an
    // existing group; create/name one only if the new tab is ungrouped.
    if (Number.isSafeInteger(row.groupId) && row.groupId >= 0) return;
    const groupId = await call(() => management.tabs.group({ tabIds: [id] }));
    if (sessionName) await call(() => management.tabGroups.update(groupId, { title: sessionName }));
  } catch {
    try { say('Chrome tab grouping failed; continuing in this tab.'); } catch { /* best effort reporting */ }
  }
}

// Dependency injection keeps setup testable without loading Chrome or spawning
// a process. The normal entrypoint below always uses the real runtime.
export function createAgentChromeStarter({ runtime = () => globalThis.nodeRepl,
  loadRuntime = () => import(`${homedir()}/.codex/plugins/cache/openai-bundled/chrome/latest/scripts/browser-client.mjs`),
  open = openProfile, wait = delay, now = () => performance.now(), pollTimeoutMs = 30000 } = {}) {
  return async function startAgentChrome({ url, sessionName, profile = 'Agent Use', log } = {}) {
    if (typeof sessionName !== 'string' || !sessionName.trim() || typeof profile !== 'string' || !profile.trim())
      throw new Error('Provide a sessionName and a Chrome profile name.');
    const timings = {};
    const started = now();
    const phase = async (name, action) => {
      const before = now();
      try { return await action(); } finally { timings[name] = Math.max(0, now() - before); }
    };
    const output = await phase('redaction', () => installChromeRedaction(runtime()));
    const say = log ? (...values) => log(...values.map(value => redact(value))) : output.say;
    const agent = await phase('runtime', async () => (await loadRuntime()).setupBrowserRuntime());
    const select = rows => rows.find(row => row.type === 'extension' && row.family === 'chrome' && row.profileName === profile);
    let info = await phase('list', async () => select(await agent.browsers.list()));
    timings.openProfile = 0;
    timings.connect = 0;
    if (!info) {
      await phase('openProfile', async () => {
        try { await open(profile); } catch { throw new Error(MANUAL_OPEN); }
      });
      info = await phase('connect', async () => {
        const deadline = now() + pollTimeoutMs;
        do {
          const found = select(await agent.browsers.list());
          if (found) return found;
          const remaining = deadline - now();
          if (remaining <= 0) break;
          await wait(Math.min(250, remaining));
        } while (true);
        throw new Error(SLOW_CONNECT);
      });
    }
    const browser = registerAgentChrome(await phase('browser', () => agent.browsers.get(info.id)), { say, sessionName });
    const session = activeSession;
    await phase('session', () => browser.nameSession(sessionName));
    const tab = await phase('tab', () => browser.tabs.new());
    session.created.add(tab.id); // Record before grouping/navigation can fail.
    await phase('group', () => groupNewTab(browser, tab, sessionName, say));
    await phase('navigate', async () => { if (url !== undefined) await tab.goto(url); });
    timings.total = Math.max(0, now() - started);
    return { agent, browser, tab, say, redact, timings, nodeRepl: output.nodeRepl };
  };
}

export const startAgentChrome = createAgentChromeStarter();
