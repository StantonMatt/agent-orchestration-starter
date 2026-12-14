import test from 'node:test';
import assert from 'node:assert/strict';
import { checkFrameKind, createPacer, createPluginMouse, curvePath, pointInBox, startNear, placeBox, readLoadState, readViewportBox,
  readTopFrame, BETWEEN_FILLS_MS, LOAD_WAIT_MS } from '../scripts/human-input.mjs';
import { createPersonClicker } from '../scripts/agent-chrome.mjs';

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
const topPage = (frames = []) => ({ href: 'https://login.example/login', viewport, frames });
const box = { x: 300, y: 200, width: 200, height: 30, href: 'https://login.example/login', origin: 'https://login.example', viewport };

function pluginFixture({ own = box, top = topPage() } = {}) {
  const moves = [], sleeps = [];
  const tab = { id: 'tab-1', cua: { move: async point => { moves.push(point); } },
    playwright: { evaluate: async () => top } };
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
  const inFrame = { x: 10, y: 20, width: 100, height: 20, href: 'https://api.login.example/form', origin: 'https://api.login.example',
    viewport: { width: 400, height: 300 } };
  assert.equal(placeBox(inFrame, topPage()), null, 'no matching iframe: no move');
  const frame = { origin: 'https://api.login.example', x: 408, y: 108, width: 400, height: 300 };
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

// --- clickLikeAPerson uses them ---

test('clickLikeAPerson moves, rests briefly, then clicks; AX indices click without a move', async () => {
  const fx = pluginFixture();
  const sleeps = [], axClicks = [];
  // The page changes with each click, so no unchanged-page screenshot.
  const top = await fx.tab.playwright.evaluate();
  fx.tab.playwright.evaluate = async fn => fn?.name === 'readPageState' ? `${fx.moves.length}|${axClicks.length}` : top;
  const click = createPersonClicker({ mouse: fx.mouse, sleep: async ms => { sleeps.push(ms); }, random: fixed(0.5) });
  assert.deepEqual(await click(fx.tab, fx.locator), { moved: true });
  assert.equal(fx.moves.at(-1), 'click');
  assert.ok(fx.moves.length >= 6, 'moves come before the click');
  assert.deepEqual(sleeps, [120, 250]);
  const axTab = { ax: { click: async index => axClicks.push(index) } };
  assert.deepEqual(await click(axTab, 7), { moved: false });
  assert.deepEqual(await click(axTab, { ax: 8 }), { moved: false });
  assert.deepEqual(axClicks, [7, 8]);
  await assert.rejects(click(axTab, {}), /locator or an AX index/);
  // A locator it can't place still gets clicked.
  const blind = { evaluate: async () => { throw new Error('no'); }, click: async () => axClicks.push('blind') };
  assert.deepEqual(await click(fx.tab, blind), { moved: false });
  assert.equal(axClicks.at(-1), 'blind');
});

test('a click that leaves the page unchanged shows a screenshot; one that navigates does not', async () => {
  const said = [], shots = [];
  let state = 'same', reads = 0;
  const tab = { getJsDialog: async () => undefined, screenshot: async () => 'png',
    playwright: { evaluate: async () => { reads++; if (state === 'gone') throw new Error('navigating'); return state; } } };
  const target = { click: async () => {} };
  const click = createPersonClicker({ mouse: { moveTo: async () => null }, sleep: async () => {}, say: value => said.push(value), emit: image => shots.push(image) });
  assert.deepEqual(await click(tab, target), { moved: false, changed: false });
  assert.match(said[0], /looks the same/);
  assert.deepEqual(shots, ['png']);
  assert.equal(reads, 7, 'one read before, six while waiting');
  assert.equal((await click(tab, target, { image: false })).changed, false);
  assert.equal(shots.length, 1, 'image: false keeps a secret on screen out of the model');
  // A click inside a cross-origin iframe changes only that frame, read through the target.
  let menu = 'closed';
  assert.deepEqual(await click(tab, { evaluate: async () => menu, click: async () => { menu = 'open'; } }), { moved: false });
  target.click = async () => { state = 'gone'; };
  assert.deepEqual(await click(tab, target), { moved: false });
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

// --- page functions, with plain stand-ins for the DOM ---

test('readLoadState keys by URL without performance, and by time origin with it', () => {
  const location = { href: 'https://login.example/form', origin: 'https://login.example' };
  // The plugin's read-only evaluate scope: no performance on the window.
  const scoped = { readyState: 'interactive', location, defaultView: {} };
  assert.deepEqual(readLoadState({ ownerDocument: scoped }), { key: 'url|https://login.example/form', complete: false });
  const performance = { timeOrigin: 1000, now: () => 2500, getEntriesByType: type => type === 'navigation' ? [{ loadEventEnd: 900 }] : [] };
  const full = { readyState: 'complete', location, defaultView: { performance } };
  assert.deepEqual(readLoadState({ ownerDocument: full }), { key: '1000|https://login.example', complete: true, sinceLoadMs: 1600 });
  const loading = { ...full, defaultView: { performance: { ...performance, getEntriesByType: () => [{ loadEventEnd: 0 }] } } };
  assert.equal(readLoadState({ ownerDocument: loading }).sinceLoadMs, 0);
});

test('readViewportBox and readTopFrame report boxes the placement can use', () => {
  const location = { href: 'https://login.example/', origin: 'https://login.example' };
  const view = { innerWidth: 1280, innerHeight: 800 };
  const element = { getBoundingClientRect: () => ({ x: 5, y: 6, width: 7, height: 8 }),
    ownerDocument: { location, defaultView: view } };
  const own = readViewportBox(element);
  assert.deepEqual(own, { x: 5, y: 6, width: 7, height: 8, href: location.href, origin: location.origin,
    viewport: { width: 1280, height: 800 } });
  const styles = { 'border-left-width': '5px', 'padding-left': '3px', 'border-top-width': '5px', 'padding-top': '3px',
    'border-right-width': '5px', 'padding-right': '3px', 'border-bottom-width': '5px', 'padding-bottom': '3px' };
  const frame = { getBoundingClientRect: () => ({ x: 300, y: 200, width: 416, height: 316 }),
    getAttribute: () => 'https://api.login.example/form' };
  const saved = {};
  const globals = {
    document: { querySelectorAll: () => [frame] },
    location: { href: location.href },
    window: view,
    getComputedStyle: () => ({ getPropertyValue: name => styles[name] ?? '0px' }),
  };
  for (const [name, value] of Object.entries(globals)) {
    saved[name] = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
  }
  try {
    const top = readTopFrame();
    assert.deepEqual(top.frames, [{ origin: 'https://api.login.example', x: 308, y: 208, width: 400, height: 300 }]);
    assert.deepEqual(placeBox(own, top), { x: 5, y: 6, width: 7, height: 8, viewport: { width: 1280, height: 800 } });
    const inFrame = { ...own, href: 'https://api.login.example/form', origin: 'https://api.login.example',
      viewport: { width: 400, height: 300 } };
    assert.deepEqual(placeBox(inFrame, top), { x: 313, y: 214, width: 7, height: 8, viewport: { width: 1280, height: 800 } });
  } finally {
    for (const [name, descriptor] of Object.entries(saved)) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  }
});
