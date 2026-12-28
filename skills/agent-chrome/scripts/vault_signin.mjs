// Vault sign-in for the agent Chrome. The password, extra labelled fields,
// one-time codes, emailed codes/links and SMS codes (through Pneu) go straight
// into the page, and keys the page shows go straight into the vault; callers
// get only non-secret status. Wraps delegate-work's vault-login.mjs,
// email-code.mjs, sms-code.mjs and vault-save.mjs,
// whose rules (chrome.md "Signing in") apply unchanged.
//
// Used by agent_chrome_mcp.mjs as MCP tools.

import { createHash, randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { assertTypeable } from '../../delegate-work/scripts/type-fill.mjs';
import { checkFrameKind, createPacer, pointInBox, readLoadState } from '../../delegate-work/scripts/human-input.mjs';

const WORKER_SCRIPTS = new URL('../../delegate-work/scripts/', import.meta.url);
const SINCE_LIMIT_S = 120;
const FILL_WAIT_MS = 5000;
// Per-key hold, randomised: bank bot sensors (Akamai) reject values injected
// with no key events, so fills type like a person.
const keyDelay = () => 30 + Math.floor(Math.random() * 51);
const originOf = url => { try { return new URL(url).origin; } catch { return null; } };

// "Verify you are human" widgets live in cross-origin iframes inside closed
// shadow roots, so page snapshots never show them and the model has no ref to
// click. human_check finds them by frame address and clicks the checkbox.
// Fields the widgets fill with their token once the check passes. The generic
// "captcha" name counts only as a hidden input: a site's own image-CAPTCHA
// answer box is not a passed check.
const TOKEN_FIELDS = ['captcha', 'cf-turnstile-response', 'g-recaptcha-response', 'h-captcha-response'];
export const tokenPresent = names => names.some(name => [...document.getElementsByName(name)].some(element =>
  typeof element.value === 'string' && element.value.length > 0 &&
  (name !== 'captcha' || (element.tagName === 'INPUT' && element.type === 'hidden'))));
// Run in the frame that holds `element` (a frame element of the widget's
// chain): is it visible, and is it what a click at (x, y) in that frame hits,
// at every shadow-root level up to the document?
export const clickReaches = (element, [x, y]) => {
  for (let node = element; node; ) {
    const style = getComputedStyle(node);
    if (style.visibility === 'hidden' || style.display === 'none' || Number(style.opacity) === 0) return 'hidden';
    const root = node.getRootNode();
    node = node.parentElement ?? (root instanceof ShadowRoot ? root.host : null);
  }
  if (getComputedStyle(element).pointerEvents === 'none') return 'hidden';
  for (let node = element; ; ) {
    const root = node.getRootNode();
    if (root.elementFromPoint(x, y) !== node) return 'covered';
    if (!(root instanceof ShadowRoot)) return 'ok';
    node = root.host;
  }
};
const CHECK_WAIT_MS = 20000;
const PUZZLE = 'An image, audio or puzzle challenge appeared. Only a person may solve it: don\'t click it or submit the form. Stop and report it as a handoff, naming the site and page.';
const KEPT = 'The tab stays open for the user: don\'t close it.';
const FRAME_WAIT_MS = 3000;
const FIELD_WAIT_MS = 5000;

// A checkbox widget's kind; challenge frames (image or puzzle tests) are not widgets.
export function challengeKind(address) {
  const kind = checkFrameKind(address);
  return kind?.endsWith('-challenge') ? null : kind;
}

export function defaultDeps() {
  const lock = readFileSync(fileURLToPath(new URL('./package-lock.json', import.meta.url)));
  return `${homedir()}/.cache/agent-chrome/node/${createHash('sha256').update(lock).digest('hex').slice(0, 16)}`;
}

function safeError(caught) {
  // vault-login, email-code, sms-code and vault-save errors carry only non-secret fields.
  if (caught && ['VaultLoginError', 'EmailCodeError', 'SmsCodeError', 'VaultSecretError', 'VaultCardError'].includes(caught.name)) {
    const out = { error: caught.code, message: caught.message };
    for (const key of ['provider', 'account', 'accountDefaulted', 'username', 'label', 'itemId']) if (caught[key] !== undefined) out[key] = caught[key];
    // Labels (never values) the login can release, offered with missing_field.
    if (caught.code === 'missing_field' && Array.isArray(caught.fieldLabels)) out.fieldLabels = [...caught.fieldLabels];
    return out;
  }
  if (caught instanceof SignInError) return { error: caught.code, message: caught.message };
  return { error: 'upstream_error', message: 'The sign-in tool failed; details omitted.' };
}

// Runs in the page: what the next copy puts on the clipboard lands in
// window[key].value instead, and never reaches the system clipboard.
function catchCopy(key) {
  const state = window[key] = { value: '' };
  const keep = text => { if (!state.value && typeof text === 'string' && text.trim()) state.value = text.trim(); };
  const clip = navigator.clipboard;
  const { writeText, write } = clip ?? {};
  const own = clip ? { writeText: Object.hasOwn(clip, 'writeText'), write: Object.hasOwn(clip, 'write') } : {};
  if (clip) {
    clip.writeText = async text => keep(String(text));
    clip.write = async items => { for (const item of items) if (item.types.includes('text/plain')) keep(await (await item.getType('text/plain')).text()); };
  }
  const onCopy = event => {
    let set = '';
    if (event.clipboardData) event.clipboardData.setData = (type, text) => { if (/^text(\/plain)?$/i.test(type)) set = String(text); };
    const box = event.target;
    const selected = box?.selectionEnd > box?.selectionStart ? box.value.slice(box.selectionStart, box.selectionEnd) : String(getSelection());
    event.preventDefault();
    setTimeout(() => keep(set || selected));
  };
  addEventListener('copy', onCopy, true);
  state.restore = () => {
    removeEventListener('copy', onCopy, true);
    if (clip) for (const [name, fn] of Object.entries({ writeText, write })) { if (own[name]) clip[name] = fn; else delete clip[name]; }
    delete window[key];
  };
}

export class SignInError extends Error {
  constructor(code, message) { super(message); this.name = 'SignInError'; this.code = code; }
}

export const UNNAMED_PASSWORD = 'input[type="password"]:visible';
// A field by role and name, or by its placeholder: an empty <label> leaves a
// placeholder-only field with no name, and snapshots then show only /placeholder.
export const findField = (frame, spec) => (spec.passwordInput ? frame.locator(UNNAMED_PASSWORD)
  : frame.getByRole(spec.role, { name: spec.name, exact: true })
    .or(frame.getByRole(spec.role).and(frame.getByPlaceholder(spec.name, { exact: true }))));
// A Playwright MCP snapshot ref, e12, or f1e12 inside an iframe.
export const REF = /^(f\d+)?e\d+$/;
// Input types a code can be typed into.
const TEXT_INPUTS = ['text', 'tel', 'number', 'password', 'email', 'search', 'url'];
// An unnamed password field ({} or an empty name) means the frame's one visible
// password input: some bank forms label it only visually. Code fields (`ref`)
// may instead be a snapshot ref, for code boxes with no accessible name.
function field(spec, name, { unnamedPassword = false, ref = false } = {}) {
  if (spec === undefined || spec === null) return undefined;
  if (typeof spec === 'string') {
    const at = spec.indexOf(':');
    spec = at > 0 ? { role: spec.slice(0, at), name: spec.slice(at + 1) } : { name: spec };
  }
  if (ref && typeof spec === 'object' && spec.ref !== undefined) {
    if (spec.name !== undefined || typeof spec.ref !== 'string' || !REF.test(spec.ref))
      throw new SignInError('bad_target', `${name} needs exactly one of name or ref; a ref is the [ref=...] value from your latest snapshot, such as e12 or f1e12.`);
    return { ref: spec.ref };
  }
  if (unnamedPassword && typeof spec === 'object' && (spec.name === undefined || spec.name === '') &&
      (spec.role === undefined || spec.role === 'textbox'))
    return { role: 'textbox', name: '', passwordInput: true };
  if (typeof spec !== 'object' || typeof spec.name !== 'string' || !spec.name.trim() ||
      (spec.role !== undefined && !/^[a-z]+$/.test(spec.role)))
    throw new SignInError('bad_target', `${name} needs { role?, name } from the page snapshot${unnamedPassword ? ', or {} when the snapshot shows it with no name' : ''}${ref ? ', or { ref } from your latest snapshot when the field has no name' : ''}.`);
  return { role: spec.role ?? 'textbox', name: spec.name };
}

const MAX_EXTRA_FIELDS = 8;
// extra_fields: [{ vault_label, field }], the vault login's field label and the page field.
function extraFields(value) {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.length > MAX_EXTRA_FIELDS)
    throw new SignInError('bad_target', `extra_fields must be a list of at most ${MAX_EXTRA_FIELDS} { vault_label, field } entries.`);
  const labels = new Set();
  return value.map((entry, index) => {
    const label = entry?.vault_label;
    if (typeof label !== 'string' || !label.trim() || label.length > 64 || /[\u0000-\u001f\u007f]/.test(label) ||
        labels.has(label.trim().toLowerCase()))
      throw new SignInError('bad_target', 'Each extra_fields entry needs a distinct vault_label (the field\'s label in the vault login, at most 64 characters).');
    labels.add(label.trim().toLowerCase());
    const spec = field(entry.field, `extra_fields[${index}].field`);
    if (!spec) throw new SignInError('bad_target', `extra_fields[${index}].field needs { role?, name } from the page snapshot.`);
    return { label, spec };
  });
}

// The boxes of a one-box-per-character code field that starts at `first`.
// Walking up at most four ancestors, the first one holding `count` or more
// visible form fields must hold exactly `count`, `first` leading, all enabled
// inputs of its type that look like digit boxes: maxlength 1 (the usual
// markup), or equal widths of at most 64 px (widgets that trim the value in
// script; a plain text input is about 150 px). Null otherwise, so an ordinary
// field beside other inputs is typed as one field. Any other visible field in the
// group's container (even a checkbox) also refuses: safety over coverage.
async function segmentBoxes(first, count) {
  if (count < 2 || typeof first.evaluateHandle !== 'function') return null;
  const list = await first.evaluateHandle((start, n) => {
    const fields = root => [...root.querySelectorAll('input, textarea, select')]
      .filter(el => el.type !== 'hidden' && el.getClientRects().length > 0);
    let root = start.parentElement;
    for (let depth = 0; root && depth < 4; depth++, root = root.parentElement) {
      const group = fields(root);
      if (group.length < n) continue;
      if (group.length > n || group[0] !== start) return [];
      const widths = group.map(el => el.getBoundingClientRect().width);
      const boxes = group.every(el => el.tagName === 'INPUT' && el.type === start.type && !el.disabled && !el.readOnly) &&
        (group.every(el => el.maxLength === 1) || widths.every(width => width > 0 && width <= 64 && Math.abs(width - widths[0]) < 1));
      return boxes ? group : [];
    }
    return [];
  }, count);
  const boxes = [...(await list.getProperties()).values()].map(item => item.asElement()).filter(Boolean);
  await list.dispose();
  return boxes.length === count ? boxes : null;
}

// `register` receives each secret before it reaches the page, so the MCP front
// can redact it from later snapshots.
// `resolveRef(ref, key)` asks the Playwright MCP server that took the snapshot
// to store the ref's element on its frame's window under `key` (refs exist only
// in that server's connection); it throws when the ref doesn't resolve.
export function createSignIn({ endpoint, deps = defaultDeps(), register = () => {}, keep = async () => 0,
  loadModules, connectBrowser, checkWaitMs = CHECK_WAIT_MS, pace = createPacer(), resolveRef } = {}) {
  let browser, modules, running = 0;
  const adapters = new WeakMap();
  const marks = new WeakMap();
  const smsMarks = new WeakMap();
  const load = async () => {
    modules ??= loadModules ? Promise.resolve(loadModules()) : Promise.all([
      import(new URL('vault-login.mjs', WORKER_SCRIPTS)),
      import(new URL('email-code.mjs', WORKER_SCRIPTS)),
      import(new URL('sms-code.mjs', WORKER_SCRIPTS)),
      import(new URL('vault-save.mjs', WORKER_SCRIPTS)),
      import(new URL('vault-card.mjs', WORKER_SCRIPTS)),
    ]).then(([vault, email, sms, save, card]) => ({ vault, email, sms, save, card }));
    return modules;
  };
  const connect = async () => {
    if (browser?.isConnected()) return browser;
    if (connectBrowser) return (browser = await connectBrowser(endpoint));
    const { chromium } = createRequire(`${deps}/package.json`)('playwright-core');
    browser = await chromium.connectOverCDP(endpoint, { timeout: 15000, noDefaults: true });
    // Without a listener, this second connection dismisses every dialog the page opens, before the worker can answer it.
    // While one of these tools runs, though, the worker can't answer: then it is closed as Playwright would.
    for (const context of browser.contexts()) context.on('dialog', dialog => {
      if (running) (dialog.type() === 'beforeunload' ? dialog.accept() : dialog.dismiss()).catch(() => {});
    });
    return browser;
  };
  const pages = async () => (await connect()).contexts().flatMap(context => context.pages());
  async function findPage(tabUrl) {
    const all = await pages();
    let matches = all;
    if (tabUrl) {
      matches = all.filter(page => page.url() === tabUrl);
      if (!matches.length) {
        let wanted;
        try { wanted = new URL(tabUrl); } catch { throw new SignInError('bad_target', 'tab_url is not a URL.'); }
        matches = all.filter(page => {
          try { const url = new URL(page.url()); return url.origin === wanted.origin && url.pathname === wanted.pathname; }
          catch { return false; }
        });
      }
    } else {
      matches = all.filter(page => /^https?:/.test(page.url()));
    }
    if (matches.length !== 1)
      throw new SignInError('no_tab', matches.length ? 'More than one of your tabs matches; pass the exact tab_url.'
        : 'None of your tabs matches; pass tab_url exactly as the snapshot shows it.');
    return matches[0];
  }
  // vault-login/email-code expect an async url(), goto() and tab.playwright
  // locators. The "tab" they see is the frame holding the fields: they match
  // and release the login for that frame's own address, so a login form in an
  // iframe on the site's login host works, and a frame on any other host gets
  // no_match or host_mismatch from vault-login's usual rules.
  const adapter = frame => {
    if (!adapters.has(frame)) adapters.set(frame, {
      url: async () => frame.url(),
      goto: async url => { register(url); await frame.goto(url); },
      playwright: frame,
    });
    return adapters.get(frame);
  };
  const mainFrame = page => (typeof page.mainFrame === 'function' ? page.mainFrame() : page);
  // The one frame of this tab (any depth, any origin) holding every named field
  // exactly once. Login forms often sit in iframes.
  async function locate(page, specs) {
    if (!specs.length) return mainFrame(page);
    const deadline = Date.now() + FIELD_WAIT_MS;
    for (;;) {
      const hits = [];
      for (const frame of page.frames()) {
        const counts = await Promise.all(specs.map(spec =>
          findField(frame, spec).count().catch(() => 0)));
        if (specs.some((spec, i) => spec.passwordInput && counts[i] > 1))
          throw new SignInError('bad_target', 'More than one visible password input in one frame, so the unnamed password field is ambiguous; do not submit, stop and report.');
        if (counts.some(count => count > 1))
          throw new SignInError('bad_target', 'More than one field has that role and name; take a fresh snapshot and use a more specific name.');
        if (counts.every(count => count === 1)) hits.push(frame);
      }
      if (hits.length === 1) return hits[0];
      if (hits.length > 1)
        throw new SignInError('bad_target', 'Those fields appear in more than one frame; take a fresh snapshot and use more specific names.');
      if (Date.now() >= deadline)
        throw new SignInError('no_field', specs.length > 1
          ? 'No frame of this tab has all of those fields; fill fields in different frames with separate calls, using the exact names from a fresh snapshot.'
          : 'No field with that role and name in this tab or its frames; take a fresh snapshot and use the exact name, or the /placeholder text of a field shown with no name (for a password field shown with no name, pass password_field {}).');
      await page.waitForTimeout(250);
    }
  }
  // A code field given by snapshot ref: the MCP server resolves the ref (its
  // aria-ref lookup, as for its own tools) and parks the element on its
  // frame's window under a random key; the one frame of this tab whose window
  // holds it becomes the frame the code is matched and released for, as
  // locate() does for role/name. The element stays bound for the fill.
  // `anyElement` skips the text-field check (a key shown in a code block).
  async function locateRef(page, spec, { anyElement = false } = {}) {
    const stale = `No element ${spec.ref} in your latest snapshot; take a fresh snapshot and pass code_field { ref } from it.`;
    if (typeof resolveRef !== 'function') throw new SignInError('bad_target', 'Snapshot refs are not available here; pass the field as { role?, name }.');
    const key = `__agentChromeField_${randomBytes(12).toString('hex')}`;
    try { await resolveRef(spec.ref, key); } catch { throw new SignInError('no_field', stale); }
    const hits = [];
    for (const frame of page.frames()) {
      const found = await frame.evaluateHandle(name => {
        const held = Object.getOwnPropertyDescriptor(window, name)?.value;
        if (held === undefined) return null;
        delete window[name];
        return held instanceof Element ? held : null;
      }, key).catch(() => null);
      const element = found?.asElement?.();
      if (element) hits.push({ frame, element });
      else await found?.dispose?.().catch(() => {});
    }
    if (hits.length !== 1) {
      for (const hit of hits) await hit.element.dispose().catch(() => {});
      throw new SignInError('no_field', stale);
    }
    const [{ frame, element }] = hits;
    const node = await element.evaluate(el => ({ tag: el.tagName, type: el.type })).catch(() => null);
    if (!node || !(anyElement || node.tag === 'TEXTAREA' || (node.tag === 'INPUT' && TEXT_INPUTS.includes(node.type)))) {
      await element.dispose().catch(() => {});
      throw new SignInError('bad_target', `${spec.ref} is not a text field; pass the code box (the first box when there is one box per digit) from your latest snapshot.`);
    }
    return { frame, spec: { ...spec, element } };
  }
  // The frame and field spec of a code field given by role/name or by ref.
  const locateCode = async (page, spec) => (spec.ref ? locateRef(page, spec) : { frame: await locate(page, [spec]), spec });
  // A fill target. vault-login/email-code check the page's origin just before
  // calling fill(); a plain locator.fill could then wait up to 30 s while the
  // page navigates elsewhere. So bind to the element within 5 s, check that its
  // document has that origin (and, for passwords, that it is a password input or
  // a text box marked new-/current-password),
  // clear it (select all + Delete, which carries no value), type the value one
  // key at a time, checking the page before each key, and check the page
  // again. Like a person, and for bot sensors: the first fill on a page that
  // loaded under 2 s ago waits until 1-2 s after the load, later fills pause
  // 150-500 ms (human-input.mjs), and the mouse moves onto the field before
  // typing (one move, which the CDP proxy turns into a curved path). Errors say "Refused", which the helpers report as browser_refused
  // (stop, don't retry).
  // Secret values are registered for redaction before they reach the page, and
  // what the field holds afterwards (truncated or reformatted) too. The
  // username is not secret (the tool returns it), so it stays readable.
  // Best effort: a field it can't place is typed into without the move.
  const pointAt = async (frame, handle) => {
    try {
      const mouse = typeof frame.page === 'function' ? frame.page().mouse : undefined;
      if (!mouse || typeof handle.boundingBox !== 'function') return;
      await handle.scrollIntoViewIfNeeded({ timeout: FILL_WAIT_MS });
      const box = await handle.boundingBox();
      if (!box || !(box.width > 0 && box.height > 0)) return;
      const to = pointInBox(box);
      await mouse.move(to.x, to.y);
    } catch { /* typing still works without the move */ }
  };
  // Only code fields (`segmented`) may be split one character per box. A ref
  // field arrives already bound to its element (`spec.element`).
  const target = (frame, spec, { secret = true, password = false, segmented = false } = {}) => {
    const locator = spec.element ? null : findField(frame, spec);
    let handle = spec.element;
    return {
      fill: async value => {
        // A line break or tab would press Enter or Tab mid-value: refuse before any key.
        assertTypeable(value);
        // The origin the helper just checked, read before the pause.
        const expected = originOf(frame.url());
        const moved = () => { if (originOf(frame.url()) !== expected) throw new Error('Refused: the page moved during the fill.'); };
        await pace(() => frame.evaluate(readLoadState));
        moved();
        handle = spec.element ?? await locator.elementHandle({ timeout: FILL_WAIT_MS });
        const node = await handle.evaluate(element => ({ origin: element.ownerDocument.location.origin,
          tag: element.tagName, type: element.type, autocomplete: element.autocomplete, connected: element.isConnected }));
        if (!expected || node.origin !== expected) throw new Error('Refused: the field is not on the checked page.');
        if (node.connected === false) throw new Error('The field left the page; take a fresh snapshot.');
        // A text box the site marks as a password counts (TikTok's sign-up, 2026-12-14).
        if (password && !(node.tag === 'INPUT' && (node.type === 'password' || /\b(?:new|current)-password\b/i.test(node.autocomplete ?? ''))))
          throw new Error('Refused: the password field is not a password input.');
        if (secret) register(value);
        await pointAt(frame, handle);
        moved();
        const keys = Array.from(value);
        // One box per character: type() refocuses its element on
        // every call, so typing every key at the first box left one digit there.
        const boxes = segmented ? await segmentBoxes(handle, keys.length) : null;
        // Code widgets read clearing an empty box as Backspace and clear the box
        // before it (one digit stayed on ClaveÚnica, 2026-12-14): boxes clear
        // first, last to first and only when filled.
        for (const box of boxes ? [...boxes].reverse() : [handle])
          if (!boxes || await box.inputValue()) await box.fill('', { timeout: FILL_WAIT_MS });
        for (const [index, key] of keys.entries()) {
          moved();
          await (boxes?.[index] ?? handle).type(key, { delay: keyDelay(), timeout: FILL_WAIT_MS });
        }
        moved();
        if (secret) { try { register(await handle.inputValue()); } catch { /* snapshots hide field values anyway */ } }
      },
      evaluate: (fn, arg) => (handle ?? locator).evaluate(fn, arg),
      inputValue: () => (handle ?? locator).inputValue(),
      selectOption: value => (handle ?? locator).selectOption(value, { timeout: FILL_WAIT_MS }),
      typesItself: true, // vault-card.mjs: no pressSequentially needed
    };
  };

  // Visible challenge widgets on the page, an image or puzzle test on show
  // (`puzzle`, its kind), and whether a widget already passed.
  async function challengeState(page) {
    const widgets = [];
    let puzzle = null;
    for (const frame of page.frames()) {
      const kind = checkFrameKind(frame.url());
      if (!kind) continue;
      const element = await frame.frameElement().catch(() => null);
      const box = await element?.boundingBox().catch(() => null);
      if (!box || !(box.width > 0 && box.height > 0)) continue;
      if (!kind.endsWith('-challenge')) widgets.push({ kind, frame, element, box });
      // Hidden until the widget asks for one (visibility: hidden, off-page).
      else if (!puzzle && box.y + box.height > 0 && await element.isVisible().catch(() => false)) puzzle = kind;
    }
    // The token lands in the document that embeds the widget, which may itself
    // be a login iframe; check those documents and the top page.
    const holders = new Set([mainFrame(page), ...widgets.map(widget => widget.frame.parentFrame?.()).filter(Boolean)]);
    let solved = false;
    for (const holder of holders) if (await holder.evaluate(tokenPresent, TOKEN_FIELDS).catch(() => false)) solved = true;
    return { widgets, solved, puzzle };
  }

  // Scroll the widget into view and make sure a trusted click at its checkbox
  // lands on it: inside the viewport, visible, and not covered by the page at
  // any frame or shadow-root level we can reach. Returns the click point or a refusal.
  async function clickPoint(page, widget) {
    await widget.element.scrollIntoViewIfNeeded().catch(() => {});
    const box = await widget.element.boundingBox().catch(() => null);
    const [width, height] = await mainFrame(page).evaluate(() => [innerWidth, innerHeight]).catch(() => [0, 0]);
    if (!box) return { refused: 'The human check widget is gone.' };
    // The checkbox sits at the widget's left edge in all three widgets.
    const x = box.x + 24, y = box.y + box.height / 2;
    if (!(x >= 0 && y >= 0 && x < width && y < height)) return { refused: 'The human check widget is outside the visible page.' };
    for (let child = widget.frame, parent = child.parentFrame?.(); parent; child = parent, parent = parent.parentFrame?.()) {
      const element = child === widget.frame ? widget.element : await child.frameElement();
      const isTop = parent === mainFrame(page) || !parent.parentFrame?.();
      const offset = isTop ? { x: 0, y: 0 } : await (await parent.frameElement()).boundingBox();
      let verdict;
      try { verdict = await element.evaluate(clickReaches, [x - offset.x, y - offset.y]); }
      catch { if (isTop) verdict = 'unreachable'; else continue; } // cross-process levels we can't inspect
      if (verdict !== 'ok') return { refused: `The human check widget is ${verdict === 'hidden' ? 'hidden' : 'covered by something else'} on the page; not clicking. Stop and report it.` };
    }
    return { x, y };
  }

  // A person solves an image or puzzle test in this tab, so the run leaves it open.
  async function handOff(page, kind, clicked, challenge) {
    let kept = 0;
    try { kept = await keep(page.url()); } catch { /* then it closes with the run */ }
    return { present: true, kind, clicked, solved: false, challenge, message: kept ? `${PUZZLE} ${KEPT}` : PUZZLE };
  }

  // A payment card from the Agents vault, filled field by field through the
  // same typing as sign-in fills, so the number and CVC are redacted and never returned.
  async function vaultCardFill({ tab_url, title, expiry_format, ...fields } = {}) {
    try {
      const page = await findPage(tab_url);
      const card = await (await load()).card.openVaultCard({ tab: { url: async () => page.url() }, title });
      const filled = {};
      for (const [key, method] of [['number_field', 'fillNumber'], ['expiry_field', 'fillExpiry'], ['cvc_field', 'fillCvc'],
        ['name_field', 'fillName'], ['postal_field', 'fillPostalCode']]) {
        const spec = field(fields[key], key);
        if (!spec) continue;
        filled[key] = await card[method](target(await locate(page, [spec]), spec, { secret: key === 'number_field' || key === 'cvc_field' }),
          { format: expiry_format });
      }
      return { card: card.info, ...filled };
    } catch (caught) { return safeError(caught); }
  }

  async function keepTab({ tab_url } = {}) {
    try {
      if (await keep((await findPage(tab_url)).url())) return { kept: true };
      return { kept: false, message: 'This run has no tab at that address, so nothing was kept.' };
    } catch (caught) { return safeError(caught); }
  }

  async function humanCheck({ tab_url } = {}) {
    try {
      const page = await findPage(tab_url);
      // A fresh connection learns about cross-origin iframes shortly after it attaches.
      let before = await challengeState(page);
      for (let waited = 0; !before.widgets.length && !before.puzzle && waited < FRAME_WAIT_MS; waited += 250) {
        await page.waitForTimeout(250);
        before = await challengeState(page);
      }
      // An image test can pop up with no checkbox, as an invisible reCAPTCHA's does.
      const kind = before.widgets[0]?.kind ?? before.puzzle?.replace('-challenge', '');
      if (before.puzzle && !before.solved) return handOff(page, kind, false, before.puzzle);
      if (!before.widgets.length) return { present: false, solved: before.solved };
      const widget = before.widgets[0];
      if (before.solved) return { present: true, kind, solved: true };
      const point = await clickPoint(page, widget);
      if (point.refused) return { present: true, kind, clicked: false, solved: false, message: point.refused };
      const { x, y } = point;
      await page.mouse.move(x - 60, y - 12, { steps: 8 });
      await page.mouse.move(x, y, { steps: 6 });
      await page.mouse.click(x, y, { delay: 70 });
      const deadline = Date.now() + checkWaitMs;
      while (Date.now() < deadline) {
        const after = await challengeState(page);
        if (after.solved) return { present: true, kind, clicked: true, solved: true };
        if (after.puzzle) return handOff(page, kind, true, after.puzzle);
        await page.waitForTimeout(500);
      }
      return { present: true, kind, clicked: true, solved: false,
        message: 'The human check did not pass after one click; the site may be rejecting this automated browser. Do not submit the sign-in form and do not keep clicking; stop and report it.' };
    } catch (caught) { return safeError(caught); }
  }

  async function vaultSignIn({ tab_url, account, username_field, password_field, extra_fields } = {}) {
    try {
      const user = field(username_field, 'username_field');
      const pass = field(password_field, 'password_field', { unnamedPassword: true });
      const extras = extraFields(extra_fields);
      const page = await findPage(tab_url);
      // Extra fields must sit in the same frame as the username and password.
      const frame = await locate(page, [user, pass, ...extras.map(extra => extra.spec)].filter(Boolean));
      const { vault } = await load();
      const login = await vault.openVaultLogin(adapter(frame), account === undefined ? {} : { account });
      const result = { info: login.info };
      if (frame !== mainFrame(page)) result.frame = originOf(frame.url());
      if (user) result.username = await login.fillUsername(target(frame, user, { secret: false }));
      // Treated as secrets even when plain text: registered before they reach the page.
      // The password goes last: a page that reformats a field (a RUT) can re-render the form and clear it.
      if (extras.length) {
        result.extra_fields = [];
        for (const extra of extras) {
          try { result.extra_fields.push({ vault_label: extra.label, ...await login.fillField(extra.label, target(frame, extra.spec)) }); }
          catch (caught) {
            // Report what is already filled, so a retry with a label from
            // fieldLabels needs only the remaining fields.
            const failed = safeError(caught);
            return { ...failed, ...(failed.error === 'missing_field' ? { retry: `Call vault_sign_in again with only the remaining extra_fields${pass ? ' and password_field' : ''}, using the fieldLabels entry that matches this form field; the fields already filled stay filled. If none matches, do not submit; stop and report.` } : {}),
              filled: { info: result.info, ...(result.frame ? { frame: result.frame } : {}),
                ...(result.username ? { username: result.username } : {}),
                ...(result.extra_fields.length ? { extra_fields: result.extra_fields } : {}) } };
          }
        }
      }
      if (pass) result.password = await login.fillPassword(target(frame, pass, { password: true }));
      // Snapshots can't show these widgets; tell the model before it submits.
      const check = await challengeState(page);
      if (check.widgets.length) result.human_check = { present: true, kind: check.widgets[0].kind, solved: check.solved };
      return result;
    } catch (caught) { return safeError(caught); }
  }

  async function vaultOneTimeCode({ tab_url, account, code_field } = {}) {
    try {
      const named = field(code_field, 'code_field', { ref: true });
      if (!named) throw new SignInError('bad_target', 'code_field is required.');
      const page = await findPage(tab_url);
      const { frame, spec } = await locateCode(page, named);
      const { vault } = await load();
      const login = await vault.openVaultLogin(adapter(frame), account === undefined ? {} : { account });
      return { code: await login.fillOneTimeCode(target(frame, spec, { segmented: true })) };
    } catch (caught) { return safeError(caught); }
  }

  async function emailCodeMark({ tab_url } = {}) {
    try {
      const page = await findPage(tab_url);
      marks.set(page, new Date());
      return { marked: true };
    } catch (caught) { return safeError(caught); }
  }

  async function emailCode({ tab_url, code_field, account, sender, kind, sent_seconds_ago, timeout_seconds } = {}) {
    try {
      const page = await findPage(tab_url);
      let since = marks.get(page);
      if (sent_seconds_ago !== undefined) {
        if (!Number.isFinite(sent_seconds_ago) || sent_seconds_ago < 0 || sent_seconds_ago > SINCE_LIMIT_S)
          throw new SignInError('bad_options', `sent_seconds_ago must be 0-${SINCE_LIMIT_S}.`);
        since = new Date(Date.now() - sent_seconds_ago * 1000);
      }
      if (!since) throw new SignInError('bad_options', 'Call email_code_mark right before the action that sends the email, or pass sent_seconds_ago.');
      const named = field(code_field, 'code_field', { ref: true });
      const { frame, spec } = named ? await locateCode(page, named) : { frame: mainFrame(page) };
      const options = { site: adapter(frame), since };
      if (account !== undefined) options.account = account;
      if (sender !== undefined) options.sender = sender;
      if (kind !== undefined) options.kind = kind;
      if (timeout_seconds !== undefined) options.timeoutMs = Math.round(Number(timeout_seconds) * 1000);
      const { email } = await load();
      const handle = await email.waitForEmailCode(options);
      const result = { info: handle.info };
      if (handle.info.kind === 'code') {
        if (!spec) throw new SignInError('bad_target', 'A code arrived; call again with code_field to fill it.');
        result.code = await handle.fill(target(frame, spec, { segmented: true }));
      } else if (handle.info.kind === 'link') {
        result.link = await handle.openLink(adapter(frame));
      }
      return result;
    } catch (caught) { return safeError(caught); }
  }

  async function smsCodeMark({ tab_url } = {}) {
    try {
      const page = await findPage(tab_url);
      smsMarks.set(page, new Date());
      return { marked: true };
    } catch (caught) { return safeError(caught); }
  }

  // The SMS code goes from Pneu into code_field, registered for redaction first.
  async function smsCode({ tab_url, code_field, sender, sent_seconds_ago, timeout_seconds } = {}) {
    try {
      const page = await findPage(tab_url);
      let since = smsMarks.get(page);
      if (sent_seconds_ago !== undefined) {
        if (!Number.isFinite(sent_seconds_ago) || sent_seconds_ago < 0 || sent_seconds_ago > SINCE_LIMIT_S)
          throw new SignInError('bad_options', `sent_seconds_ago must be 0-${SINCE_LIMIT_S}.`);
        since = new Date(Date.now() - sent_seconds_ago * 1000);
      }
      if (!since) throw new SignInError('bad_options', 'Call sms_code_mark right before the action that sends the SMS, or pass sent_seconds_ago.');
      const named = field(code_field, 'code_field', { ref: true });
      if (!named) throw new SignInError('bad_target', 'code_field is required.');
      const { frame, spec } = await locateCode(page, named);
      const options = { site: adapter(frame), since };
      if (sender !== undefined) options.sender = sender;
      if (timeout_seconds !== undefined) options.timeoutMs = Math.round(Number(timeout_seconds) * 1000);
      const { sms } = await load();
      const handle = await sms.waitForSmsCode(options);
      return { info: handle.info, code: await handle.fill(target(frame, spec, { segmented: true })) };
    } catch (caught) { return safeError(caught); }
  }

  // Saves the key or token one element shows to a new Agents item through
  // vault-save.mjs, for the frame's HTTPS origin. The value is registered for
  // redaction the moment it is read, so later snapshots show [redacted] and
  // screenshots stay refused until the tab loads a new document. If nothing
  // was read, the value may still be showing, so a snapshot now would show it.
  // A key the page hands only to its Copy button: click it with the copy
  // caught in the button's frame, then save what it copied.
  async function saveCopied(page, button, save, options, onRead) {
    const { frame, spec } = button.ref ? await locateRef(page, button, { anyElement: true }) : { frame: await locate(page, [button]), spec: button };
    const key = `__agentChromeCopy_${randomBytes(12).toString('hex')}`;
    try {
      await frame.evaluate(catchCopy, key);
      await (spec.element ?? findField(frame, spec)).click();
      let value;
      for (const deadline = Date.now() + 10000; !(value = await frame.evaluate(name => window[name]?.value, key)) && Date.now() < deadline;)
        await new Promise(resolve => setTimeout(resolve, 300));
      if (!value) throw new SignInError('nothing_copied', 'The button copied nothing within 10 s; nothing was saved.');
      return await save.saveSecretFromPage(adapter(frame), { count: async () => 1, evaluate: async () => ({ value }) }, options, { onRead });
    } finally {
      await frame.evaluate(name => window[name]?.restore(), key).catch(() => {});
      await spec.element?.dispose().catch(() => {});
    }
  }

  async function vaultSaveSecret({ tab_url, field: shown, copy_button, title, field_label, url, notes } = {}) {
    let read = false, label = false, button;
    try {
      const named = field(shown, 'field', { ref: true });
      button = field(copy_button && typeof copy_button === 'object' && copy_button.ref === undefined ? { role: 'button', ...copy_button } : copy_button, 'copy_button', { ref: true });
      if (!named === !button) throw new SignInError('bad_target', 'Pass exactly one of field or copy_button.');
      const page = await findPage(tab_url);
      const options = { title };
      if (field_label !== undefined) options.field = field_label;
      if (url !== undefined) options.url = url;
      if (notes !== undefined) options.notes = notes;
      const { save } = await load();
      const onRead = value => {
        // Short words with no digits are a label or heading, not a key.
        if (value.length < 20 && !/\d/.test(value) && /[A-Z][a-z]/.test(value)) { label = true; throw new Error('label'); }
        read = true; register(value);
      };
      if (button) return await saveCopied(page, button, save, options, onRead);
      // A Show or Generate result can land seconds after the click or its popup:
      // look again (never snapshot) while the field is missing, masked or empty.
      const retry = ['hidden_value', 'empty_value', ...(named.ref ? [] : ['no_field'])];
      for (const deadline = Date.now() + 10000; ;) {
        let spec;
        try {
          let frame;
          ({ frame, spec } = named.ref ? await locateRef(page, named, { anyElement: true }) : { frame: await locate(page, [named]), spec: named });
          // A ref's element is already bound; count it only while it is still on the page.
          const locator = spec.element ? { count: () => spec.element.evaluate(el => (el.isConnected ? 1 : 0)), evaluate: fn => spec.element.evaluate(fn) } : findField(frame, spec);
          return await save.saveSecretFromPage(adapter(frame), locator, options, { onRead });
        } catch (caught) {
          if (read || label || Date.now() > deadline || !retry.includes(caught?.code)) throw caught;
          await new Promise(resolve => setTimeout(resolve, 300));
        } finally { await spec?.element?.dispose().catch(() => {}); }
      }
    } catch (caught) {
      if (label) return { error: 'looks_like_label', message: 'That element shows words, not a key; nothing was saved. Without a snapshot, pass the box that holds the key as { role: "textbox", name } (the tool waits up to 10 s for it) and call again.' };
      const out = safeError(caught);
      if (!read && copy_button === undefined && !['hidden_value', 'empty_value', 'bad_input'].includes(out.error))
        out.message = 'Nothing was read or saved. Keep the dialog open: the key may not be shown again. If it is showing, click the site\'s Hide control before any snapshot or screenshot, then snapshot, check tab_url and field, click Show and call again right away; if there is no Hide control, take no snapshot and stop and report.';
      return out;
    }
  }

  async function close() {
    // Disconnect only; never close the shared browser or the run's tabs here.
    try { await browser?.close(); } catch { /* already gone */ }
  }
  const tools = { vaultSignIn, vaultOneTimeCode, emailCodeMark, emailCode, smsCodeMark, smsCode, humanCheck, keepTab, vaultCardFill, vaultSaveSecret };
  const counted = tool => async args => {
    running++;
    try { return await tool(args); } finally { running--; }
  };
  return { ...Object.fromEntries(Object.entries(tools).map(([name, tool]) => [name, counted(tool)])), close };
}
