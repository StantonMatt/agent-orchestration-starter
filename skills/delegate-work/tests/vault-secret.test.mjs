import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { inspect } from 'node:util';
import { saveSecretFromPage, VaultSecretError, VAULT_SECRET_ERROR_CODES } from '../scripts/vault-save.mjs';

const TOKEN = 'fake-service-account-token';
const SECRET = 'EAAfakeKeyValue1234567890kept-private';
const ITEM = 'cccccccccccccccccccccccccc';
const PAGE = 'https://developers.example.com/apps/42/keys?tab=new#created';
const TITLE = 'Example API key';

async function fixture(t, { element = { tagName: 'INPUT', type: 'text', value: `  ${SECRET}\n` }, existing = [] } = {}) {
  const dir = await mkdtemp(join(tmpdir(), 'vault-secret-test-'));
  const tokenFile = join(dir, 'token');
  await writeFile(tokenFile, TOKEN + '\n', { mode: 0o600 });
  t.after(() => rm(dir, { recursive: true, force: true }));
  const calls = [];
  const items = new Map(existing.map(item => [item.id, item]));
  let url = PAGE, count = 1, handler;
  const defaults = (argv, input) => {
    if (argv[1] === 'list') return JSON.stringify([...items.values()].map(({ id, title, category }) => ({ id, title, category })));
    if (argv[1] === 'create') {
      const template = JSON.parse(input);
      const item = { id: ITEM, ...template };
      items.set(ITEM, item);
      return JSON.stringify({ ...item, fields: item.fields.map(field => ({ ...field, value: field.type === 'CONCEALED' ? '' : field.value })) });
    }
    if (argv[1] === 'get') return JSON.stringify(items.get(argv[2]));
    throw new Error('Unexpected fake op command');
  };
  const runOp = async (file, argv, config, input) => {
    calls.push({ file, argv, config, input });
    return handler ? handler(argv, input, () => defaults(argv, input)) : defaults(argv, input);
  };
  const tab = { url: async () => url };
  const locator = { count: async () => count, evaluate: async fn => fn(element) };
  return { calls, items, tab, locator, deps: { tokenFile, runOp },
    setUrl(value) { url = value; }, setCount(value) { count = value; }, setHandler(value) { handler = value; } };
}

function assertClean(text) {
  assert.ok(!text.includes(SECRET), 'secret leaked');
  assert.ok(!text.includes(TOKEN), 'token leaked');
}

async function rejectsCode(action, code) {
  let thrown;
  await assert.rejects(action, error => { thrown = error; return true; });
  assert.ok(thrown instanceof VaultSecretError);
  assert.equal(thrown.code, code);
  for (const text of [String(thrown), thrown.stack, inspect(thrown), inspect(thrown, { showHidden: true }), JSON.stringify(thrown)]) assertClean(text);
  return thrown;
}

test('saves the shown value through stdin, verifies it and returns no value', async t => {
  const f = await fixture(t);
  const result = await saveSecretFromPage(f.tab, f.locator, { title: TITLE, notes: 'Created for the billing task' }, f.deps);
  assert.deepEqual(result, { itemId: ITEM, title: TITLE, field: 'credential', length: SECRET.length });
  assertClean(JSON.stringify(result)); assertClean(inspect(result));
  const create = f.calls.find(call => call.argv[1] === 'create');
  assert.deepEqual(create.argv, ['item', 'create', '-', '--vault', 'Agents', '--format', 'json']);
  const template = JSON.parse(create.input);
  assert.equal(template.category, 'API_CREDENTIAL');
  assert.equal(template.title, TITLE);
  // Only the HTTPS origin is saved: no path, query or fragment.
  assert.deepEqual(template.urls, [{ href: 'https://developers.example.com', primary: true }]);
  assert.deepEqual(template.fields[0], { id: 'credential', type: 'CONCEALED', label: 'credential', value: SECRET });
  assert.equal(template.fields[1].value, 'Created for the billing task');
  // The value reaches op only on stdin; never in any argv, and the token only in env.
  for (const call of f.calls) {
    assert.equal(call.file, fileURLToPath(new globalThis.URL('../../../bin/op', import.meta.url)));
    assert.equal(call.config.shell, false);
    assert.equal(call.config.env.OP_SERVICE_ACCOUNT_TOKEN, TOKEN);
    for (const arg of call.argv) assertClean(arg);
  }
  assert.deepEqual(f.calls.map(call => call.argv[1]), ['list', 'create', 'get']);
  assert.ok(f.calls.find(call => call.argv[1] === 'get').argv.includes('--reveal'));
});

test('reads text content when the element is not an input, and honours url and field', async t => {
  const f = await fixture(t, { element: { tagName: 'CODE', innerText: SECRET } });
  const result = await saveSecretFromPage(f.tab, f.locator, { title: TITLE, field: 'App secret', url: 'https://graph.example.com/v1/x?y' }, f.deps);
  assert.deepEqual(result, { itemId: ITEM, title: TITLE, field: 'App secret', length: SECRET.length });
  const template = JSON.parse(f.calls.find(call => call.argv[1] === 'create').input);
  assert.deepEqual(template.urls, [{ href: 'https://graph.example.com', primary: true }]);
  assert.deepEqual(template.fields, [{ id: 'appsecret', type: 'CONCEALED', label: 'App secret', value: SECRET }]);
});

test('onRead gets the trimmed value before op runs; a throwing onRead saves nothing', async t => {
  const f = await fixture(t);
  const seen = [];
  await saveSecretFromPage(f.tab, f.locator, { title: TITLE }, { ...f.deps, onRead: value => seen.push([value, f.calls.length]) });
  assert.deepEqual(seen, [[SECRET, 0]]);
  const g = await fixture(t);
  await rejectsCode(() => saveSecretFromPage(g.tab, g.locator, { title: TITLE }, { ...g.deps, onRead: () => { throw new Error(SECRET); } }), 'upstream_error');
  assert.equal(g.calls.length, 0);
});

test('refusals: bad input, non-HTTPS page, no element, several elements, hidden or empty values', async t => {
  const f = await fixture(t);
  for (const options of [{}, { title: '' }, { title: 'a\nb' }, { title: ' padded ' }, { title: TITLE, field: 'a/b' },
    { title: TITLE, field: 'username' }, { title: TITLE, url: 'http://example.com' }, { title: TITLE, notes: 'x\u0000' }])
    await rejectsCode(() => saveSecretFromPage(f.tab, f.locator, options, f.deps), 'bad_input');
  await rejectsCode(() => saveSecretFromPage(f.tab, {}, { title: TITLE }, f.deps), 'bad_target');
  f.setUrl('http://developers.example.com/keys');
  await rejectsCode(() => saveSecretFromPage(f.tab, f.locator, { title: TITLE }, f.deps), 'not_https');
  f.setUrl(PAGE);
  f.setCount(0);
  await rejectsCode(() => saveSecretFromPage(f.tab, f.locator, { title: TITLE }, f.deps), 'no_element');
  f.setCount(2);
  await rejectsCode(() => saveSecretFromPage(f.tab, f.locator, { title: TITLE }, f.deps), 'multiple_elements');
  assert.equal(f.calls.length, 0, 'nothing reached op');
  for (const element of [{ tagName: 'INPUT', type: 'password', value: SECRET }, { tagName: 'INPUT', type: 'text', value: '<redacted>' }, { tagName: 'CODE', textContent: '••••••••' }]) {
    const g = await fixture(t, { element });
    await rejectsCode(() => saveSecretFromPage(g.tab, g.locator, { title: TITLE }, g.deps), 'hidden_value');
    assert.equal(g.calls.length, 0);
  }
  const empty = await fixture(t, { element: { tagName: 'SPAN', textContent: '  \n' } });
  await rejectsCode(() => saveSecretFromPage(empty.tab, empty.locator, { title: TITLE }, empty.deps), 'empty_value');
  assert.equal(empty.calls.length, 0);
});

test('refuses a page that moved while reading, and an existing title, before creating anything', async t => {
  const f = await fixture(t);
  const evaluate = f.locator.evaluate;
  f.locator.evaluate = async fn => { const read = await evaluate(fn); f.setUrl('https://evil.example/'); return read; };
  await rejectsCode(() => saveSecretFromPage(f.tab, f.locator, { title: TITLE }, f.deps), 'page_changed');
  assert.equal(f.calls.length, 0);
  const g = await fixture(t, { existing: [{ id: 'dddddddddddddddddddddddddd', title: 'example api KEY', category: 'LOGIN' }] });
  await rejectsCode(() => saveSecretFromPage(g.tab, g.locator, { title: TITLE }, g.deps), 'title_exists');
  assert.deepEqual(g.calls.map(call => call.argv[1]), ['list']);
});

test('a failed create is never followed by a second create', async t => {
  const f = await fixture(t);
  f.setHandler((argv, input, next) => { if (argv[1] === 'create') throw new Error(`op said ${input}`); return next(); });
  await rejectsCode(() => saveSecretFromPage(f.tab, f.locator, { title: TITLE }, f.deps), 'op_failed');
  assert.equal(f.calls.filter(call => call.argv[1] === 'create').length, 1);
  for (const call of f.calls) for (const arg of call.argv) assertClean(arg);

  // A create that failed but landed is verified, never created twice.
  const g = await fixture(t);
  g.setHandler((argv, input, next) => { if (argv[1] === 'create') { next(); throw new Error('lost reply'); } return next(); });
  assert.equal((await saveSecretFromPage(g.tab, g.locator, { title: TITLE }, g.deps)).itemId, ITEM);
  assert.equal(g.calls.filter(call => call.argv[1] === 'create').length, 1);

});

test('a read-back that differs is verification_failed with the item ID, never the value', async t => {
  const f = await fixture(t);
  f.setHandler((argv, input, next) => {
    const output = next();
    if (argv[1] !== 'get') return output;
    const item = JSON.parse(output);
    item.fields[0].value = SECRET + 'x';
    return JSON.stringify(item);
  });
  const thrown = await rejectsCode(() => saveSecretFromPage(f.tab, f.locator, { title: TITLE }, f.deps), 'verification_failed');
  assert.equal(thrown.itemId, ITEM);
  const g = await fixture(t);
  g.setHandler((argv, input, next) => {
    const output = next();
    if (argv[1] !== 'get') return output;
    return JSON.stringify({ ...JSON.parse(output), urls: [{ href: 'https://other.example' }] });
  });
  await rejectsCode(() => saveSecretFromPage(g.tab, g.locator, { title: TITLE }, g.deps), 'verification_failed');
});

test('hostile upstream errors and a missing token never leak', async t => {
  const f = await fixture(t);
  f.locator.evaluate = async () => { throw new Error(SECRET); };
  await rejectsCode(() => saveSecretFromPage(f.tab, f.locator, { title: TITLE }, f.deps), 'no_element');
  const g = await fixture(t);
  await rejectsCode(() => saveSecretFromPage(g.tab, g.locator, { title: TITLE }, { ...g.deps, tokenFile: '/nonexistent/token' }), 'no_token');
  const h = await fixture(t);
  h.setHandler(() => { const caught = new Error('spawn op ENOENT'); caught.code = 'ENOENT'; throw caught; });
  await rejectsCode(() => saveSecretFromPage(h.tab, h.locator, { title: TITLE }, h.deps), 'op_missing');
  assert.ok(VAULT_SECRET_ERROR_CODES.includes('title_exists'));
});
