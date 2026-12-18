#!/usr/bin/env node
// The MCP server an agent-chrome worker talks to (stdio).
//
//   node agent_chrome_mcp.mjs --mode read|interactive --broker SOCKET \
//     --run-dir DIR [--deps DIR] [--upload-file PATH ...]
//
// It starts this run's CDP proxy (cdp_proxy.mjs) on the broker socket, runs
// pinned Playwright MCP against that proxy, and relays MCP between the client
// and Playwright, with:
//   - only the mode's tools listed and callable, no `filename` arguments (tool
//     output never goes to files), and navigation only to http(s)/about:blank;
//   - in interactive mode, vault sign-in tools (vault_signin.mjs). Their secrets
//     (including extra labelled fields, even plain ones)
//     are registered before they reach the page and redacted (raw, URL-encoded,
//     JSON/YAML-escaped) from every later Playwright response. After a secret
//     fill, textbox values are hidden in snapshots, browser_find is refused,
//     and element targets must be snapshot refs, so the page can't be used as
//     an oracle for the secret. Screenshots are refused until every tab of the
//     run has loaded a new document since the last fill (the proxy tracks
//     main-frame loaderIds; same-document changes and history navigations
//     don't count), so the filled fields are gone. vault_save_secret registers
//     the key it reads from the page the same way;
//   - in interactive mode with --upload-file, browser_file_upload, which passes
//     only when every path is one of those files (after realpath); without
//     --upload-file the tool is not listed;
//   - the run's owned tab IDs written to RUN_DIR/owned-targets.json so the
//     runner can close leftovers; on exit it closes them itself.
// Any MCP client (Claude Code, Codex, Gemini) can use it the same way.

import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { copyFileSync, mkdirSync, mkdtempSync, readdirSync, realpathSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { basename } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { createInterface } from 'node:readline';
import { allowedUrl, connectBroker, createDocuments, startProxy } from './cdp_proxy.mjs';
import { createSignIn, defaultDeps, REF } from './vault_signin.mjs';

export const READ_TOOLS = Object.freeze([
  'browser_navigate', 'browser_navigate_back', 'browser_snapshot', 'browser_find',
  'browser_wait_for', 'browser_tabs', 'browser_take_screenshot',
]);
export const INTERACTIVE_TOOLS = Object.freeze([
  'browser_click', 'browser_type', 'browser_fill_form', 'browser_select_option',
  'browser_press_key', 'browser_hover', 'browser_handle_dialog',
]);
export const UPLOAD_TOOL = 'browser_file_upload';
export const ANCHOR_URL = 'about:blank#agent-chrome';
const INFLIGHT_WAIT_MS = 60000;
const REF_WAIT_MS = 15000;
const field = (description) => ({
  type: 'object', description,
  properties: { role: { type: 'string', description: 'ARIA role from the snapshot, default textbox' },
    name: { type: 'string', description: 'Accessible name exactly as in the snapshot, or its /placeholder text when it shows no name' } },
  required: ['name'],
});
// Code fields also take a snapshot ref, for code boxes with no accessible name.
const codeField = (description) => ({
  type: 'object', description: `${description}. Pass exactly one of name or ref`,
  properties: { role: { type: 'string', description: 'ARIA role from the snapshot, default textbox' },
    name: { type: 'string', description: 'Accessible name exactly as in the snapshot' },
    ref: { type: 'string', description: 'The field\'s ref from your latest snapshot (for example e12, or f1e12 inside an iframe); use it when the box has no name' } },
});
const tabUrl = { type: 'string', description: 'The sign-in tab URL exactly as the latest snapshot shows it; optional when you have one http(s) tab' };
export const SIGN_IN_TOOLS = Object.freeze([
  { name: 'vault_sign_in', description: 'Fill this site\'s login from the 1Password Agents vault into the page. You never see the password or other filled values. Returns non-secret info (title, username, host, hasOneTimeCode) or an error code from chrome.md "Signing in". Extra login fields (a company RUT, a customer number) come from the vault login\'s labelled fields through extra_fields; when a label is wrong, missing_field lists the login\'s labels in fieldLabels. Fields may be inside iframes: every frame of your tab is searched, all fields of one call must be in the same frame, and the login must match the address of that frame (reported as frame). Fill each field when it is showing; for two-step forms call again with the next field. Type any field the vault doesn\'t fill before calling it: reformatting can re-render the form and clear the password, which is filled last. Then click the site\'s own sign-in button yourself.',
    inputSchema: { type: 'object', properties: { tab_url: tabUrl,
      account: { type: 'string', description: 'Saved login title, username or sign-in-with account. Without it, a site\'s single "(agent)" login is chosen over the user\'s own; when the task needs the user\'s own login, pass it here on every call of that sign-in. Also use it after multiple_matches' },
      username_field: field('Username/email field'), password_field: (({ required, ...schema }) => schema)(field('Password field (must be a password input). When the snapshot shows it with no name, pass {} for the frame\'s one visible password input')),
      extra_fields: { type: 'array', maxItems: 8, description: 'Other form fields filled from the vault login\'s labelled fields, in the same frame. If you don\'t know the saved label, use the form\'s own label: missing_field then lists fieldLabels, the labels this login can release (never values), and what was already filled; call again with only the remaining extra_fields, password_field and the matching label (for example "Rut Empresa" or "Company RUT" for a "RUT empresa" field).',
        items: { type: 'object', properties: {
          vault_label: { type: 'string', description: 'The field\'s label in the vault login, often the page\'s own label (for example "RUT empresa"); case insensitive' },
          field: field('The page field to fill') }, required: ['vault_label', 'field'] } } } } },
  { name: 'human_check', description: 'Complete a checkbox CAPTCHA on any page (Cloudflare Turnstile, hCaptcha, reCAPTCHA "I\'m not a robot"), which snapshots may not show. Call it when vault_sign_in reports human_check.present with solved false, when a page shows one, or when a page or form seems blocked for no visible reason, before clicking the submit or search button. It clicks once and reports whether the check passed, and `challenge` when an image, audio or puzzle test appeared instead, which only a person may solve.',
    inputSchema: { type: 'object', properties: { tab_url: tabUrl } } },
  { name: 'keep_tab', description: 'Leave this tab open for the user after the run, for an image, audio or puzzle CAPTCHA only a person may solve (human_check keeps its own challenge tab). Then stop and report the handoff.',
    inputSchema: { type: 'object', properties: { tab_url: tabUrl } } },
  { name: 'vault_card_fill', description: 'Fill a payment card from the 1Password Agents vault into the page\'s card form, only when the brief says adding the card or paying is approved. Pass the card title from the brief and the form\'s fields; you never see the number or CVC. Returns the card\'s non-secret info (title, last4, expiry) and a result per field, or an error code. Check the form before submitting.',
    inputSchema: { type: 'object', properties: { tab_url: tabUrl, title: { type: 'string', description: 'The card\'s title in the vault, from the brief' },
      number_field: field('Card number field'), expiry_field: field('Expiry field, or the month select (call again with the year select and format YY or YYYY)'),
      expiry_format: { type: 'string', enum: ['MM/YY', 'MM / YY', 'MMYY', 'MM/YYYY', 'MM / YYYY', 'MMYYYY', 'MM-YY', 'MM', 'YY', 'YYYY'], description: 'How the expiry field wants it; default MM/YY' },
      cvc_field: field('Security code (CVC/CVV) field'), name_field: field('Name on card field'), postal_field: field('Postal or ZIP code field') },
      required: ['title'] } },
  { name: 'vault_one_time_code', description: 'Fetch a fresh one-time code for the saved login and fill it. Call only when the code field is showing.',
    inputSchema: { type: 'object', properties: { tab_url: tabUrl, account: { type: 'string' }, code_field: codeField('One-time code field; the first box when there is one box per digit') }, required: ['code_field'] } },
  { name: 'email_code_mark', description: 'Record the time right before you click the button that makes the site email a code or link. Call email_code after clicking.',
    inputSchema: { type: 'object', properties: { tab_url: tabUrl } } },
  { name: 'email_code', description: 'Wait (up to 3 minutes) for the fresh verification email, then fill its code into code_field, or open its verification link in this tab. You never see the code or link.',
    inputSchema: { type: 'object', properties: { tab_url: tabUrl, code_field: codeField('Code field (needed for codes); the first box when there is one box per digit'),
      account: { type: 'string', description: 'Gmail account the code goes to; default the personal one' },
      sender: { type: 'string', description: 'Expected sender domain when it differs from the site' },
      kind: { type: 'string', enum: ['code', 'link'] },
      sent_seconds_ago: { type: 'number', description: 'Only when email_code_mark was not called: seconds since the email was triggered (at most 120)' } } } },
  { name: 'sms_code_mark', description: 'Record the time right before you click the button that makes the site text a code to the user\'s phone. Call sms_code after clicking.',
    inputSchema: { type: 'object', properties: { tab_url: tabUrl } } },
  { name: 'sms_code', description: 'Wait (up to 2 minutes) for the fresh SMS code, forwarded from the user\'s phone through Pneu, then fill it into code_field. You never see the code.',
    inputSchema: { type: 'object', properties: { tab_url: tabUrl, code_field: codeField('Code field; the first box when there is one box per digit'),
      sender: { type: 'string', description: 'Part of the SMS sender name or number, when known' },
      sent_seconds_ago: { type: 'number', description: 'Only when sms_code_mark was not called: seconds since the SMS was triggered (at most 120)' } },
      required: ['code_field'] } },
  { name: 'vault_save_secret', description: 'Save an API key or token the page shows to a new 1Password Agents item; you never see it. Take a snapshot while the key is still hidden, click the site\'s Show or Generate control, then call this right away with no snapshot, find or screenshot in between (it waits up to 10 s for the key). Returns { itemId, title, field, length } or an error code. Later snapshots show the key as [redacted]. When the page never shows the whole key, only a Copy button, pass copy_button instead of field: it clicks the button, catches what it copies (never reaching the system clipboard) and saves it.',
    inputSchema: { type: 'object', properties: { tab_url: tabUrl,
      field: codeField('The one element that shows only the key (an input, or a code or text element), from the snapshot taken before Show'),
      copy_button: codeField('Instead of field: the site\'s Copy button for the key (role defaults to button here)'),
      title: { type: 'string', description: 'Title of the new Agents item, from the brief' },
      field_label: { type: 'string', description: 'Label of the saved field; default credential' },
      url: { type: 'string', description: 'HTTPS website to save instead of the page\'s origin, such as the API host' },
      notes: { type: 'string' } }, required: ['title'] } },
]);
const SIGN_IN_HANDLERS = { vault_sign_in: 'vaultSignIn', human_check: 'humanCheck', keep_tab: 'keepTab', vault_card_fill: 'vaultCardFill', vault_one_time_code: 'vaultOneTimeCode',
  email_code_mark: 'emailCodeMark', email_code: 'emailCode', sms_code_mark: 'smsCodeMark', sms_code: 'smsCode',
  vault_save_secret: 'vaultSaveSecret' };

export function allowedTools(mode, uploads = []) {
  const tools = mode === 'interactive' ? [...READ_TOOLS, ...INTERACTIVE_TOOLS] : [...READ_TOOLS];
  if (mode === 'interactive' && uploads.length) tools.push(UPLOAD_TOOL);
  return new Set(tools);
}

// The files the orchestrator allowed (the runner's copies), by real path.
export function uploadAllowlist(paths = []) {
  const files = [];
  for (const path of paths) {
    try {
      const real = realpathSync(path);
      if (statSync(real).isFile() && !files.includes(real)) files.push(real);
    } catch { /* a missing file is simply not allowed */ }
  }
  return files;
}

// browser_file_upload arguments with every path replaced by its allowed real
// path, or a refusal naming the allowed files. No paths cancels the chooser.
export function checkUpload(args, allowed) {
  if (args.paths === undefined) return { args };
  const refusal = `Only these files can be uploaded: ${allowed.map(file => basename(file)).join(', ')}. ` +
    `Pass their paths exactly: ${allowed.join(', ')}`;
  if (!Array.isArray(args.paths)) return { refusal };
  const paths = [];
  for (const path of args.paths) {
    let real;
    try { real = typeof path === 'string' && path ? realpathSync(path) : undefined; } catch { /* refused below */ }
    if (!real || !allowed.includes(real)) return { refusal };
    paths.push(real);
  }
  return { args: { ...args, paths } };
}

// Redact every known secret: raw, URL-encoded and form-encoded, each also
// JSON- and YAML-escaped as it appears inside MCP JSON text. URLs (email
// verification links) also register their token-like path segments and
// parameter values, which can be carried into later URLs.
export function createRedactor() {
  const variants = new Set();
  let hits = 0;
  const json = value => JSON.stringify(value).slice(1, -1);
  const yaml = value => value.replaceAll('\\', '\\\\').replaceAll('"', '\\"');
  const form = value => new URLSearchParams({ v: value }).toString().slice(2);
  const addOne = secret => {
    if (typeof secret !== 'string' || secret.length < 4) return;
    for (const base of new Set([secret, encodeURIComponent(secret), form(secret)]))
      for (const variant of [base, json(base), yaml(base), json(yaml(base)), json(json(base))]) variants.add(variant);
  };
  return {
    get active() { return variants.size > 0; },
    get hits() { return hits; },
    add(secret) {
      addOne(secret);
      let url;
      try { url = new URL(secret); } catch { return; }
      if (!['http:', 'https:'].includes(url.protocol)) return;
      const parts = [...url.pathname.split('/'), ...url.searchParams.values(), url.hash.slice(1),
        ...new URLSearchParams(url.hash.slice(1)).values()];
      for (const part of parts) {
        let decoded = part;
        try { decoded = decodeURIComponent(part); } catch { /* keep as is */ }
        for (const value of new Set([part, decoded])) if (tokenLike(value)) addOne(value);
      }
    },
    apply(text) {
      for (const variant of [...variants].sort((a, b) => b.length - a.length)) {
        const parts = text.split(variant);
        hits += parts.length - 1;
        text = parts.join('[redacted]');
      }
      return text;
    },
  };
}

// A link part worth hiding: long, or letters mixed with digits. Words such as
// "settings" or "dashboard" stay readable.
export const tokenLike = value => value.length >= 16 || (value.length >= 8 &&
  ((/[a-z]/i.test(value) && /\d/.test(value)) || /^\d+$/.test(value) || (/[a-z]/.test(value) && /[A-Z]/.test(value))));

// Addresses without a scheme, as Playwright's navigate tool completes them.
export function normalizeUrl(url) {
  if (typeof url !== 'string') return url;
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(url) || /^(about|data|blob|javascript):/i.test(url)) return url;
  return (/^(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])/.test(url) ? 'http://' : 'https://') + url;
}

export function redactStrings(value, redactor) {
  if (typeof value === 'string') return redactor.apply(value);
  if (Array.isArray(value)) return value.map(item => redactStrings(item, redactor));
  if (value && typeof value === 'object')
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, redactStrings(item, redactor)]));
  return value;
}

// After a secret fill, field values in snapshots may hold what redaction
// cannot match (truncated by maxlength, reformatted "493 817", one box per digit).
const FIELD_VALUE = /^(\s*- (?:textbox|searchbox|spinbutton)(?:\s+"(?:[^"\\]|\\.)*")?(?:\s+\[[^\]\n]*\])*): .+$/gm;
export function hideFieldValues(text) {
  return text.replace(FIELD_VALUE, '$1: [hidden]');
}

function parseArgs(argv) {
  const args = { mode: 'read', upload_file: [] };
  for (let i = 0; i < argv.length; i++) {
    const key = argv[i].replace(/^--/, '').replaceAll('-', '_');
    if (key === 'upload_file') args.upload_file.push(argv[++i]);
    else args[key] = argv[++i];
  }
  if (!['read', 'interactive'].includes(args.mode)) throw new Error('--mode must be read or interactive');
  if (!args.broker || !args.run_dir) throw new Error('--broker and --run-dir are required');
  return args;
}

function targetsOf(args) {
  const targets = [];
  for (const key of ['target', 'startTarget', 'endTarget']) if (args[key] !== undefined) targets.push(args[key]);
  if (Array.isArray(args.fields)) for (const item of args.fields) if (item?.target !== undefined) targets.push(item.target);
  return targets;
}

// `uploads`: files browser_file_upload may send (interactive mode only).
// `screenshotsSafe`: after a fill, whether every tab has left the filled document.
export function createRelay({ mode, write, toChild, signIn, redactor, onSignIn = () => {}, inflightWaitMs = INFLIGHT_WAIT_MS,
  uploads = [], screenshotsSafe = () => false }) {
  const uploadFiles = mode === 'interactive' ? uploadAllowlist(uploads) : [];
  const allowed = allowedTools(mode, uploadFiles);
  const listRequests = new Set();
  const inflight = new Map(); // forwarded tools/call id -> { promise, resolve }
  const local = mode === 'interactive' ? SIGN_IN_TOOLS : [];
  const reply = (id, result) => write({ jsonrpc: '2.0', id, result });
  const toolText = (id, value, isError = false) =>
    reply(id, { content: [{ type: 'text', text: typeof value === 'string' ? value : JSON.stringify(value) }], ...(isError ? { isError: true } : {}) });
  const settle = id => { inflight.get(id)?.resolve(); inflight.delete(id); };
  // Calls the front makes to Playwright itself; their replies never reach the client.
  const internalPrefix = `agent-chrome-internal-${randomUUID()}-`;
  const internal = new Map();
  let internalSeq = 0;
  const childCall = (name, args, timeoutMs) => new Promise((resolve, reject) => {
    const id = `${internalPrefix}${++internalSeq}`;
    const timer = setTimeout(() => { internal.delete(id); reject(new Error('timeout')); }, timeoutMs);
    internal.set(id, message => { clearTimeout(timer); resolve(message); });
    toChild({ jsonrpc: '2.0', id, method: 'tools/call', params: { name, arguments: args } });
  });

  // Snapshot refs live only in Playwright's own connection (its aria-ref
  // selector reads that connection's last snapshot), so the sign-in tools ask
  // Playwright to resolve a ref, exactly as its element tools do, and to park
  // the element on its frame's window under `key` for vault_signin.mjs to take.
  async function resolveRef(ref, key, timeoutMs = REF_WAIT_MS) {
    if (mode !== 'interactive' || typeof ref !== 'string' || !REF.test(ref) || !/^\w{8,64}$/.test(key))
      throw new Error('bad ref');
    const message = await childCall('browser_evaluate', { target: ref, element: 'code field',
      function: `(element) => { Object.defineProperty(window, ${JSON.stringify(key)}, { value: element, configurable: true }); return true; }` }, timeoutMs);
    if (message.error || message.result?.isError) throw new Error('ref not found');
  }

  // A response already being produced (a screenshot, a snapshot) must not
  // capture a value a sign-in tool is about to fill.
  async function quiet() {
    if (!inflight.size) return true;
    let timer;
    const timeout = new Promise(resolve => { timer = setTimeout(() => resolve(false), inflightWaitMs); });
    const done = Promise.all([...inflight.values()].map(entry => entry.promise)).then(() => true);
    try { return await Promise.race([done, timeout]); } finally { clearTimeout(timer); }
  }

  function check(name, args) {
    if (!allowed.has(name)) return `Tool ${name} is not available in ${mode} mode.`;
    if ('filename' in args) return 'Saving tool output to files is disabled; call again without filename.';
    if ((name === 'browser_navigate' || name === 'browser_tabs') && args.url !== undefined && !allowedUrl(normalizeUrl(args.url)))
      return 'Only http(s) pages and about:blank are allowed.';
    if (name === UPLOAD_TOOL) {
      const upload = checkUpload(args, uploadFiles);
      if (upload.refusal) return upload.refusal;
      if (upload.args.paths) args.paths = upload.args.paths;
    }
    if (redactor.active) {
      if (name === 'browser_take_screenshot' && !screenshotsSafe())
        return 'Screenshots are disabled until your tabs load a new page after the sign-in fill (same-page changes don\'t count); use browser_snapshot.';
      if (name === 'browser_find') return 'browser_find is disabled after a sign-in fill in this run; use browser_snapshot.';
      if (targetsOf(args).some(target => typeof target !== 'string' || !REF.test(target)))
        return 'After a sign-in fill, target elements by their snapshot ref (for example e12) only.';
    }
    return null;
  }

  async function fromClient(message) {
    if (message.method === 'tools/list' && message.id !== undefined) listRequests.add(message.id);
    if (message.method === 'notifications/cancelled') settle(message.params?.requestId);
    if (message.method === 'tools/call' && message.id !== undefined) {
      const name = message.params?.name;
      const args = message.params?.arguments && typeof message.params.arguments === 'object' ? message.params.arguments : {};
      if (Object.hasOwn(SIGN_IN_HANDLERS, name) && local.length) {
        let result;
        if (!(await quiet())) result = { error: 'browser_busy', message: 'An earlier browser call is still running; try again.' };
        else {
          try { result = await signIn[SIGN_IN_HANDLERS[name]](args); }
          catch { result = { error: 'upstream_error', message: 'The sign-in tool failed; details omitted.' }; }
        }
        onSignIn(name, result?.error ?? 'ok');
        toolText(message.id, result, Boolean(result?.error));
        return;
      }
      const refusal = check(name, args);
      if (refusal) { toolText(message.id, refusal, true); return; }
      let resolve;
      const promise = new Promise(done => { resolve = done; });
      inflight.set(message.id, { promise, resolve });
    }
    toChild(message);
  }

  function fromChild(line) {
    let message;
    try { message = JSON.parse(line); } catch { return; }
    if (typeof message.id === 'string' && message.id.startsWith(internalPrefix) && message.method === undefined) {
      internal.get(message.id)?.(message);
      internal.delete(message.id);
      return;
    }
    if (message.id !== undefined && listRequests.delete(message.id) && Array.isArray(message.result?.tools)) {
      message.result.tools = [...message.result.tools.filter(tool => allowed.has(tool.name)), ...local];
    }
    if (redactor.active && Array.isArray(message.result?.content)) {
      for (const item of message.result.content) if (typeof item?.text === 'string') item.text = hideFieldValues(item.text);
    }
    // Redact every string value (not ids, numbers or keys, so a short secret
    // such as "1042" can't corrupt the JSON-RPC envelope), then serialise.
    write(redactor.active ? redactStrings(message, redactor) : message);
    if (message.id !== undefined && message.method === undefined) settle(message.id);
  }
  return { fromClient, fromChild, inflight, resolveRef };
}

// Minimal request/response client on the broker socket.
export function brokerClient(socketPath) {
  const broker = connectBroker(socketPath);
  const waiting = new Map();
  let nextId = 1;
  broker.on('message', message => {
    const entry = waiting.get(message.id);
    if (!entry) return;
    waiting.delete(message.id);
    if (message.error) entry.reject(new Error(message.error.message)); else entry.resolve(message.result ?? {});
  });
  broker.on('close', () => { for (const entry of waiting.values()) entry.reject(new Error('broker closed')); waiting.clear(); });
  return {
    call: (method, params = {}) => new Promise((resolve, reject) => {
      const id = nextId++;
      waiting.set(id, { resolve, reject });
      broker.send({ id, method, params });
    }),
    close: () => broker.close(),
  };
}

// Chrome quits when its last window closes, which a run closing its own last
// tab could cause. An unowned anchor tab (hidden from every run) keeps it up,
// alone in a minimized window so it never sits on the user's screen.
async function tuckAnchor(client, pages) {
  let anchor = pages.find(target => target.type === 'page' && target.url === ANCHOR_URL);
  const created = !anchor;
  if (created) anchor = await client.call('Target.createTarget', { url: ANCHOR_URL, newWindow: true, background: true });
  try {
    const { windowId, bounds } = await client.call('Browser.getWindowForTarget', { targetId: anchor.targetId });
    if (bounds?.windowState !== 'minimized') await client.call('Browser.setWindowBounds', { windowId, bounds: { windowState: 'minimized' } });
  } catch { /* cosmetic; the anchor still keeps Chrome up */ }
  return created;
}

export async function ensureAnchor(socketPath, { client = brokerClient(socketPath), timeoutMs = 5000 } = {}) {
  let timer;
  try {
    return await Promise.race([(async () => {
      const { targetInfos = [] } = await client.call('Target.getTargets');
      return await tuckAnchor(client, targetInfos);
    })(), new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('timeout')), timeoutMs); })]);
  } catch { return false; } finally { clearTimeout(timer); client.close(); }
}

// Close this run's remaining tabs, keeping Chrome alive: make sure the
// unowned anchor tab exists first, since closing the last window quits Chrome.
export async function closeOwned(socketPath, owned, { client = brokerClient(socketPath), timeoutMs = 5000 } = {}) {
  if (!owned.length) { client.close(); return { closed: 0 }; }
  let closed = 0, timer;
  try {
    await Promise.race([(async () => {
      const { targetInfos = [] } = await client.call('Target.getTargets');
      const pages = targetInfos.filter(target => target.type === 'page');
      const mine = pages.filter(target => owned.includes(target.targetId));
      if (mine.length) await tuckAnchor(client, pages);
      for (const target of mine) {
        try { await client.call('Target.closeTarget', { targetId: target.targetId }); closed++; } catch { /* runner retries */ }
      }
    })(), new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('timeout')), timeoutMs); })]);
  } catch { /* the runner checks again */ }
  finally { clearTimeout(timer); client.close(); }
  return { closed };
}

// The run's own tabs showing url, through the broker: the proxy refuses the
// browser-level session a Playwright page would need to report its own target ID.
export async function ownedTabsAt(socketPath, url, ownership, { client = brokerClient(socketPath), timeoutMs = 5000 } = {}) {
  let timer;
  try {
    const { targetInfos = [] } = await Promise.race([client.call('Target.getTargets'),
      new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('timeout')), timeoutMs); })]);
    return targetInfos.filter(target => target.type === 'page' && target.url === url && ownership.has(target.targetId))
      .map(target => target.targetId);
  } finally { clearTimeout(timer); client.close(); }
}

// Playwright MCP's command. The proxy endpoint carries the run's token, so it
// goes in the environment (owner-only /proc/<pid>/environ), never in argv,
// which every local user can read.
export function playwrightCommand({ deps, outputDir, endpoint, env = process.env }) {
  return {
    args: [
      `${deps}/node_modules/@playwright/mcp/cli.js`,
      '--ignore-roots', '--no-webmcp', '--image-responses', 'allow',
      // Automatic snapshots go to files, which redaction cannot reach; the model calls browser_snapshot.
      '--snapshot-mode', 'none',
      '--output-dir', outputDir, '--codegen', 'none', '--console-level', 'error',
      '--redact-url-params', 'token,code,access_token,id_token,refresh_token,otp,ticket,signature,sig,auth,key',
      '--init-script', fileURLToPath(new URL('../no-passkeys/no-passkeys.js', import.meta.url)),
    ],
    env: { ...env, PLAYWRIGHT_MCP_CDP_ENDPOINT: endpoint },
  };
}

// A private scratch folder for Playwright's own output (page console logs).
// Screenshots land in the private output folder, which is deleted on exit;
// copy them to <run dir>/screenshots first so the report's files survive.
export function keepScreenshots(outputDir, runDir) {
  let files = [];
  try { files = readdirSync(outputDir, { recursive: true, withFileTypes: true }); } catch { return; }
  for (const entry of files) {
    if (!entry.isFile() || !/\.(png|jpe?g|webp)$/i.test(entry.name)) continue;
    try {
      mkdirSync(`${runDir}/screenshots`, { recursive: true, mode: 0o700 });
      copyFileSync(`${entry.parentPath ?? entry.path}/${entry.name}`, `${runDir}/screenshots/${entry.name}`);
    } catch { /* best effort; the run still ends */ }
  }
}

function privateOutputDir() {
  const runtime = process.platform === 'linux'
    ? `${process.env.XDG_RUNTIME_DIR || `/run/user/${process.getuid()}`}/agent-chrome` : tmpdir();
  mkdirSync(runtime, { recursive: true, mode: 0o700 });
  return mkdtempSync(`${runtime}/pw-`);
}

async function main() {
  // Debug logging could copy page traffic (and filled values) to stderr or files.
  for (const name of ['DEBUG', 'DEBUG_FILE', 'PWDEBUG', 'DEBUG_COLORS']) delete process.env[name];
  const args = parseArgs(process.argv.slice(2));
  const deps = args.deps ?? defaultDeps();
  const ownedFile = `${args.run_dir}/owned-targets.json`;
  // Tabs handed to the user (an image CAPTCHA) stay open: neither this front nor the runner closes them.
  const kept = new Set();
  const saveOwned = (_, all) => {
    try {
      writeFileSync(`${ownedFile}.tmp`, JSON.stringify(all.filter(id => !kept.has(id))), { mode: 0o600 });
      renameSync(`${ownedFile}.tmp`, ownedFile);
    } catch { /* the runner falls back to its own listing */ }
  };
  await ensureAnchor(args.broker);
  const documents = createDocuments();
  const proxy = await startProxy({ broker: args.broker, deps, onOwned: saveOwned, documents });
  const redactor = createRedactor();
  let relay;
  const unknownTabs = new Set();
  // A filled document stays off-limits for screenshots: mark the tabs' documents
  // when a secret is registered, and once the tool has finished, any tab whose
  // document was still unknown then (not a page the site has since moved on to).
  const register = value => { redactor.add(value); for (const id of documents.taint()) unknownTabs.add(id); };
  const keep = async url => {
    const ids = await ownedTabsAt(args.broker, url, proxy.ownership);
    for (const id of ids) kept.add(id);
    saveOwned(null, [...proxy.ownership.owned]);
    return ids.length;
  };
  const signIn = createSignIn({ endpoint: proxy.endpoint, deps, register, keep,
    resolveRef: (ref, key) => relay.resolveRef(ref, key) });
  // Playwright MCP appends page console messages to a log in its output folder,
  // unredacted: keep it in a private runtime folder and delete it on exit.
  const outputDir = privateOutputDir();
  const launch = playwrightCommand({ deps, outputDir, endpoint: proxy.endpoint });
  const child = spawn(process.execPath, launch.args, { cwd: args.run_dir, env: launch.env, stdio: ['pipe', 'pipe', 'ignore'] });
  const write = (message, serialized = false) => process.stdout.write((serialized ? message : JSON.stringify(message)) + '\n');
  // Non-secret diagnostics: sign-in tool outcomes and how many values were redacted.
  const stats = { sign_in_calls: [], redacted_occurrences: 0 };
  const saveStats = () => {
    stats.redacted_occurrences = redactor.hits;
    try { writeFileSync(`${args.run_dir}/front-stats.json`, JSON.stringify(stats), { mode: 0o600 }); } catch { /* diagnostics only */ }
  };
  relay = createRelay({ mode: args.mode, write, signIn, redactor, uploads: args.upload_file,
    screenshotsSafe: () => documents.clean(),
    onSignIn: (tool, outcome) => {
      if (unknownTabs.size) { documents.taint([...unknownTabs]); unknownTabs.clear(); }
      stats.sign_in_calls.push({ tool, outcome }); saveStats();
    },
    toChild: message => child.stdin.write(JSON.stringify(message) + '\n') });
  createInterface({ input: child.stdout, crlfDelay: Infinity }).on('line', relay.fromChild);
  let pending = Promise.resolve();
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  input.on('line', line => {
    let message;
    try { message = JSON.parse(line); } catch { return; }
    // Sign-in calls run in order with everything else, so a later snapshot
    // always sees the redactions registered by an earlier fill.
    pending = pending.then(() => relay.fromClient(message)).catch(() => {});
  });
  let closing = false;
  const shutdown = async () => {
    if (closing) return;
    closing = true;
    saveStats();
    child.stdin.end();
    child.kill('SIGTERM');
    // Synchronous and first: the runner kills the group 5 s after SIGTERM.
    keepScreenshots(outputDir, args.run_dir);
    await signIn.close();
    await closeOwned(args.broker, [...proxy.ownership.owned].filter(id => !kept.has(id)));
    await proxy.close();
    rmSync(outputDir, { recursive: true, force: true });
    process.exit(0);
  };
  input.on('close', shutdown);
  child.on('exit', shutdown);
  for (const signal of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(signal, shutdown);
}

if (process.argv[1] && fileURLToPath(import.meta.url) === realpathSync(process.argv[1])) {
  main().catch(error => {
    process.stderr.write(`agent_chrome_mcp: ${error?.message ?? error}\n`);
    process.exit(1);
  });
}
