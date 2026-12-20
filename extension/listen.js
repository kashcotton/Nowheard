(() => {
  const SHORTEST = 35;

  class Tracker {
    constructor(tell) {
      this.tell = tell;
      this.rule = { percent: 50, cap: 240 };
      this.song = null;
      this.maybe = '';
      this.since = 0;
      this.last = 0;
    }

    need() {
      const { seconds } = this.song;
      if (!seconds) return Math.min(this.rule.cap, 60);
      return seconds < SHORTEST ? Infinity : Math.min((seconds * this.rule.percent) / 100, this.rule.cap);
    }

    start(look, key, since) {
      this.song = { key, title: look.title, artist: look.artist, album: look.album, cover: look.cover, seconds: look.seconds, started: Math.round(since / 1000), heard: 0, position: null, told: false, done: false };
      this.maybe = '';
    }

    feed(look, now) {
      const passed = Math.min(Math.max(0, now - this.last), 5000) / 1000;
      this.last = now;
      if (look.skip || !look.title || !look.artist) return;
      const key = `${look.title}\n${look.artist}`;
      if (!this.song || this.song.key !== key) {
        if (!look.playing) return;
        if (this.maybe !== key) {
          this.maybe = key;
          this.since = now;
          return;
        }
        this.start(look, key, this.since);
      }
      this.maybe = '';
      if (this.again(look)) this.start(look, key, now - (look.position || 0) * 1000);
      const song = this.song;
      song.seconds = look.seconds || song.seconds;
      song.album = look.album || song.album;
      song.cover = look.cover || song.cover;
      if (look.position != null) song.position = look.position;
      if (!look.playing) return;
      song.heard += passed;
      if (!song.told && song.heard >= 3) {
        song.told = true;
        this.say('playing');
      }
      if (!song.done && song.heard >= this.need()) {
        song.done = true;
        this.say('played');
      }
    }

    again(look) {
      const song = this.song;
      if (!song.done || !look.playing) return false;
      if (look.position != null && song.position != null) return look.position < 5 && song.position > look.position + 10;
      return look.position == null && song.seconds > 0 && song.heard > song.seconds + 5;
    }

    say(event) {
      const { title, artist, album, cover, seconds, started } = this.song;
      this.tell({ event, title, artist, album, cover, seconds, started });
    }
  }

  if (typeof module !== 'undefined') {
    module.exports = { Tracker };
    return;
  }
  if (globalThis.__nowheardListen) return;
  globalThis.__nowheardListen = true;

  const api = globalThis.browser || globalThis.chrome;
  const word = (value, most) => (typeof value === 'string' ? value.trim().slice(0, most) : '');
  const amount = (value) => (Number.isFinite(value) && value >= 0 && value < 86400 ? value : null);
  const tracker = new Tracker((song) => {
    if (!api.runtime?.id) return window.removeEventListener('message', heard);
    return api.runtime.sendMessage({ job: 'heard', song }).then((r) => { if (r && r.rule) tracker.rule = r.rule; }, () => {});
  });

  function heard(e) {
    const look = e.source === window && e.data && e.data.nowheard;
    if (!look || typeof look !== 'object') return;
    tracker.feed({
      title: word(look.title, 300), artist: word(look.artist, 300), album: word(look.album, 300), cover: word(look.cover, 600),
      seconds: Math.round(amount(look.seconds) || 0), position: amount(look.position), playing: look.playing === true, skip: look.skip === true,
    }, Date.now());
  }
  window.addEventListener('message', heard);
})();
