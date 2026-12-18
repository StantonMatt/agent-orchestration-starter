// Per-run CDP proxy: clients see and control only the tabs this run created.
//
// Several runs share one agent Chrome through the broker's Unix socket
// (agent_chrome_broker.mjs). Playwright attached there would adopt every tab,
// including other runs' tabs and the user's. This proxy serves one WebSocket on
// 127.0.0.1:<random>/<random token> per run and filters CDP:
//   - a target is "owned" when a client of this proxy created it with
//     Target.createTarget, when an owned page opened it (openerId), or when it
//     was auto-attached under an owned session (iframes, workers);
//   - attach/target events for other targets are dropped, and their auto-attach
//     sessions are resumed and detached at once, so they never wait on us;
//   - commands on other targets or their sessions are refused;
//   - browser-level commands are allowlisted; on sessions, Browser.*, cookie
//     reads/writes/wipes, cache wipes, download settings and Target.* beyond
//     the run's own sessions are refused; navigation and new tabs only to
//     http(s) and about:blank, new tabs only in contexts this run created.
// Downloads follow the broker's one browser-wide policy (the agent folder).
// Owned target IDs are reported through onOwned so the runner can close leftovers.
// Pointer moves: Playwright jumps the mouse to its target with one mouseMoved
// before a click or hover. Bot sensors score that, so a jump of 30 px or more
// with no button held becomes a short curved path (human-input.mjs) from the
// last known pointer position: extra mouseMoved events on our own ids, then
// the original command with its id. Later client messages wait their turn, so
// nothing is reordered.
// Playwright's hover() checks that its first mousemove hits the element; the
// path's first point doesn't, so hover retries once from on the element
// (a few hundred ms more). Clicks check mousedown, so they don't retry.
// Documents: the proxy reports each owned tab's main-frame document (its
// loaderId, from Page.frameNavigated) to a tracker shared by the run's
// connections, so the MCP front can tell when a tab has left the document a
// secret was filled into (see createDocuments).

import { randomBytes } from 'node:crypto';
import http from 'node:http';
import { createRequire } from 'node:module';
import net from 'node:net';
import { setTimeout as delay } from 'node:timers/promises';
import { createFramer, frame } from './agent_chrome_broker.mjs';
import { curvePath, startNear } from '../../delegate-work/scripts/human-input.mjs';

const BROWSER_METHODS = new Set([
  'Browser.getVersion', 'Browser.setDownloadBehavior',
  'Target.setAutoAttach', 'Target.setDiscoverTargets', 'Target.getTargets',
  'Target.getBrowserContexts', 'Target.createBrowserContext', 'Target.disposeBrowserContext',
  'Target.createTarget', 'Target.closeTarget', 'Target.activateTarget', 'Target.attachToTarget',
  'Target.detachFromTarget', 'Target.getTargetInfo', 'Browser.getWindowForTarget',
]);
// Commands that name a target or session; they must be ours.
const TARGET_PARAM = new Set(['Target.closeTarget', 'Target.activateTarget', 'Target.attachToTarget',
  'Browser.getWindowForTarget', 'Target.getTargetInfo']);
// Session-scoped commands that reach beyond the page: refused outright.
const SESSION_REFUSED = /^(?:Browser\.|Storage\.\w*Cookies$|Storage\.clearDataFor|Network\.(?:clearBrowserCookies|clearBrowserCache|getAllCookies|getCookies|setCookies?|deleteCookies)$|Page\.setDownloadBehavior$)/;
const SESSION_TARGET_ALLOWED = new Set(['Target.setAutoAttach', 'Target.detachFromTarget', 'Target.getTargetInfo']);
// Above Playwright's ids on shared sessions, below Chrome's 32-bit id limit.
const OWN_ID_BASE = 2 ** 30;
const ATTACH_DECISION_MS = 5000;
const JUMP_PX = 30;

// Only web pages and blank tabs: no javascript:, chrome:, file:, data:, devtools:.
export function allowedUrl(url) {
  if (url === undefined || url === '' || url === 'about:blank') return true;
  try { return ['http:', 'https:'].includes(new URL(url).protocol); } catch { return false; }
}

export function createOwnership({ onOwned = () => {} } = {}) {
  const owned = new Set();
  const contexts = new Set();
  const pending = new Set(); // in-flight createTarget requests, across connections
  const waiters = new Set();
  return {
    owned, contexts,
    add(id) {
      if (typeof id === 'string' && id && !owned.has(id)) { owned.add(id); onOwned(id, [...owned]); }
    },
    has: id => owned.has(id),
    begin(token) { pending.add(token); },
    end(token) {
      pending.delete(token);
      if (!pending.size) for (const wake of [...waiters]) wake();
    },
    // Resolve once no creation is in flight (or after the timeout).
    settled(timeoutMs = ATTACH_DECISION_MS) {
      if (!pending.size) return Promise.resolve();
      return new Promise(resolve => {
        const done = () => { clearTimeout(timer); waiters.delete(done); resolve(); };
        const timer = setTimeout(done, timeoutMs);
        waiters.add(done);
      });
    },
  };
}

// Which main-frame document each owned tab shows, and which documents held a
// filled secret. A document counts as clean only when it was loaded after the
// last fill: same-document changes (pushState, hash) keep the loaderId, and a
// history navigation (back/forward, including a back/forward-cache restore)
// can bring filled values back, so its document counts as filled too.
export function createDocuments() {
  const pages = new Set();
  const current = new Map(); // targetId -> main-frame loaderId
  const filled = new Set();  // loaderIds (or unknown:<targetId>) that held a secret
  const history = new Set(); // tabs whose next document comes from history
  let anyFill = false;
  const key = targetId => current.get(targetId) ?? `unknown:${targetId}`;
  return {
    opened(targetId) { pages.add(targetId); },
    closed(targetId) { pages.delete(targetId); current.delete(targetId); history.delete(targetId); },
    historyNavigation(targetId) { history.add(targetId); },
    navigated(targetId, loaderId, restored = false) {
      if (typeof loaderId !== 'string' || !loaderId) return;
      pages.add(targetId);
      current.set(targetId, loaderId);
      const fromHistory = history.delete(targetId) || restored;
      if (anyFill && fromHistory) filled.add(loaderId);
    },
    // Called when a secret is registered and after the sign-in tool finishes.
    // Returns the tabs whose document wasn't known yet, to mark again once it is.
    taint(targetIds = pages) {
      anyFill = true;
      for (const targetId of targetIds) filled.add(key(targetId));
      return [...targetIds].filter(targetId => !current.has(targetId));
    },
    // True when no tab of the run still shows a document that held a secret.
    clean() { return [...pages].every(targetId => !filled.has(key(targetId))); },
  };
}

// Decide whether a target is visible to this run, claiming popups of owned pages.
export function claimTarget(ownership, info) {
  if (!info || typeof info.targetId !== 'string') return false;
  if (ownership.has(info.targetId)) return true;
  if (info.type === 'page' && typeof info.openerId === 'string' && ownership.has(info.openerId)) {
    ownership.add(info.targetId);
    return true;
  }
  return false;
}

function refuse(id, sessionId, message) {
  const reply = { id, error: { code: -32000, message } };
  if (sessionId) reply.sessionId = sessionId;
  return reply;
}

// A pointer jump worth smoothing: mouseMoved, no button held, finite point.
function pointerMove(method, params) {
  return method === 'Input.dispatchMouseEvent' && params.type === 'mouseMoved' &&
    Number.isFinite(params.x) && Number.isFinite(params.y) &&
    (params.button ?? 'none') === 'none' && !params.buttons;
}

// One client connection. `toClient`/`toBrowser` send parsed messages.
// `pointers` (shared by a proxy's connections) maps a page to its last pointer
// position, so the sign-in tools' moves start where Playwright MCP left off.
export function createFilter({ ownership, toClient, toBrowser, log = () => {},
  pointers = new Map(), documents = createDocuments(), sleep = ms => delay(ms), random = Math.random }) {
  const requests = new Map(); // client id -> { method, params, sessionId }
  const sessions = new Map(); // allowed sessionId -> targetId (or parent session for children)
  const pageSessions = new Map(); // top-level page sessionId -> targetId
  const detaching = new Set(); // targets the client asked to detach from (not closed)
  let ownId = OWN_ID_BASE;
  const internal = new Set();
  const send = (method, params, sessionId) => {
    const id = ownId++;
    internal.add(id);
    toBrowser(sessionId ? { id, method, params, sessionId } : { id, method, params });
  };
  const hide = params => {
    if (params.waitingForDebugger) send('Runtime.runIfWaitingForDebugger', {}, params.sessionId);
    send('Target.detachFromTarget', { sessionId: params.sessionId });
  };

  // Called on receipt, before queued messages: a createTarget reply must settle
  // ownership even while an earlier attach event waits for it.
  function observe(message) {
    const request = message.id !== undefined ? requests.get(message.id) : undefined;
    if (request?.method !== 'Target.createTarget' || request.observed) return;
    request.observed = true;
    if (message.result?.targetId) ownership.add(message.result.targetId);
    ownership.end(request.token);
  }

  async function fromBrowser(message) {
    if (message.id !== undefined) {
      if (internal.delete(message.id)) return;
      const request = requests.get(message.id);
      requests.delete(message.id);
      if (request?.method === 'Target.createTarget') {
        if (!request.observed) {
          if (message.result?.targetId) ownership.add(message.result.targetId);
          ownership.end(request.token);
        }
      } else if (request?.method === 'Target.getTargets' && Array.isArray(message.result?.targetInfos)) {
        message.result.targetInfos = message.result.targetInfos.filter(info => claimTarget(ownership, info));
      } else if (request?.method === 'Target.attachToTarget' && message.result?.sessionId) {
        sessions.set(message.result.sessionId, request.params.targetId);
      } else if (request?.method === 'Target.createBrowserContext' && message.result?.browserContextId) {
        ownership.contexts.add(message.result.browserContextId);
      } else if (request?.method === 'Target.closeTarget' && message.result && !message.error) {
        documents.closed(request.params.targetId);
      } else if (request?.method === 'Page.close' && message.result && pageSessions.has(request.sessionId)) {
        documents.closed(pageSessions.get(request.sessionId));
      }
      toClient(message);
      return;
    }
    const { method, params = {}, sessionId } = message;
    if (sessionId) {
      if (!sessions.has(sessionId)) return; // a hidden session's late event
      if (method === 'Target.attachedToTarget') {
        // Iframes and workers auto-attached under an owned page belong to this run.
        sessions.set(params.sessionId, sessionId);
        ownership.add(params.targetInfo?.targetId);
      }
      else if (method === 'Target.detachedFromTarget') sessions.delete(params.sessionId);
      else if (method === 'Page.frameStartedNavigating' && pageSessions.get(sessionId) === params.frameId &&
        ['historyDifferentDocument', 'restore', 'restoreWithPost'].includes(params.navigationType))
        documents.historyNavigation(params.frameId); // a page's own history.back() too
      else if (method === 'Page.frameNavigated' && pageSessions.has(sessionId) && !params.frame?.parentId)
        documents.navigated(pageSessions.get(sessionId), params.frame?.loaderId, params.type === 'BackForwardCacheRestore');
      else if (['Target.targetCreated', 'Target.targetInfoChanged', 'Target.targetDestroyed', 'Target.targetCrashed']
        .includes(method) && !claimTarget(ownership, params.targetInfo ?? { targetId: params.targetId })) return;
      toClient(message);
      return;
    }
    if (method === 'Target.attachedToTarget') {
      let visible = claimTarget(ownership, params.targetInfo);
      if (!visible && params.targetInfo?.type === 'page') {
        // Chrome reports the attach before the createTarget reply; wait for it.
        await ownership.settled();
        visible = claimTarget(ownership, params.targetInfo);
      }
      if (!visible) { hide(params); return; }
      sessions.set(params.sessionId, params.targetInfo.targetId);
      if (params.targetInfo.type === 'page') {
        pageSessions.set(params.sessionId, params.targetInfo.targetId);
        documents.opened(params.targetInfo.targetId);
      }
      toClient(message);
      return;
    }
    if (method === 'Target.detachedFromTarget') {
      // A page detaching without being asked has closed (window.close() too).
      const target = pageSessions.get(params.sessionId);
      if (target && !detaching.delete(target)) documents.closed(target);
      pageSessions.delete(params.sessionId);
      if (!sessions.delete(params.sessionId)) return;
      toClient(message);
      return;
    }
    if (method?.startsWith('Target.')) {
      const info = params.targetInfo ?? (params.targetId ? { targetId: params.targetId } : null);
      if (info && !claimTarget(ownership, info)) return;
      toClient(message);
      return;
    }
    toClient(message); // Browser.download* and other browser-wide events
  }

  // While a path is being sent, later client messages queue behind it.
  // A closed connection drops its queue and sends nothing more.
  let queue = null, closed = false;
  function fromClient(message) {
    if (closed) return;
    if (queue) { queue.push(message); return; }
    handle(message);
  }
  async function smoothMove(message) {
    const { params, sessionId } = message;
    const page = sessions.get(sessionId);
    const to = { x: params.x, y: params.y };
    queue = [];
    try {
      const from = pointers.get(page) ?? startNear(to, random);
      const path = curvePath(from, to, random);
      for (const step of path.slice(0, -1)) {
        await sleep(step.delayMs);
        if (closed) return;
        send('Input.dispatchMouseEvent', { ...params, x: step.x, y: step.y }, sessionId);
      }
      await sleep(path.at(-1).delayMs);
    } catch { /* never hold the original back */ }
    if (closed) return;
    pointers.set(page, to);
    toBrowser(message);
    const waiting = queue;
    queue = null;
    for (const next of waiting) fromClient(next);
  }

  function handle(message) {
    const { id, method, params = {}, sessionId } = message;
    if (typeof id !== 'number' || typeof method !== 'string') return;
    if (sessionId) {
      if (!sessions.has(sessionId)) { toClient(refuse(id, sessionId, 'Session not owned by this run.')); return; }
      if (SESSION_REFUSED.test(method) || (method.startsWith('Target.') && !SESSION_TARGET_ALLOWED.has(method))) {
        log(`refused ${method} on a session`);
        toClient(refuse(id, sessionId, `${method} is not allowed through the agent Chrome proxy.`));
        return;
      }
      if (method === 'Target.getTargetInfo' && params.targetId !== undefined && !ownership.has(params.targetId)) {
        toClient(refuse(id, sessionId, 'Target not owned by this run.')); return;
      }
      if (method === 'Target.detachFromTarget' && !sessions.has(params.sessionId)) {
        toClient(refuse(id, sessionId, 'Session not owned by this run.')); return;
      }
      if (method === 'Target.detachFromTarget') detaching.add(pageSessions.get(params.sessionId) ?? params.targetId);
      if (method === 'Page.navigate' && !allowedUrl(params.url)) {
        toClient(refuse(id, sessionId, 'Only http(s) and about:blank pages are allowed.')); return;
      }
      requests.set(id, { method, params, sessionId });
      if (method === 'Page.navigateToHistoryEntry' && pageSessions.has(sessionId))
        documents.historyNavigation(pageSessions.get(sessionId));
      if (pointerMove(method, params)) {
        const last = pointers.get(sessions.get(sessionId));
        if (!last || Math.hypot(params.x - last.x, params.y - last.y) >= JUMP_PX) { smoothMove(message); return; }
      }
      if (method === 'Input.dispatchMouseEvent' && Number.isFinite(params.x) && Number.isFinite(params.y))
        pointers.set(sessions.get(sessionId), { x: params.x, y: params.y });
      toBrowser(message);
      return;
    }
    if (!BROWSER_METHODS.has(method)) {
      log(`refused ${method}`);
      toClient(refuse(id, undefined, `${method} is not allowed through the agent Chrome proxy.`));
      return;
    }
    if (method === 'Browser.setDownloadBehavior') {
      // Browser-wide, last caller wins: only the broker sets it (the agent download folder).
      toClient({ id, result: {} });
      return;
    }
    if (TARGET_PARAM.has(method) && params.targetId !== undefined && !ownership.has(params.targetId)) {
      toClient(refuse(id, undefined, 'Target not owned by this run.'));
      return;
    }
    if (method === 'Target.detachFromTarget' && !(params.sessionId ? sessions.has(params.sessionId) : ownership.has(params.targetId))) {
      toClient(refuse(id, undefined, 'Session not owned by this run.'));
      return;
    }
    if (method === 'Target.detachFromTarget') detaching.add(pageSessions.get(params.sessionId) ?? params.targetId);
    if (method === 'Target.disposeBrowserContext' && !ownership.contexts.has(params.browserContextId)) {
      toClient(refuse(id, undefined, 'Browser context not created by this run.'));
      return;
    }
    const request = { method, params };
    if (method === 'Target.createTarget') {
      if (!allowedUrl(params.url)) { toClient(refuse(id, undefined, 'Only http(s) and about:blank pages are allowed.')); return; }
      if (params.browserContextId !== undefined && !ownership.contexts.has(params.browserContextId)) {
        toClient(refuse(id, undefined, 'Browser context not created by this run.'));
        return;
      }
      // Each run gets its own window, so parallel runs never share a visible tab strip.
      if (!params.browserContextId) message.params = { ...params, newWindow: true };
      request.token = Symbol(method);
      ownership.begin(request.token);
    }
    requests.set(id, request);
    toBrowser(message);
  }

  function close() {
    closed = true;
    queue = null;
    for (const request of requests.values()) if (request.token) ownership.end(request.token);
    requests.clear();
  }
  return { observe, fromBrowser, fromClient, close, sessions };
}

// Connect to the broker socket; returns { send(obj), close(), onMessage, onClose }.
export function connectBroker(socketPath) {
  const socket = net.createConnection(socketPath);
  const handlers = { message: () => {}, close: () => {} };
  socket.on('data', createFramer(text => {
    let message;
    try { message = JSON.parse(text); } catch { return; }
    handlers.message(message);
  }));
  let closed = false;
  const end = () => { if (!closed) { closed = true; handlers.close(); } };
  socket.on('close', end);
  socket.on('error', end);
  return {
    send: message => { if (!socket.destroyed) socket.write(frame(message)); },
    close: () => socket.destroy(),
    on(event, handler) { handlers[event] = handler; },
  };
}

// `broker` is the broker's Unix socket path.
export async function startProxy({ broker, deps, onOwned, log = () => {}, documents = createDocuments() }) {
  const require = createRequire(`${deps}/package.json`);
  const { WebSocket, WebSocketServer } = require('ws');
  const ownership = createOwnership({ onOwned });
  const pointers = new Map();
  const token = randomBytes(18).toString('hex');
  const connections = new Set();
  // No HTTP routes: pages that find the port get 404 and nothing else.
  const server = http.createServer((request, response) => response.writeHead(404).end());
  const wss = new WebSocketServer({ noServer: true, maxPayload: 512 * 1024 * 1024, perMessageDeflate: false });
  server.on('upgrade', (request, socket, head) => {
    // Browsers always send Origin on WebSocket upgrades; CDP clients don't.
    if (request.headers.origin !== undefined || request.url !== `/${token}`) { socket.destroy(); return; }
    wss.handleUpgrade(request, socket, head, client => {
      const browser = connectBroker(broker);
      const toBrowser = message => browser.send(message);
      const toClient = message => { if (client.readyState === WebSocket.OPEN) client.send(JSON.stringify(message)); };
      const filter = createFilter({ ownership, toClient, toBrowser, log, pointers, documents });
      const connection = { client, browser };
      connections.add(connection);
      let chain = Promise.resolve();
      // Keep Chrome's order even while an attach waits for a createTarget reply.
      browser.on('message', message => {
        filter.observe(message);
        chain = chain.then(() => filter.fromBrowser(message)).catch(() => {});
      });
      client.on('message', data => {
        let message;
        try { message = JSON.parse(data.toString()); } catch { return; }
        filter.fromClient(message);
      });
      const end = () => {
        filter.close();
        connections.delete(connection);
        if (client.readyState <= WebSocket.OPEN) client.close();
        browser.close();
      };
      client.on('close', end); browser.on('close', end);
      client.on('error', end);
    });
  });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  const port = server.address().port;
  return {
    endpoint: `ws://127.0.0.1:${port}/${token}`,
    port,
    ownership,
    documents,
    async close() {
      for (const { client, browser } of connections) { client.terminate(); browser.close(); }
      wss.close();
      await new Promise(resolve => server.close(() => resolve()));
    },
  };
}
