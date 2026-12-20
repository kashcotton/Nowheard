(() => {
  const SOURCE_NAMES = {
    apple_music: 'Apple Music', lastfm: 'Last.fm', listenbrainz: 'ListenBrainz', plex: 'Plex', jellyfin: 'Jellyfin',
    subsonic: 'Navidrome', webscrobbler: 'Web Scrobbler', webhook: 'Shortcut', endpoint: 'Connected App',
    spotify: 'Spotify', ytmusic: 'YouTube Music', navidrome: 'Navidrome', web: 'Web Players', maloja: 'Maloja', import: 'Imported', resend: 'Resent', shortcut: 'Shortcut', dlq: 'Retry',
  };

  const WEB_NAMES = { spotify: 'Spotify', soundcloud: 'SoundCloud', apple: 'Apple Music', tidal: 'TIDAL', deezer: 'Deezer', bandcamp: 'Bandcamp', youtube: 'YouTube' };

  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const sourceName = (src) => {
    const raw = String(src || '');
    const [base, sub] = raw.split(':');
    if (base === 'import') return 'Imported from ' + (SOURCE_NAMES[sub] || sub || 'history');
    if (base === 'web' && sub) return (WEB_NAMES[sub] || 'Web Player') + ' (Web)';
    if (base === 'endpoint' && sub) return SOURCE_NAMES[sub] || sub.charAt(0).toUpperCase() + sub.slice(1);
    if (base === 'webscrobbler' && sub) return sub.charAt(0).toUpperCase() + sub.slice(1) + ' (Web)';
    return SOURCE_NAMES[base] || (base ? base.charAt(0).toUpperCase() + base.slice(1) : 'Unknown');
  };

  const art = (item, size) => {
    if (item && item.artwork) return item.artwork;
    const q = new URLSearchParams({ artist: (item && item.artist) || '', track: (item && item.track) || '' });
    return '/api/artwork?' + q.toString();
  };

  const clock = (sec) => {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = String(s % 60).padStart(2, '0');
    return h ? `${h}:${String(m).padStart(2, '0')}:${r}` : `${m}:${r}`;
  };

  const ago = (ts) => {
    const diff = Math.max(0, Date.now() / 1000 - Number(ts));
    if (diff < 60) return 'Just now';
    if (diff < 3600) return Math.floor(diff / 60) + 'm ago';
    if (diff < 86400) return Math.floor(diff / 3600) + 'h ago';
    const d = new Date(Number(ts) * 1000);
    if (diff < 7 * 86400) return d.toLocaleDateString(undefined, { weekday: 'long' });
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: d.getFullYear() === new Date().getFullYear() ? undefined : 'numeric' });
  };

  const number = (n) => Number(n || 0).toLocaleString();

  const json = async (url, opts = {}) => {
    const init = { ...opts };
    if (init.body && typeof init.body !== 'string' && !(init.body instanceof FormData)) {
      init.body = JSON.stringify(init.body);
      init.headers = { 'Content-Type': 'application/json', ...(init.headers || {}) };
    }
    const res = await fetch(url, init);
    if (res.status === 401) { location.href = '/login'; throw new Error('Signed out'); }
    let data = {};
    try { data = await res.json(); } catch (e) { data = {}; }
    if (!res.ok && data.ok === undefined) data.ok = false;
    return data;
  };

  const toast = (msg, ok = true) => (window.nhToast ? window.nhToast(msg, ok) : alert(msg));

  const ask = ({ title, text = '', action = 'OK', danger = false, input = null }) => new Promise((resolve) => {
    const box = document.createElement('dialog');
    box.className = 'ask';
    box.setAttribute('aria-labelledby', 'ask-title');
    box.innerHTML = `<form method="dialog" class="p-6 space-y-4">
      <div><h2 id="ask-title" class="text-[19px] font-semibold">${esc(title)}</h2>${text ? `<p class="mt-1.5 text-[15px] text-ink-2 break-words">${esc(text)}</p>` : ''}</div>
      ${input ? `<label class="block text-[13px] text-ink-2">${esc(input.label)}<input name="value" type="${input.type || 'text'}" ${input.minlength ? `minlength="${input.minlength}"` : ''} placeholder="${esc(input.placeholder || '')}" autocomplete="${input.autocomplete || 'off'}" required class="field mt-1"></label>` : ''}
      <div class="flex justify-end gap-3"><button type="button" data-cancel class="btn-secondary">Cancel</button><button type="submit" class="${danger ? 'btn-danger' : 'btn-accent'}">${esc(action)}</button></div>
    </form>`;
    let answer = input ? null : false;
    box.querySelector('[data-cancel]').addEventListener('click', () => box.close());
    box.querySelector('form').addEventListener('submit', () => { answer = input ? box.querySelector('[name=value]').value : true; });
    box.addEventListener('click', (e) => { if (e.target === box) box.close(); });
    box.addEventListener('close', () => { box.remove(); resolve(answer); });
    document.body.appendChild(box);
    box.showModal();
    (box.querySelector('input') || box.querySelector(danger ? '[data-cancel]' : '[type=submit]')).focus();
  });

  const artistArt = (item) => {
    if (item && item.image) return item.image;
    const q = new URLSearchParams({ name: (item && item.artist) || '' });
    if (item && item.artwork) q.set('fallback', item.artwork);
    return '/api/artist-image?' + q.toString();
  };

  const musicLink = (kind, item) => {
    const q = new URLSearchParams({ artist: item.artist || '' });
    if (kind !== 'artist') q.set('name', (kind === 'album' ? item.album : item.track) || '');
    return `/music/${kind}?` + q.toString();
  };

  const heart = (item, extra = '') => `<button type="button" class="heart ${extra}" data-love aria-pressed="${!!item.loved}" aria-label="Love ${esc(item.track)}" data-artist="${esc(item.artist)}" data-track="${esc(item.track)}" data-album="${esc(item.album || '')}" data-artwork="${esc(item.artwork || '')}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20.2S3.8 15.4 3.8 9.4A4.5 4.5 0 0112 6.9a4.5 4.5 0 018.2 2.5c0 6-8.2 10.8-8.2 10.8z"/></svg></button>`;

  document.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-love]');
    if (!b) return;
    e.preventDefault();
    e.stopPropagation();
    const on = b.getAttribute('aria-pressed') !== 'true';
    b.setAttribute('aria-pressed', String(on));
    const { artist, track, album, artwork } = b.dataset;
    const d = await json('/api/love', { method: 'POST', body: { artist, track, album, artwork, on } }).catch(() => ({}));
    if (!d.ok) {
      b.setAttribute('aria-pressed', String(!on));
      toast('Couldn’t save that. Try again.', false);
      return;
    }
    document.dispatchEvent(new CustomEvent('nh:love', { detail: { artist, track, on } }));
  }, true);

  window.NH = { esc, sourceName, art, artistArt, clock, ago, number, json, toast, ask, musicLink, heart };
})();
