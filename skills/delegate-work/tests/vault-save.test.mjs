import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, rm, chmod, symlink } from 'node:fs/promises';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { inspect } from 'node:util';
import { createVaultPassword, VaultSaveError } from '../scripts/vault-save.mjs';

const TOKEN = 'fake-service-account-token';
const PASSWORD = 'fake-password-kept-private';
const ITEM = 'aaaaaaaaaaaaaaaaaaaaaaaaaa';
const NEW_ITEM = 'bbbbbbbbbbbbbbbbbbbbbbbbbb';
const TITLE = 'Example test login';
const URL = 'https://example.com/register';
const USERNAME = 'test@example.com';
const metadata = () => ({ id: ITEM, title: TITLE, category: 'LOGIN',
  urls: [{ href: URL }], fields: [
    { id: 'username', label: 'username', type: 'STRING', purpose: 'USERNAME', value: USERNAME },
    { id: 'password', label: 'password', type: 'CONCEALED', purpose: 'PASSWORD', value: PASSWORD },
  ] });

async function fixture(t, options = {}) {
  const prior = process.env.ALLOW_PASSWORD_ARGV;
  t.after(() => { if (prior === undefined) delete process.env.ALLOW_PASSWORD_ARGV; else process.env.ALLOW_PASSWORD_ARGV = prior; });
  process.env.ALLOW_PASSWORD_ARGV = '1';
  const dir = await mkdtemp(join(tmpdir(), 'vault-save-test-'));
  const tokenFile = join(dir, 'token');
  await writeFile(tokenFile, TOKEN + '\n', { mode: 0o600 });
  t.after(() => rm(dir, { recursive: true, force: true }));
  const calls = [];
  let url = URL;
  let existingRead = false;
  const items = new Map([[ITEM, metadata()]]);
  const axCalls = [];
  const tab = { url: async () => url, ax: {
    setValue: async (_index, value) => { axCalls.push('setValue'); writes.push(value); },
    typeText: async (_index, value) => { axCalls.push('typeText'); writes.push(value); },
    pressKey: async (_index, key) => { axCalls.push(key); },
  } };
  const writes = [];
  let handler = options.handler;
  const defaults = argv => {
    if (argv[0] === 'read') return items.get(argv[1].split('/')[3]).fields.find(field => field.id === 'password').value;
    if (argv[1] === 'get') { existingRead = true; return JSON.stringify(items.get(argv[2])); }
    if (argv[1] === 'create') {
      const id = existingRead ? NEW_ITEM : ITEM;
      const item = { ...metadata(), id, title: argv[argv.indexOf('--title') + 1],
        urls: [{ href: argv[argv.indexOf('--url') + 1] }] };
      if (id === NEW_ITEM) item.fields.find(field => field.id === 'password').value = PASSWORD + '-staged';
      items.set(id, item);
      return JSON.stringify(item);
    }
    if (argv[1] === 'delete') {
      items.delete(argv[2]);
      return '';
    }
    if (argv[1] === 'edit') {
      const item = items.get(argv[2]);
      const assignment = argv.find(arg => arg.startsWith('password='));
      if (assignment !== undefined) item.fields.find(field => field.id === 'password').value = assignment.slice('password='.length);
      if (argv.some(arg => arg.startsWith('--generate-password='))) item.fields.find(field => field.id === 'password').value = PASSWORD + '-next';
      return JSON.stringify(item);
    }
    throw new Error('Unexpected fake op command');
  };
  const runOp = async (file, argv, config) => {
    calls.push({ file, argv, config });
    return handler ? handler(file, argv, config, () => defaults(argv)) : defaults(argv);
  };
  const deps = { tokenFile, runOp };
  return { dir, tokenFile, calls, deps, tab, writes, axCalls, items,
    options: { tab, username: USERNAME, title: TITLE },
    target: { fill: async value => { writes.push(value); }, evaluate: async () => [10, true] },
    setUrl(value) { url = value; }, setHandler(value) { handler = value; } };
}

async function rejectsCode(action, code) {
  await assert.rejects(action, error => {
    assert.ok(error instanceof VaultSaveError);
    assert.equal(error.code, code);
    for (const text of [String(error), error.stack, inspect(error), inspect(error, { showHidden: true }), JSON.stringify(error)]) {
      assert.ok(!text.includes(TOKEN)); assert.ok(!text.includes(PASSWORD));
    }
    assert.equal(error.cause, undefined);
    return true;
  });
}

test('creates in Agents with generated password, no shell, and token only in env', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword(f.options, f.deps);
  assert.ok(Object.isFrozen(saved)); assert.ok(Object.isFrozen(saved.info));
  assert.deepEqual(saved.info, { itemId: ITEM, title: TITLE });
  assert.equal(f.calls.length, 1);
  assert.equal(f.calls[0].file, fileURLToPath(new globalThis.URL('../../../bin/op', import.meta.url)));
  assert.deepEqual(f.calls[0].argv, ['item', 'create', '--vault', 'Agents', '--category', 'login',
    '--title', TITLE, '--url', 'https://example.com', 'username=' + USERNAME, '--generate-password=letters,digits,symbols,24', '--format', 'json']);
  assert.equal(f.calls[0].config.shell, false);
  assert.equal(f.calls[0].config.env.OP_CACHE, 'false');
  assert.equal(f.calls[0].config.env.OP_SERVICE_ACCOUNT_TOKEN, TOKEN);
  assert.ok(!JSON.stringify(f.calls[0].argv).includes(TOKEN));
  for (const value of [saved, saved.info, await saved.fillPassword(f.target), await saved.fillPassword(f.target)]) {
    for (const text of [inspect(value), inspect(value, { showHidden: true }), JSON.stringify(value)]) {
      assert.ok(!text.includes(PASSWORD)); assert.ok(!text.includes(TOKEN));
    }
  }
  assert.deepEqual(f.writes, [PASSWORD, PASSWORD]);
  assert.deepEqual(f.calls[1].argv, ['read', `op://Agents/${ITEM}/password`, '--no-newline']);
});

test('op gets HOME and PATH even when node_repl passes neither, and keeps ones it does pass', async t => {
  const previous = globalThis.nodeRepl;
  t.after(() => { globalThis.nodeRepl = previous; });
  globalThis.nodeRepl = { env: { LANG: 'C' } };
  const f = await fixture(t);
  await createVaultPassword(f.options, f.deps);
  const env = f.calls[0].config.env;
  assert.equal(env.HOME, homedir());
  assert.ok(env.PATH.split(':').includes(`${homedir()}/.local/bin`));
  assert.equal(env.LANG, 'C');
  globalThis.nodeRepl = { env: { HOME: '/h', PATH: '/p' } };
  const g = await fixture(t);
  await createVaultPassword(g.options, g.deps);
  assert.equal(g.calls[0].config.env.HOME, '/h');
  assert.equal(g.calls[0].config.env.PATH, '/p');
});

test('regenerates the same item with a revised recipe and returns only metadata', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword(f.options, f.deps);
  assert.deepEqual(await saved.regenerate({ recipe: 'letters,digits,20' }), saved.info);
  assert.deepEqual(f.calls[1].argv, ['item', 'edit', ITEM, '--vault', 'Agents', '--generate-password=letters,digits,20', '--format', 'json']);
  await saved.fillPassword({ ax: 2 });
  assert.deepEqual(f.writes, [PASSWORD + '-next']);
  assert.deepEqual(f.axCalls, ['ctrl+a', 'BackSpace', 'typeText'], 'AX fills clear, then type by default');
  await saved.fillPassword({ ax: 2, method: 'setValue' });
  assert.deepEqual(f.axCalls.at(-1), 'setValue');
});

test('changing a password requires local opt-in before any vault call', async t => {
  const f = await fixture(t);
  delete process.env.ALLOW_PASSWORD_ARGV;
  await rejectsCode(() => createVaultPassword({ ...f.options, itemId: ITEM }, f.deps), 'change_disabled');
  assert.equal(f.calls.length, 0);
});

test('existing-item changes preserve the original and stage a separate login after validation', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  assert.deepEqual(saved.info, { itemId: NEW_ITEM, title: TITLE + ' (new password)', replaces: ITEM });
  assert.deepEqual(f.calls.map(call => call.argv.slice(0, 3)), [['item', 'get', ITEM], ['item', 'create', '--vault']]);
  assert.equal(f.items.get(ITEM).title, TITLE);
  await saved.regenerate();
  assert.equal(f.calls.at(-1).argv[2], NEW_ITEM);
  const mismatch = await fixture(t, { handler: () => JSON.stringify({ ...metadata(), urls: [{ href: 'https://other.example' }] }) });
  await rejectsCode(() => createVaultPassword({ ...mismatch.options, itemId: ITEM }, mismatch.deps), 'item_mismatch');
  assert.equal(mismatch.calls.length, 1);
});

test('URL-only creation works; filling requires a bound tab; tab origin cannot change', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword({ url: URL, username: USERNAME }, f.deps);
  await rejectsCode(() => saved.fillPassword(f.target), 'host_mismatch');
  const bound = await createVaultPassword(f.options, f.deps);
  f.setUrl('https://other.example');
  await rejectsCode(() => bound.fillPassword(f.target), 'host_mismatch');
  assert.equal(f.writes.length, 0);
});

test('checks origin again after op reads; rejects bad targets before fetching a password', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword(f.options, f.deps);
  await rejectsCode(() => saved.fillPassword({}), 'bad_target');
  assert.equal(f.calls.length, 1);
  f.setHandler((_file, argv) => { if (argv[0] === 'read') { f.setUrl('https://other.example'); return PASSWORD; } });
  await rejectsCode(() => saved.fillPassword(f.target), 'host_mismatch');
  assert.equal(f.writes.length, 0);
});

test('maps CLI and browser errors without leaking subprocess output, causes or passwords', async t => {
  for (const [cause, code] of [[{ code: 'ENOENT' }, 'op_missing'], [{ code: 1 }, 'op_failed']]) {
    const f = await fixture(t, { handler: () => { throw Object.assign(new Error(TOKEN + PASSWORD), cause, { stdout: PASSWORD, stderr: TOKEN }); } });
    await rejectsCode(() => createVaultPassword(f.options, f.deps), code);
  }
  const f = await fixture(t);
  const saved = await createVaultPassword(f.options, f.deps);
  await rejectsCode(() => saved.fillPassword({ fill: async () => { throw new Error(PASSWORD + TOKEN); } }), 'fill_failed');
  await rejectsCode(() => saved.fillPassword({ fill: async () => { throw new Error('permission denied ' + PASSWORD); } }), 'browser_refused');
  f.setHandler(() => { throw new Error(PASSWORD + TOKEN); });
  await rejectsCode(() => saved.regenerate(), 'op_failed');
});

test('maps forbidden child_process dynamic import and rejects missing/insecure/symlink tokens', async t => {
  const f = await fixture(t);
  await rejectsCode(() => createVaultPassword(f.options, { tokenFile: f.tokenFile,
    loadChildProcess: async () => { throw new Error(TOKEN); } }), 'child_process_unavailable');
  await rejectsCode(() => createVaultPassword(f.options, { ...f.deps, tokenFile: join(f.dir, 'missing') }), 'no_token');
  await chmod(f.tokenFile, 0o644);
  await rejectsCode(() => createVaultPassword(f.options, f.deps), 'no_token');
  await chmod(f.tokenFile, 0o600);
  await symlink(f.tokenFile, join(f.dir, 'link'));
  await rejectsCode(() => createVaultPassword(f.options, { ...f.deps, tokenFile: join(f.dir, 'link') }), 'no_token');
});

test('rejects unsafe input and malformed op responses with static errors', async t => {
  const f = await fixture(t);
  for (const input of [{ url: 'http://example.com' }, { recipe: 'bad,' + PASSWORD }, { itemId: '--help' }]) {
    await rejectsCode(() => createVaultPassword({ ...f.options, ...input }, f.deps), 'bad_input');
  }
  for (const output of [PASSWORD, '{}', JSON.stringify({ id: PASSWORD, title: TOKEN })]) {
    f.setHandler(() => output);
    await rejectsCode(() => createVaultPassword(f.options, f.deps), 'op_failed');
  }
});


test('typing stops when the page moves mid-fill, and the fill is uncertain', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword(f.options, f.deps);
  const typed = [];
  const field = { fill: async () => {}, press: async () => {},
    pressSequentially: async text => { typed.push(text); f.setUrl('https://other.example'); } };
  await rejectsCode(() => saved.fillPassword(field), 'fill_uncertain');
  assert.equal(typed.length, 1, 'no chunk after the page moved');
});

test('a password with a control character is refused before any key; setValue still injects', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword(f.options, f.deps);
  const value = 'pw\tsecond-part';
  f.setHandler((_file, argv) => (argv[0] === 'read' ? value : undefined));
  await assert.rejects(saved.fillPassword({ ax: 2 }), error => {
    assert.equal(error.code, 'control_characters');
    assert.ok(!inspect(error, { showHidden: true }).includes(value));
    return true;
  });
  assert.deepEqual(f.axCalls, []);
  await saved.fillPassword({ ax: 2, method: 'setValue' });
  assert.deepEqual(f.writes, [value]);
});

test('navigation during a fill is uncertain and disables further fills', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword(f.options, f.deps);
  await rejectsCode(() => saved.fillPassword({ fill: async () => f.setUrl('https://other.example') }), 'fill_uncertain');
  f.setUrl(URL);
  const reads = f.calls.length;
  await rejectsCode(() => saved.fillPassword(f.target), 'unavailable');
  assert.equal(f.calls.length, reads);
});

test('browser refusal disables further fills; empty reads and fields are rejected safely', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword(f.options, f.deps);
  await rejectsCode(() => saved.fillPassword({ fill: async () => { throw new Error('blocked ' + PASSWORD); } }), 'browser_refused');
  await rejectsCode(() => saved.fillPassword(f.target), 'unavailable');
  const empty = await createVaultPassword(f.options, f.deps);
  await rejectsCode(() => empty.fillPassword({ fill: async () => {}, evaluate: async () => [0, true] }), 'fill_failed');
  f.setHandler(() => '');
  await rejectsCode(() => empty.fillPassword(f.target), 'op_failed');
});

test('token is absent from every process option except env; node_repl env works', async t => {
  const f = await fixture(t);
  const previous = globalThis.nodeRepl;
  globalThis.nodeRepl = { env: { PATH: '/fake/bin', TEST_MARKER: 'node-repl', OP_DEBUG: 'true', OP_CACHE: 'true' } };
  t.after(() => { if (previous === undefined) delete globalThis.nodeRepl; else globalThis.nodeRepl = previous; });
  await createVaultPassword(f.options, f.deps);
  assert.equal(f.calls[0].config.env.TEST_MARKER, 'node-repl');
  assert.equal(f.calls[0].config.env.OP_DEBUG, 'false');
  assert.equal(f.calls[0].config.env.OP_CACHE, 'false');
  const { env, ...otherOptions } = f.calls[0].config;
  const { OP_SERVICE_ACCOUNT_TOKEN, ...otherEnv } = env;
  assert.equal(OP_SERVICE_ACCOUNT_TOKEN, TOKEN);
  assert.ok(!JSON.stringify([otherOptions, otherEnv]).includes(TOKEN));
});


test('create confirm is a no-op; discard deletes a failed sign-up and invalidates its handle', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword(f.options, f.deps);
  assert.deepEqual(await saved.confirm(), saved.info);
  assert.equal(f.calls.length, 1);
  assert.deepEqual(await saved.confirm(), saved.info);
  await rejectsCode(() => saved.discard(), 'already_confirmed');
  const failed = await fixture(t);
  const rejected = await createVaultPassword(failed.options, failed.deps);
  await rejected.discard();
  assert.deepEqual(failed.calls.at(-1).argv, ['item', 'delete', ITEM, '--vault', 'Agents']);
  assert.equal(failed.items.has(ITEM), false);
  await rejectsCode(() => rejected.fillPassword(failed.target), 'unavailable');
  await rejectsCode(() => rejected.regenerate(), 'unavailable');
  await rejectsCode(() => rejected.confirm(), 'unavailable');
});

test('change discard removes only the staged login and leaves the working original intact', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  const before = structuredClone(f.items.get(ITEM));
  await saved.discard();
  assert.deepEqual(f.items.get(ITEM), before);
  assert.equal(f.items.has(NEW_ITEM), false);
  assert.deepEqual(f.calls.at(-1).argv, ['item', 'delete', NEW_ITEM, '--vault', 'Agents']);
});

test('change confirm preserves the original id, OTP, notes, URLs, tags and custom fields', async t => {
  const f = await fixture(t);
  const original = f.items.get(ITEM);
  Object.assign(original, { tags: ['agent-test'], sections: [{ id: 'custom', label: 'Custom' }],
    urls: [{ href: URL, primary: true }, { href: 'https://example.org/extra' }] });
  original.fields.push({ id: 'otp', label: 'one-time password', type: 'OTP', value: 'otpauth://totp/test?secret=FAKESEED' },
    { id: 'notesPlain', label: 'notes', type: 'STRING', value: 'Keep these notes' },
    { id: 'customField', label: 'Custom value', type: 'STRING', section: { id: 'custom' }, value: 'Keep this too' });
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  // Changes made while the site form is open must also survive confirmation.
  f.items.get(ITEM).fields.find(field => field.id === 'notesPlain').value = 'Updated while form open';
  const expected = structuredClone(f.items.get(ITEM));
  expected.fields.find(field => field.id === 'password').value = PASSWORD + '-staged';
  assert.deepEqual(await saved.confirm(), { itemId: ITEM, title: TITLE });
  assert.deepEqual(f.items.get(ITEM), expected);
  assert.equal(f.items.has(NEW_ITEM), false);
  assert.deepEqual(saved.info, { itemId: ITEM, title: TITLE });
  const edit = f.calls.find(call => call.argv[1] === 'edit');
  assert.deepEqual(edit.argv, ['item', 'edit', ITEM, '--vault', 'Agents', 'password=' + PASSWORD + '-staged']);
  for (const call of f.calls) assert.ok(!call.argv.includes('--template'));
  const count = f.calls.length;
  await saved.confirm(); assert.equal(f.calls.length, count);
  await rejectsCode(() => saved.discard(), 'already_confirmed');
  await rejectsCode(() => saved.regenerate(), 'already_confirmed');
});

test('original-password write failure leaves both logins and blocks accepted-password discard', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  const before = structuredClone(f.items.get(ITEM));
  f.setHandler((_file, argv, _config, fallback) => {
    if (argv[1] === 'edit') throw Object.assign(new Error('op ' + argv.join(' ')), {
      stdout: argv.join(' '), stderr: TOKEN, spawnargs: argv, cause: new Error(PASSWORD),
    });
    return fallback();
  });
  await rejectsCode(() => saved.confirm(), 'update_failed');
  assert.deepEqual(f.items.get(ITEM), before);
  assert.ok(f.items.has(NEW_ITEM));
  await rejectsCode(() => saved.discard(), 'confirmation_pending');
  await rejectsCode(() => saved.regenerate(), 'confirmation_pending');
});

test('cleanup failure retains both updated logins; retry does not rewrite the original', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  f.setHandler((_file, argv, _config, fallback) => {
    if (argv[1] === 'delete') throw new Error(PASSWORD + TOKEN);
    return fallback();
  });
  await rejectsCode(() => saved.confirm(), 'cleanup_failed');
  assert.ok(f.items.has(ITEM)); assert.ok(f.items.has(NEW_ITEM));
  assert.equal(f.items.get(ITEM).fields.find(field => field.id === 'password').value, PASSWORD + '-staged');
  await rejectsCode(() => saved.discard(), 'confirmation_pending');
  f.setHandler(null);
  await saved.confirm();
  assert.equal(f.calls.filter(call => call.argv[1] === 'edit').length, 1);
  assert.deepEqual(saved.info, { itemId: ITEM, title: TITLE });
});

test('URLs passed to op contain only the origin; only confirm uses a password assignment', async t => {
  for (const change of [false, true]) {
    const f = await fixture(t);
    const resetToken = 'RESET_TOKEN_MUST_STAY_OUT_OF_VAULT';
    f.setUrl('https://example.com/reset/' + resetToken + '?token=' + resetToken + '#' + resetToken);
    const saved = await createVaultPassword({ ...f.options, ...(change ? { itemId: ITEM } : {}) }, f.deps);
    await saved.regenerate();
    await saved.fillPassword(f.target);
    await saved.confirm();
    for (const call of f.calls) {
      assert.ok(!JSON.stringify(call.argv).includes(resetToken));
      assert.ok(!JSON.stringify(call.argv.filter(arg => !arg.startsWith('password='))).includes(PASSWORD));
      assert.ok(!JSON.stringify(call.argv).includes(TOKEN));
      if (call.argv.includes('--url')) assert.equal(call.argv[call.argv.indexOf('--url') + 1], 'https://example.com');
    }
  }
});

test('failed discard never touches the original and disables use of the staged login', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  f.setHandler((_file, argv, _config, fallback) => {
    if (argv[1] === 'delete') throw new Error(PASSWORD + TOKEN);
    return fallback();
  });
  await rejectsCode(() => saved.discard(), 'discard_failed');
  assert.ok(f.items.has(ITEM)); assert.ok(f.items.has(NEW_ITEM));
  await rejectsCode(() => saved.fillPassword(f.target), 'unavailable');
  await rejectsCode(() => saved.regenerate(), 'unavailable');
  await rejectsCode(() => saved.confirm(), 'unavailable');
  f.setHandler(null);
  await saved.discard();
  assert.ok(f.items.has(ITEM)); assert.equal(f.items.has(NEW_ITEM), false);
});

test('discard cannot race confirmation and delete a password the site accepted', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  f.setHandler(async (_file, argv, _config, fallback) => {
    if (argv[1] === 'edit') await gate;
    return fallback();
  });
  const confirmation = saved.confirm();
  try { await rejectsCode(() => saved.discard(), 'busy'); }
  finally { release(); }
  await confirmation;
  assert.ok(f.items.has(ITEM)); assert.equal(f.items.has(NEW_ITEM), false);
  await rejectsCode(() => saved.discard(), 'already_confirmed');
});


test('verification failure keeps the replacement instead of deleting the accepted password', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  f.setHandler((_file, argv, _config, fallback) => {
    const result = fallback();
    if (argv[1] === 'edit') f.items.get(ITEM).fields[0].label = 'Unexpected edit';
    return result;
  });
  await rejectsCode(() => saved.confirm(), 'verification_failed');
  assert.ok(f.items.has(ITEM)); assert.ok(f.items.has(NEW_ITEM));
  assert.equal(f.calls.some(call => call.argv[1] === 'delete'), false);
});


test('password assignments preserve opaque passkeys and attachments', async t => {
  const f = await fixture(t);
  Object.assign(f.items.get(ITEM), { passkeys: [{ id: 'passkey' }], files: [{ id: 'attachment' }] });
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  await saved.confirm();
  assert.deepEqual(f.items.get(ITEM).passkeys, [{ id: 'passkey' }]);
  assert.deepEqual(f.items.get(ITEM).files, [{ id: 'attachment' }]);
  assert.deepEqual(f.calls.find(call => call.argv[1] === 'edit').argv,
    ['item', 'edit', ITEM, '--vault', 'Agents', 'password=' + PASSWORD + '-staged']);
});

test('a lost successful-edit reply preserves recovery and confirm retries without another write', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  f.setHandler((_file, argv, _config, fallback) => {
    const output = fallback();
    if (argv[1] === 'edit') throw new Error(PASSWORD + TOKEN);
    return output;
  });
  await rejectsCode(() => saved.confirm(), 'update_failed');
  assert.equal(f.items.size, 2);
  f.setHandler(null);
  await saved.confirm();
  assert.equal(f.calls.filter(call => call.argv[1] === 'edit').length, 1);
  assert.deepEqual(saved.info, { itemId: ITEM, title: TITLE });
});


test('confirm uses one literal password assignment and no template for special characters', async t => {
  const f = await fixture(t);
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  const special = PASSWORD + '= .\\ spaces';
  f.items.get(NEW_ITEM).fields.find(field => field.id === 'password').value = special;
  await saved.confirm();
  const edit = f.calls.find(call => call.argv[1] === 'edit');
  assert.deepEqual(edit.argv, ['item', 'edit', ITEM, '--vault', 'Agents', 'password=' + special]);
  assert.equal(edit.config.shell, false);
  assert.equal(f.items.get(ITEM).fields.find(field => field.id === 'password').value, special);
});

test('confirm tolerates OTP rollover while preserving the seed and all stable metadata', async t => {
  const f = await fixture(t);
  f.items.get(ITEM).fields.push({ id: 'otp', label: 'OTP', type: 'OTP',
    value: 'otpauth://totp/test?secret=FAKESEED', totp: '111111' });
  const saved = await createVaultPassword({ ...f.options, itemId: ITEM }, f.deps);
  f.setHandler((_file, argv, _config, fallback) => {
    const result = fallback();
    if (argv[1] === 'edit') f.items.get(ITEM).fields.find(field => field.id === 'otp').totp = '222222';
    return result;
  });
  assert.deepEqual(await saved.confirm(), { itemId: ITEM, title: TITLE });
  assert.equal(f.items.get(ITEM).fields.find(field => field.id === 'otp').value, 'otpauth://totp/test?secret=FAKESEED');
  assert.equal(f.items.has(NEW_ITEM), false);
});
