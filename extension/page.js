(() => {
  if (window.__nowheardPage) return;
  Object.defineProperty(window, '__nowheardPage', { value: true });
  const host = location.hostname;
  const text = (selector) => (document.querySelector(selector)?.textContent || '').trim();
  let sounding = null;
  let told = null;

  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function (...args) {
    if (!this.muted) sounding = new WeakRef(this);
    return play.apply(this, args);
  };
  const setPosition = window.MediaSession?.prototype.setPositionState;
  if (setPosition) {
    MediaSession.prototype.setPositionState = function (...args) {
      const state = args[0] || {};
      told = { seconds: Number(state.duration) || 0, position: Number(state.position) || 0, at: Date.now() };
      return setPosition.apply(this, args);
    };
  }

  const clock = (value) => {
    const m = /(?:(\d+):)?(\d{1,2}):(\d{2})\s*$/.exec(value);
    return m ? Number(m[1] || 0) * 3600 + Number(m[2]) * 60 + Number(m[3]) : 0;
  };
  const credit = (value) => value.replace(/^by\s+/i, '').trim();
  const biggest = (art) => [...(art || [])].sort((a, b) => parseInt(a.sizes, 10) - parseInt(b.sizes, 10)).pop()?.src || '';

  function element() {
    const last = sounding?.deref();
    if (last && !last.paused && !last.muted) return last;
    return [...document.querySelectorAll('audio, video')].find((m) => !m.paused && !m.ended && !m.muted) || last || null;
  }

  const sites = {
    'open.spotify.com': () => ({
      skip: !!document.querySelector('[data-testid="context-item-info-ad-title"], [data-testid="ad-companion-card"]'),
      seconds: clock(text('[data-testid="playback-duration"]')), position: clock(text('[data-testid="playback-position"]')),
    }),
    'soundcloud.com': () => ({
      seconds: clock(text('.playbackTimeline__duration span[aria-hidden]')), position: clock(text('.playbackTimeline__timePassed span[aria-hidden]')),
      playing: document.querySelector('.playControls__play') ? !!document.querySelector('.playControls__play.playing') : undefined,
    }),
    'music.apple.com': () => {
      const player = window.MusicKit?.getInstance?.();
      const about = player?.nowPlayingItem?.attributes;
      return about ? {
        title: about.name, artist: about.artistName, album: about.albumName || '', cover: (about.artwork?.url || '').replace('{w}', '600').replace('{h}', '600'),
        seconds: (about.durationInMillis || 0) / 1000, position: player.currentPlaybackTime, playing: player.isPlaying,
      } : {};
    },
    'deezer.com': () => {
      const player = window.dzPlayer;
      return player?.getDuration ? { seconds: Number(player.getDuration()) || 0, position: Number(player.getPosition?.()) || 0, playing: player.isPlaying?.() } : {};
    },
    'bandcamp.com': () => {
      const song = text('.trackView .title_link, .trackView .track_info .title') || (document.querySelector('meta[property="og:type"]')?.content === 'song' ? text('.trackTitle') : '');
      const page = window.TralbumData;
      return song ? {
        title: song, artist: page?.artist || credit(text('#name-section h3 span a, #name-section h3 span')), album: page?.current?.type === 'album' ? page.current.title : credit(text('#name-section .albumTitle .fromAlbum')),
        cover: document.querySelector('#tralbumArt img')?.src || '', seconds: clock(text('.trackView .time_total')), position: clock(text('.trackView .time_elapsed')),
      } : {};
    },
    'www.youtube.com': () => {
      const player = document.querySelector('#movie_player');
      const about = player?.getPlayerResponse?.();
      const kind = about?.microformat?.playerMicroformatRenderer?.category;
      return {
        skip: !player || !kind || kind !== 'Music' || player.classList.contains('ad-showing') || !!about?.videoDetails?.isLiveContent,
        title: about?.videoDetails?.title, artist: about?.videoDetails?.author, album: '',
      };
    },
  };
  const site = Object.keys(sites).find((name) => host === name || host.endsWith('.' + name));

  function look() {
    const now = navigator.mediaSession?.metadata;
    const media = element();
    let extra = {};
    try {
      extra = site ? sites[site]() : {};
    } catch {}
    const fresh = told && Date.now() - told.at < 3600000 ? told : null;
    const measured = media && Number.isFinite(media.duration) ? media.duration : 0;
    const state = navigator.mediaSession?.playbackState;
    const moving = !!media && !media.paused && !media.ended;
    return {
      title: extra.title || now?.title || '', artist: extra.artist || now?.artist || '', album: extra.album ?? now?.album ?? '', cover: extra.cover || biggest(now?.artwork),
      seconds: Math.round(extra.seconds || fresh?.seconds || measured || 0), position: extra.seconds ? extra.position : media ? media.currentTime : null,
      playing: extra.playing ?? (media ? moving : state === 'playing'), skip: !!extra.skip,
    };
  }

  window.__nowheardLook = look;
  setInterval(() => window.postMessage({ nowheard: look() }, location.origin), 1000);
})();
