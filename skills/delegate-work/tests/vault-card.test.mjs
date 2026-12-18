import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { inspect } from 'node:util';
import { openVaultCard, VaultCardError, parseExpiry, formatExpiry, matchOption, EXPIRY_FORMATS } from '../scripts/vault-card.mjs';

const TOKEN = 'fake-service-account-token';
const NUMBER = '4111111111114242';
const CVV = '987';
const ITEM = 'eeeeeeeeeeeeeeeeeeeeeeeeee';
const TITLE = 'Test Visa';
const PAGE = 'https://business.example.com/billing/add?x=1';
const STRIPE = 'https://js.stripe.example';

const cardItem = (overrides = {}) => ({ id: ITEM, title: TITLE, category: 'CREDIT_CARD', fields: [
  { id: 'notesPlain', type: 'STRING', purpose: 'NOTES', label: 'notesPlain', value: '' },
  { id: 'cardholder', type: 'STRING', label: 'cardholder name', value: 'Test Holder' },
  { id: 'type', type: 'CREDIT_CARD_TYPE', label: 'type', value: 'Visa' },
  { id: 'ccnum', type: 'CREDIT_CARD_NUMBER', label: 'number', value: '4111 1111 1111 4242' },
  { id: 'cvv', type: 'CONCEALED', label: 'verification number', value: CVV },
  { id: 'expiry', type: 'MONTH_YEAR', label: 'expiry date', value: '202803' },
  { id: 'zip', section: { id: 'billing' }, type: 'STRING', label: 'Billing ZIP', value: '94103' },
], ...overrides });

async function fixture(t, { item = cardItem(), list = [{ id: ITEM, title: TITLE, category: 'CREDIT_CARD' }] } = {}) {
  const dir = await mkdtemp(join(tmpdir(), 'vault-card-test-'));
  const tokenFile = join(dir, 'token');
  await writeFile(tokenFile, TOKEN + '\n', { mode: 0o600 });
  t.after(() => rm(dir, { recursive: true, force: true }));
  const calls = [];
  let url = PAGE, handler;
  const defaults = argv => {
    if (argv[1] === 'list') return JSON.stringify(list);
    if (argv[1] === 'get') return JSON.stringify(item);
    throw new Error('Unexpected fake op command');
  };
  const runOp = async (file, argv, config, input) => {
    calls.push({ file, argv, config, input });
    return handler ? handler(argv, () => defaults(argv)) : defaults(argv);
  };
  const tab = { id: 'tab-1', url: async () => url };
  const writerOptions = { pace: async () => 0, mouse: { moveTo: async () => null } };
  return { calls, tab, deps: { tokenFile, runOp, writerOptions },
    setUrl(value) { url = value; }, setHandler(value) { handler = value; } };
}

// A card field like Stripe's: it keeps digits only and reformats as you type.
function cardField({ origin = STRIPE, protocol = 'https:', reformat = value => value, tagName = 'INPUT', options } = {}) {
  let raw = '';
  const calls = [];
  const element = () => ({ tagName, type: 'text', value: tagName === 'SELECT' ? raw : reformat(raw),
    ownerDocument: { location: { protocol, origin, href: `${origin}/elements` }, defaultView: { origin } },
    options: options?.map(([value, text]) => ({ value, text })) });
  return {
    calls,
    get typed() { return raw; },
    async fill(text) { calls.push(['fill', text.length]); raw = text; },
    async press(key) { calls.push(['press', key]); if (key === 'Backspace') raw = ''; },
    async pressSequentially(text) { calls.push(['pressSequentially', text.length]); raw += text; },
    async selectOption(value) { calls.push(['selectOption', value]); raw = value; },
    evaluate: async (fn, arg) => fn(element(), arg),
  };
}

function assertClean(text) {
  for (const secret of [NUMBER, '4111 1111 1111 4242', TOKEN]) assert.ok(!text.includes(secret), 'secret leaked');
  assert.ok(!new RegExp(`\\b${CVV}\\b`).test(text), 'CVV leaked');
}

async function rejectsCode(action, code) {
  let thrown;
  await assert.rejects(action, error => { thrown = error; return true; });
  assert.ok(thrown instanceof VaultCardError, String(thrown));
  assert.equal(thrown.code, code);
  for (const text of [String(thrown), thrown.stack, inspect(thrown), JSON.stringify(thrown)]) assertClean(text);
  return thrown;
}

test('info shows last4, expiry, cardholder and brand, never the number or CVV', async t => {
  const f = await fixture(t);
  const card = await openVaultCard({ tab: f.tab, title: TITLE }, f.deps);
  assert.deepEqual(card.info, { itemId: ITEM, title: TITLE, last4: '4242', expiryMonth: 3, expiryYear: 2028,
    cardholder: 'Test Holder', brand: 'Visa' });
  for (const text of [JSON.stringify(card), inspect(card), String(card), JSON.stringify(card.info)]) assertClean(text);
  assert.deepEqual(f.calls.map(call => call.argv), [
    ['item', 'list', '--vault', 'Agents', '--categories', 'Credit Card', '--format', 'json'],
    ['item', 'get', ITEM, '--vault', 'Agents', '--reveal', '--format', 'json']]);
  for (const call of f.calls) { assert.equal(call.config.shell, false); assert.equal(call.config.env.OP_SERVICE_ACCOUNT_TOKEN, TOKEN); }
  // By item ID, no list.
  const g = await fixture(t);
  assert.equal((await openVaultCard({ tab: g.tab, itemId: ITEM }, g.deps)).info.last4, '4242');
  assert.deepEqual(g.calls.map(call => call.argv[1]), ['get']);
});

test('fills type the number, CVC, name and postal code into an iframe field and verify without returning values', async t => {
  const f = await fixture(t);
  const card = await openVaultCard({ tab: f.tab, title: TITLE }, f.deps);
  const spaced = value => value.replace(/(\d{4})(?=\d)/g, '$1 ');
  const number = cardField({ reformat: spaced });
  const result = await card.fillNumber(number);
  assert.deepEqual(result, { filled: true, verified: true });
  assert.equal(number.typed, NUMBER);
  // Cleared with keys, then typed key by key (pressSequentially), not injected.
  assert.deepEqual(number.calls, [['press', 'ControlOrMeta+a'], ['press', 'Backspace'], ['pressSequentially', 16]]);
  const cvc = cardField();
  assert.deepEqual(await card.fillCvc(cvc), { filled: true, verified: true });
  assert.equal(cvc.typed, CVV);
  const name = cardField({ origin: 'https://business.example.com' });
  assert.deepEqual(await card.fillName(name), { filled: true, verified: true });
  assert.equal(name.typed, 'Test Holder');
  const zip = cardField();
  assert.deepEqual(await card.fillPostalCode(zip), { filled: true, verified: true });
  assert.equal(zip.typed, '94103');
  for (const text of [JSON.stringify(result), inspect(result)]) assertClean(text);
  for (const call of f.calls) for (const arg of call.argv) assertClean(arg);
  // Every fill reads the card again from op.
  assert.equal(f.calls.filter(call => call.argv[1] === 'get').length, 5);
  // agent-chrome's fill target (no pressSequentially) types by itself: one fill with the value.
  const own = cardField();
  delete own.pressSequentially;
  await rejectsCode(card.fillNumber(own), 'bad_target');
  own.typesItself = true;
  assert.deepEqual(await card.fillNumber(own), { filled: true, verified: true });
  assert.deepEqual(own.calls, [['fill', 16]]);
});

test('expiry formats: typed text per format, masked fields, separate fields and selects', async t => {
  assert.deepEqual(parseExpiry('202803'), { month: 3, year: 2028 });
  assert.deepEqual(parseExpiry('03/2028'), { month: 3, year: 2028 });
  assert.deepEqual(parseExpiry('3/28'), { month: 3, year: 2028 });
  assert.deepEqual(parseExpiry('2028-03'), { month: 3, year: 2028 });
  for (const bad of ['', '13/28', '0328', 'soon', undefined]) assert.equal(parseExpiry(bad), null);
  const expiry = { month: 3, year: 2028 };
  assert.deepEqual(Object.fromEntries(EXPIRY_FORMATS.map(format => [format, formatExpiry(format, expiry)])), {
    'MM/YY': '03/28', 'MM / YY': '03 / 28', MMYY: '0328', 'MM/YYYY': '03/2028', 'MM / YYYY': '03 / 2028',
    MMYYYY: '032028', 'MM-YY': '03-28', MM: '03', YY: '28', YYYY: '2028' });
  assert.equal(formatExpiry('M/Y', expiry), null);

  const f = await fixture(t);
  const card = await openVaultCard({ tab: f.tab, title: TITLE }, f.deps);
  const plain = cardField();
  assert.deepEqual(await card.fillExpiry(plain), { filled: true, verified: true });
  assert.equal(plain.typed, '03/28');
  // Stripe-like mask: digits typed, " / " inserted by the field; still verified by digits.
  const masked = cardField({ reformat: value => value.replace(/\D/g, '').replace(/^(\d{2})(\d)/, '$1 / $2') });
  assert.deepEqual(await card.fillExpiry(masked, { format: 'MMYY' }), { filled: true, verified: true });
  assert.equal(masked.typed, '0328');
  const month = cardField(), year = cardField();
  await card.fillExpiry(month, { format: 'MM' });
  await card.fillExpiry(year, { format: 'YYYY' });
  assert.deepEqual([month.typed, year.typed], ['03', '2028']);
  // A field that drops the year's digits reads back unverified, not as a value.
  const short = cardField({ reformat: value => value.slice(0, 2) });
  assert.deepEqual(await card.fillExpiry(short), { filled: true, verified: false, fieldChangedValue: true });

  const monthSelect = cardField({ tagName: 'SELECT', options: [['', 'Month'], ['1', '01 - Jan'], ['3', '03 - Mar'], ['12', '12 - Dec']] });
  assert.deepEqual(await card.fillExpiry(monthSelect, { format: 'MM' }), { filled: true, verified: true });
  assert.deepEqual(monthSelect.calls, [['selectOption', '3']]);
  const yearSelect = cardField({ tagName: 'SELECT', options: [['27', '2027'], ['28', '2028']] });
  await card.fillExpiry(yearSelect, { format: 'YYYY' });
  assert.deepEqual(yearSelect.calls, [['selectOption', '28']]);
  assert.equal(matchOption([['a', 'March'], ['b', 'May']], 'MM', expiry), 'a');
  assert.equal(matchOption([['m', 'Marzo'], ['x', 'Mayo']], 'MM', expiry), 'm');
  await rejectsCode(() => card.fillExpiry(cardField({ tagName: 'SELECT', options: [['1', 'Jan']] }), { format: 'MM' }), 'no_option');
  await rejectsCode(() => card.fillExpiry(cardField({ tagName: 'SELECT', options: [['3', 'Mar']] }), { format: 'MM/YY' }), 'bad_format');
  await rejectsCode(() => card.fillExpiry(cardField(), { format: 'M/Y' }), 'bad_format');
});

test('refusals: bad input, non-HTTPS page, unknown or duplicate titles, non-card items, missing fields', async t => {
  const f = await fixture(t);
  for (const options of [{ tab: f.tab }, { tab: f.tab, title: TITLE, itemId: ITEM }, { tab: f.tab, itemId: 'short' },
    { tab: f.tab, title: 'a\nb' }, { tab: {}, title: TITLE }])
    await rejectsCode(() => openVaultCard(options, f.deps), 'bad_input');
  f.setUrl('http://business.example.com/billing');
  await rejectsCode(() => openVaultCard({ tab: f.tab, title: TITLE }, f.deps), 'not_https');
  assert.equal(f.calls.length, 0);
  f.setUrl(PAGE);
  await rejectsCode(() => openVaultCard({ tab: f.tab, title: 'Other card' }, f.deps), 'no_match');
  const dup = await fixture(t, { list: [{ id: ITEM, title: TITLE }, { id: 'ffffffffffffffffffffffffff', title: TITLE }] });
  await rejectsCode(() => openVaultCard({ tab: dup.tab, title: TITLE }, dup.deps), 'multiple_matches');
  const login = await fixture(t, { item: cardItem({ category: 'LOGIN' }) });
  await rejectsCode(() => openVaultCard({ tab: login.tab, itemId: ITEM }, login.deps), 'not_a_card');

  const bare = cardItem();
  bare.fields = bare.fields.filter(field => !['cardholder', 'zip', 'expiry'].includes(field.id));
  const g = await fixture(t, { item: bare });
  const card = await openVaultCard({ tab: g.tab, title: TITLE }, g.deps);
  assert.deepEqual(card.info, { itemId: ITEM, title: TITLE, last4: '4242', expiryMonth: null, expiryYear: null, brand: 'Visa' });
  for (const fill of [target => card.fillName(target), target => card.fillPostalCode(target), target => card.fillExpiry(target)]) {
    const field = cardField();
    await rejectsCode(() => fill(field), 'missing_field');
    assert.deepEqual(field.calls, []);
  }
  // Missing fields keep the handle usable.
  assert.equal((await card.fillNumber(cardField())).filled, true);

  // No tab: info only.
  const h = await fixture(t);
  const infoOnly = await openVaultCard({ title: TITLE }, h.deps);
  assert.equal(infoOnly.info.last4, '4242');
  await rejectsCode(() => infoOnly.fillNumber(cardField()), 'bad_input');
});

test('fills refuse AX targets, insecure frames and a moved tab, and treat a mid-typing move as uncertain', async t => {
  const f = await fixture(t);
  const card = await openVaultCard({ tab: f.tab, title: TITLE }, f.deps);
  for (const target of [{ ax: 3 }, [cardField()], { fill: async () => {} }, null])
    await rejectsCode(() => card.fillNumber(target), 'bad_target');
  const http = cardField({ protocol: 'http:', origin: 'http://pay.example' });
  await rejectsCode(() => card.fillNumber(http), 'insecure_frame');
  assert.deepEqual(http.calls, []);
  // An about:blank frame passes only when it inherits an HTTPS origin.
  const blank = cardField({ protocol: 'about:', origin: 'https://business.example.com' });
  assert.equal((await card.fillCvc(blank)).filled, true);
  const blankInsecure = cardField({ protocol: 'about:', origin: 'null' });
  await rejectsCode(() => card.fillCvc(blankInsecure), 'insecure_frame');

  f.setUrl('https://elsewhere.example/billing');
  const moved = cardField();
  await rejectsCode(() => card.fillNumber(moved), 'host_mismatch');
  assert.deepEqual(moved.calls, []);
  // host_mismatch invalidates the handle.
  f.setUrl(PAGE);
  await rejectsCode(() => card.fillNumber(cardField()), 'unavailable');

  const g = await fixture(t);
  const second = await openVaultCard({ tab: g.tab, title: TITLE }, g.deps);
  const field = cardField();
  const press = field.pressSequentially;
  field.pressSequentially = async text => { await press(text); g.setUrl('https://evil.example/'); };
  await rejectsCode(() => second.fillNumber(field), 'fill_uncertain');
  await rejectsCode(() => second.fillCvc(cardField()), 'unavailable');
});

test('browser and op errors never leak values, and concurrent fills are refused', async t => {
  const f = await fixture(t);
  const card = await openVaultCard({ tab: f.tab, title: TITLE }, f.deps);
  const refusing = cardField();
  refusing.pressSequentially = async text => { throw new Error(`Blocked by policy while typing ${text}`); };
  await rejectsCode(() => card.fillNumber(refusing), 'browser_refused');

  const g = await fixture(t);
  const second = await openVaultCard({ tab: g.tab, title: TITLE }, g.deps);
  g.setHandler(() => { throw new Error(`op failed for ${NUMBER} ${CVV}`); });
  await rejectsCode(() => second.fillNumber(cardField()), 'op_failed');
  g.setHandler(null);
  let release;
  const slow = cardField();
  const press = slow.pressSequentially;
  slow.pressSequentially = async text => { await new Promise(resolve => { release = resolve; }); await press(text); };
  const first = second.fillNumber(slow);
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  await rejectsCode(() => second.fillCvc(cardField()), 'busy');
  while (!release) await new Promise(resolve => setImmediate(resolve));
  release();
  assert.deepEqual(await first, { filled: true, verified: true });

  const h = await fixture(t);
  h.setHandler(() => { throw new Error(`token ${TOKEN}`); });
  await rejectsCode(() => openVaultCard({ tab: h.tab, title: TITLE }, h.deps), 'op_failed');
  const i = await fixture(t);
  await rejectsCode(() => openVaultCard({ tab: i.tab, title: TITLE }, { ...i.deps, tokenFile: '/nonexistent/token' }), 'no_token');
});

test('inside Terra\'s node_repl the card is never read: a snapshot of the filled form would print it', async t => {
  const f = await fixture(t);
  const saved = globalThis.nodeRepl;
  globalThis.nodeRepl = Object.freeze({ write: () => {} });
  t.after(() => { globalThis.nodeRepl = saved; });
  await rejectsCode(openVaultCard({ tab: f.tab, title: TITLE }, f.deps), 'use_agent_chrome');
  assert.deepEqual(f.calls, []);
});
