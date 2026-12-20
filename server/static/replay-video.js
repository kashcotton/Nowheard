(() => {
  const ENCODER = new URL('encoder/', document.currentScript.src).href;
  const W = 1080;
  const H = 1920;
  const FPS = 60;
  const FONT = '-apple-system, BlinkMacSystemFont, "SF Pro Display", "Helvetica Neue", Helvetica, Arial, sans-serif';
  const font = (weight, size) => `${weight} ${size}px ${FONT}`;
  const clamp = (v, a = 0, b = 1) => Math.max(a, Math.min(b, v));
  const outQuint = (t) => 1 - Math.pow(1 - clamp(t), 5);
  const outExpo = (t) => { t = clamp(t); return t >= 1 ? 1 : 1 - Math.pow(2, -10 * t); };
  const inOutCubic = (t) => { t = clamp(t); return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; };
  const spring = (t) => { t = clamp(t); return t >= 1 ? 1 : 1 - Math.exp(-9 * t) * (Math.cos(9 * t) + Math.sin(9 * t)); };
  const local = (t, start, len) => clamp((t - start) / len);
  const fmt = (n) => Number(n || 0).toLocaleString();
  const fmtHour = (h) => (h % 12 || 12) + (h < 12 ? ' AM' : ' PM');
  const rad = (d) => (d * Math.PI) / 180;
  const yieldNow = () => new Promise((r) => { const ch = new MessageChannel(); ch.port1.onmessage = () => r(); ch.port2.postMessage(0); });

  function loadImage(src) {
    return new Promise((resolve) => {
      if (!src) { resolve(null); return; }
      const img = new Image();
      img.crossOrigin = 'anonymous';
      img.decoding = 'async';
      const done = (v) => { clearTimeout(timer); resolve(v); };
      const timer = setTimeout(() => done(null), 12000);
      img.onload = () => done(img.naturalWidth ? img : null);
      img.onerror = () => done(null);
      img.src = src;
    });
  }

  function isClean(img) {
    try {
      const c = document.createElement('canvas');
      c.width = c.height = 2;
      const g = c.getContext('2d');
      g.drawImage(img, 0, 0, 2, 2);
      g.getImageData(0, 0, 1, 1);
      return true;
    } catch (e) {
      return false;
    }
  }

  function tinted(img, color) {
    if (!img) return null;
    const c = document.createElement('canvas');
    c.width = 256; c.height = 256;
    const g = c.getContext('2d');
    const k = 256 / Math.max(img.naturalWidth, img.naturalHeight);
    const w = img.naturalWidth * k;
    const h = img.naturalHeight * k;
    g.drawImage(img, (256 - w) / 2, (256 - h) / 2, w, h);
    g.globalCompositeOperation = 'source-in';
    g.fillStyle = color;
    g.fillRect(0, 0, 256, 256);
    return c;
  }

  function palette(r, gg, b) {
    const y = (0.299 * r + 0.587 * gg + 0.114 * b) / 255;
    const dark = y <= 0.62;
    return {
      bg: `rgb(${r},${gg},${b})`,
      ink: dark ? '#ffffff' : '#111111',
      soft: dark ? 'rgba(255,255,255,0.74)' : 'rgba(17,17,17,0.66)',
      faint: dark ? 'rgba(255,255,255,0.26)' : 'rgba(17,17,17,0.18)',
      dark,
    };
  }

  const BRAND = palette(243, 56, 9);

  function swatches(img) {
    if (!img) return [];
    const c = document.createElement('canvas');
    c.width = c.height = 48;
    const g = c.getContext('2d', { willReadFrequently: true });
    g.drawImage(img, 0, 0, 48, 48);
    let px;
    try { px = g.getImageData(0, 0, 48, 48).data; } catch (e) { return []; }
    const buckets = new Map();
    for (let i = 0; i < px.length; i += 4) {
      const r = px[i], gg = px[i + 1], b = px[i + 2];
      const max = Math.max(r, gg, b), min = Math.min(r, gg, b);
      const k = (r >> 5) * 64 + (gg >> 5) * 8 + (b >> 5);
      const e = buckets.get(k) || { n: 0, r: 0, g: 0, b: 0, sat: 0, lum: 0 };
      e.n++; e.r += r; e.g += gg; e.b += b;
      e.sat += max ? (max - min) / max : 0;
      e.lum += (max + min) / 510;
      buckets.set(k, e);
    }
    const ranked = [...buckets.values()].map((e) => {
      const sat = e.sat / e.n;
      const lum = e.lum / e.n;
      return { rgb: [e.r / e.n, e.g / e.n, e.b / e.n].map(Math.round), score: e.n * (0.3 + sat * 1.6) * (lum > 0.1 && lum < 0.93 ? 1 : 0.12) };
    }).sort((x, y) => y.score - x.score);
    const picked = [];
    for (const r of ranked) {
      if (r.score < 4) break;
      if (picked.every((p) => dist(p, r.rgb) > 70)) picked.push(r.rgb);
      if (picked.length === 5) break;
    }
    return picked;
  }

  function dist(a, b) {
    return Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
  }

  function chooser() {
    let prev = [243, 56, 9];
    return (imgs) => {
      const pool = imgs.filter(Boolean).flatMap((im) => swatches(im));
      let pick = pool.find((rgb) => dist(rgb, prev) > 110);
      if (!pick && pool.length) pick = pool.reduce((best, rgb) => (dist(rgb, prev) > dist(best, prev) ? rgb : best), pool[0]);
      if (!pick) return BRAND;
      prev = pick;
      return palette(pick[0], pick[1], pick[2]);
    };
  }

  function coverDraw(g, img, x, y, w, h, fx = 0.5, fy = 0.5) {
    const iw = img.naturalWidth || img.width;
    const ih = img.naturalHeight || img.height;
    const s = Math.max(w / iw, h / ih);
    const dw = iw * s;
    const dh = ih * s;
    g.drawImage(img, x + (w - dw) * fx, y + (h - dh) * fy, dw, dh);
  }

  function rr(g, x, y, w, h, r) {
    g.beginPath();
    if (g.roundRect) g.roundRect(x, y, w, h, r);
    else g.rect(x, y, w, h);
  }

  function monogram(g, name, x, y, s) {
    const grad = g.createLinearGradient(0, y, 0, y + s);
    grad.addColorStop(0, '#A5ABB8');
    grad.addColorStop(1, '#858994');
    g.fillStyle = grad;
    g.fillRect(x, y, s, s);
    const words = String(name || '♪').replace(/^the\s+/i, '').split(/\s+/).filter(Boolean);
    const letters = (words.slice(0, 2).map((w) => [...w][0]).join('') || '♪').toUpperCase();
    g.save();
    g.fillStyle = '#fff';
    g.font = font(600, Math.round(s * 0.4));
    g.textAlign = 'center';
    g.textBaseline = 'middle';
    g.fillText(letters, x + s / 2, y + s / 2);
    g.restore();
  }

  const ids = new WeakMap();
  let nextId = 0;
  const idOf = (o) => {
    if (!o) return 0;
    if (!ids.has(o)) ids.set(o, ++nextId);
    return ids.get(o);
  };

  function makeSprites() {
    const cache = new Map();
    const make = (key, side, paint) => {
      let c = cache.get(key);
      if (c) return c;
      c = document.createElement('canvas');
      c.width = c.height = Math.ceil(side);
      const x = c.getContext('2d');
      x.imageSmoothingQuality = 'high';
      x.translate(c.width / 2, c.height / 2);
      paint(x);
      cache.set(key, c);
      return c;
    };
    return {
      cover(img, size, radius, name) {
        const pad = Math.ceil(size * 0.24);
        return make(`c${idOf(img)}|${size}|${radius}|${img ? '' : name}`, size + pad * 2, (x) => {
          const r = size * radius;
          x.shadowColor = 'rgba(0,0,0,0.36)';
          x.shadowBlur = size * 0.11;
          x.shadowOffsetY = size * 0.045;
          rr(x, -size / 2, -size / 2, size, size, r);
          x.fillStyle = '#000';
          x.fill();
          x.shadowColor = 'transparent';
          rr(x, -size / 2, -size / 2, size, size, r);
          x.clip();
          if (img) coverDraw(x, img, -size / 2, -size / 2, size, size);
          else monogram(x, name, -size / 2, -size / 2, size);
        });
      },
      disc(img, r, bw, border, name) {
        const pad = Math.ceil(r * 0.42);
        return make(`d${idOf(img)}|${r}|${bw}|${border}|${img ? '' : name}`, (r + pad) * 2, (x) => {
          x.shadowColor = 'rgba(0,0,0,0.32)';
          x.shadowBlur = r * 0.24;
          x.shadowOffsetY = r * 0.1;
          x.beginPath();
          x.arc(0, 0, r + r * bw, 0, Math.PI * 2);
          x.fillStyle = border;
          x.fill();
          x.shadowColor = 'transparent';
          x.beginPath();
          x.arc(0, 0, r, 0, Math.PI * 2);
          x.clip();
          if (img) coverDraw(x, img, -r, -r, r * 2, r * 2, 0.5, 0.28);
          else monogram(x, name, -r, -r, r * 2);
        });
      },
      sticker(n, r, fill, color) {
        return make(`s${n}|${r}|${fill}|${color}`, r * 3, (x) => {
          x.shadowColor = 'rgba(0,0,0,0.25)';
          x.shadowBlur = r * 0.4;
          x.shadowOffsetY = r * 0.12;
          x.beginPath();
          x.arc(0, 0, r, 0, Math.PI * 2);
          x.fillStyle = fill;
          x.fill();
          x.shadowColor = 'transparent';
          x.fillStyle = color;
          x.font = font(900, Math.round(r * 1.05));
          x.textAlign = 'center';
          x.textBaseline = 'middle';
          x.fillText(String(n), 0, r * 0.05);
        });
      },
      vinyl(r, label) {
        return make(`v${r}|${label}`, r * 2.4, (x) => {
          x.shadowColor = 'rgba(0,0,0,0.35)';
          x.shadowBlur = r * 0.15;
          x.beginPath();
          x.arc(0, 0, r, 0, Math.PI * 2);
          x.fillStyle = '#111';
          x.fill();
          x.shadowColor = 'transparent';
          x.strokeStyle = 'rgba(255,255,255,0.07)';
          x.lineWidth = 2;
          for (let k = r * 0.42; k < r * 0.98; k += 12) { x.beginPath(); x.arc(0, 0, k, 0, Math.PI * 2); x.stroke(); }
          x.strokeStyle = 'rgba(255,255,255,0.16)';
          x.lineWidth = 6;
          x.beginPath();
          x.arc(0, 0, r * 0.8, rad(-60), rad(-25));
          x.stroke();
          x.beginPath();
          x.arc(0, 0, r * 0.33, 0, Math.PI * 2);
          x.fillStyle = label;
          x.fill();
          x.beginPath();
          x.arc(0, 0, 12, 0, Math.PI * 2);
          x.fillStyle = '#111';
          x.fill();
        });
      },
    };
  }

  function shorten(g, str, maxW) {
    if (g.measureText(str).width <= maxW) return str;
    const chars = Array.from(String(str));
    let lo = 1;
    let hi = chars.length;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (g.measureText(chars.slice(0, mid).join('').trimEnd() + '…').width <= maxW) lo = mid;
      else hi = mid - 1;
    }
    return chars.slice(0, lo).join('').trimEnd() + '…';
  }

  const fits = new Map();
  function fitFont(g, str, maxW, size, weight, min = 40) {
    const key = `${str}|${maxW}|${size}|${weight}|${min}`;
    if (fits.has(key)) return fits.get(key);
    let s = size;
    g.save();
    g.font = font(weight, s);
    while (s > min && g.measureText(str).width > maxW) {
      s -= 4;
      g.font = font(weight, s);
    }
    g.restore();
    fits.set(key, s);
    return s;
  }

  function wrap(g, str, maxW, maxLines) {
    const words = String(str || '').split(/\s+/).filter(Boolean);
    const lines = [];
    let cur = '';
    for (const w of words) {
      const next = cur ? cur + ' ' + w : w;
      if (g.measureText(next).width <= maxW || !cur) cur = next;
      else { lines.push(cur); cur = w; }
    }
    if (cur) lines.push(cur);
    if (lines.length > maxLines) {
      const kept = lines.slice(0, maxLines);
      let last = kept[maxLines - 1];
      while (last.length > 1 && g.measureText(last + '…').width > maxW) last = last.slice(0, -1);
      kept[maxLines - 1] = last + '…';
      return kept;
    }
    return lines;
  }

  function text(g, str, x, y, { size = 48, weight = 700, color = '#fff', align = 'left', alpha = 1, maxW = 0, track = -0.02, rise = 1 } = {}) {
    if (alpha <= 0.002 || rise <= 0) return;
    const s = maxW ? fitFont(g, str, maxW, size, weight, Math.round(size * 0.5)) : size;
    g.save();
    g.globalAlpha *= alpha;
    if (rise < 1) {
      g.beginPath();
      g.rect(-W, y - s * 1.02, W * 3, s * 1.34);
      g.clip();
      y += (1 - outQuint(rise)) * s * 1.12;
    }
    g.fillStyle = color;
    g.textAlign = align;
    g.textBaseline = 'alphabetic';
    g.font = font(weight, s);
    if ('letterSpacing' in g) g.letterSpacing = Math.round(s * track) + 'px';
    g.fillText(maxW ? shorten(g, str, maxW) : str, x, y);
    g.restore();
  }

  function pill(g, str, x, y, { size = 44, fill = '#111', color = '#fff', outline = false, align = 'left', pop = 1 } = {}) {
    g.save();
    g.font = font(800, size);
    const w = g.measureText(str).width + size * 1.5;
    const h = size * 1.8;
    const left = align === 'center' ? x - w / 2 : align === 'right' ? x - w : x;
    if (pop > 0.002) {
      g.globalAlpha *= clamp(pop * 2.5);
      const cx = left + w / 2;
      const cy = y + h / 2;
      const sc = 0.6 + 0.4 * pop;
      g.translate(cx, cy);
      g.scale(sc, sc);
      g.translate(-cx, -cy);
      rr(g, left, y, w, h, h / 2);
      if (outline) {
        g.lineWidth = Math.max(3, size * 0.09);
        g.strokeStyle = fill;
        g.stroke();
        g.fillStyle = fill;
      } else {
        g.fillStyle = fill;
        g.fill();
        g.fillStyle = color;
      }
      g.textAlign = 'center';
      g.textBaseline = 'middle';
      g.fillText(str, cx, cy + size * 0.04);
    }
    g.restore();
    return w;
  }

  const MATRIX = [0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000];

  function cat(parts) {
    let n = 0;
    for (const p of parts) n += p.length;
    const out = new Uint8Array(n);
    let k = 0;
    for (const p of parts) { out.set(p, k); k += p.length; }
    return out;
  }
  const U8 = (n) => Uint8Array.of(n & 255);
  const U16 = (n) => Uint8Array.of((n >> 8) & 255, n & 255);
  const U32s = (arr, signed = false) => {
    const b = new Uint8Array(arr.length * 4);
    const dv = new DataView(b.buffer);
    arr.forEach((v, i) => (signed ? dv.setInt32(i * 4, v) : dv.setUint32(i * 4, v)));
    return b;
  };
  const U32 = (n) => U32s([n]);
  const STR = (s) => Uint8Array.from(s, (c) => c.charCodeAt(0));
  const ZERO = (n) => new Uint8Array(n);
  const box = (type, ...parts) => {
    const body = cat(parts.flat().filter(Boolean));
    return cat([U32(body.length + 8), STR(type), body]);
  };
  const fbox = (type, v, flags, ...parts) => box(type, U8(v), U8(flags >> 16), U8(flags >> 8), U8(flags), ...parts);

  function runs(values) {
    const out = [];
    for (const v of values) {
      const last = out[out.length - 1];
      if (last && last[1] === v) last[0]++;
      else out.push([1, v]);
    }
    return out;
  }

  function trak(t, base) {
    const n = t.sizes.length;
    const offsets = [];
    let o = base + t.at;
    for (const s of t.sizes) { offsets.push(o); o += s; }
    const stts = runs(t.deltas);
    const tables = [
      fbox('stsd', 0, 0, U32(1), t.entry),
      fbox('stts', 0, 0, U32(stts.length), U32s(stts.flat())),
    ];
    if (t.keys && t.keys.length < n) tables.push(fbox('stss', 0, 0, U32(t.keys.length), U32s(t.keys)));
    if (t.cts && t.cts.some((v) => v !== 0)) {
      const c = runs(t.cts);
      tables.push(fbox('ctts', 1, 0, U32(c.length), U32s(c.flat(), true)));
    }
    tables.push(
      fbox('stsc', 0, 0, U32(1), U32(1), U32(1), U32(1)),
      fbox('stsz', 0, 0, U32(0), U32(n), U32s(t.sizes)),
      fbox('stco', 0, 0, U32(n), U32s(offsets)),
    );
    const video = t.kind === 'vide';
    const trim = t.skip ? box('edts', fbox('elst', 0, 0, U32(1), U32(t.movieDur), U32(t.skip), U16(1), U16(0))) : null;
    return box('trak',
      fbox('tkhd', 0, 3, U32(0), U32(0), U32(t.id), U32(0), U32(t.movieDur), ZERO(8), U16(0), U16(0), U16(video ? 0 : 0x0100), U16(0), U32s(MATRIX), U32(video ? W * 65536 : 0), U32(video ? H * 65536 : 0)),
      trim,
      box('mdia',
        fbox('mdhd', 0, 0, U32(0), U32(0), U32(t.timescale), U32(t.deltas.reduce((a, b) => a + b, 0)), U16(0x55c4), U16(0)),
        fbox('hdlr', 0, 0, U32(0), STR(t.kind), ZERO(12), STR(video ? 'VideoHandler' : 'SoundHandler'), U8(0)),
        box('minf',
          video ? fbox('vmhd', 0, 1, ZERO(8)) : fbox('smhd', 0, 0, ZERO(4)),
          box('dinf', fbox('dref', 0, 0, U32(1), fbox('url ', 0, 1))),
          box('stbl', ...tables))));
  }

  function muxMp4({ video, audio, movieDur }) {
    const tracks = [];
    const data = [];
    let at = 0;
    const vSizes = video.chunks.map((c) => c.data.length);
    tracks.push({
      kind: 'vide', id: 1, timescale: video.timescale, movieDur, at,
      sizes: vSizes,
      deltas: video.chunks.map(() => video.frameDur),
      cts: video.chunks.map((c, i) => Math.round((c.ts * video.timescale) / 1e6) - i * video.frameDur),
      keys: video.chunks.map((c, i) => (c.key ? i + 1 : 0)).filter(Boolean),
      entry: box('avc1', ZERO(6), U16(1), U16(0), U16(0), ZERO(12), U16(W), U16(H), U32(0x00480000), U32(0x00480000), U32(0), U16(1), ZERO(32), U16(0x18), U16(0xffff), box('avcC', video.desc), video.bt709 ? box('colr', STR('nclx'), U16(1), U16(1), U16(1), U8(0)) : null),
    });
    video.chunks.forEach((c) => data.push(c.data));
    at += vSizes.reduce((a, b) => a + b, 0);
    if (audio && audio.chunks.length) {
      const dsi = cat([U8(5), U8(audio.desc.length), audio.desc]);
      const dcd = cat([U8(4), U8(13 + dsi.length), U8(0x40), U8(0x15), ZERO(3), U32(192000), U32(192000), dsi]);
      const sl = Uint8Array.of(6, 1, 2);
      const es = cat([U8(3), U8(3 + dcd.length + sl.length), U16(1), U8(0), dcd, sl]);
      const aSizes = audio.chunks.map((c) => c.data.length);
      tracks.push({
        kind: 'soun', id: 2, timescale: audio.sr, movieDur, at, skip: audio.skip,
        sizes: aSizes,
        deltas: audio.chunks.map(() => 1024),
        entry: box('mp4a', ZERO(6), U16(1), ZERO(8), U16(2), U16(16), U16(0), U16(0), U32(audio.sr * 65536), fbox('esds', 0, 0, es)),
      });
      audio.chunks.forEach((c) => data.push(c.data));
      at += aSizes.reduce((a, b) => a + b, 0);
    }
    const ftyp = box('ftyp', STR('isom'), U32(0x200), STR('isomiso2avc1mp41'));
    const moovFor = (base) => box('moov',
      fbox('mvhd', 0, 0, U32(0), U32(0), U32(1000), U32(movieDur), U32(0x00010000), U16(0x0100), ZERO(10), U32s(MATRIX), ZERO(24), U32(tracks.length + 1)),
      ...tracks.map((t) => trak(t, base)));
    const size = moovFor(0).length;
    const moov = moovFor(ftyp.length + size + 8);
    return new Blob([ftyp, moov, U32(at + 8), STR('mdat'), ...data], { type: 'video/mp4' });
  }

  const bytesOf = (d) => (ArrayBuffer.isView(d) ? new Uint8Array(d.buffer, d.byteOffset, d.byteLength) : new Uint8Array(d)).slice();

  async function prepare(data, opts = {}) {
    const artists = (data.top_artists || []).slice(0, 5);
    const tracks = (data.top_tracks || []).slice(0, 5);
    const album = (data.top_albums || [])[0] || null;
    const artistSrc = opts.artistArt || ((a) => a.image || a.artwork);
    const artSrc = opts.art || ((t) => t.artwork);

    const [artistImgs, trackImgs, albumImg, logo] = await Promise.all([
      Promise.all(artists.map((a) => loadImage(artistSrc(a)))),
      Promise.all(tracks.map((t) => loadImage(artSrc(t)))),
      album ? loadImage(artSrc({ artwork: album.artwork, artist: album.artist, track: album.album })) : Promise.resolve(null),
      loadImage(opts.logoUrl),
    ]);
    const clean = (img) => (img && isClean(img) ? img : null);
    const aImgs = artistImgs.map(clean);
    const tImgs = trackImgs.map(clean);
    const alImg = clean(albumImg);
    const logoClean = clean(logo);
    const logos = { '#ffffff': tinted(logoClean, '#ffffff'), '#111111': tinted(logoClean, '#111111') };
    const sp = makeSprites();

    const cover = (g, img, cx, cy, size, { rot = 0, scale = 1, radius = 0.05, name = '', alpha = 1 } = {}) => {
      if (scale <= 0.002 || alpha <= 0.002) return;
      const c = sp.cover(img, size, radius, name);
      g.save();
      g.globalAlpha *= alpha;
      g.translate(cx, cy);
      if (rot) g.rotate(rad(rot));
      if (scale !== 1) g.scale(scale, scale);
      g.drawImage(c, -c.width / 2, -c.height / 2);
      g.restore();
    };
    const disc = (g, img, cx, cy, r, { scale = 1, border = '#fff', bw = 0.035, name = '', alpha = 1 } = {}) => {
      if (scale <= 0.002 || alpha <= 0.002) return;
      const c = sp.disc(img, r, bw, border, name);
      g.save();
      g.globalAlpha *= alpha;
      g.translate(cx, cy);
      if (scale !== 1) g.scale(scale, scale);
      g.drawImage(c, -c.width / 2, -c.height / 2);
      g.restore();
    };
    const sticker = (g, n, cx, cy, r, { pop = 1, fill = '#fff', color = '#111' } = {}) => {
      if (pop <= 0.002) return;
      const c = sp.sticker(n, r, fill, color);
      g.save();
      g.globalAlpha *= clamp(pop * 2.5);
      g.translate(cx, cy);
      const s = 0.5 + 0.5 * pop;
      g.scale(s, s);
      g.drawImage(c, -c.width / 2, -c.height / 2);
      g.restore();
    };

    const label = String(data.label || '').replace(/^Replay\s*/i, '');
    const minutes = Number(data.minutes || 0);
    const hours = Math.round(minutes / 60);
    const byHour = data.by_hour || [];
    const peak = byHour.length ? byHour.indexOf(Math.max(...byHour)) : -1;
    const appName = opts.appName || 'Nowheard';
    const firstImg = tImgs[0] || aImgs[0] || alImg;
    const scenes = [];
    const tintFor = chooser();
    const measure = document.createElement('canvas').getContext('2d');
    const lay = (str, maxW, size, min, lines) => {
      const s = fitFont(measure, str, maxW, size, 900, min);
      measure.font = font(900, s);
      return { size: s, lines: wrap(measure, str, maxW, lines) };
    };

    const splits = (words) => words.slice(1).map((_, i) => [words.slice(0, i + 1), words.slice(i + 1)]);
    const block = (words, twoLineMax) => {
      const size = (str, top) => fitFont(measure, str, W - 112, top, 900, 48);
      let best = { size: size(words.join(' '), 240), lines: [words.join(' ')] };
      splits(words).forEach(([a, b]) => {
        const lines = [a.join(' '), b.join(' ')];
        const s = Math.min(size(lines[0], twoLineMax), size(lines[1], twoLineMax));
        if (s > best.size * (best.lines.length > 1 ? 1 : 1.2)) best = { size: s, lines };
      });
      return best;
    };
    const splitName = (name) => {
      const words = String(name || '').split(/\s+/).filter(Boolean);
      if (words.length < 2) return { head: null, tail: block(words, 130) };
      let best = null;
      splits(words).forEach(([a, b]) => {
        const head = block(a, 115);
        const tail = block(b, 130);
        const score = Math.min(head.size, tail.size);
        if (!best || score > best.score) best = { head, tail, score };
      });
      return best;
    };

    const intro = BRAND;
    scenes.push({
      dur: 3.0,
      song: 'artist',
      pal: intro,
      draw(g, t) {
        g.fillStyle = intro.bg;
        g.fillRect(0, 0, W, H);
        const b = outQuint(local(t, 0.15, 0.8));
        if (logos[intro.ink] && b > 0) {
          g.save();
          g.globalAlpha = b;
          g.drawImage(logos[intro.ink], W / 2 - 50, 210 + (1 - b) * 24, 100, 100);
          g.restore();
        }
        const fan = [[1, -250, 860, -13, 440], [2, 250, 860, 13, 440], [0, 0, 790, 0, 540]];
        fan.forEach(([i, dx, cy, rot, size], k) => {
          if (!tracks[i]) return;
          const p = local(t, 0.1 + k * 0.1, 1.1);
          const s = spring(p);
          cover(g, tImgs[i], W / 2 + dx * s, cy + (1 - s) * 160, size, { rot: rot * s, scale: 0.84 + 0.16 * s, alpha: clamp(p * 5), name: tracks[i].track });
        });
        text(g, 'Replay', W / 2, 1390, { size: 250, weight: 900, align: 'center', color: intro.ink, track: -0.05, rise: local(t, 0.5, 0.8) });
        if (label) pill(g, label, W / 2, 1450, { size: 46, fill: intro.ink, color: intro.bg, align: 'center', pop: spring(local(t, 0.85, 0.7)) });
      },
    });

    const mins = tintFor([tImgs[0], firstImg]);
    scenes.push({
      dur: 3.5,
      song: 'artist',
      pal: mins,
      draw(g, t) {
        g.fillStyle = mins.bg;
        g.fillRect(0, 0, W, H);
        const p = local(t, 0, 1.2);
        const s = spring(p);
        if (tracks[0]) cover(g, tImgs[0], W / 2 + 20, 700 + (1 - s) * 140, 700, { rot: 3 - 9 * s, scale: 0.86 + 0.14 * s, alpha: clamp(p * 5), name: tracks[0].track });
        const n = Math.round(minutes * outExpo(local(t, 0.3, 1.8)));
        text(g, fmt(n), 56, 1440, { size: 400, weight: 900, color: mins.ink, maxW: W - 100, track: -0.06, rise: local(t, 0.2, 0.8) });
        const w1 = pill(g, 'minutes', 64, 1500, { size: 50, fill: mins.ink, color: mins.bg, pop: spring(local(t, 0.9, 0.7)) });
        if (hours >= 2) pill(g, `≈ ${fmt(hours)} hours`, 64 + w1 + 20, 1500, { size: 50, fill: mins.ink, outline: true, pop: spring(local(t, 1.0, 0.7)) });
        text(g, `${fmt(data.plays)} plays · ${fmt(data.unique_artists)} artists · ${fmt(data.unique_tracks)} songs`, 64, 1780, { size: 38, weight: 600, color: mins.soft, maxW: W - 128, rise: local(t, 1.3, 0.7) });
      },
    });

    if (artists[0]) {
      const top = artists[0];
      const pal = tintFor([aImgs[0], firstImg]);
      const { head, tail } = splitName(top.artist);
      scenes.push({
        dur: 4.0,
        song: 'artist',
        pal,
        draw(g, t) {
          g.fillStyle = pal.bg;
          g.fillRect(0, 0, W, H);
          text(g, 'Your #1 artist', 64, 250, { size: 40, weight: 700, color: pal.soft, rise: local(t, 0.1, 0.6) });
          if (head) {
            const a = outExpo(local(t, 0.2, 1.0));
            head.lines.forEach((ln, i) => text(g, ln, 56 - (1 - a) * 760, 520 - head.size * (0.22 + head.lines.length - 1 - i), { size: head.size, weight: 900, color: pal.ink, maxW: W - 112, track: -0.05, alpha: clamp(local(t, 0.2, 0.25)) }));
          }
          const p = local(t, 0.05, 1.2);
          const s = spring(p);
          disc(g, aImgs[0], W / 2, 930 + (1 - s) * 80, 380, { scale: 0.78 + 0.22 * s, alpha: clamp(p * 5), name: top.artist });
          const b = outExpo(local(t, 0.35, 1.0));
          tail.lines.forEach((ln, i) => text(g, ln, W - 56 + (1 - b) * 760, 1490 + tail.size * (0.35 + i - (tail.lines.length - 1) / 2), { size: tail.size, weight: 900, color: pal.ink, align: 'right', maxW: W - 112, track: -0.05, alpha: clamp(local(t, 0.35, 0.25)) }));
          const w1 = pill(g, `${fmt(top.minutes)} min`, 64, 1660, { size: 44, fill: '#fff', color: '#111', pop: spring(local(t, 1.0, 0.7)) });
          pill(g, `${fmt(top.plays)} plays`, 64 + w1 + 18, 1660, { size: 44, fill: '#fff', color: '#111', pop: spring(local(t, 1.1, 0.7)) });
        },
      });
    }

    if (artists.length > 1) {
      const pal = tintFor([aImgs[1], aImgs[2], aImgs[0]]);
      scenes.push({
        dur: 3.5,
        song: 'artist',
        pal,
        draw(g, t) {
          g.fillStyle = pal.bg;
          g.fillRect(0, 0, W, H);
          text(g, 'Your rotation.', 56, 390, { size: 140, weight: 900, color: pal.ink, maxW: W - 112, track: -0.05, rise: local(t, 0, 0.8) });
          artists.forEach((ar, i) => {
            const p = local(t, 0.25 + i * 0.09, 0.9);
            if (p <= 0) return;
            const e = outQuint(p);
            const cy = 610 + i * 250;
            g.save();
            g.globalAlpha = clamp(p * 3);
            g.translate((1 - e) * 160, 0);
            disc(g, aImgs[i], 64 + 100, cy, 100, { name: ar.artist, bw: 0.06, scale: 0.9 + 0.1 * e });
            text(g, ar.artist, 310, cy - 4, { size: 64, weight: 800, color: pal.ink, maxW: W - 380 });
            text(g, `${fmt(ar.minutes)} minutes`, 310, cy + 56, { size: 38, weight: 600, color: pal.soft });
            g.restore();
            sticker(g, i + 1, 64 + 26 + (1 - e) * 160, cy - 72, 36, { fill: pal.ink, color: pal.bg, pop: spring(local(t, 0.4 + i * 0.09, 0.6)) });
          });
        },
      });
    }

    if (tracks[0]) {
      const pal = tintFor([tImgs[0], firstImg]);
      const song = tracks[0];
      const ttl = lay(song.track, W - 140, 120, 76, 2);
      scenes.push({
        dur: 4.0,
        song: 'top',
        pal,
        draw(g, t) {
          g.fillStyle = pal.bg;
          g.fillRect(0, 0, W, H);
          const p = local(t, 0, 1.3);
          const s = spring(p);
          cover(g, tImgs[0], W / 2, 820 + (1 - s) * 160, 800, { rot: -10 + 7 * s, scale: 0.82 + 0.18 * s, alpha: clamp(p * 5), name: song.track });
          pill(g, 'Your #1 song', W / 2, 1310, { size: 40, fill: pal.ink, outline: true, align: 'center', pop: spring(local(t, 0.5, 0.7)) });
          ttl.lines.forEach((ln, i) => text(g, ln, W / 2, 1520 + i * ttl.size * 0.98, { maxW: W - 120, size: ttl.size, weight: 900, color: pal.ink, align: 'center', track: -0.04, rise: local(t, 0.6 + i * 0.08, 0.8) }));
          const yAfter = 1520 + (ttl.lines.length - 1) * ttl.size * 0.98;
          text(g, song.artist, W / 2, yAfter + 84, { size: 52, weight: 700, color: pal.soft, align: 'center', maxW: W - 160, rise: local(t, 0.85, 0.7) });
          pill(g, `${fmt(song.plays)} plays`, W / 2, yAfter + 130, { size: 42, fill: pal.ink, color: pal.bg, align: 'center', pop: spring(local(t, 1.05, 0.7)) });
        },
      });
    }

    if (tracks.length > 1) {
      const pal = tintFor([tImgs[1], tImgs[3], tImgs[0]]);
      const spots = [[340, 900, 500, -4], [810, 790, 350, 5], [800, 1190, 330, -3], [270, 1360, 320, 4], [610, 1520, 290, -6]];
      scenes.push({
        dur: 3.5,
        song: 'top',
        pal,
        draw(g, t) {
          g.fillStyle = pal.bg;
          g.fillRect(0, 0, W, H);
          text(g, 'Songs you', 56, 340, { size: 150, weight: 900, color: pal.ink, track: -0.05, rise: local(t, 0, 0.8) });
          text(g, 'wore out.', 56, 480, { size: 150, weight: 900, color: pal.ink, track: -0.05, rise: local(t, 0.08, 0.8) });
          tracks.forEach((tr, i) => {
            const [cx, cy, size, rot] = spots[i];
            const p = local(t, 0.25 + i * 0.08, 1.1);
            const s = spring(p);
            const dy = (1 - s) * 180;
            cover(g, tImgs[i], cx, cy + dy, size, { rot: rot * s, scale: 0.86 + 0.14 * s, alpha: clamp(p * 5), name: tr.track });
            sticker(g, i + 1, cx - size / 2 + 6, cy - size / 2 + 6 + dy, 46, { pop: spring(local(t, 0.5 + i * 0.08, 0.6)) });
          });
          text(g, `1. ${tracks[0].track} · ${fmt(tracks[0].plays)} plays`, 64, 1820, { size: 38, weight: 700, color: pal.ink, maxW: W - 128, rise: local(t, 1.2, 0.7) });
        },
      });
    }

    if (album) {
      const pal = tintFor([alImg, firstImg]);
      const ttl = lay(album.album, W - 128, 130, 80, 2);
      scenes.push({
        dur: 3.0,
        song: 'second',
        pal,
        draw(g, t) {
          g.fillStyle = pal.bg;
          g.fillRect(0, 0, W, H);
          const p = local(t, 0, 1.2);
          const s = spring(p);
          const out = outQuint(local(t, 0.4, 1.1));
          const v = sp.vinyl(330, pal.bg);
          g.save();
          g.globalAlpha = clamp(p * 5);
          g.translate(W / 2 - 60 + out * 230, 780 + (1 - s) * 140);
          g.rotate(t * 1.4);
          g.drawImage(v, -v.width / 2, -v.height / 2);
          g.restore();
          cover(g, alImg, W / 2 - 110, 780 + (1 - s) * 140, 660, { rot: 2 - 5 * s, scale: 0.86 + 0.14 * s, radius: 0.03, alpha: clamp(p * 5), name: album.album });
          pill(g, 'Top album', 64, 1260, { size: 40, fill: pal.ink, outline: true, pop: spring(local(t, 0.5, 0.7)) });
          ttl.lines.forEach((ln, i) => text(g, ln, 60, 1490 + i * ttl.size * 0.98, { maxW: W - 120, size: ttl.size, weight: 900, color: pal.ink, track: -0.045, rise: local(t, 0.6 + i * 0.08, 0.8) }));
          const yAfter = 1490 + (ttl.lines.length - 1) * ttl.size * 0.98;
          text(g, `${album.artist} · ${fmt(album.minutes)} minutes`, 64, yAfter + 90, { size: 44, weight: 700, color: pal.soft, maxW: W - 128, rise: local(t, 0.9, 0.7) });
        },
      });
    }

    if (peak >= 0 && byHour.some((x) => x > 0)) {
      const pal = tintFor([tImgs[2], tImgs[4], tImgs[3], alImg]);
      const max = Math.max(1, ...byHour);
      scenes.push({
        dur: 2.5,
        song: 'second',
        pal,
        draw(g, t) {
          g.fillStyle = pal.bg;
          g.fillRect(0, 0, W, H);
          text(g, 'You listen most around', 64, 420, { size: 60, weight: 700, color: pal.soft, maxW: W - 128, rise: local(t, 0, 0.7) });
          text(g, fmtHour(peak), 50, 700, { size: 330, weight: 900, color: pal.ink, maxW: W - 100, track: -0.06, rise: local(t, 0.1, 0.8) });
          const left = 64;
          const width = W - 128;
          const gap = 10;
          const bw = (width - gap * 23) / 24;
          const base = 1380;
          byHour.forEach((c, h) => {
            const k = outQuint(local(t, 0.25 + h * 0.02, 0.8));
            const bh = Math.max(14, (c / max) * 480) * k;
            if (bh < 1) return;
            g.fillStyle = h === peak ? pal.ink : pal.faint;
            rr(g, left + h * (bw + gap), base - bh, bw, bh, Math.min(bw / 2, bh / 2));
            g.fill();
          });
          const a = outQuint(local(t, 0.4, 0.6));
          ['12 AM', '6 AM', '12 PM', '6 PM'].forEach((l, i) => text(g, l, left + i * 6 * (bw + gap), base + 60, { size: 30, weight: 600, color: pal.soft, alpha: a }));
          if (Number(data.best_streak || 0) > 1) pill(g, `${fmt(data.best_streak)}-day streak`, 64, 1580, { size: 50, fill: pal.ink, color: pal.bg, pop: spring(local(t, 0.9, 0.7)) });
        },
      });
    }

    const outro = BRAND;
    scenes.push({
      dur: 3.0,
      song: 'second',
      pal: outro,
      draw(g, t) {
        g.fillStyle = outro.bg;
        g.fillRect(0, 0, W, H);
        text(g, "That's your", 56, 420, { size: 150, weight: 900, color: outro.ink, track: -0.05, rise: local(t, 0, 0.8) });
        text(g, 'Replay.', 56, 570, { size: 150, weight: 900, color: outro.ink, track: -0.05, rise: local(t, 0.08, 0.8) });
        const stats = [[fmt(minutes), 'minutes'], [fmt(data.plays), 'plays'], [fmt(data.unique_artists), 'artists'], [fmt(data.best_streak), 'day streak']];
        stats.forEach(([v, l], i) => {
          const p = local(t, 0.3 + i * 0.08, 1.0);
          if (p <= 0) return;
          const s = spring(p);
          const x = 64 + (i % 2) * 486;
          const y = 700 + Math.floor(i / 2) * 330 + (1 - s) * 90;
          const cx = x + 233;
          const cy = y + 150;
          const sc = 0.9 + 0.1 * s;
          g.save();
          g.globalAlpha = clamp(p * 5);
          g.translate(cx, cy);
          g.rotate(rad((i % 2 ? 2 : -2) * s));
          g.scale(sc, sc);
          g.translate(-cx, -cy);
          rr(g, x, y, 466, 300, 44);
          g.fillStyle = outro.ink;
          g.fill();
          text(g, v, x + 40, y + 170, { size: 120, weight: 900, color: outro.bg, maxW: 390, track: -0.05 });
          text(g, l, x + 42, y + 240, { size: 40, weight: 700, color: outro.bg, alpha: 0.8 });
          g.restore();
        });
        tracks.forEach((tr, i) => {
          const p = local(t, 0.75 + i * 0.06, 0.9);
          const s = spring(p);
          cover(g, tImgs[i], 64 + 87 + i * 190, 1520 + (1 - s) * 60, 168, { rot: (i % 2 ? 4 : -4) * s, scale: 0.8 + 0.2 * s, radius: 0.08, alpha: clamp(p * 5), name: tr.track });
        });
        text(g, `Made with ${appName}`, W / 2, H - 110, { size: 34, weight: 700, color: outro.soft, align: 'center', alpha: outQuint(local(t, 1.4, 0.6)) });
      },
    });

    const TARGET = opts.duration || 30;
    const raw = scenes.reduce((n, sc) => n + sc.dur, 0);
    const stretch = Math.min(2, TARGET / raw);
    scenes.forEach((sc) => { sc.dur *= stretch; });
    const starts = [];
    let total = 0;
    scenes.forEach((sc) => { starts.push(total); total += sc.dur; });
    total = Math.round(total * 1000) / 1000;
    const TRANS = 0.6;
    const DRIFT = 0.03;

    const canvas = document.createElement('canvas');
    canvas.width = W;
    canvas.height = H;
    const screen = canvas.getContext('2d', { alpha: false });
    let g = screen;
    g.imageSmoothingQuality = 'low';

    function sceneAt(t) {
      let i = 0;
      while (i < scenes.length - 1 && t >= starts[i + 1]) i++;
      return i;
    }

    function overlay(t, i, chromeIndex, bars) {
      const n = scenes.length;
      const pal = scenes[chromeIndex].pal;
      if (bars) {
        const gap = 8;
        const bw = (W - 80 - gap * (n - 1)) / n;
        for (let k = 0; k < n; k++) {
          const x = 40 + k * (bw + gap);
          g.fillStyle = pal.faint;
          rr(g, x, 40, bw, 6, 3);
          g.fill();
          const p = k < i ? 1 : k > i ? 0 : clamp((t - starts[k]) / scenes[k].dur);
          if (p > 0) {
            g.fillStyle = pal.ink;
            rr(g, x, 40, Math.max(6, bw * p), 6, 3);
            g.fill();
          }
        }
      }
      if (chromeIndex > 0 && chromeIndex < n - 1) {
        const lg = logos[pal.ink];
        const mid = 110;
        if (lg) g.drawImage(lg, 40, mid - 26, 52, 52);
        g.font = font(700, 32);
        const cap = g.measureText('R').actualBoundingBoxAscent;
        text(g, label ? `Replay · ${label}` : 'Replay', 106, mid + cap / 2, { size: 32, weight: 700, color: pal.ink, alpha: 0.9, maxW: W - 200 });
      }
    }

    function paint(i, lt) {
      const z = 1 + DRIFT * clamp(lt / scenes[i].dur, 0, 1.2);
      g.save();
      g.translate(W / 2, H * 0.55);
      g.scale(z, z);
      g.translate(-W / 2, -H * 0.55);
      scenes[i].draw(g, lt);
      g.restore();
    }

    function draw(t, bars = true) {
      t = clamp(t, 0, total - 0.001);
      const i = sceneAt(t);
      const lt = t - starts[i];
      let chrome = i;
      if (i > 0 && lt < TRANS) {
        const k = inOutCubic(lt / TRANS);
        const reach = Math.hypot(W, H) * (0.04 + 0.96 * k);
        paint(i - 1, scenes[i - 1].dur + lt);
        g.fillStyle = `rgba(0,0,0,${0.28 * k})`;
        g.fillRect(0, 0, W, H);
        g.save();
        g.beginPath();
        g.arc(W / 2, H * 1.02, reach, 0, Math.PI * 2);
        g.clip();
        paint(i, lt);
        g.restore();
        if (k < 0.5) chrome = i - 1;
      } else {
        paint(i, lt);
      }
      overlay(t, i, chrome, bars);
    }

    scenes.forEach((sc, i) => paint(i, sc.dur));

    const XF = 0.7;
    const actx = opts.audioContext || null;
    let master = null;
    const segs = [];
    let live = [];

    async function loadBuffer(url) {
      if (!actx || !url) return null;
      try {
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 10000);
        const res = await fetch(url, { signal: ctrl.signal, mode: 'cors' });
        clearTimeout(timer);
        if (!res.ok) return null;
        const bytes = await res.arrayBuffer();
        return await new Promise((resolve) => {
          const p = actx.decodeAudioData(bytes, resolve, () => resolve(null));
          if (p && p.catch) p.catch(() => resolve(null));
        });
      } catch (e) {
        return null;
      }
    }

    if (actx) {
      const previews = opts.previews || {};
      const urls = [...new Set(Object.values(previews).filter(Boolean))];
      const buffers = new Map();
      await Promise.all(urls.map(async (u) => buffers.set(u, await loadBuffer(u))));
      const order = ['artist', 'top', 'second'];
      const pick = (key) => {
        if (previews[key] && buffers.get(previews[key])) return previews[key];
        for (const k of order) if (previews[k] && buffers.get(previews[k])) return previews[k];
        return '';
      };
      scenes.forEach((sc, i) => {
        const url = pick(sc.song || 'second');
        if (!url) return;
        const last = segs[segs.length - 1];
        if (last && last.url === url) last.e = starts[i] + sc.dur;
        else segs.push({ url, buffer: buffers.get(url), s: starts[i], e: starts[i] + sc.dur });
      });
      if (segs.length) {
        segs[0].first = true;
        segs[segs.length - 1].last = true;
        segs[segs.length - 1].e = total;
        segs.forEach((sg) => {
          const span = sg.e - sg.s + (sg.first ? 0 : XF) + (sg.last ? 0 : XF);
          const room = sg.buffer.duration - span - 0.2;
          const lead = sg.first ? 0 : XF;
          sg.o = Math.max(lead, Math.min(lead + 4, room + lead));
        });
        master = actx.createGain();
        master.gain.value = 0.9;
        master.connect(actx.destination);
      }
    }

    function scheduleInto(ctx, out, fromT, base, list) {
      const at = (T) => base + (T - fromT);
      for (const sg of segs) {
        const ws = sg.first ? sg.s : sg.s - XF;
        const we = sg.last ? total : sg.e + XF;
        if (we <= fromT) continue;
        const startT = Math.max(ws, fromT);
        const inA = sg.first ? 0 : sg.s - XF;
        const inB = sg.first ? 0.6 : sg.s + XF;
        const outA = sg.last ? total - 2.4 : sg.e - XF;
        const outB = sg.last ? total : sg.e + XF;
        const env = (T) => Math.min(clamp((T - inA) / Math.max(0.001, inB - inA)), clamp((outB - T) / Math.max(0.001, outB - outA)));
        const src = ctx.createBufferSource();
        src.buffer = sg.buffer;
        const gn = ctx.createGain();
        src.connect(gn);
        gn.connect(out);
        gn.gain.setValueAtTime(env(startT), at(startT));
        [inB, outA, outB].filter((T) => T > startT).sort((x, y) => x - y).forEach((T) => gn.gain.linearRampToValueAtTime(env(T), at(T)));
        const bufOff = sg.o + (startT - sg.s);
        src.start(at(startT), Math.max(0, Math.min(sg.buffer.duration - 0.05, bufOff)));
        src.stop(at(we) + 0.05);
        list.push(src);
      }
    }

    function stopAudio() {
      live.forEach((n) => { try { n.stop(); } catch (e) {} try { n.disconnect(); } catch (e) {} });
      live = [];
    }

    let soundOn = !!master;
    let playing = false;
    let startAt = 0;
    let floor = 0;
    let offset = 0;
    let raf = 0;
    const listeners = { frame: [], end: [] };
    const emit = (name, v) => listeners[name].forEach((fn) => fn(v));
    const clock = () => performance.now() / 1000;

    function now() {
      return playing ? Math.max(floor, clock() - startAt) : offset;
    }

    function tick() {
      const t = now();
      draw(t);
      emit('frame', t);
      if (t >= total) {
        playing = false;
        offset = total;
        stopAudio();
        emit('end');
        return;
      }
      raf = requestAnimationFrame(tick);
    }

    function begin() {
      floor = offset;
      if (master && actx.state === 'running') {
        const lead = 0.06;
        stopAudio();
        scheduleInto(actx, master, offset, actx.currentTime + lead, live);
        const lat = actx.outputLatency || actx.baseLatency || 0;
        startAt = clock() + lead + lat - offset;
      } else {
        startAt = clock() - offset;
      }
      playing = true;
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(tick);
    }

    const AUDIO_SR = 48000;
    let videoConfig = null;

    async function hasVideoEncoder() {
      if (!window.VideoEncoder || !window.VideoFrame) return false;
      if (!videoConfig) {
        for (const codec of ['avc1.64002a', 'avc1.4d002a', 'avc1.42002a', 'avc1.640028']) {
          const cfg = { codec, width: W, height: H, bitrate: 14_000_000, framerate: FPS, avc: { format: 'avc' } };
          try {
            const r = await VideoEncoder.isConfigSupported(cfg);
            if (r && r.supported) { videoConfig = cfg; break; }
          } catch (e) {}
        }
      }
      return !!videoConfig;
    }

    async function hasAudioEncoder() {
      if (!window.AudioEncoder || !window.AudioData) return false;
      try {
        const r = await AudioEncoder.isConfigSupported({ codec: 'mp4a.40.2', sampleRate: AUDIO_SR, numberOfChannels: 2, bitrate: 192000 });
        return !!(r && r.supported);
      } catch (e) {
        return false;
      }
    }

    async function renderAudio() {
      const oc = new OfflineAudioContext(2, Math.ceil(total * AUDIO_SR), AUDIO_SR);
      const m = oc.createGain();
      m.gain.value = 0.9;
      m.connect(oc.destination);
      scheduleInto(oc, m, 0, 0, []);
      return oc.startRendering();
    }

    async function encodeAudio() {
      const buf = await renderAudio();
      if (await hasAudioEncoder()) {
        try { return await audioFromBrowser(buf); } catch (e) {}
      }
      return audioFromBundle(buf);
    }

    async function audioFromBundle(buf) {
      const mod = await (await import(ENCODER + 'aac.js')).default();
      const h = mod._ae_create(AUDIO_SR, 2, 192000);
      if (!h) throw new Error('Audio encoder didn’t start.');
      const chunks = [];
      const drain = (code) => {
        if (code < 0) throw new Error('Audio encoder stopped.');
        const n = mod._ae_output_len(h);
        if (!n) return;
        const p = mod._ae_output_ptr(h);
        const out = mod.HEAPU8.slice(p, p + n);
        mod._ae_output_reset(h);
        for (let o = 0; o + 7 <= out.length;) {
          const size = ((out[o + 3] & 3) << 11) | (out[o + 4] << 3) | (out[o + 5] >> 5);
          if (size < 7) break;
          chunks.push({ data: out.slice(o + (out[o + 1] & 1 ? 7 : 9), o + size) });
          o += size;
        }
      };
      const L = buf.getChannelData(0);
      const R = buf.getChannelData(1);
      const skip = mod._ae_delay(h);
      const step = 1024 * 16;
      for (let o = 0; o < buf.length; o += step) {
        const n = Math.min(step, buf.length - o);
        const at = mod._ae_input(h, n) >> 2;
        mod.HEAPF32.set(L.subarray(o, o + n), at);
        mod.HEAPF32.set(R.subarray(o, o + n), at + n);
        drain(mod._ae_encode(h, n));
        await yieldNow();
      }
      drain(mod._ae_flush(h));
      mod._ae_destroy(h);
      return { chunks, desc: Uint8Array.of(0x11, 0x90), sr: AUDIO_SR, skip };
    }

    async function audioFromBrowser(buf) {
      const len = buf.length;
      const chunks = [];
      let desc = null;
      let failure = null;
      const enc = new AudioEncoder({
        output: (chunk, meta) => {
          if (!desc && meta && meta.decoderConfig && meta.decoderConfig.description) desc = bytesOf(meta.decoderConfig.description);
          const b = new Uint8Array(chunk.byteLength);
          chunk.copyTo(b);
          chunks.push({ data: b });
        },
        error: (e) => { failure = e; },
      });
      enc.configure({ codec: 'mp4a.40.2', sampleRate: AUDIO_SR, numberOfChannels: 2, bitrate: 192000 });
      const L = buf.getChannelData(0);
      const R = buf.getChannelData(1);
      const step = 4800;
      for (let o = 0; o < len; o += step) {
        const n = Math.min(step, len - o);
        const arr = new Float32Array(n * 2);
        arr.set(L.subarray(o, o + n), 0);
        arr.set(R.subarray(o, o + n), n);
        const ad = new AudioData({ format: 'f32-planar', sampleRate: AUDIO_SR, numberOfFrames: n, numberOfChannels: 2, timestamp: Math.round((o * 1e6) / AUDIO_SR), data: arr });
        enc.encode(ad);
        ad.close();
      }
      await enc.flush();
      enc.close();
      if (failure) throw failure;
      return { chunks, desc: desc || Uint8Array.of(0x11, 0x90), sr: AUDIO_SR };
    }

    async function videoFromBrowser(report) {
      const frames = Math.ceil(total * FPS);
      const chunks = [];
      let desc = null;
      let failure = null;
      const enc = new VideoEncoder({
        output: (chunk, meta) => {
          if (!desc && meta && meta.decoderConfig && meta.decoderConfig.description) desc = bytesOf(meta.decoderConfig.description);
          const b = new Uint8Array(chunk.byteLength);
          chunk.copyTo(b);
          chunks.push({ data: b, ts: chunk.timestamp, key: chunk.type === 'key' });
        },
        error: (e) => { failure = e; },
      });
      enc.configure(videoConfig);
      const step = 1e6 / FPS;
      for (let i = 0; i < frames; i++) {
        if (failure) throw failure;
        draw(i / FPS);
        const vf = new VideoFrame(canvas, { timestamp: Math.round(i * step), duration: Math.round(step) });
        try { enc.encode(vf, { keyFrame: i % (FPS * 2) === 0 }); } finally { vf.close(); }
        while (enc.encodeQueueSize > 6) await yieldNow();
        if (i % 6 === 0) {
          emit('frame', i / FPS);
          report(i / frames);
          await yieldNow();
        }
      }
      await enc.flush();
      enc.close();
      if (failure) throw failure;
      if (!desc || !chunks.length) throw new Error('Video encoder gave no output.');
      return { chunks, desc };
    }

    function startWorkers(count) {
      const pool = Array.from({ length: count }, () => ({ worker: new Worker(ENCODER + 'h264-worker.js'), waiting: 0, next: 0, end: 0 }));
      const ready = Promise.all(pool.map((p) => new Promise((resolve, reject) => {
        p.worker.onerror = () => reject(new Error('Video encoder didn’t start.'));
        p.worker.onmessage = (e) => (e.data.ready ? resolve() : reject(new Error(e.data.error)));
        p.worker.postMessage({ url: ENCODER + 'h264.wasm', width: W, height: H });
      })));
      return { pool, ready };
    }

    async function videoFromBundle(report) {
      const frames = Math.ceil(total * FPS);
      const part = FPS * 2;
      const { pool, ready } = startWorkers(clamp((navigator.hardwareConcurrency || 2) - 1, 1, 3));
      const sheet = document.createElement('canvas');
      sheet.width = W;
      sheet.height = H;
      const chunks = new Array(frames);
      let desc = null;
      let done = 0;
      let nextPart = 0;
      let failure = null;
      let wake = () => {};
      try {
        await ready;
        g = sheet.getContext('2d', { alpha: false });
        pool.forEach((p) => {
          p.worker.onerror = () => { failure = new Error('Video encoder stopped.'); wake(); };
          p.worker.onmessage = (e) => {
            const m = e.data;
            if (m.error) {
              failure = new Error(m.error);
            } else {
              if (m.desc && !desc) desc = m.desc;
              chunks[m.index] = { data: m.data, ts: (m.index * 1e6) / FPS, key: m.key };
              p.waiting--;
              done++;
            }
            wake();
          };
        });
        let shown = -1;
        while (done < frames) {
          if (failure) throw failure;
          for (const p of pool) {
            if (p.next >= p.end && nextPart < frames) {
              p.next = nextPart;
              p.end = Math.min(frames, nextPart + part);
              nextPart = p.end;
            }
          }
          const open = pool.filter((p) => p.next < p.end);
          const free = open.filter((p) => p.waiting < 2).sort((x, y) => x.waiting - y.waiting || x.next - y.next)[0];
          if (!free) {
            await new Promise((resolve) => { wake = resolve; if (failure) resolve(); });
            continue;
          }
          const i = free.next++;
          draw(i / FPS);
          const pixels = g.getImageData(0, 0, W, H).data.buffer;
          free.waiting++;
          free.worker.postMessage({ index: i, key: i % part === 0, pixels }, [pixels]);
          if (i > shown && i % 6 === 0 && open.every((p) => p === free || p.next > i)) {
            shown = i;
            screen.drawImage(sheet, 0, 0);
            emit('frame', i / FPS);
          }
          report(done / frames);
          await yieldNow();
        }
      } finally {
        g = screen;
        pool.forEach((p) => p.worker.terminate());
      }
      if (!desc) throw new Error('Video encoder gave no output.');
      return { chunks, desc, bt709: true };
    }

    async function encodeVideo(report) {
      if (await hasVideoEncoder()) {
        try { return await videoFromBrowser(report); } catch (e) {}
      }
      return videoFromBundle(report);
    }

    const player = {
      canvas,
      duration: total,
      scenes: starts.map((st, i) => ({ start: st, dur: scenes[i].dur })),
      hasAudio: !!master,
      songs: segs.map((sg) => ({ url: sg.url, start: sg.s, end: sg.e })),
      get sound() { return soundOn; },
      set sound(v) {
        soundOn = !!v && !!master;
        if (master) master.gain.setTargetAtTime(soundOn ? 0.9 : 0, actx.currentTime, 0.05);
      },
      get playing() { return playing; },
      get time() { return now(); },
      on(name, fn) { listeners[name].push(fn); },
      async play() {
        if (playing) return;
        if (offset >= total) offset = 0;
        if (actx && actx.state !== 'running') { try { await actx.resume(); } catch (e) {} }
        begin();
      },
      pause() {
        if (!playing) return;
        offset = now();
        playing = false;
        cancelAnimationFrame(raf);
        stopAudio();
      },
      seek(t) {
        offset = clamp(t, 0, total);
        if (playing) {
          playing = false;
          cancelAnimationFrame(raf);
          begin();
        }
        draw(offset);
        emit('frame', offset);
      },
      sceneIndex(t) { return sceneAt(t); },
      draw,
      snapshot(index) {
        const i = clamp(index, 0, scenes.length - 1);
        if (playing) this.pause();
        draw(starts[i] + scenes[i].dur * 0.92, false);
        return new Promise((resolve) => canvas.toBlob((blob) => {
          draw(offset);
          resolve(blob);
        }, 'image/png'));
      },
      async record(onProgress) {
        this.pause();
        const report = (p) => onProgress && onProgress(clamp(p));
        try {
          const audio = soundOn && segs.length ? await encodeAudio() : null;
          report(0.04);
          const video = await encodeVideo((p) => report(0.04 + 0.95 * p));
          const blob = muxMp4({
            video: { ...video, timescale: FPS * 1000, frameDur: 1000 },
            audio,
            movieDur: Math.round(total * 1000),
          });
          report(1);
          return { blob, ext: 'mp4', type: 'video/mp4' };
        } catch (e) {
          console.error(e);
          throw new Error('Couldn’t make the video. Reload the page and try again, or use a newer browser.');
        } finally {
          draw(offset);
          emit('frame', offset);
        }
      },
      destroy() {
        this.pause();
        if (master) { try { master.disconnect(); } catch (e) {} }
      },
    };
    draw(0);
    return player;
  }

  window.NHReplayVideo = { prepare, W, H };
})();
