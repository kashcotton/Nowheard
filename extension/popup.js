const api = globalThis.browser || globalThis.chrome;
const $ = (id) => document.getElementById(id);
const PROBLEMS = {
  youtube: ["YouTube Music didn't open. Open it in a tab, check you're signed in, then check again.", 'Open YouTube Music'],
  signedout: ["You're signed out of YouTube Music in this browser.", 'Open YouTube Music'],
  busy: ['YouTube Music asked to slow down. Nowheard will try again by itself.', ''],
  unreadable: ["Nowheard couldn't read the history page. YouTube Music may have changed.", ''],
  server: ["Your Nowheard didn't answer. Nowheard will try again by itself.", ''],
  disconnected: ['This browser was disconnected from your Nowheard. Connect it again.', 'Connect Again'],
  account: ["A different YouTube Music account is signed in than the one you connected. Switch back, or use this one from now on.", 'Use This Account'],
};
let found = null;

const ask = (job, more) => api.runtime.sendMessage({ job, ...more });

function say(text) {
  $('error').textContent = text;
  $('error').hidden = !text;
}

function ago(time) {
  if (!time) return 'Not yet';
  const minutes = Math.round((Date.now() - time) / 60000);
  const words = new Intl.RelativeTimeFormat('en', { numeric: 'auto' });
  return minutes < 1 ? 'Just now' : minutes < 60 ? words.format(-minutes, 'minute') : minutes < 1440 ? words.format(-Math.round(minutes / 60), 'hour') : words.format(-Math.round(minutes / 1440), 'day');
}

async function lookInPage() {
  const tag = document.querySelector('meta[name="nowheard"]');
  const key = document.querySelector('meta[name="csrf-token"]');
  if (!tag || !key) return null;
  const get = globalThis.content && globalThis.content.fetch ? globalThis.content.fetch : fetch;
  try {
    const res = await get(location.origin + '/api/extension/connect', { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': key.content } });
    const d = await res.json();
    return d.ok ? { server: location.origin, token: d.token, name: d.name } : null;
  } catch {
    return null;
  }
}

async function lookAround() {
  try {
    const [tab] = await api.tabs.query({ active: true, currentWindow: true });
    const [got] = await api.scripting.executeScript({ target: { tabId: tab.id }, func: lookInPage });
    return got && got.result && /^[0-9a-f]{48}$/.test(got.result.token) ? got.result : null;
  } catch {
    return null;
  }
}

function readCode(text) {
  const m = /^(https?:\/\/[^\s#]+)#([0-9a-f]{48})$/.exec(text.trim());
  if (!m) return null;
  try {
    return { server: new URL(m[1]).origin, token: m[2], name: '' };
  } catch {
    return null;
  }
}

async function connect(to) {
  say('');
  const url = new URL(to.server);
  const waiting = ask('wait', to);
  const allowed = await api.permissions.request({ origins: ['https://music.youtube.com/*', `${url.protocol}//${url.hostname}/*`] });
  if (!allowed) return say('Nowheard needs that permission to send your songs.');
  await waiting;
  busy(true);
  await ask('connect');
  busy(false);
  return draw();
}

function busy(on) {
  document.querySelectorAll('button, #sites input').forEach((b) => { b.disabled = on; });
  $('check').textContent = on ? 'Checking…' : 'Check Now';
  $('connect').textContent = on ? 'Connecting…' : $('connect').dataset.text || 'Connect';
}

async function turn(box, id) {
  say('');
  const on = box.checked;
  if (id === 'music') return ask('music', { on }).then(draw);
  if (!on) return ask('site', { id, on });
  const waiting = ask('site', { id, on });
  const allowed = await api.permissions.request({ origins: SITES.find((s) => s.id === id).places }).catch(() => false);
  await waiting;
  await ask('site', { id, on: allowed });
  box.checked = allowed;
  return allowed || say('Nowheard needs that permission to see what you play there.');
}

async function drawSites(s) {
  const rows = [{ id: 'music', name: 'YouTube Music', note: 'From every device', on: s.music !== false }];
  for (const site of SITES) rows.push({ ...site, on: !!(s.sites || {})[site.id] && await api.permissions.contains({ origins: site.places }) });
  $('sites').replaceChildren(...rows.map((row) => {
    const label = document.createElement('label');
    const name = document.createElement('span');
    name.textContent = row.name;
    if (row.note) {
      const note = document.createElement('small');
      note.textContent = row.note;
      name.append(note);
    }
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.role = 'switch';
    box.id = `site-${row.id}`;
    box.checked = row.on;
    box.addEventListener('change', () => turn(box, row.id));
    label.append(name, box);
    return label;
  }));
}

async function draw() {
  const s = await api.storage.local.get(null);
  const on = !!(s.server && s.token);
  const again = on && s.problem === 'disconnected';
  $('on').hidden = !on;
  $('start').hidden = on;
  if (!on) {
    found = await lookAround();
    $('connect').hidden = !found;
    $('paste').hidden = !!found;
    if (found) {
      $('connect').dataset.text = `Connect to ${new URL(found.server).host}`;
      $('connect').textContent = $('connect').dataset.text;
      $('start-text').textContent = `Scrobble YouTube Music from your phone, TV, and speakers as ${found.name || 'you'}.`;
    } else {
      $('start-text').textContent = 'Open your Nowheard in this tab and sign in, then click this icon again.';
    }
    return;
  }
  $('server').textContent = new URL(s.server).host;
  $('server').title = s.server;
  $('checked').textContent = ago(s.checked);
  $('sent').textContent = String(s.sent || 0);
  $('song').hidden = !s.latest || again || s.music === false;
  if (s.latest) {
    $('title').textContent = s.latest.title;
    $('artist').textContent = s.latest.artist;
    $('cover').hidden = !s.latest.cover.startsWith('https://');
    if (!$('cover').hidden) $('cover').src = s.latest.cover;
  }
  document.querySelector('section').hidden = again;
  if (!again) await drawSites(s);
  const [text, fix] = PROBLEMS[s.problem] || (s.music !== false && s.checked && !s.latest ? ["Your YouTube Music history is empty. Check that watch history is on in your Google account.", ''] : ['', '']);
  $('problem').hidden = !text;
  $('problem-text').textContent = text;
  $('problem-detail').textContent = s.problem ? s.detail || '' : '';
  $('fix').hidden = !fix;
  $('fix').textContent = fix;
  $('fix').dataset.problem = s.problem || '';
  $('check').hidden = again;
}

async function work(job) {
  busy(true);
  await ask(job);
  busy(false);
  return draw();
}

$('connect').addEventListener('click', () => connect(found));
$('paste').addEventListener('submit', (e) => {
  e.preventDefault();
  const to = readCode($('code').value);
  if (to) connect(to);
  else say("That code isn't complete. Copy it again from the Setup Guide.");
});
$('check').addEventListener('click', () => work('check'));
$('leave').addEventListener('click', () => work('leave'));
$('fix').addEventListener('click', () => {
  const problem = $('fix').dataset.problem;
  if (problem === 'account') return work('change');
  if (problem === 'disconnected') return work('leave');
  return api.tabs.create({ url: 'https://music.youtube.com/history' });
});
api.storage.onChanged.addListener((c) => { if (c.checked || c.problem || c.server) draw(); });
draw();
