/*
 * Person-like pacing and pointer paths for sign-ins, shared by the Codex
 * Chrome helpers (type-fill.mjs, agent-chrome.mjs) and the agent Chrome
 * (vault_signin.mjs, cdp_proxy.mjs). Bot sensors such as Akamai's want time
 * to report after a page loads, and they score mouse movement; logins must
 * stay quick, so every pause here is short and bounded.
 */
import { setTimeout as delay } from 'node:timers/promises';

export const SETTLE_MS = [1000, 2000]; // after a recent load, before the first fill
export const BETWEEN_FILLS_MS = [150, 500];
export const RECENT_LOAD_MS = 2000; // a page loaded longer ago gets no settle pause
export const LOAD_WAIT_MS = 5000; // most we wait for the load to finish
export const MOVE_MS = [150, 400];
export const MOVE_STEPS = [5, 8];
const PAGE_MEMORY_MS = 10 * 60 * 1000;
const POLL_MS = 100;

export const between = ([low, high], random = Math.random) => low + random() * (high - low);

/*
 * pace(read) runs before a fill. read() resolves to { key, complete,
 * sinceLoadMs } for the field's document (key: one value per document), or
 * null when the page can't be read, which skips pacing. The first fill on a
 * document waits for the load (at most LOAD_WAIT_MS), then until a random
 * 1.0-2.0 s after it, which is no wait at all once the load is over 2 s old.
 * Later fills on the same document pause 150-500 ms.
 */
export function createPacer({ sleep = ms => delay(ms), random = Math.random, now = () => Date.now() } = {}) {
  const seen = new Map(); // document key -> last fill time
  const readSafely = async read => { try { return await read(); } catch { return null; } };
  return async function pace(read) {
    for (const [key, at] of seen) if (now() - at > PAGE_MEMORY_MS) seen.delete(key);
    let page = await readSafely(read);
    if (!page || typeof page.key !== 'string') return 0;
    let waited = 0;
    if (seen.has(page.key)) {
      waited = between(BETWEEN_FILLS_MS, random);
      await sleep(waited);
    } else {
      while (!page.complete && waited < LOAD_WAIT_MS) {
        await sleep(POLL_MS);
        waited += POLL_MS;
        const next = await readSafely(read);
        if (!next || next.key !== page.key) break;
        page = next;
      }
      const since = Number.isFinite(page.sinceLoadMs) && page.complete ? page.sinceLoadMs : 0;
      const settle = Math.max(0, between(SETTLE_MS, random) - since);
      if (settle > 0) { await sleep(settle); waited += settle; }
    }
    seen.set(page.key, now());
    return waited;
  };
}

// Runs in the field's frame: its document's load state. Stringified for
// evaluate(), so it must stay self-contained. The Codex plugin's read-only
// evaluate scope has no performance (or frameElement, parent, real top); there
// the key is the document's URL and the load age is unknown (sinceLoadMs
// undefined), so a first fill settles the full 1-2 s. Real pages (agent
// Chrome's Playwright) report the age, and an old page gets no wait.
export function readLoadState(element) {
  const doc = element?.ownerDocument ?? document;
  const perf = doc.defaultView?.performance;
  const nav = typeof perf?.getEntriesByType === 'function' ? perf.getEntriesByType('navigation')[0] : undefined;
  const complete = doc.readyState === 'complete';
  if (!perf || !nav) return { key: `url|${doc.location.href}`, complete };
  const end = nav.loadEventEnd ?? 0;
  return { key: `${perf.timeOrigin}|${doc.location.origin}`, complete, sinceLoadMs: end > 0 ? perf.now() - end : 0 };
}

// A random point well inside a box ({ x, y, width, height }), away from the edges.
export function pointInBox(box, random = Math.random) {
  return { x: box.x + box.width * between([0.3, 0.7], random), y: box.y + box.height * between([0.35, 0.65], random) };
}

// Where a pointer with no known position starts: 150-400 px from the target.
export function startNear(to, random = Math.random) {
  const angle = random() * 2 * Math.PI, distance = between([150, 400], random);
  return { x: Math.max(1, to.x + Math.cos(angle) * distance), y: Math.max(1, to.y + Math.sin(angle) * distance) };
}

/*
 * A short, slightly curved path from `from` to `to`: 5-8 points after the
 * start, on a quadratic curve bowed sideways by 8-20% of the distance, with
 * eased timing that totals 150-400 ms. Returns [{ x, y, delayMs }]; delayMs
 * is the wait before that point, and the last point is exactly `to`.
 */
export function curvePath(from, to, random = Math.random) {
  const steps = MOVE_STEPS[0] + Math.floor(random() * (MOVE_STEPS[1] - MOVE_STEPS[0] + 1));
  const total = between(MOVE_MS, random);
  const dx = to.x - from.x, dy = to.y - from.y;
  const length = Math.hypot(dx, dy) || 1;
  const bow = length * between([0.08, 0.2], random) * (random() < 0.5 ? -1 : 1);
  const control = { x: (from.x + to.x) / 2 - (dy / length) * bow, y: (from.y + to.y) / 2 + (dx / length) * bow };
  // Ease in and out: slower near both ends, like a hand.
  const ease = t => (1 - Math.cos(Math.PI * t)) / 2;
  const weights = Array.from({ length: steps }, (_, i) => ease((i + 1) / steps) - ease(i / steps));
  // Each step's time is weighted toward the middle being quicker.
  const times = weights.map(w => 1 / (w + 0.05));
  const scale = total / times.reduce((sum, t) => sum + t, 0);
  return Array.from({ length: steps }, (_, i) => {
    const t = ease((i + 1) / steps);
    const point = i === steps - 1 ? { x: to.x, y: to.y } : {
      x: (1 - t) ** 2 * from.x + 2 * (1 - t) * t * control.x + t ** 2 * to.x,
      y: (1 - t) ** 2 * from.y + 2 * (1 - t) * t * control.y + t ** 2 * to.y,
    };
    return { ...point, delayMs: times[i] * scale };
  });
}

// Runs in the element's frame: its box in that frame's viewport, the frame's
// URL, origin and viewport size. Uses only what the Codex plugin's read-only
// evaluate scope offers (wrapped document, location and window, where
// window.top is the frame itself and there is no frameElement), so the frame's
// place in the tab is worked out from the top frame (readTopFrame).
export function readViewportBox(element) {
  const rect = element.getBoundingClientRect();
  const doc = element.ownerDocument;
  const view = doc.defaultView ?? window;
  return { x: rect.x, y: rect.y, width: rect.width, height: rect.height,
    href: doc.location.href, origin: doc.location.origin,
    viewport: { width: view.innerWidth, height: view.innerHeight } };
}

// Runs in the top frame (tab.playwright.evaluate): its URL and viewport, and
// each iframe's content box (inside borders and padding) with its src origin.
export function readTopFrame() {
  const px = (style, name) => Number.parseFloat(style.getPropertyValue(name)) || 0;
  const frames = Array.from(document.querySelectorAll('iframe, frame'), frame => {
    const box = frame.getBoundingClientRect(), style = getComputedStyle(frame);
    const left = px(style, 'border-left-width') + px(style, 'padding-left');
    const top = px(style, 'border-top-width') + px(style, 'padding-top');
    let origin = null;
    try { origin = new URL(frame.getAttribute('src') || 'about:blank', location.href).origin; } catch { /* no origin */ }
    return { origin, x: box.x + left, y: box.y + top,
      width: box.width - left - px(style, 'border-right-width') - px(style, 'padding-right'),
      height: box.height - top - px(style, 'border-bottom-width') - px(style, 'padding-bottom') };
  });
  return { href: location.href, viewport: { width: window.innerWidth, height: window.innerHeight }, frames };
}

// Human-check widgets by frame address: the checkbox frames of reCAPTCHA,
// hCaptcha and Cloudflare Turnstile, and the `-challenge` frames that hold an
// image, audio or puzzle test only a person may solve. An invisible reCAPTCHA
// has no checkbox, so it is not one. Shared by both Chrome routes.
export function checkFrameKind(address) {
  let url;
  try { url = new URL(address); } catch { return null; }
  const google = /^(www\.)?(google\.com|recaptcha\.net)$/.test(url.hostname) && url.pathname.includes('/recaptcha/');
  if (google && url.pathname.endsWith('/anchor')) return url.searchParams.get('size') === 'invisible' ? null : 'recaptcha';
  if (google && url.pathname.endsWith('/bframe')) return 'recaptcha-challenge';
  if (/(^|\.)hcaptcha\.com$/.test(url.hostname)) {
    const frame = new URLSearchParams(url.hash.slice(1)).get('frame');
    return frame === 'checkbox' ? 'hcaptcha' : frame === 'challenge' ? 'hcaptcha-challenge' : null;
  }
  return url.hostname === 'challenges.cloudflare.com' ? 'turnstile' : null;
}
// The field each widget fills with its token once it passes.
export const CHECK_TOKEN = { recaptcha: 'g-recaptcha-response', hcaptcha: 'h-captcha-response', turnstile: 'cf-turnstile-response' };

// Runs in the top frame (tab.playwright.evaluate, so self-contained): every
// iframe's address, title and box, whether it is shown, and which checks'
// tokens arrived. Turnstile's iframe sits in a closed shadow root, so its
// token input's container stands in for it.
export function readPageFrames(tokenNames) {
  const shown = element => {
    for (let node = element; node; node = node.parentElement) {
      const style = getComputedStyle(node);
      if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
    }
    const box = element.getBoundingClientRect();
    return box.width > 1 && box.height > 1;
  };
  const boxOf = element => {
    const box = element.getBoundingClientRect();
    return { x: Math.round(box.x), y: Math.round(box.y), width: Math.round(box.width), height: Math.round(box.height) };
  };
  const frames = Array.from(document.querySelectorAll('iframe, frame'), element => {
    let src = '';
    try { src = new URL(element.getAttribute('src') || 'about:blank', location.href).href; } catch { /* unparsable */ }
    return { src, title: element.getAttribute('title') || element.getAttribute('name') || '', box: boxOf(element), shown: shown(element) };
  });
  for (const input of document.getElementsByName('cf-turnstile-response')) {
    const host = input.parentElement;
    if (!host) continue;
    // The widget's own box (the shadow host beside the input), not a wide container.
    const widget = Array.from(host.children).find(child => child !== input && child.getBoundingClientRect().width > 1) ?? host;
    frames.push({ src: 'https://challenges.cloudflare.com/', title: 'Cloudflare Turnstile', box: boxOf(widget), shown: shown(widget) });
  }
  const tokens = tokenNames.filter(name => Array.from(document.getElementsByName(name))
    .some(element => typeof element.value === 'string' && element.value.length > 0));
  return { frames, tokens, viewport: { width: innerWidth, height: innerHeight } };
}

// Runs in the top frame: does a click at [x, y] land on a human-check widget
// (its iframe, or Turnstile's container), not on something covering it?
export function hitsCheck([x, y]) {
  const hit = document.elementFromPoint(x, y);
  if (!hit) return false;
  if (hit.tagName === 'IFRAME') return /\/recaptcha\/|hcaptcha\.com|challenges\.cloudflare\.com/.test(hit.getAttribute('src') || '');
  return Array.from(document.getElementsByName('cf-turnstile-response')).some(input => input.parentElement?.contains(hit));
}

// Place an element's frame-relative box (readViewportBox) in the tab's
// viewport (readTopFrame), or null when that can't be shown. The frame is the
// top frame when its URL and viewport size match the top's. Otherwise it is
// the one top-level iframe whose src origin and content-box size match the
// frame; nested frames, or several matches, give null.
export function placeBox(own, top) {
  if (!own || !top || ![own.x, own.y, own.width, own.height].every(Number.isFinite)) return null;
  const sameSize = (a, b) => Math.abs(a.width - b.width) <= 1 && Math.abs(a.height - b.height) <= 1;
  if (!own.viewport || !top.viewport) return null;
  const box = { x: own.x, y: own.y, width: own.width, height: own.height, viewport: top.viewport };
  if (own.href === top.href && sameSize(own.viewport, top.viewport)) return box;
  const matches = (top.frames ?? []).filter(frame => frame?.origin === own.origin && sameSize(frame, own.viewport));
  if (matches.length !== 1) return null;
  return { ...box, x: own.x + matches[0].x, y: own.y + matches[0].y };
}

/*
 * The Codex Chrome plugin's mouse: tab.cua.move({ x, y }) in viewport CSS
 * pixels (docs/api.json, CUAAPI.move). moveTo(tab, locator) moves along a
 * curve to a random point inside the locator's element and returns that
 * point, or null when it can't place the element (placeBox: AX indices have
 * no coordinates, nested or ambiguous iframes, off-screen) or the plugin has
 * no mouse. Best effort: callers type
 * or click either way.
 */
export function createPluginMouse({ sleep = ms => delay(ms), random = Math.random, now = () => performance.now() } = {}) {
  const last = new Map();
  const keyOf = tab => (typeof tab?.id === 'string' && tab.id ? tab.id : tab);
  async function boxOf(tab, target) {
    if (!target || typeof target.evaluate !== 'function' || 'ax' in target) return null;
    if (typeof tab?.playwright?.evaluate !== 'function') return null;
    return placeBox(await target.evaluate(readViewportBox), await tab.playwright.evaluate(readTopFrame));
  }
  async function moveTo(tab, target) {
    try {
      if (typeof tab?.cua?.move !== 'function') return null;
      const box = await boxOf(tab, target);
      if (!box || !(box.width > 0 && box.height > 0)) return null;
      const spot = pointInBox(box, random);
      return await moveToPoint(tab, { x: Math.round(spot.x), y: Math.round(spot.y) }, box.viewport);
    } catch { return null; }
  }
  // Along a curve to a viewport point; null when it is outside the viewport.
  async function moveToPoint(tab, to, { width, height } = {}) {
    try {
      if (typeof tab?.cua?.move !== 'function') return null;
      if (!(to.x >= 0 && to.y >= 0 && to.x < width && to.y < height)) return null;
      const start = last.get(keyOf(tab)) ?? startNear(to, random);
      const from = { x: Math.min(start.x, width - 1), y: Math.min(start.y, height - 1) };
      let mark = now();
      for (const step of curvePath(from, to, random)) {
        const wait = step.delayMs - (now() - mark);
        if (wait > 0) await sleep(wait);
        mark = now();
        await tab.cua.move({ x: Math.round(step.x), y: Math.round(step.y) });
      }
      last.set(keyOf(tab), to);
      return to;
    } catch { return null; }
  }
  return { moveTo, moveToPoint };
}
