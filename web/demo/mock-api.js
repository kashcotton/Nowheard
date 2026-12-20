(() => {
  const realFetch = window.fetch.bind(window);
  const DEMO_KEY = 'nowheard_demo_state_v2';
  const AUTH_KEY = 'nowheard_demo_authed';
  const FALLBACK_ART = '/apple-touch-icon.png';

  const isLoginPage = location.pathname.endsWith('/login') || location.pathname.endsWith('/login.html');
  if (!isLoginPage && sessionStorage.getItem(AUTH_KEY) !== '1') {
    location.replace('/demo/login');
    return;
  }

  function defaultState() {
    const nowIso = new Date().toISOString();
    return {
      paused: false,
      currentIndex: 0,
      elapsed: 84,
      target: 267,
      tracks: [
        { norm_key: 'snow patrol::chasing cars', track: 'Chasing Cars', artist: 'Snow Patrol', album: 'Eyes Open', artwork: FALLBACK_ART, isrc: 'GBUM70600956', source: 'apple_music', spotify_id: '5hnyJvgoWiQUYZttV4wXy6', spotify_uri: 'spotify:track:5hnyJvgoWiQUYZttV4wXy6', in_apple: true, in_spotify: true, in_ytmusic: true, in_soundcloud: false, dur: 267, plays: 42 },
        { norm_key: 'frank ocean::nights', track: 'Nights', artist: 'Frank Ocean', album: 'Blonde', artwork: FALLBACK_ART, isrc: 'QZ5C81600014', source: 'apple_music', spotify_id: '7eqoqGkKwgOaWNNHx90uEZ', spotify_uri: 'spotify:track:7eqoqGkKwgOaWNNHx90uEZ', in_apple: true, in_spotify: true, in_ytmusic: true, in_soundcloud: true, dur: 307, plays: 38 },
        { norm_key: 'tame impala::the less i know the better', track: 'The Less I Know The Better', artist: 'Tame Impala', album: 'Currents', artwork: FALLBACK_ART, isrc: 'AUUM71500303', source: 'plex', spotify_id: '6K4t31amVTZDgR3sKmwUJJ', spotify_uri: 'spotify:track:6K4t31amVTZDgR3sKmwUJJ', in_apple: true, in_spotify: false, in_ytmusic: true, in_soundcloud: false, dur: 216, plays: 31 },
        { norm_key: 'childish gambino::redbone', track: 'Redbone', artist: 'Childish Gambino', album: 'Awaken, My Love!', artwork: FALLBACK_ART, isrc: 'USYAH1600083', source: 'subsonic', spotify_id: '0wXuerDYiBnERgIpbb3JBR', spotify_uri: 'spotify:track:0wXuerDYiBnERgIpbb3JBR', in_apple: false, in_spotify: true, in_ytmusic: false, in_soundcloud: true, dur: 326, plays: 29 },
        { norm_key: 'radiohead::weird fishes arpeggi', track: 'Weird Fishes / Arpeggi', artist: 'Radiohead', album: 'In Rainbows', artwork: FALLBACK_ART, isrc: 'GBSTK0700004', source: 'jellyfin', spotify_id: '4wajJ1o7jWIg62YqpkHC7S', spotify_uri: 'spotify:track:4wajJ1o7jWIg62YqpkHC7S', in_apple: true, in_spotify: false, in_ytmusic: true, in_soundcloud: false, dur: 318, plays: 24 },
        { norm_key: 'tyler the creator::see you again', track: 'See You Again', artist: 'Tyler, The Creator', album: 'Flower Boy', artwork: FALLBACK_ART, isrc: 'USQX91701273', source: 'apple_music', spotify_id: '7KA4W4McWYRpgf0fWsJZWB', spotify_uri: 'spotify:track:7KA4W4McWYRpgf0fWsJZWB', in_apple: true, in_spotify: true, in_ytmusic: false, in_soundcloud: true, dur: 180, plays: 22 },
        { norm_key: 'daft punk::instant crush', track: 'Instant Crush', artist: 'Daft Punk', album: 'Random Access Memories', artwork: FALLBACK_ART, isrc: 'USQX91300105', source: 'webscrobbler', spotify_id: '2cGxRwrMyEAp8dEbuZaVv6', spotify_uri: 'spotify:track:2cGxRwrMyEAp8dEbuZaVv6', in_apple: true, in_spotify: true, in_ytmusic: true, in_soundcloud: false, dur: 337, plays: 19 },
        { norm_key: 'sza::snooze', track: 'Snooze', artist: 'SZA', album: 'SOS', artwork: FALLBACK_ART, isrc: 'USRC12204591', source: 'apple_music', spotify_id: '4iZ4pt7kvcaH6Yo8UoZ4s2', spotify_uri: 'spotify:track:4iZ4pt7kvcaH6Yo8UoZ4s2', in_apple: true, in_spotify: true, in_ytmusic: true, in_soundcloud: false, dur: 201, plays: 17 },
      ],
      queue: [
        { id: 102, source: 'apple_music', track: 'Nights', artist: 'Frank Ocean', album: 'Blonde', artwork: FALLBACK_ART, status: 'pending', created_at: nowIso },
      ],
      history: [
        { id: 101, source: 'apple_music', track: 'Chasing Cars', artist: 'Snow Patrol', album: 'Eyes Open', artwork: FALLBACK_ART, spotify_uri: 'spotify:track:5hnyJvgoWiQUYZttV4wXy6', status: 'synced', completed: nowIso, created: nowIso },
        { id: 100, source: 'plex', track: 'The Less I Know The Better', artist: 'Tame Impala', album: 'Currents', artwork: FALLBACK_ART, spotify_uri: 'spotify:track:6K4t31amVTZDgR3sKmwUJJ', status: 'synced', completed: nowIso, created: nowIso },
        { id: 99, source: 'subsonic', track: 'Redbone', artist: 'Childish Gambino', album: 'Awaken, My Love!', artwork: FALLBACK_ART, spotify_uri: 'spotify:track:0wXuerDYiBnERgIpbb3JBR', status: 'synced', completed: nowIso, created: nowIso },
        { id: 98, source: 'jellyfin', track: 'Weird Fishes / Arpeggi', artist: 'Radiohead', album: 'In Rainbows', artwork: FALLBACK_ART, spotify_uri: 'spotify:track:4wajJ1o7jWIg62YqpkHC7S', status: 'synced', completed: nowIso, created: nowIso },
      ],
      blends: [
        { id: '37i9dQZF1EJdemo01', name: 'Kash + Alex', url: 'https://open.spotify.com/playlist/37i9dQZF1EJdemo01', track_count: 50, last_checked: nowIso, tracks: [
          { track: 'Chasing Cars', artist: 'Snow Patrol', apple_url: 'https://music.apple.com/search?term=Chasing%20Cars%20Snow%20Patrol' },
          { track: 'Nights', artist: 'Frank Ocean', apple_url: 'https://music.apple.com/search?term=Nights%20Frank%20Ocean' },
          { track: 'The Less I Know The Better', artist: 'Tame Impala', apple_url: 'https://music.apple.com/search?term=Tame%20Impala' },
          { track: 'Redbone', artist: 'Childish Gambino', apple_url: 'https://music.apple.com/search?term=Redbone%20Childish%20Gambino' },
        ]},
      ],
      playlists: [
        { id: '37i9dQZF1EJdemo01', name: 'Kash + Alex Blend', description: 'What you and Alex both play', cover_url: FALLBACK_ART, spotify_url: 'https://open.spotify.com/playlist/37i9dQZF1EJdemo01', apple_playlist_id: 'p.demo1', auto_sync: true, matched_count: 50, total_count: 50, last_synced: nowIso, error: '' },
        { id: '37i9dQZF1DXdemo02', name: 'Late Night Drive', description: 'Songs for the road after dark', cover_url: FALLBACK_ART, spotify_url: 'https://open.spotify.com/playlist/37i9dQZF1DXdemo02', apple_playlist_id: 'p.demo2', auto_sync: true, matched_count: 35, total_count: 36, last_synced: nowIso, error: '' },
      ],
      clients: { spotify: true, lastfm: true, listenbrainz: true, maloja: true },
      presets: { tf_strip_video_tags: true, tf_strip_remaster: true, tf_strip_feat: false },
      transformers: [
        { id: 1, name: 'Strip Live Suffix', field: 'track', pattern: '\\s*\\(Live[^)]*\\)', replacement: '', enabled: true, priority: 100 },
      ],
      dlq: [
        { id: 1, client: 'maloja', source: 'plex', track: 'Life On Earth', artist: 'Snow Patrol', album: 'Wildness', error: 'Connection timed out (auto-retry in 48s)', attempts: 1 },
      ],
      discord: {
        enabled: true,
        client_id: '1324567890123456789',
        display_mode: 'artist',
        button1_enabled: true,
        button1_label: 'Listen on Apple Music',
        button1_platform: 'apple_music',
        button2_enabled: true,
        button2_label: 'Nowheard on GitHub',
        button2_url: 'https://github.com/kashcotton/Nowheard',
        presence_url: 'https://nowheard.pages.dev/demo/api/discord/presence?token=demo',
      },
      users: [
        { id: 1, username: 'demo', role: 'admin', created_at: nowIso, last_login: nowIso },
        { id: 2, username: 'alex', role: 'user', created_at: nowIso, last_login: nowIso },
      ],
      logs: [
        { time: '22:01:02', level: 'INFO', logger: 'nowheard', message: 'Starting Nowheard worker (AES-256-GCM active, low-RAM profile)' },
        { time: '22:01:03', level: 'INFO', logger: 'nowheard.spotify', message: 'Loaded Chromium extensions: /app/extensions/ubol' },
        { time: '22:01:05', level: 'INFO', logger: 'nowheard.spotify', message: 'Matched on Spotify via Deezer ISRC: Chasing Cars — Snow Patrol → 5hnyJvgoWiQUYZttV4wXy6 (score 1.00)' },
        { time: '22:01:06', level: 'INFO', logger: 'nowheard.pipeline', message: 'Scrobbled to listenbrainz & maloja: Chasing Cars — Snow Patrol' },
      ],
    };
  }

  function loadState() {
    try {
      const raw = sessionStorage.getItem(DEMO_KEY);
      if (raw) return JSON.parse(raw);
    } catch (_) {}
    const s = defaultState();
    saveState(s);
    return s;
  }

  function saveState(s) {
    try { sessionStorage.setItem(DEMO_KEY, JSON.stringify(s)); } catch (_) {}
  }

  let state = loadState();

  function addLog(level, message) {
    const t = new Date().toTimeString().slice(0, 8);
    state.logs.push({ time: t, level, logger: 'nowheard', message });
    if (state.logs.length > 100) state.logs.shift();
    saveState(state);
  }

  async function hydrateArtwork() {
    let changed = false;
    await Promise.all(state.tracks.map(async (tr) => {
      if (tr.artwork && tr.artwork !== FALLBACK_ART) return;
      try {
        const res = await realFetch('https://itunes.apple.com/search?media=music&entity=song&limit=1&term=' + encodeURIComponent(tr.artist + ' ' + tr.track));
        if (!res.ok) return;
        const j = await res.json();
        const hit = (j.results || [])[0];
        if (hit && hit.artworkUrl100) {
          const art = hit.artworkUrl100.replace('100x100bb', '600x600bb');
          tr.artwork = art;
          state.queue.forEach(q => { if (q.track === tr.track) q.artwork = art; });
          state.history.forEach(h => { if (h.track === tr.track) h.artwork = art; });
          if (tr.track === 'Nights' && state.playlists[0]) state.playlists[0].cover_url = art;
          if (tr.track === 'The Less I Know The Better' && state.playlists[1]) state.playlists[1].cover_url = art;
          changed = true;
        }
      } catch (_) {}
    }));
    if (changed) {
      saveState(state);
      emitStatusEvent();
    }
  }

  function currentTrack() {
    return state.tracks[state.currentIndex % state.tracks.length];
  }

  function buildStatus() {
    const cur = currentTrack();
    return {
      state: state.paused ? 'paused' : 'syncing',
      source: cur.source,
      track: cur.track,
      artist: cur.artist,
      album: cur.album,
      artwork: cur.artwork,
      spotify_uri: cur.spotify_uri,
      detail: state.paused ? 'Syncing paused by user' : 'Streaming full track on Spotify Free',
      elapsed: state.elapsed,
      target: cur.dur,
      error: '',
      configured: true,
      source_mode: 'all',
      spotify_mode: 'free_web',
      sync_paused: state.paused,
      adblock_extensions: 1,
      stats: {
        pending: state.queue.length,
        synced: state.history.length + 20,
        failed: 0,
        scrobbled_lastfm: 18,
        dlq_count: state.dlq.length,
      },
      token_health: {
        apple_music: { ok: true, message: 'Connected' },
        spotify: { ok: true, message: 'Connected (Free + uBOL)' },
        listenbrainz: { ok: true, message: 'Connected' },
      },
    };
  }

  const sseListeners = new Set();
  function emitStatusEvent() {
    const payload = JSON.stringify(buildStatus());
    sseListeners.forEach(es => {
      if (typeof es.onmessage === 'function') {
        try { es.onmessage({ data: payload }); } catch (_) {}
      }
      es._handlers.forEach(fn => {
        try { fn({ data: payload }); } catch (_) {}
      });
    });
  }

  class MockEventSource {
    constructor(url) {
      this.url = url;
      this.readyState = 1;
      this.onmessage = null;
      this.onerror = null;
      this._handlers = [];
      sseListeners.add(this);
      setTimeout(() => emitStatusEvent(), 60);
    }
    addEventListener(type, fn) {
      if (type === 'message') this._handlers.push(fn);
    }
    close() {
      this.readyState = 2;
      sseListeners.delete(this);
    }
  }
  window.EventSource = MockEventSource;

  setInterval(() => {
    if (isLoginPage || state.paused) return;
    const cur = currentTrack();
    state.elapsed += 1;
    if (state.elapsed >= cur.dur) {
      state.currentIndex = (state.currentIndex + 1) % state.tracks.length;
      state.elapsed = 0;
      const nxt = currentTrack();
      state.history.unshift({
        id: Date.now(),
        source: nxt.source,
        track: nxt.track,
        artist: nxt.artist,
        album: nxt.album,
        artwork: nxt.artwork,
        spotify_uri: nxt.spotify_uri,
        status: 'synced',
        completed: new Date().toISOString(),
        created: new Date().toISOString(),
      });
      if (state.history.length > 20) state.history.pop();
    }
    saveState(state);
    emitStatusEvent();
  }, 1000);

  const loved = new Set(['Frank Ocean::Nights', 'SZA::Snooze']);
  const SNAP = (() => {
    try {
      const x = new XMLHttpRequest();
      x.open('GET', '/demo/data.json', false);
      x.send();
      return JSON.parse(x.responseText);
    } catch (_) {
      return {};
    }
  })();
  const SHIFT = SNAP.generated_at ? Math.floor(Date.now() / 1000) - SNAP.generated_at : 0;
  const shiftPlay = (pl) => ({ ...pl, played_at: Number(pl.played_at) + SHIFT });
  const PLAYS_KEY = 'nowheard_demo_plays_v1';
  let plays = (() => {
    try {
      const saved = JSON.parse(sessionStorage.getItem(PLAYS_KEY) || 'null');
      if (saved) return saved;
    } catch (_) {}
    return ((SNAP.scrobbles && SNAP.scrobbles.items) || []).map(shiftPlay);
  })();
  const savePlays = () => { try { sessionStorage.setItem(PLAYS_KEY, JSON.stringify(plays)); } catch (_) {} };
  const ART = {};
  ((SNAP.scrobbles && SNAP.scrobbles.items) || []).forEach(x => { if (x.artwork) ART[(x.artist + '::' + x.track).toLowerCase()] = x.artwork; });
  if (window.NH) {
    const baseArt = window.NH.art;
    const IMG = SNAP.artist_images || {};
    window.NH.artistArt = (item) => (item && (item.image || IMG[String(item.artist || '').toLowerCase()])) || window.NH.art(item);
    window.NH.art = (item, size) => (item && item.artwork) || ART[((item && item.artist) + '::' + (item && item.track)).toLowerCase()] || (item ? FALLBACK_ART : baseArt(item, size));
  }
  const IMPORTS_KEY = 'nowheard_demo_imports_v1';
  let imports = (() => { try { return JSON.parse(sessionStorage.getItem(IMPORTS_KEY)) || []; } catch (_) { return []; } })();
  const saveImports = () => { try { sessionStorage.setItem(IMPORTS_KEY, JSON.stringify(imports)); } catch (_) {} };

  function importApi(p, method, body, init) {
    const now = () => Math.floor(Date.now() / 1000);
    const fail = (error, status = 400) => jsonResp({ ok: false, error }, status);
    const [, , , ref, what] = p.split('/');
    const busy = imports.find(j => j.status === 'running');
    if (p === '/api/import' && method === 'GET') {
      if (busy) runImport(busy);
      return jsonResp({ plays: plays.length, items: imports });
    }
    if (ref === 'stop') {
      if (busy) Object.assign(busy, { status: 'paused', can_resume: true, can_undo: busy.added > 0 });
      saveImports();
      return jsonResp({ ok: true });
    }
    const create = (fields) => {
      const job = { id: (imports[0] ? imports[0].id : 0) + 1, scanned: 0, added: 0, total: 240, error: '', summary: {}, can_resume: false, can_undo: false, created_at: now(), updated_at: now(), ...fields };
      imports.unshift(job);
      saveImports();
      return job;
    };
    if (ref === 'upload') {
      const files = init.body instanceof FormData ? init.body.getAll('files') : [];
      if (!files.length) return fail('Choose a file to import.');
      const sample = oldPlays(4, 0);
      const job = create({ kind: 'file', label: files[0].name, status: 'ready' });
      const last = oldPlays(1, 239)[0].played_at;
      job.summary = { format: 'Demo data (your file is not read here)', plays: 240, duplicates: 0, first: last, last: sample[0].played_at, sample, short: 0, other: 0, bad: 0, local_time: false, zone: 'UTC' };
      saveImports();
      return jsonResp({ ok: true, id: job.id });
    }
    if (p === '/api/import') {
      const kind = body.source;
      if (!['lastfm', 'listenbrainz'].includes(kind)) return fail('Choose Last.fm or ListenBrainz.');
      if (!String(body.username || '').trim()) return fail('Enter your username first.');
      if (body.preview) return jsonResp({ ok: true, plays: 240 });
      if (busy) return fail('Another import is still working. Wait for it to finish, or stop it first.', 409);
      return jsonResp({ ok: true, id: create({ kind, label: String(body.username).trim(), status: 'running' }).id });
    }
    const job = imports.find(j => j.id === Number(ref));
    if (!job) return fail('That import no longer exists.');
    if (method === 'DELETE') imports = imports.filter(j => j !== job);
    if (what === 'start') Object.assign(job, { status: 'running', can_resume: false, can_undo: false });
    let removed = 0;
    if (what === 'undo') {
      const before = plays.length;
      plays = plays.filter(x => x.import_id !== job.id);
      removed = before - plays.length;
      savePlays();
      Object.assign(job, { status: 'undone', can_undo: false, can_resume: false });
    }
    job.updated_at = now();
    saveImports();
    return jsonResp({ ok: true, removed });
  }

  const TRANSFER_KEY = 'nowheard_demo_transfers_v1';
  let transfers = (() => { try { return JSON.parse(sessionStorage.getItem(TRANSFER_KEY)) || []; } catch (_) { return []; } })();

  function transferApi(p, method, body, u) {
    const fail = (error, status = 400) => jsonResp({ ok: false, error }, status);
    const services = [
      { key: 'spotify', name: 'Spotify', reads: true, writes: true, likes: 'Liked Songs', connected: true, lists: true },
      { key: 'apple_music', name: 'Apple Music', reads: true, writes: true, likes: 'Library', connected: true, lists: true },
      { key: 'ytmusic', name: 'YouTube Music', reads: true, writes: true, likes: 'Liked Music', connected: true, lists: true, signs_in: true },
      { key: 'tidal', name: 'TIDAL', reads: true, writes: true, likes: 'My Tracks', connected: true, lists: true, signs_in: true },
      { key: 'deezer', name: 'Deezer', reads: true, writes: false, likes: '', connected: true, lists: false },
      { key: 'soundcloud', name: 'SoundCloud', reads: true, writes: false, likes: '', connected: true, lists: false },
      { key: 'file', name: 'File', reads: true, writes: true, likes: '', connected: true, lists: false },
    ];
    const nameOf = (k) => services.find(s => s.key === k).name;
    const store = () => { try { sessionStorage.setItem(TRANSFER_KEY, JSON.stringify(transfers)); } catch (_) {} };
    const count = (t) => {
      const c = { new: 0, ready: 0, check: 0, missing: 0, skipped: 0, added: 0, total: t.songs.length };
      t.songs.forEach(s => { c[s.state] += 1; });
      return c;
    };
    const show = (t) => ({ id: t.id, source: t.source, dest: t.dest, status: t.status, note: '', error: '', sync: t.sync || 0, synced_at: t.synced_at || 0, can_sync: !['file', 'soundcloud'].includes(t.source) && t.dest !== 'file', created_at: t.created_at, updated_at: t.created_at, source_name: nameOf(t.source), dest_name: nameOf(t.dest), counts: count(t), lists: t.lists.map((l, i) => ({ ...l, id: i + 1, total: t.songs.filter(s => s.list === i).length, added: t.songs.filter(s => s.list === i && s.state === 'added').length })) });
    const choice = (tr, i) => ({ id: 'demo' + i, title: tr.track, artist: tr.artist, album: tr.album, artwork: tr.artwork.startsWith('https://') ? tr.artwork : '', duration: tr.dur, isrc: tr.isrc, url: '' });
    const pool = state.tracks.map(choice);
    const [, , , ref, what, sub] = p.split('/');
    if (ref === 'connect') return fail('Connecting accounts is turned off in the demo.');
    if (p === '/api/transfer' && method === 'GET') return jsonResp({ ok: true, services, items: transfers.map(show) });
    if (ref === 'lists') {
      const likes = { spotify: 'Liked Songs', apple_music: 'Library Songs', ytmusic: 'Liked Music', tidal: 'My Tracks' }[what];
      return jsonResp({ ok: true, items: [{ id: 'likes', kind: 'likes', name: likes, count: 8, cover: '' }].concat(['Late Night Drive', 'Sunday Morning', 'Gym', 'Road Trip 2025'].map((name, i) => ({ id: 'l' + i, kind: 'playlist', name, count: 8, cover: pool[i].artwork }))) });
    }
    if (p === '/api/transfer') {
      const picked = body.lists && body.lists.length ? body.lists : [{ name: body.soundcloud ? (body.soundcloud.kind === 'likes' ? 'SoundCloud Likes' : 'SoundCloud Playlist') : body.name || 'Demo Playlist', kind: body.soundcloud ? body.soundcloud.kind : 'playlist', cover: '' }];
      const songs = [];
      picked.forEach((l, list) => pool.forEach((c, i) => songs.push({ id: songs.length + 1, list, title: c.title, artist: c.artist, album: c.album, duration: c.duration, artwork: c.artwork, state: 'new', picked: null, choices: i === 3 ? [{ ...pool[3], id: 'demoLive', title: 'Redbone (Live)', album: 'Live Session' }, pool[3]] : i === 6 ? [pool[5], pool[7]] : [c] })));
      const likesTo = services.find(s => s.key === body.dest).likes && body.likes_to === 'likes';
      const t = { id: (transfers[0] ? transfers[0].id : 0) + 1, source: body.link ? (/deezer/i.test(body.link) ? 'deezer' : /apple/i.test(body.link) ? 'apple_music' : /youtube/i.test(body.link) ? 'ytmusic' : /tidal/i.test(body.link) ? 'tidal' : 'spotify') : body.source, dest: body.dest, status: 'matching', created_at: Math.floor(Date.now() / 1000), lists: picked.map(l => ({ name: l.name, kind: l.kind, cover: l.cover || '', target: l.kind === 'likes' && likesTo ? 'likes' : 'playlist', dest_url: '', notice: '' })), songs };
      if (t.source === t.dest) return fail('Choose two different services.');
      if (t.dest === 'file') { t.status = 'done'; t.songs.forEach(s => { s.state = 'added'; }); }
      transfers.unshift(t);
      store();
      return jsonResp({ ok: true, id: t.id });
    }
    const t = transfers.find(x => x.id === Number(ref));
    if (!t) return fail('That transfer no longer exists.', 404);
    if (method === 'DELETE') { transfers = transfers.filter(x => x !== t); store(); return jsonResp({ ok: true }); }
    const place = (s, i) => { const k = i % pool.length; s.state = k === 3 ? 'check' : k === 6 ? 'missing' : 'ready'; if (s.state === 'ready') s.picked = s.choices[0]; };
    if (!what) {
      const size = Math.max(3, Math.ceil(t.songs.length / 5));
      if (t.status === 'matching') {
        t.songs.map((s, i) => [s, i]).filter(([s]) => s.state === 'new').slice(0, size).forEach(([s, i]) => place(s, i));
        if (!count(t).new) t.status = 'review';
      } else if (t.status === 'adding') {
        t.songs.filter(s => s.state === 'ready').slice(0, size).forEach(s => { s.state = 'added'; });
        if (!count(t).ready) t.status = 'done';
      } else if (t.status === 'syncing') {
        t.seen = !t.seen;
        if (!t.seen) t.status = 'done';
      }
      store();
      return jsonResp({ ok: true, item: show(t) });
    }
    if (what === 'search') {
      const words = (u.searchParams.get('q') || '').toLowerCase().split(/\s+/).filter(Boolean);
      return jsonResp({ ok: true, items: pool.filter(c => words.some(w => w.length > 2 && `${c.title} ${c.artist}`.toLowerCase().includes(w))) });
    }
    if (what === 'songs' && method === 'GET') {
      const hits = t.songs.filter(s => s.state === u.searchParams.get('state'));
      const at = Number(u.searchParams.get('offset') || 0);
      return jsonResp({ ok: true, items: hits.slice(at, at + 50), total: hits.length });
    }
    if (what === 'songs') {
      const s = t.songs.find(x => x.id === Number(sub));
      if (body.action === 'pick') Object.assign(s, { state: 'ready', picked: body.choice });
      if (body.action === 'skip') Object.assign(s, { state: 'skipped', picked: null });
      if (body.action === 'undo') s.state = 'check';
    }
    if (what === 'all') t.songs.forEach(s => {
      if (body.action === 'skip' && s.state === body.state) s.state = 'skipped';
      if (body.action === 'suggested' && s.state === 'check') Object.assign(s, { state: 'ready', picked: s.choices[0] });
    });
    if (what === 'lists') t.lists[Number(sub) - 1].name = body.name;
    if (what === 'sync') {
      if ('on' in body) t.sync = body.on ? 1 : 0;
      else t.status = 'syncing';
      t.synced_at = Math.floor(Date.now() / 1000);
    }
    if (what === 'stop') t.status = 'paused';
    if (what === 'resume') t.status = count(t).new ? 'matching' : 'adding';
    if (what === 'add') t.status = 'adding';
    store();
    return jsonResp({ ok: true, counts: count(t) });
  }

  function oldPlays(count, from) {
    const pool = plays.slice(0, 40);
    const base = Date.UTC(2021, 5, 1) / 1000;
    return Array.from({ length: count }, (_, i) => ({ ...pool[(from + i) % pool.length], played_at: base - (from + i) * 4321 }));
  }

  function runImport(job) {
    const size = Math.min(60, job.total - job.scanned);
    let nextId = plays.reduce((m, x) => Math.max(m, Number(x.id) || 0), 0) + 1;
    const source = 'import:' + (job.kind === 'file' ? 'nowheard' : job.kind);
    plays = plays.concat(oldPlays(size, job.scanned).map(x => ({ ...x, id: nextId++, source, clients: {}, import_id: job.id }))).sort((a, b) => b.played_at - a.played_at);
    savePlays();
    job.scanned += size;
    job.added += size;
    job.updated_at = Math.floor(Date.now() / 1000);
    if (job.scanned >= job.total) Object.assign(job, { status: 'done', can_undo: true });
    saveImports();
  }

  document.addEventListener('click', (e) => {
    const link = e.target.closest && e.target.closest('a[href^="/api/export"]');
    if (!link) return;
    e.preventDefault();
    const format = new URL(link.href).searchParams.get('format');
    const fields = ['played_at', 'track', 'artist', 'album', 'duration', 'source'];
    const quote = (v) => `"${String(v == null ? '' : v).replace(/"/g, '""')}"`;
    const text = format === 'csv'
      ? [fields.join(','), ...plays.map(x => fields.map(f => quote(x[f])).join(','))].join('\n')
      : format === 'json'
        ? JSON.stringify({ format: 'nowheard', version: 1, plays: plays.map(x => Object.fromEntries(fields.map(f => [f, x[f]]))) })
        : plays.map(x => JSON.stringify({ listened_at: x.played_at, track_metadata: { track_name: x.track, artist_name: x.artist, release_name: x.album } })).join('\n');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text]));
    a.download = 'nowheard-demo.' + (format === 'listenbrainz' ? 'jsonl' : format);
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  });
  const setupSaved = {};

  function demoNow() {
    const cur = currentTrack();
    return {
      listening: state.paused ? null : {
        track: cur.track, artist: cur.artist, album: cur.album, artwork: cur.artwork === FALLBACK_ART ? '' : cur.artwork,
        source: cur.source, duration: cur.dur, position: state.elapsed, playing: true,
        started_at: Math.floor(Date.now() / 1000) - state.elapsed,
      },
      discord: { enabled: true, has_client_id: true, connected: true, error: '', user: 'demo' },
    };
  }

  function jsonResp(obj, status = 200) {
    return new Response(JSON.stringify(obj), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  function applyTransformers(t, a, al) {
    let track = t || '';
    let artist = a || '';
    let album = al || '';
    if (state.presets.tf_strip_video_tags) {
      track = track.replace(/\s*[\(\[]\s*(?:official\s+(?:music\s+)?video|official\s+audio|lyric\s+video|hd|4k)\s*[\)\]]/gi, '').trim();
    }
    if (state.presets.tf_strip_remaster) {
      track = track.replace(/\s*[\(\[]\s*(?:\d{4}\s+)?(?:remaster(?:ed)?(?:\s+\d{4})?|deluxe(?:\s+edition)?)\s*[\)\]]/gi, '').trim();
      album = album.replace(/\s*[\(\[]\s*(?:\d{4}\s+)?(?:remaster(?:ed)?(?:\s+\d{4})?|deluxe(?:\s+edition)?)\s*[\)\]]/gi, '').trim();
    }
    if (state.presets.tf_strip_feat) {
      track = track.replace(/\s*[\(\[]\s*(?:feat\.?|ft\.?)\s+[^\)\]]+[\)\]]/gi, '').trim();
    }
    state.transformers.forEach(r => {
      if (!r.enabled || !r.pattern) return;
      try {
        const rx = new RegExp(r.pattern, 'gi');
        if (r.field === 'track' || r.field === 'all') track = track.replace(rx, r.replacement || '').trim();
        if (r.field === 'artist' || r.field === 'all') artist = artist.replace(rx, r.replacement || '').trim();
        if (r.field === 'album' || r.field === 'all') album = album.replace(rx, r.replacement || '').trim();
      } catch (_) {}
    });
    return { track, artist, album };
  }

  window.fetch = async (input, init = {}) => {
    const rawUrl = typeof input === 'string' ? input : (input && input.url) || '';
    const u = new URL(rawUrl, location.origin);
    if (!u.pathname.startsWith('/api/')) {
      return realFetch(input, init);
    }

    const method = (init.method || 'GET').toUpperCase();
    let body = {};
    if (init.body && typeof init.body === 'string') {
      try { body = JSON.parse(init.body); } catch (_) {}
    }
    const p = u.pathname;

    if (p === '/api/now') return jsonResp(demoNow());
    if (p === '/api/summary') {
      const base = SNAP.summary || {};
      return jsonResp({ ...base, total: (base.total || 0) - ((SNAP.scrobbles && SNAP.scrobbles.items) || []).length + plays.length, recent: plays.slice(0, 12) });
    }
    if (p === '/api/scrobbles') {
      const limit = Number(u.searchParams.get('limit') || 100);
      const offset = Number(u.searchParams.get('offset') || 0);
      return jsonResp({ items: plays.slice(offset, offset + limit), total: plays.length, active: [] });
    }
    if (p === '/api/scrobbles/search') {
      const q = (u.searchParams.get('q') || '').toLowerCase().trim();
      const limit = Number(u.searchParams.get('limit') || 50);
      const offset = Number(u.searchParams.get('offset') || 0);
      const hit = q ? plays.filter(x => (x.track + ' ' + x.artist + ' ' + (x.album || '')).toLowerCase().includes(q)) : plays;
      return jsonResp({ items: hit.slice(offset, offset + limit), total: hit.length, clients: (SNAP.summary && SNAP.summary.clients) || ['lastfm', 'listenbrainz'] });
    }
    if (/^\/api\/scrobbles\/\d+\/resend$/.test(p)) return jsonResp({ ok: true, results: { lastfm: 'scrobbled', listenbrainz: 'scrobbled' } });
    if (/^\/api\/scrobbles\/\d+$/.test(p)) {
      const id = Number(p.split('/').pop());
      if (method === 'DELETE') plays = plays.filter(x => x.id !== id);
      if (method === 'PATCH') {
        const pl = plays.find(x => x.id === id);
        if (!pl) return jsonResp({ ok: false, error: 'Scrobble not found.' }, 404);
        const track = String(body.track != null ? body.track : pl.track).trim();
        const artist = String(body.artist != null ? body.artist : pl.artist).trim();
        const playedAt = body.played_at != null ? Number(body.played_at) : pl.played_at;
        if (!track || !artist || !(playedAt > 0)) return jsonResp({ ok: false, error: 'Track, artist, and time are required.' }, 400);
        Object.assign(pl, { track, artist, album: body.album != null ? String(body.album).trim() : pl.album, played_at: playedAt });
        plays.sort((a, b) => b.played_at - a.played_at);
      }
      savePlays();
      return jsonResp({ ok: true });
    }
    if (p.startsWith('/api/transfer')) return transferApi(p, method, body, u);
    if (p.startsWith('/api/import')) return importApi(p, method, body, init);
    if (p === '/api/preview') return jsonResp({ ok: false, url: '' });
    if (p === '/api/replay') {
      const per = u.searchParams.get('period') || '30d';
      return jsonResp(SNAP['replay_' + per] || SNAP.replay_30d || {});
    }
    if (p === '/api/setup/state') {
      const st = JSON.parse(JSON.stringify(SNAP.setup || { sources: {}, clients: {}, discord: {}, values: {}, endpoint: {} }));
      st.endpoint = { url: 'https://your-nowheard.example', token: 'demo-token' };
      st.lastfm_callback = 'https://your-nowheard.example/api/lastfm/callback';
      st.clients = { ...st.clients, ...state.clients };
      Object.entries(setupSaved).forEach(([k, v]) => {
        if (k === 'discord_rpc_enabled') st.discord.enabled = !!v;
        if (k === 'discord_client_id') st.discord.client_id = v;
        if (k.startsWith('client_') && k.endsWith('_enabled')) st.clients[k.slice(7, -8)] = !!v;
        if (k.endsWith('_enabled') && st.sources[k.slice(0, -8)] !== undefined) st.sources[k.slice(0, -8)] = !!v;
        if (k === 'apple_user_token') st.sources.apple_music = true;
      });
      st.discord.has_default = true;
      return jsonResp(st);
    }
    if (p === '/api/setup/save') {
      Object.assign(setupSaved, body);
      Object.entries(body).forEach(([k, v]) => {
        if (k.startsWith('client_') && k.endsWith('_enabled')) state.clients[k.slice(7, -8)] = !!v;
      });
      saveState(state);
      return jsonResp({ ok: true });
    }
    if (p === '/api/discord/test') return jsonResp({ ok: true, user: 'demo', mode: 'local' });
    if (p === '/api/lastfm/auth-url') return jsonResp({ ok: false, error: 'Last.fm sign-in is disabled in the demo.' });
    if (p === '/api/status') return jsonResp(buildStatus());
    if (p === '/api/queue') return jsonResp({ items: state.queue });
    if (p === '/api/queue/clear' && method === 'POST') {
      state.queue = [];
      saveState(state);
      emitStatusEvent();
      return jsonResp({ ok: true });
    }
    if (p.startsWith('/api/queue/') && method === 'DELETE') {
      const id = Number(p.split('/').pop());
      state.queue = state.queue.filter(x => x.id !== id);
      saveState(state);
      return jsonResp({ ok: true });
    }
    if (p === '/api/history') return jsonResp({ items: state.history });
    if (p === '/api/control/pause' && method === 'POST') {
      state.paused = !state.paused;
      addLog('INFO', state.paused ? 'Syncing paused by demo user.' : 'Syncing resumed.');
      saveState(state);
      emitStatusEvent();
      return jsonResp({ ok: true, paused: state.paused });
    }
    if (p === '/api/control/skip' && method === 'POST') {
      state.currentIndex = (state.currentIndex + 1) % state.tracks.length;
      state.elapsed = 0;
      const nxt = currentTrack();
      addLog('INFO', `Skipped to: ${nxt.track} — ${nxt.artist}`);
      saveState(state);
      emitStatusEvent();
      return jsonResp({ ok: true });
    }
    if (p === '/api/override' && method === 'POST') {
      addLog('INFO', `Saved custom Spotify URL override for ${body.track || 'track'}.`);
      return jsonResp({ ok: true });
    }
    if (p === '/api/convert' && method === 'POST') {
      const cur = currentTrack();
      return jsonResp({
        ok: true,
        from: 'spotify',
        track: cur.track,
        artist: cur.artist,
        artwork: cur.artwork,
        apple_url: 'https://music.apple.com/search?term=' + encodeURIComponent(cur.track + ' ' + cur.artist),
        spotify_url: 'https://open.spotify.com/track/' + cur.spotify_id,
        ytmusic_url: 'https://music.youtube.com/search?q=' + encodeURIComponent(cur.track + ' ' + cur.artist),
        soundcloud_url: 'https://soundcloud.com/search?q=' + encodeURIComponent(cur.track + ' ' + cur.artist),
      });
    }
    if (p === '/api/library') {
      const flt = u.searchParams.get('filter') || 'all';
      const q = (u.searchParams.get('q') || '').toLowerCase();
      let items = state.tracks.filter(t => {
        if (flt === 'both') return t.in_apple && t.in_spotify;
        if (flt === 'apple_only') return t.in_apple && !t.in_spotify;
        if (flt === 'spotify_only') return t.in_spotify && !t.in_apple;
        if (flt === 'ytmusic') return t.in_ytmusic;
        if (flt === 'soundcloud') return t.in_soundcloud;
        return true;
      });
      if (q) items = items.filter(t => (t.track + ' ' + t.artist + ' ' + t.album).toLowerCase().includes(q));
      const stats = {
        total: state.tracks.length,
        both: state.tracks.filter(t => t.in_apple && t.in_spotify).length,
        spotify_only: state.tracks.filter(t => t.in_spotify && !t.in_apple).length,
        apple_only: state.tracks.filter(t => t.in_apple && !t.in_spotify).length,
        ytmusic: state.tracks.filter(t => t.in_ytmusic).length,
        soundcloud: state.tracks.filter(t => t.in_soundcloud).length,
      };
      return jsonResp({ items, stats });
    }
    if (p === '/api/library/sync' && method === 'POST') {
      state.tracks.forEach(t => { t.in_apple = true; t.in_spotify = true; });
      saveState(state);
      addLog('INFO', 'Synced missing library tracks across Apple Music & Spotify.');
      return jsonResp({ ok: true, synced: 3, message: 'Synced missing tracks across platforms.' });
    }
    if (p === '/api/library/import' || p === '/api/library/import-external' || p === '/api/library/enrich-art' || p === '/api/library/queue') {
      if (p === '/api/library/enrich-art') await hydrateArtwork();
      return jsonResp({ ok: true, imported: 8, enriched: 8, message: 'Completed in demo sandbox.' });
    }
    if (p === '/api/blends') {
      if (method === 'POST') {
        state.blends.unshift({ id: 'demo_' + Date.now(), name: 'New Spotify Blend', url: body.url || 'https://open.spotify.com', track_count: 50, last_checked: new Date().toISOString(), tracks: state.blends[0].tracks });
        saveState(state);
        return jsonResp({ ok: true });
      }
      return jsonResp({ items: state.blends });
    }
    if (p.startsWith('/api/blends/')) return jsonResp({ ok: true });
    if (p === '/api/playlists') {
      if (method === 'POST') {
        state.playlists.unshift({ id: 'pl_' + Date.now(), name: 'New Playlist', description: 'Added from Spotify', cover_url: currentTrack().artwork, spotify_url: body.url || '', apple_playlist_id: 'p.new', auto_sync: true, matched_count: 25, total_count: 25, last_synced: new Date().toISOString(), error: '' });
        saveState(state);
        return jsonResp({ ok: true });
      }
      return jsonResp({ items: state.playlists });
    }
    if (p.startsWith('/api/playlists/')) return jsonResp({ ok: true, matched_count: 50, total_count: 50 });
    if (p === '/api/backup' || p === '/api/restore') return jsonResp({ ok: false, error: 'Backups are turned off in the demo.' }, 400);
    if (p === '/api/insights') {
      return jsonResp({
        plays: 648,
        artists: 84,
        tracks: 312,
        streak_days: 19,
        match_rate: 99,
        scrobbled_lastfm: 142,
        top_artists: state.tracks.slice(0, 6).map(t => ({ artist: t.artist, plays: t.plays })),
        top_tracks: state.tracks.slice(0, 6).map(t => ({ track: t.track, artist: t.artist, artwork: t.artwork, plays: t.plays })),
      });
    }
    if (p === '/api/logs') {
      const lvl = u.searchParams.get('level') || 'ALL';
      const items = lvl === 'ALL' ? state.logs : state.logs.filter(l => l.level === lvl);
      return jsonResp({ items });
    }
    if (p === '/api/settings' && method === 'POST') {
      addLog('INFO', 'Saved settings and encrypted secrets with AES-256-GCM.');
      return jsonResp({ ok: true });
    }
    if (p === '/api/test-apple') return jsonResp({ ok: true, latest: 'Chasing Cars — Snow Patrol', count: 15 });
    if (p === '/api/test-spotify') return jsonResp({ ok: true, account: 'demo_spotify', product: 'free' });
    if (p === '/api/test-listenbrainz') return jsonResp({ ok: true, latest: 'Chasing Cars — Snow Patrol' });
    if (p === '/api/test-lastfm') return jsonResp({ ok: true, latest: 'Connected (Demo)' });
    if (p === '/api/love') {
      const key = body.artist + '::' + body.track;
      loved.delete(key);
      if (body.on) loved.add(key);
      return jsonResp({ ok: true, loved: body.on });
    }
    if (p.startsWith('/api/charts/')) {
      const kind = p.split('/')[3];
      const q = (u.searchParams.get('q') || '').toLowerCase();
      const songs = SNAP.charts.song.all.items;
      let rows = kind === 'loved' ? [...loved].map(k => songs.find(s => s.artist + '::' + s.track === k)).filter(Boolean).reverse() : (SNAP.charts[kind][u.searchParams.get('range')] || SNAP.charts[kind].all).items;
      rows = rows.filter(r => [r.artist, kind === 'artist' ? '' : kind === 'album' ? r.album : r.track].join(' ').toLowerCase().includes(q)).map(r => ({ ...r, loved: loved.has(r.artist + '::' + r.track) }));
      const from = Number(u.searchParams.get('offset') || 0);
      return jsonResp({ total: rows.length, items: rows.slice(from, from + 50) });
    }
    if (p.startsWith('/api/music/')) {
      const found = SNAP.music[[p.split('/')[3], u.searchParams.get('artist'), u.searchParams.get('name') || ''].join('::')];
      if (!found) return jsonResp({ ok: false, error: 'Not found.' }, 404);
      const mark = r => ({ ...r, loved: loved.has(r.artist + '::' + r.track) });
      return jsonResp({ ok: true, item: { ...mark(found), songs: found.songs.map(mark) } });
    }
    if (p.startsWith('/api/spotify/')) return jsonResp({ ok: false, error: 'Connecting accounts is turned off in the demo.' }, 400);
    if (p.startsWith('/api/ytmusic/')) return jsonResp({ ok: false, error: 'Connecting accounts is turned off in the demo.' }, 400);
    if (p === '/api/pipeline/overview') {
      return jsonResp({
        sources: [
          { id: 'spotify', name: 'Spotify', mode: 'poll', configured: true, enabled: true, note: '', stat: { status: 'active', captured_count: 54, last_event: 'Ivy — Frank Ocean' } },
          { id: 'ytmusic', name: 'YouTube Music', mode: 'poll', configured: true, enabled: true, note: '', stat: { status: 'active', captured_count: 37, last_event: 'Snooze — SZA' } },
          { id: 'apple_music', name: 'Apple Music', mode: 'poll', configured: true, enabled: true, stat: { status: 'active', captured_count: 148, last_event: 'Chasing Cars — Snow Patrol' } },
          { id: 'plex', name: 'Plex', mode: 'poll + webhook', configured: true, enabled: true, stat: { status: 'active', captured_count: 62, last_event: 'The Less I Know The Better' } },
          { id: 'jellyfin', name: 'Jellyfin', mode: 'poll + webhook', configured: true, enabled: true, stat: { status: 'active', captured_count: 31, last_event: 'Weird Fishes / Arpeggi' } },
          { id: 'subsonic', name: 'Navidrome', mode: 'poll', configured: true, enabled: true, stat: { status: 'active', captured_count: 44, last_event: 'Redbone — Childish Gambino' } },
          { id: 'lastfm', name: 'Last.fm', mode: 'poll', configured: false, enabled: false, stat: {} },
          { id: 'listenbrainz', name: 'ListenBrainz', mode: 'poll', configured: true, enabled: true, stat: { status: 'active', captured_count: 89, last_event: 'Connected' } },
          { id: 'webscrobbler', name: 'Web Scrobbler', mode: 'webhook', configured: true, enabled: true, stat: { status: 'active', captured_count: 19, last_event: 'Instant Crush — Daft Punk' } },
          { id: 'webhook', name: 'Shortcuts & Scripts', mode: 'webhook', configured: true, enabled: true, stat: { status: 'active', captured_count: 12, last_event: 'Ready' } },
        ],
        clients: [
          { id: 'spotify', name: 'Spotify', configured: true, enabled: state.clients.spotify, stat: { status: 'active', detail: 'Streaming full track', delivered_count: 248, failed_count: 0 } },
          { id: 'lastfm', name: 'Last.fm', configured: true, enabled: state.clients.lastfm, stat: state.clients.lastfm ? { status: 'active', detail: 'Scrobbled: Chasing Cars', delivered_count: 248, failed_count: 0 } : { status: 'idle', detail: 'Disabled', delivered_count: 248, failed_count: 0 } },
          { id: 'listenbrainz', name: 'ListenBrainz', configured: true, enabled: state.clients.listenbrainz, stat: { status: 'active', detail: 'Scrobbled: Chasing Cars', delivered_count: 248, failed_count: 0 } },
          { id: 'maloja', name: 'Maloja', configured: true, enabled: state.clients.maloja, stat: { status: 'active', detail: 'Connected', delivered_count: 245, failed_count: state.dlq.length } },
        ],
        config: {
          plex_url: 'http://100.64.0.1:32400', plex_user: 'demo', plex_enabled: true, has_plex_token: true,
          jellyfin_url: 'http://100.64.0.1:8096', jellyfin_user: 'demo', jellyfin_enabled: true, has_jellyfin_key: true,
          subsonic_url: 'http://100.64.0.1:4533', subsonic_user: 'demo', subsonic_enabled: true, has_subsonic_password: true,
          maloja_url: 'http://100.64.0.1:42010', maloja_enabled: true, has_maloja_key: true,
        },
        webhooks: {
          plex: 'https://your-nowheard.example/api/webhook/plex?token=demo-token',
          jellyfin: 'https://your-nowheard.example/api/webhook/jellyfin?token=demo-token',
          webscrobbler: 'https://your-nowheard.example/api/webhook/webscrobbler?token=demo-token',
          generic: 'https://your-nowheard.example/api/scrobble?token=demo-token',
        },
        presets: state.presets,
        transformers: state.transformers,
        dlq: state.dlq,
        discord: state.discord,
      });
    }
    if (p === '/api/pipeline/clients' && method === 'POST') {
      state.clients[body.id] = !!body.enabled;
      saveState(state);
      return jsonResp({ ok: true });
    }
    if (p === '/api/pipeline/sources' || p === '/api/pipeline/discord') {
      if (p === '/api/pipeline/discord') {
        state.discord = {
          ...state.discord,
          enabled: !!body.discord_rpc_enabled,
          client_id: body.discord_client_id || state.discord.client_id,
          display_mode: body.discord_display_mode || state.discord.display_mode,
          button1_enabled: !!body.discord_button1_enabled,
          button1_label: body.discord_button1_label || state.discord.button1_label,
          button1_platform: body.discord_button1_platform || state.discord.button1_platform,
          button2_enabled: !!body.discord_button2_enabled,
          button2_label: body.discord_button2_label || state.discord.button2_label,
          button2_url: body.discord_button2_url || state.discord.button2_url,
        };
        saveState(state);
      }
      return jsonResp({ ok: true });
    }
    if (p.startsWith('/api/pipeline/test/')) return jsonResp({ ok: true, message: 'Connected successfully (demo).' });
    if (p === '/api/pipeline/transformers/presets' && method === 'POST') {
      state.presets = { ...state.presets, ...body };
      saveState(state);
      return jsonResp({ ok: true });
    }
    if (p === '/api/pipeline/transformers/test' && method === 'POST') {
      return jsonResp(applyTransformers(body.track, body.artist, body.album));
    }
    if (p === '/api/pipeline/transformers' && method === 'POST') {
      state.transformers.push({ id: Date.now(), name: body.name || 'Custom Rule', field: body.field || 'track', pattern: body.pattern || '', replacement: body.replacement || '', enabled: true, priority: 100 });
      saveState(state);
      return jsonResp({ ok: true });
    }
    if (p.startsWith('/api/pipeline/transformers/') && p.endsWith('/toggle')) {
      const id = Number(p.split('/')[4]);
      const r = state.transformers.find(x => x.id === id);
      if (r) r.enabled = !!body.enabled;
      saveState(state);
      return jsonResp({ ok: true });
    }
    if (p.startsWith('/api/pipeline/transformers/') && method === 'DELETE') {
      const id = Number(p.split('/').pop());
      state.transformers = state.transformers.filter(x => x.id !== id);
      saveState(state);
      return jsonResp({ ok: true });
    }
    if (p === '/api/pipeline/dlq/retry-all' && method === 'POST') {
      const n = state.dlq.length;
      state.dlq = [];
      saveState(state);
      return jsonResp({ ok: true, recovered: n, remaining: 0 });
    }
    if (p.startsWith('/api/pipeline/dlq/') && p.endsWith('/retry')) {
      const id = Number(p.split('/')[4]);
      state.dlq = state.dlq.filter(x => x.id !== id);
      saveState(state);
      return jsonResp({ ok: true, message: 'Sent.' });
    }
    if (p.startsWith('/api/pipeline/dlq') && method === 'DELETE') {
      if (p === '/api/pipeline/dlq') state.dlq = [];
      else state.dlq = state.dlq.filter(x => x.id !== Number(p.split('/').pop()));
      saveState(state);
      return jsonResp({ ok: true });
    }
    if (p === '/api/invites' && method === 'POST') {
      state.invites = [...(state.invites || []), { id: String(Date.now()), role: 'user', expires_at: Math.floor(Date.now() / 1000) + 7 * 86400 }];
      saveState(state);
      return jsonResp({ ok: true, link: '/join/this-is-only-a-demo', expires_at: state.invites[state.invites.length - 1].expires_at });
    }
    if (p.startsWith('/api/invites/') && method === 'DELETE') {
      state.invites = (state.invites || []).filter((i) => i.id !== p.split('/').pop());
      saveState(state);
      return jsonResp({ ok: true });
    }
    if (p === '/api/players') {
      state.players = body.limit;
      saveState(state);
      return jsonResp({ ok: true, limit: body.limit });
    }
    if (p === '/api/users') {
      return jsonResp({
        items: state.users.map((u, i) => ({ ...u, main: i === 0, you: i === 0, shared: { plex: '', jellyfin: '', ...(u.shared || {}) } })),
        invites: state.invites || [],
        servers: ['plex'],
        players: { limit: state.players || 1, most: 6, suggested: 1 },
      });
    }
    if (p.startsWith('/api/users/')) {
      const id = Number(p.split('/')[3]);
      const u = state.users.find((x) => x.id === id);
      if (method === 'DELETE') state.users = state.users.filter((x) => x.id !== id);
      else if (p.endsWith('/role') && u) u.role = body.role || 'user';
      else if (p.endsWith('/shared') && u) u.shared = { ...(u.shared || {}), [body.server]: body.name };
      else if (p.endsWith('/reset')) return jsonResp({ ok: true, link: '/join/this-is-only-a-demo', expires_at: Math.floor(Date.now() / 1000) + 86400 });
      saveState(state);
      return jsonResp({ ok: true });
    }
    if (p === '/api/account/profile') return jsonResp({ ok: true, username: body.username || 'demo' });

    return jsonResp({ ok: true });
  };

  document.addEventListener('DOMContentLoaded', () => {
    const bar = document.createElement('div');
    bar.className = 'material border-b border-sep px-4 py-2 text-[13px] text-ink-2 flex flex-wrap items-center justify-between gap-2 sticky top-0 z-50';
    bar.innerHTML =
      '<div class="flex items-center gap-2"><span class="w-2 h-2 rounded-full bg-green"></span><span><strong class="text-ink">Nowheard Demo</strong> · the real app, running in your browser</span></div>' +
      '<div class="flex items-center gap-4"><a href="/" class="hover:text-ink">Back to website</a><a href="/#deploy" class="text-accent font-semibold">Get Nowheard</a></div>';
    document.body.insertBefore(bar, document.body.firstChild);

    const fixLinks = (root) => {
      root.querySelectorAll('a[href^="/"]').forEach(a => {
        const h = a.getAttribute('href');
        if (h.startsWith('/demo') || h.startsWith('/api/') || /\.(css|js|svg|png|json)$/.test(h)) return;
        if (h === '/' && a.closest('[data-demo-bar]')) return;
        a.setAttribute('href', '/demo' + (h === '/' ? '/' : h));
      });
    };
    bar.setAttribute('data-demo-bar', '');
    fixLinks(document.querySelector('main') || document.body);
    new MutationObserver(() => fixLinks(document.querySelector('main') || document.body)).observe(document.body, { childList: true, subtree: true });

    if (isLoginPage) {
      const form = document.querySelector('form');
      const uIn = document.getElementById('username');
      const pIn = document.getElementById('password');
      if (uIn && !uIn.value) uIn.value = 'demo';
      if (pIn && !pIn.value) pIn.value = 'nowheard';
      if (form) {
        const hint = document.createElement('div');
        hint.className = 'mt-5 text-[13px] text-ink-2 flex items-center justify-between gap-2';
        hint.innerHTML = '<span>Demo: <code class="text-ink">demo</code> / <code class="text-ink">nowheard</code></span><button type="button" id="demoFastLogin" class="text-accent font-semibold">Instant Sign In</button>';
        form.parentElement.appendChild(hint);
        document.getElementById('demoFastLogin').addEventListener('click', () => {
          sessionStorage.setItem(AUTH_KEY, '1');
          location.href = '/demo/';
        });
        form.addEventListener('submit', (e) => {
          e.preventDefault();
          if (uIn.value.trim() === 'demo' && pIn.value === 'nowheard') {
            sessionStorage.setItem(AUTH_KEY, '1');
            location.href = '/demo/';
          } else {
            alert('Use demo credentials: username "demo" and password "nowheard".');
          }
        });
      }
      return;
    }

    document.querySelectorAll('a[href="/demo/logout"]').forEach(a => {
      a.addEventListener('click', (e) => {
        e.preventDefault();
        sessionStorage.removeItem(AUTH_KEY);
        location.href = '/demo/login';
      });
    });

    hydrateArtwork();
  });
})();
