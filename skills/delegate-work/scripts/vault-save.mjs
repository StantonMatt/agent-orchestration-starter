/* Vault first: createVaultPassword({ tab, username, title?, recipe?, itemId? }).
 * A URL can replace tab for creation outside the browser; filling needs a tab.
 * Keep the handle; fillPassword(target) reads straight from op into the field.
 * itemId stages a replacement after checking the saved site and username.
 * confirm() after site acceptance; discard() after rejection or abandonment.
 * saveSecretFromPage(tab, locator, { title }) saves a key or token the page
 * shows to a new Agents item (see below); opCaller is shared with vault-card.
 */
import { constants } from 'node:fs';
import { open } from 'node:fs/promises';
import { homedir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';
import { inspect, isDeepStrictEqual } from 'node:util';
import { forgetVaultLogin } from './vault-login.mjs';
import { targetWriter, TypingRefused } from './type-fill.mjs';

const OP_SHIM = fileURLToPath(new URL('../../../bin/op', import.meta.url));
const FALLBACK = 'Use the 1Password extension generator and save to Agents from its Save prompt before submitting; if saving is unavailable, stop and report.';
const MESSAGES = Object.freeze({
  change_disabled: `Password changes require local opt-in to exposing the password in process arguments. ${FALLBACK}`,
  no_token: `Cannot read the Agents service-account token (regular file, mode 600). ${FALLBACK}`,
  op_missing: `The op CLI is missing from PATH. ${FALLBACK}`,
  op_failed: 'The op command failed or returned an invalid result. Details omitted. Check Agents for the item before retrying a create; use the extension fallback if this route is unavailable.',
  child_process_unavailable: `This runtime cannot start op. ${FALLBACK}`,
  bad_input: 'Use an HTTPS site URL, username, optional title, a valid password recipe and an optional 26-character item ID.',
  busy: 'Another operation on this handle is running. Await it before continuing.',
  update_failed: 'Could not confirm updating the original password. Both logins are retained; the staged login holds the accepted password. Check Agents, then retry confirm. Do not discard.',
  verification_failed: 'The original password or other fields did not verify after the update. The staged login is retained. Check Agents and item history before recovery; do not discard the accepted password.',
  cleanup_failed: 'The original password was updated and verified, but deleting the staged login was not confirmed. Check Agents and Recently Deleted, then retry confirm if the staged login remains.',
  discard_failed: 'Could not confirm deleting the staged login. Check Agents and Recently Deleted before retrying cleanup; the original login was not changed.',
  confirmation_pending: 'Confirmation has started. Retry confirm or check Agents; do not discard or regenerate an accepted password.',
  already_confirmed: 'The site change was confirmed. Do not discard or regenerate this accepted password; start a new change if needed.',
  item_mismatch: 'The saved item is not a Login for this site and username. Check the item ID before changing its password.',
  host_mismatch: 'Refusing to fill: bind the handle to a tab on the original HTTPS origin and take a fresh snapshot.',
  bad_target: 'Use a fillable locator or { ax: nonnegativeIndex, method?: "typeText" | "setValue" }.',
  browser_refused: 'The browser refused to fill this field. Do not retry or work around the refusal; report it.',
  control_characters: 'The password contains a line break, tab or other control character, which typing would send as a key press. Nothing was typed. With an AX target, retry once with { ax: index, method: "setValue" }; otherwise stop and report it.',
  fill_failed: 'The browser could not fill the field, or it stayed empty. Details omitted. Snapshot again and retry once with a current target.',
  fill_uncertain: 'The page changed during the fill. The password may have reached another page; stop and report it.',
  unavailable: 'This handle was discarded, or filling was invalidated after an error. Stop and report the original result.',
  upstream_error: 'The vault-save helper failed. Details omitted. Check the saved item before proceeding.',
});
export const VAULT_SAVE_ERROR_CODES = Object.freeze(Object.keys(MESSAGES));
export class VaultSaveError extends Error {
  constructor(code) {
    super(MESSAGES[code] ?? MESSAGES.upstream_error);
    this.name = 'VaultSaveError';
    this.code = Object.hasOwn(MESSAGES, code) ? code : 'upstream_error';
  }
}

const ITEM_ID = /^[a-z0-9]{26}$/;
const DEFAULT_RECIPE = 'letters,digits,symbols,24';
const validText = value => typeof value === 'string' && value.length > 0 && value.length <= 512 && !/[\x00-\x1f\x7f]/.test(value);
function recipe(value) {
  if (typeof value !== 'string') return false;
  const parts = value.split(',');
  const length = parts.pop();
  return /^(?:[1-9]|[1-5][0-9]|6[0-4])$/.test(length) && parts.length > 0 &&
    new Set(parts).size === parts.length && parts.every(part => ['letters', 'digits', 'symbols'].includes(part));
}
function site(value) {
  const url = new URL(value);
  if (url.protocol !== 'https:' || !url.hostname || url.username || url.password) throw null;
  return url;
}

async function serviceToken(path, error) {
  let file, bytes;
  try {
    file = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    const stat = await file.stat();
    if (!stat.isFile() || (stat.mode & 0o777) !== 0o600 || stat.size > 16384) throw null;
    bytes = Buffer.alloc(16385);
    const { bytesRead } = await file.read(bytes, 0, bytes.length, 0);
    if (bytesRead > 16384) throw null;
    const token = new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, bytesRead)).trim();
    if (!token || !/^[\x21-\x7e]+$/.test(token)) throw null;
    return token;
  } catch { throw error('no_token'); }
  finally { bytes?.fill(0); await file?.close().catch(() => {}); }
}

/*
 * Shared op runner for the vault helpers (vault-save, vault-card). error(code)
 * builds the caller's own typed error for no_token, child_process_unavailable,
 * op_missing and op_failed. Returns call(argv, input?) resolving to stdout;
 * input goes to op's stdin (op item create - reads an item JSON template
 * there), so secrets never reach argv. Dependencies are for focused tests:
 * runOp(file, argv, execFileOptions, input) returns stdout only; neither
 * subprocess output nor upstream errors are ever returned.
 */
export async function opCaller(error, dependencies = {}) {
  const token = await serviceToken(dependencies.tokenFile ?? `${homedir()}/.config/op/agents-service-account.token`, error);
  let runOp = dependencies.runOp;
  if (!runOp) {
    let execFile;
    try { ({ execFile } = await (dependencies.loadChildProcess ?? (() => import('node:child_process')))()); }
    catch { throw error('child_process_unavailable'); }
    // Node's child stdin is a socket, and op reads a stdin template only from a
    // real pipe ("provide the item category" otherwise), so cat supplies one.
    runOp = (file, argv, config, input) => new Promise((resolve, reject) => {
      const [command, args] = input === undefined ? [file, argv] : ['sh', ['-c', 'cat | "$0" "$@"', file, ...argv]];
      const child = execFile(command, args, config, (caught, stdout) => caught ? reject(caught) : resolve(stdout));
      child.stdin.on('error', caught => { child.kill(); reject(caught); });
      child.stdin.end(input);
    });
  }
  // Codex's node_repl may pass children no HOME or PATH (as agent-chrome.mjs
  // openerEnv notes); op needs HOME, and the shim and sh need PATH.
  const env = { ...(globalThis.nodeRepl?.env ?? globalThis.process?.env ?? {}) };
  env.HOME ||= homedir();
  env.PATH ||= `${homedir()}/.local/bin:${homedir()}/.local/agent-bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin`;
  return async (argv, input) => {
    try {
      return await runOp(OP_SHIM, argv, { shell: false, timeout: 30000, maxBuffer: 1024 * 1024, encoding: 'utf8',
        env: { ...env, OP_SERVICE_ACCOUNT_TOKEN: token, OP_BIOMETRIC_UNLOCK_ENABLED: 'false', OP_CACHE: 'false', OP_DEBUG: 'false' } }, input);
    } catch (caught) {
      let missing = false;
      try { missing = caught?.code === 'ENOENT'; } catch { /* hostile getter */ }
      throw error(missing ? 'op_missing' : 'op_failed');
    }
  };
}

// Dependencies are for focused tests (see opCaller).
export async function createVaultPassword(options = {}, dependencies = {}) {
  const owned = new WeakSet();
  const error = code => { const value = new VaultSaveError(code); owned.add(value); return value; };
  const guard = async action => {
    try { return await action(); }
    catch (caught) { throw error(owned.has(caught) ? caught.code : 'upstream_error'); }
  };
  return guard(async () => {
    const { tab, username, itemId } = options;
    let url;
    try { url = site(options.url ?? await tab?.url()); }
    catch { throw error('bad_input'); }
    const title = options.title ?? `${url.hostname} (${username})`;
    let currentRecipe = options.recipe ?? DEFAULT_RECIPE;
    if (!validText(username) || !validText(title) || !recipe(currentRecipe) ||
        (itemId !== undefined && (typeof itemId !== 'string' || !ITEM_ID.test(itemId)))) throw error('bad_input');
    if (itemId && (globalThis.nodeRepl?.env ?? globalThis.process?.env)?.ALLOW_PASSWORD_ARGV !== '1') {
      throw error('change_disabled');
    }
    const authorizedPage = async () => {
      try {
        if (typeof tab?.url !== 'function' || site(await tab.url()).origin !== url.origin) throw null;
      } catch { throw error('host_mismatch'); }
    };
    if (tab !== undefined) await authorizedPage();
    const call = await opCaller(error, dependencies);
    const json = async argv => {
      const output = await call([...argv, '--format', 'json']);
      try {
        const item = JSON.parse(output);
        if (!item || !ITEM_ID.test(item.id) || typeof item.id !== 'string' || !validText(item.title)) throw null;
        return item;
      } catch { throw error('op_failed'); }
    };
    const matchingOriginal = item => {
      try { return item.id === itemId && item.category === 'LOGIN' &&
        item.fields.some(field => field.id === 'username' && field.value === username) &&
        item.urls.some(entry => site(entry.href).origin === url.origin); } catch { return false; }
    };
    const digest = value => createHash('sha256').update(value).digest('hex');
    const passwordField = item => {
      const fields = item.fields?.filter(field => field.id === 'password');
      if (fields?.length !== 1 || fields[0].type !== 'CONCEALED' || typeof fields[0].value !== 'string') throw error('update_failed');
      return fields[0];
    };
    // Compare values privately, reporting no field values. Password-derived CLI
    // details and rotating OTP codes may change; stable field metadata may not.
    const preservedData = item => ({ id: item.id, title: item.title, category: item.category,
      tags: item.tags ?? [], urls: item.urls ?? [], sections: item.sections ?? [],
      fields: item.fields.map(({ totp, ...field }) => field.id === 'password'
        ? { id: field.id, label: field.label, type: field.type, purpose: field.purpose, section: field.section }
        : field).sort((a, b) => a.id.localeCompare(b.id)) });
    let savedTitle = title;
    if (itemId) {
      const existing = await json(['item', 'get', itemId, '--vault', 'Agents']);
      if (!matchingOriginal(existing)) throw error('item_mismatch');
      savedTitle = `${existing.title.slice(0, 497)} (new password)`;
    }
    const created = await json(['item', 'create', '--vault', 'Agents', '--category', 'login', '--title', savedTitle,
      '--url', url.origin, `username=${username}`, `--generate-password=${currentRecipe}`]);
    let id = created.id;
    if (id === itemId) throw error('op_failed');
    let info = Object.freeze({ itemId: id, title: savedTitle, ...(itemId ? { replaces: itemId } : {}) });
    let state = 'pending', busy = false;
    // Lifecycle operations cannot race a fill, regenerate or each other.
    const operate = action => guard(async () => {
      if (busy) throw error('busy');
      busy = true;
      try { return await action(); } finally { busy = false; }
    });
    const pending = () => {
      if (state === 'confirmed') throw error('already_confirmed');
      if (state === 'confirming') throw error('confirmation_pending');
      if (state !== 'pending') throw error('unavailable');
    };
    // Types with key events by default, checking the page before each step; see type-fill.mjs.
    const writer = target => targetWriter(tab, target, { check: authorizedPage }) ?? (() => { throw error('bad_target'); })();
    let invalidated = false;
    const fillPassword = target => operate(async () => {
      if (state.startsWith('discard') || invalidated) throw error('unavailable');
      const write = writer(target);
      await authorizedPage();
      let password = await call(['read', `op://Agents/${id}/password`, '--no-newline']);
      try {
        if (typeof password !== 'string' || !password) throw error('op_failed');
        await authorizedPage();
        let failure;
        try { await write(password); }
        catch (caught) {
          let refused = false;
          try { refused = caught instanceof TypingRefused; } catch { /* hostile prototype */ }
          let text = '';
          try { text = `${caught?.name ?? ''} ${caught?.code ?? ''} ${caught?.message ?? ''}`; } catch { /* hostile getter */ }
          failure = owned.has(caught) ? caught : refused ? error('control_characters')
            : error(/permission|not allowed|denied|blocked|refus|forbidden|policy|unauthori[sz]ed/i.test(text) ? 'browser_refused' : 'fill_failed');
        }
        // A page that moved mid-typing (host_mismatch from the check) is uncertain too.
        try { await authorizedPage(); } catch { throw error('fill_uncertain'); }
        if (failure) throw failure;
        // Read only length/type back from the page, never the filled value.
        let read;
        try { if (typeof target.evaluate === 'function') read = await target.evaluate(element =>
          typeof element.value === 'string' ? [element.value.length, element.type === 'password'] : null); }
        catch { return { filled: true, verified: false }; }
        if (!Array.isArray(read) || !Number.isSafeInteger(read[0])) return { filled: true, verified: false };
        if (read[0] === 0) throw error('fill_failed');
        if (read[1] === true) return { filled: true, verified: false };
        return { filled: true, verified: read[0] === password.length, ...(read[0] !== password.length ? { fieldChangedValue: true } : {}) };
      } catch (caught) {
        if (!owned.has(caught) || !['fill_failed', 'control_characters'].includes(caught.code)) invalidated = true;
        throw caught;
      } finally { password = undefined; }
    });
    const regenerate = (settings = {}) => operate(async () => {
      pending();
      const next = settings.recipe ?? currentRecipe;
      if (!recipe(next)) throw error('bad_input');
      const updated = await json(['item', 'edit', id, '--vault', 'Agents', `--generate-password=${next}`]);
      if (updated.id !== id) throw error('op_failed');
      currentRecipe = next;
      return info;
    });
    const confirm = () => operate(async () => {
      if (state === 'confirmed') return info;
      if (state !== 'pending' && state !== 'confirming') throw error('unavailable');
      // Once the site accepted a password, never let discard remove its login.
      state = 'confirming';
      if (itemId) {
        let original;
        try {
          // Re-read now, retaining changes made while the site's form was open.
          try { original = await json(['item', 'get', itemId, '--vault', 'Agents', '--reveal']); }
          catch { throw error('update_failed'); }
          if (!matchingOriginal(original)) throw error('item_mismatch');
          const before = preservedData(original);
          let password, expected;
          // Invalidate even if op later loses the reply after a successful edit.
          forgetVaultLogin(itemId);
          try {
            password = await call(['read', `op://Agents/${id}/password`, '--no-newline']);
            if (typeof password !== 'string' || !password) throw null;
            expected = digest(password);
            if (digest(passwordField(original).value) !== expected) {
              // Opt-in field assignment avoids templates that destroy passkeys.
              await call(['item', 'edit', itemId, '--vault', 'Agents', `password=${password}`]);
            }
          } catch { throw error('update_failed'); }
          finally { password = undefined; }
          let verified;
          try { verified = await json(['item', 'get', itemId, '--vault', 'Agents', '--reveal']); }
          catch { throw error('verification_failed'); }
          try {
            if (digest(passwordField(verified).value) !== expected || !isDeepStrictEqual(preservedData(verified), before)) throw null;
          } catch { throw error('verification_failed'); }
          try { await call(['item', 'delete', id, '--vault', 'Agents']); }
          catch { throw error('cleanup_failed'); }
          id = itemId;
          info = Object.freeze({ itemId, title: verified.title });
        } finally { original = undefined; }
      }
      state = 'confirmed';
      return info;
    });
    const discard = () => operate(async () => {
      if (state === 'discarded') return info;
      if (state !== 'discard_uncertain') pending();
      state = 'discard_uncertain';
      invalidated = true;
      try { await call(['item', 'delete', id, '--vault', 'Agents']); }
      catch { throw error('discard_failed'); }
      state = 'discarded';
      return info;
    });
    const handle = Object.create(null);
    Object.defineProperties(handle, {
      info: { get: () => info }, fillPassword: { value: fillPassword }, regenerate: { value: regenerate },
      confirm: { value: confirm }, discard: { value: discard },
      toJSON: { value: () => info },
      [inspect.custom]: { value: () => `[VaultPassword ${id}]` },
      [Symbol.toPrimitive]: { value: () => `[VaultPassword ${id}]` },
    });
    return Object.freeze(handle);
  });
}

/*
 * saveSecretFromPage(tab, locator, { title, field = "credential", url?, notes? })
 * reads the value one element shows (an input's value, else its text) and
 * saves it to a new Agents item, then reads the item back and compares the
 * value privately. Returns only { itemId, title, field, length }.
 * The value goes to op on stdin as an item JSON template ("op item create -",
 * documented in op item create --help: "You can also create an item from
 * standard input using an item JSON template"), never in argv.
 * Category API Credential. If the create fails, it keeps one landed item with
 * that title, otherwise returns op_failed; it never creates a second item.
 * dependencies.onRead(value), when given, gets the value as soon as it is read
 * (agent-chrome registers it for redaction); a throw there saves nothing.
 */
const SECRET_MESSAGES = Object.freeze({
  bad_input: 'Use a title (no control characters), an optional field label (letters, digits, spaces, _ or -, not a built-in field name), an optional HTTPS url and optional notes.',
  not_https: 'The page is not HTTPS. Nothing was read or saved.',
  bad_target: 'Use a tab.playwright locator (count and evaluate) for the one element that shows only the value. Nothing was saved.',
  no_element: 'The locator matched no element. Keep the dialog open, snapshot again and point the locator at the element that shows the value.',
  multiple_elements: 'The locator matched more than one element. Nothing was read; narrow it to the one element that shows the value.',
  hidden_value: 'The element hides its value (a password-type field, or the browser redacted it). Click the site\'s show or reveal control, or point at the element that shows the value, then retry. Keep the dialog open.',
  empty_value: 'The element shows no value. Nothing was saved; wait for the value to appear or point at the right element. Keep the dialog open.',
  page_changed: 'The page changed while the value was read. Nothing was saved; keep the dialog open, snapshot again and retry.',
  title_exists: 'An Agents item with this title already exists. Nothing was saved; retry with a distinct title while the dialog is still open.',
  change_disabled: `Password changes require local opt-in to exposing the password in process arguments. ${FALLBACK}`,
  no_token: 'Cannot read the Agents service-account token (regular file, mode 600). Nothing was saved. Keep the dialog open and report.',
  op_missing: 'The op CLI is missing from PATH. Nothing was saved. Keep the dialog open and report.',
  child_process_unavailable: 'This runtime cannot start op. Nothing was saved. Keep the dialog open and report.',
  op_failed: 'The op command failed or returned an invalid result. Details omitted. The item may exist: do not retry blindly; keep the dialog open and report.',
  verification_failed: 'The item was created (see itemId) but did not read back with the same value, title and website. It is kept. Keep the dialog open and report.',
  upstream_error: 'The save helper failed. Details omitted. Keep the dialog open and report.',
});
export const VAULT_SECRET_ERROR_CODES = Object.freeze(Object.keys(SECRET_MESSAGES));
export class VaultSecretError extends Error {
  constructor(code, itemId) {
    super(SECRET_MESSAGES[code] ?? SECRET_MESSAGES.upstream_error);
    this.name = 'VaultSecretError';
    this.code = Object.hasOwn(SECRET_MESSAGES, code) ? code : 'upstream_error';
    if (typeof itemId === 'string' && ITEM_ID.test(itemId)) this.itemId = itemId;
  }
}

// Runs in the page (locator.evaluate), so it must stay self-contained. The
// value comes back to the helper only; it is never returned to the caller.
export function readShownValue(element) {
  const tag = String(element?.tagName ?? '').toUpperCase();
  if (tag === 'INPUT' || tag === 'TEXTAREA') {
    if (tag === 'INPUT' && String(element.type ?? '').toLowerCase() === 'password') return { hidden: true };
    return { value: typeof element.value === 'string' ? element.value : '' };
  }
  const text = element?.innerText ?? element?.textContent;
  return { value: typeof text === 'string' ? text : '' };
}

const FIELD_LABEL = /^[A-Za-z0-9][A-Za-z0-9 _-]{0,63}$/;
// Built-in fields of API Credential and Password items that a custom field must not shadow.
const RESERVED_FIELDS = new Set(['notesplain', 'username', 'type', 'filename', 'validfrom', 'expires', 'hostname', 'password']);
const MAX_SECRET = 65536;
const validNotes = value => typeof value === 'string' && value.length <= 4096 && !/[\x00-\x08\x0b-\x1f\x7f]/.test(value);

export async function saveSecretFromPage(tab, locator, options = {}, dependencies = {}) {
  const owned = new WeakSet();
  const error = (code, itemId) => { const value = new VaultSecretError(code, itemId); owned.add(value); return value; };
  let secret;
  try {
    const { title, field = 'credential', url, notes } = options ?? {};
    const fieldKey = typeof field === 'string' ? field.toLowerCase().replace(/[^a-z0-9]+/g, '') : '';
    if (!validText(title) || title.trim() !== title || typeof field !== 'string' || !FIELD_LABEL.test(field) ||
        (field !== 'credential' && RESERVED_FIELDS.has(fieldKey)) || (notes !== undefined && !validNotes(notes)) ||
        typeof tab?.url !== 'function') throw error('bad_input');
    if (!locator || Array.isArray(locator) || typeof locator.count !== 'function' || typeof locator.evaluate !== 'function')
      throw error('bad_target');
    const page = async () => { try { return site(await tab.url()); } catch { throw error('not_https'); } };
    const start = await page();
    let website = start.origin;
    if (url !== undefined) { try { website = site(url).origin; } catch { throw error('bad_input'); } }

    let count;
    try { count = await locator.count(); } catch { throw error('bad_target'); }
    if (count === 0) throw error('no_element');
    if (!Number.isSafeInteger(count) || count < 0) throw error('bad_target');
    if (count > 1) throw error('multiple_elements');
    let read;
    try { read = await locator.evaluate(readShownValue); } catch { throw error('no_element'); }
    if (read?.hidden === true) throw error('hidden_value');
    if (typeof read?.value !== 'string') throw error('bad_target');
    secret = read.value.trim();
    read = undefined;
    // The plugin reads credential-looking inputs back as a fixed placeholder.
    // A site's own mask (••••, ****) means Show hasn't landed yet.
    if (secret === '<redacted>' || /^[*•●·∙◦]+$/u.test(secret)) throw error('hidden_value');
    if (!secret) throw error('empty_value');
    dependencies.onRead?.(secret);
    if (secret.length > MAX_SECRET || secret.includes('\0')) throw error('bad_target');
    if ((await page()).origin !== start.origin) throw error('page_changed');

    const call = await opCaller(error, dependencies);
    const parse = output => { try { return JSON.parse(output); } catch { throw error('op_failed'); } };
    const sameTitle = item => typeof item?.title === 'string' && item.title.trim().toLowerCase() === title.toLowerCase();
    const withTitle = async () => {
      const items = parse(await call(['item', 'list', '--vault', 'Agents', '--format', 'json']));
      if (!Array.isArray(items)) throw error('op_failed');
      return items.filter(sameTitle);
    };
    if ((await withTitle()).length) throw error('title_exists');

    const category = 'API_CREDENTIAL';
    const { id: fieldId, label } = field === 'credential' ? { id: 'credential', label: 'credential' } : { id: fieldKey, label: field };
    const create = async () => {
      const fields = [{ id: fieldId, type: 'CONCEALED', label, value: secret }];
      if (notes !== undefined) fields.push({ id: 'notesPlain', type: 'STRING', purpose: 'NOTES', label: 'notesPlain', value: notes });
      const template = JSON.stringify({ title, category, urls: [{ href: website, primary: true }], fields });
      const item = parse(await call(['item', 'create', '-', '--vault', 'Agents', '--format', 'json'], template));
      if (typeof item?.id !== 'string' || !ITEM_ID.test(item.id)) throw error('op_failed');
      return item.id;
    };
    let itemId;
    try { itemId = await create(); }
    catch (caught) {
      if (!owned.has(caught) || caught.code !== 'op_failed') throw caught;
      // The create may have landed anyway (or still land after a timeout):
      // never make a second copy.
      const landed = await withTitle();
      if (landed.length === 1 && landed[0].category === category && ITEM_ID.test(landed[0].id)) itemId = landed[0].id;
      else throw error('op_failed');
    }

    let saved;
    try { saved = parse(await call(['item', 'get', itemId, '--vault', 'Agents', '--reveal', '--format', 'json'])); }
    catch { throw error('verification_failed', itemId); }
    try {
      const matches = (saved.fields ?? []).filter(entry => entry.type === 'CONCEALED' && (entry.id === fieldId || entry.label === label));
      if (saved.id !== itemId || saved.title !== title || saved.category !== category || matches.length !== 1 ||
          matches[0].value !== secret || !(saved.urls ?? []).some(entry => { try { return site(entry.href).origin === website; } catch { return false; } }))
        throw null;
    } catch { throw error('verification_failed', itemId); }
    finally { saved = undefined; }
    return Object.freeze({ itemId, title, field: label, length: secret.length });
  } catch (caught) {
    if (owned.has(caught)) throw caught;
    throw error('upstream_error');
  } finally { secret = undefined; }
}
