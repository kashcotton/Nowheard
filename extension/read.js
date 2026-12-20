const KEEP = 200;

class Unreadable extends Error {}

function dig(value, ...path) {
  for (const key of path) value = value == null ? undefined : value[key];
  return value;
}

function unescaped(html, from) {
  let end = from;
  for (;;) {
    end = html.indexOf("'", end);
    if (end < 0) return '';
    let slashes = 0;
    while (html[end - 1 - slashes] === '\\') slashes++;
    if (slashes % 2 === 0) break;
    end++;
  }
  const plain = { n: '\n', r: '\r', t: '\t', b: '\b', f: '\f' };
  return html.slice(from, end).replace(/\\(?:x([0-9a-f]{2})|u([0-9a-f]{4})|([\s\S]))/gi, (_, x, u, c) => (c ? plain[c] || c : String.fromCharCode(parseInt(x || u, 16))));
}

function pageData(html) {
  let at = 0;
  while ((at = html.indexOf('initialData.push(', at)) >= 0) {
    at += 17;
    const start = html.indexOf("data: '", at);
    if (start < 0) break;
    if (html.slice(at, start).includes('FEmusic_history')) {
      try {
        return JSON.parse(unescaped(html, start + 7));
      } catch {
        throw new Unreadable('data');
      }
    }
  }
  throw new Unreadable('page');
}

function words(runs) {
  return (runs || []).map((r) => r.text || '').join('');
}

function seconds(text) {
  return /^(\d+:)*\d+:\d+$/.test(text) ? text.split(':').reduce((sum, part) => sum * 60 + Number(part), 0) : 0;
}

function artistNames(runs) {
  const names = [];
  for (const run of runs || []) {
    const text = (run.text || '').trim();
    if (run.navigationEndpoint) names.push(text);
    else if (!names.length && text && !/^[•,&]$/.test(text)) names.push(text);
    else if (text && !/^(•|,|&|x|and)$/i.test(text) && !/^[•,&]/.test(text) && !/\d/.test(text)) names.push(text);
  }
  return names.filter(Boolean);
}

function song(row, day) {
  const play = dig(row, 'overlay', 'musicItemThumbnailOverlayRenderer', 'content', 'musicPlayButtonRenderer', 'playNavigationEndpoint', 'watchEndpoint');
  const columns = (row.flexColumns || []).map((c) => dig(c, 'musicResponsiveListItemFlexColumnRenderer', 'text', 'runs') || []);
  let title = null;
  let artist = null;
  let album = null;
  let channel = null;
  let spare = null;
  let length = 0;
  for (const runs of columns) {
    if (!runs.length) continue;
    const goes = runs[0].navigationEndpoint;
    if (!goes) {
      const time = seconds(runs[0].text || '');
      if (time) length = time;
      else spare = spare || runs;
      continue;
    }
    if (goes.watchEndpoint) {
      title = runs;
      continue;
    }
    const type = dig(goes, 'browseEndpoint', 'browseEndpointContextSupportedConfigs', 'browseEndpointContextMusicConfig', 'pageType') || '';
    if (type === 'MUSIC_PAGE_TYPE_ARTIST' || type === 'MUSIC_PAGE_TYPE_UNKNOWN') artist = runs;
    else if (type === 'MUSIC_PAGE_TYPE_ALBUM' || type === 'MUSIC_PAGE_TYPE_AUDIOBOOK') album = runs;
    else if (type === 'MUSIC_PAGE_TYPE_USER_CHANNEL') channel = runs;
    else if (type === 'MUSIC_PAGE_TYPE_NON_MUSIC_AUDIO_TRACK_PAGE') title = runs;
  }
  if (!title && spare && spare === columns[0]) {
    title = spare;
    spare = columns.slice(1).find((runs) => runs.length && !runs[0].navigationEndpoint && !seconds(runs[0].text || '')) || null;
  }
  const fixed = dig(row, 'fixedColumns', 0, 'musicResponsiveListItemFixedColumnRenderer', 'text');
  length = length || seconds(dig(fixed, 'simpleText') || dig(fixed, 'runs', 0, 'text') || '');
  const covers = dig(row, 'thumbnail', 'musicThumbnailRenderer', 'thumbnail', 'thumbnails') || [];
  const menu = dig(row, 'menu', 'menuRenderer', 'items', 0, 'menuNavigationItemRenderer', 'navigationEndpoint', 'watchEndpoint');
  const kindIn = (endpoint) => dig(endpoint, 'watchEndpointMusicSupportedConfigs', 'watchEndpointMusicConfig', 'musicVideoType');
  return {
    id: dig(play, 'videoId') || dig(row, 'playlistItemData', 'videoId') || '',
    title: words(title),
    artists: artistNames(artist || spare || channel),
    album: words(album),
    cover: dig(covers[covers.length - 1], 'url') || '',
    seconds: length,
    kind: kindIn(menu) || kindIn(play) || '',
    day,
  };
}

function dayNames(language) {
  const names = { today: 'Today', yesterday: 'Yesterday' };
  try {
    const words = new Intl.RelativeTimeFormat(language, { numeric: 'auto' });
    names[words.format(0, 'day').toLowerCase()] = 'Today';
    names[words.format(-1, 'day').toLowerCase()] = 'Yesterday';
  } catch {}
  return names;
}

function readPage(html) {
  const signedIn = /"LOGGED_IN":\s*(true|false)/.exec(html);
  if (!signedIn) throw new Unreadable('settings');
  if (signedIn[1] === 'false') return { signedIn: false, who: '', songs: [] };
  const who = (/"DATASYNC_ID":\s*"([^"]*)"/.exec(html) || [])[1];
  if (!who) throw new Unreadable('account');
  const days = dayNames((/"HL":\s*"([^"]*)"/.exec(html) || [])[1]);
  const tabs = dig(pageData(html), 'contents', 'singleColumnBrowseResultsRenderer', 'tabs');
  const sections = dig(tabs, 0, 'tabRenderer', 'content', 'sectionListRenderer', 'contents');
  if (!Array.isArray(sections)) throw new Unreadable('list');
  const songs = [];
  let rows = 0;
  for (const section of sections) {
    const shelf = section.musicShelfRenderer;
    if (!shelf) continue;
    const label = words(dig(shelf, 'title', 'runs')).trim();
    for (const item of shelf.contents || []) {
      const row = item.musicResponsiveListItemRenderer;
      if (!row) continue;
      rows++;
      const one = song(row, days[label.toLowerCase()] || label);
      if (one.title && one.title !== 'Song deleted') songs.push(one);
    }
  }
  if (rows && !songs.length) throw new Unreadable('songs');
  return { signedIn: true, who, songs: songs.slice(0, KEEP) };
}

if (typeof module !== 'undefined') module.exports = { readPage, song, unescaped, Unreadable };
