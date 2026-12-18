import test from 'node:test';
import assert from 'node:assert/strict';
import { checkFrameKind, createPacer, createPluginMouse, curvePath, pointInBox, startNear, placeBox, readLoadState, readViewportBox,
  readTopFrame, BETWEEN_FILLS_MS, LOAD_WAIT_MS } from '../scripts/human-input.mjs';
import { createRequire } from 'node:module';
import { targetWriter } from '../scripts/type-fill.mjs';
import { createDialogClicker, createHumanChecker, createPageLooker, createPersonClicker } from '../scripts/agent-chrome.mjs';

const fixed = value => () => value;
// A deterministic stream of "random" numbers in [0, 1).
const seeded = seed => () => ((seed = (seed * 16807) % 2147483647) - 1) / 2147483646;

function pacerFixture(random) {
  const sleeps = [];
  const pace = createPacer({ sleep: async ms => { sleeps.push(ms); }, random });
  return { pace, sleeps };
}

// --- settle pause ---

test('the first fill on a page that just loaded waits until 1-2 s after the load', async () => {
  const { pace, sleeps } = pacerFixture(fixed(0.5));
  assert.equal(await pace(async () => ({ key: 'doc-1', complete: true, sinceLoadMs: 300 })), 1200);
  assert.deepEqual(sleeps, [1200]);
});

test('a page that loaded over 2 s ago gets no settle pause', async () => {
  for (const random of [0, 0.5, 0.999]) {
    const { pace, sleeps } = pacerFixture(fixed(random));
    assert.equal(await pace(async () => ({ key: 'old', complete: true, sinceLoadMs: 2100 })), 0);
    assert.deepEqual(sleeps, []);
  }
});

test('later fills on the same page pause 150-500 ms; a new document settles again', async () => {
  for (const random of [0, 0.999]) {
    const { pace, sleeps } = pacerFixture(fixed(random));
    const read = key => async () => ({ key, complete: true, sinceLoadMs: 5000 });
    await pace(read('doc'));
    await pace(read('doc'));
    assert.equal(sleeps.length, 1);
    assert.ok(sleeps[0] >= BETWEEN_FILLS_MS[0] && sleeps[0] <= BETWEEN_FILLS_MS[1]);
    await pace(async () => ({ key: 'next-doc', complete: true, sinceLoadMs: 0 }));
    assert.ok(sleeps[1] >= 1000 && sleeps[1] <= 2000, 'a new document gets the settle pause, not the short one');
  }
});

test('a page still loading is polled until complete, then settles from the load', async () => {
  const { pace, sleeps } = pacerFixture(fixed(0));
  const states = [{ complete: false }, { complete: false }, { complete: true, sinceLoadMs: 50 }];
  await pace(async () => ({ key: 'loading', sinceLoadMs: 0, ...states.shift() ?? { complete: true, sinceLoadMs: 50 } }));
  assert.deepEqual(sleeps, [100, 100, 950]);
});

test('a load that never completes is waited for at most 5 s, then settles', async () => {
  const { pace, sleeps } = pacerFixture(fixed(1));
  const waited = await pace(async () => ({ key: 'stuck', complete: false, sinceLoadMs: 0 }));
  const polls = sleeps.slice(0, -1);
  assert.equal(polls.reduce((a, b) => a + b, 0), LOAD_WAIT_MS);
  assert.ok(sleeps.at(-1) <= 2000);
  assert.ok(waited <= LOAD_WAIT_MS + 2000);
});

test('an unreadable page skips pacing', async () => {
  const { pace, sleeps } = pacerFixture(fixed(0.5));
  assert.equal(await pace(async () => { throw new Error('read-only scope refused'); }), 0);
  assert.equal(await pace(async () => null), 0);
  assert.deepEqual(sleeps, []);
});

test('settle bounds hold for any load age and random draw', async () => {
  const random = seeded(7);
  for (let i = 0; i < 200; i++) {
    const since = random() * 3000;
    const { pace, sleeps } = pacerFixture(random);
    await pace(async () => ({ key: `d${i}`, complete: true, sinceLoadMs: since }));
    const total = sleeps.reduce((a, b) => a + b, 0);
    assert.ok(total >= Math.max(0, 1000 - since) - 1e-9 && total <= Math.max(0, 2000 - since) + 1e-9, `${since} -> ${total}`);
  }
});

test('the pause runs with real (mocked) timers', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const pace = createPacer({ random: fixed(0) });
  let done = false;
  const running = pace(async () => ({ key: 'timers', complete: true, sinceLoadMs: 0 })).then(() => { done = true; });
  await Promise.resolve(); await Promise.resolve();
  t.mock.timers.tick(999);
  await Promise.resolve();
  assert.equal(done, false);
  t.mock.timers.tick(1);
  await running;
  assert.equal(done, true);
});

// --- curves ---

test('a curve starts after the start, ends exactly at the target, in 5-8 steps over 150-400 ms', () => {
  const random = seeded(42);
  for (let i = 0; i < 300; i++) {
    const from = { x: random() * 1000, y: random() * 800 }, to = { x: random() * 1000, y: random() * 800 };
    const path = curvePath(from, to, random);
    assert.ok(path.length >= 5 && path.length <= 8, `${path.length} steps`);
    assert.deepEqual({ x: path.at(-1).x, y: path.at(-1).y }, to);
    const total = path.reduce((sum, step) => sum + step.delayMs, 0);
    assert.ok(total >= 150 - 1e-9 && total <= 400 + 1e-9, `${total} ms`);
    assert.ok(path.every(step => step.delayMs > 0));
    // Bowed, but only slightly: no point strays more than 20% of the distance from the line.
    const length = Math.hypot(to.x - from.x, to.y - from.y);
    for (const step of path) {
      const off = Math.abs((to.x - from.x) * (from.y - step.y) - (from.x - step.x) * (to.y - from.y)) / (length || 1);
      assert.ok(off <= 0.2 * length + 1e-6);
    }
  }
  // It does curve.
  const bent = curvePath({ x: 0, y: 0 }, { x: 400, y: 0 }, fixed(0.6));
  assert.ok(bent.slice(0, -1).some(step => Math.abs(step.y) > 5));
});

test('the landing point is inside the element box, away from the edges', () => {
  const random = seeded(3);
  const box = { x: 300, y: 200, width: 200, height: 30 };
  for (let i = 0; i < 500; i++) {
    const point = pointInBox(box, random);
    assert.ok(point.x >= box.x + 0.3 * box.width && point.x <= box.x + 0.7 * box.width);
    assert.ok(point.y >= box.y + 0.35 * box.height && point.y <= box.y + 0.65 * box.height);
  }
  const start = startNear({ x: 10, y: 10 }, random);
  assert.ok(start.x >= 1 && start.y >= 1);
});

// --- the Codex plugin's mouse ---

const viewport = { width: 1280, height: 800 };
const topPage = (frames = []) => ({ href: 'https://bank.example/login', viewport, frames });
const box = { x: 300, y: 200, width: 200, height: 30, href: 'https://bank.example/login', origin: 'https://bank.example', viewport };

function pluginFixture({ own = box, top = topPage() } = {}) {
  const moves = [], sleeps = [];
  const tab = { id: 'tab-1', cua: { move: async point => { moves.push(point); } },
    playwright: { evaluate: async () => top }, getJsDialog: async () => undefined };
  const locator = { evaluate: async () => own, click: async () => moves.push('click') };
  const mouse = createPluginMouse({ sleep: async ms => { sleeps.push(ms); }, random: seeded(11), now: () => 0 });
  return { tab, locator, mouse, moves, sleeps };
}

test('the plugin mouse moves along a curve onto the element via tab.cua.move', async () => {
  const fx = pluginFixture();
  const point = await fx.mouse.moveTo(fx.tab, fx.locator);
  assert.ok(fx.moves.length >= 5 && fx.moves.length <= 8);
  assert.deepEqual(fx.moves.at(-1), point);
  assert.ok(point.x >= 300 && point.x <= 500 && point.y >= 200 && point.y <= 230);
  assert.ok(fx.moves.every(m => Number.isInteger(m.x) && Number.isInteger(m.y)));
  const total = fx.sleeps.reduce((a, b) => a + b, 0);
  assert.ok(total >= 150 && total <= 400);
  // The next move starts from where this one ended.
  const before = fx.moves.length;
  await fx.mouse.moveTo(fx.tab, { evaluate: async () => ({ ...box, y: 600 }) });
  const first = fx.moves[before];
  assert.ok(Math.abs(first.y - point.y) < Math.abs(first.y - 615), 'starts near the last point');
});

test('placeBox: the top frame needs a matching URL and viewport; an iframe needs one origin-and-size match', () => {
  assert.deepEqual(placeBox(box, topPage()), { x: 300, y: 200, width: 200, height: 30, viewport });
  // In the plugin's scope an iframe looks like a top frame; its own URL and size give it away.
  const inFrame = { x: 10, y: 20, width: 100, height: 20, href: 'https://api.bank.example/form', origin: 'https://api.bank.example',
    viewport: { width: 400, height: 300 } };
  assert.equal(placeBox(inFrame, topPage()), null, 'no matching iframe: no move');
  const frame = { origin: 'https://api.bank.example', x: 408, y: 108, width: 400, height: 300 };
  assert.deepEqual(placeBox(inFrame, topPage([{ origin: 'https://ads.example', x: 0, y: 0, width: 400, height: 300 }, frame])),
    { x: 418, y: 128, width: 100, height: 20, viewport });
  assert.equal(placeBox(inFrame, topPage([frame, frame])), null, 'two candidates: no move');
  assert.equal(placeBox(inFrame, topPage([{ ...frame, width: 300 }])), null, 'size differs: a nested frame, no move');
  assert.equal(placeBox({ ...box, viewport: { width: 1280, height: 700 } }, topPage()), null, 'same URL, other size: an iframe');
});

test('no move for AX targets, off-screen elements, unreadable elements or a tab without a mouse', async () => {
  const fx = pluginFixture();
  assert.equal(await fx.mouse.moveTo(fx.tab, { ax: 3 }), null);
  assert.equal(await fx.mouse.moveTo(fx.tab, { evaluate: async () => ({ ...box, y: 2000 }) }), null);
  assert.equal(await fx.mouse.moveTo(fx.tab, { evaluate: async () => { throw new Error('read-only'); } }), null);
  assert.equal(await fx.mouse.moveTo({ id: 'no-cua' }, fx.locator), null);
  assert.equal(await fx.mouse.moveTo({ id: 'no-playwright', cua: fx.tab.cua }, fx.locator), null);
  assert.deepEqual(fx.moves, []);
});

// --- type-fill and clickLikeAPerson use them ---

test('a locator fill paces, checks, moves, checks again, then clears and types', async () => {
  const order = [];
  const target = { evaluate: async () => null, fill: async () => order.push('fill'),
    press: async key => order.push(`press ${key}`), pressSequentially: async text => order.push(`type ${text}`) };
  const write = targetWriter({}, target, {
    check: async () => order.push('check'),
    pace: async read => { order.push('pace'); await read(); },
    mouse: { moveTo: async () => { order.push('move'); return { x: 1, y: 1 }; } },
  });
  await write('pw-1');
  assert.deepEqual(order, ['pace', 'check', 'move', 'check', 'press ControlOrMeta+a', 'press Backspace', 'check', 'type pw-1']);
});

test('AX fills pace on the top document, then check, with no move', async () => {
  const order = [];
  const tab = { playwright: { evaluate: async () => order.push('read') },
    ax: { pressKey: async (_, key) => order.push(key), typeText: async () => order.push('typeText'), setValue: async () => order.push('setValue') } };
  const options = { check: async () => order.push('check'), pace: async read => { order.push('pace'); await read(); },
    mouse: { moveTo: async () => assert.fail('AX has no coordinates') } };
  await targetWriter(tab, { ax: 1 }, options)('123456');
  await targetWriter(tab, { ax: 1, method: 'setValue' }, options)('123456');
  assert.deepEqual(order, ['pace', 'read', 'check', 'ctrl+a', 'BackSpace', 'check', 'typeText', 'pace', 'read', 'check', 'setValue']);
});

test('clickLikeAPerson moves, rests briefly, then clicks; AX indices click without a move', async () => {
  const fx = pluginFixture();
  const sleeps = [], axClicks = [];
  // The page changes with each click, so no unchanged-page screenshot.
  const top = await fx.tab.playwright.evaluate();
  fx.tab.playwright.evaluate = async fn => fn?.name === 'readPageState' ? `${fx.moves.length}|${axClicks.length}` : top;
  const click = createPersonClicker({ mouse: fx.mouse, sleep: async ms => { sleeps.push(ms); }, random: fixed(0.5) });
  assert.deepEqual(await click(fx.tab, fx.locator), { moved: true, dialog: null });
  assert.equal(fx.moves.at(-1), 'click');
  assert.ok(fx.moves.length >= 6, 'moves come before the click');
  assert.deepEqual(sleeps, [120, 250]);
  const axTab = { ax: { click: async index => axClicks.push(index) }, getJsDialog: async () => undefined };
  assert.deepEqual(await click(axTab, 7), { moved: false, dialog: null });
  assert.deepEqual(await click(axTab, { ax: 8 }), { moved: false, dialog: null });
  assert.deepEqual(axClicks, [7, 8]);
  await assert.rejects(click(axTab, {}), /locator or an AX index/);
  // A locator it can't place still gets clicked.
  const blind = { evaluate: async () => { throw new Error('no'); }, click: async () => axClicks.push('blind') };
  assert.deepEqual(await click(fx.tab, blind), { moved: false, dialog: null });
  assert.equal(axClicks.at(-1), 'blind');
});

test('a click that leaves the page unchanged shows a screenshot; one that navigates does not', async () => {
  const said = [], shots = [];
  let state = 'same', reads = 0;
  const tab = { getJsDialog: async () => undefined, screenshot: async () => 'png',
    playwright: { evaluate: async () => { reads++; if (state === 'gone') throw new Error('navigating'); return state; } } };
  const target = { click: async () => {} };
  const click = createPersonClicker({ mouse: { moveTo: async () => null }, sleep: async () => {}, say: value => said.push(value), emit: image => shots.push(image) });
  assert.deepEqual(await click(tab, target), { moved: false, dialog: null, changed: false });
  assert.match(said[0], /looks the same/);
  assert.deepEqual(shots, ['png']);
  assert.equal(reads, 7, 'one read before, six while waiting');
  // A click inside a cross-origin iframe changes only that frame, read through the target.
  let menu = 'closed';
  assert.deepEqual(await click(tab, { evaluate: async () => menu, click: async () => { menu = 'open'; } }), { moved: false, dialog: null });
  assert.equal(shots.length, 1);
  target.click = async () => { state = 'gone'; };
  assert.deepEqual(await click(tab, target), { moved: false, dialog: null });
  assert.equal(shots.length, 1);
  // A dialog raised after the click returns at once: page reads would block behind it.
  let raised = false;
  const late = { ...tab, getJsDialog: async () => (raised ? { type: 'alert' } : undefined),
    playwright: { evaluate: async () => { reads++; if (raised) return new Promise(() => {}); return 'same'; } } };
  const lateClick = createPersonClicker({ mouse: { moveTo: async () => null }, sleep: async () => {}, say: () => {}, emit: image => shots.push(image),
    withDialogs: async (_, action) => { await action(); return { dialog: null }; } });
  reads = 0;
  assert.deepEqual(await lateClick(late, { click: async () => { raised = true; } }), { moved: false, dialog: null });
  assert.equal(reads, 1, 'only the read before the click');
  assert.equal(shots.length, 1);
});

test('human-check frames are recognised by address; challenges and invisible badges are not checkboxes', () => {
  for (const [url, kind] of [
    ['https://www.google.com/recaptcha/api2/anchor?ar=1&k=abc&size=normal', 'recaptcha'],
    ['https://www.google.com/recaptcha/enterprise/anchor?k=abc', 'recaptcha'],
    ['https://www.recaptcha.net/recaptcha/api2/anchor?k=abc&size=invisible', null],
    ['https://www.google.com/recaptcha/enterprise/bframe?k=abc', 'recaptcha-challenge'],
    ['https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html#frame=checkbox&id=1', 'hcaptcha'],
    ['https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html#frame=challenge&id=1', 'hcaptcha-challenge'],
    ['https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html#frame=checkbox-invisible', null],
    ['https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile/x', 'turnstile'],
    ['https://www.google.com/maps/embed', null], ['https://challenges.cloudflare.com.evil.example/x', null], ['not a url', null],
  ]) assert.equal(checkFrameKind(url), kind, url);
});

test('clickLikeAPerson dismisses an alert raised while its click is pending; confirms still need a choice', async () => {
  const said = [], events = [];
  const withDialogs = createDialogClicker({ wait: async () => {}, say: value => said.push(value) });
  const click = createPersonClicker({ mouse: { moveTo: async () => null }, withDialogs });
  // The plugin's click doesn't return while a dialog is open (a banking site).
  const page = type => {
    let open = null, done;
    const tab = { getJsDialog: async () => open };
    const target = { click: () => {
      open = { type, dialogId: type, dismiss: async () => { events.push(['dismiss', type]); open = null; done(); },
        accept: async () => { events.push(['accept', type]); open = null; done(); } };
      return new Promise(resolve => { done = resolve; });
    } };
    return [tab, target];
  };
  assert.deepEqual(await click(...page('alert')), { moved: false, dialog: 'alert' });
  assert.deepEqual(said, [{ dialog: 'alert' }]);
  await assert.rejects(click(...page('confirm')), /Confirm dismissed/);
  assert.deepEqual(await click(...page('confirm'), { confirm: 'accept' }), { moved: false, dialog: 'confirm' });
  // Wrapped in clickWithDialog, only the outer clicker handles the dialog, with its options.
  const [tab, target] = page('confirm');
  assert.deepEqual(await withDialogs(tab, () => click(tab, target), { confirm: 'accept' }), { dialog: 'confirm' });
  assert.deepEqual(events, [['dismiss', 'alert'], ['dismiss', 'confirm'], ['accept', 'confirm'], ['accept', 'confirm']]);
});

// --- the page functions inside the Codex plugin's read-only evaluate scope ---

// A minimal copy of the plugin's evaluate scope: the template `ux` in
// ~/.codex/plugins/cache/openai-bundled/chrome/latest/scripts/browser-service.mjs
// (2026-12-03). Scripts run `with (scope)`, where a proxy resolves only the
// allowlisted names below (its safeBindings, then windowObject's own
// properties) and everything else is undefined. window, self and top are one
// frozen stand-in for the frame's own window: no performance, frameElement or
// parent, so top === window even inside an iframe. document.defaultView and
// element.ownerDocument lead back to it. The plugin wraps nodes read-only;
// here they stay raw, which these functions don't notice.
const SAFE_NAMES = ['Array', 'Boolean', 'console', 'CSS', 'Date', 'document', 'Error', 'getComputedStyle', 'getSelection',
  'Infinity', 'isFinite', 'isNaN', 'JSON', 'location', 'Map', 'Math', 'matchMedia', 'NaN', 'Number', 'Object', 'Promise',
  'RangeError', 'ReferenceError', 'Reflect', 'RegExp', 'Set', 'String', 'Symbol', 'clearTimeout', 'scroll', 'scrollBy',
  'scrollTo', 'setTimeout', 'TypeError', 'undefined', 'URIError', 'URL', 'URLSearchParams', 'visualViewport'];
const WINDOW_GETTERS = ['devicePixelRatio', 'innerHeight', 'innerWidth', 'outerHeight', 'outerWidth', 'pageXOffset',
  'pageYOffset', 'scrollX', 'scrollY'];
// The plugin's client turns evaluate(fn) into this body (browser-client.mjs, tc/Lm).
function inPluginScope(fn, { element = false, arg } = {}) {
  const body = `const arg = ${JSON.stringify(arg)};\nconst __playwrightEvaluate = (${fn});\nreturn await __playwrightEvaluate(${element ? 'element, ' : ''}arg);`;
  return `(() => {
    const rawWindow = globalThis, safe = Object.create(null), windowObject = Object.create(null);
    const wrapDocument = new Proxy(rawWindow.document, { get: (target, name) => name === 'defaultView' ? windowObject
      : name === 'location' ? rawWindow.location : (v => typeof v === 'function' ? v.bind(target) : v)(target[name]) });
    const wrapNode = node => node && new Proxy(node, { get: (target, name) => name === 'ownerDocument' ? wrapDocument
      : (v => typeof v === 'function' ? v.bind(target) : v)(target[name]) });
    for (const name of ${JSON.stringify(SAFE_NAMES)}) if (name in rawWindow) safe[name] = rawWindow[name];
    for (const name of ['isFinite', 'isNaN']) safe[name] = rawWindow[name];
    Object.assign(safe, { document: wrapDocument, location: rawWindow.location, window: windowObject, self: windowObject,
      top: windowObject, undefined: undefined, getComputedStyle: element => rawWindow.getComputedStyle(element) });
    ${element ? 'safe.element = wrapNode(rawWindow.__scopeElement);' : ''}
    for (const name of ['document', 'location', 'getComputedStyle']) windowObject[name] = safe[name];
    for (const name of ['self', 'top', 'window']) windowObject[name] = windowObject;
    for (const name of ${JSON.stringify(WINDOW_GETTERS)}) Object.defineProperty(windowObject, name, { get: () => rawWindow[name], enumerable: true });
    Object.freeze(windowObject);
    const scope = new Proxy(Object.create(null), {
      get: (_, name) => typeof name !== 'string' ? undefined : Object.hasOwn(safe, name) ? safe[name]
        : Object.hasOwn(windowObject, name) ? windowObject[name] : undefined,
      has: () => true,
      set: () => { throw new Error('global assignment is not available'); },
    });
    const runUserScript = async () => { with (scope) { return await (async function () { "use strict";\n${body}\n}).call(windowObject); } };
    return runUserScript().then(value => JSON.parse(JSON.stringify(value)));
  })()`;
}

test('in the plugin scope: load state reads, and boxes are placed in the tab even inside a padded iframe (real Chrome)', async t => {
  const { defaultDeps } = await import('../../agent-chrome/scripts/vault_signin.mjs');
  let chromium;
  try { ({ chromium } = createRequire(`${defaultDeps()}/package.json`)('playwright-core')); }
  catch { return t.skip('pinned packages not installed'); }
  let browser;
  try { browser = await chromium.launch({ channel: 'chrome', headless: true }); } catch { return t.skip('Chrome not available'); }
  try {
    const page = await browser.newPage({ viewport: { width: 1000, height: 700 } });
    await page.route('https://top.example/', route => route.fulfill({ contentType: 'text/html', body: `<body style="margin:0">
      <input id=t style="position:absolute;left:50px;top:40px;width:100px;height:20px">
      <iframe src="https://api.example/form" style="position:absolute;left:300px;top:200px;width:400px;height:300px;border:5px solid red;padding:3px"></iframe>
      <iframe src="https://api.example/other" style="position:absolute;left:0;top:550px;width:200px;height:100px;border:0"></iframe>` }));
    const frameBody = `<body style="margin:0"><input id=f style="position:absolute;left:10px;top:10px;width:100px;height:20px">
      <script>window.hits = []; addEventListener('mousedown', event => hits.push(event.target.id));</script>`;
    for (const path of ['form', 'other']) await page.route(`https://api.example/${path}`, route => route.fulfill({ contentType: 'text/html', body: frameBody }));
    await page.goto('https://top.example/');
    await page.waitForFunction(() => document.readyState === 'complete');
    const frame = page.frames().find(f => f.url().endsWith('/form'));
    await frame.waitForSelector('#f');
    const run = async (where, fn, selector) => {
      if (selector) await where.evaluate(sel => { window.__scopeElement = document.querySelector(sel); }, selector);
      return where.evaluate(inPluginScope(fn.toString(), { element: Boolean(selector) }));
    };
    // The scope has no performance: the state still reads, keyed by URL, with no load age.
    assert.deepEqual(await run(page.mainFrame(), readLoadState), { key: 'url|https://top.example/', complete: true });
    assert.deepEqual(await run(frame, readLoadState, '#f'), { key: 'url|https://api.example/form', complete: true });
    const sleeps = [];
    const pace = createPacer({ sleep: async ms => { sleeps.push(ms); }, random: fixed(0.5) });
    await pace(() => run(frame, readLoadState, '#f'));
    assert.deepEqual(sleeps, [1500], 'a document the helpers have not seen settles 1-2 s');
    // window.top is the frame itself in the scope, so the box alone can't be trusted.
    const own = await run(frame, readViewportBox, '#f');
    assert.deepEqual([own.x, own.y], [10, 10]);
    const top = await run(page.mainFrame(), readTopFrame);
    const placed = placeBox(own, top);
    assert.deepEqual([placed.x, placed.y], [318, 218], 'inside the 5 px border and 3 px padding');
    assert.deepEqual(placeBox(await run(page.mainFrame(), readViewportBox, '#t'), top), { x: 50, y: 40, width: 100, height: 20, viewport: { width: 1000, height: 700 } });
    // The end-to-end move lands on the field: a click there hits it.
    const moves = [];
    const tab = { id: 'scope-tab', cua: { move: async point => { moves.push(point); await page.mouse.move(point.x, point.y); } },
      playwright: { evaluate: fn => run(page.mainFrame(), fn) } };
    const mouse = createPluginMouse({ sleep: async () => {}, random: seeded(5) });
    const point = await mouse.moveTo(tab, { evaluate: fn => run(frame, fn, '#f') });
    assert.ok(point && moves.length >= 5);
    await page.mouse.down(); await page.mouse.up();
    assert.deepEqual(await frame.evaluate(() => window.hits), ['f']);
  } finally { await browser.close(); }
});

test('in the plugin scope: passHumanCheck scrolls to a reCAPTCHA, clicks its box, and tells a pass from a challenge (real Chrome)', async t => {
  const { defaultDeps } = await import('../../agent-chrome/scripts/vault_signin.mjs');
  let chromium;
  try { ({ chromium } = createRequire(`${defaultDeps()}/package.json`)('playwright-core')); }
  catch { return t.skip('pinned packages not installed'); }
  let browser;
  try { browser = await chromium.launch({ channel: 'chrome', headless: true }); } catch { return t.skip('Chrome not available'); }
  try {
    const page = await browser.newPage({ viewport: { width: 1000, height: 700 } });
    // The anchor frame tells the page when its box is pressed; the page then
    // stores a token (pass) or shows its hidden challenge frame (challenge).
    const top = outcome => `<body style="margin:0;height:3000px"><button id="noop" style="position:absolute;left:600px;top:20px">Noop</button>
      <div style="position:absolute;left:40px;top:1200px"><iframe title="reCAPTCHA" style="width:304px;height:78px;border:0"
        src="https://www.google.com/recaptcha/api2/anchor?k=x"></iframe><textarea name="g-recaptcha-response" style="display:none"></textarea></div>
      <div class="cf-turnstile" style="position:absolute;left:40px;top:100px;width:900px"><div style="width:300px;height:65px"></div>
        <input type="hidden" name="cf-turnstile-response" value="already"></div>
      <div id="b" style="visibility:hidden;position:absolute;top:-10000px;left:0"><iframe title="recaptcha challenge"
        style="width:400px;height:580px;border:0" src="https://www.google.com/recaptcha/api2/bframe?k=x"></iframe></div>
      <script>addEventListener('message', event => { if (event.data !== 'recaptcha-anchor') return;
        if (${JSON.stringify(outcome)} === 'pass') document.querySelector('textarea').value = 'token';
        else Object.assign(document.getElementById('b').style, { visibility: 'visible', top: (scrollY + 40) + 'px' }); });</script>`;
    for (const outcome of ['pass', 'challenge'])
      await page.route(`https://top.example/${outcome}`, route => route.fulfill({ contentType: 'text/html', body: top(outcome) }));
    await page.route('https://www.google.com/recaptcha/api2/**', route => route.fulfill({ contentType: 'text/html',
      body: `<body style="margin:0"><div id="recaptcha-anchor" style="position:absolute;left:12px;top:25px;width:28px;height:28px"></div>
        <script>addEventListener('mousedown', event => parent.postMessage(event.target.id, '*'));</script>` }));
    const run = (fn, arg) => page.mainFrame().evaluate(inPluginScope(fn.toString(), { arg }));
    const tab = { id: 'scope-tab', getJsDialog: async () => undefined, screenshot: () => page.screenshot(),
      playwright: { evaluate: run, domSnapshot: async () => '- iframe' },
      cua: { move: point => page.mouse.move(point.x, point.y), click: point => page.mouse.click(point.x, point.y),
        scroll: async ({ x, y, scrollX, scrollY }) => { await page.mouse.move(x, y); await page.mouse.wheel(scrollX, scrollY); } } };
    const said = [], shots = [];
    const options = { say: value => said.push(value), emit: image => shots.push(image) };
    const check = createHumanChecker({ ...options, sleep: ms => new Promise(resolve => setTimeout(resolve, Math.min(ms, 100))), random: seeded(7) });

    await page.goto('https://top.example/challenge');
    await page.frameLocator('iframe[title="reCAPTCHA"]').locator('#recaptcha-anchor').waitFor({ state: 'attached' });
    const look = await createPageLooker(options)(tab);
    assert.deepEqual(look.frames.map(frame => [frame.kind, frame.shown]),
      [['recaptcha', true], ['recaptcha-challenge', false], ['turnstile', true]], 'hidden challenge frame, Turnstile by its input');
    assert.deepEqual(look.frames[2].box, { x: 40, y: 100, width: 300, height: 65 }, "Turnstile's widget, not its wide container");
    assert.equal(look.check.kind, 'recaptcha');
    assert.equal(look.challenge, null);
    assert.equal(shots.length, 1, 'looking shows a screenshot');
    // A click that only focuses a button changes nothing a person would see.
    const click = createPersonClicker({ mouse: { moveTo: async () => null }, sleep: ms => new Promise(resolve => setTimeout(resolve, Math.min(ms, 50))),
      say: () => {}, emit: () => {} });
    assert.equal((await click(tab, { click: () => page.locator('#noop').click() })).changed, false);
    assert.equal((await check(tab)).status, 'challenge');
    assert.ok(await page.evaluate(() => scrollY) > 0, 'scrolled the widget into view first');

    await page.goto('https://top.example/pass');
    await page.frameLocator('iframe[title="reCAPTCHA"]').locator('#recaptcha-anchor').waitFor({ state: 'attached' });
    assert.deepEqual(await check(tab), { status: 'passed', kind: 'recaptcha' });
    assert.equal(shots.length, 3, 'each outcome shows a screenshot');
    // Agent Use tabs have no tab.cua: the box is clicked through its frame, scrolled into view.
    await page.goto('https://top.example/pass');
    await page.frameLocator('iframe[title="reCAPTCHA"]').locator('#recaptcha-anchor').waitFor({ state: 'attached' });
    const extensionTab = { ...tab, cua: undefined, playwright: { ...tab.playwright, frameLocator: selector => page.frameLocator(selector) } };
    assert.deepEqual(await check(extensionTab), { status: 'passed', kind: 'recaptcha' });
    // A box covered by an overlay is not clicked.
    await page.goto('https://top.example/pass');
    await page.evaluate(() => { document.body.insertAdjacentHTML('beforeend', '<div style="position:fixed;inset:0;z-index:9"></div>'); });
    await page.frameLocator('iframe[title="reCAPTCHA"]').locator('#recaptcha-anchor').waitFor({ state: 'attached' });
    const covered = await check(tab);
    assert.equal(covered.status, 'failed');
    assert.match(covered.message, /covers/);
    assert.equal(await page.evaluate(() => document.querySelector('textarea').value), '');
  } finally { await browser.close(); }
});
