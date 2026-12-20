if (typeof importScripts === 'function') importScripts('read.js', 'sites.js');

const api = globalThis.browser || globalThis.chrome;
const PAGE = 'https://music.youtube.com/history?hl=en';
let checking = null;
let connecting = null;
let line = Promise.resolve();

const load = (...keys) => api.storage.local.get(keys);
const keep = (values) => api.storage.local.set(values);

async function fingerprint(text) {
  const bytes = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)));
  return [...bytes].map((b) => b.toString(16).padStart(2, '0')).join('');
}

function midnight() {
  const now = new Date();
  return Math.floor(new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000);
}

async function tell(server, token, path, body) {
  return fetch(server + path, {
    method: 'POST', credentials: 'omit', signal: AbortSignal.timeout(25000),
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` }, body: JSON.stringify(body),
  });
}

async function readHistory() {
  let res;
  try {
    res = await fetch(PAGE, { credentials: 'include', cache: 'no-store', signal: AbortSignal.timeout(25000) });
  } catch {
    return { problem: 'youtube' };
  }
  if (!res.ok) return { problem: res.status === 429 ? 'busy' : 'youtube', detail: `YouTube Music answered ${res.status}` };
  if (!res.url.startsWith('https://music.youtube.com/')) return { problem: 'signedout' };
  try {
    const page = readPage(await res.text());
    return page.signedIn ? page : { problem: 'signedout' };
  } catch (e) {
    return { problem: 'unreadable', detail: e instanceof Unreadable ? `Missing: ${e.message}` : String(e) };
  }
}

async function send(saved, page, change) {
  const account = await fingerprint(page.who);
  const songs = JSON.stringify(page.songs);
  const list = await fingerprint(account + songs);
  const body = { account, midnight: midnight() };
  if (change) body.switch = true;
  if (saved.starting) body.start = true;
  const full = { ...body, songs: page.songs };
  let reply;
  let res;
  try {
    res = await tell(saved.server, saved.token, '/api/extension/ytmusic', !change && !saved.starting && saved.list === list ? { ...body, same: true } : full);
    if (res.ok) reply = await res.json();
    if (reply && !reply.kept && !change && saved.list === list) {
      res = await tell(saved.server, saved.token, '/api/extension/ytmusic', full);
      reply = res.ok ? await res.json() : null;
    }
  } catch {
    return { problem: 'server' };
  }
  if (res.status === 401) return { problem: 'disconnected' };
  if (res.status === 409) return { problem: 'account' };
  if (res.status === 410) return { off: true };
  if (!res.ok || !reply || !reply.ok) return { problem: 'server', detail: `Nowheard answered ${res.status}` };
  return { list: reply.kept ? list : '', next: reply.next, added: reply.added || 0 };
}

async function check(change) {
  const saved = await load('server', 'token', 'list', 'failures', 'music', 'starting');
  if (!saved.server || !saved.token || saved.music === false) return;
  const page = await readHistory();
  const result = page.problem ? page : await send(saved, page, change);
  const now = await load('token', 'music', 'sent');
  if (now.token !== saved.token || now.music === false) return;
  if (result.off) {
    await keep({ music: false, problem: '', latest: null });
    show(false);
    return;
  }
  if (result.problem) {
    const failures = (saved.failures || 0) + 1;
    await keep({ problem: result.problem, detail: result.detail || '', failures, tried: Date.now() });
    plan(result.problem === 'disconnected' ? 1800 : Math.min(1800, 30 * 2 ** Math.min(6, failures)));
    show(failures > 2 || !['server', 'youtube', 'busy'].includes(result.problem));
    return;
  }
  const top = page.songs[0];
  await keep({
    problem: '', detail: '', failures: 0, starting: false, list: result.list, tried: Date.now(), checked: Date.now(), sent: (now.sent || 0) + result.added,
    latest: top ? { title: top.title, artist: top.artists.join(', '), cover: top.cover, day: top.day } : null,
  });
  plan(result.next);
  show(false);
}

function plan(wait) {
  api.alarms.create('check', { delayInMinutes: Math.max(30, wait || 30) / 60, periodInMinutes: 5 });
}

function show(problem) {
  api.action.setBadgeBackgroundColor({ color: '#F33809' });
  api.action.setBadgeText({ text: problem ? '!' : '' });
}

function run(change) {
  if (checking && change) return checking.then(() => run(true));
  checking = checking || check(change).finally(() => { checking = null; });
  return checking;
}

function connect() {
  connecting = connecting || begin().finally(() => { connecting = null; });
  return connecting;
}

async function begin() {
  const { waiting } = await load('waiting');
  if (!waiting) return;
  const allowed = await api.permissions.contains({ origins: places(waiting.server) });
  if (!allowed) return;
  const { sites } = await load('sites');
  await api.storage.local.clear();
  await keep({ server: waiting.server, token: waiting.token, name: waiting.name || '', sent: 0, music: true, starting: true, sites: sites || {} });
  await arrange();
  await run();
}

function places(server) {
  const url = new URL(server);
  return ['https://music.youtube.com/*', `${url.protocol}//${url.hostname}/*`];
}

async function leave() {
  const { server, token } = await load('server', 'token');
  await api.alarms.clear('check');
  await api.storage.local.clear();
  await arrange();
  await api.permissions.remove({ origins: SITES.flatMap((x) => x.places) }).catch(() => {});
  show(false);
  if (!server) return;
  try {
    await tell(server, token, '/api/extension/leave', {});
  } catch {}
  const host = places(server)[1];
  if (!host.includes('music.youtube.com')) await api.permissions.remove({ origins: [host] }).catch(() => {});
}

async function allowedSites() {
  const { sites, token } = await load('sites', 'token');
  const out = [];
  for (const site of SITES) {
    if (token && (sites || {})[site.id] && await api.permissions.contains({ origins: site.places })) out.push(site);
  }
  return out;
}

async function arrange() {
  const places = (await allowedSites()).flatMap((s) => s.places);
  const before = await api.scripting.getRegisteredContentScripts();
  if (before.length) await api.scripting.unregisterContentScripts();
  if (!places.length) return;
  const common = { matches: places, runAt: 'document_start', allFrames: false };
  await api.scripting.registerContentScripts([{ ...common, id: 'listen', js: ['listen.js'] }, { ...common, id: 'page', js: ['page.js'], world: 'MAIN' }]);
  for (const tab of await api.tabs.query({ url: places })) {
    api.scripting.executeScript({ target: { tabId: tab.id }, files: ['listen.js'] })
      .then(() => api.scripting.executeScript({ target: { tabId: tab.id }, files: ['page.js'], world: 'MAIN' })).catch(() => {});
  }
}

function inLine(work) {
  const next = line.then(work, work);
  line = next.catch(() => {});
  return next;
}

async function site({ id, on }) {
  const one = SITES.find((s) => s.id === id);
  if (!one) return;
  const { sites } = await load('sites');
  await keep({ sites: { ...sites, [id]: on === true } });
  if (on !== true) await api.permissions.remove({ origins: one.places }).catch(() => {});
  await arrange();
}

async function music({ on }) {
  await keep({ music: on === true, starting: on === true, list: '', problem: '', detail: '', failures: 0, ...(on ? {} : { latest: null }) });
  show(false);
  if (on) return run();
  const { server, token } = await load('server', 'token');
  return tell(server, token, '/api/extension/leave', { only: 'ytmusic' }).catch(() => {});
}

async function heard({ song }, sender) {
  const from = siteAt(sender.url);
  if (!from || !(await allowedSites()).includes(from)) return null;
  const play = { ...song, site: from.id };
  if (song.event === 'playing') {
    await post([play]);
  } else {
    await inLine(async () => {
      const { queue } = await load('queue');
      await keep({ queue: [...(queue || []), play].slice(-500) });
    });
    await flush();
  }
  const { rule } = await load('rule');
  return { rule };
}

async function post(plays) {
  const { server, token } = await load('server', 'token');
  if (!server || !token) return false;
  try {
    const res = await tell(server, token, '/api/extension/web', { plays });
    if (res.status === 401) {
      await keep({ problem: 'disconnected', detail: '' });
      show(true);
    }
    if (res.status === 400 || res.status === 413) return true;
    if (!res.ok) return false;
    const d = await res.json();
    if (d.rule) await keep({ rule: d.rule });
    if (d.added) await inLine(async () => keep({ sent: ((await load('sent')).sent || 0) + d.added }));
    return true;
  } catch {
    return false;
  }
}

let flushing = null;
function flush() {
  flushing = flushing || (async () => {
    for (;;) {
      const { queue } = await load('queue');
      const some = (queue || []).slice(0, 50);
      if (!some.length || !(await post(some))) return;
      await inLine(async () => keep({ queue: ((await load('queue')).queue || []).slice(some.length) }));
    }
  })().finally(() => { flushing = null; });
  return flushing;
}

const jobs = {
  wait: (m) => keep({ waiting: { server: m.server, token: m.token, name: m.name } }),
  connect,
  check: async () => { await flush(); await run(); },
  site,
  music,
  change: () => run(true),
  leave,
};

api.runtime.onMessage.addListener((m, sender, reply) => {
  if (sender.id !== api.runtime.id) return false;
  const own = (sender.url || '').startsWith(api.runtime.getURL(''));
  if (!own && sender.tab && m.job === 'heard') {
    heard(m, sender).then(reply, () => reply(null));
    return true;
  }
  if (!own || !Object.hasOwn(jobs, m.job)) return false;
  Promise.resolve(jobs[m.job](m)).then(() => reply({ ok: true }), (e) => reply({ ok: false, error: String(e) }));
  return true;
});
api.permissions.onAdded.addListener(() => { connect(); arrange(); });
api.permissions.onRemoved.addListener(() => arrange());
api.alarms.onAlarm.addListener((a) => { if (a.name === 'check') { run(); flush(); } });
api.runtime.onStartup.addListener(() => { run(); flush(); });
api.runtime.onInstalled.addListener(() => { arrange(); run(); });
