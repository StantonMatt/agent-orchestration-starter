import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdtemp, writeFile, rm, chmod, symlink } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { inspect } from 'node:util';
import { openVaultLogin, lastVaultLogin, VaultLoginError } from '../scripts/vault-login.mjs';
import * as vaultLogin from '../scripts/vault-login.mjs';
import { createVaultPassword } from '../scripts/vault-save.mjs';

const TOKEN = 'fake-executor-token-for-tests';
const PASSWORD = 'fake-password-keep-private';
const OTP = '813052';
const NEXT_OTP = '923161';
const SECRET_KEY = 'A3-FAKE00-FAKE00-FAKE0-FAKE0-FAKE0-FAKE0';
const COMPANY_ID = 'ID-123-TEST';
const ITEM = 'aaaaaaaaaaaaaaaaaaaaaaaaaa';
const OTHER_ITEM = 'bbbbbbbbbbbbbbbbbbbbbbbbbb';
const URL = 'https://example.com/sign-in?from=home';
const SETTINGS = { accountId: 'test-account', revision: 7, accessMode: 'auto' };
const MATCH = { itemId: ITEM, title: 'Agent test login', username: 'agent@example.com', matchedWebsite: 'https://example.com/' };

function locator({ throwFill = false, mismatch = false, empty = false, hidden = false, readBack = 'evaluate' } = {}) {
  const type = hidden ? 'password' : 'text';
  let value = '';
  const writes = [];
  const result = { writes, async fill(text) {
    writes.push(text);
    if (throwFill) throw new Error(`fill failed: ${text}`, { cause: new Error(`${TOKEN} ${text}`) });
    value = text;
  } };
  if (readBack === 'evaluate') result.evaluate = async fn => fn({ type, value: mismatch ? 'different' : empty ? '' : hidden && value ? '<redacted>' : value });
  if (readBack === 'inputValue') result.inputValue = async () => mismatch ? 'different' : empty ? '' : value;
  return result;
}

async function fixture(t, overrides = {}) {
  const dir = await mkdtemp(join(tmpdir(), 'vault-login-test-'));
  const tokenFile = join(dir, 'token');
  await writeFile(tokenFile, `${TOKEN}\n`, { mode: 0o600 });
  const requests = [];
  let handler = overrides.handler;
  const defaults = (tool, input) => {
    if (tool === 'getSettings') return { ...SETTINGS };
    if (tool === 'findLogins') return { logins: [{ ...MATCH }] };
    if (tool === 'getLogin') return { username: MATCH.username, password: PASSWORD, hasOneTimeCode: true };
    if (tool === 'getOneTimeCode') return { code: OTP, expiresInSeconds: 30 };
    if (tool === 'getSecretKey') return { secretKey: SECRET_KEY };
    if (tool === 'getLoginFields') return { fields: input.labels.map(label => ({ label, value: COMPANY_ID })) };
    throw new Error(`Unexpected test tool ${tool}`);
  };
  const server = createServer(async (req, res) => {
    try {
      let body = '';
      for await (const chunk of req) body += chunk;
      const request = { ...JSON.parse(body), path: req.url, authorization: req.headers.authorization };
      requests.push(request);
      const result = await handler?.(request, defaults, res) ?? defaults(request.tool, request.input);
      if (res.writableEnded) return;
      res.setHeader('Content-Type', 'application/json');
      res.end(JSON.stringify(result));
    } catch {
      res.statusCode = 500;
      res.end('{}');
    }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${server.address().port}`;
  const saved = {};
  for (const key of ['ALLOW_PASSWORD_ARGV', 'EXECUTOR_URL', 'EXECUTOR_ORG', 'EXECUTOR_LOGIN_APP', 'EXECUTOR_GOOGLE_ACCOUNT', 'EXECUTOR_TOKEN_FILE']) saved[key] = process.env[key];
  Object.assign(process.env, { EXECUTOR_URL: base, EXECUTOR_ORG: 'test-org',
    EXECUTOR_LOGIN_APP: 'app_test_login', EXECUTOR_GOOGLE_ACCOUNT: 'default@example.com', EXECUTOR_TOKEN_FILE: tokenFile });
  t.after(async () => {
    vaultLogin.forgetVaultLogin(ITEM);
    vaultLogin.forgetVaultLogin(OTHER_ITEM);
    for (const [key, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[key]; else process.env[key] = value;
    }
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
    await rm(dir, { recursive: true, force: true });
  });
  let url = URL;
  let urlReads = 0;
  const axWrites = [];
  const tab = {
    async url() { urlReads++; return url; },
    ax: {
      async setValue(index, value) { axWrites.push({ method: 'setValue', index, value }); },
      async typeText(index, value) { axWrites.push({ method: 'typeText', index, value }); },
      async pressKey(index, key) { axWrites.push({ method: 'pressKey', index, key }); },
    },
  };
  return {
    tab, requests, axWrites, tokenFile, dir, base,
    count: tool => requests.filter(request => request.tool === tool).length,
    setUrl(value) { url = value; }, urlReads: () => urlReads,
    setHandler(value) { handler = value; },
  };
}

const rejectsCode = (action, code) => assert.rejects(action, error => {
  assert.ok(error instanceof VaultLoginError);
  assert.equal(error.code, code);
  for (const text of [error.message, error.stack, inspect(error), JSON.stringify(error), String(error.cause)]) {
    for (const secret of [TOKEN, PASSWORD, OTP, NEXT_OTP, SECRET_KEY, COMPANY_ID]) assert.ok(!text.includes(secret));
  }
  assert.equal(error.cause, undefined);
  return true;
});

test('recovery survives a throwing caller cell with no second vault call or release', async t => {
  const f = await fixture(t);
  await assert.rejects(async () => {
    await openVaultLogin(f.tab);
    throw new Error('Later code in the caller cell failed');
  });
  const login = lastVaultLogin();
  assert.ok(login);
  const requests = f.requests.length, reads = f.urlReads();
  f.setUrl('https://example.com/next-step');
  assert.equal(await openVaultLogin(f.tab), login);
  assert.equal(await openVaultLogin(f.tab, { account: MATCH.username.toUpperCase() }), login);
  assert.equal(f.requests.length, requests);
  assert.equal(f.count('getLogin'), 1);
  assert.ok(f.urlReads() > reads);
  await login.fillPassword(locator());
});

test('recovery expires after ten minutes and an old handle cannot fill', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  const now = Date.now();
  t.mock.method(Date, 'now', () => now + 600001);
  assert.equal(lastVaultLogin(), null);
  await rejectsCode(login.fillPassword(locator()), 'unavailable');
  assert.notEqual(await openVaultLogin(f.tab), login);
  assert.equal(f.count('getLogin'), 2);
});

for (const browserId of [undefined, 'browser-a']) {
  test(`re-acquired logical tab reuses the vault handle (browser: ${browserId ?? 'unavailable'})`, async t => {
    const f = await fixture(t);
    Object.assign(f.tab, { id: `recovered-vault-tab-${browserId ?? 'no-browser'}`, browserId });
    const login = await openVaultLogin(f.tab);
    const requests = f.requests.length;
    const wrapper = { ...f.tab };
    assert.equal(await openVaultLogin(wrapper), login);
    assert.equal(await openVaultLogin(wrapper, { account: MATCH.username.toUpperCase() }), login);
    assert.equal(f.requests.length, requests);
    assert.equal(f.count('getLogin'), 1);
    await login.fillPassword(locator());
    f.setUrl('https://example.org/sign-in');
    f.setHandler(request => request.tool === 'findLogins' ? { logins: [] } : undefined);
    await rejectsCode(login.fillPassword(locator()), 'host_mismatch');
  });
}

test('logical tab recovery isolates tab ids, browsers, hosts and absent ids', async t => {
  const f = await fixture(t);
  Object.assign(f.tab, { id: 'isolated-vault-tab', browserId: 'browser-a' });
  let previous = await openVaultLogin(f.tab);
  for (const wrapper of [
    { ...f.tab, id: 'other-vault-tab' },
    { ...f.tab, id: 'other-vault-tab', browserId: 'browser-b' },
    { ...f.tab, id: 'other-vault-tab', browserId: 'browser-b', url: async () => 'https://example.org/sign-in' },
    { ...f.tab, id: undefined },
    { ...f.tab, id: undefined },
  ]) {
    const next = await openVaultLogin(wrapper);
    assert.notEqual(next, previous);
    previous = next;
  }
  assert.equal(f.count('getLogin'), 6);
});

test('different host or chosen item starts a new flow', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  f.setUrl('https://example.org/sign-in');
  const next = await openVaultLogin(f.tab);
  assert.notEqual(next, login);
  assert.equal(lastVaultLogin(), next);
  f.setHandler(request => request.tool === 'findLogins' ? { logins: [SECOND] } : undefined);
  assert.notEqual(await openVaultLogin(f.tab, { account: SECOND.title }), next);
  assert.equal(f.count('getLogin'), 3);
});

test('terminal fill failure clears recovery but a stale target preserves it', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  await rejectsCode(login.fillPassword(locator({ empty: true })), 'fill_failed');
  assert.equal(lastVaultLogin(), login);
  await rejectsCode(login.fillPassword({ fill: async () => { throw new Error('Permission denied'); } }), 'browser_refused');
  assert.equal(lastVaultLogin(), null);
  await rejectsCode(login.fillPassword(locator()), 'unavailable');
});

test('cached item still verifies a requested account when match metadata omits username', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? { logins: [{ ...MATCH, username: undefined }] } : undefined });
  f.tab.id = 'account-check-vault-tab';
  await openVaultLogin(f.tab);
  await rejectsCode(openVaultLogin({ ...f.tab }, { account: 'wrong@example.com' }), 'account_mismatch');
  assert.equal(f.count('getLogin'), 1);
});

test('hostile upstream code cannot masquerade as a recoverable fill error', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  f.tab.url = async () => { throw { get code() { throw new Error(PASSWORD); } }; };
  await rejectsCode(login.fillPassword(locator()), 'upstream_error');
  assert.equal(lastVaultLogin(), null);
});

test('locator happy path, exact tab URL, settings binding, deferred OTP and read-back', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  assert.deepEqual(login.info, { title: MATCH.title, username: MATCH.username, host: 'example.com', hasOneTimeCode: true });
  assert.deepEqual(f.requests.map(request => request.tool), ['getSettings', 'findLogins', 'getLogin']);
  assert.equal(f.requests[1].input.url, URL);
  assert.deepEqual(f.requests[2].input, { itemId: ITEM, url: URL, expectedAccountId: SETTINGS.accountId, expectedRevision: 7 });
  assert.ok(f.requests.every(request => request.authorization === `Bearer ${TOKEN}`));
  assert.ok(f.requests.every(request => request.path === '/api/organizations/test-org/apps/app_test_login/tools/call'));
  const username = locator(), password = locator({ readBack: 'inputValue' }), otp = locator();
  assert.deepEqual(await login.fillUsername(username), { filled: true, verified: true });
  assert.deepEqual(await login.fillPassword(password), { filled: true, verified: true });
  assert.equal(f.count('getOneTimeCode'), 0);
  f.setUrl('https://example.com/otp');
  assert.deepEqual(await login.fillOneTimeCode(otp), { filled: true, verified: true });
  assert.deepEqual(username.writes, [MATCH.username]);
  assert.deepEqual(password.writes, [PASSWORD]);
  assert.deepEqual(otp.writes, [OTP]);
  assert.equal(f.requests.at(-1).input.url, 'https://example.com/otp');
  assert.equal(f.count('getLogin'), 1);
  assert.equal(f.count('getOneTimeCode'), 1);
  assert.ok(f.urlReads() >= 5);
});

const typed = (index, value) => [
  { method: 'pressKey', index, key: 'ctrl+a' },
  { method: 'pressKey', index, key: 'BackSpace' },
  { method: 'typeText', index, value },
];

test('AX targets clear and type by default; explicit setValue still injects; no read-back', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  assert.deepEqual(await login.fillUsername({ ax: 1 }), { filled: true, verified: false });
  assert.deepEqual(await login.fillPassword({ ax: 2 }), { filled: true, verified: false });
  assert.deepEqual(await login.fillOneTimeCode({ ax: 3, method: 'typeText' }), { filled: true, verified: false });
  assert.deepEqual(await login.fillPassword({ ax: 4, method: 'setValue' }), { filled: true, verified: false });
  assert.deepEqual(f.axWrites, [
    ...typed(1, MATCH.username),
    ...typed(2, PASSWORD),
    ...typed(3, OTP),
    { method: 'setValue', index: 4, value: PASSWORD },
  ]);
  assert.equal(f.count('getLogin'), 1);
  assert.equal(f.count('getOneTimeCode'), 1);
});

for (const host of ['my.1password.com', 'my.1password.ca', 'my.1password.eu']) {
  test(`Secret Key fills only on the chosen ${host}, fetched at call time from the same item`, async t => {
    const f = await fixture(t);
    f.setUrl(`https://${host}/signin`);
    const login = await openVaultLogin(f.tab);
    assert.equal(f.count('getSecretKey'), 0);
    f.setUrl(`https://${host}/signin/secret-key`);
    const field = locator();
    assert.deepEqual(await login.fillSecretKey(field), { filled: true, verified: true });
    assert.deepEqual(field.writes, [SECRET_KEY]);
    assert.deepEqual(f.requests.at(-1).input, { itemId: ITEM, url: `https://${host}/signin/secret-key`,
      expectedAccountId: SETTINGS.accountId, expectedRevision: SETTINGS.revision });
    assert.equal(f.count('findLogins'), 1); assert.equal(f.count('getLogin'), 1);
    assert.equal(JSON.stringify(login), '{}'); assert.deepEqual(Object.keys(login), []);
    for (const output of [JSON.stringify(login.info), String(login), inspect(login, { showHidden: true, customInspect: false }), inspect(Object.getOwnPropertyDescriptors(login))])
      assert.ok(!output.includes(SECRET_KEY));
    await rejectsCode(login.fillSecretKey(locator({ throwFill: true })), 'fill_failed');
  });
}

for (const host of ['example.com', '1password.com.evil.org', 'evil1password.com', 'my.1password.net']) {
  test(`Secret Key refuses ${host} before any key release`, async t => {
    const f = await fixture(t);
    f.setUrl(`https://${host}/signin`);
    const login = await openVaultLogin(f.tab), field = locator();
    await rejectsCode(login.fillSecretKey(field), 'host_mismatch');
    assert.equal(f.count('getSecretKey'), 0); assert.deepEqual(field.writes, []);
  });
}

for (const changed of ['https://other.1password.com', 'https://my.1password.eu', 'https://evil.example', 'http://my.1password.com']) {
  test(`Secret Key refuses a changed page ${changed} even when the same item would match`, async t => {
    const f = await fixture(t);
    f.setUrl('https://my.1password.com/signin');
    const login = await openVaultLogin(f.tab), field = locator();
    f.setUrl(changed);
    await rejectsCode(login.fillSecretKey(field), 'host_mismatch');
    assert.equal(f.count('getSecretKey'), 0); assert.equal(f.count('findLogins'), 1);
    assert.deepEqual(field.writes, []);
  });
}

test('Secret Key refuses navigation during release and never fills the new host', async t => {
  const f = await fixture(t);
  f.setUrl('https://my.1password.com/signin');
  const login = await openVaultLogin(f.tab), field = locator();
  f.setHandler((request, defaults) => {
    if (request.tool === 'getSecretKey') f.setUrl('https://other.1password.com');
    return defaults(request.tool);
  });
  await rejectsCode(login.fillSecretKey(field), 'host_mismatch');
  assert.equal(f.count('getSecretKey'), 1); assert.deepEqual(field.writes, []);
});

for (const failure of [
  { error: { code: 'unavailable', reason: 'missing_secret_key', message: SECRET_KEY } },
  { error: { code: 'stale_settings', message: SECRET_KEY } },
  { error: { code: 'rate_limited', message: SECRET_KEY } },
  { status: 'approval-required' },
  { secretKey: PASSWORD },
  { secretKey: SECRET_KEY + '\n' },
  { arbitrary: SECRET_KEY },
]) {
  test(`Secret Key refusal/malformed output is terminal, redacted and not retried: ${failure.error?.code ?? failure.status ?? 'malformed'}`, async t => {
    const f = await fixture(t);
    f.setUrl('https://my.1password.com');
    const login = await openVaultLogin(f.tab), field = locator();
    f.setHandler(request => request.tool === 'getSecretKey' ? failure : undefined);
    await rejectsCode(login.fillSecretKey(field), failure.error?.code ?? (failure.status ? 'approval_required' : 'upstream_error'));
    assert.equal(f.count('getSecretKey'), 1); assert.deepEqual(field.writes, []);
    assert.equal(lastVaultLogin(), null);
    await rejectsCode(login.fillSecretKey(field), 'unavailable');
    assert.equal(f.count('getSecretKey'), 1);
  });
}

test('Secret Key transport failure preserves opaque error guarantees', async t => {
  const f = await fixture(t);
  f.setUrl('https://my.1password.com');
  const login = await openVaultLogin(f.tab);
  f.setHandler((request, defaults, res) => { if (request.tool === 'getSecretKey') res.destroy(); });
  await rejectsCode(login.fillSecretKey(locator()), 'release_uncertain');
  assert.equal(f.count('getSecretKey'), 1);
});

for (const target of [{}, { ax: 4 }, { ax: 4, method: 'typeText' },
  { typeText: async () => assert.fail('must not type') },
  { fill: async () => assert.fail('must not fill'), method: 'typeText' },
  [{ fill: async () => assert.fail('must not fill'), pressSequentially: async () => assert.fail('must not type') }]]) {
  test(`Secret Key unsupported target refuses before fetching: ${JSON.stringify(target)}`, async t => {
    const f = await fixture(t);
    f.setUrl('https://my.1password.com');
    const login = await openVaultLogin(f.tab);
    await rejectsCode(login.fillSecretKey(target), 'secret_key_target');
    assert.equal(f.count('getSecretKey'), 0);
    assert.deepEqual(f.axWrites, []);
  });
}

for (const timing of ['during URL read', 'after URL read', 'during fill']) {
  test(`Secret Key navigation ${timing} is uncertain rather than silent success`, async t => {
    const f = await fixture(t);
    let current = 'https://my.1password.com/signin';
    f.tab.url = async () => {
      const captured = current;
      if (f.count('getSecretKey') === 1 && current.includes('my.1password.com') && timing !== 'during fill') {
        if (timing === 'during URL read') current = 'https://evil.example/signin';
        else queueMicrotask(() => { current = 'https://evil.example/signin'; });
      }
      return captured;
    };
    const login = await openVaultLogin(f.tab), writes = [], order = [];
    const readUrl = f.tab.url;
    f.tab.url = async () => { order.push('url'); return readUrl(); };
    const field = {
      async fill(value) {
        order.push('fill');
        if (timing === 'during fill') current = 'https://evil.example/signin';
        writes.push({ host: new globalThis.URL(current).hostname, value });
      },
      async evaluate() { order.push('read-back'); return [SECRET_KEY.length, false]; },
    };
    await rejectsCode(login.fillSecretKey(field), 'fill_uncertain');
    assert.deepEqual(writes, [{ host: 'evil.example', value: SECRET_KEY }]);
    assert.deepEqual(order, ['url', 'url', 'fill', 'url']);
    assert.equal(lastVaultLogin(), null);
    await rejectsCode(login.fillSecretKey(field), 'unavailable');
    assert.equal(f.count('getSecretKey'), 1);
  });
}

test('Secret Key fill checks the host before read-back and reports an unreadable post-fill URL', async t => {
  const f = await fixture(t);
  f.setUrl('https://my.1password.com');
  const login = await openVaultLogin(f.tab), field = locator();
  const write = field.fill;
  field.fill = async value => {
    await write(value);
    f.tab.url = async () => { throw new Error(SECRET_KEY); };
  };
  field.evaluate = async () => assert.fail('must check host before read-back');
  await rejectsCode(login.fillSecretKey(field), 'fill_uncertain');
  assert.deepEqual(field.writes, [SECRET_KEY]);
});

test('Secret Key fill checks the host even when fill throws after writing', async t => {
  const f = await fixture(t);
  f.setUrl('https://my.1password.com');
  const login = await openVaultLogin(f.tab);
  await rejectsCode(login.fillSecretKey({ async fill(value) {
    f.setUrl('https://evil.example');
    throw new Error(value);
  } }), 'fill_uncertain');
  assert.equal(lastVaultLogin(), null);
});

test('fillField fetches one named field for the same item and current page, then fills it', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  assert.equal(f.count('getLoginFields'), 0, 'nothing beyond the login is released up front');
  f.setUrl('https://example.com/sign-in/step-2');
  const field = locator();
  assert.deepEqual(await login.fillField('Company ID', field), { filled: true, verified: true });
  assert.deepEqual(field.writes, [COMPANY_ID]);
  assert.deepEqual(f.requests.at(-1).input, { itemId: ITEM, url: 'https://example.com/sign-in/step-2',
    expectedAccountId: SETTINGS.accountId, expectedRevision: SETTINGS.revision, labels: ['Company ID'] });
  assert.deepEqual(await login.fillField('Company ID', { ax: 4 }), { filled: true, verified: false });
  assert.deepEqual(f.axWrites, typed(4, COMPANY_ID));
  assert.equal(f.count('getLoginFields'), 2); assert.equal(f.count('getLogin'), 1);
  for (const output of [JSON.stringify(login), JSON.stringify(login.info), String(login), inspect(login, { showHidden: true, customInspect: false })])
    assert.ok(!output.includes(COMPANY_ID));
  // A browser failure message containing the value is redacted.
  await rejectsCode(login.fillField('Company ID', locator({ throwFill: true })), 'fill_failed');
});

for (const label of ['', '   ', 'a\nb', 'x'.repeat(65), 42, undefined, ['Company ID']]) {
  test(`fillField refuses a bad label before any release: ${JSON.stringify(label)}`, async t => {
    const f = await fixture(t);
    const login = await openVaultLogin(f.tab), field = locator();
    await rejectsCode(login.fillField(label, field), 'bad_label');
    assert.equal(f.count('getLoginFields'), 0); assert.deepEqual(field.writes, []);
    assert.deepEqual(await login.fillPassword(locator()), { filled: true, verified: true }, 'the handle stays usable');
  });
}

test('fillField refuses a bad target before any release', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  await rejectsCode(login.fillField('Company ID', { ax: -1 }), 'bad_target');
  assert.equal(f.count('getLoginFields'), 0);
});

for (const code of ['missing_field', 'credential_field', 'concealed_field', 'ambiguous_field', 'unsupported_field']) {
  test(`fillField maps ${code} with the requested label, fills nothing and keeps the handle`, async t => {
    const f = await fixture(t, { handler: request => request.tool === 'getLoginFields'
      ? { error: { code, message: `${TOKEN} ${PASSWORD}`, label: 'hostile label', value: COMPANY_ID } } : undefined });
    const login = await openVaultLogin(f.tab), field = locator();
    await assert.rejects(login.fillField('Company ID', field), error => {
      assert.equal(error.code, code); assert.equal(error.label, 'Company ID');
      assert.ok(error.message.includes('"Company ID"'));
      for (const text of [error.message, error.stack, inspect(error), JSON.stringify(error)])
        for (const secret of [TOKEN, PASSWORD, COMPANY_ID, 'hostile label']) assert.ok(!text.includes(secret));
      return true;
    });
    assert.deepEqual(field.writes, []);
    assert.equal(f.count('getLoginFields'), 1, 'not retried');
    assert.equal(lastVaultLogin(), login);
    assert.deepEqual(await login.fillPassword(locator()), { filled: true, verified: true });
  });
}

test('missing_field offers the login\'s labels so the caller can retry once on the same handle', async t => {
  let calls = 0;
  const f = await fixture(t, { handler: (request, defaults) => {
    if (request.tool !== 'getLoginFields') return undefined;
    if (calls++ === 0) return { error: { code: 'missing_field', label: 'Company ID', message: TOKEN,
      fieldLabels: ['Company identifier', 'Teléfono', 'bad\nlabel', 'x'.repeat(65), 42, PASSWORD], value: COMPANY_ID } };
    return defaults(request.tool, request.input);
  } });
  const login = await openVaultLogin(f.tab);
  await login.fillPassword(locator());
  const field = locator();
  let offered;
  await assert.rejects(login.fillField('Company ID', field), error => {
    assert.equal(error.code, 'missing_field'); assert.equal(error.label, 'Company ID');
    assert.deepEqual(error.fieldLabels, ['Company identifier', 'Teléfono', '[redacted]']);
    assert.ok(Object.isFrozen(error.fieldLabels));
    assert.match(error.message, /Labels this login can release: "Company identifier", "Teléfono"/);
    for (const text of [error.message, error.stack, inspect(error), JSON.stringify(error)])
      for (const secret of [TOKEN, PASSWORD, COMPANY_ID]) assert.ok(!text.includes(secret));
    offered = error.fieldLabels[0];
    return true;
  });
  assert.deepEqual(field.writes, []);
  assert.equal(lastVaultLogin(), login, 'the handle survives for the retry');
  assert.deepEqual(await login.fillField(offered, field), { filled: true, verified: true });
  assert.deepEqual(field.writes, [COMPANY_ID]);
  assert.deepEqual(f.requests.at(-1).input.labels, ['Company identifier']);
  assert.equal(f.count('getLoginFields'), 2); assert.equal(f.count('getLogin'), 1);
});

test('missing_field with no offered labels says so; other refusals never carry labels', async t => {
  let response;
  const f = await fixture(t, { handler: request => request.tool === 'getLoginFields' ? response : undefined });
  const login = await openVaultLogin(f.tab);
  response = { error: { code: 'missing_field', fieldLabels: [] } };
  await assert.rejects(login.fillField('Company ID', locator()), error => {
    assert.deepEqual(error.fieldLabels, []); assert.match(error.message, /no other labelled fields/); return true;
  });
  response = { error: { code: 'missing_field' } };
  await assert.rejects(login.fillField('Company ID', locator()), error => {
    assert.equal(error.fieldLabels, undefined); assert.doesNotMatch(error.message, /Labels this login/); return true;
  });
  for (const code of ['credential_field', 'concealed_field', 'ambiguous_field', 'unsupported_field']) {
    response = { error: { code, fieldLabels: ['Company identifier'] } };
    await assert.rejects(login.fillField('Company ID', locator()), error => {
      assert.equal(error.code, code); assert.equal(error.fieldLabels, undefined);
      assert.ok(!error.message.includes('Company identifier')); return true;
    });
  }
});

for (const code of ['missing_field', 'concealed_field']) {
  test(`${code} from a tool other than getLoginFields is upstream_error and terminal`, async t => {
    const onLogin = await fixture(t, { handler: request => request.tool === 'getLogin' ? { error: { code } } : undefined });
    await rejectsCode(openVaultLogin(onLogin.tab), 'upstream_error');
    const onCode = await fixture(t, { handler: request => request.tool === 'getOneTimeCode' ? { error: { code } } : undefined });
    const login = await openVaultLogin(onCode.tab);
    await rejectsCode(login.fillOneTimeCode(locator()), 'upstream_error');
    // A terminal error invalidates the handle; field refusals would not have.
    await rejectsCode(login.fillPassword(locator()), 'unavailable');
    assert.equal(onCode.count('getOneTimeCode'), 1);
  });
}

for (const [name, response] of [
  ['another label', { fields: [{ label: 'Other', value: COMPANY_ID }] }],
  ['two fields', { fields: [{ label: 'Company ID', value: COMPANY_ID }, { label: 'Company ID', value: PASSWORD }] }],
  ['empty value', { fields: [{ label: 'Company ID', value: '' }] }],
  ['no fields', { arbitrary: COMPANY_ID }],
]) {
  test(`fillField rejects a malformed release (${name}) without filling or retrying`, async t => {
    const f = await fixture(t, { handler: request => request.tool === 'getLoginFields' ? response : undefined });
    const login = await openVaultLogin(f.tab), field = locator();
    await rejectsCode(login.fillField('Company ID', field), 'upstream_error');
    assert.deepEqual(field.writes, []); assert.equal(f.count('getLoginFields'), 1);
    assert.equal(lastVaultLogin(), null, 'an unexpected release is terminal');
  });
}

test('fillField refuses a changed host without the same item, and navigation during the release', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab), field = locator();
  f.setUrl('https://example.org/');
  f.setHandler(request => request.tool === 'findLogins' ? { logins: [{ ...MATCH, itemId: OTHER_ITEM }] } : undefined);
  await rejectsCode(login.fillField('Company ID', field), 'host_mismatch');
  assert.equal(f.count('getLoginFields'), 0); assert.deepEqual(field.writes, []);

  const g = await fixture(t);
  const second = await openVaultLogin({ ...g.tab, id: 'field-navigation-tab' }), moved = locator();
  g.setHandler((request, defaults) => {
    if (request.tool === 'getLoginFields') g.setUrl('https://evil.example/');
    if (request.tool === 'findLogins' && request.input.url === 'https://evil.example/') return { logins: [] };
    return defaults(request.tool, request.input);
  });
  await rejectsCode(second.fillField('Company ID', moved), 'host_mismatch');
  assert.equal(g.count('getLoginFields'), 1); assert.deepEqual(moved.writes, []);
});

test('fillField refuses a same-host scheme change and an expired handle', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  f.setUrl('http://example.com/sign-in');
  await rejectsCode(login.fillField('Company ID', locator()), 'host_mismatch');
  const g = await fixture(t);
  const other = await openVaultLogin({ ...g.tab, id: 'field-expiry-tab' });
  const now = Date.now();
  t.mock.method(Date, 'now', () => now + 600001);
  await rejectsCode(other.fillField('Company ID', locator()), 'unavailable');
  assert.equal(g.count('getLoginFields'), 0);
});

test('a transport failure during a field release is release_uncertain and terminal', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  f.setHandler((request, defaults, res) => {
    if (request.tool === 'getLoginFields') { res.destroy(); return; }
    return defaults(request.tool, request.input);
  });
  await rejectsCode(login.fillField('Company ID', locator()), 'release_uncertain');
  assert.equal(f.count('getLoginFields'), 1);
  assert.equal(lastVaultLogin(), null);
});

test('opaque handle survives JSON, inspection including hidden fields, keys and String', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  await login.fillOneTimeCode(locator());
  assert.equal(JSON.stringify(login), '{}');
  assert.deepEqual(Object.keys(login), []);
  assert.equal(String(login), '[VaultLogin]');
  for (const output of [inspect(login), inspect(login, { showHidden: true, customInspect: false }), inspect(Object.getOwnPropertyDescriptors(login))]) {
    for (const secret of [TOKEN, PASSWORD, OTP]) assert.ok(!output.includes(secret));
  }
  assert.ok(Object.isFrozen(login));
  assert.ok(Object.isFrozen(login.info));
});

const SECOND = { ...MATCH, itemId: OTHER_ITEM, title: 'Second login', username: 'second@example.com' };
const providerMatch = (itemId, account) => ({ itemId, title: 'Claude', matchedWebsite: 'https://claude.ai',
  signInWith: { provider: 'google', ...(account ? { account } : {}) } });

test('named provider account selects the first-site item without account lookup or a default', async t => {
  const matches = [providerMatch(ITEM, 'first@example.com'), providerMatch(OTHER_ITEM, 'Second@Example.com')];
  const f = await fixture(t, { handler: request => {
    if (request.tool === 'findLogins') return { logins: matches };
    if (request.tool === 'getLogin') return { error: { code: 'sign_in_with', ...matches.find(login => login.itemId === request.input.itemId).signInWith } };
  } });
  f.setUrl('https://claude.ai/login');
  await assert.rejects(openVaultLogin(f.tab, { account: ' SECOND@EXAMPLE.COM ' }), error => {
    assert.equal(error.code, 'sign_in_with'); assert.equal(error.provider, 'google');
    assert.equal(error.account, 'Second@Example.com'); assert.equal(error.accountDefaulted, undefined);
    return true;
  });
  assert.equal(f.count('findLogins'), 1); assert.equal(f.count('getLogin'), 1);
  assert.equal(f.requests.at(-1).input.itemId, OTHER_ITEM);
});

test('several provider items list provider/account labels without choosing a Google default', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? { logins: [providerMatch(ITEM, 'first@example.com'), providerMatch(OTHER_ITEM)] } : undefined });
  await assert.rejects(openVaultLogin(f.tab), error => {
    assert.equal(error.code, 'multiple_matches');
    assert.ok(error.message.includes('Claude (google: first@example.com); Claude (google)'));
    assert.equal(error.account, undefined); assert.equal(error.accountDefaulted, undefined);
    assert.ok(!error.message.includes('default@example.com'));
    return true;
  });
  assert.equal(f.count('getLogin'), 0);
});

test('the Google default does not disambiguate several items with provider-only tags', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? { logins: [providerMatch(ITEM), providerMatch(OTHER_ITEM)] } : undefined });
  await rejectsCode(openVaultLogin(f.tab), 'multiple_matches');
  assert.equal(f.count('getLogin'), 0);
});

test('without opt-in a provider-only login has no default account', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'getLogin'
    ? { error: { code: 'sign_in_with', provider: 'google' } } : undefined });
  delete process.env.EXECUTOR_GOOGLE_ACCOUNT;
  await assert.rejects(openVaultLogin(f.tab), error => {
    assert.equal(error.code, 'sign_in_with');
    assert.equal(error.account, undefined); assert.equal(error.accountDefaulted, undefined);
    return true;
  });
});

test('one provider-only item receives the Google default after selection', async t => {
  const f = await fixture(t, { handler: request => {
    if (request.tool === 'findLogins') return { logins: [providerMatch(ITEM)] };
    if (request.tool === 'getLogin') return { error: { code: 'sign_in_with', provider: 'google' } };
  } });
  await assert.rejects(openVaultLogin(f.tab), error => {
    assert.equal(error.code, 'sign_in_with'); assert.equal(error.account, 'default@example.com');
    assert.equal(error.accountDefaulted, true); return true;
  });
  assert.equal(f.count('getLogin'), 1);
});

test('multiple matches list safe candidate titles and usernames without releasing', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: [MATCH, SECOND] } : undefined });
  await assert.rejects(openVaultLogin(f.tab), error => {
    assert.equal(error.code, 'multiple_matches');
    for (const candidate of [MATCH, SECOND]) {
      assert.ok(error.message.includes(candidate.title));
      assert.ok(error.message.includes(candidate.username));
    }
    return true;
  });
  assert.equal(f.count('getLogin'), 0);
});

test('candidate metadata cannot echo the Executor token through a multiple-match error', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? { logins: [{ ...MATCH, title: TOKEN }, { ...SECOND, username: TOKEN }] } : undefined });
  await rejectsCode(openVaultLogin(f.tab), 'multiple_matches');
  assert.equal(f.count('getLogin'), 0);
});

for (const account of ['  SECOND LOGIN ', ' SECOND@EXAMPLE.COM ']) {
  test(`account selects one exact normalized title or username: ${account}`, async t => {
    const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: [MATCH, SECOND] } : undefined });
    await openVaultLogin(f.tab, { account });
    assert.equal(f.requests.at(-1).input.itemId, OTHER_ITEM);
    assert.equal(f.count('getLogin'), 1);
  });
}

test('without an account, a single "(agent)" login is chosen over the user\'s own', async t => {
  const agent = { ...SECOND, title: `${MATCH.title} (agent)` };
  const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: [MATCH, agent] } : undefined });
  await openVaultLogin(f.tab);
  assert.equal(f.requests.find(r => r.tool === 'getLogin').input.itemId, agent.itemId);
});

test('an account naming a login missing from the cached list matches it after the account lookup refreshes the list', async t => {
  const agent = { ...SECOND, title: `${MATCH.title} (agent)` };
  let plainFinds = 0;
  const f = await fixture(t, { handler: request => {
    if (request.tool !== 'findLogins') return undefined;
    if (request.input.account !== undefined) return { logins: [] };
    // The bridge's list was cached before the agent login was saved; the account miss refetched it.
    return { logins: ++plainFinds === 1 ? [MATCH] : [MATCH, agent] };
  } });
  await openVaultLogin(f.tab, { account: agent.title });
  assert.equal(f.requests.find(r => r.tool === 'getLogin').input.itemId, agent.itemId);
  assert.equal(f.count('findLogins'), 3);
});

test('an account naming the user\'s own login still picks it over the "(agent)" login', async t => {
  const agent = { ...SECOND, title: `${MATCH.title} (agent)` };
  const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: [MATCH, agent] } : undefined });
  await openVaultLogin(f.tab, { account: MATCH.title });
  assert.equal(f.requests.find(r => r.tool === 'getLogin').input.itemId, MATCH.itemId);
});

test('after an explicit own-login pick, a later call without an account on that tab does not switch to the "(agent)" login', async t => {
  const agent = { ...SECOND, title: `${MATCH.title} (agent)` };
  const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: [MATCH, agent] } : undefined });
  await openVaultLogin(f.tab, { account: MATCH.title });
  f.setUrl('https://auth.example.com/next');
  await rejectsCode(openVaultLogin(f.tab), 'multiple_matches');
  assert.equal(f.requests.filter(r => r.tool === 'getLogin').length, 1);
});

test('two "(agent)" logins are still ambiguous', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? { logins: [{ ...MATCH, title: 'A (agent)' }, { ...SECOND, title: 'B (agent)' }] } : undefined });
  await rejectsCode(openVaultLogin(f.tab), 'multiple_matches');
  assert.equal(f.count('getLogin'), 0);
});

test('account selector still refuses ambiguous matches', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: [MATCH, { ...SECOND, username: MATCH.username }] } : undefined });
  await rejectsCode(openVaultLogin(f.tab, { account: MATCH.username }), 'multiple_matches');
  assert.equal(f.count('getLogin'), 0);
});

test('named account matches a released username when find metadata omits it', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? { logins: request.input.account ? [{ ...MATCH, username: undefined }] : [{ ...MATCH, username: undefined }, SECOND] } : undefined });
  const login = await openVaultLogin(f.tab, { account: ' AGENT@EXAMPLE.COM ' });
  const username = locator(), password = locator(), otp = locator();
  await login.fillUsername(username);
  await login.fillPassword(password);
  await login.fillOneTimeCode(otp);
  assert.deepEqual(username.writes, [MATCH.username]);
  assert.deepEqual(password.writes, [PASSWORD]);
  assert.deepEqual(otp.writes, [OTP]);
  assert.equal(f.count('getLogin'), 1);
  assert.deepEqual(f.requests.filter(request => request.tool === 'findLogins').map(request => request.input),
    [{ url: URL }, { url: URL, account: 'agent@example.com' }]);
  assert.equal(f.requests.find(request => request.tool === 'getLogin').input.itemId, ITEM);
});

test('released account mismatch returns no handle, fills nothing and never exposes the username', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? { logins: [{ ...MATCH, username: undefined }] } : undefined });
  const username = locator(), password = locator(), otp = locator();
  let returnedHandle = false;
  await assert.rejects(openVaultLogin(f.tab, { account: 'other@example.com' }).then(async login => {
    returnedHandle = true;
    await login.fillUsername(username);
    await login.fillPassword(password);
    await login.fillOneTimeCode(otp);
  }), error => {
    assert.ok(error instanceof VaultLoginError);
    assert.equal(error.code, 'account_mismatch');
    assert.equal(error.message, 'The saved login is for a different account; stop and report.');
    for (const text of [error.message, error.stack, inspect(error, { showHidden: true }), JSON.stringify(error)]) {
      for (const privateValue of [MATCH.username, TOKEN, PASSWORD, OTP])
        assert.ok(!text.includes(privateValue), 'error omits released values');
    }
    return true;
  });
  assert.equal(returnedHandle, false);
  assert.deepEqual([username.writes, password.writes, otp.writes, f.axWrites], [[], [], [], []]);
  assert.equal(f.count('getLogin'), 1);
  assert.equal(f.count('getOneTimeCode'), 0);
});

test('metadata title match works without comparing the released username to that title', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? { logins: [{ ...MATCH, username: undefined }] } : undefined });
  const login = await openVaultLogin(f.tab, { account: MATCH.title.toUpperCase() });
  const username = locator();
  await login.fillUsername(username);
  assert.deepEqual(username.writes, [MATCH.username]);
  assert.equal(f.count('getLogin'), 1);
});

test('account lookup disambiguates many provider logins without username metadata', async t => {
  const candidates = Array.from({ length: 27 }, (_, index) => ({
    itemId: `provider-item-${index}`, title: `Google account ${index}`, matchedWebsite: 'https://accounts.google.com',
  }));
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? { logins: request.input.account ? [candidates[13]] : candidates } : undefined });
  f.setUrl('https://accounts.google.com/signin');
  const login = await openVaultLogin(f.tab, { account: MATCH.username });
  assert.equal(f.count('findLogins'), 2);
  assert.equal(f.requests.find(request => request.tool === 'getLogin').input.itemId, candidates[13].itemId);
  await login.fillUsername(locator());
});

test('on Google\'s own sign-in page a named account skips its sign-in-with-Google item and fills its own login', async t => {
  // A Google service using federated sign-in could match
  // accounts.google.com and be released instead of the account's Google login.
  const google = Array.from({ length: 26 }, (_, index) => ({
    itemId: `google-item-${index}`, title: `Google account ${index}`, matchedWebsite: 'https://accounts.google.com',
  }));
  const studio = { itemId: 'studio', title: 'Google service', matchedWebsite: 'https://service.google.com',
    signInWith: { provider: 'google', account: MATCH.username } };
  const f = await fixture(t, { handler: request => {
    if (request.tool === 'findLogins') return { logins: request.input.account ? [google[13]] : [...google, studio] };
    if (request.tool === 'getLogin' && request.input.itemId === studio.itemId) return { error: { code: 'sign_in_with', ...studio.signInWith } };
  } });
  f.setUrl('https://accounts.google.com/v3/signin/identifier?service=test');
  const login = await openVaultLogin(f.tab, { account: MATCH.username });
  assert.deepEqual(f.requests.filter(request => request.tool === 'getLogin').map(request => request.input.itemId), [google[13].itemId]);
  const username = locator(), password = locator(), otp = locator();
  await login.fillUsername(username);
  await login.fillPassword(password);
  await login.fillOneTimeCode(otp);
  assert.deepEqual([username.writes, password.writes, otp.writes], [[MATCH.username], [PASSWORD], [OTP]]);
});

for (const [host, provider] of [['accounts.google.com', 'google'], ['login.microsoftonline.com', 'microsoft'], ['github.com', 'github']]) {
  test(`on ${host} a ${provider} sign-in-with item is never a candidate or released`, async t => {
    const circular = { itemId: ITEM, title: 'Some site', matchedWebsite: `https://${host}`, signInWith: { provider } };
    const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: [circular] } : undefined });
    f.setUrl(`https://${host}/login`);
    await assert.rejects(openVaultLogin(f.tab), error => {
      assert.equal(error.code, 'no_match');
      assert.ok(error.message.includes(`${provider}'s own sign-in page`));
      return true;
    });
    assert.equal(f.count('getLogin'), 0);
  });
}

test('on Google\'s page without an account, skipping a sign-in-with item never releases the remaining login', async t => {
  // Review S1: the skipped item may have been the intended identity.
  const secondary = { itemId: OTHER_ITEM, title: 'Alternate login', matchedWebsite: 'https://accounts.google.com' };
  const studio = { itemId: ITEM, title: 'Google service', matchedWebsite: 'https://service.google.com', signInWith: { provider: 'google', account: MATCH.username } };
  const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: [secondary, studio] } : undefined });
  f.setUrl('https://accounts.google.com/signin');
  await assert.rejects(openVaultLogin(f.tab), error => (assert.equal(error.code, 'no_match'), assert.ok(error.message.includes('pass { account }')), true));
  assert.equal(f.count('getLogin'), 0);
});

test('on Google\'s page an empty search keeps the plain no_match message', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: [] } : undefined });
  f.setUrl('https://accounts.google.com/signin');
  await assert.rejects(openVaultLogin(f.tab, { account: MATCH.username }), error => (assert.equal(error.code, 'no_match'),
    assert.equal(error.message, 'No Agents vault login matches this page and account.'), true));
});

test('on Google\'s page a sign-in-with item for another provider is still offered', async t => {
  const other = { itemId: ITEM, title: 'Work', matchedWebsite: 'https://accounts.google.com', signInWith: { provider: 'microsoft' } };
  const f = await fixture(t, { handler: request => {
    if (request.tool === 'findLogins') return { logins: [other] };
    if (request.tool === 'getLogin') return { error: { code: 'sign_in_with', provider: 'microsoft' } };
  } });
  f.setUrl('https://accounts.google.com/signin');
  await assert.rejects(openVaultLogin(f.tab), error => (assert.equal(error.code, 'sign_in_with'), assert.equal(error.provider, 'microsoft'), true));
  assert.equal(f.count('getLogin'), 1);
});

test('a field-only Google provider on Google\'s page falls back once to the account\'s own login', async t => {
  const tagged = { itemId: ITEM, title: MATCH.username, matchedWebsite: 'https://service.google.com' };
  const own = { itemId: OTHER_ITEM, title: 'Google agent', matchedWebsite: 'https://myaccount.google.com' };
  const f = await fixture(t, { handler: request => {
    if (request.tool === 'findLogins') return { logins: [tagged, own] };
    if (request.tool === 'getLogin' && request.input.itemId === ITEM) return { error: { code: 'sign_in_with', provider: 'google', account: MATCH.username } };
  } });
  f.setUrl('https://accounts.google.com/signin');
  const login = await openVaultLogin(f.tab, { account: MATCH.username });
  assert.deepEqual(f.requests.filter(request => request.tool === 'getLogin').map(request => request.input.itemId), [ITEM, OTHER_ITEM]);
  assert.deepEqual(f.requests.filter(request => request.tool === 'findLogins').map(request => request.input.account), [undefined, MATCH.username]);
  const password = locator();
  await login.fillPassword(password);
  assert.deepEqual(password.writes, [PASSWORD]);
});

test('the field-only fallback still refuses a released username for another account', async t => {
  const f = await fixture(t, { handler: request => {
    if (request.tool === 'findLogins') return { logins: request.input.account ? [{ ...SECOND, username: undefined }] : [{ ...MATCH, title: 'other@example.com', username: undefined }] };
    if (request.tool === 'getLogin' && request.input.itemId === ITEM) return { error: { code: 'sign_in_with', provider: 'google' } };
  } });
  f.setUrl('https://accounts.google.com/signin');
  await rejectsCode(openVaultLogin(f.tab, { account: 'other@example.com' }), 'account_mismatch');
  assert.equal(f.count('getLogin'), 2);
});

for (const [name, account, logins] of [
  ['without an account', undefined, [{ ...MATCH, username: undefined }]],
  ['after the account lookup', MATCH.username, []],
]) {
  test(`a field-only Google provider on Google's page ${name} is no_match with one release`, async t => {
    const f = await fixture(t, { handler: request => {
      if (request.tool === 'findLogins') return { logins: request.input.account ? [{ ...MATCH, username: undefined }] : logins };
      if (request.tool === 'getLogin') return { error: { code: 'sign_in_with', provider: 'google' } };
    } });
    f.setUrl('https://accounts.google.com/signin');
    await rejectsCode(openVaultLogin(f.tab, { account }), 'no_match');
    assert.equal(f.count('getLogin'), 1);
  });
}

for (const url of ['https://192.0.2.1/manage', 'https://intranet/login', 'https://[2001:db8::1]/']) {
  test(`no_match on a local host (${url}) says the login must match its exact host and port`, async t => {
    const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: [] } : undefined });
    f.setUrl(url);
    await assert.rejects(openVaultLogin(f.tab), error => (assert.equal(error.code, 'no_match'), assert.ok(error.message.includes('exact host and port')), true));
  });
}

test('no_match on a local host with logins but no matching account keeps the plain message', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: request.input.account ? [] : [MATCH] } : undefined });
  f.setUrl('https://192.0.2.1/manage');
  await assert.rejects(openVaultLogin(f.tab, { account: 'someone-else@example.com' }), error => (assert.equal(error.code, 'no_match'), assert.ok(!error.message.includes('exact host and port')), true));
});

test('no_match on an ordinary host keeps the plain message', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: [] } : undefined });
  f.setUrl('https://example.com/login');
  await assert.rejects(openVaultLogin(f.tab), error => (assert.equal(error.message, 'No Agents vault login matches this page and account.'), true));
});

test('account lookup with no matches returns no_match without releasing', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? { logins: request.input.account ? [] : [MATCH, SECOND].map(login => ({ ...login, username: undefined })) } : undefined });
  await rejectsCode(openVaultLogin(f.tab, { account: MATCH.username }), 'no_match');
  assert.equal(f.count('findLogins'), 3);
  assert.equal(f.count('getLogin'), 0);
});

test('account lookup with duplicate usernames returns multiple_matches without releasing', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? { logins: [MATCH, SECOND].map(login => ({ ...login, username: undefined })) } : undefined });
  await rejectsCode(openVaultLogin(f.tab, { account: MATCH.username }), 'multiple_matches');
  assert.equal(f.count('findLogins'), 2);
  assert.equal(f.count('getLogin'), 0);
});

test('account lookup refusal is not retried or followed by a release', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'findLogins'
    ? request.input.account ? { error: { code: 'rate_limited' } } : { logins: [{ ...MATCH, username: undefined }] } : undefined });
  await rejectsCode(openVaultLogin(f.tab, { account: MATCH.username }), 'rate_limited');
  assert.equal(f.count('findLogins'), 2);
  assert.equal(f.count('getLogin'), 0);
});

for (const account of [undefined, 'unknown']) {
  test(`no match: ${account ?? 'empty search'}`, async t => {
    const f = await fixture(t, { handler: request => request.tool === 'findLogins' ? { logins: account && !request.input.account ? [MATCH] : [] } : undefined });
    await rejectsCode(openVaultLogin(f.tab, { account }), 'no_match');
    assert.equal(f.count('getLogin'), 0);
  });
}

const mappings = {
  unavailable: 'unavailable', unauthorized: 'unavailable', misconfigured_vault_scope: 'unavailable',
  sign_in_with: 'sign_in_with', no_password: 'no_password',
  bad_request: 'host_mismatch', access_off: 'access_off', rate_limited: 'rate_limited',
  stale_settings: 'stale_settings', access_log_unavailable: 'upstream_error', upstream_error: 'upstream_error',
  unknown_code: 'upstream_error',
};
for (const [appCode, publicCode] of Object.entries(mappings)) {
  test(`maps app ${appCode} to ${publicCode}, omitting hostile upstream details`, async t => {
    const f = await fixture(t, { handler: request => request.tool === 'findLogins'
      ? { error: { code: appCode, message: `${TOKEN} ${PASSWORD} ${OTP}`, cause: { password: PASSWORD } } } : undefined });
    await rejectsCode(openVaultLogin(f.tab), publicCode);
    assert.equal(f.count('findLogins'), 1);
    assert.equal(f.count('getLogin'), 0);
  });
}

test('sign_in_with exposes read-only provider/account through the error boundary, without upstream details or retries', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'getLogin'
    ? { error: { code: 'sign_in_with', provider: 'github', account: 'provider@example.com', password: PASSWORD, message: TOKEN } } : undefined });
  await assert.rejects(openVaultLogin(f.tab), error => {
    assert.equal(error.code, 'sign_in_with');
    assert.equal(error.provider, 'github'); assert.equal(error.account, 'provider@example.com');
    for (const key of ['provider', 'account']) {
      assert.equal(Object.getOwnPropertyDescriptor(error, key).writable, false);
      assert.throws(() => { error[key] = 'changed'; }, TypeError);
    }
    assert.equal(error.password, undefined); assert.equal(error.cause, undefined);
    for (const secret of [TOKEN, PASSWORD]) assert.ok(!inspect(error).includes(secret));
    return true;
  });
  assert.equal(f.count('getLogin'), 1); assert.equal(f.count('getOneTimeCode'), 0);
});

for (const [payload, expected] of [
  [{ provider: 'google' }, { provider: 'google', account: 'default@example.com', accountDefaulted: true }],
  [{ provider: 'google', account: 'explicit@example.com' }, { provider: 'google', account: 'explicit@example.com' }],
  [{ provider: 'google', account: 'default@example.com' }, { provider: 'google', account: 'default@example.com' }],
  [{ provider: 'microsoft' }, { provider: 'microsoft' }],
]) {
  test(`provider account defaults: ${payload.provider}/${payload.account ?? 'no saved account'}`, async t => {
    const f = await fixture(t, { handler: request => request.tool === 'getLogin'
      ? { error: { code: 'sign_in_with', ...payload, accountDefaulted: true } } : undefined });
    await assert.rejects(openVaultLogin(f.tab), error => {
      assert.equal(error.code, 'sign_in_with');
      for (const key of ['provider', 'account', 'accountDefaulted']) {
        assert.equal(error[key], expected[key]);
        if (expected[key] !== undefined) assert.equal(Object.getOwnPropertyDescriptor(error, key).writable, false);
      }
      return true;
    });
    assert.equal(f.count('getLogin'), 1);
  });
}

test('provider errors omit unsafe/oversized details', async t => {
  const f = await fixture(t);
  for (const [payload, expected] of [
    [{ code: 'sign_in_with', provider: 'https://github.com', account: 'provider@example.com' }, {}],
    [{ code: 'sign_in_with', provider: 'a'.repeat(33) }, {}],
    [{ code: 'sign_in_with', provider: 'github', account: 'a'.repeat(255) }, { provider: 'github' }],
    [{ code: 'sign_in_with', provider: 'github', account: 'bad\naccount' }, { provider: 'github' }],
    [{ code: 'sign_in_with', provider: 'github', account: TOKEN }, { provider: 'github' }],
  ]) {
    f.setHandler(request => request.tool === 'getLogin' ? { error: payload } : undefined);
    await assert.rejects(openVaultLogin(f.tab), error => {
      assert.equal(error.code, payload.code);
      assert.equal(error.provider, expected.provider); assert.equal(error.account, expected.account);
      return true;
    });
  }
});

for (const [username, expected] of [
  ['Agent+test@example.com', 'Agent+test@example.com'],
  ['a'.repeat(254), 'a'.repeat(254)],
  ['bad\nusername', undefined],
  ['https://example.com', undefined],
  ['a'.repeat(255), undefined],
  [TOKEN, undefined],
  [undefined, undefined],
]) {
  test(`no_password exposes only the chosen validated username: ${username === undefined ? 'missing' : expected === undefined ? 'rejected' : 'valid'}`, async t => {
    const f = await fixture(t, { handler: request => {
      if (request.tool === 'findLogins') return { logins: [{ ...MATCH, username }] };
      if (request.tool === 'getLogin') return { error: { code: 'no_password',
        username: 'upstream@example.com', provider: 'github', account: 'provider@example.com',
        accountDefaulted: true, password: PASSWORD, message: TOKEN, other: 'upstream detail' } };
    } });
    await assert.rejects(openVaultLogin(f.tab), error => {
      assert.ok(error instanceof VaultLoginError);
      assert.equal(error.code, 'no_password');
      assert.equal(error.username, expected);
      assert.deepEqual(Object.keys(error), ['name', 'code', ...(expected === undefined ? [] : ['username'])]);
      if (expected !== undefined) {
        assert.equal(Object.getOwnPropertyDescriptor(error, 'username').writable, false);
        assert.throws(() => { error.username = 'changed'; }, TypeError);
      }
      for (const key of ['provider', 'account', 'accountDefaulted', 'password', 'cause', 'other'])
        assert.equal(error[key], undefined);
      for (const text of [error.message, error.stack, inspect(error), JSON.stringify(error)]) {
        for (const privateValue of [TOKEN, PASSWORD, 'upstream@example.com', 'upstream detail'])
          assert.ok(!text.includes(privateValue));
      }
      assert.match(error.message, /email/i);
      assert.ok(!error.message.includes('Ask the user'));
      return true;
    });
    assert.equal(f.count('getLogin'), 1);
    assert.equal(f.count('getOneTimeCode'), 0);
  });
}

for (const [mode, code] of [['off', 'access_off'], ['approval', 'approval_required']]) {
  test(`settings ${mode} refuses before releasing`, async t => {
    const f = await fixture(t, { handler: request => request.tool === 'getSettings' ? { ...SETTINGS, accessMode: mode } : undefined });
    await rejectsCode(openVaultLogin(f.tab), code);
    assert.equal(f.count('getLogin'), 0);
  });
}

test('stale getLogin refreshes settings and retries once with the new binding', async t => {
  let loginCalls = 0, settingsCalls = 0;
  const f = await fixture(t, { handler: request => {
    if (request.tool === 'getSettings') return { ...SETTINGS, revision: ++settingsCalls + 6 };
    if (request.tool === 'getLogin' && ++loginCalls === 1) return { error: { code: 'stale_settings' } };
  } });
  await openVaultLogin(f.tab);
  assert.equal(f.count('getLogin'), 2);
  assert.deepEqual(f.requests.filter(r => r.tool === 'getLogin').map(r => r.input.expectedRevision), [7, 8]);
});

test('stale settings refreshed to access off never trigger a second release', async t => {
  let settingsCalls = 0;
  const f = await fixture(t, { handler: request => {
    if (request.tool === 'getSettings') return { ...SETTINGS, accessMode: ++settingsCalls === 1 ? 'auto' : 'off' };
    if (request.tool === 'getLogin') return { error: { code: 'stale_settings' } };
  } });
  await rejectsCode(openVaultLogin(f.tab), 'access_off');
  assert.equal(f.count('getLogin'), 1);
});

test('repeated stale getLogin stops after one refresh; stale OTP is never retried', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'getLogin' ? { error: { code: 'stale_settings' } } : undefined });
  await rejectsCode(openVaultLogin(f.tab), 'stale_settings');
  assert.equal(f.count('getLogin'), 2);
  f.setHandler(undefined);
  const login = await openVaultLogin(f.tab);
  f.setHandler(request => request.tool === 'getOneTimeCode' ? { error: { code: 'stale_settings' } } : undefined);
  await rejectsCode(login.fillOneTimeCode(locator()), 'stale_settings');
  assert.equal(f.count('getOneTimeCode'), 1);
});

for (const tool of ['getLogin', 'getOneTimeCode']) {
  for (const failure of [{ _tag: 'ApprovalRequired' }, { status: 'approval-required' }, { error: { kind: 'approval_required' } }, { error: { code: 'rate_limited' } }]) {
    test(`${tool} does not retry ${JSON.stringify(failure)}`, async t => {
      const f = await fixture(t);
      let login;
      if (tool === 'getOneTimeCode') login = await openVaultLogin(f.tab);
      f.setHandler(request => request.tool === tool ? failure : undefined);
      await rejectsCode(tool === 'getLogin' ? openVaultLogin(f.tab) : login.fillOneTimeCode(locator()),
        failure.error?.code === 'rate_limited' ? 'rate_limited' : 'approval_required');
      assert.equal(f.count(tool), 1);
    });
  }
}

test('same-host fills re-read URL without re-releasing; new matching host is checked each time', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  f.setUrl('https://signin.example.net/auth');
  const field = locator();
  await login.fillPassword(field);
  await login.fillUsername(field);
  await login.fillOneTimeCode(field);
  assert.ok(f.requests.filter(r => r.tool === 'findLogins').slice(1).every(r => r.input.url === 'https://signin.example.net/auth'));
  assert.equal(f.requests.at(-2).input.url, 'https://signin.example.net/auth');
  assert.equal(f.count('getLogin'), 1);
  assert.equal(f.count('getOneTimeCode'), 1);
});

for (const operation of ['fillUsername', 'fillPassword', 'fillOneTimeCode']) {
  test(`${operation} refuses changed host without the same item, writes nothing`, async t => {
    const f = await fixture(t);
    const login = await openVaultLogin(f.tab);
    f.setUrl('https://example.org/');
    f.setHandler(request => request.tool === 'findLogins' ? { logins: [SECOND] } : undefined);
    const field = locator();
    await rejectsCode(login[operation](field), 'host_mismatch');
    assert.deepEqual(field.writes, []);
    assert.equal(f.count('getLogin'), 1);
    assert.equal(f.count('getOneTimeCode'), 0);
  });
}

for (const url of ['http://example.com/', 'http://localhost:9999/', 'http://localhost/',
  'http://evil.localhost:4788/', 'http://localhost.example.com:4788/', 'http://localhost.:4788/',
  'http://127.0.0.1:9999/', 'http://[::1]:4788/', 'http://user:pass@localhost:4788/',
  'file:///test', 'https://user:pass@example.com/', 'not a URL', undefined]) {
  test(`refuses unsafe initial page: ${url}`, async t => {
    const f = await fixture(t);
    f.setUrl(url);
    await rejectsCode(openVaultLogin(f.tab), 'host_mismatch');
    assert.equal(f.requests.length, 0);
  });
}

for (const host of ['localhost', '127.0.0.1']) {
  test(`Executor dashboard ${host}:4788 permits login and fills but refuses a port change`, async t => {
    const f = await fixture(t);
    const url = `http://${host}:4788/sign-in`;
    f.setUrl(url);
    const login = await openVaultLogin(f.tab), field = locator();
    assert.equal(login.info.host, host);
    assert.equal(f.requests.find(r => r.tool === 'findLogins').input.url, url);
    assert.equal(f.requests.find(r => r.tool === 'getLogin').input.url, url);
    await login.fillPassword(field);
    assert.deepEqual(field.writes, [PASSWORD]);
    await login.fillOneTimeCode(locator());
    assert.equal(f.count('getOneTimeCode'), 1);
    const requests = f.requests.length, blocked = locator();
    f.setUrl(`http://${host}:9999/sign-in`);
    await rejectsCode(login.fillPassword(blocked), 'host_mismatch');
    assert.deepEqual(blocked.writes, []);
    assert.equal(f.requests.length, requests);
  });
}

const CHANGED_ORIGINS = [
  ['localhost dashboard downgrade', 'https://localhost:9443/sign-in', 'http://localhost:4788/sign-in'],
  ['127.0.0.1 dashboard downgrade', 'https://127.0.0.1:9443/sign-in', 'http://127.0.0.1:4788/sign-in'],
  ['ordinary HTTPS port change', URL, 'https://example.com:8443/sign-in'],
];

for (const [name, initial, changed] of CHANGED_ORIGINS) {
  for (const source of ['original handle', 'lastVaultLogin', 'recentLogin reuse']) {
    test(`${name}: ${source} refuses an origin change without vault requests`, async t => {
      const f = await fixture(t);
      f.setUrl(initial);
      const original = await openVaultLogin(f.tab);
      const login = source === 'lastVaultLogin' ? lastVaultLogin()
        : source === 'recentLogin reuse' ? await openVaultLogin(f.tab) : original;
      assert.equal(login, original);
      const requests = f.requests.length, field = locator();
      f.setUrl(changed);
      await rejectsCode(login.fillPassword(field), 'host_mismatch');
      assert.deepEqual(field.writes, []);
      assert.equal(f.requests.length, requests);
      assert.equal(lastVaultLogin(), null);
    });
  }
  for (const operation of ['fillUsername', 'fillOneTimeCode']) {
    test(`${name}: ${operation} refuses an origin change without vault requests`, async t => {
      const f = await fixture(t);
      f.setUrl(initial);
      const login = await openVaultLogin(f.tab), field = locator();
      const requests = f.requests.length;
      f.setUrl(changed);
      await rejectsCode(login[operation](field), 'host_mismatch');
      assert.deepEqual(field.writes, []);
      assert.equal(f.requests.length, requests);
    });
  }
  test(`${name}: recentLogin does not bypass matching on a changed origin`, async t => {
    const f = await fixture(t);
    Object.assign(f.tab, { id: 'origin-recovery-tab', browserId: 'browser-a' });
    f.setUrl(initial);
    await openVaultLogin(f.tab);
    f.setUrl(changed);
    f.setHandler(request => request.tool === 'findLogins' ? { logins: [] } : undefined);
    await rejectsCode(openVaultLogin({ ...f.tab }), 'no_match');
    assert.equal(f.count('findLogins'), 2);
    assert.equal(f.count('getLogin'), 1);
    assert.equal(lastVaultLogin(), null);
  });
  test(`${name}: a newly matched origin gets its own handle and release`, async t => {
    const f = await fixture(t);
    f.setUrl(initial);
    const original = await openVaultLogin(f.tab);
    f.setUrl(changed);
    const next = await openVaultLogin(f.tab), field = locator();
    assert.notEqual(next, original);
    assert.equal(f.count('getLogin'), 2);
    assert.equal(f.requests.at(-1).input.url, changed);
    await next.fillPassword(field);
    assert.deepEqual(field.writes, [PASSWORD]);
  });
}

for (const timing of ['before release', 'during release', 'during fill']) {
  test(`Secret Key refuses a same-host port change ${timing}`, async t => {
    const f = await fixture(t);
    f.setUrl('https://my.1password.com/signin');
    const login = await openVaultLogin(f.tab), field = locator();
    const changed = 'https://my.1password.com:8443/signin';
    if (timing === 'before release') f.setUrl(changed);
    if (timing === 'during release') f.setHandler(request => {
      if (request.tool === 'getSecretKey') f.setUrl(changed);
    });
    if (timing === 'during fill') {
      const fill = field.fill;
      field.fill = async value => { await fill(value); f.setUrl(changed); };
    }
    await rejectsCode(login.fillSecretKey(field), timing === 'during fill' ? 'fill_uncertain' : 'host_mismatch');
    assert.deepEqual(field.writes, timing === 'during fill' ? [SECRET_KEY] : []);
    assert.equal(f.count('getSecretKey'), timing === 'before release' ? 0 : 1);
    assert.equal(lastVaultLogin(), null);
  });
}

test('refuses a downgrade on fill and navigation during OTP release', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  const field = locator();
  f.setUrl('http://example.com/');
  await rejectsCode(login.fillPassword(field), 'host_mismatch');
  f.setUrl(URL);
  const freshLogin = await openVaultLogin(f.tab);
  f.setHandler((request, defaults) => {
    if (request.tool === 'getOneTimeCode') { f.setUrl('https://evil.example/'); return defaults(request.tool); }
    if (request.tool === 'findLogins') return { logins: [] };
  });
  await rejectsCode(freshLogin.fillOneTimeCode(field), 'host_mismatch');
  assert.deepEqual(field.writes, []);
  assert.equal(f.count('getOneTimeCode'), 1);
});

test('navigation during a new-host match is refused before filling or releasing an OTP', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab), field = locator();
  f.setUrl('https://signin.example.net/');
  f.setHandler((request, defaults) => {
    if (request.tool === 'findLogins') f.setUrl('https://evil.example/');
    return defaults(request.tool, request.input);
  });
  await rejectsCode(login.fillOneTimeCode(field), 'host_mismatch');
  assert.deepEqual(field.writes, []);
  assert.equal(f.count('getOneTimeCode'), 0);
});

for (const operation of ['fillUsername', 'fillPassword', 'fillOneTimeCode']) {
  test(`${operation} discards plugin errors containing credential, token and nested cause`, async t => {
    const f = await fixture(t);
    const login = await openVaultLogin(f.tab);
    await rejectsCode(login[operation](locator({ throwFill: true })), 'fill_failed');
  });
}

test('AX exceptions and hostile getter exceptions are redacted', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  f.tab.ax.typeText = async (_, text) => { throw new Error(text + TOKEN); };
  await rejectsCode(login.fillPassword({ ax: 1 }), 'fill_failed');
  await rejectsCode(login.fillPassword({ get fill() { throw new Error(PASSWORD); } }), 'upstream_error');
  const freshLogin = await openVaultLogin(f.tab);
  f.tab.url = async () => { throw new Error(TOKEN + PASSWORD); };
  await rejectsCode(freshLogin.fillPassword(locator()), 'upstream_error');
});

test('read-back: changed value is unverified, empty field fails, evaluate returns only a length', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  for (const readBack of ['evaluate', 'inputValue']) {
    assert.deepEqual(await login.fillPassword(locator({ mismatch: true, readBack })),
      { filled: true, verified: false, fieldChangedValue: true });
    await rejectsCode(login.fillPassword(locator({ empty: true, readBack })), 'fill_failed');
  }
  const lengthOnly = locator();
  let returned;
  lengthOnly.evaluate = async fn => (returned = fn({ type: 'text', value: PASSWORD }));
  assert.deepEqual(await login.fillPassword(lengthOnly), { filled: true, verified: true });
  assert.deepEqual(returned, [PASSWORD.length, false]);
  // The Chrome plugin reads a filled password field as a placeholder.
  assert.deepEqual(await login.fillPassword(locator({ hidden: true })), { filled: true, verified: false });
  await rejectsCode(login.fillPassword(locator({ hidden: true, empty: true })), 'fill_failed');
  assert.deepEqual(await login.fillPassword(locator({ readBack: 'none' })), { filled: true, verified: false });
  const contentEditable = locator();
  contentEditable.evaluate = async fn => fn({});
  assert.deepEqual(await login.fillPassword(contentEditable), { filled: true, verified: false });
  const brokenReadBack = locator();
  brokenReadBack.evaluate = async () => { throw new Error(PASSWORD); };
  assert.deepEqual(await login.fillPassword(brokenReadBack), { filled: true, verified: false });
  assert.deepEqual(brokenReadBack.writes, [PASSWORD]);
});

for (const target of [null, {}, { ax: -1 }, { ax: 1.5 }, { ax: null }, { ax: 2, method: 'click' }]) {
  test(`bad target refuses before OTP release: ${JSON.stringify(target)}`, async t => {
    const f = await fixture(t);
    const login = await openVaultLogin(f.tab);
    await rejectsCode(login.fillOneTimeCode(target), 'bad_target');
    assert.equal(f.count('getOneTimeCode'), 0);
    assert.deepEqual(f.axWrites, []);
    assert.deepEqual(await login.fillPassword(locator()), { filled: true, verified: true }, 'the handle stays usable');
  });
}

test('missing AX capability is a bad target', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  delete f.tab.ax;
  await rejectsCode(login.fillPassword({ ax: 1 }), 'bad_target');
});

test('AX typing without pressKey to clear the field is a bad target, not an append', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  delete f.tab.ax.pressKey;
  await rejectsCode(login.fillPassword({ ax: 1 }), 'bad_target');
  assert.deepEqual(f.axWrites, []);
});

function typingLocator({ press = true } = {}) {
  let value = 'stale text';
  const calls = [];
  const result = {
    calls,
    async fill(text) { calls.push(['fill', text]); value = text; },
    async pressSequentially(text) { calls.push(['pressSequentially', text]); value += text; },
    evaluate: async fn => fn({ type: 'text', value }),
  };
  if (press) result.press = async key => {
    calls.push(['press', key]);
    if (key === 'Backspace') value = '';
  };
  return result;
}

test('locators that can type clear with keys, then type the value in chunks', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  const field = typingLocator();
  assert.deepEqual(await login.fillPassword(field), { filled: true, verified: true });
  const chunks = value => value.match(/.{1,16}/g).map(chunk => ['pressSequentially', chunk]);
  assert.deepEqual(field.calls, [['press', 'ControlOrMeta+a'], ['press', 'Backspace'], ...chunks(PASSWORD)]);
  // No press() clears with an empty fill, which carries no secret.
  const noPress = typingLocator({ press: false });
  assert.deepEqual(await login.fillUsername(noPress), { filled: true, verified: true });
  assert.deepEqual(noPress.calls, [['fill', ''], ...chunks(MATCH.username)]);
  // A field that drops typed keys gets the value injected (TikTok's sign-up).
  const deaf = typingLocator();
  deaf.pressSequentially = async text => { deaf.calls.push(['pressSequentially', text]); };
  assert.deepEqual(await login.fillUsername(deaf), { filled: true, verified: true });
  assert.deepEqual(deaf.calls.at(-1), ['fill', MATCH.username]);
});

test('a one-time code fills an array of box locators one character each, checking the page before each box', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  const boxes = Array.from(OTP, () => typingLocator());
  assert.deepEqual(await login.fillOneTimeCode(boxes), { filled: true, verified: false });
  // Each box clears with an empty fill, never Backspace, then types its character.
  boxes.forEach((box, i) => assert.deepEqual(box.calls, [['fill', ''], ['pressSequentially', OTP[i]]], `box ${i}`));
  // Boxes that drop keys never get the code injected: a code field can submit itself and empty.
  const deaf = Array.from(OTP, () => typingLocator());
  deaf.forEach(box => { box.pressSequentially = async text => { box.calls.push(['pressSequentially', text]); }; });
  await (await openVaultLogin((await fixture(t)).tab)).fillOneTimeCode(deaf).catch(() => {});
  deaf.forEach((box, i) => assert.deepEqual(box.calls, [['fill', ''], ['pressSequentially', OTP[i]]], `deaf box ${i}`));
  // A page move stops typing at the next box.
  const g = await fixture(t);
  const moving = Array.from(OTP, () => typingLocator());
  const press = moving[1].pressSequentially;
  moving[1].pressSequentially = async text => { await press(text); g.setUrl('https://other.example/otp'); };
  await rejectsCode((await openVaultLogin(g.tab)).fillOneTimeCode(moving), 'host_mismatch');
  assert.deepEqual(moving.slice(2).map(box => box.calls.filter(([kind]) => kind === 'pressSequentially')), [[], [], [], []]);
  // A count that doesn't match the code types nothing; arrays are for codes only.
  const h = await fixture(t);
  const short = Array.from(OTP.slice(1), () => typingLocator());
  const kept = await openVaultLogin(h.tab);
  await rejectsCode(kept.fillOneTimeCode(short), 'bad_target');
  assert.ok(short.every(box => !box.calls.length));
  assert.deepEqual(await kept.fillOneTimeCode(Array.from(OTP, () => typingLocator())), { filled: true, verified: false });
  await rejectsCode((await openVaultLogin(h.tab)).fillPassword(Array.from(PASSWORD, () => typingLocator())), 'bad_target');
});

test('typing stops at once when the page moves after the first chunk', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  const field = typingLocator();
  const press = field.pressSequentially;
  field.pressSequentially = async text => { await press(text); f.setUrl('https://other.example/sign-in'); };
  const value = 'x'.repeat(40);
  f.setHandler((request, defaults) => request.tool === 'getLoginFields'
    ? { fields: [{ label: 'Company ID', value }] } : undefined);
  await rejectsCode(login.fillField('Company ID', field), 'host_mismatch');
  assert.deepEqual(field.calls.filter(([kind]) => kind === 'pressSequentially'), [['pressSequentially', 'x'.repeat(16)]]);
});

test('AX typing does not start when the page moves during the clearing keys', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  const pressKey = f.tab.ax.pressKey;
  f.tab.ax.pressKey = async (index, key) => { await pressKey(index, key); if (key === 'BackSpace') f.setUrl('https://other.example/'); };
  await rejectsCode(login.fillPassword({ ax: 1 }), 'host_mismatch');
  assert.deepEqual(f.axWrites.map(write => write.method), ['pressKey', 'pressKey']);
});

test('typed values with control characters are refused before any key; setValue still injects', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  const value = 'ID\n12345';
  f.setHandler((request, defaults) => request.tool === 'getLoginFields'
    ? { fields: [{ label: 'Company ID', value }] } : undefined);
  await assert.rejects(login.fillField('Company ID', { ax: 1 }), error => {
    assert.equal(error.code, 'control_characters');
    assert.ok(!inspect(error, { showHidden: true }).includes(value));
    return true;
  });
  const field = typingLocator();
  await rejectsCode(login.fillField('Company ID', field), 'control_characters');
  assert.deepEqual(field.calls, []);
  assert.deepEqual(f.axWrites, []);
  assert.deepEqual(await login.fillField('Company ID', { ax: 1, method: 'setValue' }), { filled: true, verified: false });
  assert.deepEqual(f.axWrites, [{ method: 'setValue', index: 1, value }]);
});

test('type-fill refuses control characters before any call, without the value', async () => {
  const { targetWriter, TypingRefused } = await import('../scripts/type-fill.mjs');
  const calls = [];
  const tab = { ax: { pressKey: async () => calls.push('pressKey'), typeText: async () => calls.push('typeText'),
    setValue: async (_, value) => calls.push(['setValue', value]) } };
  let checks = 0;
  const check = async () => { checks++; };
  for (const value of ['a\tb', 'a\rb', 'a\u0000b', 'a\u007fb']) {
    for (const target of [{ ax: 1 }, typingLocator()]) {
      await assert.rejects(targetWriter(tab, target, { check })(value), error => {
        assert.ok(error instanceof TypingRefused);
        assert.ok(!error.message.includes(value) && !error.stack.includes(value));
        return true;
      });
      if (target.calls) assert.deepEqual(target.calls, []);
    }
  }
  assert.deepEqual(calls, []);
  assert.equal(checks, 0);
  await targetWriter(tab, { ax: 1, method: 'setValue' })('a\nb');
  assert.deepEqual(calls, [['setValue', 'a\nb']]);
});

test('long values type in 16-character chunks without splitting a character', async () => {
  const { targetWriter } = await import('../scripts/type-fill.mjs');
  const field = typingLocator();
  const value = 'é'.repeat(15) + '😀' + 'x'.repeat(20);
  await targetWriter(null, field)(value);
  const typedChunks = field.calls.filter(([kind]) => kind === 'pressSequentially').map(([, text]) => text);
  assert.deepEqual(typedChunks, ['é'.repeat(15) + '😀', 'x'.repeat(16), 'x'.repeat(4)]);
  assert.equal(typedChunks.join(''), value);
});

test('near-expiry OTP waits for next period, then releases exactly once more', async t => {
  let calls = 0;
  const times = [];
  const f = await fixture(t, { handler: request => {
    if (request.tool !== 'getOneTimeCode') return;
    times.push(performance.now());
    return ++calls === 1 ? { code: OTP, expiresInSeconds: 0.05 } : { code: NEXT_OTP, expiresInSeconds: 30 };
  } });
  const login = await openVaultLogin(f.tab), field = locator();
  await login.fillOneTimeCode(field);
  assert.deepEqual(field.writes, [NEXT_OTP]);
  assert.ok(times[1] - times[0] >= 150);
  assert.equal(f.count('getOneTimeCode'), 2);
});

test('unknown OTP expiry is not guessed; repeated short expiry stops at two releases', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'getOneTimeCode' ? { code: OTP } : undefined });
  const login = await openVaultLogin(f.tab), field = locator();
  await login.fillOneTimeCode(field);
  assert.equal(f.count('getOneTimeCode'), 1);
  f.setHandler(request => request.tool === 'getOneTimeCode' ? { code: OTP, expiresInSeconds: 0 } : undefined);
  await rejectsCode(login.fillOneTimeCode(field), 'unavailable');
  assert.equal(f.count('getOneTimeCode'), 3); // one intended use, then one bounded next-period use
  assert.deepEqual(field.writes, [OTP]);
});

test('no OTP on item refuses without releasing', async t => {
  const f = await fixture(t, { handler: request => request.tool === 'getLogin'
    ? { username: MATCH.username, password: PASSWORD, hasOneTimeCode: false } : undefined });
  const login = await openVaultLogin(f.tab);
  await rejectsCode(login.fillOneTimeCode(locator()), 'unavailable');
  assert.equal(f.count('getOneTimeCode'), 0);
});

test('redirect is refused without contacting its destination or retrying release', async t => {
  const f = await fixture(t);
  f.setHandler((request, defaults, res) => {
    if (request.tool === 'getLogin') {
      res.writeHead(307, { Location: `${f.base}/redirect-destination` });
      res.end();
    }
  });
  await rejectsCode(openVaultLogin(f.tab), 'upstream_error');
  assert.equal(f.count('getLogin'), 1);
  assert.equal(f.requests.length, 3);
});

for (const variant of ['missing', 'empty', 'whitespace-inside', 'non-ascii', 'invalid-utf8', 'permissions', 'directory', 'symlink', 'oversize']) {
  test(`missing or malformed token file: ${variant}`, async t => {
    const f = await fixture(t);
    if (variant === 'missing') await rm(f.tokenFile);
    if (variant === 'empty') await writeFile(f.tokenFile, '');
    if (variant === 'whitespace-inside') await writeFile(f.tokenFile, 'two tokens');
    if (variant === 'non-ascii') await writeFile(f.tokenFile, 'tokén');
    if (variant === 'invalid-utf8') await writeFile(f.tokenFile, Buffer.from([0xff]));
    if (variant === 'permissions') await chmod(f.tokenFile, 0o644);
    if (variant === 'directory') process.env.EXECUTOR_TOKEN_FILE = f.dir;
    if (variant === 'symlink') { const path = join(f.dir, 'linked'); await symlink(f.tokenFile, path); process.env.EXECUTOR_TOKEN_FILE = path; }
    if (variant === 'oversize') await writeFile(f.tokenFile, 'x'.repeat(16385));
    await rejectsCode(openVaultLogin(f.tab), 'no_token');
    assert.equal(f.requests.length, 0);
  });
}

for (const base of ['http://example.com', 'ftp://localhost/', 'https://user:pass@example.com', 'https://example.com/?query', 'https://example.com/#fragment', 'https://example.com:bad', 'not-a-url']) {
  test(`rejects unsafe Executor base URL without echoing it: ${base}`, async t => {
    const f = await fixture(t);
    process.env.EXECUTOR_URL = base;
    await rejectsCode(openVaultLogin(f.tab), 'upstream_error');
    assert.equal(f.requests.length, 0);
  });
}

test('unconfigured or invalid organization and app IDs reject before contacting Executor', async t => {
  const f = await fixture(t);
  for (const key of ['EXECUTOR_ORG', 'EXECUTOR_LOGIN_APP']) {
    const previous = process.env[key];
    delete process.env[key];
    await rejectsCode(openVaultLogin(f.tab), 'upstream_error');
    process.env[key] = '../other';
    await rejectsCode(openVaultLogin(f.tab), 'upstream_error');
    process.env[key] = previous;
  }
  assert.equal(f.requests.length, 0);
});

test('Executor transport failure explains direct-tool fallback without retry', async t => {
  const f = await fixture(t);
  f.setHandler((request, defaults, res) => { res.destroy(); });
  await assert.rejects(openVaultLogin(f.tab), error => {
    assert.ok(error instanceof VaultLoginError);
    assert.equal(error.code, 'executor_unreachable');
    assert.match(error.message, /Executor onepassword-logins tools directly/);
    return true;
  });
  assert.equal(f.requests.length, 1);
});

test('transport failure during a release is terminal and never invites a second fetch', async t => {
  const f = await fixture(t);
  f.setHandler((request, defaults, res) => { if (request.tool === 'getLogin') res.destroy(); });
  await assert.rejects(openVaultLogin(f.tab), error => {
    assert.equal(error.code, 'release_uncertain');
    assert.doesNotMatch(error.message, /tools directly/);
    return true;
  });
  assert.equal(f.count('getLogin'), 1);
  f.setHandler((request, defaults, res) => { if (request.tool === 'getOneTimeCode') res.destroy(); });
  const login = await openVaultLogin(f.tab);
  await rejectsCode(login.fillOneTimeCode(locator()), 'release_uncertain');
  assert.equal(f.count('getOneTimeCode'), 1);
  // After a release, a failed match check on a new host is terminal too.
  const freshLogin = await openVaultLogin(f.tab);
  f.setUrl('https://login.example.com/step-two');
  f.setHandler((request, defaults, res) => { if (request.tool === 'findLogins') res.destroy(); });
  const field = locator();
  await assert.rejects(freshLogin.fillPassword(field), error => {
    assert.equal(error.code, 'release_uncertain');
    assert.doesNotMatch(error.message, /tools directly/);
    return true;
  });
  assert.deepEqual(field.writes, []);
});

test('browser refusals are terminal for locator and AX fills, without upstream detail', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  const refused = locator();
  refused.fill = async text => { throw new Error(`Blocked by site policy: ${text} ${TOKEN}`); };
  await rejectsCode(login.fillPassword(refused), 'browser_refused');
  const axLogin = await openVaultLogin(f.tab);
  f.tab.ax.setValue = async () => { throw Object.assign(new Error('no'), { code: 'PERMISSION_DENIED' }); };
  await rejectsCode(axLogin.fillPassword({ ax: 1, method: 'setValue' }), 'browser_refused');
  const hostileLogin = await openVaultLogin(f.tab);
  f.tab.ax.typeText = async () => { throw { get message() { throw new Error(PASSWORD); } }; };
  await rejectsCode(hostileLogin.fillPassword({ ax: 1, method: 'typeText' }), 'fill_failed');
});

test('node_repl environment overrides work without a node:process import', async t => {
  const f = await fixture(t);
  const saved = globalThis.nodeRepl;
  globalThis.nodeRepl = { env: { EXECUTOR_URL: f.base, EXECUTOR_ORG: 'test-org',
    EXECUTOR_LOGIN_APP: 'app_test_login', EXECUTOR_TOKEN_FILE: f.tokenFile } };
  t.after(() => { if (saved === undefined) delete globalThis.nodeRepl; else globalThis.nodeRepl = saved; });
  process.env.EXECUTOR_URL = 'http://example.net';
  await openVaultLogin(f.tab);
  assert.equal(f.count('getLogin'), 1);
});

for (const flushHeaders of [false, true]) {
  test(`30 s deadline covers ${flushHeaders ? 'response body' : 'request'} without retrying release`, async t => {
    const f = await fixture(t);
    const timeout = AbortSignal.timeout;
    t.mock.method(AbortSignal, 'timeout', milliseconds => {
      assert.equal(milliseconds, 30000);
      return timeout(80);
    });
    f.setHandler((request, defaults, res) => {
      if (request.tool !== 'getLogin') return;
      if (flushHeaders) { res.writeHead(200, { 'Content-Type': 'application/json' }); res.flushHeaders(); }
      return new Promise(() => {});
    });
    await rejectsCode(openVaultLogin(f.tab), 'release_uncertain');
    assert.equal(f.count('getLogin'), 1);
  });
}

for (const status of [400, 403, 429]) {
  test(`HTTP ${status} approval required is not retried`, async t => {
    const f = await fixture(t, { handler: (request, defaults, res) => {
      if (request.tool !== 'getLogin') return;
      res.statusCode = status;
      return { _tag: 'ApprovalRequired', message: TOKEN + PASSWORD };
    } });
    await rejectsCode(openVaultLogin(f.tab), 'approval_required');
    assert.equal(f.count('getLogin'), 1);
  });
}

test('HTTP 429 is rate_limited even without an app code, and never retried', async t => {
  const f = await fixture(t, { handler: (request, defaults, res) => {
    if (request.tool !== 'getLogin') return;
    res.statusCode = 429;
    return {};
  } });
  await rejectsCode(openVaultLogin(f.tab), 'rate_limited');
  assert.equal(f.count('getLogin'), 1);
});

test('non-JSON HTTP 429 remains rate_limited and is never retried', async t => {
  const f = await fixture(t, { handler: (request, defaults, res) => {
    if (request.tool !== 'getLogin') return;
    res.writeHead(429);
    res.end('Rate limited');
  } });
  await rejectsCode(openVaultLogin(f.tab), 'rate_limited');
  assert.equal(f.count('getLogin'), 1);
});

for (const tool of ['getSettings', 'findLogins', 'getLogin', 'getOneTimeCode']) {
  test(`malformed ${tool} response is safely rejected without retry`, async t => {
    const f = await fixture(t);
    let login;
    if (tool === 'getOneTimeCode') login = await openVaultLogin(f.tab);
    f.setHandler(request => request.tool === tool ? { arbitrary: TOKEN + PASSWORD + OTP } : undefined);
    await rejectsCode(login ? login.fillOneTimeCode(locator()) : openVaultLogin(f.tab), 'upstream_error');
    assert.equal(f.count(tool), 1);
  });
}


test('forgetVaultLogin revokes only the matching cached item and its previous handle', async t => {
  const f = await fixture(t);
  const login = await openVaultLogin(f.tab);
  assert.equal(vaultLogin.forgetVaultLogin(OTHER_ITEM), false);
  assert.equal(lastVaultLogin(), login);
  assert.equal(vaultLogin.forgetVaultLogin(ITEM), true);
  assert.equal(lastVaultLogin(), null);
  await rejectsCode(login.fillPassword(locator()), 'unavailable');
  assert.notEqual(await openVaultLogin(f.tab), login);
  assert.equal(f.count('getLogin'), 2);
});

test('confirm invalidates cached credentials so same-tab sign-in releases the new password', async t => {
  const f = await fixture(t);
  const oldLogin = await openVaultLogin(f.tab);
  let password = PASSWORD;
  const original = { id: ITEM, title: MATCH.title, category: 'LOGIN', urls: [{ href: URL }], fields: [
    { id: 'username', label: 'username', type: 'STRING', value: MATCH.username },
    { id: 'password', label: 'password', type: 'CONCEALED', value: PASSWORD },
  ] };
  const replacement = { ...structuredClone(original), id: OTHER_ITEM, title: MATCH.title + ' (new password)' };
  const nextPassword = PASSWORD + '-changed';
  process.env.ALLOW_PASSWORD_ARGV = '1';
  const saved = await createVaultPassword({ tab: f.tab, username: MATCH.username, itemId: ITEM }, {
    tokenFile: f.tokenFile,
    runOp: async (_file, argv) => {
      if (argv[0] === 'read') return nextPassword;
      if (argv[1] === 'get') return JSON.stringify(original);
      if (argv[1] === 'create') return JSON.stringify(replacement);
      if (argv[1] === 'edit' && argv.some(arg => arg.startsWith('password='))) {
        password = argv.find(arg => arg.startsWith('password=')).slice('password='.length);
        original.fields.find(field => field.id === 'password').value = password;
        return JSON.stringify(original);
      }
      if (argv[1] === 'delete') return '';
      return JSON.stringify(replacement);
    },
  });
  assert.equal(lastVaultLogin(), oldLogin);
  f.setHandler(request => request.tool === 'getLogin'
    ? { username: MATCH.username, password, hasOneTimeCode: false } : undefined);
  await saved.confirm();
  assert.equal(lastVaultLogin(), null);
  await rejectsCode(oldLogin.fillPassword(locator()), 'unavailable');
  const nextLogin = await openVaultLogin(f.tab);
  assert.notEqual(nextLogin, oldLogin);
  const target = locator();
  await nextLogin.fillPassword(target);
  assert.deepEqual(target.writes, [nextPassword]);
  assert.equal(f.count('getLogin'), 2);
});

test('forgetVaultLogin revokes every live handle for an item, including earlier tabs', async t => {
  const f = await fixture(t);
  const first = await openVaultLogin(f.tab);
  const second = await openVaultLogin({ ...f.tab });
  assert.notEqual(first, second);
  assert.equal(vaultLogin.forgetVaultLogin(ITEM), true);
  await rejectsCode(first.fillPassword(locator()), 'unavailable');
  await rejectsCode(second.fillPassword(locator()), 'unavailable');
  assert.equal(lastVaultLogin(), null);
});
