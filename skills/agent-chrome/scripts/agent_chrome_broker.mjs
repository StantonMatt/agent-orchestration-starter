#!/usr/bin/env node
// The agent Chrome's only DevTools endpoint: Chrome's debugging pipe, shared
// over a Unix socket in a 0700 directory. No TCP port, so pages (and the runs'
// own tabs) cannot reach /json, the inspector or other tabs.
//
//   node agent_chrome_broker.mjs --socket PATH --chrome BINARY [--downloads DIR] -- <chrome flags>
//
// It is the service's main process: it starts Chrome with --remote-debugging-pipe
// and Chrome exits when the broker (and so the pipe) goes away. Both the pipe and
// the socket carry NUL-terminated JSON. Each socket client gets its own browser
// session (Target.attachToBrowserTarget); its session-less commands are sent on
// that session and replies come back without it, so a client sees an ordinary
// browser connection. Clients may only use sessions they own. Downloads go to
// one browser-wide folder the broker sets on its own root session (Chrome
// reverts a client's setting when that client leaves). No npm packages.

import { spawn } from 'node:child_process';
import { chmodSync, mkdirSync, openSync, rmSync, statSync } from 'node:fs';
import net from 'node:net';
import { dirname } from 'node:path';

export const REFUSED = new Set(['Browser.close', 'Browser.crash', 'Browser.crashGpuProcess',
  'Target.attachToBrowserTarget', 'Target.exposeDevToolsProtocol', 'Browser.setDownloadBehavior']);
export const downloadPolicy = downloadPath => ({ behavior: 'allow', downloadPath });
const CLIENT_BUFFER_LIMIT = 256 * 1024 * 1024;
// Root-session ids: only the broker sends on the root session. Chrome wants 32-bit ids.
const OWN_ID_BASE = 1;

// Split a byte stream into NUL-terminated messages. Buffers, because one
// screenshot reply can be several MB and arrive in many chunks.
export function createFramer(onMessage) {
  let chunks = [], size = 0;
  return chunk => {
    let start = 0, end;
    while ((end = chunk.indexOf(0, start)) !== -1) {
      const piece = chunk.subarray(start, end);
      const whole = chunks.length ? Buffer.concat([...chunks, piece], size + piece.length) : piece;
      chunks = []; size = 0;
      onMessage(whole.toString('utf8'));
      start = end + 1;
    }
    if (start < chunk.length) { const rest = chunk.subarray(start); chunks.push(rest); size += rest.length; }
  };
}
export const frame = message => (typeof message === 'string' ? message : JSON.stringify(message)) + '\0';

// Routing between Chrome (one pipe) and many clients. `sendChrome(obj)` writes to
// the pipe; each client is { send(obj), close() }.
export function createRouter({ sendChrome, log = () => {} }) {
  let ownId = OWN_ID_BASE;
  const pending = new Map();      // broker command id -> callback
  const owners = new Map();       // sessionId -> client state
  const clients = new Set();

  const command = (method, params = {}) => new Promise(resolve => {
    const id = ownId++;
    pending.set(id, resolve);
    sendChrome({ id, method, params });
  });

  function connect(client) {
    const state = { client, root: null, sessions: new Set(), queue: [], closed: false };
    clients.add(state);
    command('Target.attachToBrowserTarget').then(reply => {
      const root = reply?.result?.sessionId;
      if (!root || state.closed) {
        if (root) sendChrome({ id: ownId++, method: 'Target.detachFromTarget', params: { sessionId: root } });
        if (!root) client.close();
        return;
      }
      state.root = root;
      state.sessions.add(root);
      owners.set(root, state);
      for (const message of state.queue.splice(0)) fromClient(state, message);
    });
    return state;
  }

  const refuse = (state, message, reason) => {
    const reply = { id: message.id, error: { code: -32000, message: reason } };
    if (message.sessionId) reply.sessionId = message.sessionId;
    state.client.send(reply);
  };

  function fromClient(state, message) {
    if (state.closed || typeof message?.id !== 'number' || typeof message.method !== 'string') return;
    if (!state.root) { state.queue.push(message); return; }
    if (REFUSED.has(message.method)) return refuse(state, message, `${message.method} is not allowed.`);
    if (['Target.setAutoAttach', 'Target.attachToTarget'].includes(message.method) && message.params?.flatten !== true)
      return refuse(state, message, 'Only flattened sessions are supported.');
    if (message.sessionId === undefined) message = { ...message, sessionId: state.root };
    else if (!state.sessions.has(message.sessionId)) return refuse(state, message, 'Session not owned by this connection.');
    sendChrome(message);
  }

  function fromChrome(message) {
    if (message.sessionId === undefined) {
      // The broker's own replies; root-session events are nobody's business.
      if (message.id !== undefined && pending.has(message.id)) {
        const resolve = pending.get(message.id);
        pending.delete(message.id);
        resolve(message);
      }
      return;
    }
    const state = owners.get(message.sessionId);
    if (!state) return;
    if (message.method === 'Target.attachedToTarget' && message.params?.sessionId) {
      state.sessions.add(message.params.sessionId);
      owners.set(message.params.sessionId, state);
    } else if (message.method === 'Target.detachedFromTarget' && message.params?.sessionId) {
      state.sessions.delete(message.params.sessionId);
      owners.delete(message.params.sessionId);
    }
    if (message.sessionId === state.root) {
      const { sessionId, ...rest } = message;
      message = rest;
    }
    state.client.send(message);
  }

  function disconnect(state) {
    if (state.closed) return;
    state.closed = true;
    clients.delete(state);
    for (const session of state.sessions) owners.delete(session);
    // Detaching the browser session also detaches the sessions under it.
    if (state.root) sendChrome({ id: ownId++, method: 'Target.detachFromTarget', params: { sessionId: state.root } });
  }

  return { connect, fromClient, fromChrome, disconnect, command, clients };
}

function parseArgs(argv) {
  const split = argv.indexOf('--');
  const own = split === -1 ? argv : argv.slice(0, split);
  const args = { chromeArgs: split === -1 ? [] : argv.slice(split + 1) };
  for (let i = 0; i < own.length; i++) args[own[i].replace(/^--/, '').replaceAll('-', '_')] = own[++i];
  if (!args.socket || !args.chrome) throw new Error('--socket and --chrome are required');
  return args;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  mkdirSync(dirname(args.socket), { recursive: true, mode: 0o700 });
  chmodSync(dirname(args.socket), 0o700);
  if (statSync(dirname(args.socket)).uid !== process.getuid()) throw new Error('socket directory is not ours');
  const log = args.log ? openSync(args.log, 'a', 0o600) : 'ignore';
  const chrome = spawn(args.chrome, [...args.chromeArgs, '--remote-debugging-pipe'],
    { stdio: ['ignore', log, log, 'pipe', 'pipe'] });
  const toChrome = chrome.stdio[3], fromChromePipe = chrome.stdio[4];
  const router = createRouter({ sendChrome: message => toChrome.write(frame(message)) });
  if (args.downloads) {
    mkdirSync(args.downloads, { recursive: true, mode: 0o700 });
    router.command('Browser.setDownloadBehavior', downloadPolicy(args.downloads));
  }
  fromChromePipe.on('data', createFramer(text => {
    let message;
    try { message = JSON.parse(text); } catch { return; }
    router.fromChrome(message);
  }));
  toChrome.on('error', () => {});

  rmSync(args.socket, { force: true });
  const server = net.createServer(socket => {
    const client = {
      send(message) {
        if (socket.destroyed) return;
        if (socket.writableLength > CLIENT_BUFFER_LIMIT) { socket.destroy(); return; } // too slow
        socket.write(frame(message));
      },
      close() { socket.destroy(); },
    };
    const state = router.connect(client);
    socket.on('data', createFramer(text => {
      let message;
      try { message = JSON.parse(text); } catch { return; }
      router.fromClient(state, message);
    }));
    const end = () => router.disconnect(state);
    socket.on('close', end);
    socket.on('error', end);
  });
  const oldMask = process.umask(0o177);
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(args.socket, resolve); });
  process.umask(oldMask);
  chmodSync(args.socket, 0o600);

  let exiting = false;
  const finish = code => {
    if (exiting) return;
    exiting = true;
    server.close();
    rmSync(args.socket, { force: true });
    process.exit(code);
  };
  chrome.on('exit', code => finish(code ?? 1));
  const shutdown = async () => {
    // Close Chrome cleanly so it saves its session and cookies, then exit.
    router.command('Browser.close');
    setTimeout(() => { chrome.kill('SIGKILL'); finish(0); }, 15000).unref();
  };
  for (const signal of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(signal, shutdown);
}

if (process.argv[1]?.endsWith('agent_chrome_broker.mjs')) {
  main().catch(error => { process.stderr.write(`agent_chrome_broker: ${error?.message ?? error}\n`); process.exit(1); });
}
