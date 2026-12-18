import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { chmod, mkdir, mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { inspect } from 'node:util';
import { waitForEmailCode, lastEmailCode, inspectSignInEmail, EmailCodeError, EMAIL_CODE_ERROR_CODES } from '../scripts/email-code.mjs';

const CODE = '785104';
const TOKEN = 'email-test-executor-token';
const LINK = 'https://www.samplebrand.com/verify-email?token=private-test-link';
const ACCOUNT = 'user@example.com';

function message(overrides = {}) {
  return { messageId: 'message-1', from: 'SampleBrand <donotreply@samplebrand.com>',
    subject: 'Verify your email', body: `Your verification code is: ${CODE}`,
    received: Date.now() + 1000, dkim: 'mx.google.com; dkim=pass header.d=samplebrand.com', ...overrides };
}

async function fixture(t, messages = [message()], handler) {
  const dir = await mkdtemp(join(tmpdir(), 'email-code-test-'));
  const tokenFile = join(dir, 'token');
  const config = join(dir, '.config/agents/email-code.json');
  await mkdir(join(dir, '.config/agents'), { recursive: true });
  await writeFile(config, JSON.stringify({ app: 'app_gmail', defaultAccount: ACCOUNT, accounts: {
    'user@example.com': 'acc_user', 'shared@example.com': 'acc_shared', 'secondary@example.com': 'acc_secondary',
    'alerts@example.com': 'acc_alerts', 'billing@example.com': 'acc_billing',
  } }), { mode: 0o600 });
  await writeFile(tokenFile, TOKEN, { mode: 0o600 });
  const requests = [];
  const server = createServer(async (req, res) => {
    let body = '';
    for await (const chunk of req) body += chunk;
    const request = JSON.parse(body);
    requests.push({ ...request, path: req.url });
    assert.equal(req.headers.authorization, `Bearer ${TOKEN}`);
    const custom = await handler?.(request, res);
    if (res.writableEnded) return;
    let result = custom;
    if (!result && request.tool === 'search') result = { threads: messages.length ? [{ threadId: 'thread-1' }] : [], errors: [] };
    if (!result && request.tool === 'readThread') result = { messages: messages.map(({ messageId, subject, body }) => ({ messageId, subject, body })) };
    if (!result && request.tool === 'api.users.gmailUsersMessagesGet') {
      const msg = messages.find(m => m.messageId === request.input.input.path.id);
      result = { internalDate: String(msg.received), payload: { headers: [
        { name: 'From', value: msg.from },
        ...(msg.dkim === undefined ? [] : [{ name: 'Authentication-Results', value: msg.dkim }]),
      ] } };
    }
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify(result ?? { error: { code: 'upstream_error' } }));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const saved = {};
  for (const key of ['HOME', 'EXECUTOR_URL', 'EXECUTOR_ORG', 'EXECUTOR_TOKEN_FILE']) saved[key] = process.env[key];
  Object.assign(process.env, { HOME: dir, EXECUTOR_URL: `http://127.0.0.1:${server.address().port}`, EXECUTOR_ORG: 'test-org', EXECUTOR_TOKEN_FILE: tokenFile });
  t.after(async () => {
    for (const [key, value] of Object.entries(saved)) { if (value === undefined) delete process.env[key]; else process.env[key] = value; }
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
    await rm(dir, { recursive: true, force: true });
  });
  let url = 'https://samplebrand.co.uk/sso/Login';
  const writes = [], navigations = [], axCalls = [];
  const tab = { url: async () => url,
    ax: { setValue: async (...args) => { axCalls.push(['setValue', ...args]); writes.push(args); },
      typeText: async (...args) => { axCalls.push(['typeText', ...args]); writes.push(args); },
      pressKey: async (...args) => { axCalls.push(['pressKey', ...args]); } },
    goto: async value => { navigations.push(value); } };
  return { tab, config, requests, writes, navigations, axCalls, setUrl: value => { url = value; },
    options: { site: tab, since: new Date(), timeoutMs: 0 } };
}

async function fails(options, code) {
  await assert.rejects(waitForEmailCode(options), error => {
    assert.ok(error instanceof EmailCodeError);
    assert.equal(error.code, code);
    for (const secret of [CODE, TOKEN, LINK]) assert.ok(!inspect(error, { showHidden: true }).includes(secret));
    assert.equal(error.cause, undefined);
    return true;
  });
}

test('lost caller binding recovers the same handle without a second poll', async t => {
  const f = await fixture(t);
  await assert.rejects(async () => {
    await waitForEmailCode(f.options);
    throw new Error('Later code in the caller cell failed');
  });
  const email = lastEmailCode();
  assert.ok(email);
  const requests = f.requests.length;
  assert.equal(await waitForEmailCode({ ...f.options, since: new Date(+f.options.since) }), email);
  assert.equal(f.requests.length, requests);
  await email.fill({ ax: 1 });
});

test('AX code fills clear and type by default; explicit setValue still injects', async t => {
  const f = await fixture(t);
  await (await waitForEmailCode(f.options)).fill({ ax: 3 });
  await (await waitForEmailCode({ ...f.options, since: new Date(+f.options.since) })).fill({ ax: 4, method: 'setValue' });
  assert.deepEqual(f.axCalls, [['pressKey', 3, 'ctrl+a'], ['pressKey', 3, 'BackSpace'], ['typeText', 3, CODE],
    ['setValue', 4, CODE]]);
});

test('AX code typing does not start when the tab moves during the clearing keys', async t => {
  const f = await fixture(t);
  const email = await waitForEmailCode(f.options);
  const pressKey = f.tab.ax.pressKey;
  f.tab.ax.pressKey = async (...args) => { await pressKey(...args); if (args[1] === 'BackSpace') f.setUrl('https://evil.example/'); };
  await assert.rejects(email.fill({ ax: 3 }), { code: 'host_mismatch' });
  assert.deepEqual(f.axCalls.map(([method]) => method), ['pressKey', 'pressKey']);
});

test('a different host starts a fresh email flow', async t => {
  const f = await fixture(t);
  const email = await waitForEmailCode(f.options);
  f.setUrl('https://www.samplebrand.com/sign-in');
  const next = await waitForEmailCode(f.options);
  assert.notEqual(next, email);
  assert.equal(lastEmailCode(), next);
  assert.equal(f.requests.filter(r => r.tool === 'search').length, 2);
});

for (const browserId of [undefined, 'browser-a']) {
  test(`re-acquired logical tab reuses the email handle (browser: ${browserId ?? 'unavailable'})`, async t => {
    const f = await fixture(t);
    Object.assign(f.tab, { id: `recovered-email-tab-${browserId ?? 'no-browser'}`, browserId });
    const email = await waitForEmailCode(f.options);
    const requests = f.requests.length;
    assert.equal(await waitForEmailCode({ ...f.options, site: { ...f.tab } }), email);
    assert.equal(f.requests.length, requests);
    assert.equal(f.requests.filter(r => r.tool === 'search').length, 1);
    await email.fill({ ax: 1 });
    f.setUrl('https://www.samplebrand.com/sign-in');
    await assert.rejects(email.fill({ ax: 1 }), { code: 'host_mismatch' });
  });
}

test('logical email recovery still requires the same account and since', async t => {
  const f = await fixture(t);
  f.tab.id = 'account-and-since-email-tab';
  const email = await waitForEmailCode(f.options);
  const since = new Date(+f.options.since + 1);
  const next = await waitForEmailCode({ ...f.options, site: { ...f.tab }, since });
  assert.notEqual(next, email);
  const otherAccount = await waitForEmailCode({ ...f.options, site: { ...f.tab }, since, account: 'shared@example.com' });
  assert.notEqual(otherAccount, next);
  assert.equal(f.requests.filter(r => r.tool === 'search').length, 3);
});

test('logical email recovery isolates tab ids, browsers, hosts and absent ids', async t => {
  const f = await fixture(t);
  Object.assign(f.tab, { id: 'isolated-email-tab', browserId: 'browser-a' });
  let previous = await waitForEmailCode(f.options);
  for (const site of [
    { ...f.tab, id: 'other-email-tab' },
    { ...f.tab, id: 'other-email-tab', browserId: 'browser-b' },
    { ...f.tab, id: 'other-email-tab', browserId: 'browser-b', url: async () => 'https://www.samplebrand.com/sign-in' },
    { ...f.tab, id: undefined },
    { ...f.tab, id: undefined },
  ]) {
    const next = await waitForEmailCode({ ...f.options, site });
    assert.notEqual(next, previous);
    previous = next;
  }
  assert.equal(f.requests.filter(r => r.tool === 'search').length, 6);
});

test('email recovery expires after ten minutes, clears and polls anew', async t => {
  const f = await fixture(t);
  const email = await waitForEmailCode(f.options);
  const now = Date.now();
  t.mock.method(Date, 'now', () => now + 600001);
  assert.equal(lastEmailCode(), null);
  await assert.rejects(email.fill({ ax: 1 }), { code: 'no_email' });
  assert.notEqual(await waitForEmailCode(f.options), email);
  assert.equal(f.requests.filter(r => r.tool === 'search').length, 2);
});

test('terminal email fill failure clears recovery and disables the handle', async t => {
  const f = await fixture(t);
  const email = await waitForEmailCode(f.options);
  await assert.rejects(email.fill({ fill: async () => { throw new Error('Permission denied'); } }), { code: 'browser_refused' });
  assert.equal(lastEmailCode(), null);
  await assert.rejects(email.fill({ ax: 1 }), { code: 'no_email' });
});

test('SampleBrand cross-TLD sender, DKIM and receipt time; no code in handle or info', async t => {
  const f = await fixture(t);
  const email = await waitForEmailCode(f.options);
  assert.equal(email.info.senderDomain, 'samplebrand.com');
  assert.equal(email.info.dkim, 'pass');
  assert.equal(email.info.kind, 'code');
  assert.equal(email.info.account, ACCOUNT);
  assert.equal(JSON.stringify(email), '{}');
  for (const secret of [CODE, TOKEN]) assert.ok(!inspect(email, { showHidden: true }).includes(secret));
  assert.ok(!JSON.stringify(email.info).includes(CODE));
  await email.fill({ fill: async value => f.writes.push(value) });
  await email.fill({ ax: 2, method: 'typeText' });
  assert.deepEqual(f.writes, [CODE, [2, CODE]]);
  assert.ok(f.requests.every(r => r.path.endsWith('/apps/app_gmail/tools/call')));
  assert.deepEqual([...new Set(f.requests.map(r => r.tool))], ['search', 'readThread', 'api.users.gmailUsersMessagesGet']);
  assert.equal(f.requests[0].input.account, ACCOUNT);
});

test('lookalike sender and unrelated verification links fail closed', async t => {
  const f = await fixture(t, [message({ from: 'SampleBrand <login@samplebrand-secure.com>' })]);
  await fails(f.options, 'sender_mismatch');
});

test('foreign-domain verification link is refused', async t => {
  const f = await fixture(t, [message({ body: 'Verify your email: https://evil.example/verify?token=private-test-link' })]);
  await fails(f.options, 'sender_mismatch');
});

test('old mail and mail before trigger are ignored; receipt time is authoritative', async t => {
  const f = await fixture(t, [message({ received: Date.now() - 901000 })]);
  await fails(f.options, 'no_email');
  // A site that mails from another domain needs sender; the message says so.
  await assert.rejects(waitForEmailCode(f.options), error => /\bsender\b/.test(error.message));
  f.options.since = new Date(Date.now() - 1000);
  await fails(f.options, 'no_email');
});

test('mail stamped up to 10 seconds before since is accepted (whole-second Gmail stamps)', async t => {
  for (const offset of [0, 400, 999, 5000, 9999]) {
    const since = new Date(Date.now() - 1000);
    const f = await fixture(t, [message({ received: +since - offset })]);
    f.tab.id = `skew-tab-${offset}`;
    f.options.since = since;
    assert.equal((await waitForEmailCode(f.options)).info.kind, 'code', `offset ${offset}`);
  }
});

test('mail received before the trigger is ignored, even by seconds', async t => {
  const f = await fixture(t, [message({ received: Date.now() - 20000 })]);
  await fails(f.options, 'no_email');
  f.options.since = new Date(Date.now() - 21000);
  assert.equal((await waitForEmailCode(f.options)).info.kind, 'code');
});

test('transactional codes and links work without an approval flag', async t => {
  for (const [subject, body] of [['Confirm your withdrawal', `Confirm your withdrawal request: ${LINK}`],
    ['Order confirmation', `Your verification code to confirm the order and log in: ${CODE}`],
    ['Confirm payment', `Your verification code to confirm payment: ${CODE}`],
    ['Confirm signature', `Your verification code to sign the document: ${CODE}`],
    ['Password reset', `Your verification code to reset your password: ${CODE}`],
    ['Change your email', `Your verification code to change your email: ${CODE}`],
    ['Verify your email', 'Sign in to continue: https://www.samplebrand.com/confirm-withdrawal?verify=1'],
    ['Verify your email', `Sign in to verify: ${LINK}\n\n${'Account news. '.repeat(30)}This also confirms your pending transfer.`]]) {
    const f = await fixture(t, [message({ subject, body })]);
    const email = await waitForEmailCode(f.options);
    assert.equal(Object.hasOwn(email.info, 'approved'), false);
    if (email.info.kind === 'code') {
      await email.fill({ ax: 1 });
      assert.deepEqual(f.writes, [[1, CODE]]);
    } else {
      await email.openLink(f.tab);
      assert.equal(f.navigations.length, 1);
      assert.ok(body.includes(f.navigations[0]));
    }
  }
});

test('email error codes no longer include a sign-in wording refusal', () => {
  assert.ok(!EMAIL_CODE_ERROR_CODES.includes('not_sign_in'));
});

const APPROVED = 'Sign a sample document';
const sampleSignerMessage = (overrides = {}) => message({
  from: 'SampleSigner <certificados@samplesigner.cl>',
  subject: 'Código de seguridad para confirmar firma y pago',
  body: `Tu código de seguridad para confirmar el certificado de firma es: ${CODE}`,
  dkim: 'mx.google.com; dkim=pass header.d=samplesigner.cl',
  ...overrides,
});

test('legacy approved option remains accepted and hidden for transactional mail', async t => {
  const f = await fixture(t, [sampleSignerMessage()]);
  f.setUrl('https://samplesigner.cl/firmar');
  const email = await waitForEmailCode({ ...f.options, approved: APPROVED });
  assert.equal(email.info.approved, true);
  await email.fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, CODE]]);
  for (const value of [inspect(email, { showHidden: true }), JSON.stringify(email), JSON.stringify(email.info)]) {
    for (const secret of [APPROVED, CODE, TOKEN]) assert.ok(!value.includes(secret));
  }
  await assert.rejects(email.fill({ fill: async () => { throw new Error(`${APPROVED} ${CODE}`); } }), error => {
    assert.equal(error.code, 'fill_failed');
    assert.ok(!inspect(error, { showHidden: true }).includes(APPROVED));
    assert.ok(!JSON.stringify(error).includes(APPROVED));
    return true;
  });
});

test('sender alone uses PSL normalization while filling stays on the original host', async t => {
  const f = await fixture(t, [sampleSignerMessage()]);
  const email = await waitForEmailCode({ ...f.options, sender: 'MAIL.SAMPLESIGNER.CL.' });
  assert.match(f.requests[0].input.query, /^from:samplesigner /);
  assert.equal(email.info.senderDomain, 'samplesigner.cl');
  await email.fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, CODE]]);
  f.setUrl('https://samplesigner.cl/firmar');
  await assert.rejects(email.fill({ ax: 1 }), { code: 'host_mismatch' });
});

test('approved and sender options reject invalid values before polling', async t => {
  const f = await fixture(t);
  for (const extra of [
    ...[undefined, null, true, 7, {}, [], '', '   ', 'x'.repeat(201)].map(approved => ({ approved })),
    ...[undefined, null, true, '', 'cl', 'https://samplesigner.cl', 'samplesigner.cl/path', 'samplesigner.cl:443', 'evil.unknownsuffix'].flatMap(sender => [{ sender }, { approved: APPROVED, sender }]),
  ]) await fails({ ...f.options, ...extra }, 'bad_options');
  assert.equal(f.requests.length, 0);
  assert.equal((await waitForEmailCode({ ...f.options, approved: 'x'.repeat(200) })).info.approved, true);
});

test('sender mismatches are refused with or without sender override', async t => {
  const f = await fixture(t, [sampleSignerMessage()]);
  await fails(f.options, 'sender_mismatch');
  await fails({ ...f.options, sender: 'othercompany.cl' }, 'sender_mismatch');
});

test('sender alone respects private suffix tenant boundaries', async t => {
  const f = await fixture(t, [message({ from: 'login@other.github.io' })]);
  await fails({ ...f.options, sender: 'samplesigner.github.io' }, 'sender_mismatch');
});

test('newest fresh transactional message is used without approved', async t => {
  const now = Date.now();
  const f = await fixture(t, [sampleSignerMessage({ received: now }),
    sampleSignerMessage({ messageId: 'message-2', received: now + 1000, body: 'Code: 695123' })]);
  f.setUrl('https://samplesigner.cl/firmar');
  await (await waitForEmailCode(f.options)).fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, '695123']]);
});

test('transactional mail still requires passing DKIM when exposed', async t => {
  const f = await fixture(t, [sampleSignerMessage({ dkim: 'mx.google.com; dkim=fail header.d=samplesigner.cl' })]);
  f.setUrl('https://samplesigner.cl/firmar');
  await fails(f.options, 'authentication_failed');
});

test('approved recovery keys isolate approval text and normalized sender', async t => {
  const f = await fixture(t);
  const plain = await waitForEmailCode(f.options);
  assert.equal(Object.hasOwn(plain.info, 'approved'), false);
  const approved = await waitForEmailCode({ ...f.options, approved: APPROVED });
  assert.notEqual(approved, plain);
  assert.equal(lastEmailCode(), approved);
  assert.equal(await waitForEmailCode({ ...f.options, approved: APPROVED }), approved);
  const otherTask = await waitForEmailCode({ ...f.options, approved: 'Sign another sample document' });
  assert.notEqual(otherTask, approved);
  const withSender = await waitForEmailCode({ ...f.options, approved: APPROVED, sender: 'SAMPLEBRAND.COM.' });
  assert.notEqual(withSender, otherTask);
  assert.equal(await waitForEmailCode({ ...f.options, approved: APPROVED, sender: 'samplebrand.com' }), withSender);
  const otherSenderHost = await waitForEmailCode({ ...f.options, approved: APPROVED, sender: 'mail.samplebrand.com' });
  assert.notEqual(otherSenderHost, withSender);
  const noSender = await waitForEmailCode({ ...f.options, approved: APPROVED });
  assert.notEqual(noSender, otherSenderHost);
  assert.notEqual(await waitForEmailCode(f.options), noSender);
  assert.equal(f.requests.filter(r => r.tool === 'search').length, 7);
});

test('legacy approved recovery key stays isolated while both calls accept transactions', async t => {
  const f = await fixture(t, [sampleSignerMessage()]);
  f.setUrl('https://samplesigner.cl/firmar');
  const email = await waitForEmailCode({ ...f.options, approved: APPROVED });
  assert.equal(lastEmailCode(), email);
  const plain = await waitForEmailCode(f.options);
  assert.notEqual(plain, email);
  assert.equal(Object.hasOwn(plain.info, 'approved'), false);
  assert.equal(await waitForEmailCode(f.options), plain);
  await plain.fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, CODE]]);
  assert.equal(f.requests.filter(r => r.tool === 'search').length, 2);
});

test('approved task text is hidden from acquisition and validation errors', async t => {
  const f = await fixture(t, [], () => ({ status: 'approval-required', error: { message: APPROVED } }));
  for (const extra of [{ since: new Date(0) }, { sender: 'bad/path' }, {}]) {
    await assert.rejects(waitForEmailCode({ ...f.options, approved: APPROVED, ...extra }), error => {
      assert.equal(error.code, Object.keys(extra).length ? 'bad_options' : 'approval_required');
      assert.ok(!inspect(error, { showHidden: true }).includes(APPROVED));
      assert.ok(!JSON.stringify(error).includes(APPROVED));
      return true;
    });
  }
});

test('sender alone preserves freshness, code ambiguity and foreign-link checks', async t => {
  const messages = [sampleSignerMessage({ received: Date.now() - 20000 })];
  const f = await fixture(t, messages);
  const options = { ...f.options, sender: 'samplesigner.cl' };
  await fails(options, 'no_email');
  messages[0] = sampleSignerMessage({ body: `Code: ${CODE}. Code: 695123.` });
  await fails(options, 'ambiguous');
  messages[0] = sampleSignerMessage({ body: 'Confirm your signature: https://example.com/verify-signature?token=private-test-link' });
  await fails(options, 'sender_mismatch');
});

test('a link on the tab site brand is not foreign when sender names another domain', async t => {
  const link = 'https://www.samplebrand.com/verify-signature?token=private-test-link';
  const f = await fixture(t, [sampleSignerMessage({ body: `Confirm your signature: ${link}` })]);
  await (await waitForEmailCode({ ...f.options, sender: 'samplesigner.cl' })).openLink(f.tab);
  assert.deepEqual(f.navigations, [link]);
});

for (const extra of [{}, { approved: APPROVED }]) {
  test(`sender-brand link opens from another site (${extra.approved ? 'legacy approved' : 'no approved'})`, async t => {
    const link = 'https://samplesigner.cl/verify-signature?token=private-test-link';
    const f = await fixture(t, [sampleSignerMessage({ body: `Confirm your signature: ${link}` })]);
    const email = await waitForEmailCode({ ...f.options, sender: 'samplesigner.cl', ...extra });
    assert.equal(email.info.kind, 'link');
    for (const value of [inspect(email, { showHidden: true }), JSON.stringify(email), JSON.stringify(email.info)]) {
      assert.ok(!value.includes(link));
    }
    await email.openLink(f.tab);
    assert.deepEqual(f.navigations, [link]);
  });
}

test('a third-brand link is refused even when the sender matches', async t => {
  const f = await fixture(t, [sampleSignerMessage({ body: 'Confirm your signature: https://example.com/verify-signature?token=private-test-link' })]);
  await fails({ ...f.options, sender: 'samplesigner.cl' }, 'sender_mismatch');
  assert.deepEqual(f.navigations, []);
});

test('transactional links use the tab brand without sender', async t => {
  const link = 'https://www.samplebrand.com/confirm-payment?verify=private-test-link';
  const f = await fixture(t, [message({ subject: 'Confirm payment', body: `Confirm payment: ${link}` })]);
  const email = await waitForEmailCode(f.options);
  assert.equal(email.info.kind, 'link');
  await email.openLink(f.tab);
  assert.deepEqual(f.navigations, [link]);
});

test('inspection ignores approval and sender options and retains sign-in diagnostics', async t => {
  const f = await fixture(t, [sampleSignerMessage()]);
  f.setUrl('https://samplesigner.cl/firmar');
  const result = await inspectSignInEmail({ site: f.tab, approved: APPROVED, sender: 'othercompany.cl' });
  assert.equal(result[0].signIn, false);
  assert.equal(result[0].matchesBrand, true);
  assert.equal(Object.hasOwn(result[0], 'approved'), false);
  assert.ok(!JSON.stringify(result).includes(APPROVED));
});

test('a link carrying a code parameter is one link, not a code too', async t => {
  const f = await fixture(t, [message({ body: `Click to verify your email and sign in: https://www.samplebrand.com/verify-email?code=${CODE}` })]);
  const email = await waitForEmailCode(f.options);
  assert.equal(email.info.kind, 'link');
  await email.openLink(f.tab);
  assert.equal(f.navigations.length, 1);
});

test('two codes in one message are ambiguous', async t => {
  const f = await fixture(t, [message({ body: `Code: ${CODE}. Passcode: 695123.` })]);
  await fails(f.options, 'ambiguous');
});

test('one label with two alternative codes is ambiguous', async t => {
  const f = await fixture(t, [message({ body: `Codes: ${CODE} or 695123` })]);
  await fails(f.options, 'ambiguous');
});

test('a code takes precedence over a same-brand verification link', async t => {
  const f = await fixture(t, [message({ body: `Code: ${CODE}. Verify your email: ${LINK}` })]);
  const email = await waitForEmailCode(f.options);
  assert.equal(email.info.kind, 'code');
  await email.fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, CODE]]);
  assert.deepEqual(f.navigations, []);
});

const SOCIAL_LINKS = ['https://samplesocial.com/account/verify_email?token=private-social-link',
  'https://samplesocial.com/auth/verify?token=private-social-other-link'];
const socialCodeMessage = (links = SOCIAL_LINKS, overrides = {}) => message({
  from: 'SampleSocial <verify@samplesocial.com>', subject: '482913 is your SampleSocial verification code',
  body: `Your verification code is: 482913.\nVerify your email: ${links.join('\nVerify your email: ')}`,
  dkim: 'mx.google.com; dkim=pass header.d=samplesocial.com', ...overrides,
});

for (const extra of [{}, { kind: 'code' }]) {
  test(`Mixed email fills one code despite several brand links (${extra.kind ?? 'default'})`, async t => {
    const f = await fixture(t, [socialCodeMessage()]);
    f.setUrl('https://samplesocial.com/auth/signup');
    const [info] = await inspectSignInEmail({ site: f.tab });
    assert.equal(info.codeCount, 1);
    assert.equal(info.linkCount, 2);
    const email = await waitForEmailCode({ ...f.options, ...extra });
    assert.equal(email.info.kind, 'code');
    await email.fill({ ax: 1 });
    assert.deepEqual(f.writes, [[1, '482913']]);
    assert.deepEqual(f.navigations, []);
  });
}

test('Mixed email kind link opens its single brand link instead of its code', async t => {
  const f = await fixture(t, [socialCodeMessage([SOCIAL_LINKS[0]])]);
  f.setUrl('https://samplesocial.com/auth/signup');
  const email = await waitForEmailCode({ ...f.options, kind: 'link' });
  assert.equal(email.info.kind, 'link');
  await email.openLink(f.tab);
  assert.deepEqual(f.navigations, [SOCIAL_LINKS[0]]);
  assert.deepEqual(f.writes, []);
});

test('Mixed email kind link refuses several brand links', async t => {
  const f = await fixture(t, [socialCodeMessage()]);
  f.setUrl('https://samplesocial.com/auth/signup');
  await fails({ ...f.options, kind: 'link' }, 'ambiguous');
  assert.deepEqual(f.navigations, []);
});

test('Mixed email still rejects foreign links for every kind', async t => {
  const f = await fixture(t, [socialCodeMessage(['https://example.com/verify?token=private-foreign-link'])]);
  f.setUrl('https://samplesocial.com/auth/signup');
  for (const extra of [{}, { kind: 'code' }, { kind: 'link' }]) {
    await fails({ ...f.options, ...extra }, 'sender_mismatch');
  }
  assert.deepEqual(f.writes, []);
  assert.deepEqual(f.navigations, []);
});

test('two codes in a mixed email stay ambiguous for every kind', async t => {
  const f = await fixture(t, [socialCodeMessage([SOCIAL_LINKS[0]], {
    body: `Verification code: 482913. Passcode: 695123. Verify your email: ${SOCIAL_LINKS[0]}`,
  })]);
  f.setUrl('https://samplesocial.com/auth/signup');
  for (const extra of [{}, { kind: 'code' }, { kind: 'link' }]) {
    await fails({ ...f.options, ...extra }, 'ambiguous');
  }
});

test('email recovery includes the requested kind', async t => {
  const f = await fixture(t, [socialCodeMessage([SOCIAL_LINKS[0]])]);
  f.setUrl('https://samplesocial.com/auth/signup');
  const plain = await waitForEmailCode(f.options);
  assert.equal(await waitForEmailCode(f.options), plain);
  const code = await waitForEmailCode({ ...f.options, kind: 'code' });
  assert.notEqual(code, plain);
  assert.equal(await waitForEmailCode({ ...f.options, kind: 'code' }), code);
  const link = await waitForEmailCode({ ...f.options, kind: 'link' });
  assert.notEqual(link, code);
  assert.equal(link.info.kind, 'link');
  assert.equal(await waitForEmailCode({ ...f.options, kind: 'link' }), link);
  assert.equal(f.requests.filter(r => r.tool === 'search').length, 3);
});

test('email kind rejects invalid values before polling', async t => {
  const f = await fixture(t);
  for (const kind of [null, true, 1, {}, [], '', 'CODE', 'other']) {
    await fails({ ...f.options, kind }, 'bad_options');
  }
  assert.equal(f.requests.length, 0);
});

test('an explicit kind never falls back to the other type of material', async t => {
  for (const [kind, msg] of [['code', message({ body: `Verify your email: ${LINK}` })],
    ['link', message()]]) {
    const f = await fixture(t, [msg]);
    await fails({ ...f.options, kind }, 'no_code_found');
    assert.deepEqual(f.writes, []);
    assert.deepEqual(f.navigations, []);
  }
});

test('explicit kind ignores newer mail containing only the other type', async t => {
  for (const kind of ['code', 'link']) {
    const now = Date.now();
    const code = message({ received: now + (kind === 'link' ? 1000 : 0) });
    const link = message({ messageId: 'link-message', received: now + (kind === 'code' ? 1000 : 0),
      body: `Verify your email: ${LINK}` });
    const f = await fixture(t, [code, link]);
    const email = await waitForEmailCode({ ...f.options, kind });
    assert.equal(email.info.kind, kind);
    if (kind === 'code') {
      await email.fill({ ax: 1 });
      assert.deepEqual(f.writes, [[1, CODE]]);
    } else {
      await email.openLink(f.tab);
      assert.deepEqual(f.navigations, [LINK]);
    }
  }
});

test('multiline verification instruction accepts a nearby alphanumeric code', async t => {
  const f = await fixture(t, [message({ body: 'Use the verification code shown below to continue:\n\nA83B52' })]);
  const email = await waitForEmailCode(f.options);
  await email.fill({ fill: async value => f.writes.push(value) });
  assert.deepEqual(f.writes, ['A83B52']);
});

test('SampleCloud login subject and standalone body code yield exactly one code', async t => {
  const f = await fixture(t, [message({
    from: 'SampleCloud <system@samplecloud.com>',
    subject: `${CODE} is your SampleCloud log in code`,
    body: `SampleCloud [https://assets.samplecloud.com/email/samplecloud.png]\n\n\nLOG IN TO SAMPLECLOUD\n\nHi example,\n\nA login request was made from Example City.\n\n${CODE}\n\nThis code expires in 10 minutes.\n\nIf you didn't request this, ignore this email. SampleCloud will never ask for this\ncode by phone, chat, or email.`,
    dkim: 'mx.google.com; dkim=pass header.d=samplecloud.com',
  })]);
  f.setUrl('https://samplecloud.com/login');
  const [info] = await inspectSignInEmail({ site: f.tab });
  assert.equal(info.codeCount, 1);
  assert.equal(info.kind, 'code');
  const email = await waitForEmailCode(f.options);
  assert.equal(email.info.kind, 'code');
  await email.fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, CODE]]);
});

test('token-first codes accept up to three brand words and deduplicate labeled body codes', async t => {
  const messages = [message()];
  const f = await fixture(t, messages);
  for (const phrase of ['is your code', 'is your GitHub launch code', 'is your SampleCloud log in code', 'es tu GitHub launch código']) {
    messages[0].subject = `${CODE} ${phrase}`;
    messages[0].body = '';
    const [info] = await inspectSignInEmail({ site: f.tab });
    assert.equal(info.codeCount, 1);
    assert.equal(info.kind, 'code');
  }
  messages[0].body = `Your verification code: ${CODE}`;
  const [info] = await inspectSignInEmail({ site: f.tab });
  assert.equal(info.codeCount, 1);
  assert.equal(info.kind, 'code');
  messages[0].body = 'Your verification code: 695123';
  await fails(f.options, 'ambiguous');
});

test('token-first brand phrasing still excludes accounts, phones, prices, years and digitless tokens', async t => {
  const messages = [message({ body: '' })];
  const f = await fixture(t, messages);
  for (const subject of [
    '91234567 is your account code',
    '91234567 is your account number code',
    '91234567 is your phone code',
    '4234 is your price code',
    'Account number: 91234567 is your SampleCloud log in code',
    'Phone: 91234567 is your SampleCloud log in code',
    '$4234 is your SampleCloud log in code',
    '1234.5678 is your SampleCloud log in code',
    '2026 is your SampleCloud log in code',
    'ABCDEF is your SampleCloud log in code',
    `${CODE} is your too many brand words code`,
  ]) {
    messages[0].subject = subject;
    await fails(f.options, 'no_code_found');
  }
});

test('formatted prices, phone numbers, years and account codes cannot be a code', async t => {
  const messages = [message()];
  const f = await fixture(t, messages);
  for (const body of ['Code: 1234.56', 'Code: 1234 USD', 'Code: +1234-5678', 'Code: 1234 567 890', 'Account code: 91234567', 'Code for your account number: 91234567', 'Code: 2026']) {
    messages[0].body = body;
    await fails(f.options, 'no_code_found');
  }
});

test('SampleBrand verification code for an account is not an account number', async t => {
  const f = await fixture(t, [message({ body: `Your verification code for your SampleBrand account:\n\n${CODE}` })]);
  assert.equal((await waitForEmailCode(f.options)).info.kind, 'code');
});

test('two eligible messages in one thread choose the newest internalDate', async t => {
  const now = Date.now();
  const f = await fixture(t, [message({ received: now + 2000, body: 'Code: 695123' }),
    message({ messageId: 'message-2', received: now })]);
  await (await waitForEmailCode(f.options)).fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, '695123']]);
});

test('repeated code is one code; years, prices, phones and account numbers are ignored', async t => {
  const f = await fixture(t, [message({ subject: `Your code: ${CODE}`, body: `Code: ${CODE}. Year: 2026. Price: $4234. Account number: 91234567. Phone: +1 123 456 7890.` })]);
  assert.equal((await waitForEmailCode(f.options)).info.kind, 'code');
});

test('single brand verification link navigates internally and is never returned', async t => {
  const f = await fixture(t, [message({ body: `Verify your email: ${LINK}` })]);
  const email = await waitForEmailCode(f.options);
  assert.equal(email.info.kind, 'link');
  assert.ok(!inspect(email, { showHidden: true }).includes(LINK));
  await email.openLink(f.tab);
  assert.deepEqual(f.navigations, [LINK]);
  await assert.rejects(email.fill({ ax: 1 }), { code: 'bad_target' });
});

test('wrong DKIM domain and forged Authentication-Results are refused', async t => {
  const messages = [message({ dkim: 'mx.google.com; dkim=pass header.d=evil.example' })];
  const f = await fixture(t, messages);
  await fails(f.options, 'authentication_failed');
  messages[0].dkim = 'sender.example; dkim=pass header.d=samplebrand.com';
  await fails(f.options, 'authentication_failed');
});

test('missing DKIM exposure is explicit metadata', async t => {
  const f = await fixture(t, [message({ dkim: undefined })]);
  assert.equal((await waitForEmailCode(f.options)).info.dkim, 'unavailable');
});

test('Gmail header.i DKIM identity domain is supported', async t => {
  const f = await fixture(t, [message({ dkim: 'mx.google.com; dkim=pass header.i=@samplebrand.com header.s=selector' })]);
  assert.equal((await waitForEmailCode(f.options)).info.dkim, 'pass');
});

// DMARC relaxed alignment: a DKIM pass aligns when the signing domain and the
// From domain share a registrable domain (bundled PSL, private rules included).
test('SII subdomain sender signed by its parent domain passes DKIM (relaxed alignment)', async t => {
  const f = await fixture(t, [message({ from: 'SII <test@i.sii.cl>',
    dkim: 'mx.google.com; dkim=pass header.i=@sii.cl header.s=selector; spf=pass smtp.mailfrom=i.sii.cl; dmarc=pass header.from=i.sii.cl' })]);
  f.setUrl('https://example.sii.cl/login');
  const email = await waitForEmailCode(f.options);
  assert.equal(email.info.dkim, 'pass');
  assert.equal(email.info.senderDomain, 'i.sii.cl');
});

test('SII contact validation accepts only its standalone 15-character code', async t => {
  const SII_CODE = 'Q7K2M9X4B8N3P6T';
  const intro = 'Tu código para validar el correo electrónico que has informado en el sitio web es:';
  const body = `Estimado contribuyente:\r\n\r\n${intro}\r\n\r\n   ${SII_CODE}  \r\n\r\nAtentamente,\r\nSII`;
  const messages = [message({ body })];
  const f = await fixture(t, messages);
  await fails(f.options, 'no_code_found'); // Same text from another sender.
  f.setUrl('https://example.sii.cl/login');
  messages[0] = message({ from: 'Datos de Contacto <test@sii.cl>', subject: 'Actualizacion Datos de Contacto',
    dkim: 'mx.google.com; dkim=pass header.i=@sii.cl' });
  for (const value of [SII_CODE + 'X', SII_CODE.slice(1), SII_CODE + ' ok', SII_CODE.toLowerCase(), 'QWERTYUIOPASDFG', '123456789012345']) {
    messages[0].body = `${intro}\n\n${value}\n`;
    await fails(f.options, 'no_code_found');
  }
  messages[0].body = `Tu número de referencia es:\n\n${SII_CODE}\n`;
  await fails(f.options, 'no_code_found');
  messages[0].body = `${intro}\n\n${SII_CODE}\no\nR8W7H6P5L4A3B2M\n`;
  await fails(f.options, 'ambiguous');
  messages[0].body = body;
  await (await waitForEmailCode(f.options)).fill({ ax: 2 });
  assert.deepEqual(f.axCalls.at(-1), ['typeText', 2, SII_CODE]);
});

test('parent-signs-subdomain and subdomain-signs-parent both align', async t => {
  for (const [from, dkim] of [
    ['login@mail.samplebrand.com', 'mx.google.com; dkim=pass header.d=samplebrand.com'],
    ['donotreply@samplebrand.com', 'mx.google.com; dkim=pass header.d=mail.samplebrand.com'],
    ['donotreply@a.samplebrand.com', 'mx.google.com; dkim=pass header.i=@b.samplebrand.com']]) {
    const f = await fixture(t, [message({ from, dkim })]);
    assert.equal((await waitForEmailCode(f.options)).info.dkim, 'pass', `${from} / ${dkim}`);
  }
});

test('relaxed alignment keeps different registrable domains, bare suffixes and DKIM fail refused', async t => {
  for (const [site, from, dkim] of [
    // Same public suffix, different registrable domain.
    ['https://example.sii.cl/login', 'test@i.sii.cl', 'mx.google.com; dkim=pass header.d=evil.cl'],
    ['https://example.sii.cl/login', 'test@i.sii.cl', 'mx.google.com; dkim=pass header.i=@sii.evil.cl'],
    // A bare public suffix never aligns.
    ['https://example.sii.cl/login', 'test@i.sii.cl', 'mx.google.com; dkim=pass header.d=cl'],
    // Private-suffix tenants are separate registrable domains.
    ['https://victim.github.io/login', 'login@victim.github.io', 'mx.google.com; dkim=pass header.d=attacker.github.io'],
    ['https://victim.github.io/login', 'login@victim.github.io', 'mx.google.com; dkim=pass header.d=github.io'],
    // A failed signature from the parent stays failed; dmarc=pass alone is not enough.
    ['https://example.sii.cl/login', 'test@i.sii.cl', 'mx.google.com; dkim=fail header.i=@sii.cl; spf=pass; dmarc=pass header.from=i.sii.cl'],
    ['https://example.sii.cl/login', 'test@i.sii.cl', 'mx.google.com; spf=pass smtp.mailfrom=i.sii.cl; dmarc=pass header.from=i.sii.cl'],
    // Only Gmail's own first result counts.
    ['https://example.sii.cl/login', 'test@i.sii.cl', 'sender.example; dkim=pass header.i=@sii.cl']]) {
    const f = await fixture(t, [message({ from, dkim })]);
    f.setUrl(site);
    await fails(f.options, 'authentication_failed');
  }
});

// One box per digit: an ordered array of box targets gets one character each.
// AX boxes can't be read, so every box clears, last first, before any typing.
test('a code fills an array of per-box targets one character each; a count mismatch types nothing', async t => {
  const f = await fixture(t);
  const boxes = Array.from(CODE, (_, i) => ({ ax: i + 1 }));
  assert.deepEqual(await (await waitForEmailCode(f.options)).fill(boxes), { filled: true, verified: false });
  assert.deepEqual(f.axCalls, [...Array.from(CODE, (_, i) => ['setValue', CODE.length - i, '']),
    ...Array.from(CODE, (char, i) => ['typeText', i + 1, char])]);
  const g = await fixture(t);
  await assert.rejects((await waitForEmailCode(g.options)).fill(boxes.slice(1)), { code: 'bad_target' });
  assert.deepEqual(g.axCalls, []);
});

// A lone digit box (maxlength 1 or narrow) refuses the whole code before typing,
// and the same handle then fills every box (Microsoft, 2026-12-09).
test('a single digit-box locator refuses the code untyped; the handle still fills all boxes', async t => {
  const f = await fixture(t);
  const typed = [];
  const doc = { readyState: 'complete', location: { href: 'https://samplebrand.co.uk/', origin: 'https://samplebrand.co.uk' },
    defaultView: { performance: { timeOrigin: 1, now: () => 1e9, getEntriesByType: () => [{ loadEventEnd: 1 }] } } };
  const box = (i, { maxLength = 1, width = 40 } = {}) => ({
    evaluate: async fn => fn({ maxLength, ownerDocument: doc, getBoundingClientRect: () => ({ width }) }),
    fill: async value => typed.push([i, 'fill', value]), press: async () => {},
    pressSequentially: async value => typed.push([i, value]) });
  const email = await waitForEmailCode(f.options);
  await assert.rejects(email.fill(box(0)), { code: 'bad_target' });
  await assert.rejects(email.fill(box(0, { maxLength: -1 })), { code: 'bad_target' });
  assert.deepEqual(typed, []);
  assert.deepEqual(await email.fill(Array.from(CODE, (_, i) => box(i))), { filled: true, verified: false });
  assert.deepEqual(typed.filter(entry => entry.length === 2), Array.from(CODE, (char, i) => [i, char]));
  const g = await fixture(t);
  await (await waitForEmailCode(g.options)).fill(box(0, { maxLength: -1, width: 150 }));
});

// ClaveÚnica's widget (2026-12-14) reads clearing an empty box as Backspace and
// clears the box before it: clearing each box before typing it left one digit.
test('code boxes clear first, last to first and only when filled, so a "go back" widget keeps every digit', async t => {
  const doc = { readyState: 'complete', location: { href: 'https://samplebrand.co.uk/', origin: 'https://samplebrand.co.uk' },
    defaultView: { performance: { timeOrigin: 1, now: () => 1e9, getEntriesByType: () => [{ loadEventEnd: 1 }] } } };
  for (const stale of ['', '9']) {
    const f = await fixture(t);
    const values = Array.from(CODE, () => stale);
    const boxes = values.map((_, i) => ({
      evaluate: async fn => fn({ value: values[i], maxLength: 1, ownerDocument: doc, getBoundingClientRect: () => ({ width: 40 }) }),
      fill: async text => { if (!values[i] && i) values[i - 1] = ''; values[i] = text; },
      pressSequentially: async text => { if (!values[i]) values[i] = text; } }));
    assert.deepEqual(await (await waitForEmailCode(f.options)).fill(boxes), { filled: true, verified: false });
    assert.equal(values.join(''), CODE, `boxes starting ${JSON.stringify(stale)}`);
  }
});

test('Microsoft sign-in pages accept codes from microsoft.com mail', async t => {
  for (const site of ['https://login.live.com/ppsecure/post.srf', 'https://login.microsoftonline.com/common/login']) {
    const f = await fixture(t, [message({ from: 'Microsoft account team <account-security-noreply@accountprotection.microsoft.com>',
      dkim: 'mx.google.com; dkim=pass header.d=accountprotection.microsoft.com' })]);
    f.setUrl(site);
    assert.equal((await waitForEmailCode(f.options)).info.kind, 'code');
    assert.match(f.requests[0].input.query, /from:microsoft\.com/);
  }
});

test('a later forged pass cannot override the first authentication result', async t => {
  const f = await fixture(t, [], request => request.tool === 'api.users.gmailUsersMessagesGet' ? {
    internalDate: String(Date.now()), payload: { headers: [
      { name: 'From', value: 'login@samplebrand.com' },
      { name: 'Authentication-Results', value: 'mx.google.com; dkim=fail header.d=samplebrand.com' },
      { name: 'Authentication-Results', value: 'mx.google.com; dkim=pass header.d=samplebrand.com' },
    ] },
  } : request.tool === 'search' ? { threads: [{ threadId: 'thread' }], errors: [] }
    : { messages: [{ messageId: 'message', subject: 'Verify email', body: `Code: ${CODE}` }] });
  await fails(f.options, 'authentication_failed');
});

test('browser movement and throwing browser errors never leak secrets', async t => {
  const f = await fixture(t);
  const email = await waitForEmailCode(f.options);
  await assert.rejects(email.fill({ fill: async value => { throw Object.assign(new Error(`${value} ${TOKEN}`), { cause: { secret: value } }); } }), error => {
    assert.equal(error.code, 'fill_failed');
    assert.ok(!inspect(error, { showHidden: true }).includes(CODE));
    assert.ok(!inspect(error, { showHidden: true }).includes(TOKEN));
    return true;
  });
  // Each error is terminal: use a fresh flow for the next independent case.
  const refused = await waitForEmailCode(f.options);
  await assert.rejects(refused.fill({ fill: async () => { throw new Error('Permission denied'); } }), { code: 'browser_refused' });
  const moved = await waitForEmailCode(f.options);
  f.setUrl('https://evil.example/sign-in');
  await assert.rejects(moved.fill({ ax: 1 }), { code: 'host_mismatch' });
  assert.deepEqual(f.writes, []);
});

test('approval is not retried and upstream payload is hidden', async t => {
  const f = await fixture(t, [], () => ({ status: 'approval-required', secret: CODE, error: { message: TOKEN } }));
  await fails(f.options, 'approval_required');
  assert.equal(f.requests.length, 1);
});

test('no token error is typed', async t => {
  const f = await fixture(t);
  process.env.EXECUTOR_TOKEN_FILE += '-missing';
  await fails(f.options, 'no_token');
  assert.equal(f.requests.length, 0);
});

test('transport failure is typed and never retried', async t => {
  const f = await fixture(t, [], (_request, response) => { response.destroy(); return {}; });
  await fails(f.options, 'executor_unreachable');
  assert.equal(f.requests.length, 1);
});

test('an early connection failure with a polling deadline stays executor_unreachable', async t => {
  const f = await fixture(t, [], (_request, response) => { response.destroy(); return {}; });
  for (const timeoutMs of [180000, 1000]) await fails({ ...f.options, timeoutMs }, 'executor_unreachable');
  assert.equal(f.requests.length, 2);
});

for (const flushHeaders of [false, true]) {
  test(`polling deadline during ${flushHeaders ? 'response body' : 'request'} gives no_email`, async t => {
    const f = await fixture(t, [], (_request, response) => {
      if (flushHeaders) { response.writeHead(200, { 'Content-Type': 'application/json' }); response.flushHeaders(); }
      return new Promise(() => {});
    });
    await fails({ ...f.options, timeoutMs: 100 }, 'no_email');
    assert.equal(f.requests.length, 1);
  });
}

test('inspection connection failures remain executor_unreachable without a polling deadline', async t => {
  const f = await fixture(t, [], (_request, response) => { response.destroy(); return {}; });
  await assert.rejects(inspectSignInEmail({ site: f.tab, timeoutMs: 100 }), { code: 'executor_unreachable' });
  assert.equal(f.requests.length, 1);
});

test('polls again only after a successful empty search', async t => {
  let searches = 0;
  const f = await fixture(t, [message()], request => request.tool === 'search' && ++searches === 1 ? { threads: [], errors: [] } : undefined);
  const email = await waitForEmailCode({ ...f.options, timeoutMs: 8000 });
  assert.equal(email.info.kind, 'code');
  assert.equal(searches, 2);
});

test('private suffix tenants cannot claim a cross-TLD brand', async t => {
  const f = await fixture(t, [message({ from: 'login@samplebrand.github.io', dkim: 'mx.google.com; dkim=pass header.d=samplebrand.github.io' })]);
  await fails(f.options, 'sender_mismatch');
});

test('explicit read-only account is propagated to search and raw metadata', async t => {
  const f = await fixture(t);
  await waitForEmailCode({ ...f.options, account: 'shared@example.com' });
  assert.equal(f.requests[0].input.account, 'shared@example.com');
  assert.equal(f.requests.find(r => r.tool.startsWith('api.')).input.accountId, 'acc_shared');
});

for (const [account, accountId] of [
  ['secondary@example.com', 'acc_secondary'],
  ['alerts@example.com', 'acc_alerts'],
  ['billing@example.com', 'acc_billing'],
  ['SECONDARY@EXAMPLE.COM', 'acc_secondary'],
]) {
  test(`linked read-only account ${account} is propagated to search and raw metadata`, async t => {
    const f = await fixture(t);
    const email = await waitForEmailCode({ ...f.options, account });
    assert.equal(email.info.account, account.toLowerCase());
    assert.equal(f.requests[0].input.account, account.toLowerCase());
    assert.equal(f.requests.find(r => r.tool.startsWith('api.')).input.accountId, accountId);
  });
}

test('missing, invalid or non-private inbox settings prevent all Executor calls', async t => {
  const f = await fixture(t);
  await chmod(f.config, 0o644);
  await fails(f.options, 'bad_options');
  await rm(f.config);
  await fails(f.options, 'bad_options');
  for (const settings of [
    { app: 'app_gmail', accounts: { [ACCOUNT]: 'acc_user' } },
    { app: '../other', defaultAccount: ACCOUNT, accounts: { [ACCOUNT]: 'acc_user' } },
    { app: 'app_gmail', defaultAccount: ACCOUNT, accounts: { [ACCOUNT]: '' } },
  ]) {
    await writeFile(f.config, JSON.stringify(settings), { mode: 0o600 });
    await fails(f.options, 'bad_options');
    await assert.rejects(inspectSignInEmail({ site: f.tab }), { code: 'bad_options' });
  }
  assert.equal(f.requests.length, 0);
});

test('unlinked accounts are rejected before any Gmail request', async t => {
  const f = await fixture(t);
  await fails({ ...f.options, account: 'UNLINKED@EXAMPLE.COM' }, 'bad_options');
  assert.equal(f.requests.length, 0);
});

test('inspection can see old mail but returns counts only and no handle', async t => {
  const f = await fixture(t, [message({ received: Date.now() - 86400000 })]);
  const result = await inspectSignInEmail({ site: f.tab });
  assert.equal(result[0].codeCount, 1);
  assert.equal(result[0].linkCount, 0);
  assert.equal(result[0].matchesBrand, true);
  assert.equal(result[0].fill, undefined);
  for (const secret of [CODE, TOKEN, LINK]) assert.ok(!JSON.stringify(result).includes(secret));
});

test('explicit account only, HTTPS only and recent since required', async t => {
  const f = await fixture(t);
  for (const extra of [{ account: 'unknown@example.com' }, { site: 'http://samplebrand.com' }, { since: new Date(0) }]) {
    await fails({ ...f.options, ...extra }, 'bad_options');
  }
  assert.equal(f.requests.length, 0);
});

test('token-first transaction codes fill without approved', async t => {
  const messages = [message({ subject: 'Confirm your request', body: `${CODE} is your bank transfer code` })];
  const f = await fixture(t, messages);
  for (const [index, body] of [`${CODE} is your bank transfer code`, `${CODE} is your payment code`, `${CODE} es tu código`.replace('tu', 'tu transferencia')].entries()) {
    messages[0].body = body;
    const email = await waitForEmailCode({ ...f.options, since: new Date(+f.options.since + index) });
    await email.fill({ ax: 1 });
  }
  assert.deepEqual(f.writes, [[1, CODE], [1, CODE], [1, CODE]]);
  assert.equal(f.requests.filter(r => r.tool === 'search').length, 3);
});

const SIGNING_CODE = '482913';
const sampleSignerLayout = (overrides = {}) => message({
  from: 'SampleSigner <contacto@samplesigner.com>',
  subject: 'Nuevo código de seguridad',
  body: `Hola Alex Example\r\n\r\nSu código de seguridad para la generación de un documento de ejemplo firmado\r\n    online es:\r\n\r\n    ${SIGNING_CODE}\r\n\r\nPor tu seguridad, el código tiene una validez de solo 5 minutos, desde la\r\n    plataforma podrás solicitar otro en caso de que este expire.\r\n\r\nwww.samplesigner.cl (https://www.samplesigner.cl)\r\nExample City`,
  dkim: 'mx.google.com; dkim=pass header.i=@samplesigner.com; dkim=pass header.i=@amazonses.com',
  ...overrides,
});

test('SampleSigner CRLF layout yields one private code, ignores minutes and footer homepage', async t => {
  const f = await fixture(t, [sampleSignerLayout()]);
  f.setUrl('https://samplesigner.com/firmar');
  const [info] = await inspectSignInEmail({ site: f.tab });
  assert.ok(info);
  assert.equal(info.codeCount, 1);
  assert.equal(info.linkCount, 0);
  assert.equal(info.foreignLink, false);
  assert.equal(info.dkim, 'pass');
  const email = await waitForEmailCode(f.options);
  await email.fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, SIGNING_CODE]]);
  for (const value of [inspect(email, { showHidden: true }), JSON.stringify(email), JSON.stringify(info)]) {
    assert.ok(!value.includes(SIGNING_CODE));
    assert.ok(!value.includes('Hola Alex'));
  }
});

test('Spanish and English code, key and PIN labels are recognised', async t => {
  for (const label of ['código de seguridad', 'código de verificación', 'clave de acceso', 'clave temporal',
    'clave de seguridad', 'PIN', 'security code', 'verification code', 'access code', 'temporary code',
    'access key', 'temporary key', 'security key', 'temporary password', 'access password', 'one-time password']) {
    const f = await fixture(t, [message({ subject: 'Request received', body: `${label}: ${CODE}` })]);
    const email = await waitForEmailCode(f.options);
    await email.fill({ ax: 1 });
    assert.deepEqual(f.writes, [[1, CODE]], label);
  }
});

test('standalone-line code accepts a bounded long explanation after its label', async t => {
  const body = `Your security code ${'to complete this request '.repeat(7)}is:\r\n\r\n    ${CODE}\r\n`;
  const f = await fixture(t, [message({ subject: 'Request received', body })]);
  await (await waitForEmailCode(f.options)).fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, CODE]]);
});

test('long-layout rule stays bounded, requires a colon and a standalone token', async t => {
  const messages = [message({ subject: 'Request received', body: '' })];
  const f = await fixture(t, messages);
  for (const body of [
    `Security code ${'details '.repeat(40)}is:\n    ${CODE}\n`,
    `Security code ${'details '.repeat(12)}is\n    ${CODE}\n`,
    `Security code ${'details '.repeat(12)}is:    ${CODE}\n`,
    `Security code ${'details '.repeat(12)}is:\n    ${CODE} please enter it\n`,
  ]) {
    messages[0].body = body;
    await fails(f.options, 'no_code_found');
  }
});

test('layout and new labels still exclude amounts, prices, phones, accounts and years', async t => {
  const messages = [message({ subject: 'Request received', body: '' })];
  const f = await fixture(t, messages);
  for (const body of [
    `Security code ${'details '.repeat(10)}account number:\n    91234567\n`,
    `Security code ${'details '.repeat(10)}phone:\n    91234567\n`,
    `Security code ${'details '.repeat(10)}price:\n    4829\n`,
    `Security code ${'details '.repeat(10)}amount:\n    4829\n`,
    `Security code ${'details '.repeat(10)}is:\n    $4829\n`,
    `Security code ${'details '.repeat(10)}is:\n    4829 USD\n`,
    `Security code ${'details '.repeat(10)}is:\n    2026\n`,
    'Account PIN: 91234567',
    'Phone access key: 91234567',
    'Clave de seguridad para el número de cuenta:\n    91234567\n',
  ]) {
    messages[0].body = body;
    await fails(f.options, 'no_code_found');
  }
  assert.deepEqual(f.writes, []);
});

test('inspection lists brand mail with no recognised code/link as safe zero counts', async t => {
  const f = await fixture(t, [sampleSignerLayout({ body: 'An unrecognised credential format. Private body stays hidden.' })]);
  const result = await inspectSignInEmail({ site: 'samplesigner.com' });
  assert.equal(result.length, 1);
  assert.equal(result[0].codeCount, 0);
  assert.equal(result[0].linkCount, 0);
  assert.equal(result[0].kind, null);
  assert.equal(result[0].matchesBrand, true);
  assert.equal(result[0].fill, undefined);
  assert.ok(!JSON.stringify(result).includes('Private body'));
});

test('fresh brand mail without a recognised code reports a parsing gap privately', async t => {
  const f = await fixture(t, [sampleSignerLayout({ body: 'Unsupported credential: private-unrecognised-material' })]);
  f.setUrl('https://samplesigner.com/firmar');
  await assert.rejects(waitForEmailCode(f.options), error => {
    assert.equal(error.code, 'no_code_found');
    assert.match(error.message, /fresh.*email.*(?:recognis|recogniz)/i);
    assert.ok(!inspect(error, { showHidden: true }).includes('private-unrecognised-material'));
    return true;
  });
});

test('a parsing gap remains distinct when the polling deadline expires', async t => {
  const f = await fixture(t, [sampleSignerLayout({ body: 'Unsupported credential format' })]);
  f.setUrl('https://samplesigner.com/firmar');
  await fails({ ...f.options, timeoutMs: 150 }, 'no_code_found');
});

test('unrecognised brand mail is diagnostic only alongside one recognised message', async t => {
  const f = await fixture(t, [sampleSignerLayout(), sampleSignerLayout({ messageId: 'message-2', body: 'Certificate information only' })]);
  f.setUrl('https://samplesigner.com/firmar');
  const result = await inspectSignInEmail({ site: f.tab });
  assert.deepEqual(result.map(info => info.codeCount), [1, 0]);
  await (await waitForEmailCode(f.options)).fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, SIGNING_CODE]]);
});

test('stale and unrelated unrecognised mail do not claim a fresh brand parsing gap', async t => {
  for (const overrides of [{ received: Date.now() - 901000 }, { received: Date.now() - 20000 },
    { from: 'Other <contacto@example.com>', dkim: 'mx.google.com; dkim=pass header.i=@example.com' }]) {
    const f = await fixture(t, [sampleSignerLayout({ body: 'Unsupported credential format', ...overrides })]);
    f.setUrl('https://samplesigner.com/firmar');
    await fails(f.options, 'no_email');
  }
});

test('two fresh SampleSigner layout emails choose the newer one', async t => {
  const now = Date.now();
  const f = await fixture(t, [sampleSignerLayout({ received: now }), sampleSignerLayout({ messageId: 'message-2',
    received: now + 1000, subject: 'Código de seguridad', body: `Su código de seguridad:\n\n${CODE}` })]);
  f.setUrl('https://samplesigner.com/firmar');
  const result = await inspectSignInEmail({ site: f.tab });
  assert.equal(result.length, 2);
  assert.ok(result.every(info => info.codeCount === 1 && info.linkCount === 0));
  await (await waitForEmailCode(f.options)).fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, CODE]]);
});

const LETTER_CODE = 'QWERTZ';
const claveUnicaMessage = (overrides = {}) => message({
  from: 'no-reply@digital.gob.cl',
  subject: 'C&oacute;digo de validaci&oacute;n de autenticaci&oacute;n',
  body: `C&oacute;digo de validaci&oacute;n de autenticaci&oacute;n\r\n\r\n Hola Alex Example,\r\n\r\n Recibimos una solicitud de autenticaci&oacute;n de ejemplo. Para continuar debes ingresar el\r\n siguiente c&oacute;digo y as&iacute; acceder a la plataforma solicitada:\r\n\r\n ${LETTER_CODE}\r\n\r\n Te recordamos que este c&oacute;digo tiene una vigencia de 5 minutos,\r\n pasado ese tiempo debes solicitar uno nuevo.\r\n\r\n Si no has sido t&uacute; quien realiz&oacute; esta solicitud, ll&aacute;manos al 555 010 00 00.`,
  dkim: 'mx.google.com; dkim=pass header.i=@digital.gob.cl',
  ...overrides,
});

test('ClaveUnica entity-encoded layout accepts its letter code and explicit sender alias', async t => {
  const f = await fixture(t, [claveUnicaMessage()]);
  f.setUrl('https://accounts.claveunica.gob.cl/login');
  const [info] = await inspectSignInEmail({ site: f.tab });
  assert.equal(info.matchesBrand, true);
  assert.equal(info.codeCount, 1);
  assert.equal(info.linkCount, 0);
  assert.equal(info.dkim, 'pass');
  assert.match(f.requests[0].input.query, /from:digital\.gob\.cl/);
  const email = await waitForEmailCode(f.options);
  await email.fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, LETTER_CODE]]);
  for (const value of [inspect(email, { showHidden: true }), JSON.stringify(email.info), JSON.stringify(info)]) {
    assert.ok(!value.includes(LETTER_CODE));
    assert.ok(!value.includes('Alex Example'));
  }
});

test('numeric and named HTML entities decode in subject, layout and code', async t => {
  for (const overrides of [
    { subject: 'Request received', body: 'C&#243;digo de verificaci&#xF3;n:&#10;&#10;&nbsp;&#81;&#x57;ERTZ&#10;' },
    { subject: 'C&oacute;digo de verificaci&oacute;n: 78&#53;104', body: '' },
  ]) {
    const f = await fixture(t, [message(overrides)]);
    await (await waitForEmailCode(f.options)).fill({ ax: 1 });
    assert.deepEqual(f.writes, [[1, overrides.body ? LETTER_CODE : CODE]]);
  }
});

test('letter-only codes stay limited to uppercase standalone layout tokens', async t => {
  const messages = [message({ subject: 'Request received', body: '' })];
  const f = await fixture(t, messages);
  for (const body of [
    'Verification code:\n\nqwertz\n', 'Verification code:\n\nQwerTZ\n',
    'Verification code:\n\nHOLA\n', 'Verification code:\n\nATENTAMENTE\n',
    'Verification code:\n\nTHANKS\n', 'Verification code: QWERTZ',
    'QWERTZ is your verification code', 'Verification code will arrive separately.\n\nHOLA\n\nATENTAMENTE\n',
  ]) {
    messages[0].body = body;
    const [info] = await inspectSignInEmail({ site: f.tab });
    assert.equal(info.codeCount, 0, body);
    await fails(f.options, 'no_code_found');
  }
});

test('an authenticated welcome notice cannot supersede a genuine letter OTP', async t => {
  const now = Date.now();
  const f = await fixture(t, [claveUnicaMessage({ received: now }), claveUnicaMessage({
    messageId: 'welcome', received: now + 1000, subject: 'Account notice',
    body: 'Verification succeeded. Welcome:\nALEXANDER',
  })]);
  f.setUrl('https://accounts.claveunica.gob.cl/login');
  const result = await inspectSignInEmail({ site: f.tab });
  assert.deepEqual(result.map(info => info.codeCount), [1, 0]);
  await (await waitForEmailCode(f.options)).fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, LETTER_CODE]]);
});

test('letter-code labels must be code-specific and stay in the colon sentence', async t => {
  const messages = [message({ subject: 'Request received', body: '' })];
  const f = await fixture(t, messages);
  for (const body of ['Verification succeeded. Welcome:\nALEXANDER',
    'Verification succeeded:\nALEXANDER', 'Verification code has been accepted. Welcome:\nALEXANDER',
    'Código verificado. Bienvenido:\nALEXANDER', 'Security code accepted! Welcome:\nALEXANDER',
    'PIN accepted? Welcome:\nALEXANDER']) {
    messages[0].body = body;
    const [info] = await inspectSignInEmail({ site: f.tab });
    assert.equal(info.codeCount, 0, body);
    await fails(f.options, 'no_code_found');
  }
});

test('standalone letter-code alternatives stay ambiguous across line breaks', async t => {
  const messages = [message({ subject: 'Request received', body: '' })];
  const f = await fixture(t, messages);
  for (const conjunction of ['or', 'o', 'y', 'and']) {
    messages[0].body = `Verification code:\nABCDEF\n${conjunction}\nGHIJKL`;
    const [info] = await inspectSignInEmail({ site: f.tab });
    assert.equal(info.codeCount, 2, conjunction);
    await fails(f.options, 'ambiguous');
  }
});

test('ClaveUnica minutes and contact phone are not codes without the layout token', async t => {
  const f = await fixture(t, [claveUnicaMessage({ body: claveUnicaMessage().body.replace(LETTER_CODE, '') })]);
  f.setUrl('https://accounts.claveunica.gob.cl/login');
  const [info] = await inspectSignInEmail({ site: f.tab });
  assert.equal(info.codeCount, 0);
  await fails(f.options, 'no_code_found');
});

test('ClaveUnica alias still requires DKIM for the actual digital.gob.cl sender', async t => {
  for (const dkim of ['mx.google.com; dkim=fail header.i=@digital.gob.cl',
    'mx.google.com; dkim=pass header.i=@claveunica.gob.cl']) {
    const f = await fixture(t, [claveUnicaMessage({ body: `Verification code: ${CODE}`, dkim })]);
    f.setUrl('https://accounts.claveunica.gob.cl/login');
    await fails(f.options, 'authentication_failed');
  }
});

test('ClaveUnica alias is exact and does not override an explicit sender', async t => {
  const f = await fixture(t, [claveUnicaMessage({ body: `Verification code: ${CODE}` })]);
  f.setUrl('https://accounts.claveunica.gob.cl/login');
  await fails({ ...f.options, sender: 'claveunica.gob.cl' }, 'sender_mismatch');
  f.setUrl('https://another.gob.cl/login');
  await fails(f.options, 'sender_mismatch');
});

test('newest resend wins while newer mail without a code is ignored', async t => {
  const now = Date.now();
  const socialMessage = overrides => message({ from: 'SampleSocial <verify@samplesocial.com>', dkim: 'mx.google.com; dkim=pass header.d=samplesocial.com', ...overrides });
  const f = await fixture(t, [
    socialMessage({ received: now + 1000 }),
    socialMessage({ messageId: 'resend', received: now + 2000, body: 'Verification code: 695123' }),
    socialMessage({ messageId: 'notice', received: now + 3000, subject: 'News', body: 'Your account is ready.' }),
  ]);
  f.setUrl('https://samplesocial.com/auth/signup');
  const email = await waitForEmailCode(f.options);
  assert.equal(email.info.receivedAt, new Date(now + 2000).toISOString());
  await email.fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, '695123']]);
});

test('newest code candidate with failed DKIM never falls back to an older valid code', async t => {
  const now = Date.now();
  const f = await fixture(t, [message({ received: now }), message({ messageId: 'resend', received: now + 1000,
    body: 'Code: 695123', dkim: 'mx.google.com; dkim=fail header.d=samplebrand.com' })]);
  await fails(f.options, 'authentication_failed');
  assert.deepEqual(f.writes, []);
});

test('newer authenticated code supersedes an older candidate with failed DKIM', async t => {
  const now = Date.now();
  const f = await fixture(t, [message({ received: now, dkim: 'mx.google.com; dkim=fail header.d=samplebrand.com' }),
    message({ messageId: 'resend', received: now + 1000, body: 'Code: 695123' })]);
  await (await waitForEmailCode(f.options)).fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, '695123']]);
});

test('newest message with two codes is ambiguous even when an older code is valid', async t => {
  const now = Date.now();
  const f = await fixture(t, [message({ received: now }), message({ messageId: 'resend', received: now + 1000,
    body: 'Code: 695123. Passcode: 482913.' })]);
  await fails(f.options, 'ambiguous');
});

test('newest verification link wins by receipt time', async t => {
  const now = Date.now();
  const link = 'https://www.samplebrand.com/verify?token=private-newer-link';
  const f = await fixture(t, [message({ received: now, body: `Verify your email: ${LINK}` }),
    message({ messageId: 'resend', received: now + 1000, body: `Verify your email: ${link}` })]);
  await (await waitForEmailCode(f.options)).openLink(f.tab);
  assert.deepEqual(f.navigations, [link]);
});

test('tied newest message receipt times are ambiguous', async t => {
  const received = Date.now();
  const f = await fixture(t, [message({ received }), message({ messageId: 'resend', received, body: 'Code: 695123' })]);
  await fails(f.options, 'ambiguous');
});

test('ClaveUnica alias accepts verification links only within the explicit brands', async t => {
  for (const host of ['digital.gob.cl', 'claveunica.gob.cl', 'digital.com']) {
    const link = `https://${host}/verify?token=private-alias-link`;
    const f = await fixture(t, [claveUnicaMessage({ body: `Verify your email: ${link}` })]);
    f.setUrl('https://accounts.claveunica.gob.cl/login');
    if (host === 'digital.com') {
      await fails(f.options, 'sender_mismatch');
      assert.deepEqual(f.navigations, []);
    } else {
      await (await waitForEmailCode(f.options)).openLink(f.tab);
      assert.deepEqual(f.navigations, [link]);
    }
  }
});

for (const [field, value] of [['Total', '4829'], ['Fecha', '26112026'], ['Date', '26112026'],
  ['Order number', '91234567'], ['Orden', '91234567'], ['Monto', '4829'], ['Amount', '4829'],
  ['N°', '91234567'], ['RUT', '12345678'], ['Teléfono', '91234567']]) {
  test(`long code layout never consumes a separate ${field} field`, async t => {
    const messages = [message({ subject: 'Request received', body: '' })];
    const f = await fixture(t, messages);
    for (const separator of ['\r\n\r\n', '\r\n', '; ', '. ', '? ', '! ', ' | ', '    ']) {
      messages[0].body = `Your security code ${'details '.repeat(10)}is pending${separator}${field}:\r\n    ${value}\r\n`;
      const [info] = await inspectSignInEmail({ site: f.tab });
      assert.equal(info.codeCount, 0);
      await fails(f.options, 'no_code_found');
    }
    assert.deepEqual(f.writes, []);
  });
}

test('long code layout stops at a blank paragraph even without a named field', async t => {
  const f = await fixture(t, [message({ subject: 'Request received',
    body: `Your security code ${'details '.repeat(10)}is pending\n\nOther details:\n    4829\n` })]);
  await fails(f.options, 'no_code_found');
  assert.deepEqual(f.writes, []);
});

for (const [body, code] of [
  [`Your account verification code is: ${CODE}`, CODE],
  [`Su código de seguridad para verificar su cuenta es: ${SIGNING_CODE}`, SIGNING_CODE],
  [`Your security code ${'to confirm your order '.repeat(4)}is:\n\n    ${CODE}\n`, CODE],
]) {
  test(`account and transaction verification wording remains valid: ${body.split(':')[0]}`, async t => {
    const f = await fixture(t, [message({ subject: 'Request received', body })]);
    const email = await waitForEmailCode(f.options);
    await email.fill({ ax: 1 });
    assert.deepEqual(f.writes, [[1, code]]);
  });
}

test('unrecognised fresh brand mail must pass DKIM before reporting a parsing gap', async t => {
  const f = await fixture(t, [sampleSignerLayout({ body: 'Unsupported credential format',
    dkim: 'mx.google.com; dkim=fail header.i=@samplesigner.com' })]);
  f.setUrl('https://samplesigner.com/firmar');
  const [info] = await inspectSignInEmail({ site: f.tab });
  assert.equal(info.codeCount, 0);
  assert.equal(info.dkim, 'fail');
  await fails(f.options, 'authentication_failed');
  assert.deepEqual(f.writes, []);
});

test('unrecognised fresh brand mail with unavailable DKIM retains the parsing-gap rule', async t => {
  const f = await fixture(t, [sampleSignerLayout({ body: 'Unsupported credential format', dkim: undefined })]);
  f.setUrl('https://samplesigner.com/firmar');
  const [info] = await inspectSignInEmail({ site: f.tab });
  assert.equal(info.dkim, 'unavailable');
  await fails(f.options, 'no_code_found');
});

test('order in the code explanation is not a separate field', async t => {
  const f = await fixture(t, [message({ subject: 'Request received',
    body: `Your verification code for this order:\n\n${CODE}` })]);
  const [info] = await inspectSignInEmail({ site: f.tab });
  assert.equal(info.codeCount, 1);
  await (await waitForEmailCode(f.options)).fill({ ax: 1 });
  assert.deepEqual(f.writes, [[1, CODE]]);
});

test('a later sentence total is not the separately promised security code', async t => {
  const messages = [message({ subject: 'Request received', body: '' })];
  const f = await fixture(t, messages);
  for (const [suffix, value] of [['. Total:', '4829'], ['; Monto:', '4829'],
    ['! Total:', '4829'], ['? Fecha:', '26112026'], ['. Order number:', '91234567']]) {
    messages[0].body = `Your security code will be sent separately once this transaction is processed${suffix}\n${value}`;
    const [info] = await inspectSignInEmail({ site: f.tab });
    assert.equal(info.codeCount, 0);
    await fails(f.options, 'no_code_found');
  }
  assert.deepEqual(f.writes, []);
});

const CLAUDE_LINK = 'https://platform.claude.com/magic-link#private-claude-link';
const TRACKER_LINK = 'https://url1.mail.anthropic.com/ls/click?upn=private-magic-verify-tracker';
const anthropicMessage = (links = [CLAUDE_LINK, TRACKER_LINK], overrides = {}) => message({
  from: 'Anthropic <no-reply-abc123@mail.anthropic.com>',
  subject: 'Secure link to log in to Claude Console',
  body: `Click the link below to sign in to the Claude Console.\n\n${links.map(link => `Sign in: ${link}`).join('\n')}\n\nThis link expires in 10 minutes.`,
  dkim: 'mx.google.com; dkim=pass header.i=@anthropic.com header.s=s1',
  ...overrides,
});

for (const extra of [{}, { sender: 'anthropic.com' }]) {
  test(`Anthropic magic link opens the direct Claude link over its click tracker (${extra.sender ? 'sender' : 'alias'})`, async t => {
    const f = await fixture(t, [anthropicMessage()]);
    f.setUrl('https://platform.claude.com/login');
    const email = await waitForEmailCode({ ...f.options, ...extra });
    assert.equal(email.info.kind, 'link');
    assert.equal(email.info.senderDomain, 'mail.anthropic.com');
    assert.equal(email.info.dkim, 'pass');
    if (!extra.sender) assert.match(f.requests[0].input.query, /from:anthropic\.com/);
    for (const value of [inspect(email, { showHidden: true }), JSON.stringify(email.info)]) {
      assert.ok(!value.includes(CLAUDE_LINK) && !value.includes(TRACKER_LINK));
    }
    await email.openLink(f.tab);
    assert.deepEqual(f.navigations, [CLAUDE_LINK]);
  });
}

test('Anthropic alias covers claude.ai and still requires DKIM for the actual sender', async t => {
  let f = await fixture(t, [anthropicMessage([CLAUDE_LINK.replace('platform.claude.com', 'claude.ai'), TRACKER_LINK])]);
  f.setUrl('https://claude.ai/login');
  await (await waitForEmailCode(f.options)).openLink(f.tab);
  assert.deepEqual(f.navigations, [CLAUDE_LINK.replace('platform.claude.com', 'claude.ai')]);
  f = await fixture(t, [anthropicMessage(undefined, { dkim: 'mx.google.com; dkim=pass header.d=claude.com' })]);
  f.setUrl('https://platform.claude.com/login');
  await fails(f.options, 'authentication_failed');
});

test('a third-brand link beside the site link stays fatal', async t => {
  for (const extra of [{}, { sender: 'anthropic.com' }]) {
    const f = await fixture(t, [anthropicMessage([CLAUDE_LINK, TRACKER_LINK, 'https://evil.example/verify?token=private-foreign-link'])]);
    f.setUrl('https://platform.claude.com/login');
    await fails({ ...f.options, ...extra }, 'sender_mismatch');
    assert.deepEqual(f.navigations, []);
  }
});

test('two direct site links stay ambiguous even with a tracker', async t => {
  const f = await fixture(t, [anthropicMessage([CLAUDE_LINK, `${CLAUDE_LINK}-second`, TRACKER_LINK])]);
  f.setUrl('https://platform.claude.com/login');
  await fails(f.options, 'ambiguous');
});

const siblingMessage = links => message({
  from: 'Sibling <no-reply@mail.siblingcorp.com>',
  body: `Sign in to Example: ${links.join('\n')}`,
  dkim: 'mx.google.com; dkim=pass header.d=siblingcorp.com',
});

test('a non-aliased sibling sender still needs an explicit sender', async t => {
  const tracker = 'https://url1.mail.siblingcorp.com/ls/click?upn=private-verify-tracker';
  const direct = 'https://app.examplesite.com/magic-link#private-site-link';
  const f = await fixture(t, [siblingMessage([direct, tracker])]);
  f.setUrl('https://app.examplesite.com/login');
  await fails(f.options, 'sender_mismatch');
  await (await waitForEmailCode({ ...f.options, sender: 'siblingcorp.com' })).openLink(f.tab);
  assert.deepEqual(f.navigations, [direct]);
});

test('a tracker-only email from another brand still fails without sender', async t => {
  const tracker = 'https://url1.mail.siblingcorp.com/ls/click?upn=private-verify-tracker';
  const f = await fixture(t, [siblingMessage([tracker])]);
  f.setUrl('https://app.examplesite.com/login');
  await fails(f.options, 'sender_mismatch');
  assert.deepEqual(f.navigations, []);
});

test('a tracker-only email on the site brand itself still opens its tracker', async t => {
  const tracker = 'https://url1.mail.examplesite.com/ls/click?upn=private-verify-tracker';
  const f = await fixture(t, [message({ from: 'Example <no-reply@mail.examplesite.com>',
    body: `Sign in to Example: ${tracker}`, dkim: 'mx.google.com; dkim=pass header.d=examplesite.com' })]);
  f.setUrl('https://app.examplesite.com/login');
  await (await waitForEmailCode(f.options)).openLink(f.tab);
  assert.deepEqual(f.navigations, [tracker]);
});

test('sender_mismatch says when to retry with sender', () => {
  assert.match(new EmailCodeError('sender_mismatch').message, /call again once with sender set to that domain; otherwise ask the user/);
});
