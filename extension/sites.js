const SITES = [
  { id: 'spotify', name: 'Spotify', places: ['https://open.spotify.com/*'] },
  { id: 'soundcloud', name: 'SoundCloud', places: ['https://soundcloud.com/*'] },
  { id: 'apple', name: 'Apple Music', places: ['https://*.music.apple.com/*'] },
  { id: 'tidal', name: 'TIDAL', places: ['https://*.tidal.com/*'] },
  { id: 'deezer', name: 'Deezer', places: ['https://*.deezer.com/*'] },
  { id: 'bandcamp', name: 'Bandcamp', places: ['https://*.bandcamp.com/*'] },
  { id: 'youtube', name: 'YouTube', note: 'Only videos in the Music category', places: ['https://www.youtube.com/*'] },
];

function siteAt(address) {
  let url;
  try {
    url = new URL(address);
  } catch {
    return null;
  }
  return SITES.find((s) => s.places.some((place) => {
    const host = place.slice(8, -2);
    return url.protocol === 'https:' && (host.startsWith('*.') ? url.hostname === host.slice(2) || url.hostname.endsWith(host.slice(1)) : url.hostname === host);
  })) || null;
}

if (typeof module !== 'undefined') module.exports = { SITES, siteAt };
