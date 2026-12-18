// SMS sign-in codes through Pneu, which forwards the user's SMS to this
// computer. The code goes from `pneud sms-code` straight into the page; callers
// get only non-secret status. Mirrors email-code.mjs (chrome.md "Signing in").
// codeFromFile does the same for a code the user typed into a request_secret file.
import { spawn } from 'node:child_process';
import { constants } from 'node:fs';
import { access, readFile, rm } from 'node:fs/promises';
import { homedir, platform, userInfo } from 'node:os';
import { delimiter, join } from 'node:path';
import { inspect } from 'node:util';
import { sameTab, tabIdentity } from './tab-identity.mjs';
import { BoxCountMismatch, codeWriter, TypingRefused } from './type-fill.mjs';

const HANDLE_TTL = 10 * 60 * 1000;
const DEFAULT_TIMEOUT_MS = 120000;
const MAX_TIMEOUT_MS = 180000;
const EXIT_GRACE_MS = 5000;
// `pneud sms-code` exit statuses; 1 (other error), 2 (usage) and the rest are pneu_failed.
export const PNEU_EXIT = Object.freeze({ sms_disabled: 3, no_sms: 4, pneu_unreachable: 5 });
const MESSAGES = Object.freeze({
  sms_disabled: 'Pneu\'s agent SMS setting is off. With explicit user approval, run `pneud set agent_sms_codes true` (or have the orchestrator run it) and retry once; nothing was filled.',
  no_sms: 'No fresh SMS code arrived. Ask the user; do not request another code automatically.',
  pneu_unreachable: 'The Pneu daemon is not running or did not answer. Report the SMS helper failure.',
  pneu_missing: 'Pneu (pneud) is not installed on this computer. Report the SMS helper failure.',
  pneu_failed: 'The SMS helper failed. Report it; details omitted.',
  no_code_file: 'The code file is missing or holds no plain code. Report it; nothing was filled.',
  ambiguous: 'More than one fresh SMS code arrived, so it is unclear which one is for this site. Ask the user; nothing was filled.',
  bad_options: 'Use the HTTPS sign-in tab, a recent since Date, and an optional plain sender.',
  host_mismatch: 'The browser moved away from the original host. Stop and report it.',
  bad_target: 'Use a fillable locator or { ax: index, method?: "typeText" | "setValue" }, or for one box per character an array of every box target in order, one per character. Nothing was typed; call fill again on the same handle.',
  control_characters: 'The code contains a line break, tab or other control character, which typing would send as a key press. Nothing was typed. With an AX target, retry once with { ax: index, method: "setValue" }; otherwise stop and report it.',
  browser_refused: 'The browser refused the SMS step. Stop and report it; do not work around it.',
  fill_failed: 'The SMS step failed. Report the failure; details omitted.',
  upstream_error: 'The SMS helper failed. Stop and report it; details omitted.',
});

export const SMS_CODE_ERROR_CODES = Object.freeze(Object.keys(MESSAGES));

export class SmsCodeError extends Error {
  constructor(code) {
    super(MESSAGES[code] ?? MESSAGES.upstream_error);
    this.name = 'SmsCodeError';
    this.code = Object.hasOwn(MESSAGES, code) ? code : 'upstream_error';
  }
}

let recentSms = null;
export function lastSmsCode() {
  if (recentSms && Date.now() >= recentSms.expiresAt) recentSms = null;
  return recentSms?.handle ?? null;
}

async function executable(path) {
  try { await access(path, constants.X_OK); return true; } catch { return false; }
}

// node_repl has no `process` global and supplies its environment here.
function runtimeEnv() {
  return globalThis.nodeRepl?.env ?? globalThis.process?.env ?? {};
}

// pneud finds its socket from HOME and, on Linux, XDG_RUNTIME_DIR; sandboxed
// runtimes such as Codex's node_repl may not pass them on.
function pneuEnv() {
  const env = { ...runtimeEnv() };
  env.HOME ||= homedir();
  if (platform() === 'linux') env.XDG_RUNTIME_DIR ||= `/run/user/${userInfo().uid}`;
  return env;
}

export async function findPneud() {
  const onPath = (runtimeEnv().PATH ?? '').split(delimiter).filter(dir => dir.startsWith('/')).map(dir => join(dir, 'pneud'));
  const home = homedir();
  for (const path of [...onPath, join(home, '.local/bin/pneud'),
    join(home, 'Applications/Pneu.app/Contents/MacOS/pneud'), '/Applications/Pneu.app/Contents/MacOS/pneud']) {
    if (await executable(path)) return path;
  }
  return null;
}

// The only place that runs Pneu. Resolves to Pneu's JSON result or rejects
// with an error code; Pneu's stdout and stderr never reach the caller.
async function runPneu({ since, waitSeconds, sender }) {
  const binary = await findPneud();
  if (!binary) throw 'pneu_missing';
  const args = ['sms-code', '--json', '--since', String(since), '--wait', String(waitSeconds)];
  if (sender !== undefined) args.push('--sender', sender);
  return new Promise((resolve, reject) => {
    let child;
    try { child = spawn(binary, args, { env: pneuEnv(), stdio: ['ignore', 'pipe', 'ignore'], windowsHide: true }); }
    catch { return reject('pneu_failed'); }
    let stdout = '', failed = null;
    const timer = setTimeout(() => { failed = 'pneu_unreachable'; child.kill(); }, waitSeconds * 1000 + EXIT_GRACE_MS);
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', chunk => {
      stdout += chunk;
      if (stdout.length > 4096) { failed ??= 'pneu_failed'; child.kill(); }
    });
    child.on('error', () => { failed ??= 'pneu_failed'; });
    child.on('close', (status, signal) => {
      clearTimeout(timer);
      if (failed) return reject(failed);
      if (signal) return reject('pneu_unreachable');
      if (status !== 0) {
        const named = Object.entries(PNEU_EXIT).find(([, value]) => value === status);
        return reject(named ? named[0] : 'pneu_failed');
      }
      try { resolve(JSON.parse(stdout)); } catch { reject('pneu_failed'); }
    });
  });
}

function boundary() {
  const secrets = new Set(), owned = new WeakSet();
  const error = code => {
    const value = new SmsCodeError(code);
    for (const secret of secrets) {
      value.message = value.message.replaceAll(secret, '[redacted]');
      value.stack = value.stack.replaceAll(secret, '[redacted]');
    }
    owned.add(value);
    return value;
  };
  const guard = async fn => {
    try { return await fn(); }
    catch (caught) { throw error(owned.has(caught) ? caught.code : 'upstream_error'); }
  };
  return { secrets, error, guard, isError: value => owned.has(value) };
}

async function hostOf(tab, error) {
  if (typeof tab?.url !== 'function') throw error('bad_options');
  let url;
  try { url = new URL(await tab.url()); } catch { throw error('bad_options'); }
  if (url.protocol !== 'https:' || url.username || url.password || !url.hostname) throw error('bad_options');
  return url.hostname;
}

async function optionsFor(options, error) {
  const { site: tab, since, sender, timeoutMs = DEFAULT_TIMEOUT_MS } = options ?? {};
  const host = await hostOf(tab, error);
  if (!(since instanceof Date) || !Number.isFinite(+since) || +since > Date.now() + 30000 || +since < Date.now() - 900000 ||
      !Number.isFinite(timeoutMs) || timeoutMs < 0 || timeoutMs > MAX_TIMEOUT_MS ||
      (sender !== undefined && (typeof sender !== 'string' || !/^[^\s-][^\u0000-\u001f\u007f]{0,63}$/.test(sender)))) {
    throw error('bad_options');
  }
  return { tab, host, since: +since, sender, timeoutMs };
}

// The fill handle: types `code` into the original tab only, hiding it from inspection.
// onFilled runs after a successful fill.
function codeHandle(b, opts, code, info, expiresAt, onFilled) {
  let invalidated = false;
  const browserError = caught => {
    let text = '';
    try { text = `${caught?.name ?? ''} ${caught?.code ?? ''} ${caught?.message ?? ''}`; } catch { /* omit hostile errors */ }
    return b.error(/permission|not allowed|denied|blocked|refus|forbidden|policy|unauthori[sz]ed/i.test(text) ? 'browser_refused' : 'fill_failed');
  };
  const handle = Object.create(null);
  Object.defineProperties(handle, {
    info: { value: info },
    fill: { value: target => b.guard(async () => {
      try {
        if (invalidated || Date.now() >= expiresAt) throw b.error('no_sms');
        const checkTab = async () => {
          let url;
          try { url = new URL(await opts.tab.url()); } catch { throw b.error('host_mismatch'); }
          if (url.protocol !== 'https:' || url.hostname !== opts.host || url.username || url.password) throw b.error('host_mismatch');
        };
        await checkTab();
        // Types with key events by default, checking the tab before each step; see type-fill.mjs.
        const write = codeWriter(opts.tab, target, { check: checkTab });
        if (!write) throw b.error('bad_target');
        try { await write(code); }
        catch (caught) {
          if (b.isError(caught)) throw caught;
          let refused = false, mismatch = false;
          try { refused = caught instanceof TypingRefused; mismatch = caught instanceof BoxCountMismatch; } catch { /* hostile prototype */ }
          throw refused ? b.error('control_characters') : mismatch ? b.error('bad_target') : browserError(caught);
        }
        await onFilled?.();
        return { filled: true, verified: false, receivedAt: info.receivedAt };
      } catch (caught) {
        // bad_target types nothing, so the same handle may fill again.
        if (b.isError(caught) && caught.code === 'bad_target') throw caught;
        invalidated = true;
        if (recentSms?.handle === handle) recentSms = null;
        throw caught;
      }
    }) },
    toJSON: { value: () => ({}) },
    [Symbol.toPrimitive]: { value: () => '[SmsCode]' },
    [inspect.custom]: { value: () => '[SmsCode]' },
  });
  return Object.freeze(handle);
}

/** Waits for a fresh SMS code from Pneu and returns a handle whose fill(target)
 * types it into the original tab. The handle hides the code from inspection.
 */
export async function waitForSmsCode(options) {
  const b = boundary();
  return b.guard(async () => {
    const opts = await optionsFor(options, b.error);
    const identity = tabIdentity(opts.tab);
    lastSmsCode();
    if (sameTab(recentSms, opts.tab, identity) && recentSms.host === opts.host &&
        recentSms.since === opts.since && recentSms.sender === opts.sender) return recentSms.handle;
    let result;
    try {
      // pneud compares since with arrival time on its own clock, on this machine.
      result = await runPneu({ since: Math.floor(opts.since),
        waitSeconds: Math.ceil(opts.timeoutMs / 1000), sender: opts.sender });
    } catch (caught) { throw b.error(typeof caught === 'string' ? caught : 'pneu_failed'); }
    const code = typeof result?.code === 'string' ? result.code.trim() : '';
    if (code) b.secrets.add(code);
    // One plain code, as Pneu prints it; anything else is a Pneu failure.
    if (!/^[A-Za-z0-9](?:[A-Za-z0-9-]{2,14})[A-Za-z0-9]$/.test(code) || !/\d/.test(code) ||
        !Number.isSafeInteger(result.count) || result.count < 1) throw b.error('pneu_failed');
    // Two fresh codes could belong to different sites; never guess.
    if (result.count > 1) throw b.error('ambiguous');
    const sender = typeof result.sender === 'string' ? result.sender.slice(0, 64) : undefined;
    const info = Object.freeze({ receivedAt: new Date().toISOString(), ...(sender ? { sender } : {}) });
    const expiresAt = Date.now() + HANDLE_TTL;
    const handle = codeHandle(b, opts, code, info, expiresAt);
    recentSms = { handle, tab: opts.tab, tabIdentity: identity, host: opts.host, since: opts.since,
      sender: opts.sender, expiresAt };
    return handle;
  });
}

/** Reads a code the orchestrator got from the user through request_secret
 * (delivery "file") and returns a handle like waitForSmsCode's: fill(target |
 * boxes[]) types it into this tab's host. The file is deleted after a fill works.
 */
export async function codeFromFile(options) {
  const b = boundary();
  return b.guard(async () => {
    const { site: tab, path } = options ?? {};
    const host = await hostOf(tab, b.error);
    if (typeof path !== 'string' || !path.startsWith('/')) throw b.error('bad_options');
    let code = '';
    try { code = (await readFile(path, 'utf8')).replace(/\s+/g, ''); } catch { throw b.error('no_code_file'); }
    if (code) b.secrets.add(code);
    if (!/^[A-Za-z0-9](?:[A-Za-z0-9-]{2,14})[A-Za-z0-9]$/.test(code) || !/\d/.test(code)) throw b.error('no_code_file');
    const info = Object.freeze({ receivedAt: new Date().toISOString() });
    return codeHandle(b, { tab, host }, code, info, Date.now() + HANDLE_TTL, () => rm(path, { force: true }).catch(() => {}));
  });
}
