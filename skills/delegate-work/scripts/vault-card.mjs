/*
 * openVaultCard({ tab, title } | { tab, itemId }) opens a Credit Card item in
 * the 1Password Agents vault through op (service-account token, opCaller in
 * vault-save.mjs). info is { itemId, title, last4, expiryMonth, expiryYear,
 * cardholder?, brand? }: never the full number or the CVC.
 * Fills: fillNumber(target), fillExpiry(target, { format }), fillCvc(target),
 * fillName(target), fillPostalCode(target). Targets are tab.playwright
 * locators, also inside frameLocator(...) for Stripe or Adyen iframes, or
 * agent-chrome's fill targets (fill and evaluate, which type by themselves). Each
 * fill reads the card again from op, checks the tab is still on the HTTPS
 * origin it was opened on and the field's own frame is HTTPS, types with key
 * events and human pacing (type-fill.mjs), checks the tab again, and reads
 * back only lengths, digit counts and non-secret digits (last4, expiry).
 * Values never appear in results, errors or logs. Used by agent-chrome's
 * vault_card_fill, whose front hides filled values; it refuses inside Terra's
 * node_repl, where a snapshot of the filled form would print the number.
 */
import { inspect } from 'node:util';
import { opCaller } from './vault-save.mjs';
import { targetWriter, TypingRefused } from './type-fill.mjs';

const MESSAGES = Object.freeze({
  bad_input: 'Pass { tab, title } or { tab, itemId } (26-character item ID), with the tab on the HTTPS payment page. Fills need the tab.',
  not_https: 'The page is not HTTPS. Nothing was read.',
  no_match: 'No Credit Card item in Agents has that title. Check the title in the brief; report rather than picking another card.',
  multiple_matches: 'More than one Credit Card item in Agents has that title. Use { itemId } for the one the brief names, or report.',
  not_a_card: 'That item is not a Credit Card. Check the item ID.',
  missing_field: 'The card item has no usable value for this field (for example no cardholder, expiry or postal code). Nothing was typed. Use a value the brief gives, or report.',
  bad_target: 'Use a tab.playwright locator for the one card field (inside frameLocator(...) when the field is in an iframe). AX targets are not accepted for card fields.',
  bad_format: 'Use an expiry format from: MM/YY, MM / YY, MMYY, MM/YYYY, MM / YYYY, MMYYYY, MM-YY, MM, YY, YYYY. A select takes MM, YY or YYYY.',
  insecure_frame: 'The field\'s frame is not HTTPS. Nothing was typed; report it.',
  host_mismatch: 'The tab left the origin the card was opened on. Nothing was typed; snapshot again and reopen the card on the payment page.',
  no_option: 'The select has no option for this month or year. Nothing was selected; report it.',
  busy: 'Another fill on this handle is running. Await it before continuing.',
  no_token: 'Cannot read the Agents service-account token (regular file, mode 600). Nothing was read; report it.',
  op_missing: 'The op CLI is missing from PATH. Nothing was read; report it.',
  child_process_unavailable: 'This runtime cannot start op. Nothing was read; report it.',
  op_failed: 'The op command failed or returned an invalid result. Details omitted. Retry once, then report.',
  browser_refused: 'The browser refused to fill this field. Do not retry or work around the refusal; report it.',
  control_characters: 'The card value contains a control character, which typing would send as a key press. Nothing was typed; report it.',
  fill_failed: 'The browser could not fill the field, or it stayed empty. Details omitted. Snapshot again and retry once with a current target.',
  fill_uncertain: 'The page changed during the fill. A card value may have reached another page; stop and report it.',
  unavailable: 'Filling was invalidated after an earlier error. Stop and report the original result.',
  use_agent_chrome: 'Terra can\'t fill a card: a snapshot of the filled form would print the number, and its output can\'t be filtered. Nothing was read; report it so the card step runs through agent-chrome\'s vault_card_fill.',
  upstream_error: 'The card helper failed. Details omitted. Report it.',
});
export const VAULT_CARD_ERROR_CODES = Object.freeze(Object.keys(MESSAGES));
export class VaultCardError extends Error {
  constructor(code) {
    super(MESSAGES[code] ?? MESSAGES.upstream_error);
    this.name = 'VaultCardError';
    this.code = Object.hasOwn(MESSAGES, code) ? code : 'upstream_error';
  }
}

const ITEM_ID = /^[a-z0-9]{26}$/;
export const EXPIRY_FORMATS = Object.freeze(['MM/YY', 'MM / YY', 'MMYY', 'MM/YYYY', 'MM / YYYY', 'MMYYYY', 'MM-YY', 'MM', 'YY', 'YYYY']);
const SELECT_FORMATS = new Set(['MM', 'YY', 'YYYY']);
const MONTHS = ['jan|ene', 'feb', 'mar', 'apr|abr', 'may', 'jun', 'jul', 'aug|ago', 'sep|set', 'oct', 'nov', 'dec|dic'];

const https = value => {
  const url = new URL(value);
  if (url.protocol !== 'https:' || !url.hostname || url.username || url.password) throw null;
  return url;
};

// op's MONTH_YEAR value: accept YYYYMM, MM/YYYY, MM/YY and YYYY-MM.
export function parseExpiry(value) {
  if (typeof value !== 'string') return null;
  const text = value.trim();
  let month, year, match;
  if ((match = /^(\d{4})(\d{2})$/.exec(text))) [, year, month] = match;
  else if ((match = /^(\d{1,2})\s*\/\s*(\d{4}|\d{2})$/.exec(text))) [, month, year] = match;
  else if ((match = /^(\d{4})-(\d{1,2})$/.exec(text))) [, year, month] = match;
  else return null;
  month = Number(month);
  year = Number(year);
  if (year < 100) year += 2000;
  if (!(month >= 1 && month <= 12) || !(year >= 2000 && year <= 2099)) return null;
  return { month, year };
}

// The expiry text for a format, e.g. ('MM / YY', { month: 3, year: 2028 }) -> '03 / 28'.
export function formatExpiry(format, { month, year }) {
  if (!EXPIRY_FORMATS.includes(format)) return null;
  const mm = String(month).padStart(2, '0'), yyyy = String(year), yy = yyyy.slice(-2);
  return format.replace('YYYY', yyyy).replace('YY', yy).replace('MM', mm);
}

// Picks the select option for a month or year from [value, text] pairs, or null.
export function matchOption(options, format, { month, year }) {
  const fits = entry => {
    const text = String(entry ?? '').trim().toLowerCase();
    const number = /\d+/.exec(text);
    if (format === 'MM') {
      if (number) return Number(number[0]) === month;
      return new RegExp(`^(?:${MONTHS[month - 1]})`).test(text);
    }
    if (!number) return false;
    const n = Number(number[0]);
    return n === year || (number[0].length === 2 && n === year % 100);
  };
  const found = options.filter(([value, text]) => value !== '' && (fits(value) || fits(text)));
  const values = [...new Set(found.map(([value]) => value))];
  return values.length === 1 ? values[0] : null;
}

// Runs in the field's frame (locator.evaluate); self-contained. about:blank or
// srcdoc frames inherit their parent's origin.
export function readFrameSecurity(element) {
  const doc = element?.ownerDocument;
  const protocol = doc?.location?.protocol ?? null;
  let inherited = null;
  try { inherited = doc?.defaultView?.origin ?? null; } catch { /* unavailable in the plugin scope */ }
  const select = String(element?.tagName ?? '').toUpperCase() === 'SELECT'
    ? Array.from(element.options ?? [], option => [String(option.value), String(option.text)]) : null;
  return { protocol, inherited, select };
}

// Runs in the field's frame; reports only lengths and, when asked, up to
// `tail` trailing digits (last4 for the number, the expiry digits).
export function readBack(element, { tail = 0 } = {}) {
  const value = element?.value;
  if (typeof value !== 'string') return null;
  const digits = value.replace(/\D/g, '');
  return { redacted: value === '<redacted>', length: value.length, digits: digits.length,
    tail: tail > 0 ? digits.slice(-tail) : '' };
}

export async function openVaultCard(options = {}, dependencies = {}) {
  const owned = new WeakSet();
  const error = code => { const value = new VaultCardError(code); owned.add(value); return value; };
  const guard = async action => {
    try { return await action(); }
    catch (caught) { throw error(owned.has(caught) ? caught.code : 'upstream_error'); }
  };
  return guard(async () => {
    // A snapshot of a filled form in node_repl may expose the card number.
    if (globalThis.nodeRepl) throw error('use_agent_chrome');
    const { tab, title, itemId } = options ?? {};
    if ((title === undefined) === (itemId === undefined)) throw error('bad_input');
    if (title !== undefined && (typeof title !== 'string' || !title || title.length > 512 || /[\x00-\x1f\x7f]/.test(title))) throw error('bad_input');
    if (itemId !== undefined && (typeof itemId !== 'string' || !ITEM_ID.test(itemId))) throw error('bad_input');
    if (tab !== undefined && typeof tab?.url !== 'function') throw error('bad_input');
    let origin = null;
    if (tab !== undefined) { try { origin = https(await tab.url()).origin; } catch { throw error('not_https'); } }

    const call = await opCaller(error, dependencies);
    const parse = output => { try { return JSON.parse(output); } catch { throw error('op_failed'); } };
    let id = itemId;
    if (!id) {
      const cards = parse(await call(['item', 'list', '--vault', 'Agents', '--categories', 'Credit Card', '--format', 'json']));
      if (!Array.isArray(cards)) throw error('op_failed');
      const named = cards.filter(card => card?.title === title);
      if (!named.length) throw error('no_match');
      if (named.length > 1) throw error('multiple_matches');
      id = named[0].id;
      if (typeof id !== 'string' || !ITEM_ID.test(id)) throw error('op_failed');
    }
    // Reads the whole card; callers keep only what they need and drop the rest.
    const readCard = async () => {
      const item = parse(await call(['item', 'get', id, '--vault', 'Agents', '--reveal', '--format', 'json']));
      if (item?.id !== id || !Array.isArray(item.fields)) throw error('op_failed');
      if (item.category !== 'CREDIT_CARD') throw error('not_a_card');
      const field = (key, type) => {
        const found = item.fields.filter(entry => entry?.id === key);
        const chosen = found.length ? found : item.fields.filter(entry => type && entry?.type === type);
        return chosen.length === 1 && typeof chosen[0].value === 'string' && chosen[0].value.trim() ? chosen[0].value.trim() : null;
      };
      const postal = item.fields.filter(entry => typeof entry?.label === 'string' && /postal|zip|post ?code|c[oó]digo postal/i.test(entry.label) &&
        typeof entry.value === 'string' && entry.value.trim());
      const number = field('ccnum', 'CREDIT_CARD_NUMBER')?.replace(/[\s-]/g, '') ?? null;
      return { title: typeof item.title === 'string' ? item.title : '', number: number && /^\d{12,19}$/.test(number) ? number : null,
        cvc: field('cvv')?.replace(/\s/g, '') ?? null, expiry: parseExpiry(field('expiry', 'MONTH_YEAR')),
        cardholder: field('cardholder'), brand: field('type'), postal: postal.length === 1 ? postal[0].value.trim() : null };
    };
    let card = await readCard();
    const info = Object.freeze({ itemId: id, title: card.title, last4: card.number ? card.number.slice(-4) : null,
      expiryMonth: card.expiry?.month ?? null, expiryYear: card.expiry?.year ?? null,
      ...(card.cardholder ? { cardholder: card.cardholder } : {}), ...(card.brand ? { brand: card.brand } : {}) });
    card = undefined;

    const authorizedPage = async () => {
      try { if (https(await tab.url()).origin !== origin) throw null; } catch { throw error('host_mismatch'); }
    };
    let busy = false, invalidated = false;
    const writerOptions = dependencies.writerOptions ?? {};
    const isLocator = target => target && !Array.isArray(target) && !('ax' in target) &&
      typeof target.fill === 'function' && typeof target.evaluate === 'function' &&
      (typeof target.pressSequentially === 'function' || target.typesItself === true);
    const browserFailure = caught => {
      let text = '';
      try { text = `${caught?.name ?? ''} ${caught?.code ?? ''} ${caught?.message ?? ''}`; } catch { /* hostile getter */ }
      return error(/permission|not allowed|denied|blocked|refus|forbidden|policy|unauthori[sz]ed/i.test(text) ? 'browser_refused' : 'fill_failed');
    };
    // pick(card) returns the text to type, or { option } for a select; check(read) judges the read-back.
    const fill = (target, pick, { tail = 0, check, selectFormat = null } = {}) => guard(async () => {
      if (busy) throw error('busy');
      busy = true;
      let value;
      try {
        if (invalidated) throw error('unavailable');
        if (origin === null) throw error('bad_input');
        if (!isLocator(target)) throw error('bad_target');
        await authorizedPage();
        let frame;
        try { frame = await target.evaluate(readFrameSecurity); } catch { throw error('bad_target'); }
        const secure = frame?.protocol === 'https:' ||
          (frame?.protocol === 'about:' && typeof frame.inherited === 'string' && frame.inherited.startsWith('https://'));
        if (!secure) throw error('insecure_frame');
        const select = Array.isArray(frame.select) ? frame.select : null;
        if (select && (!selectFormat || typeof target.selectOption !== 'function')) throw error('bad_target');
        let current = await readCard();
        try { value = pick(current, select); } finally { current = undefined; }
        if (value === null || value === undefined) throw error(select ? 'no_option' : 'missing_field');
        await authorizedPage();
        let failure;
        try {
          if (select) await target.selectOption(value);
          else {
            const write = targetWriter(tab, target, { ...writerOptions, check: authorizedPage });
            if (!write) throw error('bad_target');
            await write(value);
          }
        } catch (caught) {
          let refused = false;
          try { refused = caught instanceof TypingRefused; } catch { /* hostile prototype */ }
          failure = owned.has(caught) ? caught : refused ? error('control_characters') : browserFailure(caught);
        }
        // A page that moved mid-typing (host_mismatch from the check) is uncertain too.
        try { await authorizedPage(); } catch { throw error('fill_uncertain'); }
        if (failure) throw failure;
        let read;
        try { read = await target.evaluate(readBack, { tail }); } catch { return { filled: true, verified: false }; }
        if (!read || !Number.isSafeInteger(read.length) || read.redacted) return { filled: true, verified: false };
        if (read.length === 0) throw error('fill_failed');
        const verified = select ? true : check(read, value) === true;
        return { filled: true, verified, ...(verified ? {} : { fieldChangedValue: true }) };
      } catch (caught) {
        if (!owned.has(caught) || !['fill_failed', 'bad_target', 'missing_field', 'no_option', 'bad_format', 'insecure_frame', 'op_failed'].includes(caught.code))
          invalidated = true;
        throw caught;
      } finally {
        value = undefined;
        busy = false;
      }
    });
    const digitsOf = value => value.replace(/\D/g, '');
    const fillNumber = target => fill(target, card => card.number,
      { tail: 4, check: (read, value) => read.digits === value.length && read.tail === value.slice(-4) });
    const fillCvc = target => fill(target, card => (card.cvc && /^\d{3,4}$/.test(card.cvc) ? card.cvc : null),
      { check: (read, value) => read.digits === value.length });
    const fillName = target => fill(target, card => card.cardholder, { check: (read, value) => read.length === value.length });
    const fillPostalCode = target => fill(target, card => card.postal, { check: (read, value) => read.length === value.length });
    const fillExpiry = (target, { format = 'MM/YY' } = {}) => {
      if (!EXPIRY_FORMATS.includes(format)) return guard(async () => { throw error('bad_format'); });
      return fill(target, (card, select) => {
        if (!card.expiry) throw error('missing_field');
        if (select) return SELECT_FORMATS.has(format) ? matchOption(select, format, card.expiry) : (() => { throw error('bad_format'); })();
        return formatExpiry(format, card.expiry);
      }, { tail: 6, selectFormat: SELECT_FORMATS.has(format) ? format : 'composite',
        check: (read, value) => read.tail === digitsOf(value) && read.digits === digitsOf(value).length });
    };
    const handle = Object.create(null);
    Object.defineProperties(handle, {
      info: { get: () => info }, fillNumber: { value: fillNumber }, fillExpiry: { value: fillExpiry },
      fillCvc: { value: fillCvc }, fillName: { value: fillName }, fillPostalCode: { value: fillPostalCode },
      toJSON: { value: () => info },
      [inspect.custom]: { value: () => `[VaultCard ${id}]` },
      [Symbol.toPrimitive]: { value: () => `[VaultCard ${id}]` },
    });
    return Object.freeze(handle);
  });
}
