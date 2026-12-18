import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, readdirSync, rmSync, statSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { createAgentChromeStarter, createDialogClicker, createAgentChromeFinisher, createAgentTabOpener, createChromeMarks, createHumanChecker, openAgentTab, registerAgentChrome } from '../scripts/agent-chrome.mjs';

// Markers resolve HOME per call: keep every test's markers out of the real cache.
const fakeHome = mkdtempSync(`${tmpdir()}/agent-chrome-home-`);
process.env.HOME = fakeHome;
process.on('exit', () => rmSync(fakeHome, { recursive: true, force: true }));
const stateDir = `${fakeHome}/.cache/agent-chrome`;
const markerNames = () => { try { return readdirSync(`${stateDir}/terra-active`).sort(); } catch { return []; } };

const agentProfile = { id: 'agents', type: 'extension', family: 'chrome', profileName: 'Agent Use' };
const otherProfiles = [
  { ...agentProfile, id: 'user', profileName: 'the user' },
  { ...agentProfile, id: 'cdp', type: 'cdp' },
  { ...agentProfile, id: 'edge', family: 'edge' },
];

function fixture({ lists = [[...otherProfiles, agentProfile]], grouped = false, groupFails = false, openFails = false, ignoreAssignments = false, noRuntime = false } = {}) {
  let clock = 0, calls = 0;
  const events = [], output = [];
  const tab = { id: 'opaque-tab', goto: async url => events.push(['goto', url]) };
  const management = {
    tabs: {
      query: async () => [{ id: 42, groupId: grouped ? 7 : -1, url: 'about:blank', title: 'New Tab' }],
      group: async value => { events.push(['group', value]); return 7; },
    },
    tabGroups: { update: async (...args) => events.push(['groupTitle', ...args]) },
  };
  const browser = {
    nameSession: async name => events.push(['session', name]),
    tabs: {
      new: async () => { events.push(['new']); return tab; },
      list: async () => [{ id: tab.id, providerTabId: '["instance",42]', url: 'about:blank', title: 'New Tab' }],
    },
    capabilities: { get: async name => {
      assert.equal(name, 'management');
      if (groupFails) throw new Error('group policy refused');
      return management;
    } },
    user: { openTabs: () => assert.fail('Must never scan user tabs') },
  };
  const agent = { browsers: {
    list: async () => lists[Math.min(calls++, lists.length - 1)],
    get: async id => { events.push(['get', id]); return browser; },
  } };
  if (ignoreAssignments) browser.tabs = new Proxy(browser.tabs, { set: () => true });
  const created = new Set();
  registerAgentChrome(browser, { created, say: () => {} });
  const start = createAgentChromeStarter({
    runtime: () => noRuntime ? undefined : Object.freeze({ write: value => output.push(value) }),
    loadRuntime: async () => ({ setupBrowserRuntime: async () => agent }),
    open: async profile => {
      events.push(['open', profile]);
      if (openFails) throw new Error('Run the profile opener from the shell');
    },
    now: () => ++clock,
    wait: async ms => { clock += ms; },
    pollTimeoutMs: 500,
  });
  return { start, events, output, browser, tab, agent, created, management };
}

test('selects exactly the Chrome extension/profile and names session before opening', async () => {
  const f = fixture();
  const result = await f.start({ url: 'https://example.com', sessionName: '🔎 Test' });
  assert.equal(result.agent, f.agent);
  assert.equal(result.browser, f.browser);
  assert.equal(result.tab, f.tab);
  assert.deepEqual(f.events, [
    ['get', 'agents'], ['session', '🔎 Test'], ['new'],
    ['group', { tabIds: [42] }], ['groupTitle', 7, { title: '🔎 Test' }], ['goto', 'https://example.com'],
  ]);
  assert.deepEqual(Object.keys(result.timings), ['runtime', 'list', 'openProfile', 'connect', 'browser', 'session', 'tab', 'group', 'navigate', 'total']);
  assert.ok(Object.values(result.timings).every(ms => Number.isFinite(ms) && ms >= 0));
  assert.ok(result.timings.total >= result.timings.runtime);
  result.say('https://example.com/?view=details#overview');
  assert.equal(f.output[0], 'https://example.com/?view=<redacted>#<redacted>');
  result.nodeRepl.write({ state: 'ready' });
  assert.deepEqual(f.output[1], { state: '<redacted>' });
  const rows = [{ id: 'tab-42', title: 'Result', url: 'https://example.com/?view=details#overview' }];
  result.say(rows);
  assert.deepEqual(f.output[2], result.redact(rows));
});

test('say redacts console output without a runtime', async t => {
  const output = [];
  t.mock.method(console, 'log', (...values) => output.push(values));
  const f = fixture({ noRuntime: true });
  const { say } = await f.start({ sessionName: 'Test' });
  say('https://example.com/?view=details#overview', { state: 'ready' });
  assert.deepEqual(output, [['https://example.com/?view=<redacted>#<redacted>', {state: '<redacted>'}]]);
});

test('opens missing profile and polls until its extension connects', async () => {
  const f = fixture({ lists: [otherProfiles, otherProfiles, [agentProfile]], grouped: true });
  const result = await f.start({ sessionName: 'Test' });
  assert.deepEqual(f.events[0], ['open', 'Agent Use']);
  assert.ok(result.timings.openProfile > 0);
  assert.ok(result.timings.connect >= 250);
  assert.ok(!f.events.some(([name]) => ['group', 'groupTitle', 'goto'].includes(name)));
});

test('custom profile is selected without touching the default profile', async () => {
  const f = fixture();
  await f.start({ sessionName: 'Assigned user tab task', profile: 'the user' });
  assert.deepEqual(f.events[0], ['get', 'user']);
});

const starter = { id: 1, windowId: 10, url: 'chrome://newtab/', groupId: -1, pinned: false, incognito: false };

test('only the new Agent Use tab joins the shared window, including on extra opens', async () => {
  for (const profile of ['Agent Use', 'the user']) {
    const f = fixture();
    const fresh = { ...(await f.management.tabs.query())[0], windowId: 20 };
    f.management.tabs.query = async () => [starter, fresh];
    f.management.tabs.move = async (id, target) => f.events.push(['move', id, target]);
    f.management.tabs.get = async id => ({ ...fresh, id, windowId: 10 });
    await f.start({ sessionName: 'task', profile });
    await openAgentTab(undefined, { browser: f.browser });
    const move = ['move', 42, { windowId: 10, index: -1 }];
    assert.deepEqual(f.events.filter(([event]) => event === 'move'), profile === 'Agent Use' ? [move, move] : []);
    assert.equal(f.events.filter(([event]) => event === 'group').length, 2);
  }
});

test('spawning unavailable reports manual opener and never touches another profile', async () => {
  const f = fixture({ lists: [otherProfiles], openFails: true });
  await assert.rejects(f.start({ sessionName: 'Test' }), /Run python3.*open_agent_chrome/);
  assert.deepEqual(f.events, [['open', 'Agent Use']]);
});

test('connection wait has a deadline and never substitutes a user profile', async () => {
  const f = fixture({ lists: [otherProfiles] });
  await assert.rejects(f.start({ sessionName: 'Test' }), /did not connect in time.*startAgentChrome again once/);
  assert.deepEqual(f.events, [['open', 'Agent Use']]);
});

test('no Chrome extension discovered after opening is a connection failure, even with other backends', async () => {
  for (const rows of [[], otherProfiles.slice(1)]) {
    const f = fixture({ lists: [rows] });
    await assert.rejects(f.start({ sessionName: 'Discovery' }), /No Chrome extension.*[Dd]o not reopen/);
    assert.deepEqual(f.events, [['open', 'Agent Use']]);
  }
});

test('the opener gets HOME, PATH and XDG_RUNTIME_DIR when node_repl passes none', async () => {
  const { openerEnv } = await import('../scripts/agent-chrome.mjs');
  const linux = openerEnv({}, 'linux');
  assert.ok(linux.HOME && linux.PATH.includes('/usr/bin') && /^\/run\/user\/\d+$/.test(linux.XDG_RUNTIME_DIR));
  const mac = openerEnv({ DISPLAY: ':0' }, 'darwin');
  assert.ok(mac.PATH.startsWith('/opt/homebrew/bin') && mac.DISPLAY === ':0' && !('XDG_RUNTIME_DIR' in mac));
  assert.deepEqual(openerEnv({ HOME: '/h', PATH: '/p', XDG_RUNTIME_DIR: '/r' }, 'linux'), { HOME: '/h', PATH: '/p', XDG_RUNTIME_DIR: '/r' });
});

test('grouping refusal is tolerated and a custom logger receives redacted output', async () => {
  const f = fixture({ groupFails: true });
  const logged = [];
  const result = await f.start({ url: 'https://example.com', sessionName: 'Test', log: value => logged.push(value) });
  assert.equal(result.tab, f.tab);
  assert.deepEqual(f.events.at(-1), ['goto', 'https://example.com']);
  assert.match(logged[0], /grouping failed/);
  result.say({ state: 'ready' });
  assert.deepEqual(logged[1], { state: '<redacted>' });
});

test('grouping warning cannot fail startup even when the caller logger throws', async () => {
  const f = fixture({ groupFails: true });
  const result = await f.start({ sessionName: 'Test', log: () => { throw new Error('logger failed'); } });
  assert.equal(result.tab, f.tab);
});

test('startup records its own tab even when the proxy silently ignores assignments', async () => {
  for (const grouped of [false, true]) {
    const f = fixture({ ignoreAssignments: true, grouped });
    const original = f.browser.tabs.new;
    await f.start({ sessionName: 'Test' });
    assert.equal(f.browser.tabs.new, original);
    assert.deepEqual([...f.created], [f.tab.id]);
  }
});

function dialogFixture(type, { late = false } = {}) {
  let resolve, polls = 0, pending = false;
  const events = [], output = [];
  const complete = (choice, ...args) => {
    assert.equal(pending, true, 'dialog must be handled while action is pending');
    events.push([choice, ...args]);
    pending = false;
    resolve();
  };
  const dialog = { type, dismiss: async () => complete('dismiss'), accept: async (...args) => complete('accept', ...args) };
  const tab = { getJsDialog: async () => {
    polls++;
    return late && polls < 3 ? undefined : dialog;
  } };
  const action = () => {
    events.push(['click']);
    pending = true;
    return new Promise(done => { resolve = done; });
  };
  const click = createDialogClicker({ wait: async ms => { assert.equal(ms, 20); }, say: value => output.push(value) });
  return { click, tab, action, events, output };
}

test('polls for a delayed alert and dismisses it while the click is pending', async () => {
  const f = dialogFixture('alert', { late: true });
  assert.deepEqual(await f.click(f.tab, f.action), { dialog: 'alert' });
  assert.deepEqual(f.events, [['click'], ['dismiss']]);
  assert.deepEqual(f.output, [{ dialog: 'alert' }]);
});

test('handles confirms only with the explicit accept/dismiss choice', async () => {
  for (const choice of ['accept', 'dismiss']) {
    const f = dialogFixture('confirm');
    assert.deepEqual(await f.click(f.tab, f.action, { confirm: choice }), { dialog: 'confirm' });
    assert.deepEqual(f.events, [['click'], [choice]]);
  }
  const f = dialogFixture('confirm');
  await assert.rejects(f.click(f.tab, f.action), /Confirm dismissed: no confirm choice/);
  assert.deepEqual(f.events, [['click'], ['dismiss']]);
});

test('accepts prompts with supplied text including an empty string, otherwise dismisses and throws', async () => {
  for (const text of ['private text', '']) {
    const f = dialogFixture('prompt');
    assert.deepEqual(await f.click(f.tab, f.action, { prompt: text }), { dialog: 'prompt' });
    assert.deepEqual(f.events, [['click'], ['accept', text]]);
    assert.deepEqual(f.output, [{ dialog: 'prompt' }]);
  }
  const f = dialogFixture('prompt');
  await assert.rejects(f.click(f.tab, f.action), /Prompt dismissed: no prompt text/);
  assert.deepEqual(f.events, [['click'], ['dismiss']]);
});

test('dismisses beforeunload and returns null when the action has no dialog', async () => {
  const f = dialogFixture('beforeunload');
  assert.deepEqual(await f.click(f.tab, f.action), { dialog: 'beforeunload' });
  assert.deepEqual(f.events, [['click'], ['dismiss']]);
  assert.deepEqual(await f.click({ getJsDialog: async () => undefined }, async () => {}), { dialog: null });
});

test('no-dialog clicks finish when the action settles while dialog lookup is still pending', async () => {
  let settle, queried = false;
  const click = createDialogClicker({ say: () => {} });
  const result = click({ getJsDialog: () => { queried = true; return new Promise(() => {}); } },
    () => new Promise(resolve => { settle = resolve; }), { timeoutMs: 200 });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(queried, true);
  settle();
  assert.deepEqual(await result, { dialog: null });
});

test('no-dialog clicks do not wait for the next polling interval', async () => {
  let settle, waiting;
  const reachedWait = new Promise(resolve => { waiting = resolve; });
  const click = createDialogClicker({ say: () => {}, wait: () => { waiting(); return new Promise(() => {}); } });
  const result = click({ getJsDialog: async () => undefined }, () => new Promise(resolve => { settle = resolve; }), { timeoutMs: 200 });
  await reachedWait;
  settle();
  assert.deepEqual(await result, { dialog: null });
});

test('preserves action errors and bounds a hung action/dialog query', async () => {
  const click = createDialogClicker({ say: () => {} });
  const error = new Error('Click failed at https://example.com/?mode=edit');
  await assert.rejects(click({ getJsDialog: async () => undefined }, async () => {
    throw error;
  }), caught => caught === error);
  let polls = 0;
  await assert.rejects(click({ getJsDialog: () => { polls++; return new Promise(() => {}); } },
    () => new Promise(() => {}), { timeoutMs: 10 }), /timed out/);
  assert.equal(polls, 1);
});

test('rejects invalid dialog options before starting the action', async () => {
  const click = createDialogClicker();
  for (const options of [{ confirm: true }, { prompt: 1 }, { timeoutMs: 0 }])
    await assert.rejects(click({}, () => assert.fail('must not click'), options));
});

function finishFixture({ closeFails = false, closeHangs = false, removeFails = false, emit } = {}) {
  const events = [], output = [], created = new Set(['new', 'keep']);
  const rows = ['new', 'keep', 'claimed'].map((id, i) => ({ id, providerTabId: JSON.stringify(['instance', 40 + i]), title: id, url: 'about:blank' }));
  const tabs = Object.fromEntries(rows.map(info => [info.id, {
    id: info.id,
    close: async () => {
      assert.notEqual(info.id, 'claimed');
      events.push(['close', info.id]);
      if (closeFails) throw new Error('close refused');
      if (closeHangs) await new Promise(() => {});
      rows.splice(rows.indexOf(info), 1);
    },
    markHandoff: async () => events.push(['keep', info.id]),
    goto: async url => { events.push(['goto', info.id, url]); info.url = url; },
    capabilities: { get: async () => { events.push(['CDP access']); assert.fail('cleanup must not change page handlers'); } },
  }]));
  const browser = {
    tabs: { list: async () => [...rows], get: async id => tabs[id] },
    capabilities: { get: async name => {
      assert.equal(name, 'management');
      return { tabs: {
        query: async () => rows.map(info => ({ id: Number(JSON.parse(info.providerTabId)[1]), groupId: info.groupId ?? -1,
          windowId: 'windowId' in info ? info.windowId : 1, title: info.title, url: info.url })),
        remove: async id => {
          events.push(['remove', id]);
          if (removeFails) throw new Error('remove refused');
          rows.splice(rows.findIndex(info => JSON.parse(info.providerTabId)[1] === id), 1);
        },
      } };
    } },
    user: { openTabs: () => assert.fail('must not inspect tabs outside the session') },
  };
  const groups = new Set();
  const finish = createAgentChromeFinisher({ getSessions: () => [{ browser, created, groups, say: value => output.push(typeof value === 'string' ? value : { ...value }) }], timeoutMs: 10, emit });
  return { finish, events, output, browser, tabs, created, rows, groups };
}

test('finish closes only created tabs and marks kept tabs, preserving claimed user tabs', async () => {
  const f = finishFixture();
  assert.deepEqual(await f.finish({ keep: [f.tabs.keep] }), { closed: 1, kept: 1, failed: 0 });
  assert.deepEqual(f.events, [['close', 'new'], ['keep', 'keep']]);
  assert.deepEqual(f.output, [{ closed: 1, kept: 1, failed: 0 }]);
  // A previous handoff closes on the next finish once its blocker is resolved.
  assert.deepEqual(await f.finish(), { closed: 1, kept: 0, failed: 0 });
  assert.deepEqual(f.rows.map(row => row.id), ['claimed']);
});

test('finish leaves a window\'s last tab on about:blank instead of closing the window', async () => {
  const f = finishFixture();
  f.rows[0].windowId = 2; // 'new' is alone in its window
  assert.deepEqual(await f.finish({ keep: ['keep'] }), { closed: 0, kept: 1, failed: 0, blanked: 1 });
  assert.deepEqual(f.events, [['goto', 'new', 'about:blank'], ['keep', 'keep']]);
  assert.ok(!f.created.has('new'), 'the blank placeholder is no longer ours to clean up');
  // Unknown window state is treated as the last tab.
  const g = finishFixture();
  g.rows[0].windowId = undefined;
  assert.deepEqual(await g.finish({ keep: ['keep'] }), { closed: 0, kept: 1, failed: 0, blanked: 1 });
  const h = finishFixture();
  h.browser.capabilities.get = async () => { throw new Error('no management'); };
  assert.deepEqual(await h.finish({ keep: ['keep'] }), { closed: 0, kept: 1, failed: 0, blanked: 1 });
});

test('finish counts listing and handoff errors without closing the kept tab', async () => {
  const f = finishFixture();
  f.tabs.keep.markHandoff = async () => { throw new Error('refused'); };
  assert.deepEqual(await f.finish({ keep: ['keep'] }), { closed: 1, kept: 0, failed: 1 });
  f.browser.tabs.list = async () => { throw new Error('unavailable'); };
  assert.deepEqual(await f.finish(), { closed: 0, kept: 0, failed: 1 });
});

test('only release an extra Agent Use window when a shared starter tab will survive', async () => {
  for (const [shared, anchor, close] of [[true, starter, true], [false, starter, false],
    [true, { ...starter, groupId: 7 }, false], [true, { ...starter, pendingUrl: 'https://example.org' }, false]]) {
    const f = finishFixture();
    const api = await f.browser.capabilities.get('management');
    const query = api.tabs.query;
    f.rows[0].windowId = 20;
    api.tabs.query = async () => [...await query(), anchor];
    f.browser.capabilities.get = async () => api;
    const finish = createAgentChromeFinisher({ getSessions: () => [{ browser: f.browser, created: f.created, shared, say() {} }] });
    await finish({ keep: ['keep'] });
    assert.deepEqual(f.events, [close ? ['close', 'new'] : ['goto', 'new', 'about:blank'], ['keep', 'keep']]);
  }
});

test('parallel cleanup in one window preserves the starter and another task', async () => {
  const f = finishFixture();
  const api = await f.browser.capabilities.get('management');
  const query = api.tabs.query;
  api.tabs.query = async () => [...await query(), { ...starter, windowId: 1 }];
  f.browser.capabilities.get = async () => api;
  await Promise.all(['new', 'keep'].map(id => createAgentChromeFinisher({
    getSessions: () => [{ browser: f.browser, created: new Set([id]), shared: true, say() {} }],
  })()));
  assert.deepEqual(f.events.sort(), [['close', 'keep'], ['close', 'new']]);
  assert.deepEqual((await query()).map(row => row.id), [42]);
});

test('explicit opener records ownership without assigning to the plugin proxy', async () => {
  const f = finishFixture();
  const created = new Set();
  const original = async () => f.tabs.new;
  f.browser.tabs = new Proxy({ ...f.browser.tabs, new: original }, { set: () => true });
  registerAgentChrome(f.browser, { say: () => {}, created });
  registerAgentChrome(f.browser, { say: () => {} });
  assert.equal(f.browser.tabs.new, original);
  await openAgentTab(undefined, { browser: f.browser });
  assert.deepEqual([...created], ['new']);
  assert.deepEqual(await createAgentChromeFinisher({ getSessions: () => [{ browser: f.browser, created, say: () => {} }] })(),
    { closed: 1, kept: 0, failed: 0 });
  assert.deepEqual(f.rows.map(row => row.id), ['keep', 'claimed']);
  assert.equal(registerAgentChrome(f.browser), f.browser);
});

test('registration shares ownership when a browser is selected again', async () => {
  const created = new Set();
  const browser = id => ({ browserId: 'same-profile', tabs: { new: async () => ({ id }) } });
  const first = registerAgentChrome(browser('first'), { created, say: () => {} });
  const second = registerAgentChrome(browser('second'), { say: () => {} });
  await openAgentTab(undefined, { browser: first });
  await openAgentTab(undefined, { browser: second });
  assert.deepEqual([...created], ['first', 'second']);
});

test('explicit opener records a tab before navigation fails', async () => {
  const f = finishFixture();
  f.created.clear();
  f.browser.tabs.new = async () => f.tabs.new;
  f.tabs.new.goto = async () => { throw new Error('navigation failed'); };
  const open = createAgentTabOpener({ getSession: () => ({ browser: f.browser, created: f.created, say: () => {} }), timeoutMs: 10 });
  await assert.rejects(open('https://example.com'), /navigation failed/);
  assert.ok(f.created.has('new'));
  assert.deepEqual(await f.finish(), { closed: 1, kept: 0, failed: 0 });
});

test('unavailable or timed-out tab handles never fall back to management removal', async () => {
  for (const hangs of [false, true]) {
    const f = finishFixture({ closeFails: true });
    f.browser.tabs.get = async id => {
      if (id !== 'new') return f.tabs[id];
      if (hangs) await new Promise(() => {});
      throw new Error('handle unavailable');
    };
    assert.deepEqual(await f.finish({ keep: ['keep'] }), { closed: 0, kept: 1, failed: 1 });
    assert.deepEqual(f.events, [['keep', 'keep']]);
  }
});

test('S1: claimed user tabs in an owned group remain open', async () => {
  const f = finishFixture();
  f.groups.add(7);
  f.rows.forEach(row => { row.groupId = 7; });
  f.tabs.claimed.close = async () => { f.events.push(['close', 'claimed']); f.rows.pop(); };
  assert.deepEqual(await f.finish({ keep: ['keep'] }), { closed: 1, kept: 1, failed: 0 });
  assert.deepEqual(f.events, [['close', 'new'], ['keep', 'keep']]);
  assert.ok(f.rows.some(row => row.id === 'claimed'));
});

test('S2: a failed or timed-out close (a tab blocked by a dialog) falls back to Chrome\'s tabs.remove', async () => {
  for (const options of [{ closeFails: true }, { closeHangs: true }]) {
    const f = finishFixture(options);
    assert.deepEqual(await f.finish({ keep: ['keep'] }), { closed: 1, kept: 1, failed: 0 });
    assert.deepEqual(f.events, [['close', 'new'], ['remove', 40], ['keep', 'keep']]);
    assert.deepEqual(f.rows.map(row => row.id), ['keep', 'claimed']);
  }
  const f = finishFixture({ closeFails: true, removeFails: true });
  assert.deepEqual(await f.finish({ keep: ['keep'] }), { closed: 0, kept: 1, failed: 1 });
  assert.ok(f.output.some(value => typeof value === 'string' && value.includes('new')));
});

test('S3: a synchronous confirm then alert chain is handled until the click settles', async () => {
  let resolve, current;
  const events = [];
  const alert = { type: 'alert', dialogId: 'alert-2', dismiss: async () => { events.push('alert dismissed'); current = undefined; resolve(); } };
  const confirm = { type: 'confirm', dialogId: 'confirm-1', accept: async () => { events.push('confirm accepted'); current = alert; } };
  const click = createDialogClicker({ say: () => {} });
  const result = await click({ getJsDialog: async () => current }, () => {
    current = confirm;
    return new Promise(done => { resolve = done; });
  }, { confirm: 'accept', timeoutMs: 30 });
  assert.deepEqual(result, { dialog: 'alert' });
  assert.deepEqual(events, ['confirm accepted', 'alert dismissed']);
});

test('chained dialogs are handled once even when the same dialog ID is returned in new objects', async () => {
  let resolve, accepted = 0, polls = 0;
  const confirm = { type: 'confirm', dialogId: 'same-confirm', accept: async () => { accepted++; } };
  const alert = { type: 'alert', dialogId: 'next-alert', dismiss: async () => { resolve(); } };
  const click = createDialogClicker({ say: () => {}, wait: async () => {} });
  const result = await click({ getJsDialog: async () => ++polls <= 3 ? { ...confirm } : alert },
    () => new Promise(done => { resolve = done; }), { confirm: 'accept', timeoutMs: 200 });
  assert.equal(accepted, 1);
  assert.deepEqual(result, { dialog: 'alert' });
});

test('a refused confirm still allows the next alert to be dismissed before throwing', async () => {
  let resolve, current;
  const events = [];
  const alert = { type: 'alert', dismiss: async () => { events.push('alert dismissed'); resolve(); } };
  const confirm = { type: 'confirm', dismiss: async () => { events.push('confirm dismissed'); current = alert; } };
  const click = createDialogClicker({ say: () => {} });
  await assert.rejects(click({ getJsDialog: async () => current }, () => {
    current = confirm;
    return new Promise(done => { resolve = done; });
  }, { timeoutMs: 200 }), /Confirm dismissed: no confirm choice/);
  assert.deepEqual(events, ['confirm dismissed', 'alert dismissed']);
});

test('finish is a no-op in a fresh kernel and in a registered session with no created tabs', async () => {
  const fresh = await import('../scripts/agent-chrome.mjs?empty-kernel');
  assert.deepEqual(await fresh.finishAgentChrome(), { closed: 0, kept: 0, failed: 0 });
  const f = finishFixture();
  f.created.clear();
  f.browser.tabs.list = () => assert.fail('an empty registry must not access Chrome');
  assert.deepEqual(await f.finish(), { closed: 0, kept: 0, failed: 0 });
});

test('start and explicit tabs mark Chrome in use; finish clears this kernel\'s markers unless it keeps a tab', async () => {
  rmSync(stateDir, { recursive: true, force: true });
  const f = fixture();
  await f.start({ sessionName: '🔎 Bank task' });
  const [name] = markerNames();
  assert.match(name, /^_Bank_task-[0-9a-f]+$/);
  const marker = `${stateDir}/terra-active/${name}`;
  utimesSync(marker, new Date(0), new Date(0));
  await openAgentTab(undefined, { browser: f.browser });
  assert.ok(Date.now() - statSync(marker).mtimeMs < 60000, 'openAgentTab refreshes the marker');
  // Same text, different emoji: separate markers, so one finish can't clear another's.
  await createChromeMarks().touch('🛒 Bank task');
  const both = markerNames();
  assert.equal(both.length, 2);
  const session = { browser: f.browser, created: new Set(), say: () => {}, sessionName: '🔎 Bank task' };
  const finish = createAgentChromeFinisher({ getSessions: () => [session] });
  f.browser.tabs.get = async () => ({ markHandoff: async () => {} });
  await finish({ keep: ['opaque-tab'] });
  assert.deepEqual(markerNames(), both, 'a kept tab keeps the marker');
  await finish();
  assert.equal(markerNames().length, 1);
  assert.notEqual(markerNames()[0], name);
});

test('a start refused before registering clears its marker; manual registration marks Chrome in use', async () => {
  rmSync(stateDir, { recursive: true, force: true });
  const start = createAgentChromeStarter({
    runtime: () => ({ write: () => {} }),
    loadRuntime: async () => ({ setupBrowserRuntime: async () => { throw new Error('Chrome is out of date'); } }),
  });
  await assert.rejects(start({ sessionName: 'Refused start' }), /out of date/);
  assert.deepEqual(markerNames(), [], 'no marker left to block chrome-relaunch-when-quiet --now');
  registerAgentChrome({ browserId: 'manual' }, { say: () => {}, sessionName: 'Manual path' });
  await new Promise(resolve => setTimeout(resolve, 50));
  assert.ok(markerNames().some(name => name.startsWith('Manual_path-')));
});

test('start waits while a recent relaunch is in progress, and ignores a stale one', async () => {
  rmSync(stateDir, { recursive: true, force: true });
  mkdirSync(stateDir, { recursive: true });
  const relaunching = `${stateDir}/relaunching`;
  const run = async ({ removeAfterMs, waitMs } = {}) => {
    let clock = 0, waited = 0;
    const agent = { browsers: { list: async () => [agentProfile], get: async () => fixture().browser } };
    const start = createAgentChromeStarter({
      runtime: () => ({ write: () => {} }), loadRuntime: async () => ({ setupBrowserRuntime: async () => agent }),
      now: () => clock, ...(waitMs === undefined ? {} : { relaunchWaitMs: waitMs }),
      wait: async ms => { clock += ms; waited += ms; if (removeAfterMs !== undefined && waited >= removeAfterMs) rmSync(relaunching, { force: true }); },
    });
    await start({ sessionName: 'Relaunch test' });
    return waited;
  };
  writeFileSync(relaunching, '1');
  assert.equal(await run({ removeAfterMs: 5000 }), 5000, 'resumes as soon as the relaunch finishes');
  writeFileSync(relaunching, '1');
  assert.equal(await run(), 180000, 'gives up waiting after 180 s');
  const old = new Date(Date.now() - 11 * 60000);
  utimesSync(relaunching, old, old);
  assert.equal(await run(), 0, 'a relaunch file over 10 minutes old is stale');
  rmSync(relaunching);
  assert.equal(await run(), 0);
});

test('openAgentTab also waits out a relaunch in progress', async () => {
  rmSync(stateDir, { recursive: true, force: true });
  mkdirSync(stateDir, { recursive: true });
  const relaunching = `${stateDir}/relaunching`;
  writeFileSync(relaunching, '1');
  const f = fixture();
  let clock = 0;
  const open = createAgentTabOpener({
    getSession: () => ({ browser: f.browser, created: f.created, say: () => {}, sessionName: 'Opener' }),
    now: () => clock,
    wait: async ms => { clock += ms; if (clock >= 3000) rmSync(relaunching, { force: true }); },
  });
  await open();
  assert.equal(clock, 3000);
  assert.ok(markerNames().some(name => name.startsWith('Opener-')));
});

test('a marker that cannot be written is said once per session and never blocks', async () => {
  const broken = createChromeMarks({ root: () => '/dev/null/agent-chrome' });
  assert.equal(await broken.touch('x'), false);
  const output = [];
  const f = fixture();
  const agent = { browsers: { list: async () => [agentProfile], get: async () => f.browser } };
  const start = createAgentChromeStarter({
    runtime: () => ({ write: value => output.push(value) }), loadRuntime: async () => ({ setupBrowserRuntime: async () => agent }),
    marks: broken,
  });
  const result = await start({ sessionName: 'Unmarked' });
  assert.equal(result.tab, f.tab);
  const said = () => output.filter(line => /marker could not be written/.test(line)).length;
  assert.equal(said(), 1);
  const open = createAgentTabOpener({ marks: broken }); // the session start registered
  await open();
  await open();
  assert.equal(said(), 1, 'the session says it once');
});

// A page whose only frame is a reCAPTCHA checkbox; `tokens` lists the checks that passed.
const recaptchaPage = (tokens = []) => ({ tokens, viewport: { width: 1000, height: 700 },
  frames: [{ src: 'https://www.google.com/recaptcha/api2/anchor?k=x', title: 'reCAPTCHA', box: { x: 40, y: 100, width: 304, height: 78 }, shown: true }] });

test('finish keeps a tab left on an unsolved human check and shows every kept tab, until the check passes or close names it', async () => {
  const shots = [];
  let tokens = [];
  const f = finishFixture({ emit: image => shots.push(image) });
  f.tabs.new.playwright = { evaluate: async () => recaptchaPage(tokens) };
  for (const tab of Object.values(f.tabs)) tab.screenshot = async () => `png:${tab.id}`;
  assert.deepEqual(await f.finish({ keep: [f.tabs.keep] }), { closed: 0, kept: 2, failed: 0, humanCheck: 1 });
  assert.deepEqual(f.events, [['keep', 'new'], ['keep', 'keep']]);
  assert.match(f.output[0], /^Tab new .*unsolved recaptcha human check.*handoff/);
  assert.deepEqual(shots, ['png:new', 'png:keep']);
  assert.deepEqual(await f.finish({ close: [f.tabs.new] }), { closed: 2, kept: 0, failed: 0 });
  // A hand-off tab reconnected after a kernel reset isn't one of this session's own tabs.
  const reconnected = finishFixture();
  reconnected.created.clear();
  assert.deepEqual(await reconnected.finish({ close: [reconnected.tabs.new] }), { closed: 1, kept: 0, failed: 0 });
  const passed = finishFixture();
  passed.tabs.new.playwright = { evaluate: async () => recaptchaPage(['g-recaptcha-response']) };
  assert.deepEqual(await passed.finish(), { closed: 2, kept: 0, failed: 0 });
});

test('passHumanCheck says when a page has no check, and clicks a checkbox that never passes only once', async () => {
  const clicks = [], said = [];
  const tab = (page, { hits = true } = {}) => ({ getJsDialog: async () => undefined,
    playwright: { evaluate: async (fn, arg) => (Array.isArray(arg) && arg.length === 2 ? hits : page) },
    cua: { move: async () => {}, click: async point => clicks.push(point) } });
  const check = createHumanChecker({ say: value => said.push(value), emit: () => {}, sleep: async () => {}, random: () => 0.5 });
  assert.deepEqual(await check(tab({ frames: [], tokens: [], viewport: { width: 1000, height: 700 } })), { status: 'none' });
  const stuck = await check(tab(recaptchaPage()), { timeoutMs: 2000 });
  assert.equal(stuck.status, 'failed');
  assert.match(stuck.message, /don't click it again.*finishAgentChrome\(\{ keep: \[tab\] \}\)/);
  assert.deepEqual(clicks, [{ x: 65, y: 139 }], 'one click on the box at the left of the widget');
  // Without a mouse API, a Turnstile widget (in a closed shadow root) can't be clicked: hand it off.
  const turnstile = { frames: [{ src: 'https://challenges.cloudflare.com/', title: 'Cloudflare Turnstile', box: { x: 40, y: 100, width: 300, height: 65 }, shown: true }],
    tokens: [], viewport: { width: 1000, height: 700 } };
  const noPointer = await check({ ...tab(turnstile), cua: undefined });
  assert.equal(noPointer.status, 'failed');
  assert.match(noPointer.message, /can't click inside a Turnstile/);
});
