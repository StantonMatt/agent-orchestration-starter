import { homedir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';
import { installChromeRedaction, redact } from './chrome-output.mjs';
import { between, CHECK_TOKEN, checkFrameKind, hitsCheck, readPageFrames } from './human-input.mjs';
import { pluginMouse } from './type-fill.mjs';

const opener = fileURLToPath(new URL('./open_agent_chrome.py', import.meta.url));
const MANUAL_OPEN = 'Chrome profile is not connected. Run python3 ~/.agents/skills/delegate-work/scripts/open_agent_chrome.py (with --name for a custom profile), then call startAgentChrome again.';
const NOT_DESKTOP = 'Chrome is not running, and the opener will not start it outside the desktop session. Report that the user must open Chrome.';
const NO_CHROME = 'No Chrome extension appeared during discovery. The profile opener ran. Do not reopen the window. Report the connection failure to the orchestrator.';
const SLOW_CONNECT = 'The requested Chrome profile did not connect in time. Another Chrome profile was visible. Call startAgentChrome again once, then report the failure.';
const sessions = new Map();
let activeSession;

// Redacting output for helpers used without startAgentChrome's say.
function defaultSay(...values) {
  const output = values.map(value => redact(value));
  const runtime = globalThis.nodeRepl;
  return typeof runtime?.write === 'function' ? runtime.write(...output) : console.log(...output);
}
const defaultEmit = image => globalThis.nodeRepl?.emitImage?.(image);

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
export function registerAgentChrome(browser, { say, created = new Set(), sessionName, profile } = {}) {
  const key = browser.browserId ?? browser;
  if (!sessions.has(key)) sessions.set(key, { browser, created, say: say ?? defaultSay });
  const session = sessions.get(key);
  session.browser = browser;
  if (say) session.say = say;
  if (profile !== undefined) session.shared = profile === 'Agent Use';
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
    await groupNewTab(selected, tab, session, timeoutMs);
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

// Chrome's initial New Tab stays outside all workers' groups and ownership sets.
// Prefer the same window even when two workers arrive at once.
function sharedWindow(rows) {
  return rows.reduce((first, t) => {
    if (!Number.isSafeInteger(t.windowId) || t.windowId < 0 ||
        t.url !== 'chrome://newtab/' || t.pendingUrl || t.groupId !== -1 ||
        t.pinned !== false || t.incognito !== false) return first;
    return first === undefined || t.windowId < first ? t.windowId : first;
  }, undefined);
}

// Closing a window's last tab closes the window, and with the profile's last
// window the extension (and with Chrome's last window, Chrome). Such a tab is
// left on about:blank instead; unknown window state counts as last. A tab left
// on an unsolved human check is a handoff: kept and shown, never closed unseen.
export function createAgentChromeFinisher({ getSessions = () => sessions.values(), timeoutMs = 1000, emit = defaultEmit } = {}) {
  const call = action => withTimeout(action, timeoutMs, 'Chrome cleanup call timed out.');
  const mustKeepWindow = async (browser, info, shared) => {
    try {
      const id = chromeTabId(info);
      const management = await call(() => browser.capabilities.get('management'));
      const rows = await call(() => management.tabs.query(shared ? { windowType: 'normal' } : {}));
      const row = rows.find(row => row.id === id);
      if (!row || !Number.isSafeInteger(row.windowId)) return true;
      if (rows.some(other => other.windowId === row.windowId && other.id !== id)) return false;
      // Close only our own last tab in an extra window. Never retire the shared window.
      return !shared || (sharedWindow(rows) ?? row.windowId) === row.windowId;
    } catch { return true; }
  };
  return async function finishAgentChrome({ keep = [], close = [], image = true } = {}) {
    const ids = tabs => new Set(tabs.map(tab => typeof tab === 'string' ? tab : tab.id));
    const keepIds = ids(keep), closeIds = ids(close);
    const counts = { closed: 0, kept: 0, failed: 0 };
    const reporters = new Set();
    for (const { browser, created, say, shared } of getSessions()) {
      reporters.add(say);
      if (!created.size && !keepIds.size && !closeIds.size) continue;
      let tabs;
      try { tabs = await call(() => browser.tabs.list()); }
      catch { counts.failed++; continue; }
      for (const info of tabs) {
        // Named tabs count too: a handoff tab reconnected after a kernel reset isn't in `created`.
        if (!created.has(info.id) && !keepIds.has(info.id) && !closeIds.has(info.id)) continue;
        try {
          const tab = await call(() => browser.tabs.get(info.id));
          const check = keepIds.has(info.id) || closeIds.has(info.id) ? null
            : await call(() => unsolvedCheck(tab)).catch(() => null);
          if (keepIds.has(info.id) || check) {
            await call(() => tab.markHandoff());
            counts.kept++;
            if (check) {
              counts.humanCheck = (counts.humanCheck ?? 0) + 1;
              say(`Tab ${info.id} ("${info.title}", ${info.url}) shows an unsolved ${check} human check, so it stays open as a handoff. If the task no longer needs this page, finishAgentChrome({ close: [tab] }) closes it. Otherwise try passHumanCheck(tab), and if it isn't passed, report this tab's ID, title and URL to the parent.`);
            }
            if (image) await showTab(tab, emit); // what the report hands over
          } else if (await mustKeepWindow(browser, info, shared)) {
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
 * coordinates, and tabs without tab.cua no mouse, so those click without the
 * move. When the page still looks the same 1.5 s later, it shows a screenshot
 * (image: false skips it) and says so, so the worker looks before clicking
 * again. Returns { moved }, plus changed: false then.
 */
export function createPersonClicker({ mouse = pluginMouse, sleep = ms => delay(ms), random = Math.random,
  say = defaultSay, emit = defaultEmit } = {}) {
  const settled = async (tab, target, before) => {
    for (let waited = 0; waited < UNCHANGED_MS; waited += 250) {
      await sleep(250);
      // A dialog raised after the click blocks page reads; the worker handles it.
      if (await withTimeout(() => tab.getJsDialog?.(), 1000, 'dialog check').catch(() => null)) return true;
      if (await pageState(tab, target) !== before) return true;
    }
    return false;
  };
  return async function clickLikeAPerson(tab, target, { image = true } = {}) {
    const index = typeof target === 'number' ? target : target?.ax;
    let click, moved = false;
    if (Number.isSafeInteger(index) && index >= 0) {
      if (typeof tab?.ax?.click !== 'function') throw new Error('This tab has no AX click.');
      click = () => tab.ax.click(index);
    } else {
      if (typeof target?.click !== 'function') throw new Error('clickLikeAPerson needs a tab.playwright locator or an AX index.');
      moved = Boolean(await mouse.moveTo(tab, target));
      if (moved) await sleep(between([60, 180], random));
      click = () => target.click();
    }
    const before = await pageState(tab, target);
    await click();
    const result = { moved };
    if (before !== null && !await settled(tab, target, before)) {
      say(UNCHANGED);
      if (image) await showTab(tab, emit);
      result.changed = false;
    }
    return result;
  };
}
const UNCHANGED_MS = 1500;
const UNCHANGED = "The page looks the same 1.5 s after this click; read the screenshot before acting again. Never repeat a submit, payment or generate click blindly (Judgment); a download that left the page unchanged needs its wait armed (Downloads). Chrome's own windows, such as its passkey window, block the page but never show in the screenshot (Signing in).";

// Runs in the top frame: what a click usually changes, as one string.
function readPageState() {
  const count = selector => document.querySelectorAll(selector).length;
  // Not focus: a click focuses the button it lands on even when nothing happens.
  return [location.href, document.getElementsByTagName('*').length, (document.body?.innerText ?? '').length, count(':checked'),
    count('[aria-expanded="true"]'), count('[aria-checked="true"]'), count('[aria-selected="true"]')].join('|');
}
// null when the page can't be read in time, as while it navigates: that counts
// as a change. A locator's own frame is read too: a click inside a cross-origin
// iframe changes only that frame, which the top frame can't see.
async function pageState(tab, target) {
  const read = fn => withTimeout(fn, 1000, 'page read').catch(() => null);
  if (typeof tab?.playwright?.evaluate !== 'function') return null;
  const top = await read(() => tab.playwright.evaluate(readPageState));
  if (top === null) return null;
  const frame = typeof target?.evaluate === 'function' ? await read(() => target.evaluate(readPageState)) : null;
  return `${top}#${frame ?? ''}`;
}

// A viewport screenshot the model sees (nodeRepl.emitImage). Best effort.
async function showTab(tab, emit) {
  try {
    if (typeof tab?.screenshot !== 'function') return false;
    await emit(await withTimeout(() => tab.screenshot({ fullPage: false }), 10000, 'Screenshot timed out.'));
    return true;
  } catch { return false; }
}

const CHECKBOXES = new Set(['recaptcha', 'hcaptcha', 'turnstile']);
// The checkbox frame and the box inside it. Turnstile's frame sits in a closed
// shadow root, out of a frame locator's reach.
const CHECKBOX_IN_FRAME = {
  recaptcha: ['iframe[src*="/recaptcha/"][src*="/anchor"]:not([src*="size=invisible"])', '#recaptcha-anchor'],
  hcaptcha: ['iframe[src*="hcaptcha.com"][src*="frame=checkbox"]', '#checkbox'],
};
const onScreen = (box, { width, height }) => box.x + box.width > 0 && box.y + box.height > 0 && box.x < width && box.y < height;
const fullyOnScreen = (box, { width, height }) => box.x >= 0 && box.y >= 0 && box.x + box.width <= width && box.y + box.height <= height;

// The page's frames, the first shown human-check checkbox that hasn't passed
// (else the first shown one), a challenge on screen, and which kinds passed
// (their token arrived).
async function readChecks(tab) {
  const page = await tab.playwright.evaluate(readPageFrames, Object.values(CHECK_TOKEN));
  const frames = page.frames.map(({ src, title, box, shown }) => {
    let origin = null;
    try { origin = new URL(src).origin; } catch { /* unparsable */ }
    return { title, origin, kind: checkFrameKind(src), box, shown };
  });
  const passed = kind => page.tokens.includes(CHECK_TOKEN[kind]);
  const checks = frames.filter(frame => frame.shown && CHECKBOXES.has(frame.kind));
  const check = checks.find(frame => !passed(frame.kind)) ?? checks[0];
  return { frames, viewport: page.viewport, passed, solved: Boolean(check && passed(check.kind)), check,
    challenge: frames.find(frame => frame.shown && frame.kind?.endsWith('-challenge') && onScreen(frame.box, page.viewport)) };
}
async function unsolvedCheck(tab) {
  if (typeof tab?.playwright?.evaluate !== 'function') return null;
  const page = await readChecks(tab);
  return page.challenge?.kind ?? (page.check && !page.solved ? page.check.kind : null);
}

const HANDOFF = 'Only a person may solve this. Keep the tab with finishAgentChrome({ keep: [tab] }) and report it as a handoff (tab ID, title, URL and what the screenshot shows); never close it. Continue in this tab when the parent replies.';
const describeFrame = ({ title, origin, kind, box, shown }) =>
  `iframe "${title}" ${origin} at ${box.x},${box.y} ${box.width}x${box.height}${shown ? '' : ' (hidden)'}${kind ? ` [human check: ${kind}]` : ''}`;

/*
 * Look at a page the way a person does: prints its DOM snapshot, then its
 * frames (title, origin, box, and any human-check widget, which a snapshot
 * can't always show), and shows a viewport screenshot (image: false skips
 * it). Returns { snapshot, frames, check, challenge, solved }.
 */
export function createPageLooker({ say = defaultSay, emit = defaultEmit } = {}) {
  return async function lookAtPage(tab, { image = true } = {}) {
    const snapshot = await tab.playwright.domSnapshot();
    const page = await readChecks(tab).catch(() => null);
    say(snapshot);
    if (page?.frames.length) say(page.frames.slice(0, 20).map(describeFrame).join('\n'));
    if (page?.challenge) say(`A ${page.challenge.kind} is on screen. ${HANDOFF}`);
    else if (page?.check && !page.solved) say(`A ${page.check.kind} checkbox has not passed yet: call passHumanCheck(tab).`);
    if (image) await showTab(tab, emit);
    return { snapshot, frames: page?.frames ?? [], check: page?.check ?? null, challenge: page?.challenge ?? null, solved: page?.solved ?? false };
  };
}

/*
 * Pass a reCAPTCHA, hCaptcha or Cloudflare Turnstile checkbox like a person:
 * scroll it into view, move the mouse onto the box (where the tab has a mouse
 * API; otherwise click the box element through its frame), click once, and
 * wait up to timeoutMs for its token. Never clicks a widget something covers.
 * Shows a screenshot of the outcome. Returns { status, kind, message }:
 * "passed", "none" (no check on the page), "challenge" (an image, audio or
 * puzzle test appeared) or "failed" (not passed, or not clickable). Never a
 * solving service, and never a second click.
 */
export function createHumanChecker({ say = defaultSay, emit = defaultEmit, mouse = pluginMouse, sleep = ms => delay(ms),
  random = Math.random, withDialogs = createDialogClicker() } = {}) {
  return async function passHumanCheck(tab, { timeoutMs = 20000 } = {}) {
    const done = async (status, kind, message) => {
      const result = { status, ...(kind ? { kind } : {}), ...(message ? { message } : {}) };
      say(result);
      if (status !== 'none') await showTab(tab, emit);
      return result;
    };
    let page = await readChecks(tab);
    if (page.challenge) return done('challenge', page.challenge.kind, HANDOFF);
    if (!page.check) return done('none');
    const { kind } = page.check;
    // Turnstile often passes by itself within a few seconds.
    for (let waited = 0; kind === 'turnstile' && !page.passed(kind) && waited < 3000; waited += 500) {
      await sleep(500);
      page = await readChecks(tab);
    }
    if (page.passed(kind)) return done('passed', kind);
    let { box } = page.check;
    // Extension tabs may have no tab.cua: click the checkbox element through
    // its frame, which also scrolls it into view.
    const pointer = typeof tab.cua?.click === 'function';
    if (!pointer && !CHECKBOX_IN_FRAME[kind]) return done('failed', kind, `This browser can't click inside a Turnstile widget. ${HANDOFF}`);
    if (pointer && !fullyOnScreen(box, page.viewport)) {
      const { width, height } = page.viewport;
      await tab.cua.scroll({ x: Math.round(width / 2), y: Math.round(height / 2), scrollX: 0,
        scrollY: Math.round(box.y + box.height / 2 - height / 2) });
      await sleep(300);
      page = await readChecks(tab);
      box = page.check?.kind === kind ? page.check.box : null;
      if (!box || !fullyOnScreen(box, page.viewport)) return done('failed', kind, `The check is outside the visible page; not clicking. ${HANDOFF}`);
    }
    // The checkbox sits at the left of all three widgets.
    const to = { x: Math.round(box.x + between([20, 30], random)), y: Math.round(box.y + box.height / 2 + between([-4, 4], random)) };
    if (fullyOnScreen(box, page.viewport) && !await tab.playwright.evaluate(hitsCheck, [to.x, to.y]))
      return done('failed', kind, `Something covers the check; not clicking. ${HANDOFF}`);
    try {
      if (pointer) {
        if (await mouse.moveToPoint(tab, to, page.viewport)) await sleep(between([60, 180], random));
        await withDialogs(tab, () => tab.cua.click(to), { timeoutMs: 10000 });
      } else {
        const [frame, checkbox] = CHECKBOX_IN_FRAME[kind];
        await withDialogs(tab, () => tab.playwright.frameLocator(frame).locator(checkbox).click(), { timeoutMs: 10000 });
      }
    } catch (error) { return done('failed', kind, `The click failed (${error.message}); don't retry it. ${HANDOFF}`); }
    for (let waited = 0; waited < timeoutMs; waited += 500) {
      await sleep(500);
      page = await readChecks(tab);
      if (page.passed(kind)) return done('passed', kind);
      if (page.challenge) return done('challenge', page.challenge.kind, HANDOFF);
    }
    return done('failed', kind, `It did not pass after one click; don't click it again. ${HANDOFF}`);
  };
}

export const clickLikeAPerson = createPersonClicker();
export const lookAtPage = createPageLooker();
export const passHumanCheck = createHumanChecker();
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
  } catch (error) {
    throw new Error(error?.code === 3 ? NOT_DESKTOP : MANUAL_OPEN);
  }
}

async function groupNewTab(browser, tab, { sessionName, say, shared }, timeoutMs = 1000) {
  const call = action => withTimeout(action, timeoutMs, 'Chrome grouping call timed out.');
  try {
    const management = await call(() => browser.capabilities.get('management'));
    const info = (await call(() => browser.tabs.list())).find(info => info.id === tab.id);
    const id = chromeTabId(info);
    const rows = await call(() => management.tabs.query(shared ? { windowType: 'normal' } : {}));
    let row = rows.find(row => row.id === id);
    if (!row || row.url !== info.url || row.title !== info.title) throw new Error('Tab identity changed');
    // Share the Agent Use window: move a tab that opened elsewhere into it.
    const windowId = shared ? sharedWindow(rows) : undefined;
    if (windowId !== undefined && Number.isSafeInteger(row.windowId) && row.windowId !== windowId) {
      await call(() => management.tabs.move(id, { windowId, index: -1 }));
      row = await call(() => management.tabs.get(id));
      if (row.windowId !== windowId) throw new Error('Tab moved elsewhere');
    }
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
    let sawChrome = false;
    const findProfile = async () => {
      const chrome = (await agent.browsers.list()).filter(row => row.type === 'extension' && row.family === 'chrome');
      sawChrome ||= chrome.length > 0;
      return chrome.find(row => row.profileName === profile);
    };
    let info = await phase('list', findProfile);
    timings.openProfile = 0;
    timings.connect = 0;
    if (!info) {
      await phase('openProfile', async () => {
        try { await open(profile); } catch (error) { throw new Error(error?.message === NOT_DESKTOP ? NOT_DESKTOP : MANUAL_OPEN); }
      });
      info = await phase('connect', async () => {
        const deadline = now() + pollTimeoutMs;
        do {
          const found = await findProfile();
          if (found) return found;
          const remaining = deadline - now();
          if (remaining <= 0) break;
          await wait(Math.min(250, remaining));
        } while (true);
        throw new Error(sawChrome ? SLOW_CONNECT : NO_CHROME);
      });
    }
    const browser = registerAgentChrome(await phase('browser', () => agent.browsers.get(info.id)), { say, sessionName, profile });
    const session = activeSession;
    await phase('session', () => browser.nameSession(sessionName));
    const tab = await phase('tab', () => browser.tabs.new());
    session.created.add(tab.id); // Record before grouping/navigation can fail.
    await phase('group', () => groupNewTab(browser, tab, session));
    await phase('navigate', async () => { if (url !== undefined) await tab.goto(url); });
    timings.total = Math.max(0, now() - started);
    return { agent, browser, tab, say, redact, timings, nodeRepl: output.nodeRepl };
  };
}

export const startAgentChrome = createAgentChromeStarter();
