// Unit tests for the CDP proxy filter, the MCP relay and the sign-in tools.
// Run: node --test skills/agent-chrome/tests/
import test from 'node:test';
import assert from 'node:assert/strict';
import { createDocuments, createFilter, createOwnership, claimTarget, allowedUrl, startProxy } from '../scripts/cdp_proxy.mjs';
import { createRelay, createRedactor, hideFieldValues, allowedTools, closeOwned, keepScreenshots, ownedTabsAt, normalizeUrl, playwrightCommand, tokenLike, READ_TOOLS, INTERACTIVE_TOOLS, SIGN_IN_TOOLS, ANCHOR_URL, UPLOAD_TOOL } from '../scripts/agent_chrome_mcp.mjs';
import { createFramer, createRouter, frame, REFUSED } from '../scripts/agent_chrome_broker.mjs';
import { spawn } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs';
import net from 'node:net';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { createSignIn, challengeKind, tokenPresent as tokenPresentForTest } from '../scripts/vault_signin.mjs';

function proxyFixture(ownership = createOwnership()) {
  const toClient = [], toBrowser = [];
  const filter = createFilter({ ownership, toClient: m => toClient.push(m), toBrowser: m => toBrowser.push(m) });
  return { ownership, filter, toClient, toBrowser };
}
const page = (targetId, extra = {}) => ({ targetId, type: 'page', url: 'about:blank', ...extra });

// --- pointer moves: Playwright's one-step jump becomes a short curved path ---

async function pointerSession({ pointers = new Map(), random = Math.random } = {}) {
  const ownership = createOwnership();
  ownership.add('T1');
  const toClient = [], toBrowser = [], sleeps = [];
  const filter = createFilter({ ownership, toClient: m => toClient.push(m), toBrowser: m => toBrowser.push(m),
    pointers, random, sleep: async ms => { sleeps.push(ms); } });
  await filter.fromBrowser({ method: 'Target.attachedToTarget', params: { sessionId: 'S1', targetInfo: page('T1') } });
  toClient.length = 0;
  return { filter, toClient, toBrowser, sleeps, pointers };
}
const nextTurn = () => new Promise(resolve => setImmediate(resolve));
const move = (id, x, y, extra = {}) => ({ id, sessionId: 'S1', method: 'Input.dispatchMouseEvent',
  params: { type: 'mouseMoved', x, y, button: 'none', modifiers: 0, ...extra } });

test('a pointer jump becomes several moves ending exactly at the target, on the original id last', async () => {
  const fx = await pointerSession();
  fx.filter.fromClient(move(5, 400, 300));
  // Sent while the path is in flight: must wait behind the move, not overtake it.
  fx.filter.fromClient({ id: 6, sessionId: 'S1', method: 'Runtime.evaluate', params: { expression: '1' } });
  fx.filter.fromClient({ id: 7, sessionId: 'S-other', method: 'Runtime.evaluate', params: {} });
  await nextTurn();
  const moves = fx.toBrowser.filter(m => m.method === 'Input.dispatchMouseEvent');
  assert.ok(moves.length >= 5 && moves.length <= 8, `${moves.length} moves`);
  assert.deepEqual(fx.toBrowser.map(m => m.id).slice(-2), [5, 6], 'original last among moves, then the queued command');
  assert.deepEqual(moves.at(-1), move(5, 400, 300), 'the original command is forwarded unchanged');
  for (const extra of moves.slice(0, -1)) {
    assert.ok(extra.id >= 2 ** 30, 'extra moves use the proxy’s own ids');
    assert.equal(extra.sessionId, 'S1');
    assert.equal(extra.params.type, 'mouseMoved');
    assert.equal(extra.params.button, 'none');
  }
  const total = fx.sleeps.reduce((a, b) => a + b, 0);
  assert.ok(total >= 150 && total <= 400, `path took ${total} ms`);
  // The refused command's reply still goes out, after the path.
  assert.deepEqual(fx.toClient.map(m => m.id), [7]);
  // Replies to the extra moves are swallowed; the original's reaches the client.
  for (const m of moves) await fx.filter.fromBrowser({ id: m.id, sessionId: 'S1', result: {} });
  assert.deepEqual(fx.toClient.map(m => m.id), [7, 5]);
});

test('small moves, held-button moves and other mouse events pass through unchanged', async () => {
  const fx = await pointerSession();
  fx.filter.fromClient(move(1, 100, 100));
  await nextTurn();
  const before = fx.toBrowser.length;
  fx.filter.fromClient(move(2, 110, 110)); // under 30 px from the last position
  fx.filter.fromClient({ id: 3, sessionId: 'S1', method: 'Input.dispatchMouseEvent', params: { type: 'mousePressed', x: 110, y: 110, button: 'left', clickCount: 1 } });
  fx.filter.fromClient(move(4, 400, 400, { button: 'left', buttons: 1 })); // a drag
  fx.filter.fromClient({ id: 5, sessionId: 'S1', method: 'Input.dispatchMouseEvent', params: { type: 'mouseReleased', x: 400, y: 400, button: 'left', clickCount: 1 } });
  await nextTurn();
  assert.deepEqual(fx.toBrowser.slice(before).map(m => m.id), [2, 3, 4, 5]);
});

test('the next path starts from the last pointer position, shared across connections', async () => {
  const pointers = new Map();
  const first = await pointerSession({ pointers });
  first.filter.fromClient(move(1, 100, 100));
  await nextTurn();
  const second = await pointerSession({ pointers });
  second.filter.fromClient(move(1, 500, 100));
  await nextTurn();
  const [start] = second.toBrowser.filter(m => m.method === 'Input.dispatchMouseEvent');
  assert.ok(start.params.x > 100 && start.params.x < 300, `first step ${start.params.x} heads from 100 toward 500`);
  assert.ok(Math.abs(start.params.y - 100) < 100);
});

test('closing mid-path drops the queue: no late commands, and no ownership token left open', async () => {
  const ownership = createOwnership();
  ownership.add('T1');
  const toBrowser = [];
  let release;
  const filter = createFilter({ ownership, toClient: () => {}, toBrowser: m => toBrowser.push(m),
    sleep: () => new Promise(resolve => { release = resolve; }) });
  await filter.fromBrowser({ method: 'Target.attachedToTarget', params: { sessionId: 'S1', targetInfo: page('T1') } });
  filter.fromClient(move(5, 400, 300));
  filter.fromClient({ id: 6, method: 'Target.createTarget', params: { url: 'about:blank' } });
  filter.fromClient({ id: 7, sessionId: 'S1', method: 'Runtime.evaluate', params: {} });
  filter.close();
  release();
  await nextTurn();
  filter.fromClient({ id: 8, sessionId: 'S1', method: 'Runtime.evaluate', params: {} });
  assert.deepEqual(toBrowser, [], 'nothing is sent after close');
  const started = Date.now();
  await ownership.settled();
  assert.ok(Date.now() - started < 100, 'settled() does not wait on a dropped createTarget');
});

test('mouse events on sessions the run does not own are refused, never smoothed', async () => {
  const fx = await pointerSession();
  fx.filter.fromClient({ ...move(9, 400, 300), sessionId: 'S-user' });
  await nextTurn();
  assert.deepEqual(fx.toBrowser, []);
  assert.match(fx.toClient[0].error.message, /not owned/);
});

test('foreign tabs are hidden, resumed and detached', async () => {
  const { filter, toClient, toBrowser } = proxyFixture();
  await filter.fromBrowser({ method: 'Target.attachedToTarget',
    params: { sessionId: 'S-user', targetInfo: page('USER'), waitingForDebugger: true } });
  assert.deepEqual(toClient, []);
  assert.deepEqual(toBrowser.map(m => [m.method, m.sessionId ?? m.params.sessionId]),
    [['Runtime.runIfWaitingForDebugger', 'S-user'], ['Target.detachFromTarget', 'S-user']]);
  // Replies to those internal commands never reach the client.
  for (const m of toBrowser) await filter.fromBrowser({ id: m.id, result: {} });
  assert.deepEqual(toClient, []);
  // Late events from the hidden session are dropped.
  await filter.fromBrowser({ method: 'Page.frameNavigated', sessionId: 'S-user', params: {} });
  assert.deepEqual(toClient, []);
});

test('a created tab is owned even when Chrome reports the attach before the reply', async () => {
  const { filter, toClient, toBrowser, ownership } = proxyFixture();
  filter.fromClient({ id: 1, method: 'Target.createTarget', params: { url: 'about:blank' } });
  assert.equal(toBrowser[0].params.newWindow, true, 'each run gets its own window');
  const attach = filter.fromBrowser({ method: 'Target.attachedToTarget',
    params: { sessionId: 'S1', targetInfo: page('MINE'), waitingForDebugger: true } });
  const reply = { id: 1, result: { targetId: 'MINE' } };
  filter.observe(reply); // the socket handler observes replies on receipt
  await attach;
  await filter.fromBrowser(reply);
  assert.ok(ownership.has('MINE'));
  assert.deepEqual(toClient.map(m => m.method ?? m.id), ['Target.attachedToTarget', 1]);
  // Commands on the owned session pass; foreign sessions are refused.
  filter.fromClient({ id: 2, method: 'Page.navigate', sessionId: 'S1', params: { url: 'https://example.com' } });
  filter.fromClient({ id: 3, method: 'Page.navigate', sessionId: 'S-other', params: {} });
  assert.equal(toBrowser.at(-1).id, 2);
  assert.match(toClient.at(-1).error.message, /not owned/);
});

test('popups of owned pages are claimed; other pages stay hidden', () => {
  const ownership = createOwnership();
  ownership.add('MINE');
  assert.equal(claimTarget(ownership, page('POP', { openerId: 'MINE' })), true);
  assert.ok(ownership.has('POP'));
  assert.equal(claimTarget(ownership, page('OTHER', { openerId: 'SOMEONE' })), false);
  assert.equal(claimTarget(ownership, { targetId: 'SW', type: 'service_worker', openerId: 'MINE' }), false);
});

test('browser-level commands are allowlisted and target commands checked', () => {
  const { filter, toClient, toBrowser, ownership } = proxyFixture();
  ownership.add('MINE');
  const refused = [
    ['Browser.close', {}], ['Storage.clearCookies', {}], ['Network.clearBrowserCookies', {}],
    ['Target.closeTarget', { targetId: 'USER' }], ['Target.activateTarget', { targetId: 'USER' }],
    ['Target.attachToTarget', { targetId: 'USER', flatten: true }],
    ['Target.disposeBrowserContext', { browserContextId: 'NOT-OURS' }],
  ];
  refused.forEach(([method, params], i) => filter.fromClient({ id: 100 + i, method, params }));
  assert.equal(toBrowser.length, 0);
  assert.equal(toClient.length, refused.length);
  assert.ok(toClient.every(m => m.error));
  filter.fromClient({ id: 200, method: 'Target.closeTarget', params: { targetId: 'MINE' } });
  filter.fromClient({ id: 201, method: 'Target.setAutoAttach', params: { autoAttach: true, flatten: true } });
  assert.deepEqual(toBrowser.map(m => m.id), [200, 201]);
});

test('getTargets and target events show only owned targets', async () => {
  const { filter, toClient, ownership } = proxyFixture();
  ownership.add('MINE');
  filter.fromClient({ id: 5, method: 'Target.getTargets', params: {} });
  await filter.fromBrowser({ id: 5, result: { targetInfos: [page('MINE'), page('USER'), page('POP', { openerId: 'MINE' })] } });
  assert.deepEqual(toClient[0].result.targetInfos.map(t => t.targetId), ['MINE', 'POP']);
  await filter.fromBrowser({ method: 'Target.targetCreated', params: { targetInfo: page('USER2') } });
  await filter.fromBrowser({ method: 'Target.targetDestroyed', params: { targetId: 'USER' } });
  await filter.fromBrowser({ method: 'Target.targetDestroyed', params: { targetId: 'MINE' } });
  assert.deepEqual(toClient.slice(1).map(m => m.params.targetId), ['MINE']);
});

test('ownership is reported for the runner cleanup', () => {
  const seen = [];
  const ownership = createOwnership({ onOwned: (_, all) => seen.push(all) });
  ownership.add('A'); ownership.add('A'); ownership.add('B');
  assert.deepEqual(seen, [['A'], ['A', 'B']]);
});

// --- MCP relay ---

function relayFixture(mode, signIn = {}) {
  const out = [], child = [];
  const redactor = createRedactor();
  const relay = createRelay({ mode, redactor, signIn, write: (m, raw) => out.push(raw ? JSON.parse(m) : m), toChild: m => child.push(m) });
  return { relay, redactor, out, child };
}
const call = (id, name, args = {}) => ({ jsonrpc: '2.0', id, method: 'tools/call', params: { name, arguments: args } });
const childTools = [...READ_TOOLS, ...INTERACTIVE_TOOLS, 'browser_evaluate', 'browser_run_code_unsafe',
  'browser_file_upload', 'browser_network_request', 'browser_close'].map(name => ({ name }));

test('tool lists are filtered per mode and sign-in tools appear only in interactive mode', async () => {
  for (const mode of ['read', 'interactive']) {
    const { relay, out } = relayFixture(mode);
    await relay.fromClient({ jsonrpc: '2.0', id: 1, method: 'tools/list' });
    relay.fromChild(JSON.stringify({ jsonrpc: '2.0', id: 1, result: { tools: childTools } }));
    const names = out[0].result.tools.map(t => t.name);
    const expected = [...allowedTools(mode), ...(mode === 'interactive' ? SIGN_IN_TOOLS.map(t => t.name) : [])];
    assert.deepEqual(new Set(names), new Set(expected), mode);
    assert.ok(!names.includes('browser_evaluate'));
  }
});

test('denied tools and filename arguments never reach Playwright', async () => {
  const { relay, out, child } = relayFixture('read');
  await relay.fromClient(call(1, 'browser_evaluate', { function: '() => document.cookie' }));
  await relay.fromClient(call(2, 'browser_click', { target: 'e1' }));
  await relay.fromClient(call(3, 'browser_snapshot', { filename: 'page.md' }));
  await relay.fromClient(call(4, 'vault_sign_in', {}));
  await relay.fromClient(call(5, 'browser_snapshot', {}));
  assert.deepEqual(child.map(m => m.id), [5]);
  assert.ok(out.every(m => m.result.isError));
});

test('secrets filled by sign-in tools are redacted from later Playwright output', async () => {
  const password = 'Pa"ss\\w0rd:secret';
  let filled;
  const signIn = { vaultSignIn: async () => { filled = password; return { info: { title: 'Site', username: 'me@example.com' } }; } };
  const { relay, redactor, out, child } = relayFixture('interactive', {
    vaultSignIn: async args => { redactor.add(password); return signIn.vaultSignIn(args); },
  });
  await relay.fromClient(call(1, 'vault_sign_in', { password_field: { name: 'Password' } }));
  assert.equal(filled, password);
  assert.ok(!JSON.stringify(out[0]).includes('secret'));
  // Playwright's YAML snapshot escapes quotes and backslashes; JSON escapes again.
  const yaml = password.replaceAll('\\', '\\\\').replaceAll('"', '\\"');
  const snapshot = `- textbox "Password": "${yaml}"\n- text: raw ${password}`;
  relay.fromChild(JSON.stringify({ jsonrpc: '2.0', id: 2, result: { content: [{ type: 'text', text: snapshot }] } }));
  const text = out[1].result.content[0].text;
  assert.ok(!text.includes('secret'), text);
  assert.match(text, /- textbox "Password": \[hidden\]/);
  assert.match(text, /raw \[redacted\]/);
  assert.equal(redactor.hits, 1);
  // Screenshots could show what redaction cannot reach.
  await relay.fromClient(call(3, 'browser_take_screenshot', {}));
  assert.ok(out[2].result.isError);
  assert.equal(child.length, 0);
});

test('refs are resolved by Playwright itself and its replies never reach the client', async () => {
  const { relay, out, child } = relayFixture('interactive');
  const key = '__agentChromeField_0123456789abcdef';
  const resolved = relay.resolveRef('f1e3', key);
  const [sent] = child;
  assert.equal(sent.params.name, 'browser_evaluate');
  assert.equal(sent.params.arguments.target, 'f1e3');
  assert.match(sent.params.arguments.function, new RegExp(key));
  relay.fromChild(JSON.stringify({ jsonrpc: '2.0', id: sent.id, result: { content: [{ type: 'text', text: 'true' }] } }));
  await resolved;
  const failed = relay.resolveRef('e9', key);
  relay.fromChild(JSON.stringify({ jsonrpc: '2.0', id: child[1].id, result: { content: [{ type: 'text', text: 'Ref e9 not found' }], isError: true } }));
  await assert.rejects(failed);
  assert.deepEqual(out, [], 'nothing internal is written to the client');
  await assert.rejects(relay.resolveRef('button', key));
  await assert.rejects(relay.resolveRef('e3', 'x"); alert(1); ("'));
  await assert.rejects(relayFixture('read').relay.resolveRef('e3', key));
  await assert.rejects(relay.resolveRef('e3', key, 20), /timeout/);
  assert.equal(child.length, 3, 'refused refs never reach Playwright');
});

// --- uploads: only the files the orchestrator passed with --upload-file ---

function uploadFixture() {
  const dir = realpathSync(mkdtempSync(`${tmpdir()}/agent-chrome-upload-`));
  mkdirSync(`${dir}/uploads`, { mode: 0o700 });
  const allowed = [`${dir}/uploads/caf-1.xml`, `${dir}/uploads/caf-2.xml`];
  for (const file of allowed) writeFileSync(file, '<caf/>');
  writeFileSync(`${dir}/other.xml`, '<secret/>');
  return { dir, allowed, cleanup: () => rmSync(dir, { recursive: true, force: true }) };
}
function uploadRelay(mode, uploads) {
  const out = [], child = [];
  const relay = createRelay({ mode, redactor: createRedactor(), signIn: {}, uploads,
    write: m => out.push(m), toChild: m => child.push(m) });
  return { relay, out, child };
}

test('browser_file_upload is listed only in interactive mode with --upload-file', async t => {
  const { allowed, cleanup } = uploadFixture();
  t.after(cleanup);
  for (const [mode, uploads, listed] of [['interactive', [], false], ['read', allowed, false], ['interactive', allowed, true]]) {
    const { relay, out, child } = uploadRelay(mode, uploads);
    await relay.fromClient({ jsonrpc: '2.0', id: 1, method: 'tools/list' });
    relay.fromChild(JSON.stringify({ jsonrpc: '2.0', id: 1, result: { tools: childTools } }));
    assert.equal(out[0].result.tools.some(tool => tool.name === UPLOAD_TOOL), listed, `${mode} ${uploads.length}`);
    await relay.fromClient(call(2, UPLOAD_TOOL, { paths: [allowed[0]] }));
    assert.equal(child.some(m => m.id === 2), listed);
  }
});

test('an upload passes through only with the allowed copies, by real path', async t => {
  const { dir, allowed, cleanup } = uploadFixture();
  t.after(cleanup);
  symlinkSync(allowed[1], `${dir}/link.xml`);
  const { relay, out, child } = uploadRelay('interactive', allowed);
  await relay.fromClient(call(1, UPLOAD_TOOL, { paths: [allowed[0]] }));
  await relay.fromClient(call(2, UPLOAD_TOOL, { paths: [`${dir}/uploads/../uploads/caf-1.xml`, `${dir}/link.xml`] }));
  await relay.fromClient(call(3, UPLOAD_TOOL, { paths: [] }));
  await relay.fromClient(call(4, UPLOAD_TOOL, {}));
  assert.deepEqual(child.map(m => m.id), [1, 2, 3, 4]);
  assert.deepEqual(child[0].params.arguments.paths, [allowed[0]]);
  assert.deepEqual(child[1].params.arguments.paths, allowed, 'paths are passed on as the allowed real paths');
  assert.equal(child[3].params.arguments.paths, undefined, 'no paths cancels the chooser');
  assert.equal(out.length, 0);
});

test('an upload with any other path is refused and names the allowed files', async t => {
  const { dir, allowed, cleanup } = uploadFixture();
  t.after(cleanup);
  symlinkSync(`${dir}/other.xml`, `${dir}/uploads/sneaky.xml`);
  const { relay, out, child } = uploadRelay('interactive', allowed);
  const bad = [[`${dir}/other.xml`], [allowed[0], `${dir}/other.xml`], [`${dir}/uploads/sneaky.xml`], ['caf-1.xml'],
    [`${dir}/uploads/missing.xml`], ['/etc/passwd'], [`${dir}/uploads`], [''], [7], 'caf-1.xml'];
  for (const [i, paths] of bad.entries()) await relay.fromClient(call(i + 1, UPLOAD_TOOL, { paths }));
  assert.equal(child.length, 0);
  assert.equal(out.length, bad.length);
  for (const message of out) {
    assert.ok(message.result.isError);
    assert.match(message.result.content[0].text, /Only these files can be uploaded: caf-1\.xml, caf-2\.xml\./);
  }
});

// --- screenshots after a fill: allowed again once the tab loads a new document ---

async function documentFixture() {
  const documents = createDocuments();
  const ownership = createOwnership();
  ownership.add('T1');
  const filter = createFilter({ ownership, documents, toClient: () => {}, toBrowser: () => {} });
  await filter.fromBrowser({ method: 'Target.attachedToTarget', params: { sessionId: 'S1', targetInfo: page('T1') } });
  const redactor = createRedactor();
  const out = [], child = [];
  const relay = createRelay({ mode: 'interactive', redactor, signIn: {}, screenshotsSafe: () => documents.clean(),
    write: m => out.push(m), toChild: m => child.push(m) });
  let id = 0;
  const shot = async () => {
    const before = child.length;
    await relay.fromClient(call(++id, 'browser_take_screenshot', {}));
    if (child.length > before) relay.fromChild(JSON.stringify({ jsonrpc: '2.0', id, result: { content: [] } }));
    return child.length > before;
  };
  const navigated = (loaderId, extra = {}) => filter.fromBrowser({ method: 'Page.frameNavigated', sessionId: 'S1',
    params: { frame: { id: 'F1', loaderId, url: 'https://bank.example/', ...extra }, type: 'Navigation' } });
  const fill = () => { redactor.add('hunter2-secret'); documents.taint(); };
  return { documents, filter, ownership, relay, shot, navigated, fill, out };
}

test('screenshots are refused right after a fill and allowed after a new-document navigation', async () => {
  const fx = await documentFixture();
  await fx.navigated('L1');
  assert.ok(await fx.shot(), 'before any fill');
  fx.fill();
  assert.ok(!(await fx.shot()), 'right after the fill');
  assert.match(fx.out.at(-1).result.content[0].text, /new page after the sign-in fill/);
  // An iframe navigating is not the tab leaving the filled document.
  await fx.navigated('L-frame', { id: 'F2', parentId: 'F1' });
  assert.ok(!(await fx.shot()), 'after an iframe navigation');
  await fx.navigated('L2'); // the sign-in submit loads the next page
  assert.ok(await fx.shot(), 'after the submit loaded a new document');
  fx.fill();
  assert.ok(!(await fx.shot()), 'refused again after the next fill');
  await fx.navigated('L3');
  assert.ok(await fx.shot());
});

test('screenshots stay refused after same-document changes and history navigations', async () => {
  const fx = await documentFixture();
  await fx.navigated('L1');
  fx.fill();
  // pushState and hash changes keep the document (and its filled fields).
  await fx.filter.fromBrowser({ method: 'Page.navigatedWithinDocument', sessionId: 'S1',
    params: { frameId: 'F1', url: 'https://bank.example/#/step2' } });
  await fx.navigated('L1', { url: 'https://bank.example/#/step3' });
  assert.ok(!(await fx.shot()), 'same document');
  await fx.navigated('L2');
  assert.ok(await fx.shot());
  // Going back can restore filled values, from the back/forward cache or by form restoration.
  fx.filter.fromClient({ id: 50, method: 'Page.navigateToHistoryEntry', params: { entryId: 1 }, sessionId: 'S1' });
  await fx.navigated('L4');
  assert.ok(!(await fx.shot()), 'a document loaded from history');
  await fx.navigated('L5');
  assert.ok(await fx.shot());
  await fx.filter.fromBrowser({ method: 'Page.frameNavigated', sessionId: 'S1',
    params: { frame: { id: 'F1', loaderId: 'L6', url: 'https://bank.example/' }, type: 'BackForwardCacheRestore' } });
  assert.ok(!(await fx.shot()), 'a back/forward cache restore');
});

test('a history navigation the page starts itself counts as filled', async () => {
  const fx = await documentFixture();
  await fx.navigated('L1');
  fx.fill();
  await fx.navigated('L2');
  assert.ok(await fx.shot());
  // The site's own "Back" link: no navigateToHistoryEntry from the client.
  await fx.filter.fromBrowser({ method: 'Page.frameStartedNavigating', sessionId: 'S1',
    params: { frameId: 'T1', url: 'https://bank.example/', loaderId: 'L3', navigationType: 'historyDifferentDocument' } });
  await fx.navigated('L3');
  assert.ok(!(await fx.shot()), 'form state can come back');
});

test('a tab that closes itself stops blocking screenshots; a detach the client asked for does not', async () => {
  const fx = await documentFixture();
  await fx.navigated('L1');
  const open = async (target, session) => {
    fx.ownership.add(target);
    await fx.filter.fromBrowser({ method: 'Target.attachedToTarget', params: { sessionId: session, targetInfo: page(target) } });
    await fx.filter.fromBrowser({ method: 'Page.frameNavigated', sessionId: session,
      params: { frame: { id: target, loaderId: `L-${target}`, url: 'https://accounts.example/' }, type: 'Navigation' } });
  };
  await open('T2', 'S2');
  fx.fill();
  await fx.navigated('L4');
  assert.ok(!(await fx.shot()), 'the popup still shows its filled document');
  // The sign-in popup closes itself (window.close()).
  await fx.filter.fromBrowser({ method: 'Target.detachedFromTarget', params: { sessionId: 'S2', targetId: 'T2' } });
  assert.ok(await fx.shot(), 'after the popup closed');
  // The client detaching from a page that stays open keeps it tracked.
  await open('T3', 'S3');
  fx.fill();
  await fx.navigated('L5');
  fx.filter.fromClient({ id: 60, method: 'Target.detachFromTarget', params: { sessionId: 'S3' } });
  await fx.filter.fromBrowser({ method: 'Target.detachedFromTarget', params: { sessionId: 'S3', targetId: 'T3' } });
  assert.ok(!(await fx.shot()), 'T3 is still open with its filled document');
});

test('after a fill, only tabs whose document was unknown are marked again', () => {
  const documents = createDocuments();
  documents.navigated('T1', 'L1');
  documents.opened('T2');
  const unknown = documents.taint();
  assert.deepEqual(unknown, ['T2']);
  documents.navigated('T1', 'L1-next'); // the site moved on after the code fill
  documents.navigated('T2', 'L2');      // T2 reports the document that was filled
  documents.taint(unknown);
  assert.ok(!documents.clean(), 'T2 is marked');
  documents.navigated('T2', 'L2-next');
  assert.ok(documents.clean(), 'T1\'s next page was not marked');
});

test('a fill before the tab reported its document still blocks screenshots until it loads one', async () => {
  const fx = await documentFixture();
  fx.fill();
  assert.ok(!(await fx.shot()));
  await fx.navigated('L1');
  assert.ok(await fx.shot());
});

test('a throwing sign-in tool returns a generic error', async () => {
  const { relay, out } = relayFixture('interactive', { emailCodeMark: async () => { throw new Error('token=abc123 leaked'); } });
  await relay.fromClient(call(1, 'email_code_mark', {}));
  assert.ok(out[0].result.isError);
  assert.ok(!JSON.stringify(out[0]).includes('abc123'));
});

test('short values are not redacted', () => {
  const redactor = createRedactor();
  redactor.add('abc');
  assert.equal(redactor.apply('abc'), 'abc');
  assert.equal(redactor.active, false);
});

// --- sign-in tools with a fake browser and fake vault/email modules ---

// A fake page that is also its own main frame. `fields` limits which field
// names exist in it (default: any name exists once); `childFrames` adds iframes.
// In `fields`, '' stands for a visible password input with no accessible name.
function fakePage(url, { element = {}, onFill, onType, fields, childFrames = [] } = {}) {
  const fills = [];
  const page = {
    fills,
    keys: [],
    url: () => url,
    goto: async next => { url = next; },
    locator: selector => page.getByRole('password-input', { name: '', selector }),
    getByPlaceholder: () => ({}),
    getByRole: (role, options) => ({
      // The placeholder fallback is checked in real Chrome below.
      or() { return this; },
      and() { return this; },
      count: async () => (fields ? fields.filter(name => name === options.name).length : 1),
      elementHandle: async () => ({
        evaluate: async fn => fn.toString().includes('ownerDocument')
          ? { origin: element.origin ?? new URL(url).origin, tag: element.tag ?? 'INPUT', type: element.type ?? (/pass|clave/i.test(options.name) || options.selector ? 'password' : 'text'), autocomplete: element.autocomplete ?? '' }
          : [fills.at(-1)?.[3].length ?? 0, false],
        // The sign-in clears with fill('') and then types key by key.
        fill: async value => { fills.push([role, options.name, options.exact, value]); onFill?.(page); },
        type: async (key, typeOptions) => {
          assert.equal(Array.from(key).length, 1, 'one key per type() call');
          assert.ok(typeOptions.delay >= 30 && typeOptions.delay <= 80, 'a human-like per-key delay');
          fills.at(-1)[3] += key; page.keys.push(key); onType?.(page);
        },
        inputValue: async () => element.readBack ?? fills.at(-1)?.[3] ?? '',
      }),
    }),
    navigate(next) { url = next; },
    frames: () => [page, ...childFrames],
    frameElement: async () => { throw new Error('main frame'); },
    waitForTimeout: async () => {},
    evaluate: async () => false,
  };
  return page;
}

function signInFixture(pages, vaultImpl, emailImpl = {}, smsImpl = {}) {
  const registered = [];
  const browser = { isConnected: () => true, contexts: () => [{ pages: () => pages }], close: async () => {} };
  const signIn = createSignIn({ endpoint: 'http://127.0.0.1:1', deps: '/nonexistent', register: v => registered.push(v),
    connectBrowser: async () => browser, loadModules: () => ({ vault: vaultImpl, email: emailImpl, sms: smsImpl }) });
  return { signIn, registered };
}

class VaultLoginError extends Error {
  constructor(code, extra = {}) { super(`vault ${code}`); this.name = 'VaultLoginError'; this.code = code; Object.assign(this, extra); }
}

test('vault_sign_in fills through the vault handle and returns only non-secret info', async () => {
  const page = fakePage('https://example.com/login');
  const secret = 'hunter2-very-secret';
  const vault = {
    openVaultLogin: async (tab, options) => {
      assert.equal(await tab.url(), 'https://example.com/login');
      assert.equal(tab.playwright, page);
      assert.deepEqual(options, {});
      return {
        info: { title: 'Example', username: 'me@example.com', host: 'example.com', hasOneTimeCode: false },
        fillUsername: async target => { await target.fill('me@example.com'); return { filled: true, verified: true }; },
        fillPassword: async target => { await target.fill(secret); return { filled: true, verified: false }; },
      };
    },
  };
  const { signIn, registered } = signInFixture([fakePage('about:blank'), page], vault);
  const result = await signIn.vaultSignIn({ username_field: { name: 'Email' }, password_field: 'textbox:Password' });
  assert.deepEqual(result.info.title, 'Example');
  assert.ok(!JSON.stringify(result).includes(secret));
  assert.deepEqual(page.fills.map(f => f.slice(0, 3)), [['textbox', 'Email', true], ['textbox', 'Password', true]]);
  assert.deepEqual([...new Set(registered)], [secret], 'only the password (and its read-back) is registered');
});

test('vault errors pass through only their non-secret fields', async () => {
  const vault = { openVaultLogin: async () => { throw new VaultLoginError('sign_in_with', { provider: 'google', account: 'test@example.org', stack: 'secret stack' }); } };
  const { signIn } = signInFixture([fakePage('https://example.com/login')], vault);
  const result = await signIn.vaultSignIn({});
  assert.deepEqual(result, { error: 'sign_in_with', message: 'vault sign_in_with', provider: 'google', account: 'test@example.org' });
  const generic = signInFixture([fakePage('https://example.com/login')], { openVaultLogin: async () => { throw new Error('pw=hunter2'); } });
  assert.equal((await generic.signIn.vaultSignIn({})).error, 'upstream_error');
  assert.ok(!JSON.stringify(await generic.signIn.vaultSignIn({})).includes('hunter2'));
});

test('tab selection needs exactly one matching tab of this run', async () => {
  const vault = { openVaultLogin: async () => ({ info: {} }) };
  const two = signInFixture([fakePage('https://a.example/login'), fakePage('https://b.example/login')], vault);
  assert.equal((await two.signIn.vaultSignIn({})).error, 'no_tab');
  assert.deepEqual((await two.signIn.vaultSignIn({ tab_url: 'https://b.example/login' })).info, {});
  assert.deepEqual((await two.signIn.vaultSignIn({ tab_url: 'https://b.example/login?next=1' })).info, {});
  assert.equal((await two.signIn.vaultSignIn({ tab_url: 'https://c.example/' })).error, 'no_tab');
  assert.equal((await two.signIn.vaultSignIn({ tab_url: 'https://a.example/login', username_field: { name: '' } })).error, 'bad_target');
});

test('email codes need a mark or an explicit send time and are registered before filling', async () => {
  const page = fakePage('https://example.com/verify');
  const code = '493817';
  let seenSince;
  const email = { waitForEmailCode: async options => {
    seenSince = options.since;
    return { info: { kind: 'code', senderDomain: 'example.com' },
      fill: async target => { await target.fill(code); return { filled: true, verified: false }; } };
  } };
  const { signIn, registered } = signInFixture([page], {}, email);
  assert.equal((await signIn.emailCode({ code_field: { name: 'Code' } })).error, 'bad_options');
  assert.equal((await signIn.emailCode({ code_field: { name: 'Code' }, sent_seconds_ago: 121 })).error, 'bad_options');
  const before = Date.now();
  assert.deepEqual(await signIn.emailCodeMark({}), { marked: true });
  const result = await signIn.emailCode({ code_field: { name: 'Code' } });
  assert.ok(seenSince.getTime() >= before);
  assert.deepEqual(result.code, { filled: true, verified: false });
  assert.ok(!JSON.stringify(result).includes(code));
  assert.deepEqual([...new Set(registered)], [code]);
});

test('email links open in the tab and the link is registered first', async () => {
  const page = fakePage('https://example.com/verify');
  const link = 'https://example.com/confirm?token=abcdefghijkl';
  const email = { waitForEmailCode: async () => ({ info: { kind: 'link' },
    openLink: async tab => { await tab.goto(link); return { opened: true }; } }) };
  const { signIn, registered } = signInFixture([page], {}, email);
  const result = await signIn.emailCode({ sent_seconds_ago: 5 });
  assert.deepEqual(result.link, { opened: true });
  assert.deepEqual(registered, [link]);
  assert.equal(page.url(), link);
});

test('SMS codes need a mark or an explicit send time and a code field, and are registered before filling', async () => {
  const page = fakePage('https://example.com/verify');
  const code = '582047';
  let seen;
  const sms = { waitForSmsCode: async options => {
    seen = options;
    assert.equal(await options.site.url(), 'https://example.com/verify');
    return { info: { receivedAt: '2026-12-02T12:00:00.000Z' },
      fill: async target => { await target.fill(code); return { filled: true, verified: false, receivedAt: '2026-12-02T12:00:00.000Z' }; } };
  } };
  const { signIn, registered } = signInFixture([page], {}, {}, sms);
  assert.equal((await signIn.smsCode({ code_field: { name: 'Code' } })).error, 'bad_options');
  assert.equal((await signIn.emailCodeMark({})).marked, true);
  assert.equal((await signIn.smsCode({ code_field: { name: 'Code' } })).error, 'bad_options', 'an email mark is not an SMS mark');
  assert.equal((await signIn.smsCode({ code_field: { name: 'Code' }, sent_seconds_ago: 121 })).error, 'bad_options');
  assert.equal((await signIn.smsCode({ sent_seconds_ago: 5 })).error, 'bad_target');
  const before = Date.now();
  assert.deepEqual(await signIn.smsCodeMark({}), { marked: true });
  const result = await signIn.smsCode({ code_field: { name: 'Code' }, sender: 'Example', timeout_seconds: 30 });
  assert.ok(seen.since.getTime() >= before);
  assert.equal(seen.sender, 'Example');
  assert.equal(seen.timeoutMs, 30000);
  assert.deepEqual(result, { info: { receivedAt: '2026-12-02T12:00:00.000Z' },
    code: { filled: true, verified: false, receivedAt: '2026-12-02T12:00:00.000Z' } });
  assert.deepEqual([...new Set(registered)], [code]);
  assert.deepEqual(page.fills.map(f => f.slice(0, 2)), [['textbox', 'Code']]);
});

test('SMS helper errors pass through only their code and message', async () => {
  class SmsCodeError extends Error {
    constructor(code) { super(`sms ${code}`); this.name = 'SmsCodeError'; this.code = code; this.stack = 'code 582047'; }
  }
  const sms = { waitForSmsCode: async () => { throw new SmsCodeError('pneu_missing'); } };
  const { signIn } = signInFixture([fakePage('https://example.com/verify')], {}, {}, sms);
  assert.deepEqual(await signIn.smsCode({ code_field: { name: 'Code' }, sent_seconds_ago: 5 }),
    { error: 'pneu_missing', message: 'sms pneu_missing' });
});

test('sms_code calls reach the sign-in tools only in interactive mode', async () => {
  const seen = [];
  const handlers = { smsCodeMark: async args => { seen.push(['mark', args]); return { marked: true }; },
    smsCode: async args => { seen.push(['code', args]); return { error: 'no_sms', message: 'No fresh SMS code arrived.' }; } };
  const { relay, out, child } = relayFixture('interactive', handlers);
  await relay.fromClient(call(1, 'sms_code_mark', {}));
  await relay.fromClient(call(2, 'sms_code', { code_field: { name: 'Code' } }));
  assert.deepEqual(seen, [['mark', {}], ['code', { code_field: { name: 'Code' } }]]);
  assert.ok(!out[0].result.isError);
  assert.ok(out[1].result.isError);
  assert.equal(child.length, 0);
  const read = relayFixture('read', handlers);
  await read.relay.fromClient(call(3, 'sms_code', {}));
  assert.ok(read.out[0].result.isError);
  assert.equal(seen.length, 2);
  assert.deepEqual(SIGN_IN_TOOLS.find(t => t.name === 'sms_code').inputSchema.required, ['code_field']);
});

// --- broker ---

test('framing splits NUL-terminated messages across chunks, including large ones', () => {
  const seen = [];
  const feed = createFramer(text => seen.push(JSON.parse(text)));
  const big = 'x'.repeat(3 * 1024 * 1024);
  const bytes = Buffer.from(frame({ id: 1, result: { data: big } }) + frame({ id: 2 }) + '{"id":3');
  for (let i = 0; i < bytes.length; i += 65536) feed(bytes.subarray(i, i + 65536));
  feed(Buffer.from('}\0'));
  assert.deepEqual(seen.map(m => m.id), [1, 2, 3]);
  assert.equal(seen[0].result.data.length, big.length);
  assert.equal(Buffer.from(frame({ a: 'é' })).at(-1), 0);
});

function brokerFixture() {
  const chrome = [];
  const router = createRouter({ sendChrome: m => chrome.push(m) });
  const client = () => { const got = []; return { got, send: m => got.push(m), close: () => { got.closed = true; } }; };
  const attach = (state, session) => {
    const request = chrome.findLast(m => m.method === 'Target.attachToBrowserTarget');
    router.fromChrome({ id: request.id, result: { sessionId: session } });
    return state;
  };
  return { chrome, router, client, attach };
}

test('each broker client gets its own browser session and sees plain replies', async () => {
  const { chrome, router, client, attach } = brokerFixture();
  const a = client(), b = client();
  const sa = router.connect(a);
  router.fromClient(sa, { id: 1, method: 'Browser.getVersion' }); // queued until attached
  assert.equal(chrome.at(-1).method, 'Target.attachToBrowserTarget');
  attach(sa, 'SA'); await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(chrome.at(-1), { id: 1, method: 'Browser.getVersion', sessionId: 'SA' });
  const sb = router.connect(b);
  attach(sb, 'SB'); await Promise.resolve(); await Promise.resolve();
  router.fromClient(sb, { id: 1, method: 'Target.getTargets' });
  assert.equal(chrome.at(-1).sessionId, 'SB');
  router.fromChrome({ id: 1, result: { product: 'Chrome' }, sessionId: 'SA' });
  router.fromChrome({ id: 1, result: { targetInfos: [] }, sessionId: 'SB' });
  assert.deepEqual(a.got, [{ id: 1, result: { product: 'Chrome' } }]);
  assert.deepEqual(b.got, [{ id: 1, result: { targetInfos: [] } }]);
  // Child sessions are learned from attach events and routed with their id.
  router.fromChrome({ method: 'Target.attachedToTarget', sessionId: 'SA', params: { sessionId: 'PAGE1', targetInfo: {} } });
  router.fromClient(sa, { id: 2, method: 'Page.navigate', sessionId: 'PAGE1', params: {} });
  assert.equal(chrome.at(-1).sessionId, 'PAGE1');
  router.fromChrome({ method: 'Page.loadEventFired', sessionId: 'PAGE1', params: {} });
  assert.equal(a.got.at(-1).sessionId, 'PAGE1');
  assert.equal(b.got.length, 1);
  // B cannot use A's sessions; root events go nowhere.
  router.fromClient(sb, { id: 3, method: 'Runtime.evaluate', sessionId: 'PAGE1', params: {} });
  assert.match(b.got.at(-1).error.message, /not owned/);
  router.fromChrome({ method: 'Target.targetCreated', params: {} });
  assert.equal(a.got.length, 3);
  // Disconnect detaches the client's browser session.
  router.disconnect(sa);
  assert.deepEqual(chrome.at(-1).params, { sessionId: 'SA' });
  assert.equal(chrome.at(-1).method, 'Target.detachFromTarget');
  router.fromChrome({ method: 'Page.loadEventFired', sessionId: 'PAGE1', params: {} });
  assert.equal(a.got.length, 3);
});

test('the broker refuses browser shutdown, nested browser sessions and unflattened attach', async () => {
  const { chrome, router, client, attach } = brokerFixture();
  const a = client();
  const state = router.connect(a);
  attach(state, 'SA'); await Promise.resolve(); await Promise.resolve();
  const before = chrome.length;
  let id = 10;
  for (const method of REFUSED) router.fromClient(state, { id: id++, method, params: {} });
  router.fromClient(state, { id: id++, method: 'Target.setAutoAttach', params: { autoAttach: true } });
  router.fromClient(state, { id: id++, method: 'Target.attachToTarget', params: { targetId: 'T', flatten: false } });
  assert.equal(chrome.length, before);
  assert.equal(a.got.length, REFUSED.size + 2);
  assert.ok(a.got.every(m => m.error));
  assert.ok(['Browser.close', 'Browser.crash', 'Target.attachToBrowserTarget', 'Target.exposeDevToolsProtocol'].every(m => REFUSED.has(m)));
});

// --- proxy additions ---

test('only http(s) and about:blank URLs are allowed', () => {
  for (const url of ['https://example.com', 'http://example.com/x', 'about:blank', '', undefined]) assert.ok(allowedUrl(url), url);
  for (const url of ['javascript:alert(1)', 'chrome://inspect', 'devtools://devtools/x', 'file:///etc/passwd',
    'data:text/html,x', 'chrome-extension://abc/x', 'view-source:https://a.b', 'about:settings', 'not a url'])
    assert.ok(!allowedUrl(url), url);
});

function ownedSession() {
  const fx = proxyFixture();
  fx.ownership.add('MINE');
  return fx;
}

test('session commands that reach beyond the page are refused', async () => {
  const { filter, toClient, toBrowser } = ownedSession();
  await filter.fromBrowser({ method: 'Target.attachedToTarget', params: { sessionId: 'S1', targetInfo: page('MINE') } });
  const sent = toBrowser.length;
  const refused = [
    ['Browser.close', {}], ['Browser.setDownloadBehavior', { behavior: 'allow' }],
    ['Target.attachToTarget', { targetId: 'USER', flatten: true }], ['Target.closeTarget', { targetId: 'USER' }],
    ['Target.createTarget', { url: 'about:blank' }], ['Target.getTargetInfo', { targetId: 'USER' }],
    ['Target.detachFromTarget', { sessionId: 'S-OTHER' }],
    ['Network.clearBrowserCookies', {}], ['Network.clearBrowserCache', {}], ['Network.getAllCookies', {}],
    ['Network.getCookies', {}], ['Network.setCookie', { name: 'a', value: 'b' }], ['Network.setCookies', { cookies: [] }],
    ['Network.deleteCookies', { name: 'a' }], ['Storage.getCookies', {}], ['Storage.setCookies', { cookies: [] }], ['Storage.clearCookies', {}],
    ['Storage.clearDataForOrigin', { origin: 'https://a.b' }], ['Page.setDownloadBehavior', { behavior: 'allow' }],
    ['Page.navigate', { url: 'chrome://inspect' }], ['Page.navigate', { url: 'javascript:1' }],
  ];
  refused.forEach(([method, params], i) => filter.fromClient({ id: 300 + i, method, params, sessionId: 'S1' }));
  assert.equal(toBrowser.length, sent);
  assert.equal(toClient.filter(m => m.error).length, refused.length);
  const allowed = [['Target.setAutoAttach', { autoAttach: true, flatten: true }], ['Target.getTargetInfo', {}],
    ['Page.navigate', { url: 'https://example.com' }], ['Runtime.evaluate', { expression: '1' }], ['Network.enable', {}]];
  allowed.forEach(([method, params], i) => filter.fromClient({ id: 400 + i, method, params, sessionId: 'S1' }));
  assert.deepEqual(toBrowser.slice(sent).map(m => m.id), [400, 401, 402, 403, 404]);
});

test('session-scoped target events about foreign targets are dropped', async () => {
  const { filter, toClient } = ownedSession();
  await filter.fromBrowser({ method: 'Target.attachedToTarget', params: { sessionId: 'S1', targetInfo: page('MINE') } });
  const seen = toClient.length;
  await filter.fromBrowser({ method: 'Target.targetCreated', sessionId: 'S1', params: { targetInfo: page('USER') } });
  await filter.fromBrowser({ method: 'Target.targetInfoChanged', sessionId: 'S1', params: { targetInfo: page('USER') } });
  await filter.fromBrowser({ method: 'Target.targetDestroyed', sessionId: 'S1', params: { targetId: 'USER' } });
  assert.equal(toClient.length, seen);
  await filter.fromBrowser({ method: 'Target.targetInfoChanged', sessionId: 'S1', params: { targetInfo: page('MINE') } });
  assert.equal(toClient.length, seen + 1);
});

test('runs cannot change the download setting, and pages get no per-tab download behavior', async () => {
  const { filter, toClient, toBrowser, ownership } = proxyFixture();
  ownership.add('MINE');
  filter.fromClient({ id: 1, method: 'Browser.setDownloadBehavior', params: { behavior: 'allowAndName', downloadPath: '/tmp/x' } });
  assert.deepEqual(toClient.at(-1), { id: 1, result: {} });
  await filter.fromBrowser({ method: 'Target.attachedToTarget', params: { sessionId: 'S1', targetInfo: page('MINE') } });
  assert.equal(toBrowser.length, 0, 'nothing sent to Chrome');
});

test('new tabs only in no context or a context this run created', async () => {
  const { filter, toClient, toBrowser, ownership } = proxyFixture();
  filter.fromClient({ id: 1, method: 'Target.createTarget', params: { url: 'about:blank', browserContextId: 'OTHER' } });
  assert.match(toClient.at(-1).error.message, /context/);
  filter.fromClient({ id: 2, method: 'Target.createBrowserContext', params: {} });
  await filter.fromBrowser({ id: 2, result: { browserContextId: 'MINE-CTX' } });
  filter.fromClient({ id: 3, method: 'Target.createTarget', params: { url: 'about:blank', browserContextId: 'MINE-CTX' } });
  filter.fromClient({ id: 4, method: 'Target.createTarget', params: { url: 'about:blank' } });
  assert.deepEqual(toBrowser.map(m => m.id), [2, 3, 4]);
  assert.ok(ownership.contexts.has('MINE-CTX'));
});

test('createTarget with a forbidden URL is refused', () => {
  const { filter, toClient, toBrowser } = proxyFixture();
  filter.fromClient({ id: 1, method: 'Target.createTarget', params: { url: 'chrome://inspect/#pages' } });
  assert.equal(toBrowser.length, 0);
  assert.ok(toClient[0].error);
});

test('the proxy refuses WebSocket upgrades with an Origin header or a wrong path, and serves no HTTP', async () => {
  const deps = process.env.AGENT_CHROME_DEPS ?? (await import('../scripts/vault_signin.mjs')).defaultDeps();
  let ws;
  try { ws = (await import('node:module')).createRequire(`${deps}/package.json`)('ws'); }
  catch { return test.skip?.('pinned packages not installed'); }
  const proxy = await startProxy({ broker: '/nonexistent/broker.sock', deps });
  const open = (url, headers) => new Promise(resolve => {
    const socket = new ws.WebSocket(url, { headers });
    socket.on('open', () => { socket.terminate(); resolve('open'); });
    socket.on('error', () => resolve('refused'));
  });
  try {
    assert.equal(await open(proxy.endpoint, { Origin: 'https://evil.example' }), 'refused');
    assert.equal(await open(proxy.endpoint, { Origin: 'null' }), 'refused');
    assert.equal(await open(proxy.endpoint.replace(/\/[^/]+$/, '/devtools/browser/x')), 'refused');
    assert.equal(await open(proxy.endpoint), 'open');
    const response = await fetch(`http://127.0.0.1:${proxy.port}/json/version`);
    assert.equal(response.status, 404);
  } finally { await proxy.close(); }
});

// --- relay additions ---

test('navigation tools refuse non-web URLs', async () => {
  const { relay, out, child } = relayFixture('read');
  await relay.fromClient(call(1, 'browser_navigate', { url: 'chrome://inspect' }));
  await relay.fromClient(call(2, 'browser_navigate', { url: 'javascript:alert(1)' }));
  await relay.fromClient(call(3, 'browser_tabs', { action: 'new', url: 'devtools://devtools/bundled/inspector.html' }));
  await relay.fromClient(call(4, 'browser_navigate', { url: 'https://example.com' }));
  await relay.fromClient(call(5, 'browser_tabs', { action: 'new' }));
  await relay.fromClient(call(6, 'browser_navigate', { url: 'example.com' }));
  await relay.fromClient(call(7, 'browser_navigate', { url: 'localhost:3000/x' }));
  assert.deepEqual(child.map(m => m.id), [4, 5, 6, 7]);
  assert.equal(out.length, 3);
});

test('addresses without a scheme are completed the way Playwright does', () => {
  assert.equal(normalizeUrl('example.com'), 'https://example.com');
  assert.equal(normalizeUrl('localhost:3000'), 'http://localhost:3000');
  assert.equal(normalizeUrl('127.0.0.1:8080/a'), 'http://127.0.0.1:8080/a');
  assert.equal(normalizeUrl('https://a.b'), 'https://a.b');
  for (const url of ['javascript:alert(1)', 'about:blank', 'chrome://inspect', 'data:text/html,x'])
    assert.equal(normalizeUrl(url), url);
});

test('the proxy endpoint and its token never go in argv', () => {
  const endpoint = 'ws://127.0.0.1:45678/0123456789abcdef0123456789abcdef0123';
  const { args, env } = playwrightCommand({ deps: '/deps', outputDir: '/run/pw', endpoint, env: { HOME: '/h' } });
  assert.ok(args.every(arg => !arg.includes('ws://') && !arg.includes('0123456789abcdef')), args.join(' '));
  assert.ok(!args.includes('--cdp-endpoint'));
  assert.equal(env.PLAYWRIGHT_MCP_CDP_ENDPOINT, endpoint);
  assert.equal(env.HOME, '/h');
});

test('after a secret fill, find, screenshots and selector targets are refused', async () => {
  const { relay, redactor, out, child } = relayFixture('interactive');
  await relay.fromClient(call(1, 'browser_click', { target: 'input[value^="a"]' }));
  await relay.fromClient(call(2, 'browser_find', { text: 'abc' }));
  assert.deepEqual(child.map(m => m.id), [1, 2]);
  redactor.add('hunter2-secret');
  await relay.fromClient(call(3, 'browser_find', { text: 'h' }));
  await relay.fromClient(call(4, 'browser_click', { target: '#password' }));
  await relay.fromClient(call(5, 'browser_fill_form', { fields: [{ target: 'e5', value: 'x' }, { target: 'css=input' , value: 'y' }] }));
  await relay.fromClient(call(6, 'browser_snapshot', { target: 'input' }));
  await relay.fromClient(call(7, 'browser_take_screenshot', {}));
  await relay.fromClient(call(8, 'browser_click', { target: 'e12' }));
  await relay.fromClient(call(9, 'browser_click', { target: 'f2e7' }));
  await relay.fromClient(call(10, 'browser_fill_form', { fields: [{ target: 'e5', value: 'x' }] }));
  assert.deepEqual(child.map(m => m.id), [1, 2, 8, 9, 10]);
  assert.equal(out.filter(m => m.result?.isError).length, 5);
});

test('URL-encoded and form-encoded secrets and email-link parts are redacted', () => {
  const redactor = createRedactor();
  const password = 'p@ss w/rd+&=x';
  redactor.add(password);
  const text = `Page URL: https://a.example/login?user=me&pw=${encodeURIComponent(password)} ` +
    `form ${new URLSearchParams({ pw: password }).toString()}`;
  const output = redactor.apply(JSON.stringify({ text }));
  assert.ok(!output.includes(encodeURIComponent(password)) && !output.includes('w%2Frd'), output);
  const link = 'https://a.example/account/settings/dashboard/verify/AbCdEfGh123456?token=tok_9876543210&next=notifications&lang=en#state=st4t3v4lu3';
  redactor.add(link);
  assert.ok(!redactor.apply(`opened ${link}`).includes('AbCd'), 'the full link is redacted');
  const next = redactor.apply('Now at https://a.example/account/settings/dashboard?ref=AbCdEfGh123456&t=tok_9876543210&s=st4t3v4lu3&lang=en&n=notifications');
  for (const part of ['AbCdEfGh123456', 'tok_9876543210', 'st4t3v4lu3']) assert.ok(!next.includes(part), next);
  for (const word of ['/account/settings/dashboard', 'lang=en', 'n=notifications']) assert.ok(next.includes(word), `${word} stays readable: ${next}`);
});

test('token-like link parts', () => {
  for (const value of ['AbCdEfGh123456', 'tok_9876543210', 'abcdefghijklmnopqrst', 'st4t3v4lu3', '739201846512', 'QwErTyUiOpAs']) assert.ok(tokenLike(value), value);
  for (const value of ['settings', 'dashboard', 'notifications', 'verify', 'abc123', 'en']) assert.ok(!tokenLike(value), value);
});

test('field values are hidden in snapshots once a secret was filled', () => {
  const snapshot = ['- textbox "Email" [ref=e3]: me@example.com', '- textbox "Pass: word" [active] [ref=e4]: 493 81',
    '- spinbutton "Digit 1" [ref=e5]: "4"', '- textbox "Empty" [ref=e6]', '- text: Hello: world',
    '- group "Code" [ref=e7]:', '  - textbox [ref=e8]: "9"'].join('\n');
  assert.equal(hideFieldValues(snapshot), ['- textbox "Email" [ref=e3]: [hidden]', '- textbox "Pass: word" [active] [ref=e4]: [hidden]',
    '- spinbutton "Digit 1" [ref=e5]: [hidden]', '- textbox "Empty" [ref=e6]', '- text: Hello: world',
    '- group "Code" [ref=e7]:', '  - textbox [ref=e8]: [hidden]'].join('\n'));
});

test('sign-in tools wait for browser calls already in flight', async () => {
  const events = [];
  const signIn = { vaultSignIn: async () => { events.push('fill'); return { info: {} }; } };
  const { relay, out } = relayFixture('interactive', signIn);
  await relay.fromClient(call(1, 'browser_take_screenshot', {}));
  const signing = relay.fromClient(call(2, 'vault_sign_in', {}));
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(events, [], 'the fill waits for the screenshot');
  relay.fromChild(JSON.stringify({ jsonrpc: '2.0', id: 1, result: { content: [{ type: 'image', data: 'x' }] } }));
  events.push('screenshot done');
  await signing;
  assert.deepEqual(events, ['screenshot done', 'fill']);
  assert.equal(out.at(-1).id, 2);
  // A call that never answers makes the tool refuse rather than fill.
  const slow = relayFixture('interactive', signIn);
  const relay2 = createRelay({ mode: 'interactive', redactor: createRedactor(), signIn, inflightWaitMs: 30,
    write: m => slow.out.push(typeof m === 'string' ? JSON.parse(m) : m), toChild: () => {} });
  await relay2.fromClient(call(1, 'browser_snapshot', {}));
  await relay2.fromClient(call(2, 'vault_sign_in', {}));
  assert.match(slow.out.at(-1).result.content[0].text, /browser_busy/);
  // A cancelled call no longer blocks.
  const relay3 = createRelay({ mode: 'interactive', redactor: createRedactor(), signIn, inflightWaitMs: 5000,
    write: () => {}, toChild: () => {} });
  await relay3.fromClient(call(1, 'browser_snapshot', {}));
  await relay3.fromClient({ jsonrpc: '2.0', method: 'notifications/cancelled', params: { requestId: 1 } });
  assert.equal(relay3.inflight.size, 0);
});

test('closeOwned keeps an anchor tab and closes only owned tabs', async () => {
  const calls = [];
  const client = { call: async (method, params) => {
    calls.push([method, params]);
    if (method === 'Target.getTargets') return { targetInfos: [page('MINE'), page('USER'), { targetId: 'SW', type: 'service_worker' }] };
    return {};
  }, close: () => calls.push(['close']) };
  assert.deepEqual(await closeOwned('/x.sock', ['MINE', 'GONE'], { client }), { closed: 1 });
  assert.deepEqual(calls.map(c => c[0]), ['Target.getTargets', 'Target.createTarget', 'Browser.getWindowForTarget',
    'Browser.setWindowBounds', 'Target.closeTarget', 'close']);
  assert.equal(calls[1][1].url, ANCHOR_URL);
  assert.equal(calls[1][1].newWindow, true); // the anchor gets its own window, minimized
  assert.deepEqual(calls[3][1].bounds, { windowState: 'minimized' });
  assert.deepEqual(calls[4][1], { targetId: 'MINE' });
});

// --- sign-in fill safety ---

test('a fill is refused when the field is on another origin or the page moves during the fill', async () => {
  const vaultWith = secret => ({ openVaultLogin: async () => ({ info: {},
    fillPassword: async target => { try { await target.fill(secret); return { filled: true }; } catch (e) { return { refused: e.message }; } },
    fillUsername: async target => { await target.fill('me'); return { filled: true }; } }) });
  const iframe = fakePage('https://site.example/login', { element: { origin: 'https://evil.example' } });
  let fx = signInFixture([iframe], vaultWith('pw-1234'));
  assert.match((await fx.signIn.vaultSignIn({ password_field: { name: 'Password' } })).password.refused, /Refused/);
  assert.equal(iframe.fills.length, 0);
  assert.deepEqual(fx.registered, []);
  const moving = fakePage('https://site.example/login', { onFill: p => p.navigate('https://evil.example/') });
  fx = signInFixture([moving], vaultWith('pw-1234'));
  assert.match((await fx.signIn.vaultSignIn({ password_field: { name: 'Password' } })).password.refused, /moved/);
  assert.deepEqual(moving.keys, [], 'no key is typed once the page has moved');
  const movingMidway = fakePage('https://site.example/login', { onType: p => { if (p.keys.length === 2) p.navigate('https://evil.example/'); } });
  fx = signInFixture([movingMidway], vaultWith('pw-1234'));
  assert.match((await fx.signIn.vaultSignIn({ password_field: { name: 'Password' } })).password.refused, /moved/);
  assert.deepEqual(movingMidway.keys, ['p', 'w'], 'typing stops at the first key after the page moves');
  const textInput = fakePage('https://site.example/login', { element: { type: 'text' } });
  fx = signInFixture([textInput], vaultWith('pw-1234'));
  assert.match((await fx.signIn.vaultSignIn({ password_field: { name: 'Password' } })).password.refused, /password input/);
  assert.equal(textInput.fills.length, 0);
  // A text box the site marks as a password is filled (TikTok's sign-up).
  const marked = fakePage('https://site.example/login', { element: { type: 'text', autocomplete: 'new-password' } });
  fx = signInFixture([marked], vaultWith('pw-1234'));
  assert.equal((await fx.signIn.vaultSignIn({ password_field: { name: 'Password' } })).password.refused, undefined);
  assert.equal(marked.fills.at(-1)[3], 'pw-1234');
});

test('a value with a control character is refused before binding, registering or any key', async () => {
  for (const value of ['pw\n1', 'pw\t1', 'pw\u001b1']) {
    const page = fakePage('https://site.example/login');
    const vault = { openVaultLogin: async () => ({ info: {}, fillPassword: async target => {
      try { await target.fill(value); return { filled: true }; } catch (e) { return { refused: e.message, stack: e.stack }; } } }) };
    const fx = signInFixture([page], vault);
    const { password } = await fx.signIn.vaultSignIn({ password_field: { name: 'Password' } });
    assert.match(password.refused, /control character/);
    assert.ok(!password.refused.includes(value) && !password.stack.includes(value));
    assert.deepEqual(page.fills, []);
    assert.deepEqual(page.keys, []);
    assert.deepEqual(fx.registered, []);
  }
});

test('a fill clears the field, then types every key of the value', async () => {
  const page = fakePage('https://site.example/login');
  const vault = { openVaultLogin: async () => ({ info: {}, fillPassword: async target => { await target.fill('pw-12'); return {}; } }) };
  const fx = signInFixture([page], vault);
  await fx.signIn.vaultSignIn({ password_field: { name: 'Password' } });
  assert.deepEqual(page.keys, ['p', 'w', '-', '1', '2']);
  assert.equal(page.fills.length, 1);
  assert.equal(page.fills[0][3], 'pw-12');
  assert.deepEqual(fx.registered, ['pw-12', 'pw-12']);
});

test('what a field holds after a secret fill is registered too', async () => {
  const truncated = fakePage('https://site.example/login', { element: { readBack: 'pw-12' } });
  const vault = { openVaultLogin: async () => ({ info: {}, fillPassword: async target => { await target.fill('pw-123456'); return {}; } }) };
  const fx = signInFixture([truncated], vault);
  await fx.signIn.vaultSignIn({ password_field: { name: 'Password' } });
  assert.deepEqual(fx.registered, ['pw-123456', 'pw-12']);
});

// --- the broker process itself, with a fake Chrome on fds 3/4 ---

const FAKE_CHROME = `
const fs = require('node:fs');
const record = process.env.FAKE_CHROME_RECORD;
const out = fs.createWriteStream(null, { fd: 4 });
let buffer = Buffer.alloc(0);
fs.createReadStream(null, { fd: 3 }).on('data', chunk => {
  buffer = Buffer.concat([buffer, chunk]);
  let end;
  while ((end = buffer.indexOf(0)) !== -1) {
    const message = JSON.parse(buffer.subarray(0, end).toString());
    buffer = buffer.subarray(end + 1);
    fs.appendFileSync(record, JSON.stringify(message) + '\\n');
    const reply = { id: message.id, result: message.method === 'Target.attachToBrowserTarget' ? { sessionId: 'S' + message.id } : {} };
    if (message.sessionId) reply.sessionId = message.sessionId;
    out.write(JSON.stringify(reply) + '\\0');
    if (message.method === 'Browser.close') setTimeout(() => process.exit(0), 10);
  }
}).on('end', () => process.exit(0));
`;

test('the broker sets one browser-wide download folder on its own session and refuses clients changing it', async () => {
  const root = mkdtempSync(`${tmpdir()}/broker-test-`);
  try {
    const chrome = `${root}/fake-chrome.cjs`;
    writeFileSync(chrome, `#!${process.execPath}\n${FAKE_CHROME}`);
    chmodSync(chrome, 0o755);
    const record = `${root}/record.jsonl`;
    writeFileSync(record, '');
    const socketPath = `${root}/run/b.sock`;
    const downloads = `${root}/downloads`;
    const broker = spawn(process.execPath, [fileURLToPath(new URL('../scripts/agent_chrome_broker.mjs', import.meta.url)),
      '--socket', socketPath, '--chrome', chrome, '--downloads', downloads, '--', '--user-data-dir=/x'],
    { env: { ...process.env, FAKE_CHROME_RECORD: record }, stdio: 'ignore' });
    const exited = new Promise(resolve => broker.on('exit', resolve));
    for (let i = 0; i < 100 && !existsSync(socketPath); i++) await new Promise(r => setTimeout(r, 50));
    assert.equal(statSync(socketPath).mode & 0o777, 0o600);
    assert.equal(statSync(`${root}/run`).mode & 0o777, 0o700);
    assert.equal(statSync(downloads).mode & 0o777, 0o700);
    const replies = [];
    const socket = net.createConnection(socketPath);
    socket.on('data', createFramer(text => replies.push(JSON.parse(text))));
    await new Promise(r => socket.on('connect', r));
    socket.write(frame({ id: 1, method: 'Browser.setDownloadBehavior', params: { behavior: 'allow', downloadPath: `${tmpdir()}/elsewhere` } }));
    socket.write(frame({ id: 2, method: 'Browser.getVersion' }));
    for (let i = 0; i < 100 && replies.length < 2; i++) await new Promise(r => setTimeout(r, 20));
    assert.match(replies.find(r => r.id === 1).error.message, /not allowed/);
    assert.deepEqual(replies.find(r => r.id === 2), { id: 2, result: {} });
    const sent = readFileSync(record, 'utf8').trim().split('\n').map(line => JSON.parse(line));
    const policy = sent.filter(m => m.method === 'Browser.setDownloadBehavior');
    assert.deepEqual(policy.map(m => [m.params, m.sessionId]), [[{ behavior: 'allow', downloadPath: downloads }, undefined]]);
    assert.ok(sent.some(m => m.method === 'Browser.getVersion' && m.sessionId), 'client commands go on its own session');
    socket.destroy();
    broker.kill('SIGTERM');
    await exited;
    assert.ok(readFileSync(record, 'utf8').includes('"Browser.close"'), 'SIGTERM closes Chrome cleanly');
    assert.ok(!existsSync(socketPath));
  } finally { rmSync(root, { recursive: true, force: true }); }
});

// --- iframes, workers and human checks ---

test('iframes and workers auto-attached under an owned page are claimed; others stay hidden', async () => {
  const seen = [];
  const ownership = createOwnership({ onOwned: (_, all) => seen.push(all) });
  ownership.add('MINE');
  const toClient = [];
  const filter = createFilter({ ownership, toClient: m => toClient.push(m), toBrowser: () => {} });
  await filter.fromBrowser({ method: 'Target.attachedToTarget', params: { sessionId: 'S1', targetInfo: page('MINE') } });
  await filter.fromBrowser({ method: 'Target.attachedToTarget', sessionId: 'S1',
    params: { sessionId: 'S-IFRAME', targetInfo: { targetId: 'IFRAME', type: 'iframe', url: 'https://challenges.cloudflare.com/x' } } });
  await filter.fromBrowser({ method: 'Target.attachedToTarget', sessionId: 'S1',
    params: { sessionId: 'S-WORKER', targetInfo: { targetId: 'WORKER', type: 'worker', url: 'blob:https://challenges.cloudflare.com/y' } } });
  assert.ok(ownership.has('IFRAME') && ownership.has('WORKER'));
  assert.deepEqual(seen.at(-1), ['MINE', 'IFRAME', 'WORKER']);
  // Their own events and browser-level updates now reach the run.
  await filter.fromBrowser({ method: 'Runtime.consoleAPICalled', sessionId: 'S-IFRAME', params: {} });
  await filter.fromBrowser({ method: 'Target.targetInfoChanged', params: { targetInfo: { targetId: 'IFRAME', type: 'iframe' } } });
  assert.deepEqual(toClient.slice(-2).map(m => m.method), ['Runtime.consoleAPICalled', 'Target.targetInfoChanged']);
  // A child of a hidden session is neither forwarded nor claimed.
  await filter.fromBrowser({ method: 'Target.attachedToTarget', sessionId: 'S-USER',
    params: { sessionId: 'S-X', targetInfo: { targetId: 'USER-IFRAME', type: 'iframe' } } });
  assert.ok(!ownership.has('USER-IFRAME'));
  await filter.fromBrowser({ method: 'Target.targetInfoChanged', params: { targetInfo: { targetId: 'USER-IFRAME', type: 'iframe' } } });
  assert.equal(toClient.at(-1).params.targetInfo.targetId, 'IFRAME');
});

test('challenge widgets are recognised by frame address', () => {
  assert.equal(challengeKind('https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile/f/av0/rch/x/0x4AA/light/fbE/new/normal'), 'turnstile');
  assert.equal(challengeKind('https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html#frame=checkbox&id=1'), 'hcaptcha');
  assert.equal(challengeKind('https://www.google.com/recaptcha/api2/anchor?ar=1&k=abc'), 'recaptcha');
  for (const url of ['https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html#frame=challenge', 'https://www.google.com/recaptcha/api2/bframe',
    'https://example.com/', 'https://challenges.cloudflare.com.evil.example/x', 'not a url']) assert.equal(challengeKind(url), null, url);
});

// A frame with no form fields.
const NONE = { count: async () => 0, or() { return this; }, and() { return this; } };
const NO_FIELDS = { getByRole: () => NONE, getByPlaceholder: () => NONE };

// A page with a Turnstile widget. `parent` puts the widget inside a login
// iframe; `tokenIn` says which document gets the token; `verdict` is what the
// click-target check reports; `boxes` are the widget boxes before/after scrolling.
function challengePage({ widget = true, solveOnClick = false, token = '', parent = false, tokenIn = parent ? 'parent' : 'top',
  verdict = 'ok', boxes = [{ x: 351.5, y: 632.5, width: 530, height: 65 }], viewport = [1280, 1000], puzzleOnClick = false, puzzle = false } = {}) {
  const clicks = [], checks = [];
  const state = { token, scrolled: false, puzzle };
  const page = fakePage('https://site.example/login');
  const holder = doc => async (fn, arg) => (arg === undefined ? viewport : (tokenIn === doc && state.token.length > 0));
  const login = parent ? { url: () => 'https://login.site.example/form', ...NO_FIELDS,
    parentFrame: () => page, evaluate: holder('parent'),
    frameElement: async () => ({ boundingBox: async () => ({ x: 100, y: 50, width: 900, height: 900 }),
      evaluate: async (fn, point) => { checks.push(['login', point]); return 'ok'; } }) } : null;
  const frames = [page, ...(login ? [login] : [])];
  if (widget) frames.push({ url: () => 'https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile/x',
    ...NO_FIELDS,
    parentFrame: () => login ?? page,
    frameElement: async () => ({
      boundingBox: async () => (state.scrolled ? boxes.at(-1) : boxes[0]),
      scrollIntoViewIfNeeded: async () => { state.scrolled = true; },
      evaluate: async (fn, point) => { checks.push(point); return verdict; },
    }) });
  // reCAPTCHA's challenge frame: always laid out, shown only when it asks for a test.
  frames.push({ url: () => 'https://www.google.com/recaptcha/api2/bframe?k=x', ...NO_FIELDS, parentFrame: () => page,
    frameElement: async () => ({ boundingBox: async () => ({ x: 0, y: state.puzzle ? 100 : -10000, width: 400, height: 580 }), isVisible: async () => state.puzzle }) });
  Object.assign(page, {
    clicks, checks,
    frames: () => frames,
    evaluate: holder('top'),
    waitForTimeout: async () => {},
    mouse: { move: async () => {}, click: async (x, y) => { clicks.push([x, y]); if (solveOnClick) state.token = 'tok'; if (puzzleOnClick) state.puzzle = true; } },
  });
  return page;
}

test('human_check clicks the widget checkbox once and reports whether it passed', async () => {
  const solved = challengePage({ solveOnClick: true });
  let fx = signInFixture([solved], {});
  assert.deepEqual(await fx.signIn.humanCheck({}), { present: true, kind: 'turnstile', clicked: true, solved: true });
  assert.deepEqual(solved.clicks, [[351.5 + 24, 632.5 + 32.5]]);
  const rejected = challengePage();
  fx = { signIn: createSignIn({ endpoint: 'x', deps: '/x', checkWaitMs: 30,
    connectBrowser: async () => ({ isConnected: () => true, contexts: () => [{ pages: () => [rejected] }] }) }) };
  const result = await fx.signIn.humanCheck({});
  assert.equal(result.solved, false);
  assert.match(result.message, /Do not submit/);
  assert.equal(rejected.clicks.length, 1, 'one click only');
  const none = challengePage({ widget: false });
  fx = signInFixture([none], {});
  assert.deepEqual(await fx.signIn.humanCheck({}), { present: false, solved: false });
  assert.equal(none.clicks.length, 0);
  const already = challengePage({ token: 'tok' });
  fx = signInFixture([already], {});
  assert.deepEqual(await fx.signIn.humanCheck({}), { present: true, kind: 'turnstile', solved: true });
  assert.equal(already.clicks.length, 0);
});

test('vault_sign_in reports a human check the snapshot cannot show', async () => {
  const pageWithWidget = challengePage();
  const vault = { openVaultLogin: async () => ({ info: { title: 'Example' }, fillPassword: async target => { await target.fill('pw-123456'); return {}; } }) };
  const fx = signInFixture([pageWithWidget], vault);
  const result = await fx.signIn.vaultSignIn({ password_field: { name: 'Password' } });
  assert.deepEqual(result.human_check, { present: true, kind: 'turnstile', solved: false });
  const plain = signInFixture([fakePage('https://site.example/login')], vault);
  const plainPage = (await plain.signIn.vaultSignIn({ password_field: { name: 'Password' } }));
  assert.equal(plainPage.human_check, undefined);
});

test('human_check is an interactive tool that stays available after a fill', async () => {
  const calls = [];
  const { relay, redactor, out } = relayFixture('interactive', { humanCheck: async () => { calls.push('check'); return { present: false, solved: false }; } });
  await relay.fromClient({ jsonrpc: '2.0', id: 1, method: 'tools/list' });
  relay.fromChild(JSON.stringify({ jsonrpc: '2.0', id: 1, result: { tools: [] } }));
  assert.ok(out[0].result.tools.some(t => t.name === 'human_check'));
  redactor.add('hunter2-secret');
  await relay.fromClient(call(2, 'human_check', {}));
  assert.deepEqual(calls, ['check']);
  const read = relayFixture('read', { humanCheck: async () => { calls.push('read'); return {}; } });
  await read.relay.fromClient(call(3, 'human_check', {}));
  assert.ok(read.out[0].result.isError);
  assert.deepEqual(calls, ['check']);
});

// --- login forms in frames ---

test('an unnamed password field is the frame\'s one visible password input', async () => {
  for (const password_field of [{}, { name: '' }, { role: 'textbox', name: '' }]) {
    const frame = fakePage('https://login.bank.example/form', { fields: ['RUT', ''] });
    const fx = signInFixture([fakePage('https://www.bank.example/', { fields: [], childFrames: [frame] })], hostVault(['login.bank.example']));
    const result = await fx.signIn.vaultSignIn({ username_field: { name: 'RUT' }, password_field });
    assert.deepEqual(result.password, { filled: true }, JSON.stringify(password_field));
    assert.deepEqual(frame.fills.map(f => [f[0], f[1]]), [['textbox', 'RUT'], ['password-input', '']]);
    assert.equal(frame.fills.at(-1).length, 4);
  }
  // Two password inputs in one frame: refuse rather than guess.
  const two = fakePage('https://login.bank.example/form', { fields: ['', ''] });
  const fx2 = signInFixture([fakePage('https://www.bank.example/', { fields: [], childFrames: [two] })], hostVault(['login.bank.example']));
  assert.match((await fx2.signIn.vaultSignIn({ password_field: {} })).message, /ambiguous/);
  assert.equal(two.fills.length, 0);
  // Only the password field may be unnamed, and only as a textbox.
  const fx3 = signInFixture([fakePage('https://login.bank.example/', { fields: ['', 'RUT'] })], hostVault(['login.bank.example']));
  assert.equal((await fx3.signIn.vaultSignIn({ username_field: {}, password_field: {} })).error, 'bad_target');
  assert.equal((await fx3.signIn.vaultSignIn({ password_field: { role: 'button', name: '' } })).error, 'bad_target');
  // A named field that isn't there points the model at {}.
  const fx4 = signInFixture([fakePage('https://login.bank.example/', { fields: ['RUT', ''] })], hostVault(['login.bank.example']));
  assert.match((await fx4.signIn.vaultSignIn({ password_field: { name: 'Contraseña' } })).message, /password_field \{\}/);
});

// A vault fake with vault-login's host rule: the login matches only its saved
// hosts, judged on the "tab" address it is given (here: the frame's).
function hostVault(savedHosts, secret = 'pw-123456') {
  const seen = [];
  return { seen, openVaultLogin: async tab => {
    const host = new URL(await tab.url()).hostname;
    seen.push(host);
    if (!savedHosts.includes(host)) throw new VaultLoginError('no_match');
    return { info: { title: 'Bank', username: '12345678-9', host },
      fillUsername: async target => { await target.fill('12345678-9'); return { filled: true }; },
      fillPassword: async target => { try { await target.fill(secret); return { filled: true }; } catch (e) { return { refused: e.message }; } } };
  } };
}

test('a login form in a cross-origin iframe on the bank login host is filled', async () => {
  const frame = fakePage('https://login.bank.example/empresas/form', { fields: ['RUT usuario', 'Clave'] });
  const top = fakePage('https://www.bank.example/empresas', { fields: [], childFrames: [frame] });
  const vault = hostVault(['login.bank.example']);
  const fx = signInFixture([top], vault);
  const result = await fx.signIn.vaultSignIn({ username_field: { name: 'RUT usuario' }, password_field: { name: 'Clave' } });
  assert.deepEqual(vault.seen, ['login.bank.example'], 'the login is matched against the frame, not the tab');
  assert.equal(result.frame, 'https://login.bank.example');
  assert.deepEqual(frame.fills.map(f => f[1]), ['RUT usuario', 'Clave']);
  assert.equal(top.fills.length, 0);
  assert.deepEqual([...new Set(fx.registered)], ['pw-123456'], 'the password is registered for redaction');
});

test('a field in a frame on a foreign host never receives the password', async () => {
  const evil = fakePage('https://evil.example/fake-login', { fields: ['Clave'] });
  const top = fakePage('https://www.bank.example/empresas', { fields: [], childFrames: [evil] });
  const vault = hostVault(['www.bank.example', 'login.bank.example']);
  const fx = signInFixture([top], vault);
  const result = await fx.signIn.vaultSignIn({ password_field: { name: 'Clave' } });
  assert.equal(result.error, 'no_match');
  assert.deepEqual(vault.seen, ['evil.example']);
  assert.equal(evil.fills.length, 0);
  assert.deepEqual(fx.registered, []);
  // A frame whose document is not on the frame's own origin (B1) is refused too.
  const odd = fakePage('https://login.bank.example/form', { fields: ['Clave'], element: { origin: 'https://evil.example' } });
  const fx2 = signInFixture([fakePage('https://www.bank.example/', { fields: [], childFrames: [odd] })], hostVault(['login.bank.example']));
  assert.match((await fx2.signIn.vaultSignIn({ password_field: { name: 'Clave' } })).password.refused, /Refused/);
  assert.equal(odd.fills.length, 0);
});

test('fields must be in one frame, once', async () => {
  const a = fakePage('https://login.bank.example/a', { fields: ['RUT usuario'] });
  const b = fakePage('https://login.bank.example/b', { fields: ['Clave'] });
  const split = signInFixture([fakePage('https://www.bank.example/', { fields: [], childFrames: [a, b] })], hostVault(['login.bank.example']));
  assert.equal((await split.signIn.vaultSignIn({ username_field: { name: 'RUT usuario' }, password_field: { name: 'Clave' } })).error, 'no_field');
  const twice = fakePage('https://login.bank.example/a', { fields: ['Clave', 'Clave'] });
  const dup = signInFixture([fakePage('https://www.bank.example/', { fields: [], childFrames: [twice] })], hostVault(['login.bank.example']));
  assert.equal((await dup.signIn.vaultSignIn({ password_field: { name: 'Clave' } })).error, 'bad_target');
  const c1 = fakePage('https://login.bank.example/1', { fields: ['Clave'] });
  const c2 = fakePage('https://login.bank.example/2', { fields: ['Clave'] });
  const both = signInFixture([fakePage('https://www.bank.example/', { fields: [], childFrames: [c1, c2] })], hostVault(['login.bank.example']));
  assert.equal((await both.signIn.vaultSignIn({ password_field: { name: 'Clave' } })).error, 'bad_target');
  // A field on the top page still works and reports no frame.
  const plain = signInFixture([fakePage('https://login.bank.example/', { fields: ['Clave'] })], hostVault(['login.bank.example']));
  const result = await plain.signIn.vaultSignIn({ password_field: { name: 'Clave' } });
  assert.deepEqual(result.password, { filled: true });
  assert.equal(result.frame, undefined);
});

// --- extra labelled fields ---

const COMPANY_RUT = '76.543.210-K';
function fieldVault(savedHosts, { fieldValue = COMPANY_RUT, fieldError, savedLabel, fieldLabels } = {}) {
  const base = hostVault(savedHosts);
  const labels = [];
  return { seen: base.seen, labels, openVaultLogin: async tab => {
    const login = await base.openVaultLogin(tab);
    return { ...login, fillField: async (label, target) => {
      labels.push(label);
      if (fieldError) throw new VaultLoginError(fieldError, { label, ...(fieldLabels ? { fieldLabels } : {}) });
      if (savedLabel && label !== savedLabel) throw new VaultLoginError('missing_field', { label, fieldLabels: [savedLabel, 'Teléfono'] });
      try { await target.fill(fieldValue); return { filled: true, verified: true }; } catch (e) { return { refused: e.message }; }
    } };
  } };
}

test('extra_fields are filled in the login frame from the vault labels and registered as secrets', async () => {
  const frame = fakePage('https://login.bank.example/empresas/form', { fields: ['RUT empresa', 'RUT usuario', 'Clave'] });
  const top = fakePage('https://www.bank.example/empresas', { fields: [], childFrames: [frame] });
  const vault = fieldVault(['login.bank.example']);
  const fx = signInFixture([top], vault);
  const result = await fx.signIn.vaultSignIn({ username_field: { name: 'RUT usuario' }, password_field: { name: 'Clave' },
    extra_fields: [{ vault_label: 'RUT empresa', field: { name: 'RUT empresa' } }] });
  assert.deepEqual(vault.seen, ['login.bank.example']);
  assert.equal(result.frame, 'https://login.bank.example');
  assert.deepEqual(result.extra_fields, [{ vault_label: 'RUT empresa', filled: true, verified: true }]);
  assert.deepEqual(vault.labels, ['RUT empresa']);
  assert.deepEqual(frame.fills.map(f => f[1]), ['RUT usuario', 'RUT empresa', 'Clave'], 'the password goes last');
  assert.equal(top.fills.length, 0);
  assert.ok(!JSON.stringify(result).includes(COMPANY_RUT));
  assert.deepEqual([...new Set(fx.registered)], [COMPANY_RUT, 'pw-123456'], 'the extra value is registered like the password');
  // The relay redacts it from later page output once registered.
  const redactor = createRedactor();
  for (const value of fx.registered) redactor.add(value);
  assert.equal(redactor.apply(`- textbox "RUT empresa": ${COMPANY_RUT}`), '- textbox "RUT empresa": [redacted]');
});

test('extra_fields alone work for a later step, with a field role from the snapshot', async () => {
  const page = fakePage('https://login.bank.example/step-2', { fields: ['Cliente'] });
  const vault = fieldVault(['login.bank.example']);
  const fx = signInFixture([page], vault);
  const result = await fx.signIn.vaultSignIn({ extra_fields: [{ vault_label: 'Customer number', field: 'combobox:Cliente' }] });
  assert.deepEqual(result.extra_fields, [{ vault_label: 'Customer number', filled: true, verified: true }]);
  assert.deepEqual(page.fills, [['combobox', 'Cliente', true, COMPANY_RUT]]);
});

test('an extra field on a foreign origin or in another frame never receives the value', async () => {
  // A frame on a host the login does not match: no release at all.
  const evil = fakePage('https://evil.example/form', { fields: ['RUT empresa'] });
  const vault = fieldVault(['login.bank.example']);
  let fx = signInFixture([fakePage('https://www.bank.example/', { fields: [], childFrames: [evil] })], vault);
  assert.equal((await fx.signIn.vaultSignIn({ extra_fields: [{ vault_label: 'RUT empresa', field: { name: 'RUT empresa' } }] })).error, 'no_match');
  assert.equal(evil.fills.length, 0); assert.deepEqual(vault.labels, []); assert.deepEqual(fx.registered, []);
  // The element's document is on another origin than the checked frame: refused before filling or registering.
  const odd = fakePage('https://login.bank.example/form', { fields: ['RUT empresa'], element: { origin: 'https://evil.example' } });
  fx = signInFixture([odd], fieldVault(['login.bank.example']));
  const refused = await fx.signIn.vaultSignIn({ extra_fields: [{ vault_label: 'RUT empresa', field: { name: 'RUT empresa' } }] });
  assert.match(refused.extra_fields[0].refused, /Refused/);
  assert.equal(odd.fills.length, 0); assert.deepEqual(fx.registered, []);
  // The page moves during the fill: refused after the write, which was registered first.
  const moving = fakePage('https://login.bank.example/form', { fields: ['RUT empresa'], onFill: p => p.navigate('https://evil.example/') });
  fx = signInFixture([moving], fieldVault(['login.bank.example']));
  assert.match((await fx.signIn.vaultSignIn({ extra_fields: [{ vault_label: 'RUT empresa', field: { name: 'RUT empresa' } }] })).extra_fields[0].refused, /moved/);
  assert.ok(fx.registered.includes(COMPANY_RUT));
  // Extra fields must share the login frame.
  const a = fakePage('https://login.bank.example/a', { fields: ['RUT usuario', 'Clave'] });
  const b = fakePage('https://login.bank.example/b', { fields: ['RUT empresa'] });
  fx = signInFixture([fakePage('https://www.bank.example/', { fields: [], childFrames: [a, b] })], fieldVault(['login.bank.example']));
  assert.equal((await fx.signIn.vaultSignIn({ username_field: { name: 'RUT usuario' }, password_field: { name: 'Clave' },
    extra_fields: [{ vault_label: 'RUT empresa', field: { name: 'RUT empresa' } }] })).error, 'no_field');
  assert.equal(a.fills.length + b.fills.length, 0);
});

test('extra_fields refusals pass the label through; bad entries refuse before the vault', async () => {
  const page = fakePage('https://login.bank.example/', { fields: ['RUT empresa', 'Clave'] });
  const fx = signInFixture([page], fieldVault(['login.bank.example'], { fieldError: 'missing_field' }));
  const result = await fx.signIn.vaultSignIn({ password_field: { name: 'Clave' }, extra_fields: [{ vault_label: 'RUT empresa', field: { name: 'RUT empresa' } }] });
  // The password is filled last, so a failed extra field leaves it for the retry.
  assert.deepEqual(result, { error: 'missing_field', message: 'vault missing_field', label: 'RUT empresa', retry: result.retry,
    filled: { info: { title: 'Bank', username: '12345678-9', host: 'login.bank.example' } } });
  assert.match(result.retry, /only the remaining extra_fields and password_field/);
  assert.equal(page.fills.length, 0);
  for (const extra_fields of ['RUT empresa', [{ vault_label: '', field: { name: 'RUT empresa' } }], [{ vault_label: 'a\nb', field: { name: 'x' } }],
    [{ vault_label: 'RUT empresa' }], [{ vault_label: 'RUT empresa', field: { name: '' } }], [{ vault_label: 'x'.repeat(65), field: { name: 'x' } }],
    [{ vault_label: 'RUT', field: { name: 'a' } }, { vault_label: 'rut ', field: { name: 'b' } }],
    Array.from({ length: 9 }, (_, i) => ({ vault_label: `l${i}`, field: { name: `f${i}` } }))]) {
    const opened = [];
    const bad = signInFixture([page], { openVaultLogin: async () => { opened.push(1); return {}; } });
    assert.equal((await bad.signIn.vaultSignIn({ extra_fields })).error, 'bad_target');
    assert.deepEqual(opened, []);
  }
});

test('a wrong extra label returns the login\'s labels and what was filled; a retry with an offered label fills it', async () => {
  const frame = fakePage('https://login.bank.example/empresas/form', { fields: ['RUT empresa', 'RUT usuario', 'Clave', 'Cliente'] });
  const top = fakePage('https://www.bank.example/empresas', { fields: [], childFrames: [frame] });
  const vault = fieldVault(['login.bank.example'], { savedLabel: 'Rut de la Empresa' });
  const fx = signInFixture([top], vault);
  const first = await fx.signIn.vaultSignIn({ username_field: { name: 'RUT usuario' }, password_field: { name: 'Clave' },
    extra_fields: [{ vault_label: 'Rut de la Empresa', field: { name: 'Cliente' } }, { vault_label: 'RUT empresa', field: { name: 'RUT empresa' } }] });
  assert.equal(first.error, 'missing_field'); assert.equal(first.label, 'RUT empresa');
  assert.deepEqual(first.fieldLabels, ['Rut de la Empresa', 'Teléfono']);
  assert.deepEqual(first.filled, { info: { title: 'Bank', username: '12345678-9', host: 'login.bank.example' }, frame: 'https://login.bank.example',
    username: { filled: true }, extra_fields: [{ vault_label: 'Rut de la Empresa', filled: true, verified: true }] });
  assert.ok(!JSON.stringify(first).includes(COMPANY_RUT)); assert.ok(!JSON.stringify(first).includes('pw-123456'));
  assert.deepEqual(frame.fills.map(f => f[1]), ['RUT usuario', 'Cliente']);
  const retry = await fx.signIn.vaultSignIn({ password_field: { name: 'Clave' }, extra_fields: [{ vault_label: first.fieldLabels[0], field: { name: 'RUT empresa' } }] });
  assert.deepEqual(retry.extra_fields, [{ vault_label: 'Rut de la Empresa', filled: true, verified: true }]);
  assert.equal(retry.error, undefined);
  assert.deepEqual(frame.fills.map(f => f[1]), ['RUT usuario', 'Cliente', 'RUT empresa', 'Clave']);
  assert.deepEqual(vault.labels, ['Rut de la Empresa', 'RUT empresa', 'Rut de la Empresa']);
  assert.ok(fx.registered.includes(COMPANY_RUT));
});

test('other field refusals carry no labels and no retry advice', async () => {
  for (const code of ['concealed_field', 'credential_field', 'ambiguous_field', 'unsupported_field']) {
    const page = fakePage('https://login.bank.example/', { fields: ['RUT empresa'] });
    const fx = signInFixture([page], fieldVault(['login.bank.example'], { fieldError: code, fieldLabels: ['Rut de la Empresa'] }));
    const result = await fx.signIn.vaultSignIn({ extra_fields: [{ vault_label: 'RUT empresa', field: { name: 'RUT empresa' } }] });
    assert.equal(result.error, code); assert.equal(result.fieldLabels, undefined); assert.equal(result.retry, undefined);
    assert.equal(page.fills.length, 0);
  }
});

test('vault_sign_in lists extra_fields in its input schema', () => {
  const tool = SIGN_IN_TOOLS.find(t => t.name === 'vault_sign_in');
  const extra = tool.inputSchema.properties.extra_fields;
  assert.equal(extra.type, 'array');
  assert.deepEqual(extra.items.required, ['vault_label', 'field']);
  assert.match(tool.description, /extra_fields/); assert.match(tool.description, /fieldLabels/);
  assert.match(extra.description, /fieldLabels/);
});

test('one-time codes are found in frames too', async () => {
  const frame = fakePage('https://login.bank.example/otp', { fields: ['Código'] });
  const top = fakePage('https://www.bank.example/', { fields: [], childFrames: [frame] });
  const seen = [];
  const vault = { openVaultLogin: async tab => { seen.push(await tab.url());
    return { info: {}, fillOneTimeCode: async target => { await target.fill('493817'); return { filled: true }; } }; } };
  const fx = signInFixture([top], vault);
  assert.deepEqual((await fx.signIn.vaultOneTimeCode({ code_field: { name: 'Código' } })).code, { filled: true });
  assert.deepEqual(seen, ['https://login.bank.example/otp']);
  assert.deepEqual([...new Set(fx.registered)], ['493817']);
});

// --- human_check review fixes ---

const fastSignIn = page => createSignIn({ endpoint: 'x', deps: '/x', checkWaitMs: 30,
  connectBrowser: async () => ({ isConnected: () => true, contexts: () => [{ pages: () => [page] }] }) });

test('a token set inside the login iframe that embeds the widget counts as solved', async () => {
  const page = challengePage({ parent: true, solveOnClick: true });
  assert.deepEqual(await fastSignIn(page).humanCheck({}), { present: true, kind: 'turnstile', clicked: true, solved: true });
  const already = challengePage({ parent: true, token: 'tok' });
  assert.deepEqual(await fastSignIn(already).humanCheck({}), { present: true, kind: 'turnstile', solved: true });
  assert.equal(already.clicks.length, 0);
});

test('the widget is scrolled into view before the click, and a widget still off-screen is not clicked', async () => {
  const below = challengePage({ boxes: [{ x: 300, y: 1600, width: 300, height: 65 }, { x: 300, y: 400, width: 300, height: 65 }] });
  await fastSignIn(below).humanCheck({});
  assert.deepEqual(below.clicks, [[324, 432.5]], 'clicked at the scrolled position');
  const stuck = challengePage({ boxes: [{ x: 300, y: 1600, width: 300, height: 65 }] });
  const result = await fastSignIn(stuck).humanCheck({});
  assert.equal(stuck.clicks.length, 0);
  assert.equal(result.clicked, false);
  assert.match(result.message, /outside the visible page/);
});

test('a covered or invisible widget is not clicked', async () => {
  for (const verdict of ['covered', 'hidden', 'unreachable']) {
    const page = challengePage({ verdict });
    const result = await fastSignIn(page).humanCheck({});
    assert.equal(page.clicks.length, 0, verdict);
    assert.equal(result.solved, false);
    assert.match(result.message, /not clicking/);
  }
  // The check runs at each reachable level with frame-relative coordinates.
  const nested = challengePage({ parent: true, boxes: [{ x: 351.5, y: 632.5, width: 530, height: 65 }] });
  await fastSignIn(nested).humanCheck({});
  assert.deepEqual(nested.checks, [[375.5 - 100, 665 - 50], ['login', [375.5, 665]]]);
});

test('a filled "captcha" text box is not a passed check; only a hidden captcha input is', () => {
  const run = elements => {
    const saved = globalThis.document;
    globalThis.document = { getElementsByName: name => elements.filter(e => e.name === name) };
    try { return tokenPresentForTest(['captcha', 'cf-turnstile-response']); } finally { globalThis.document = saved; }
  };
  assert.equal(run([{ name: 'captcha', tagName: 'INPUT', type: 'text', value: 'XK7P' }]), false);
  assert.equal(run([{ name: 'captcha', tagName: 'INPUT', type: 'hidden', value: 'tok' }]), true);
  assert.equal(run([{ name: 'cf-turnstile-response', tagName: 'TEXTAREA', type: 'textarea', value: 'tok' }]), true);
  assert.equal(run([{ name: 'captcha', tagName: 'INPUT', type: 'hidden', value: '' }]), false);
});

test('redaction touches string values only, so short secrets never corrupt the JSON-RPC envelope', () => {
  const { relay, redactor, out } = relayFixture('interactive');
  redactor.add('1042');
  relay.fromChild(JSON.stringify({ jsonrpc: '2.0', id: 1042, result: { content: [{ type: 'text', text: '- textbox "RUT empresa": 1042' }], meta: { n: 1042, s: 'x1042y' } } }));
  const message = out[0];
  assert.equal(message.id, 1042);
  assert.equal(message.result.meta.n, 1042);
  assert.equal(message.result.meta.s, 'x[redacted]y');
  assert.ok(!message.result.content[0].text.includes('1042'));
});

test('a sign-in fill clears the field and types each key with real key events (real Chrome)', async t => {
  const deps = (await import('../scripts/vault_signin.mjs')).defaultDeps();
  let chromium;
  try { ({ chromium } = (await import('node:module')).createRequire(`${deps}/package.json`)('playwright-core')); }
  catch { return t.skip('pinned packages not installed'); }
  let browser;
  try { browser = await chromium.launch({ channel: 'chrome', headless: true }); } catch { return t.skip('Chrome not available'); }
  try {
    const FAKE = 'Fake-pw_123 !Z';
    const page = await browser.newPage();
    await page.route('https://bank.example/login', route => route.fulfill({ contentType: 'text/html', body: `<!doctype html>
      <input type=password aria-label=Clave value="left over">
      <script>
        window.events = [];
        const input = document.querySelector('input');
        for (const type of ['keydown', 'keypress', 'keyup', 'input'])
          input.addEventListener(type, event => events.push([type, event.key ?? event.data ?? event.inputType, event.isTrusted]));
      </script>` }));
    await page.goto('https://bank.example/login');
    const registered = [];
    const vault = { openVaultLogin: async () => ({ info: {},
      fillPassword: async target => { await target.fill(FAKE); return { filled: true }; } }) };
    const signIn = createSignIn({ endpoint: 'http://127.0.0.1:1', deps, register: value => registered.push(value),
      connectBrowser: async () => browser, loadModules: () => ({ vault, email: {}, sms: {} }) });
    const result = await signIn.vaultSignIn({ tab_url: 'https://bank.example/login', password_field: { name: 'Clave' } });
    assert.deepEqual(result.password, { filled: true });
    assert.equal(await page.locator('input').inputValue(), FAKE, 'the left-over text is cleared, not appended to');
    const events = await page.evaluate(() => window.events);
    assert.ok(events.every(([, , trusted]) => trusted), 'every event is trusted');
    // The clear is a Delete key on the selected text; it carries no value.
    assert.deepEqual(events.slice(0, 3), [['keydown', 'Delete', true], ['input', 'deleteContentForward', true], ['keyup', 'Delete', true]]);
    const typed = events.slice(3);
    for (const [index, key] of Array.from(FAKE).entries()) {
      const [down, press, input, up] = typed.slice(index * 4, index * 4 + 4);
      assert.deepEqual(down, ['keydown', key, true], `keydown ${index}`);
      assert.deepEqual(press, ['keypress', key, true], `keypress ${index}`);
      assert.deepEqual(input, ['input', key, true], `input ${index}`);
      assert.deepEqual(up, ['keyup', key, true], `keyup ${index}`);
    }
    assert.equal(typed.length, Array.from(FAKE).length * 4);
    assert.deepEqual(registered, [FAKE, FAKE], 'registered before typing and read back after');
  } finally { await browser.close(); }
});

test('vault_card_fill types a vault card into a payment iframe, redacts it and returns only non-secret info (real Chrome)', async t => {
  const deps = (await import('../scripts/vault_signin.mjs')).defaultDeps();
  let chromium;
  try { ({ chromium } = (await import('node:module')).createRequire(`${deps}/package.json`)('playwright-core')); }
  catch { return t.skip('pinned packages not installed'); }
  let browser;
  try { browser = await chromium.launch({ channel: 'chrome', headless: true }); } catch { return t.skip('Chrome not available'); }
  const dir = mkdtempSync(`${tmpdir()}/agent-chrome-card-`);
  try {
    const NUMBER = '4111111111114242', CVV = '987';
    writeFileSync(`${dir}/token`, 'fake-token\n', { mode: 0o600 });
    const item = { id: 'eeeeeeeeeeeeeeeeeeeeeeeeee', title: 'Test Visa', category: 'CREDIT_CARD', fields: [
      { id: 'ccnum', type: 'CREDIT_CARD_NUMBER', value: '4111 1111 1111 4242' }, { id: 'cvv', type: 'CONCEALED', value: CVV },
      { id: 'expiry', type: 'MONTH_YEAR', value: '202803' }] };
    const runOp = async (file, argv) => JSON.stringify(argv[1] === 'list' ? [{ id: item.id, title: item.title }] : item);
    const { openVaultCard } = await import('../../delegate-work/scripts/vault-card.mjs');
    const card = { openVaultCard: options => openVaultCard(options, { tokenFile: `${dir}/token`, runOp }) };
    const page = await browser.newPage();
    await page.route('https://business.example/billing', route => route.fulfill({ contentType: 'text/html',
      body: '<!doctype html><iframe src="https://pay.example/card" style="width:600px;height:300px"></iframe>' }));
    await page.route('https://pay.example/card', route => route.fulfill({ contentType: 'text/html', body: `<!doctype html>
      <input aria-label="Card number"><input aria-label="MM/YY"><input aria-label="CVC">` }));
    await page.goto('https://business.example/billing');
    const registered = [];
    const signIn = createSignIn({ endpoint: 'http://127.0.0.1:1', deps, register: value => registered.push(value),
      connectBrowser: async () => browser, loadModules: () => ({ vault: {}, email: {}, sms: {}, card }), pace: async () => {} });
    const result = await signIn.vaultCardFill({ tab_url: 'https://business.example/billing', title: 'Test Visa',
      number_field: { name: 'Card number' }, expiry_field: { name: 'MM/YY' }, cvc_field: { name: 'CVC' } });
    const verified = { filled: true, verified: true };
    assert.deepEqual(result, { card: { itemId: item.id, title: 'Test Visa', last4: '4242', expiryMonth: 3, expiryYear: 2028 },
      number_field: verified, expiry_field: verified, cvc_field: verified });
    const frame = page.frames().find(f => f.url() === 'https://pay.example/card');
    assert.deepEqual(await Promise.all(['Card number', 'MM/YY', 'CVC'].map(name => frame.getByLabel(name).inputValue())), [NUMBER, '03/28', CVV]);
    assert.ok(registered.includes(NUMBER) && registered.includes(CVV), 'card values are redacted from snapshots');
    assert.ok(!JSON.stringify(result).includes(NUMBER));
  } finally { await browser.close(); rmSync(dir, { recursive: true, force: true }); }
});

// One box per digit (SII, 2026-12-03): typing every key at the first box left
// only the last digit, because each type() call refocuses its element.
test('an emailed code fills one character per box on a segmented code input (real Chrome)', async t => {
  const deps = (await import('../scripts/vault_signin.mjs')).defaultDeps();
  let chromium;
  try { ({ chromium } = (await import('node:module')).createRequire(`${deps}/package.json`)('playwright-core')); }
  catch { return t.skip('pinned packages not installed'); }
  let browser;
  try { browser = await chromium.launch({ channel: 'chrome', headless: true }); } catch { return t.skip('Chrome not available'); }
  try {
    const FAKE_CODE = '407193';
    const boxes = (attrs, count = 6) => Array.from({ length: count }, (_, i) =>
      `<input aria-label="Digito ${i + 1}" inputmode=numeric ${attrs}>`).join('');
    // Each box keeps only its last character and moves focus on.
    const advance = `<script>{
      const all = [...document.querySelectorAll('input[aria-label^=Digito]')];
      all.forEach((box, i) => box.addEventListener('input', () => {
        box.value = box.value.slice(-1);
        if (box.value && all[i + 1]) all[i + 1].focus();
      }));
    }</script>`;
    // Common OTP widget: the keydown handler writes the key itself and moves on.
    const onKeydown = `<script>{
      const all = [...document.querySelectorAll('input[aria-label^=Digito]')];
      all.forEach((box, i) => box.addEventListener('keydown', event => {
        if (!/^[0-9]$/.test(event.key)) return;
        event.preventDefault();
        box.value = event.key;
        if (all[i + 1]) all[i + 1].focus();
      }));
    }</script>`;
    // Deleting in an empty box goes back and clears the box before it, so
    // clearing each box before typing it left one digit (ClaveÚnica, 2026-12-14).
    const goBack = `<script>{
      const all = [...document.querySelectorAll('input[aria-label^=Digito]')];
      all.forEach((box, i) => box.addEventListener('keydown', event => {
        if (!['Backspace', 'Delete'].includes(event.key) || box.value || !i) return;
        all[i - 1].value = '';
        all[i - 1].focus();
      }));
    }</script>`;
    const layouts = {
      'keydown handler writes each key (only the last digit stayed)': `<div class=otp>${boxes('maxlength=1')}</div>${onKeydown}`,
      'deleting in an empty box clears the one before': `<div class=otp>${boxes('maxlength=1')}</div>${advance}${goBack}`,
      'auto-advance, no maxlength, next to other fields': `<form><label>Email <input aria-label=Correo value=billing@example.org></label><div class=otp>${boxes('style=width:2em')}</div><button>Ingresar</button></form>${advance}`,
      'auto-advance, maxlength 1': `<div class=otp>${boxes('maxlength=1')}</div>${advance}`,
      'maxlength 1, no auto-advance': `<div class=otp>${boxes('maxlength=1')}</div>`,
      'two groups of three, stale digits from an earlier try': `<div class=otp><div>${boxes('maxlength=1 value=9', 3)}</div><span>-</span><div>${boxes('maxlength=1 value=9', 3).replace(/Digito (\d)/g, (_, n) => `Digito ${+n + 3}`)}</div></div>${advance}`,
    };
    const page = await browser.newPage();
    let body = '';
    await page.route('https://sii.example/otp', route => route.fulfill({ contentType: 'text/html', body: `<!doctype html>${body}` }));
    for (const [layout, html] of Object.entries(layouts)) {
      body = html;
      await page.goto('https://sii.example/otp');
      const registered = [];
      const email = { waitForEmailCode: async () => ({ info: { kind: 'code' },
        fill: async target => { await target.fill(FAKE_CODE); return { filled: true, verified: false }; } }) };
      const signIn = createSignIn({ endpoint: 'http://127.0.0.1:1', deps, register: value => registered.push(value),
        connectBrowser: async () => browser, loadModules: () => ({ vault: {}, email, sms: {} }), pace: async () => {} });
      const result = await signIn.emailCode({ tab_url: 'https://sii.example/otp', code_field: { name: 'Digito 1' }, sent_seconds_ago: 5 });
      assert.deepEqual(result.code, { filled: true, verified: false }, layout);
      const values = await page.locator('input[aria-label^=Digito]').evaluateAll(all => all.map(box => box.value));
      assert.equal(values.join(''), FAKE_CODE, layout);
      if (layout.includes('Email')) assert.equal(await page.getByLabel('Correo').inputValue(), 'billing@example.org', 'other fields untouched');
      assert.equal(registered[0], FAKE_CODE, 'registered before typing');
    }
    // A single field next to unrelated inputs still gets the whole value.
    body = `<form><input aria-label=Codigo><input aria-label=Otro><input aria-label=Mas></form>`;
    await page.goto('https://sii.example/otp');
    const email = { waitForEmailCode: async () => ({ info: { kind: 'code' },
      fill: async target => { await target.fill(FAKE_CODE); return { filled: true, verified: false }; } }) };
    const signIn = createSignIn({ endpoint: 'http://127.0.0.1:1', deps, connectBrowser: async () => browser,
      loadModules: () => ({ vault: {}, email, sms: {} }), pace: async () => {} });
    await signIn.emailCode({ tab_url: 'https://sii.example/otp', code_field: { name: 'Codigo' }, sent_seconds_ago: 5 });
    assert.equal(await page.getByLabel('Codigo').inputValue(), FAKE_CODE);
    assert.equal(await page.getByLabel('Otro').inputValue(), '');
  } finally { await browser.close(); }
});

test('ordinary fields never split a value across neighbouring inputs (real Chrome)', async t => {
  const deps = (await import('../scripts/vault_signin.mjs')).defaultDeps();
  let chromium;
  try { ({ chromium } = (await import('node:module')).createRequire(`${deps}/package.json`)('playwright-core')); }
  catch { return t.skip('pinned packages not installed'); }
  let browser;
  try { browser = await chromium.launch({ channel: 'chrome', headless: true }); } catch { return t.skip('Chrome not available'); }
  try {
    const FAKE_CODE = '407193';
    const others = ['Nombre', 'Apellido', 'Correo', 'Ciudad', 'Pais'].map(name => `<input aria-label=${name}>`).join('');
    const page = await browser.newPage();
    let body = '';
    await page.route('https://site.example/form', route => route.fulfill({ contentType: 'text/html', body: `<!doctype html>${body}` }));
    const email = { waitForEmailCode: async () => ({ info: { kind: 'code' },
      fill: async target => { await target.fill(FAKE_CODE); return { filled: true, verified: false }; } }) };
    // A code field followed by exactly code-length minus one plain inputs, in a form and on a shallow page.
    for (const html of [`<form><input aria-label=Codigo>${others}</form>`,
      `<input aria-label=Codigo><footer>${others}</footer>`]) {
      body = html;
      await page.goto('https://site.example/form');
      const signIn = createSignIn({ endpoint: 'http://127.0.0.1:1', deps, connectBrowser: async () => browser,
        loadModules: () => ({ vault: {}, email, sms: {} }), pace: async () => {} });
      await signIn.emailCode({ tab_url: 'https://site.example/form', code_field: { name: 'Codigo' }, sent_seconds_ago: 5 });
      assert.equal(await page.getByLabel('Codigo').inputValue(), FAKE_CODE, html);
      for (const name of ['Nombre', 'Apellido', 'Correo', 'Ciudad', 'Pais'])
        assert.equal(await page.getByLabel(name).inputValue(), '', `${name} untouched: ${html}`);
    }
    // A username fill never segments, even into the first of a row of digit boxes.
    body = `<div>${Array.from({ length: 6 }, (_, i) => `<input aria-label="Box ${i + 1}" maxlength=1 style=width:2em>`).join('')}</div>`;
    await page.goto('https://site.example/form');
    const vault = { openVaultLogin: async () => ({ info: {},
      fillUsername: async target => { await target.fill('fakeus'); return { filled: true }; } }) };
    const signIn = createSignIn({ endpoint: 'http://127.0.0.1:1', deps, connectBrowser: async () => browser,
      loadModules: () => ({ vault, email: {}, sms: {} }), pace: async () => {} });
    await signIn.vaultSignIn({ tab_url: 'https://site.example/form', username_field: { name: 'Box 1' } });
    const values = await page.locator('input').evaluateAll(all => all.map(box => box.value));
    assert.deepEqual(values.slice(1), ['', '', '', '', ''], 'the other boxes stay empty');
  } finally { await browser.close(); }
});

test('clicks and sign-in fills through the proxy get several mouse moves first (real Chrome)', async t => {
  const deps = (await import('../scripts/vault_signin.mjs')).defaultDeps();
  let chromium;
  try { ({ chromium } = (await import('node:module')).createRequire(`${deps}/package.json`)('playwright-core')); }
  catch { return t.skip('pinned packages not installed'); }
  const chromePath = ['/opt/google/chrome/chrome', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'].find(existsSync);
  if (!chromePath) return t.skip('Chrome not available');
  const dir = mkdtempSync(`${tmpdir()}/agent-chrome-mouse-`);
  const socket = `${dir}/sock/broker.sock`;
  const broker = spawn(process.execPath, [fileURLToPath(new URL('../scripts/agent_chrome_broker.mjs', import.meta.url)),
    '--socket', socket, '--chrome', chromePath, '--', '--headless=new', `--user-data-dir=${dir}/profile`,
    '--no-first-run', '--no-default-browser-check'], { stdio: 'ignore' });
  let proxy, browser;
  try {
    for (let i = 0; i < 100 && !existsSync(socket); i++) await new Promise(resolve => setTimeout(resolve, 50));
    if (!existsSync(socket)) return t.skip('the broker did not start Chrome');
    proxy = await startProxy({ broker: socket, deps });
    browser = await chromium.connectOverCDP(proxy.endpoint, { timeout: 15000 });
    const page = await browser.contexts()[0].newPage();
    await page.route('https://bank.example/login', route => route.fulfill({ contentType: 'text/html', body: `<!doctype html>
      <body style="margin:0">
      <input type=password aria-label=Clave style="position:absolute;left:300px;top:200px;width:200px;height:30px">
      <button style="position:absolute;left:300px;top:300px;width:120px;height:40px">Ingresar</button>
      <a id=menu href="#" style="position:absolute;left:700px;top:500px;width:80px;height:20px">Menu</a>
      <script>
        window.events = [];
        for (const type of ['mousemove', 'mousedown', 'click', 'keydown'])
          document.addEventListener(type, event => events.push([type, event.clientX, event.clientY, event.isTrusted]));
      </script>` }));
    await page.goto('https://bank.example/login');
    // human_check keeps a challenge tab by its address: exactly this run's tab, not another run's at the same address.
    assert.deepEqual(await ownedTabsAt(socket, page.url(), proxy.ownership), [...proxy.ownership.owned]);
    assert.deepEqual(await ownedTabsAt(socket, page.url(), { has: () => false }), []);
    const signIn = createSignIn({ endpoint: proxy.endpoint, deps, connectBrowser: async () => browser,
      loadModules: () => ({ email: {}, sms: {}, vault: { openVaultLogin: async () => ({ info: {},
        fillPassword: async target => { await target.fill('fake-pw'); return { filled: true }; } }) } }) });
    const started = Date.now();
    const result = await signIn.vaultSignIn({ tab_url: 'https://bank.example/login', password_field: { name: 'Clave' } });
    assert.deepEqual(result.password, { filled: true });
    assert.ok(Date.now() - started >= 900, 'the first fill on a fresh page waits for the page to settle');
    await page.getByRole('button', { name: 'Ingresar' }).click();
    const events = await page.evaluate(() => window.events);
    assert.ok(events.every(([, , , trusted]) => trusted));
    const firstKey = events.findIndex(([type]) => type === 'keydown');
    const beforeTyping = events.slice(0, firstKey).filter(([type]) => type === 'mousemove');
    assert.ok(beforeTyping.length >= 4, `${beforeTyping.length} moves before typing`);
    const [, fx, fy] = beforeTyping.at(-1);
    assert.ok(fx >= 300 && fx <= 500 && fy >= 200 && fy <= 230, 'the pointer rests on the field before typing');
    const press = events.findIndex(([type]) => type === 'mousedown');
    const beforeClick = events.slice(firstKey, press).filter(([type]) => type === 'mousemove');
    assert.ok(beforeClick.length >= 4, `${beforeClick.length} moves before the click`);
    const [, cx, cy] = beforeClick.at(-1);
    assert.ok(cx >= 300 && cx <= 420 && cy >= 300 && cy <= 340, 'the last move lands on the button');
    assert.deepEqual(events[press].slice(1, 3), [cx, cy], 'the click is where the path ended');
    assert.equal(await page.locator('input').inputValue(), 'fake-pw');
    // hover() checks that its first mousemove hits the element; the path's first
    // point doesn't, so Playwright retries once, from on the element, and succeeds.
    const hoverStarted = Date.now();
    await page.locator('#menu').hover({ timeout: 5000 });
    assert.ok(await page.locator('#menu').evaluate(element => element.matches(':hover')));
    assert.ok(Date.now() - hoverStarted < 2000, `hover took ${Date.now() - hoverStarted} ms`);
  } finally {
    await browser?.close().catch(() => {});
    await proxy?.close();
    // SIGTERM: the broker closes Chrome and exits once Chrome has, so the profile is free.
    if (broker.exitCode === null) {
      const exited = new Promise(resolve => broker.once('exit', resolve));
      broker.kill('SIGTERM');
      const timer = setTimeout(() => broker.kill('SIGKILL'), 10000);
      await exited;
      clearTimeout(timer);
    }
    rmSync(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test('the unnamed password locator finds only the visible password input in an iframe (real Chrome)', async t => {
  const deps = (await import('../scripts/vault_signin.mjs')).defaultDeps();
  let chromium;
  try { ({ chromium } = (await import('node:module')).createRequire(`${deps}/package.json`)('playwright-core')); }
  catch { return t.skip('pinned packages not installed'); }
  let browser;
  try { browser = await chromium.launch({ channel: 'chrome', headless: true }); } catch { return t.skip('Chrome not available'); }
  try {
    const { UNNAMED_PASSWORD } = await import('../scripts/vault_signin.mjs');
    const page = await browser.newPage();
    await page.setContent(`<iframe srcdoc="<span>RUT</span><input aria-label=RUT><span>Contrase&ntilde;a</span><input type=password><input type=password style=display:none>"></iframe>`);
    for (let i = 0; i < 50 && page.frames().length < 2; i++) await page.waitForTimeout(20);
    const frame = page.frames()[1];
    await frame.waitForSelector('input[type=password]', { state: 'attached' });
    assert.equal(await frame.locator(UNNAMED_PASSWORD).count(), 1);
    assert.equal(await frame.getByRole('textbox', { name: 'Contraseña', exact: true }).count(), 0, 'the visual label gives no name');
    assert.equal(await page.mainFrame().locator(UNNAMED_PASSWORD).count(), 0, 'the locator stays inside its frame');
    // An empty <label> leaves a placeholder-only field with no name; it is found by its placeholder.
    const { findField } = await import('../scripts/vault_signin.mjs');
    await page.setContent('<label for=e></label><input id=e placeholder="RUT Empresa"><input placeholder="Clave" aria-label="Clave">');
    const main = page.mainFrame();
    assert.equal(await main.getByRole('textbox', { name: 'RUT Empresa', exact: true }).count(), 0);
    assert.equal(await findField(main, { role: 'textbox', name: 'RUT Empresa' }).count(), 1);
    assert.equal(await findField(main, { role: 'textbox', name: 'Clave' }).count(), 1, 'a field matching by name and placeholder counts once');
    assert.equal(await findField(main, { role: 'button', name: 'RUT Empresa' }).count(), 0, 'the role still has to match');
  } finally { await browser.close(); }
});

test('clickReaches hits the iframe through closed shadow roots and refuses covers (real Chrome)', async t => {
  const deps = (await import('../scripts/vault_signin.mjs')).defaultDeps();
  let chromium;
  try { ({ chromium } = (await import('node:module')).createRequire(`${deps}/package.json`)('playwright-core')); }
  catch { return t.skip('pinned packages not installed'); }
  let browser;
  try { browser = await chromium.launch({ channel: 'chrome', headless: true }); } catch { return t.skip('Chrome not available'); }
  try {
    const { clickReaches } = await import('../scripts/vault_signin.mjs');
    const page = await browser.newPage({ viewport: { width: 800, height: 600 } });
    const setup = async extra => {
      // setContent reuses the document's global scope, so keep declarations in a block.
      await page.setContent(`<div id=host></div>${extra}<script>{
        const root = document.getElementById('host').attachShadow({ mode: 'closed' });
        root.innerHTML = '<iframe srcdoc="<input type=checkbox>" style="position:absolute;left:50px;top:50px;width:300px;height:65px;border:0"></iframe>';
      }</script>`);
      for (let i = 0; i < 50 && page.frames().length < 2; i++) await page.waitForTimeout(20);
      return page.frames()[1].frameElement();
    };
    let element = await setup('');
    assert.equal(await element.evaluate(clickReaches, [74, 82]), 'ok');
    element = await setup('<div style="position:absolute;left:0;top:0;width:800px;height:600px"></div>');
    assert.equal(await element.evaluate(clickReaches, [74, 82]), 'covered');
    element = await setup('<style>#host{opacity:0}</style>');
    assert.equal(await element.evaluate(clickReaches, [74, 82]), 'hidden');
  } finally { await browser.close(); }
});

// Code boxes with no accessible name (account.ui.com, 2026-12-04) are passed
// as a snapshot ref. Refs exist only in Playwright MCP's own connection, so
// this drives the real MCP server through the relay, as a worker run does.
test('code fields and shown keys given by snapshot ref are resolved through Playwright MCP (real Chrome)', async t => {
  const deps = (await import('../scripts/vault_signin.mjs')).defaultDeps();
  let chromium;
  try { ({ chromium } = (await import('node:module')).createRequire(`${deps}/package.json`)('playwright-core')); }
  catch { return t.skip('pinned packages not installed'); }
  if (!chromium || !existsSync(`${deps}/node_modules/@playwright/mcp/cli.js`)) return t.skip('pinned packages not installed');
  const chromePath = ['/opt/google/chrome/chrome', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'].find(existsSync);
  if (!chromePath) return t.skip('Chrome not available');
  const { createServer } = await import('node:http');
  const { createInterface } = await import('node:readline');
  const dir = mkdtempSync(`${tmpdir()}/agent-chrome-ref-`);
  const socket = `${dir}/sock/broker.sock`;
  const broker = spawn(process.execPath, [fileURLToPath(new URL('../scripts/agent_chrome_broker.mjs', import.meta.url)),
    '--socket', socket, '--chrome', chromePath, '--', '--headless=new', `--user-data-dir=${dir}/profile`,
    '--no-first-run', '--no-default-browser-check'], { stdio: 'ignore' });
  const FAKE_CODE = '407193';
  const FAKE_KEY = 'EAAfakeAppSecret8c1d2e3f4a5b';
  // Six boxes with no names that move focus on, like account.ui.com's MFA page.
  const sixBoxes = `<h1>Enter the code</h1><div class=otp>${'<input maxlength=1 inputmode=numeric style=width:2em>'.repeat(6)}</div>
    <button>Verify</button><script>{
      const all = [...document.querySelectorAll('.otp input')];
      all.forEach((box, i) => box.addEventListener('input', () => { if (box.value && all[i + 1]) all[i + 1].focus(); }));
    }</script>`;
  const pages = {
    '/six': sixBoxes,
    // A key masked until Show, in an input and in a code element.
    '/key': `<label for=k>App secret</label><input id=k type=password value=xxxxxxxx readonly><button onclick="k.value='${FAKE_KEY}';k.type='text'">Show</button>
      <p>Token <code id=c>********</code></p><button onclick="setTimeout(() => c.textContent='${FAKE_KEY}2', 500)">Show token</button>
      <h2>Your token</h2><button onclick="setTimeout(() => document.body.insertAdjacentHTML('beforeend', '<input aria-label=&quot;New token&quot; value=${FAKE_KEY}3>'), 7000)">Generate</button>`,
    // Keys only a Copy button hands over: writeText after a fetch, and a temporary
    // textarea with execCommand('copy'). real counts writes to the system clipboard.
    '/copy': `<code>APP_USR-****</code><button id=a>Copy key</button><button id=b>Copy token</button><button>Copy nothing</button><script>
      window.real = 0;
      for (const name of ['writeText', 'write']) { const original = Clipboard.prototype[name]; Clipboard.prototype[name] = function (...args) { real++; return original.apply(this, args); }; }
      addEventListener('copy', event => { if (!event.defaultPrevented) real++; });
      a.onclick = () => fetch('/').then(() => navigator.clipboard.writeText('${FAKE_KEY}4'));
      b.onclick = () => { const box = document.createElement('textarea'); box.value = '${FAKE_KEY}5'; document.body.append(box); box.select(); document.execCommand('copy'); box.remove(); alert('Copied'); };
    </script>`,
    '/confirm': `<button onclick="document.title = confirm('Sure?') ? 'yes' : 'no'">Enrol</button>`,
    '/one': '<p>Code</p><input inputmode=numeric autocomplete=one-time-code><input aria-label=Other><button>Go</button>',
    // Asks for a passkey on load, like Facebook's two-factor page.
    '/passkey': `<p id=out>waiting</p><script>navigator.credentials.get({ publicKey: { challenge: new Uint8Array(32), timeout: 60000 } })
      .then(() => 'passkey used', error => error.name).then(text => { out.textContent = 'passkey: ' + text; });</script>`,
  };
  const server = createServer((request, response) => {
    const path = request.url.split('?')[0];
    response.setHeader('content-type', 'text/html');
    response.end(path === '/framed' ? `<!doctype html><p>Sign in</p><iframe src="http://localhost:${server.address().port}/six" width=500 height=200></iframe>`
      : `<!doctype html>${pages[path] ?? ''}`);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${server.address().port}`;
  let proxy, child, signIn, checker;
  try {
    for (let i = 0; i < 100 && !existsSync(socket); i++) await new Promise(resolve => setTimeout(resolve, 50));
    if (!existsSync(socket)) return t.skip('the broker did not start Chrome');
    proxy = await startProxy({ broker: socket, deps });
    const launch = playwrightCommand({ deps, outputDir: `${dir}/out`, endpoint: proxy.endpoint });
    child = spawn(process.execPath, launch.args, { cwd: dir, env: launch.env, stdio: ['pipe', 'pipe', 'ignore'] });
    const registered = [], sites = [];
    let emailCalls = 0;
    const email = { waitForEmailCode: async options => {
      emailCalls++;
      sites.push(await options.site.url());
      return { info: { kind: 'code' }, fill: async target => { await target.fill(FAKE_CODE); return { filled: true, verified: false }; } };
    } };
    // The real vault-save helper with a fake op. The test pages are plain http,
    // and the helper saves only from HTTPS pages, so its tab reports https.
    const { saveSecretFromPage } = await import('../../delegate-work/scripts/vault-save.mjs');
    writeFileSync(`${dir}/token`, 'fake-token\n', { mode: 0o600 });
    const saved = [];
    const runOp = async (file, argv, config, input) => {
      if (argv[1] === 'create') saved.push({ id: 'c'.repeat(26), ...JSON.parse(input) });
      return JSON.stringify(argv[1] === 'list' ? [] : saved.at(-1));
    };
    const save = { saveSecretFromPage: (tab, locator, options, helperDeps) => saveSecretFromPage(
      { url: async () => (await tab.url()).replace(/^http:/, 'https:') }, locator, options, { ...helperDeps, tokenFile: `${dir}/token`, runOp }) };
    const redactor = createRedactor();
    let relay;
    signIn = createSignIn({ endpoint: proxy.endpoint, deps, register: value => { registered.push(value); redactor.add(value); },
      loadModules: () => ({ vault: {}, email, sms: {}, save }), pace: async () => {}, resolveRef: (ref, key) => relay.resolveRef(ref, key) });
    const waiting = new Map();
    relay = createRelay({ mode: 'interactive', redactor, signIn,
      write: message => { waiting.get(message.id)?.(message); waiting.delete(message.id); },
      toChild: message => child.stdin.write(JSON.stringify(message) + '\n') });
    createInterface({ input: child.stdout, crlfDelay: Infinity }).on('line', relay.fromChild);
    let nextId = 1;
    const request = (method, params) => new Promise(resolve => {
      const id = nextId++;
      waiting.set(id, resolve);
      relay.fromClient({ jsonrpc: '2.0', id, method, params });
    });
    const tool = async (name, args = {}) => (await request('tools/call', { name, arguments: args })).result;
    const signInTool = async (name, args) => JSON.parse((await tool(name, args)).content[0].text);
    const snapshot = async () => (await tool('browser_snapshot')).content.map(item => item.text ?? '').join('\n');
    const refOf = (text, pattern) => text.match(pattern)?.[1];
    let text;
    await request('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'test', version: '0' } });
    relay.fromClient({ jsonrpc: '2.0', method: 'notifications/initialized' });
    // The test's own connection reads the page; the worker can't evaluate code.
    checker = await chromium.connectOverCDP(proxy.endpoint, { timeout: 15000 });
    for (const context of checker.contexts()) context.on('dialog', () => {}); // or it would dismiss them itself
    const tabAt = url => checker.contexts().flatMap(context => context.pages()).find(page => page.url() === url);
    const valuesAt = (url, selector, frameUrl) => {
      const tab = tabAt(url);
      const frame = frameUrl ? tab.frames().find(item => item.url() === frameUrl) : tab.mainFrame();
      return frame.locator(selector).evaluateAll(all => all.map(input => input.value));
    };

    // A key revealed by Show: located by role and name (input) or by a ref
    // taken before Show (code), saved, and registered before the tool returns.
    await tool('browser_navigate', { url: `${base}/key` });
    text = await snapshot();
    assert.doesNotMatch(text, /EAAfake/, 'nothing shown before Show');
    const code = refOf(text, /- code \[ref=(e\d+)\]/);
    await tool('browser_click', { target: refOf(text, /- button "Show" \[ref=(e\d+)\]/), element: 'Show' });
    const keyResult = await signInTool('vault_save_secret', { tab_url: `${base}/key`, field: { name: 'App secret' }, title: 'Meta app secret' });
    assert.deepEqual(keyResult, { itemId: 'c'.repeat(26), title: 'Meta app secret', field: 'credential', length: FAKE_KEY.length });
    assert.deepEqual(registered, [FAKE_KEY], 'registered by the time the tool returned');
    assert.equal(saved[0].fields[0].value, FAKE_KEY);
    await tool('browser_click', { target: refOf(text, /- button "Show token" \[ref=(e\d+)\]/), element: 'Show token' });
    const tokenResult = await signInTool('vault_save_secret', { tab_url: `${base}/key`, field: { ref: code }, title: 'Meta token', field_label: 'token' });
    assert.equal(tokenResult.length, FAKE_KEY.length + 1, JSON.stringify(tokenResult));
    assert.equal(saved[1].fields[0].value, `${FAKE_KEY}2`);
    assert.equal(registered.at(-1), `${FAKE_KEY}2`);
    // A heading picked by mistake is refused, not saved.
    const heading = await signInTool('vault_save_secret', { tab_url: `${base}/key`, field: { role: 'heading', name: 'Your token' }, title: 'Wrong pick' });
    assert.equal(heading.error, 'looks_like_label', JSON.stringify(heading));
    assert.equal(saved.length, 2, 'nothing saved for the heading');
    // A generated key whose box appears seconds after the click is waited for, not snapshotted.
    await tool('browser_click', { target: refOf(text, /- button "Generate" \[ref=(e\d+)\]/), element: 'Generate' });
    const generated = await signInTool('vault_save_secret', { tab_url: `${base}/key`, field: { name: 'New token' }, title: 'Generated token' });
    assert.equal(generated.length, FAKE_KEY.length + 1, JSON.stringify(generated));
    assert.equal(registered.at(-1), `${FAKE_KEY}3`);
    assert.equal((await valuesAt(`${base}/key`, '#k'))[0], FAKE_KEY, 'both keys still showing on the page');
    assert.doesNotMatch(await snapshot(), /EAAfake/, 'later snapshots never show the keys');
    assert.match((await tool('browser_take_screenshot')).content[0].text, /Screenshots are disabled/);
    // A field that is not on the page reads nothing and says not to snapshot while the key shows.
    const missingKey = await signInTool('vault_save_secret', { tab_url: `${base}/key`, field: { name: 'Nope' }, title: 'Other' });
    assert.equal(missingKey.error, 'no_field', JSON.stringify(missingKey));
    assert.match(missingKey.message, /Hide control/);
    await tool('browser_navigate', { url: `${base}/copy` });
    for (const [name, value] of [['Copy key', `${FAKE_KEY}4`], ['Copy token', `${FAKE_KEY}5`]]) {
      const copied = await signInTool('vault_save_secret', { tab_url: `${base}/copy`, copy_button: { name }, title: name });
      assert.equal(copied.length, value.length, JSON.stringify(copied));
      assert.equal(saved.at(-1).fields[0].value, value);
      assert.equal(registered.at(-1), value);
    }
    const nothing = await signInTool('vault_save_secret', { tab_url: `${base}/copy`, copy_button: { name: 'Copy nothing' }, title: 'Nothing' });
    assert.equal(nothing.error, 'nothing_copied', JSON.stringify(nothing));
    assert.equal(saved.length, 5, 'nothing saved when nothing was copied');
    assert.equal(await tabAt(`${base}/copy`).evaluate(() => window.real), 0, 'the system clipboard was never written');
    registered.length = 0;
    // The sign-in connection is open by now: a confirm still waits for the worker's answer. (The alert in /copy, during a tool, was closed.)
    await tool('browser_navigate', { url: `${base}/confirm` });
    text = await snapshot();
    await tool('browser_click', { target: refOf(text, /- button "Enrol" \[ref=((?:f\d+)?e\d+)\]/), element: 'Enrol' });
    await new Promise(resolve => setTimeout(resolve, 300));
    await tool('browser_handle_dialog', { accept: true });
    assert.equal(await tabAt(`${base}/confirm`).title(), 'yes');

    // Six unnamed boxes: a ref to the first fills all six, registered first.
    await tool('browser_navigate', { url: `${base}/six` });
    text = await snapshot();
    const first = refOf(text, /- textbox \[ref=((?:f\d+)?e\d+)\]/);
    assert.ok(first, `a textbox ref in the snapshot:\n${text}`);
    const sixResult = await signInTool('email_code', { tab_url: `${base}/six`, code_field: { ref: first }, sent_seconds_ago: 5 });
    assert.deepEqual(sixResult.code, { filled: true, verified: false }, JSON.stringify(sixResult));
    assert.equal(registered[0], FAKE_CODE, 'registered before typing');
    assert.equal(sites.at(-1), `${base}/six`, 'matched for the page that holds the boxes');
    assert.equal((await valuesAt(`${base}/six`, '.otp input')).join(''), FAKE_CODE, 'one digit in each of the six boxes');
    assert.doesNotMatch(await snapshot(), new RegExp(FAKE_CODE), 'later snapshots never show the code');

    // One unnamed input beside a named one: the whole code goes into the ref's box only.
    await tool('browser_navigate', { url: `${base}/one` });
    text = await snapshot();
    const single = refOf(text, /- textbox \[ref=((?:f\d+)?e\d+)\]/);
    assert.ok(single, `an unnamed textbox ref in the snapshot:\n${text}`);
    const oneResult = await signInTool('email_code', { tab_url: `${base}/one`, code_field: { ref: single }, sent_seconds_ago: 5 });
    assert.deepEqual(oneResult.code, { filled: true, verified: false }, JSON.stringify(oneResult));
    assert.deepEqual(await valuesAt(`${base}/one`, 'input'), [FAKE_CODE, ''], 'the code in the ref box, the other field untouched');

    // A ref to a button is not a text field; nothing is fetched.
    const button = refOf(text, /- button "Go" \[ref=((?:f\d+)?e\d+)\]/);
    const calls = emailCalls;
    const bad = await signInTool('email_code', { tab_url: `${base}/one`, code_field: { ref: button }, sent_seconds_ago: 5 });
    assert.equal(bad.error, 'bad_target', JSON.stringify(bad));
    assert.equal(emailCalls, calls, 'no email was waited for');

    // Unknown refs and refs from before a reload give no_field, asking for a fresh snapshot.
    for (const ref of ['e999', 'f999e3']) {
      const missing = await signInTool('email_code', { tab_url: `${base}/one`, code_field: { ref }, sent_seconds_ago: 5 });
      assert.equal(missing.error, 'no_field', `${ref}: ${JSON.stringify(missing)}`);
      assert.match(missing.message, /fresh snapshot/);
    }
    await tool('browser_navigate', { url: `${base}/one?again` });
    const stale = await signInTool('email_code', { tab_url: `${base}/one?again`, code_field: { ref: single }, sent_seconds_ago: 5 });
    assert.equal(stale.error, 'no_field', JSON.stringify(stale));
    assert.equal(emailCalls, calls, 'no email was waited for');
    for (const code_field of [{ ref: 'button' }, { ref: first, name: 'Code' }, { ref: 12 }]) {
      const malformed = await signInTool('email_code', { tab_url: `${base}/one?again`, code_field, sent_seconds_ago: 5 });
      assert.equal(malformed.error, 'bad_target', JSON.stringify(code_field));
    }
    // vault_sign_in fields stay on role/name.
    const vaultRef = await signInTool('vault_sign_in', { tab_url: `${base}/one?again`, username_field: { ref: single } });
    assert.equal(vaultRef.error, 'bad_target');

    // Boxes in a cross-origin iframe (the page itself has no textbox): an
    // f-prefixed ref, matched for the iframe's own address.
    await tool('browser_navigate', { url: `${base}/framed` });
    for (let i = 0; i < 40 && !/- textbox \[ref=f\d+e\d+\]/.test(text = await snapshot()); i++) await new Promise(resolve => setTimeout(resolve, 100));
    const framed = refOf(text, /- textbox \[ref=(f\d+e\d+)\]/);
    assert.ok(framed, `a frame ref in the snapshot:\n${text}`);
    const frameResult = await signInTool('email_code', { tab_url: `${base}/framed`, code_field: { ref: framed }, sent_seconds_ago: 5 });
    assert.deepEqual(frameResult.code, { filled: true, verified: false }, JSON.stringify(frameResult));
    assert.equal(sites.at(-1), `http://localhost:${server.address().port}/six`, 'matched and released for the iframe');
    assert.equal((await valuesAt(`${base}/framed`, '.otp input', `http://localhost:${server.address().port}/six`)).join(''), FAKE_CODE);

    // Passkey requests are refused at once, so Chrome's passkey window never opens.
    await tool('browser_navigate', { url: `http://localhost:${server.address().port}/passkey` });
    for (let i = 0; i < 30 && !/passkey: /.test(text = await snapshot()); i++) await new Promise(resolve => setTimeout(resolve, 100));
    assert.match(text, /passkey: NotAllowedError/);
  } finally {
    await checker?.close().catch(() => {});
    child?.kill('SIGKILL');
    await signIn?.close();
    await proxy?.close();
    // SIGTERM: the broker closes Chrome and exits once Chrome has, so the profile is free.
    if (broker.exitCode === null) {
      const exited = new Promise(resolve => broker.once('exit', resolve));
      broker.kill('SIGTERM');
      const timer = setTimeout(() => broker.kill('SIGKILL'), 10000);
      await exited;
      clearTimeout(timer);
    }
    server.close();
    rmSync(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test('screenshots in the private output folder are copied to the run folder before it is deleted', t => {
  const out = mkdtempSync(`${tmpdir()}/pw-out-`), run = mkdtempSync(`${tmpdir()}/pw-run-`);
  t.after(() => { rmSync(out, { recursive: true, force: true }); rmSync(run, { recursive: true, force: true }); });
  mkdirSync(`${out}/nested`);
  writeFileSync(`${out}/page-2026.png`, 'png');
  writeFileSync(`${out}/nested/detail.jpeg`, 'jpeg');
  writeFileSync(`${out}/console.log`, 'page console, unredacted');
  keepScreenshots(out, run);
  assert.deepEqual(readdirSync(`${run}/screenshots`).sort(), ['detail.jpeg', 'page-2026.png']);
  assert.equal(readFileSync(`${run}/screenshots/page-2026.png`, 'utf8'), 'png');
  const empty = mkdtempSync(`${tmpdir()}/pw-run-`);
  t.after(() => rmSync(empty, { recursive: true, force: true }));
  keepScreenshots(`${out}/missing`, empty);
  assert.equal(existsSync(`${empty}/screenshots`), false);
});

test('human_check reports an image or puzzle test as a challenge and keeps its tab for a person', async () => {
  const page = challengePage({ puzzleOnClick: true });
  const kept = [];
  const signIn = p => createSignIn({ endpoint: 'x', deps: '/x', checkWaitMs: 30, keep: async url => kept.push(url),
    connectBrowser: async () => ({ isConnected: () => true, contexts: () => [{ pages: () => [p] }] }) });
  const result = await signIn(page).humanCheck({});
  assert.equal(result.challenge, 'recaptcha-challenge');
  assert.equal(result.solved, false);
  assert.match(result.message, /Only a person may solve it.*stays open/);
  assert.equal(page.clicks.length, 1);
  assert.deepEqual(kept, ['https://site.example/login']);
  // An image test with no checkbox (an invisible reCAPTCHA's) is kept too, without a click.
  const bare = challengePage({ widget: false, puzzle: true });
  assert.equal((await signIn(bare).humanCheck({})).challenge, 'recaptcha-challenge');
  assert.equal(bare.clicks.length, 0);
  assert.deepEqual(await signIn(bare).keepTab({}), { kept: true });
  assert.equal(kept.length, 3);
  assert.doesNotMatch((await fastSignIn(challengePage({ puzzle: true })).humanCheck({})).message, /stays open/);
});
