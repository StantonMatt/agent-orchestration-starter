import { constants } from 'node:fs';
import { open, readFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { domainToASCII } from 'node:url';
import { inspect } from 'node:util';
import { setTimeout as delay } from 'node:timers/promises';
import { createExecutor } from './vault-login.mjs';
import { sameTab, tabIdentity } from './tab-identity.mjs';
import { BoxCountMismatch, codeWriter, TypingRefused } from './type-fill.mjs';

const HANDLE_TTL = 10 * 60 * 1000;
let recentEmail = null;

export function lastEmailCode() {
  if (recentEmail && Date.now() >= recentEmail.expiresAt) recentEmail = null;
  return recentEmail?.handle ?? null;
}
const SINCE_SKEW_MS = 10000;
// Explicit sender-domain exceptions: ClaveUnica's government mail service,
// Anthropic mail for Claude sign-ins and Microsoft account mail. No inferred
// aliases or cross-TLD alias matching; an explicit sender disables them.
const SENDER_ALIASES = Object.freeze({
  'live.com': Object.freeze(['microsoft.com']),
  'microsoftonline.com': Object.freeze(['microsoft.com']),
  'claveunica.gob.cl': Object.freeze(['digital.gob.cl']),
  'claude.com': Object.freeze(['anthropic.com']),
  'claude.ai': Object.freeze(['anthropic.com']),
});
const MESSAGES = Object.freeze({
  no_email: 'No fresh verification email arrived. If the site may send it from another domain (its brand or a mail service), call again once with sender set to that domain; otherwise ask the user. Do not request another code automatically.',
  no_code_found: 'Fresh brand email arrived, but no recognisable code or verification link was found. Report the parsing gap; do not print email contents or request another code automatically.',
  ambiguous: 'The verification email or its code/link is ambiguous. Ask the user; nothing was filled.',
  sender_mismatch: 'The sender or verification link does not match the expected brand. If the sender is plausibly the site\'s own company on another domain, call again once with sender set to that domain; otherwise ask the user.',
  authentication_failed: 'Gmail authentication does not show a DKIM pass aligned with the sender domain. Ask the user.',
  no_token: 'Cannot read a valid Executor token file. Report the email helper failure.',
  executor_unreachable: 'Executor is unreachable or timed out. Report the email helper failure; not retried.',
  approval_required: 'Executor requires approval. Stop and report it; not retried.',
  rate_limited: 'Executor rate limited the email helper. Stop and report it; not retried.',
  unavailable: 'Executor refused access. Stop and report it; not retried.',
  bad_options: 'Use an HTTPS site/tab, a recent since Date, and a Gmail account configured in ~/.config/agents/email-code.json (mode 0600).',
  host_mismatch: 'The browser moved away from the original host. Stop and report it.',
  bad_target: 'Use a fillable locator or { ax: index, method?: "typeText" | "setValue" }, or for one box per character an array of every box target in order, one per character. Nothing was typed; call fill again on the same handle.',
  control_characters: 'The code contains a line break, tab or other control character, which typing would send as a key press. Nothing was typed. With an AX target, retry once with { ax: index, method: "setValue" }; otherwise stop and report it.',
  browser_refused: 'The browser refused the email step. Stop and report it; do not work around it.',
  fill_failed: 'The email step failed. Report the failure; details omitted.',
  upstream_error: 'The email helper failed. Stop and report it; details omitted.',
});

export const EMAIL_CODE_ERROR_CODES = Object.freeze(Object.keys(MESSAGES));

export class EmailCodeError extends Error {
  constructor(code) {
    super(MESSAGES[code] ?? MESSAGES.upstream_error);
    this.name = 'EmailCodeError';
    this.code = Object.hasOwn(MESSAGES, code) ? code : 'upstream_error';
  }
}

// Full upstream PSL (ICANN and private rules), bundled so Chrome workers need no
// package install or network lookup. See its VERSION/COMMIT and MPL notice.
let suffixRules;
async function brand(host) {
  if (!suffixRules) {
    const source = await readFile(new URL('./public-suffix-list.dat', import.meta.url), 'utf8');
    let privateRule = false;
    suffixRules = new Map();
    for (let line of source.split('\n')) {
      if (line.includes('BEGIN PRIVATE DOMAINS')) privateRule = true;
      line = line.trim();
      if (!line || line.startsWith('//')) continue;
      const prefix = line.startsWith('!') ? '!' : line.startsWith('*.') ? '*.' : '';
      suffixRules.set(prefix + domainToASCII(line.slice(prefix.length)), privateRule);
    }
  }
  host = domainToASCII(host.toLowerCase().replace(/\.$/, ''));
  if (!host || !/^[a-z0-9.-]+$/.test(host)) return null;
  const labels = host.split('.');
  if (labels.some(x => !x || x.startsWith('-') || x.endsWith('-'))) return null;
  let size = 0, isPrivate = false;
  for (let n = 1; n <= labels.length; n++) {
    const suffix = labels.slice(-n).join('.');
    if (suffixRules.has('!' + suffix)) { size = n - 1; isPrivate = suffixRules.get('!' + suffix); break; }
    const rule = suffixRules.has(suffix) ? suffix : n > 1 && suffixRules.has('*.' + labels.slice(-n + 1).join('.'))
      ? '*.' + labels.slice(-n + 1).join('.') : null;
    if (rule) { size = n; isPrivate = suffixRules.get(rule); }
  }
  // Unknown suffixes and bare public suffixes fail closed.
  if (!size || labels.length <= size) return null;
  return { host, domain: labels.slice(-size - 1).join('.'), label: labels.at(-size - 1), isPrivate };
}
const sameBrand = (a, b) => a && b && (a.domain === b.domain ||
  (!a.isPrivate && !b.isPrivate && a.label === b.label));

function boundary() {
  const secrets = new Set(), owned = new WeakSet();
  const error = code => {
    const value = new EmailCodeError(code);
    // Even a local message/stack can coincidentally contain a secret code.
    for (const secret of [...secrets].filter(Boolean).sort((a, b) => b.length - a.length)) {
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

// Read the allowlist outside the checkout, before any Executor request.
async function inbox(requested, error) {
  let file;
  try {
    file = await open(homedir() + '/.config/agents/email-code.json', constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    const stat = await file.stat();
    if (!stat.isFile() || (stat.mode & 0o777) !== 0o600 || stat.size > 16384) throw null;
    const { app, defaultAccount, accounts } = JSON.parse(await file.readFile('utf8'));
    const address = requested === undefined ? defaultAccount : requested;
    const account = typeof address === 'string' ? address.toLowerCase() : '';
    if (typeof app !== 'string' || !/^app_[\w-]+$/.test(app) || !/^[^@\s]+@[^@\s]+$/.test(account) ||
        !Object.hasOwn(accounts, account) || typeof accounts[account] !== 'string' ||
        !/^acc_[\w-]+$/.test(accounts[account])) throw null;
    return { app, account, accountId: accounts[account] };
  } catch {
    throw error('bad_options');
  } finally {
    await file?.close().catch(() => {});
  }
}

async function optionsFor(options, error, inspection = false) {
  const { site, since, account: requestedAccount, timeoutMs = 180000, kind } = options;
  const { app, account, accountId } = await inbox(requestedAccount, error);
  const tab = typeof site?.url === 'function' ? site : null;
  const address = tab ? await tab.url() : site;
  let url;
  try { url = new URL(typeof address === 'string' && !address.includes('://') ? `https://${address}` : address); }
  catch { throw error('bad_options'); }
  const identity = await brand(url.hostname);
  if (url.protocol !== 'https:' || url.username || url.password || !identity ||
      !Number.isFinite(timeoutMs) || timeoutMs < 0 || timeoutMs > 180000 ||
      (!inspection && (!(since instanceof Date) || !Number.isFinite(+since) || +since > Date.now() + 30000 || +since < Date.now() - 900000))) {
    throw error('bad_options');
  }
  let approved, senderIdentity;
  if (!inspection) {
    if (kind !== undefined && !['code', 'link'].includes(kind)) throw error('bad_options');
    if (Object.hasOwn(options, 'approved')) {
      approved = options.approved;
      if (typeof approved !== 'string' || !approved.trim() || approved.length > 200) throw error('bad_options');
    }
    if (Object.hasOwn(options, 'sender')) {
      if (typeof options.sender !== 'string' || /[/\\:?#@%\s]/.test(options.sender)) throw error('bad_options');
      senderIdentity = await brand(options.sender);
      if (!senderIdentity) throw error('bad_options');
    }
  }
  return { tab, identity, host: url.hostname, app, account, accountId, since: +since, timeoutMs, approved, senderIdentity,
    kind: inspection ? undefined : kind };
}

function headers(metadata, name) {
  return (metadata.payload?.headers ?? []).filter(h => h.name?.toLowerCase() === name).map(h => h.value);
}

function senderOf(metadata) {
  const from = headers(metadata, 'from');
  if (from.length !== 1 || typeof from[0] !== 'string') return null;
  const match = from[0].trim().match(/^(?:[^<>]*<)?[^\s<>@,]+@([a-z0-9.-]+)>?$/i);
  return match?.[1]?.toLowerCase().replace(/\.$/, '') ?? null;
}

async function dkimStatus(metadata, sender) {
  const auth = headers(metadata, 'authentication-results');
  if (!auth.length) return 'unavailable';
  // Trust Gmail's authentication result, not an arbitrary sender-supplied header.
  const value = auth[0];
  if (typeof value !== 'string' || !/^\s*mx\.google\.com\s*;/i.test(value)) return 'fail';
  // DMARC relaxed alignment (RFC 7489 3.1.1): a passing signature aligns when its
  // domain shares the From domain's registrable domain (SII mails from i.sii.cl
  // signed by sii.cl). Public suffixes and unknown suffixes never align.
  const from = await brand(sender ?? '');
  for (const part of value.split(';')) {
    if (!/\bdkim\s*=\s*pass\b/i.test(part)) continue;
    const domain = (part.match(/\bheader\.d\s*=\s*([a-z0-9.-]+)/i)?.[1] ??
      part.match(/\bheader\.i\s*=\s*[^\s;@]*@([a-z0-9.-]+)/i)?.[1])?.toLowerCase();
    if (!domain) continue;
    if (domain === sender) return 'pass';
    if (from && (await brand(domain))?.domain === from.domain) return 'pass';
  }
  return 'fail';
}

const SIGN_IN = /\b(?:sign[ -]?in|log[ -]?in|login|log on|verify (?:your )?(?:email|identity|device)|new device|confirm (?:it[’']?s you|your (?:email|identity))|iniciar sesi[oó]n|inicio de sesi[oó]n)\b/i;
const TRANSACTION = /\b(?:withdraw\w*|transfer\w*|payments?|pay(?:out)?|purchase\w*|orders?|trades?|wire|deposit\w*|password reset|reset (?:your )?password|change (?:of |your )?(?:password|email|phone|address)|close (?:your )?account|delet\w*|retiro|transferencia|pago)\b/i;

// HTML4 names from Python's html.entities.name2codepoint, plus apostrophe/layout whitespace;
// decode one layer locally, leaving unknown/invalid references unchanged.
const HTML_ENTITIES = new Map(`AElig=198 Aacute=193 Acirc=194 Agrave=192 Alpha=913 Aring=197 Atilde=195 Auml=196 Beta=914 Ccedil=199 Chi=935
Dagger=8225 Delta=916 ETH=208 Eacute=201 Ecirc=202 Egrave=200 Epsilon=917 Eta=919 Euml=203 Gamma=915
Iacute=205 Icirc=206 Igrave=204 Iota=921 Iuml=207 Kappa=922 Lambda=923 Mu=924 NewLine=10 Ntilde=209 Nu=925
OElig=338 Oacute=211 Ocirc=212 Ograve=210 Omega=937 Omicron=927 Oslash=216 Otilde=213 Ouml=214 Phi=934 Pi=928
Prime=8243 Psi=936 Rho=929 Scaron=352 Sigma=931 THORN=222 Tab=9 Tau=932 Theta=920 Uacute=218 Ucirc=219
Ugrave=217 Upsilon=933 Uuml=220 Xi=926 Yacute=221 Yuml=376 Zeta=918 aacute=225 acirc=226 acute=180 aelig=230
agrave=224 alefsym=8501 alpha=945 amp=38 and=8743 ang=8736 apos=39 aring=229 asymp=8776 atilde=227 auml=228
bdquo=8222 beta=946 brvbar=166 bull=8226 cap=8745 ccedil=231 cedil=184 cent=162 chi=967 circ=710 clubs=9827
cong=8773 copy=169 crarr=8629 cup=8746 curren=164 dArr=8659 dagger=8224 darr=8595 deg=176 delta=948 diams=9830
divide=247 eacute=233 ecirc=234 egrave=232 empty=8709 emsp=8195 ensp=8194 epsilon=949 equiv=8801 eta=951
eth=240 euml=235 euro=8364 exist=8707 fnof=402 forall=8704 frac12=189 frac14=188 frac34=190 frasl=8260
gamma=947 ge=8805 gt=62 hArr=8660 harr=8596 hearts=9829 hellip=8230 iacute=237 icirc=238 iexcl=161 igrave=236
image=8465 infin=8734 int=8747 iota=953 iquest=191 isin=8712 iuml=239 kappa=954 lArr=8656 lambda=955 lang=9001
laquo=171 larr=8592 lceil=8968 ldquo=8220 le=8804 lfloor=8970 lowast=8727 loz=9674 lrm=8206 lsaquo=8249
lsquo=8216 lt=60 macr=175 mdash=8212 micro=181 middot=183 minus=8722 mu=956 nabla=8711 nbsp=160 ndash=8211
ne=8800 ni=8715 not=172 notin=8713 nsub=8836 ntilde=241 nu=957 oacute=243 ocirc=244 oelig=339 ograve=242
oline=8254 omega=969 omicron=959 oplus=8853 or=8744 ordf=170 ordm=186 oslash=248 otilde=245 otimes=8855
ouml=246 para=182 part=8706 permil=8240 perp=8869 phi=966 pi=960 piv=982 plusmn=177 pound=163 prime=8242
prod=8719 prop=8733 psi=968 quot=34 rArr=8658 radic=8730 rang=9002 raquo=187 rarr=8594 rceil=8969 rdquo=8221
real=8476 reg=174 rfloor=8971 rho=961 rlm=8207 rsaquo=8250 rsquo=8217 sbquo=8218 scaron=353 sdot=8901 sect=167
shy=173 sigma=963 sigmaf=962 sim=8764 spades=9824 sub=8834 sube=8838 sum=8721 sup=8835 sup1=185 sup2=178
sup3=179 supe=8839 szlig=223 tau=964 there4=8756 theta=952 thetasym=977 thinsp=8201 thorn=254 tilde=732
times=215 trade=8482 uArr=8657 uacute=250 uarr=8593 ucirc=251 ugrave=249 uml=168 upsih=978 upsilon=965
uuml=252 weierp=8472 xi=958 yacute=253 yen=165 yuml=255 zeta=950 zwj=8205 zwnj=8204`.split(/\s+/).map(entry => {
  const [name, value] = entry.split('=');
  return [name, Number(value)];
}));
function decodeEntities(value) {
  return String(value ?? '').replace(/&(#x[0-9a-f]+|#\d+|[a-z][a-z0-9]+);/gi, (whole, name) => {
    const point = name[0] === '#' ? Number.parseInt(name.slice(/^#x/i.test(name) ? 2 : 1), /^#x/i.test(name) ? 16 : 10)
      : HTML_ENTITIES.get(name);
    return Number.isInteger(point) && point > 0 && point <= 0x10ffff && !(point >= 0xd800 && point <= 0xdfff)
      ? String.fromCodePoint(point) : whole;
  });
}
const NON_CODE_WORDS = new Set(['HOLA', 'HELLO', 'THANKS', 'GRACIAS', 'SALUDOS', 'REGARDS', 'WELCOME']);

async function extract(message, { sender, matchesSite, matchesExpectedBrand }, secrets) {
  const subject = decodeEntities(message.subject);
  const text = `${subject}\n${decodeEntities(message.body)}`;
  // A code inside a link's address belongs to that link, not a second code.
  const prose = text.replace(/https?:\/\/[^\s<>"']+/gi, ' ');
  const codes = new Set();
  const codeLabel = '(?:verification\\s+codes?|(?:security|access|temporary)\\s+(?:codes?|keys?|passwords?)|one[ -]time\\s+(?:codes?|passcodes?|passwords?)|passcodes?|codes?|código(?:\\s+de\\s+(?:verificación|seguridad))?|clave\\s+(?:de\\s+acceso|temporal|de\\s+seguridad)|PIN)';
  const label = `(?:${codeLabel}|verification|one[ -]time)`;
  const token = '((?=[A-Z0-9]{0,9}[0-9])[A-Z0-9]{4,10})';
  const paragraph = '(?:[^0-9:\\r\\n]|\\r?\\n(?![ \\t]*\\r?\\n)){0,250}';
  const sentence = '(?:[^0-9:.!?\\r\\n]|\\r?\\n(?![ \\t]*\\r?\\n)){0,250}';
  const accountNumber = /\b(?:account\s*(?:number|id\b|#)|n[uú]mero\s+de\s+cuenta|cuenta\s*(?:n[°ºo]\.?|#|id\b))/i;
  const field = '(?:\\b(?:total|subtotal|fecha|date|monto|amount|importe|orden|order|rut|teléfono|phone|saldo|balance|referencia|reference|factura|invoice|precio|price)\\b|\\bN[°º])';
  // A field starts its own line or follows punctuation/a field separator; words
  // such as "order" inside the code's explanatory clause are not field labels.
  const fieldContext = new RegExp(`(?:^|[\\r\\n.;!?|]|[ \\t]{2,})[ \\t]*${field}[^\\r\\n:]*:`, 'i');
  // Close adjacency plus at least one digit excludes ordinary words and account
  // numbers/phone numbers/prices without a verification code label.
  const patterns = [
    [new RegExp(`\\b${label}\\b([^0-9]{0,60}?)${token}\\b`, 'gi'), false],
    // The explanation stays in its paragraph until the colon. Blank lines
    // after the colon are allowed before a code alone on its line.
    [new RegExp(`\\b${label}\\b(${paragraph}:[ \\t]*\\r?\\n\\s*)${token}[ \\t]*(?=\\r?$)`, 'gim'), false, true],
    // Letter-only tokens need a code-specific label in the colon's sentence;
    // a later welcome/signature sentence must not become a code candidate.
    [new RegExp(`\\b${codeLabel}\\b(${sentence}:[ \\t]*\\r?\\n\\s*)([A-Z]{4,10})[ \\t]*(?=\\r?$)`, 'gim'), false, true],
    [new RegExp(`\\b${token}\\s+(?:is your|es tu)\\s+((?:[a-z]+[ \\t]+){0,3})${label}\\b`, 'gi'), true],
  ];
  if (sender?.domain === 'sii.cl') {
    const intro = '[Tt]u código para validar el correo electrónico que has informado en el sitio web es'.replaceAll(' ', '\\s+');
    const contactCode = '((?=[A-Z]*\\d)(?=\\d*[A-Z])[A-Z0-9]{15})';
    patterns.push([new RegExp(`\\b${intro}(\\s*:\\s*)${contactCode}[^\\S\\r\\n]*(?=\\r?$)`, 'gm'), false, true]);
  }
  for (const [re, tokenFirst, layout = false] of patterns) {
    for (const match of prose.matchAll(re)) {
      const code = match[tokenFirst ? 1 : 2];
      const gap = match[tokenFirst ? 2 : 1];
      const before = prose.slice(Math.max(0, match.index - 20), match.index);
      const after = prose.slice(match.index + match[0].length);
      if (accountNumber.test(gap) || accountNumber.test(before) || fieldContext.test(gap) ||
          /\b(?:phone|price|year|customer|reference|amount|monto|importe|teléfono|precio)\b/i.test(gap) || /[$£€+]/.test(gap) ||
          (tokenFirst && (/^\s*account\s*$/i.test(gap) || /\bproduct\b/i.test(gap) ||
            /(?:\b(?:account(?:\s*(?:number|id|#))?|phone|price|year|customer|reference)\s*[:#]?\s*|[$£€+.,/-])$/i.test(before))) ||
          /\b(?:phone|product)\s*$/i.test(before) ||
          (/\baccount\s*$/i.test(before) && /^(?:codes?|passcodes?|PIN)\b/i.test(match[0])) ||
          /^[-.,/]\s*\d|^\s+\d{2,}|^\s*(?:USD|EUR|CLP|GBP)\b/i.test(after)) continue;
      if ((!/\d/.test(code) && (!layout || !/^[A-Z]{4,10}$/.test(code) || NON_CODE_WORDS.has(code))) ||
          /^(?:19|20)\d{2}$/.test(code)) continue;
      codes.add(code); secrets.add(code);
      // A list of alternatives under one code label is ambiguous too.
      const layoutToken = code.length === 15 ? '([A-Z0-9]{15}|[A-Z0-9]{4,10})' : '([A-Z0-9]{4,10})';
      const alternative = after.match(new RegExp(`^\\s*(?:,|or\\b|and\\b|o\\b|y\\b|/)\\s*${layout ? layoutToken : token}\\b`, 'i'));
      if (alternative && (/\d/.test(alternative[1]) || (layout && /^[A-Z]{4,10}$/.test(alternative[1]) &&
          !NON_CODE_WORDS.has(alternative[1]) && /^[ \t]*(?:\r?\n|$)/.test(after.slice(alternative[0].length))))) {
        codes.add(alternative[1]); secrets.add(alternative[1]);
      }
    }
  }
  const links = new Set(), siteLinks = new Set();
  let foreign = false, linkTransaction = false;
  for (const match of text.matchAll(/https?:\/\/[^\s<>"']+/gi)) {
    const value = match[0].replace(/[).,;]+$/, '').replaceAll('&amp;', '&');
    const nearby = text.slice(Math.max(0, match.index - 150), match.index + match[0].length + 100);
    let url;
    try { url = new URL(value); } catch { continue; }
    if (!/(?:verif|confirm|authenticat|magic|one[-_]?time)/i.test(url.pathname + url.search) ||
        !/(?:verif|confirm|sign[ -]?in|log[ -]?in)/i.test(nearby)) continue;
    secrets.add(value);
    let address = url.pathname + url.search;
    try { address = decodeURIComponent(address); } catch { /* keep encoded */ }
    if (TRANSACTION.test(address.replace(/[-_/?&=.+]+/g, ' '))) linkTransaction = true;
    // A link on the tab's own site brand is never foreign, even with another sender.
    const linkBrand = await brand(url.hostname);
    if (url.protocol !== 'https:' || url.username || url.password) foreign = true;
    else if (matchesSite(linkBrand)) siteLinks.add(value);
    else if (matchesExpectedBrand(linkBrand)) links.add(value);
    else foreign = true;
  }
  // A direct site link supersedes sender-brand links (click trackers).
  if (siteLinks.size) { links.clear(); for (const value of siteLinks) links.add(value); }
  // Informational classification for inspectSignInEmail; acquisition accepts
  // verification codes and links regardless of the task's wording.
  const signIn = !TRANSACTION.test(subject) &&
    (!links.size || (SIGN_IN.test(text) && !TRANSACTION.test(text) && !linkTransaction));
  return { codes, links, foreign, signIn };
}

async function scan(call, opts, secrets, error, inspection = false) {
  const expectedBrand = opts.senderIdentity ?? opts.identity;
  const aliases = opts.senderIdentity ? [] : SENDER_ALIASES[opts.identity.domain] ?? [];
  const matchesExpectedBrand = identity => sameBrand(expectedBrand, identity) || aliases.includes(identity?.domain);
  const matchesSite = identity => sameBrand(opts.identity, identity);
  const senders = [`from:${expectedBrand.label}`, ...aliases.map(domain => `from:${domain}`)];
  const query = `${senders.length === 1 ? senders[0] : `{${senders.join(' ')}}`} ${inspection ? 'newer_than:30d' : `after:${Math.floor(Math.max(opts.since - 30000, Date.now() - 900000) / 1000)}`}`;
  const result = await call('search', { account: opts.account, query, max: 100 });
  if (!Array.isArray(result.threads) || !Array.isArray(result.errors) || result.errors.length) throw error('upstream_error');
  if (result.threads.length >= 100) throw error('ambiguous');
  const found = [], seen = new Set();
  let noCodeFound = false, diagnosticAuthenticationFailed = false;
  for (const thread of result.threads) {
    const detail = await call('readThread', { account: opts.account, threadId: thread.threadId });
    if (!Array.isArray(detail.messages)) throw error('upstream_error');
    for (const message of detail.messages) {
      if (seen.has(message.messageId)) continue;
      seen.add(message.messageId);
      if (seen.size > 200) throw error('ambiguous');
      const meta = await call('api.users.gmailUsersMessagesGet', { accountId: opts.accountId, input: {
        path: { userId: 'me', id: message.messageId }, query: { format: 'metadata', metadataHeaders: ['From', 'Authentication-Results'] },
      } });
      const received = Number(meta.internalDate);
      if (!Number.isFinite(received)) throw error('upstream_error');
      // Gmail often stamps whole seconds, and the send can race the recorded since.
      if (!inspection && (received < opts.since - SINCE_SKEW_MS || received < Date.now() - 900000 || received > Date.now() + 30000)) continue;
      const senderDomain = senderOf(meta);
      const sender = await brand(senderDomain ?? '');
      const parsed = await extract(message, { sender, matchesSite, matchesExpectedBrand }, secrets);
      const matchesBrand = matchesExpectedBrand(sender);
      const hasMaterial = parsed.codes.size || parsed.links.size || parsed.foreign;
      if (!hasMaterial && !matchesBrand) continue;
      const dkim = await dkimStatus(meta, senderDomain);
      // Prefer filling a code: opening a verification link can act on its own.
      // Foreign links remain fatal even when the requested kind ignores links.
      const chosenKind = opts.kind ?? (parsed.codes.size ? 'code' : 'link');
      const chosenValues = chosenKind === 'code' ? parsed.codes : parsed.links;
      const info = Object.freeze({ senderDomain, receivedAt: new Date(received).toISOString(), account: opts.account,
        kind: chosenValues.size === 1 && parsed.codes.size <= 1 ? chosenKind : null, dkim,
        ...(opts.approved ? { approved: true } : {}) });
      if (inspection) { found.push(Object.freeze({ ...info, matchesBrand, signIn: parsed.signIn, codeCount: parsed.codes.size, linkCount: parsed.links.size, foreignLink: parsed.foreign })); continue; }
      // Only authenticated brand mail can establish a parsing gap; it remains
      // diagnostic evidence rather than a fill candidate.
      if (!hasMaterial) {
        if (dkim === 'fail') diagnosticAuthenticationFailed = true;
        else noCodeFound = true;
        continue;
      }
      const errorCode = !matchesBrand || parsed.foreign ? 'sender_mismatch'
        : dkim === 'fail' ? 'authentication_failed'
        : parsed.codes.size > 1 || chosenValues.size > 1 ? 'ambiguous' : null;
      if (!errorCode && !chosenValues.size) { noCodeFound = true; continue; }
      found.push({ info, received, errorCode, value: [...chosenValues][0] });
    }
  }
  if (!inspection) {
    // Rank by Gmail's receipt time before validating the chosen candidate.
    // Never skip a newer invalid candidate in favour of an older valid one.
    found.sort((a, b) => b.received - a.received);
    if (found[0]?.errorCode) throw error(found[0].errorCode);
    if (found.length > 1 && found[0].received === found[1].received) throw error('ambiguous');
    if (found.length) found.splice(1);
    else if (diagnosticAuthenticationFailed) throw error('authentication_failed');
  }
  return { found, noCodeFound };
}

/** Read-only diagnostics: returns counts and safe metadata, never a usable code/link.
 * Deliberately inspects historical mail; it cannot return a fill/navigation handle.
 */
export async function inspectSignInEmail(options) {
  const b = boundary();
  return b.guard(async () => {
    const opts = await optionsFor(options, b.error, true);
    const call = await createExecutor(b.secrets, b.error, { app: opts.app, isError: b.isError });
    return Object.freeze((await scan(call, opts, b.secrets, b.error, true)).found);
  });
}

export async function waitForEmailCode(options) {
  const b = boundary();
  return b.guard(async () => {
    if (typeof options?.approved === 'string') b.secrets.add(options.approved);
    const opts = await optionsFor(options, b.error);
    const identity = tabIdentity(opts.tab);
    lastEmailCode();
    if (recentEmail && recentEmail.host !== opts.host) recentEmail = null;
    if (sameTab(recentEmail, opts.tab, identity) && recentEmail.host === opts.host &&
        recentEmail.app === opts.app && recentEmail.accountId === opts.accountId &&
        recentEmail.account === opts.account && recentEmail.since === opts.since &&
        recentEmail.approved === opts.approved && recentEmail.sender === opts.senderIdentity?.host &&
        recentEmail.kind === opts.kind) return recentEmail.handle;
    const deadline = performance.now() + opts.timeoutMs;
    let noCodeFound = false;
    const waitError = () => b.error(noCodeFound ? 'no_code_found' : 'no_email');
    const transport = await createExecutor(b.secrets, b.error, { app: opts.app, isError: b.isError });
    const call = async (tool, input) => {
      const remaining = opts.timeoutMs === 0 ? 30000 : deadline - performance.now();
      if (remaining <= 0) throw waitError();
      try { return await transport(tool, input, { timeoutMs: remaining }); }
      catch (caught) {
        // A request bounded by the polling deadline exhausted the email wait,
        // not necessarily Executor's normal 30-second transport allowance.
        if (b.isError(caught) && caught.code === 'executor_unreachable' &&
            opts.timeoutMs !== 0 && performance.now() >= deadline) throw waitError();
        throw caught;
      }
    };
    let selected;
    do {
      const result = await scan(call, opts, b.secrets, b.error);
      const { found } = result;
      noCodeFound ||= result.noCodeFound;
      if (found.length > 1) throw b.error('ambiguous');
      if (found.length === 1) { selected = found[0]; break; }
      if (performance.now() >= deadline) throw waitError();
      await delay(Math.min(5000, Math.max(0, deadline - performance.now())));
    } while (true);
    const expiresAt = Date.now() + HANDLE_TTL;
    let invalidated = false;
    const fillGuard = action => b.guard(async () => {
      try {
        if (invalidated || Date.now() >= expiresAt) throw b.error('no_email');
        return await action();
      } catch (caught) {
        // bad_target types nothing, so the same handle may fill again.
        if (b.isError(caught) && caught.code === 'bad_target') throw caught;
        invalidated = true;
        if (recentEmail?.handle === handle) recentEmail = null;
        throw caught;
      }
    });
    const checkTab = async tab => {
      let url;
      try { url = new URL(await tab.url()); } catch { throw b.error('host_mismatch'); }
      if (url.protocol !== 'https:' || url.hostname !== opts.host || url.username || url.password) throw b.error('host_mismatch');
      if (Date.parse(selected.info.receivedAt) < Date.now() - 900000) throw b.error('no_email');
    };
    const browserError = caught => {
      let text = '';
      try { text = `${caught?.name ?? ''} ${caught?.code ?? ''} ${caught?.message ?? ''}`; } catch { /* omit hostile errors */ }
      return b.error(/permission|not allowed|denied|blocked|refus|forbidden|policy|unauthori[sz]ed/i.test(text) ? 'browser_refused' : 'fill_failed');
    };
    const handle = Object.create(null);
    Object.defineProperties(handle, {
      info: { value: selected.info },
      fill: { value: target => fillGuard(async () => {
        if (selected.info.kind !== 'code' || !opts.tab) throw b.error('bad_target');
        await checkTab(opts.tab);
        // Types with key events by default, checking the tab before each step; see type-fill.mjs.
        const write = codeWriter(opts.tab, target, { check: () => checkTab(opts.tab) });
        if (!write) throw b.error('bad_target');
        try { await write(selected.value); }
        catch (caught) {
          if (b.isError(caught)) throw caught;
          let refused = false, mismatch = false;
          try { refused = caught instanceof TypingRefused; mismatch = caught instanceof BoxCountMismatch; } catch { /* hostile prototype */ }
          throw refused ? b.error('control_characters') : mismatch ? b.error('bad_target') : browserError(caught);
        }
        return { filled: true, verified: false };
      }) },
      openLink: { value: tab => fillGuard(async () => {
        if (selected.info.kind !== 'link' || typeof tab?.goto !== 'function') throw b.error('bad_target');
        await checkTab(tab);
        try { await tab.goto(selected.value); } catch (caught) { throw browserError(caught); }
        return { opened: true };
      }) },
      toJSON: { value: () => ({}) },
      [Symbol.toPrimitive]: { value: () => '[EmailCode]' },
      [inspect.custom]: { value: () => '[EmailCode]' },
    });
    Object.freeze(handle);
    recentEmail = { handle, tab: opts.tab, tabIdentity: identity, host: opts.host,
      app: opts.app, accountId: opts.accountId, account: opts.account, since: opts.since, approved: opts.approved, sender: opts.senderIdentity?.host,
      kind: opts.kind, expiresAt };
    return handle;
  });
}
