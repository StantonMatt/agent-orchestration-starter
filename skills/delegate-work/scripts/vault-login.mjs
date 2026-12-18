/*
 * In node_repl: const { openVaultLogin } = await import(homedir +
 *   '/.claude/skills/delegate-work/scripts/vault-login.mjs');
 * const login = await openVaultLogin(tab, { account: 'optional title or username' });
 * nodeRepl.write(login.info); await login.fillPassword(locator);
 * Extra saved fields by their vault label: await login.fillField('Company ID', locator);
 * Fills type with key events (banks reject injected values): AX targets { ax: 3 }
 * type by default; { ax: 3, method: 'setValue' } injects. Locators type when they can.
 * The tab must expose async url(). Keep the handle for later fills.
 */
import { constants } from 'node:fs';
import { open } from 'node:fs/promises';
import { homedir } from 'node:os';
import { inspect } from 'node:util';
import { setTimeout as delay } from 'node:timers/promises';
import { sameTab, tabIdentity } from './tab-identity.mjs';
import { BoxCountMismatch, codeWriter, targetWriter as typedWriter, TypingRefused } from './type-fill.mjs';

// node_repl disallows node:process imports and supplies its environment here.
const runtimeEnv = () => globalThis.nodeRepl?.env ?? globalThis.process?.env ?? {};
const FALLBACK = 'Use the Executor onepassword-logins tools directly instead, or ask the user.';
const HANDLE_TTL = 10 * 60 * 1000;
const EXECUTOR_DASHBOARD_ORIGINS = new Set(['http://localhost:4788', 'http://127.0.0.1:4788']);
// A provider's own sign-in pages. There a login that signs in with that same
// provider is circular (no button to click), so only the account's own
// provider login (username, password, one-time code) can be used.
const PROVIDER_SIGN_IN_HOSTS = Object.freeze({
  'accounts.google.com': 'google',
  'login.microsoftonline.com': 'microsoft', 'login.live.com': 'microsoft',
  'github.com': 'github',
  'appleid.apple.com': 'apple', 'idmsa.apple.com': 'apple',
});
let recentLogin = null;
// The tab (or, in agent-chrome, frame wrapper) where an explicit account last chose a non-"(agent)" login; later calls there
// without an account keep asking (multiple_matches) instead of switching to the agent login.
let ownLoginTab = null;
const liveLogins = new Map();
function pruneVaultLogins() {
  const now = Date.now();
  for (const entries of liveLogins.values())
    for (const entry of entries) if (entry.expiresAt <= now) entry.invalidate();
}

// Recovery state is private to this cached module, never on the public handle.
export function lastVaultLogin() {
  pruneVaultLogins();
  if (recentLogin && Date.now() >= recentLogin.expiresAt) recentLogin = null;
  return recentLogin?.handle ?? null;
}
// Password changes must revoke recovery and any retained handle for that item.
export function forgetVaultLogin(itemId) {
  pruneVaultLogins();
  const entries = liveLogins.get(itemId);
  if (!entries?.size) return false;
  for (const entry of [...entries]) entry.invalidate();
  return true;
}
const MESSAGES = Object.freeze({
  no_match: 'No Agents vault login matches this page and account.',
  multiple_matches: 'More than one Agents vault login matches; specify account.',
  account_mismatch: 'The saved login is for a different account; stop and report.',
  access_off: 'Agents vault access is off. Ask the user.',
  unavailable: 'Login unavailable for this page. Ask the user to check the Agents vault.',
  sign_in_with: "This login signs in with another provider. Use only its named provider's button and sign in on that provider's page. No secret was released.",
  no_password: 'This login has no password and names no sign-in provider. If the site offers email sign-in, use the email-code helper with an allowed account; otherwise stop and report.',
  rate_limited: 'Agents vault access is rate limited; not retried.',
  stale_settings: 'Agents vault settings changed; no further retry.',
  approval_required: 'Executor requires approval; not retried. Use the Executor onepassword-logins tools directly.',
  executor_unreachable: `Cannot reach Executor, or the 30 s request timed out; not retried. ${FALLBACK}`,
  no_token: `Cannot read a valid Executor token file (regular file, mode 600). ${FALLBACK}`,
  host_mismatch: 'Refusing to fill: an HTTPS page matching this login is required.',
  bad_target: 'Target must be a fillable locator or { ax: nonnegativeIndex, method?: "typeText" | "setValue" }; a one-time code also takes an array of box targets, one per character.',
  secret_key_target: 'Secret Key fills require a tab.playwright locator; AX and typeText targets are unsupported.',
  release_uncertain: 'A vault request failed in transit after a login release was attempted; not retried. Do not fetch this login another way; report it.',
  browser_refused: 'The browser refused to fill this field (site permission or safety policy). Do not retry or work around it; report it.',
  control_characters: 'The value contains a line break, tab or other control character, which typing would send as a key press. Nothing was typed. With an AX target, retry once with { ax: index, method: "setValue" }; otherwise stop and report it.',
  fill_failed: 'The browser could not fill that target, or the field stayed empty. Details omitted. Take a fresh snapshot and call the fill once more with a current target.',
  fill_uncertain: 'The page changed during the Secret Key fill, or its host could not be checked afterward. The Secret Key may have reached another page. Tell the user; do not retry.',
  upstream_error: 'Executor or the browser failed; not retried. Details omitted.',
  bad_label: 'Field label must be a non-empty single-line string of at most 64 characters, as saved in the vault login.',
  missing_field: 'The vault login has no field with that label, or it is empty. Nothing was released. fieldLabels lists the labels this login can release (never values): retry once with the one that matches the form field. If none fits and the brief does not give the value, do not submit; report the missing field.',
  credential_field: 'That label names the username, password, one-time code or Secret Key; use fillUsername, fillPassword, fillOneTimeCode or fillSecretKey.',
  concealed_field: 'That field is concealed in 1Password and is not released as an extra field. Nothing was released; report it.',
  ambiguous_field: 'More than one field in the vault login has that label. Nothing was released; report it.',
  unsupported_field: 'That field is not a plain text value. Nothing was released; report it.',
});
// Field refusals release nothing, so they leave the handle usable.
const FIELD_CODES = Object.freeze(['missing_field', 'credential_field', 'concealed_field', 'ambiguous_field', 'unsupported_field']);
const validLabel = value => typeof value === 'string' && Boolean(value.trim()) && value.length <= 64 && !/[\u0000-\u001f\u007f]/.test(value);
export const VAULT_LOGIN_ERROR_CODES = Object.freeze(Object.keys(MESSAGES));
const APP_CODES = Object.freeze({
  unavailable: 'unavailable', unauthorized: 'unavailable',
  sign_in_with: 'sign_in_with', no_password: 'no_password',
  misconfigured_vault_scope: 'unavailable', bad_request: 'host_mismatch',
  rate_limited: 'rate_limited', access_off: 'access_off',
  stale_settings: 'stale_settings', access_log_unavailable: 'upstream_error',
  upstream_error: 'upstream_error',
});

export class VaultLoginError extends Error {
  constructor(code, message = MESSAGES[code], detail) {
    super(message ?? MESSAGES.upstream_error);
    this.name = 'VaultLoginError';
    this.code = Object.hasOwn(MESSAGES, code) ? code : 'upstream_error';
    if (FIELD_CODES.includes(this.code) && validLabel(detail?.label))
      Object.defineProperty(this, 'label', { value: detail.label, enumerable: true });
    // Labels the login can release, offered on missing_field; never values.
    if (this.code === 'missing_field' && Array.isArray(detail?.fieldLabels))
      Object.defineProperty(this, 'fieldLabels', { value: Object.freeze(detail.fieldLabels.filter(validLabel).slice(0, 20)), enumerable: true });
    if (this.code === 'no_password' && typeof detail?.username === 'string' && /^[a-z0-9][a-z0-9@._+%\-]{0,253}$/i.test(detail.username))
      Object.defineProperty(this, 'username', { value: detail.username, enumerable: true });
    if (this.code === 'sign_in_with' && typeof detail?.provider === 'string' && /^[a-z0-9-]{1,32}$/.test(detail.provider)) {
      Object.defineProperty(this, 'provider', { value: detail.provider, enumerable: true });
      // Only use an explicitly configured fallback, never to select a login.
      const fallback = detail.provider === 'google' ? runtimeEnv().EXECUTOR_GOOGLE_ACCOUNT : undefined;
      const account = detail.account === undefined ? fallback : detail.account;
      if (typeof account === 'string' && /^[a-z0-9][a-z0-9@._+%\-]{0,253}$/i.test(account)) {
        Object.defineProperty(this, 'account', { value: account, enumerable: true });
        if (account === fallback && (detail.account === undefined || detail.accountDefaulted === true))
          Object.defineProperty(this, 'accountDefaulted', { value: true, enumerable: true });
      }
    }
  }
}

// Do not retain a thrown upstream object, its cause, custom properties or stack.
// Only locally constructed errors cross the public boundary.
function errorBoundary(secrets) {
  const owned = new WeakSet();
  const redact = text => {
    const values = [...secrets].filter(Boolean).sort((a, b) => b.length - a.length);
    for (const value of values) text = text.replaceAll(value, '[redacted]');
    return text;
  };
  const error = (code, detail, loginDetail) => {
    const value = new VaultLoginError(code, redact(detail ?? MESSAGES[code]), loginDetail ? {
      provider: typeof loginDetail.provider === 'string' ? redact(loginDetail.provider) : undefined,
      account: typeof loginDetail.account === 'string' ? redact(loginDetail.account) : undefined,
      accountDefaulted: owned.has(loginDetail) && loginDetail.accountDefaulted === true,
      username: typeof loginDetail.username === 'string' ? redact(loginDetail.username) : undefined,
      label: typeof loginDetail.label === 'string' ? redact(loginDetail.label) : undefined,
      fieldLabels: Array.isArray(loginDetail.fieldLabels)
        ? loginDetail.fieldLabels.slice(0, 20).filter(validLabel).map(redact) : undefined,
    } : undefined);
    value.stack = redact(value.stack);
    owned.add(value);
    return value;
  };
  const guard = async action => {
    try { return await action(); }
    catch (caught) {
      if (owned.has(caught)) throw error(caught.code, caught.message, caught);
      throw error('upstream_error');
    }
  };
  return { error, guard, redact, isError: value => owned.has(value) };
}

export async function createExecutor(secrets, error, { app, isError = caught => caught instanceof VaultLoginError } = {}) {
  const env = runtimeEnv();
  const validId = id => typeof id === 'string' && /^[\w-]+$/.test(id);
  if (!validId(env.EXECUTOR_ORG) || !validId(app))
    throw error('upstream_error', 'Configure EXECUTOR_ORG and the Executor app ID before using this helper.');
  let base;
  try {
    base = new URL(env.EXECUTOR_URL ?? 'http://localhost:4788');
    if (!['http:', 'https:'].includes(base.protocol) || !base.hostname ||
        base.username || base.password || base.search || base.hash ||
        (base.protocol === 'http:' && !['localhost', '127.0.0.1', '[::1]'].includes(base.hostname))) throw null;
  } catch {
    throw error('upstream_error', 'EXECUTOR_URL must be an HTTPS base URL without credentials, query or fragment; HTTP is allowed only on localhost, 127.0.0.1 or [::1].');
  }
  let token;
  let file;
  let bytes;
  try {
    const path = env.EXECUTOR_TOKEN_FILE ?? `${homedir()}/.config/executor/token`;
    const expanded = path.startsWith('~/') ? `${homedir()}/${path.slice(2)}` : path;
    file = await open(expanded, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    const stat = await file.stat();
    if (!stat.isFile() || (stat.mode & 0o777) !== 0o600 || stat.size > 16384) throw null;
    bytes = Buffer.alloc(16385);
    const { bytesRead } = await file.read(bytes, 0, bytes.length, 0);
    if (bytesRead > 16384) throw null;
    token = new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, bytesRead)).trim();
    secrets.add(token);
    if (!token || !/^[\x21-\x7e]+$/.test(token)) throw null;
  } catch { throw error('no_token'); }
  finally {
    bytes?.fill(0);
    await file?.close().catch(() => {});
  }
  const url = base.href.replace(/\/+$/, '') + '/api/organizations/' +
    env.EXECUTOR_ORG + `/apps/${app}/tools/call`;
  const approval = value => value && typeof value === 'object' &&
    ['_tag', 'status', 'kind', 'code'].some(key => typeof value[key] === 'string' &&
      value[key].toLowerCase().replace(/[^a-z]/g, '').includes('approvalrequired'));
  let releaseAttempted = false;
  return async (tool, input, { timeoutMs = 30000 } = {}) => {
    let response, value;
    // Once a release has been attempted it may have happened, so no later failure,
    // on any tool, may invite a second fetch.
    if (['getLogin', 'getOneTimeCode', 'getSecretKey', 'getLoginFields'].includes(tool)) releaseAttempted = true;
    const unreachable = releaseAttempted ? 'release_uncertain' : 'executor_unreachable';
    const signal = AbortSignal.timeout(Math.max(1, Math.min(30000, Math.ceil(timeoutMs))));
    try {
      response = await fetch(url, {
        method: 'POST', redirect: 'manual', signal,
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({ tool, input }),
      });
      // Never follow or inspect a redirect body; it may contain credentials.
      if (response.status >= 300 && response.status < 400) {
        await response.body?.cancel();
        throw error('upstream_error', 'Executor redirect refused; not retried.');
      }
      try { value = await response.json(); }
      catch {
        if (signal.aborted) throw error(unreachable);
        if (response.status === 429) throw error('rate_limited');
        throw error('upstream_error');
      }
    } catch (caught) {
      // Our errors are recognizable here without trusting upstream error fields.
      if (isError(caught)) throw caught;
      throw error(unreachable);
    }
    if (approval(value) || approval(value?.error)) throw error('approval_required');
    if (response.status === 429) throw error('rate_limited');
    if (value?.error || value?.isError || value?._tag || !response.ok) {
      // Field refusals keep a handle usable, so accept them only from the
      // getLoginFields release; from any other tool they are hostile and terminal.
      const map = code => FIELD_CODES.includes(code) ? (tool === 'getLoginFields' ? code : 'upstream_error')
        : Object.hasOwn(APP_CODES, code) ? APP_CODES[code] : undefined;
      const code = map(value?.error?.code) ?? map(value?.code) ??
        ([401, 403].includes(response.status) ? 'unavailable' : 'upstream_error');
      throw error(code, undefined, ['sign_in_with', 'missing_field'].includes(code) ? (value?.error?.code ? value.error : value) : undefined);
    }
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw error('upstream_error');
    return value;
  };
}

export async function openVaultLogin(tab, options = {}) {
  const secrets = new Set();
  const { error, guard, redact, isError } = errorBoundary(secrets);
  return guard(async () => {
    const page = async () => {
      if (typeof tab?.url !== 'function') throw error('host_mismatch');
      const exact = await tab.url();
      let parsed;
      try { parsed = new URL(exact); } catch { throw error('host_mismatch'); }
      if (typeof exact !== 'string' || (parsed.protocol !== 'https:' && !EXECUTOR_DASHBOARD_ORIGINS.has(parsed.origin)) || !parsed.hostname ||
          parsed.username || parsed.password) throw error('host_mismatch');
      return { exact, host: parsed.hostname, origin: parsed.origin };
    };
    const releasedPage = await page();
    const identity = tabIdentity(tab);
    lastVaultLogin(); // discard expired recovery state
    if (recentLogin && recentLogin.origin !== releasedPage.origin) recentLogin = null;
    if (options.account !== undefined && typeof options.account !== 'string') throw error('bad_target');
    const account = options.account?.trim().toLowerCase();
    if (sameTab(recentLogin, tab, identity) && recentLogin.origin === releasedPage.origin &&
        (!account || recentLogin.accounts.includes(account)))
      return recentLogin.handle;
    const call = await createExecutor(secrets, error, { app: runtimeEnv().EXECUTOR_LOGIN_APP });
    const settings = async () => {
      const value = await call('getSettings', {});
      if (value.accessMode === 'off') throw error('access_off');
      if (value.accessMode === 'approval') throw error('approval_required');
      if (value.accessMode !== 'auto' || typeof value.accountId !== 'string' || !value.accountId ||
          !Number.isSafeInteger(value.revision) || value.revision < 0) throw error('upstream_error');
      return value;
    };
    let currentSettings = await settings();
    const find = async (url, account) => {
      const value = await call('findLogins', { url, ...(account ? { account } : {}) });
      if (!Array.isArray(value.logins) || value.logins.some(login =>
        !login || typeof login.itemId !== 'string' || !login.itemId || typeof login.title !== 'string' ||
        (login.username !== undefined && typeof login.username !== 'string') ||
        (login.signInWith !== undefined && (!login.signInWith || typeof login.signInWith.provider !== 'string' ||
          !/^[a-z0-9-]{1,32}$/.test(login.signInWith.provider) ||
          (login.signInWith.account !== undefined && (typeof login.signInWith.account !== 'string' ||
            !/^[a-z0-9][a-z0-9@._+%\-]{0,253}$/i.test(login.signInWith.account))))))) throw error('upstream_error');
      return value.logins;
    };
    // On the provider's own sign-in page, skip logins that sign in with it.
    const pageProvider = Object.hasOwn(PROVIDER_SIGN_IN_HOSTS, releasedPage.host) ? PROVIDER_SIGN_IN_HOSTS[releasedPage.host] : undefined;
    const circularMessage = `${MESSAGES.no_match} This is ${pageProvider}'s own sign-in page, where a login that signs in with ${pageProvider} cannot be used; pass { account } to select that account's own ${pageProvider} login.`;
    // 1Password's "anywhere on website" never matches an IP address or a
    // one-label host; only an exact-host website does.
    const localHost = /^[\d.]+$|^\[|^[^.]+$/.test(releasedPage.host);
    const localMessage = `${MESSAGES.no_match} A login saved for an IP address or a one-label host matches only that exact host and port (https and its port included), and never when its autofill is set to Never; report this so the vault item can be changed.`;
    let skippedCircular = false;
    const usable = login => {
      const ok = !pageProvider || login.signInWith?.provider !== pageProvider;
      if (!ok) skippedCircular = true;
      return ok;
    };
    const matches = (await find(releasedPage.exact)).filter(usable);
    // Without an account, a skipped login could have been the intended identity.
    if (!account && skippedCircular) throw error('no_match', circularMessage);
    const named = list => list.filter(login => [login.title, login.username, login.signInWith?.account]
      .some(value => value?.trim().toLowerCase() === account));
    let choices = account ? named(matches) : matches;
    let compareReleasedAccount = false;
    if (account && !choices.length) {
      choices = (await find(releasedPage.exact, account)).filter(usable);
      compareReleasedAccount = true;
      // A login saved minutes ago may be missing from the bridge's cached list. The account
      // lookup above refetches that list on a miss, so match the name once more against it.
      if (!choices.length) {
        choices = named((await find(releasedPage.exact)).filter(usable));
        compareReleasedAccount = false;
      }
    }
    const pick = list => {
      if (!list.length) throw error('no_match', skippedCircular ? circularMessage : localHost && !matches.length ? localMessage : undefined);
      if (list.length !== 1) {
        const candidates = list.map(login => login.signInWith
          ? `${login.title} (${login.signInWith.provider}${login.signInWith.account ? `: ${login.signInWith.account}` : ''})`
          : login.username ? `${login.title} (${login.username})` : login.title).join('; ');
        throw error('multiple_matches', `${MESSAGES.multiple_matches} Candidates: ${candidates}`);
      }
      return list[0];
    };
    // Without an account, a single "(agent)" login wins over the user's own ("Website sign-ins").
    const isAgent = login => /\(agent\)$/i.test(login.title?.trim() ?? '');
    const agentLogins = account || sameTab(ownLoginTab, tab, identity) ? [] : choices.filter(isAgent);
    let chosen = pick(agentLogins.length === 1 ? agentLogins : choices);
    if (account && !isAgent(chosen)) ownLoginTab = { tab, tabIdentity: identity };
    else if (account && sameTab(ownLoginTab, tab, identity)) ownLoginTab = null;
    const reusable = () => {
      if (!sameTab(recentLogin, tab, identity) || recentLogin.origin !== releasedPage.origin ||
          recentLogin.itemId !== chosen.itemId) return undefined;
      if (compareReleasedAccount && !recentLogin.accounts.includes(account)) throw error('account_mismatch');
      return recentLogin.handle;
    };
    if (reusable()) return recentLogin.handle;
    const releaseInput = url => ({ itemId: chosen.itemId, url,
      expectedAccountId: currentSettings.accountId, expectedRevision: currentSettings.revision });
    const release = async () => {
      try { return await call('getLogin', releaseInput(releasedPage.exact)); }
      catch (caught) {
        if (isError(caught) && caught.code === 'no_password')
          throw error('no_password', undefined, { username: chosen.username });
        throw caught;
      }
    };
    const releaseOnce = async () => {
      try { return await release(); }
      catch (caught) {
        if (!(caught instanceof VaultLoginError) || caught.code !== 'stale_settings') throw caught;
        currentSettings = await settings();
        // Only a definite stale-settings refusal permits this single retry.
        return await release();
      }
    };
    let credentials;
    try { credentials = await releaseOnce(); }
    catch (caught) {
      // A provider marked only by an item field is unknown to findLogins. A
      // sign_in_with refusal released nothing, so on the provider's own page try
      // the account's own login once instead.
      if (!(caught instanceof VaultLoginError) || caught.code !== 'sign_in_with' ||
          !pageProvider || caught.provider !== pageProvider) throw caught;
      if (!account || compareReleasedAccount) throw error('no_match', circularMessage);
      const skipped = chosen.itemId;
      compareReleasedAccount = skippedCircular = true;
      chosen = pick((await find(releasedPage.exact, account)).filter(login => usable(login) && login.itemId !== skipped));
      if (reusable()) return recentLogin.handle;
      credentials = await releaseOnce();
    }
    if (typeof credentials.password === 'string') secrets.add(credentials.password);
    if (typeof credentials.username !== 'string' || typeof credentials.password !== 'string' ||
        typeof credentials.hasOneTimeCode !== 'boolean') throw error('upstream_error');
    // Fail before exposing info or any fill method for an unverified account.
    if (compareReleasedAccount && credentials.username.trim().toLowerCase() !== account)
      throw error('account_mismatch');
    const info = Object.freeze({ title: redact(chosen.title), username: redact(credentials.username),
      host: redact(releasedPage.host), hasOneTimeCode: credentials.hasOneTimeCode });
    const expiresAt = Date.now() + HANDLE_TTL;
    let invalidated = false;
    const forget = () => {
      if (recentLogin?.handle === handle) recentLogin = null;
    };
    const entry = { expiresAt, invalidate() {
      invalidated = true;
      forget();
      const entries = liveLogins.get(chosen.itemId);
      entries?.delete(entry);
      if (!entries?.size) liveLogins.delete(chosen.itemId);
    } };
    const fillGuard = action => guard(async () => {
      try {
        if (invalidated || Date.now() >= expiresAt) throw error('unavailable');
        return await action();
      } catch (caught) {
        // A stale target allows one fresh-target fill, and a field refusal or a
        // bad target typed nothing; all other fill failures are terminal under
        // chrome.md, including hostile upstream errors.
        if (!isError(caught) || !['fill_failed', 'bad_label', 'bad_target', 'control_characters', ...FIELD_CODES].includes(caught.code)) entry.invalidate();
        throw caught;
      }
    });
    const authorizedPage = async () => {
      const now = await page();
      if (now.origin !== releasedPage.origin) {
        forget();
        // A same-host scheme/port change must start a fresh login flow. Keep the
        // existing item revalidation for redirects to a different hostname.
        if (now.host === releasedPage.host) throw error('host_mismatch');
        if (!(await find(now.exact)).some(login => login.itemId === chosen.itemId)) throw error('host_mismatch');
        // Matching may take time. Do not fill a page that moved during the check.
        if ((await page()).exact !== now.exact) throw error('host_mismatch');
      }
      return now;
    };
    // Keep nothing from a browser error except whether it reads as a refusal.
    const browserFailure = caught => {
      let text = '';
      try { text = `${caught?.name ?? ''} ${caught?.code ?? ''} ${caught?.message ?? ''}`; } catch { /* hostile getter */ }
      return error(/permission|not allowed|denied|blocked|refus|forbidden|policy|unauthori[sz]ed/i.test(text) ? 'browser_refused' : 'fill_failed');
    };
    const verifyTarget = async (target, value) => {
      // Read back only the length, so the value never leaves the page again.
      // The Chrome plugin hides password values (a filled password field reads
      // as a fixed placeholder), so those can only be checked for being non-empty.
      // A read-back that fails leaves the fill unverified, not failed.
      let length, hidden = false;
      try {
        if (typeof target.evaluate === 'function') {
          const read = await target.evaluate(element => typeof element.value === 'string'
            ? [element.value.length, element.type === 'password'] : null);
          if (Array.isArray(read) && Number.isSafeInteger(read[0])) { length = read[0]; hidden = read[1] === true; }
        } else if (typeof target.inputValue === 'function') {
          const read = await target.inputValue();
          if (typeof read === 'string') length = read.length;
        }
      } catch { return { filled: true, verified: false }; }
      if (length === undefined) return { filled: true, verified: false };
      if (length === 0 && value.length) throw error('fill_failed');
      if (hidden) return { filled: true, verified: false };
      // Sites may shorten or reformat what is typed; the caller judges by the sign-in.
      return length === value.length ? { filled: true, verified: true }
        : { filled: true, verified: false, fieldChangedValue: true };
    };
    // Typing spans several browser commands, so the page must keep the origin
    // authorized for this fill before each one (type-fill.mjs).
    // Only one-time codes (`boxes`) may take an array of per-box targets.
    const targetWriter = (target, { boxes = false } = {}) => {
      let origin;
      const write = (boxes ? codeWriter : typedWriter)(tab, target, { check: async () => {
        if ((await page()).origin !== origin) throw error('host_mismatch');
      } });
      if (!write) throw error('bad_target');
      const locator = typeof target?.fill === 'function';
      return async (value, authorized) => {
        origin = authorized.origin;
        try { await write(value); }
        catch (caught) {
          if (isError(caught)) throw caught;
          let refused = false, mismatch = false;
          try { refused = caught instanceof TypingRefused; mismatch = caught instanceof BoxCountMismatch; } catch { /* hostile prototype */ }
          throw refused ? error('control_characters') : mismatch ? error('bad_target') : browserFailure(caught);
        }
        // AX has no cheap read-back accessor.
        return locator ? verifyTarget(target, value) : { filled: true, verified: false };
      };
    };
    const fill = value => target => fillGuard(async () => {
      const write = targetWriter(target);
      return write(value, await authorizedPage());
    });
    const fillSecretKey = target => fillGuard(async () => {
      if (!target || Array.isArray(target) || typeof target.fill !== 'function' || 'ax' in target || target.method === 'typeText')
        throw error('secret_key_target');
      const secretKeyPage = async () => {
        const now = await page();
        if (now.origin !== releasedPage.origin ||
            !/^(?:[a-z0-9-]+\.)*1password\.(?:com|ca|eu)$/.test(now.host)) throw error('host_mismatch');
        return now;
      };
      const now = await secretKeyPage();
      const value = await call('getSecretKey', releaseInput(now.exact));
      if (typeof value.secretKey === 'string') secrets.add(value.secretKey);
      try {
        if (typeof value.secretKey !== 'string' || value.secretKey.length !== 40 ||
            !/^A3-[A-Z0-9]{6}-[A-Z0-9]{6}(?:-[A-Z0-9]{5}){4}$/.test(value.secretKey)) throw error('upstream_error');
        // Chrome docs/api.json and browser-service.mjs's readonly evaluator offer no
        // document-bound write: evaluate is read-only, so bracket fill with origin checks.
        await secretKeyPage();
        let failure;
        try { await target.fill(value.secretKey); }
        catch (caught) { failure = browserFailure(caught); }
        try { await secretKeyPage(); }
        catch { throw error('fill_uncertain'); }
        if (failure) throw failure;
        return await verifyTarget(target, value.secretKey);
      } finally {
        secrets.delete(value.secretKey);
        value.secretKey = undefined;
      }
    });
    // Extra labelled fields (a company ID, a customer number): fetched at call
    // time for this item and the current page, one label per release.
    const fillField = (label, target) => fillGuard(async () => {
      if (!validLabel(label)) throw error('bad_label');
      const write = targetWriter(target);
      const now = await authorizedPage();
      let value;
      try { value = await call('getLoginFields', { ...releaseInput(now.exact), labels: [label] }); }
      catch (caught) {
        if (isError(caught) && FIELD_CODES.includes(caught.code)) {
          const offered = caught.fieldLabels;
          const choices = !offered ? '' : offered.length
            ? ` Labels this login can release: ${offered.map(value => JSON.stringify(value)).join(', ')}.`
            : ' This login has no other labelled fields it can release.';
          throw error(caught.code, `${MESSAGES[caught.code]} Label: ${JSON.stringify(label)}.${choices}`, { label, fieldLabels: offered });
        }
        throw caught;
      }
      const field = Array.isArray(value.fields) && value.fields.length === 1 ? value.fields[0] : undefined;
      if (typeof field?.value === 'string') secrets.add(field.value);
      if (!field || field.label !== label || typeof field.value !== 'string' || !field.value) throw error('upstream_error');
      // The release may have outlived the page we checked.
      return write(field.value, await authorizedPage());
    });
    const fillOneTimeCode = target => fillGuard(async () => {
      const write = targetWriter(target, { boxes: true });
      if (!credentials.hasOneTimeCode) throw error('unavailable');
      const freshCode = async now => {
        const started = performance.now();
        const value = await call('getOneTimeCode', releaseInput(now.exact));
        if (typeof value.code === 'string') secrets.add(value.code);
        if (typeof value.code !== 'string' || !value.code ||
            (value.expiresInSeconds !== undefined &&
              (!Number.isFinite(value.expiresInSeconds) || value.expiresInSeconds < 0))) throw error('upstream_error');
        // The request start gives a conservative deadline for using a code.
        // The receive time gives an upper bound for waiting out its period.
        return { code: value.code,
          deadline: value.expiresInSeconds === undefined ? undefined : started + value.expiresInSeconds * 1000,
          waitUntil: value.expiresInSeconds === undefined ? undefined : performance.now() + value.expiresInSeconds * 1000 };
      };
      for (let period = 0; period < 2; period++) {
        const otp = await freshCode(await authorizedPage());
        // A release may have outlived the page or the code we checked.
        const now = await authorizedPage();
        if (otp.deadline === undefined || otp.deadline - performance.now() > 3000) return write(otp.code, now);
        if (period === 1) throw error('unavailable');
        await delay(Math.max(0, Math.ceil(otp.waitUntil - performance.now())) + 150);
        // An intentional next-period release, never a retry of a failed call.
      }
    });
    const handle = Object.create(null);
    Object.defineProperties(handle, {
      info: { value: info },
      fillUsername: { value: fill(credentials.username) },
      fillPassword: { value: fill(credentials.password) },
      fillOneTimeCode: { value: fillOneTimeCode },
      fillSecretKey: { value: fillSecretKey },
      fillField: { value: fillField },
      toJSON: { value: () => ({}) },
      [Symbol.toPrimitive]: { value: () => '[VaultLogin]' },
      [inspect.custom]: { value: () => '[VaultLogin]' },
    });
    Object.freeze(handle);
    const entries = liveLogins.get(chosen.itemId) ?? new Set();
    entries.add(entry);
    liveLogins.set(chosen.itemId, entries);
    recentLogin = { handle, tab, tabIdentity: identity, origin: releasedPage.origin, itemId: chosen.itemId, expiresAt,
      accounts: [chosen.title, credentials.username, account].filter(Boolean).map(value => value.trim().toLowerCase()) };
    return handle;
  });
}
