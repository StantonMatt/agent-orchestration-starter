import test from 'node:test';
import assert from 'node:assert/strict';
import { chmod, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { platform, tmpdir, userInfo } from 'node:os';
import { join } from 'node:path';
import { inspect } from 'node:util';
import { waitForSmsCode, lastSmsCode, codeFromFile, findPneud, SmsCodeError, SMS_CODE_ERROR_CODES, PNEU_EXIT } from '../scripts/sms-code.mjs';

const CODE = '613902';
const ORIGINAL = { PATH: process.env.PATH, HOME: process.env.HOME };

// A fake pneud on a temporary PATH and HOME, so the real one is never run.
async function fixture(t, { mode = 'ok', output = CODE, count = 1, raw } = {}) {
  const dir = await mkdtemp(join(tmpdir(), 'sms-code-test-'));
  const bin = join(dir, 'bin'), home = join(dir, 'home'), log = join(dir, 'args');
  process.env.PATH = bin;
  process.env.HOME = home;
  const json = raw ?? JSON.stringify({ code: output, sender: 'Example Bank', received_at: 1, count });
  const script = mode === 'ok' ? `printf '%s\\n' '${json}'`
    : mode === 'sleep' ? 'exec /bin/sleep 30' : `echo 'pneud: failed' >&2; exit ${mode}`;
  await mkdir(bin);
  await writeFile(join(bin, 'pneud'), `#!/bin/sh\nprintf '%s\\n' "$@" >> '${log}'\necho call >> '${log}.calls'\n${script}\n`);
  await chmod(join(bin, 'pneud'), 0o755);
  t.after(async () => {
    process.env.PATH = ORIGINAL.PATH;
    process.env.HOME = ORIGINAL.HOME;
    await rm(dir, { recursive: true, force: true });
  });
  let url = 'https://login.example.com/verify';
  const filled = [];
  const axCalls = [];
  const tab = { id: `tab-${Math.random()}`, url: async () => url, ax: {
    setValue: async (index, value) => { axCalls.push(['setValue', index]); filled.push([index, value]); },
    typeText: async (index, value) => { axCalls.push(['typeText', index]); filled.push([index, value]); },
    pressKey: async (index, key) => { axCalls.push(['pressKey', index, key]); },
  } };
  const since = new Date();
  return {
    bin, tab, filled, axCalls, since, options: { site: tab, since },
    move: next => { url = next; },
    args: async () => (await readFile(log, 'utf8')).trim().split('\n'),
    calls: async () => (await readFile(`${log}.calls`, 'utf8').catch(() => '')).split('\n').filter(Boolean).length,
  };
}

function expectError(code) {
  return error => {
    assert.ok(error instanceof SmsCodeError);
    assert.equal(error.code, code);
    assert.ok(!error.message.includes(CODE) && !error.stack.includes(CODE));
    return true;
  };
}

test('fills the code from pneud and returns only non-secret info', async t => {
  const f = await fixture(t);
  const sms = await waitForSmsCode({ ...f.options, sender: 'Example Bank' });
  assert.deepEqual(await f.args(), ['sms-code', '--json', '--since', String(+f.since), '--wait', '120', '--sender', 'Example Bank']);
  assert.equal(inspect(sms), '[SmsCode]');
  assert.equal(JSON.stringify(sms), '{}');
  assert.ok(!JSON.stringify(sms.info).includes(CODE));
  assert.equal(sms.info.sender, 'Example Bank');
  const filled = [];
  const result = await sms.fill({ fill: async value => filled.push(value) });
  assert.deepEqual(filled, [CODE]);
  assert.equal(result.filled, true);
  assert.equal(result.verified, false);
  assert.equal(result.receivedAt, sms.info.receivedAt);
  assert.ok(!JSON.stringify(result).includes(CODE));
  await sms.fill({ ax: 4 });
  assert.deepEqual(f.filled, [[4, CODE]]);
  assert.deepEqual(f.axCalls, [['pressKey', 4, 'ctrl+a'], ['pressKey', 4, 'BackSpace'], ['typeText', 4]]);
});

test('SMS code typing does not start when the tab moves during the clearing keys', async t => {
  const f = await fixture(t);
  const sms = await waitForSmsCode(f.options);
  const pressKey = f.tab.ax.pressKey;
  f.tab.ax.pressKey = async (index, key) => { await pressKey(index, key); if (key === 'BackSpace') f.move('https://evil.example/'); };
  await assert.rejects(sms.fill({ ax: 4 }), expectError('host_mismatch'));
  assert.deepEqual(f.filled, []);
});

test('explicit setValue still injects an SMS code', async t => {
  const f = await fixture(t);
  await (await waitForSmsCode(f.options)).fill({ ax: 5, method: 'setValue' });
  assert.deepEqual(f.filled, [[5, CODE]]);
  assert.deepEqual(f.axCalls, [['setValue', 5]]);
});

test('a repeated wait for the same tab and since reuses the handle', async t => {
  const f = await fixture(t);
  const sms = await waitForSmsCode({ ...f.options, timeoutMs: 30000 });
  assert.deepEqual((await f.args()).slice(4, 6), ['--wait', '30']);
  assert.equal(await waitForSmsCode({ ...f.options, site: { ...f.tab } }), sms);
  assert.equal(lastSmsCode(), sms);
  assert.equal(await f.calls(), 1);
  assert.notEqual(await waitForSmsCode({ ...f.options, since: new Date(+f.since - 1) }), sms);
  assert.equal(await f.calls(), 2);
});

test('pneud gets XDG_RUNTIME_DIR on Linux even when the runtime lacks it', async t => {
  const f = await fixture(t);
  const saved = process.env.XDG_RUNTIME_DIR;
  delete process.env.XDG_RUNTIME_DIR;
  t.after(() => { if (saved !== undefined) process.env.XDG_RUNTIME_DIR = saved; });
  await writeFile(join(f.bin, 'pneud'), `#!/bin/sh\nprintf '%s\\n' "$HOME" "$XDG_RUNTIME_DIR" > '${f.bin}/env'\nprintf '%s\\n' '{"code":"${CODE}","count":1}'\n`);
  await waitForSmsCode(f.options);
  const [home, runtime] = (await readFile(join(f.bin, 'env'), 'utf8')).split('\n');
  assert.equal(home, process.env.HOME);
  if (platform() === 'linux') assert.equal(runtime, `/run/user/${userInfo().uid}`);
});

test('more than one fresh code is ambiguous and nothing is filled', async t => {
  const f = await fixture(t, { count: 2 });
  await assert.rejects(waitForSmsCode(f.options), expectError('ambiguous'));
});

test('output that is not Pneu JSON with a count is a Pneu failure', async t => {
  for (const raw of [CODE, '{"code":"' + CODE + '"}', '{"code":"' + CODE + '","count":0}']) {
    await t.test(raw.length > 10 ? 'json' : 'plain', async t => {
      const f = await fixture(t, { raw });
      await assert.rejects(waitForSmsCode(f.options), expectError('pneu_failed'));
    });
  }
});

test('each pneud exit status maps to its error code', async t => {
  for (const [code, status] of [...Object.entries(PNEU_EXIT), ['pneu_failed', 1], ['pneu_failed', 2]]) {
    await t.test(code, async t => {
      const f = await fixture(t, { mode: status });
      await assert.rejects(waitForSmsCode(f.options), expectError(code));
    });
  }
  assert.ok(SMS_CODE_ERROR_CODES.includes('pneu_missing'));
});

test('output that is not one plain code is a Pneu failure and stays hidden', async t => {
  for (const output of ['', 'not a code', `${CODE} ${CODE}`, 'ABCDEF']) {
    await t.test(JSON.stringify(output), async t => {
      const f = await fixture(t, { output });
      await assert.rejects(waitForSmsCode(f.options), error => {
        assert.equal(error.code, 'pneu_failed');
        assert.ok(!output || !error.message.includes(output));
        return true;
      });
    });
  }
  const f = await fixture(t, { output: 'G-482913' });
  await (await waitForSmsCode(f.options)).fill({ ax: 1 });
  assert.deepEqual(f.filled, [[1, 'G-482913']]);
});

test('a missing pneud is pneu_missing', async t => {
  const f = await fixture(t);
  await rm(join(f.bin, 'pneud'));
  assert.equal(await findPneud(), null);
  await assert.rejects(waitForSmsCode(f.options), expectError('pneu_missing'));
});

test('a pneud that never answers is killed and reported unreachable', async t => {
  const f = await fixture(t, { mode: 'sleep' });
  const started = Date.now();
  await assert.rejects(waitForSmsCode({ ...f.options, timeoutMs: 0 }), expectError('pneu_unreachable'));
  assert.ok(Date.now() - started < 15000);
});

test('bad options are refused before pneud runs', async t => {
  const f = await fixture(t);
  for (const options of [
    {}, { site: 'https://login.example.com', since: f.since },
    { site: { url: async () => 'http://login.example.com/' }, since: f.since },
    { ...f.options, since: Date.now() },
    { ...f.options, since: new Date(Date.now() - 16 * 60 * 1000) },
    { ...f.options, timeoutMs: 181000 },
    { ...f.options, sender: '--wait' }, { ...f.options, sender: 'a\nb' }, { ...f.options, sender: '' }]) {
    await assert.rejects(waitForSmsCode(options), expectError('bad_options'));
  }
  assert.equal(await f.calls(), 0);
});

test('a fill after the tab moved hosts is refused and drops the handle', async t => {
  const f = await fixture(t);
  const sms = await waitForSmsCode(f.options);
  f.move('https://evil.example.net/verify');
  await assert.rejects(sms.fill({ ax: 1 }), expectError('host_mismatch'));
  f.move('https://login.example.com/verify');
  await assert.rejects(sms.fill({ ax: 1 }), expectError('no_sms'));
  assert.equal(lastSmsCode(), null);
  assert.deepEqual(f.filled, []);
});

test('a code fills an array of per-box targets one character each; a count mismatch types nothing', async t => {
  const f = await fixture(t);
  const boxes = Array.from(CODE, (_, i) => ({ ax: i + 1 }));
  await (await waitForSmsCode(f.options)).fill(boxes);
  // AX boxes can't be read, so every box clears, last first, before any typing.
  const last = Array.from(CODE, (_, i) => CODE.length - i);
  assert.deepEqual(f.axCalls, [...last.map(n => ['setValue', n]), ...Array.from(CODE, (_, i) => ['typeText', i + 1])]);
  assert.deepEqual(f.filled, [...last.map(n => [n, '']), ...Array.from(CODE, (char, i) => [i + 1, char])]);
  const g = await fixture(t);
  await assert.rejects((await waitForSmsCode(g.options)).fill([...boxes, { ax: 7 }]), expectError('bad_target'));
  assert.deepEqual(g.axCalls, []);
});

test('browser errors are reported without their details', async t => {
  const f = await fixture(t);
  await assert.rejects((await waitForSmsCode(f.options)).fill({ fill: async () => { throw new Error(`Permission denied ${CODE}`); } }),
    expectError('browser_refused'));
  const g = await fixture(t);
  await assert.rejects((await waitForSmsCode(g.options)).fill({ fill: async () => { throw new Error('timeout'); } }),
    expectError('fill_failed'));
  await assert.rejects((await waitForSmsCode(g.options)).fill({}), expectError('bad_target'));
});

test('a request_secret code file fills per-box targets, stays hidden and is deleted only after a fill works', async t => {
  const f = await fixture(t);
  const file = join(f.bin, 'code'), boxes = Array.from(CODE, (_, i) => ({ ax: i + 1 }));
  await writeFile(file, ` ${CODE.slice(0, 3)} ${CODE.slice(3)}\n`);
  const code = await codeFromFile({ site: f.tab, path: file });
  assert.equal(inspect(code), '[SmsCode]');
  await assert.rejects(code.fill([...boxes, { ax: 7 }]), expectError('bad_target'));
  await readFile(file);
  assert.ok(!JSON.stringify(await code.fill(boxes)).includes(CODE));
  assert.deepEqual(f.filled.slice(-CODE.length), Array.from(CODE, (char, i) => [i + 1, char]));
  await assert.rejects(readFile(file), { code: 'ENOENT' });
  for (const [path, text] of [[join(f.bin, 'none'), null], [join(f.bin, 'bad'), 'not a code\n']]) {
    if (text) await writeFile(path, text);
    await assert.rejects(codeFromFile({ site: f.tab, path }), expectError('no_code_file'));
  }
  await assert.rejects(codeFromFile({ site: f.tab, path: 'code' }), expectError('bad_options'));
});
