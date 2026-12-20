// Radio: songs one after another, with a presenter over each one's end (karaoke/radio.py speaks
// every sentence beforehand). What is said when, and playing it; app.js has the player.

// For a song list published before the radio (the same as karaoke/config.py: tests/test_radio.py).
export const DEFAULTS = {
  radio_on: true, radio_name: "Dorna Radio", radio_message_every: 3, radio_ident_every: 2, radio_time_every: 3,
  radio_weather_every: 6, radio_singer_volume: 100, radio_talk_after: 1.5, radio_music_level: 22, radio_chime: true,
};

const due = (every, n) => every > 0 && n % every === 0;
const partOfDay = (hour) => (hour < 5 ? "night" : hour < 11 ? "morning" : hour < 14 ? "noon" : hour < 18 ? "afternoon" : "evening");

// The clip for the time `at`, to the nearest five minutes.
export function timeClip(at) {
  const five = Math.round((at.getHours() * 60 + at.getMinutes()) / 5) * 5 % 1440;
  return `${Math.floor(five / 60) % 12 || 12}:${String(five % 60).padStart(2, "0")}`;
}

// When the presenter starts, on the song's clock: `after` seconds behind the last word sung;
// null: at the song's end (nothing is sung, or it is over by then).
export function talkTime(lines, offsetMs, after, duration) {
  const last = Math.max(...lines.flatMap((l) => l.words.map((w) => w.end)), -1);
  const at = last + offsetMs / 1000 + after;
  return last < 0 || at >= duration - 1 ? null : at;
}

// What is said between `song` and `next` (ids), as clips to play one after another. n: the
// breaks so far, from 0; radio: GET /api/radio; cfg: the settings.
export function breakClips({ n, song, next, radio, cfg, now = new Date(), weather = null, random = Math.random }) {
  const of = radio.songs[song] || {}, to = radio.songs[next] || {};
  const lang = radio.langs[of.lang] ? of.lang : Object.keys(radio.langs)[0];
  const says = radio.langs[lang];
  if (!radio.on || !says) return [];
  const one = (list) => list?.length && list[Math.floor(random() * list.length)];
  const before = [], after = [];
  if (of.out) before.push({ what: "out", clip: of.out });
  const add = (what, clip) => { if (clip) after.push({ what, clip }); };
  // The station at the first break (with a greeting), and when there is nothing else to say.
  if (n === 0) add("ident", says.hello?.[partOfDay(now.getHours())] || one(says.ident));
  else if (due(cfg.radio_ident_every, n)) add("ident", one(says.ident));
  if (due(cfg.radio_time_every, n + 1)) add("time", says.time?.[timeClip(now)]);
  if (weather && due(cfg.radio_weather_every, n + 1)) {
    add("weather", says.sky?.[weather.sky]);
    add("weather", says.temp?.[String(weather.temp)]);
  }
  if (radio.messages.length && due(cfg.radio_message_every, n + 1)) {
    add("message", radio.messages[(Math.round((n + 1) / cfg.radio_message_every) - 1) % radio.messages.length]);
  }
  if (!before.length && !after.length) add("ident", one(says.ident));
  if (to.next) add("next", to.next);
  else if (next && after.every((x) => x.what === "ident") && !of.out) add("next", one(says.next));
  const all = [...before, ...after];
  const ident = all.findIndex((x) => x.what === "ident");
  if (ident >= 0 && cfg.radio_chime && radio.chime) all.splice(ident, 0, { what: "chime", clip: radio.chime });
  return all;
}
export const weatherDue = (n, cfg) => due(cfg.radio_weather_every, n + 1);

const DUCK = 0.7, GAP = 0.22, OUT = 1.2;  // seconds: the music goes down; between sentences; fades away

// The clips, decoded, over the music: `music` (a GainNode) goes down to `level` under them, and
// away with the last. `to`: where they play. done(): the last one ended. Returns stop(), which
// leaves the music as it is.
export function talk(ctx, sounds, { music, to, level, done }) {
  const voice = ctx.createGain();
  voice.connect(to);
  let at = ctx.currentTime + DUCK;
  const g = music.gain, now = g.value;
  g.cancelScheduledValues(0);
  g.setValueAtTime(now, ctx.currentTime);
  g.linearRampToValueAtTime(level, at);
  const sources = sounds.map(({ what, buffer }) => {
    const s = ctx.createBufferSource();
    s.buffer = buffer;
    s.connect(voice);
    s.start(at);
    at += what === "chime" ? Math.min(0.9, buffer.duration) : buffer.duration + GAP;
    return s;
  });
  const last = sources[sources.length - 1];
  g.setValueAtTime(level, Math.max(ctx.currentTime + DUCK, at - OUT));
  g.linearRampToValueAtTime(0, at);
  last.onended = () => { voice.disconnect(); done(); };
  return () => {
    last.onended = null;
    for (const s of sources) { try { s.stop(); } catch {} }
    voice.disconnect();
  };
}
