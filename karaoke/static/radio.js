// Radio: songs one after another, with a presenter over each one's end (karaoke/radio.py speaks
// every sentence beforehand). What is said when, and playing it; app.js has the player.

// For a song list published before the radio (the same as karaoke/config.py: tests/test_radio.py).
export const DEFAULTS = {
  radio_on: true, radio_name: "Dorna Radio", radio_message_every: 3, radio_ident_every: 2, radio_time_every: 3,
  radio_weather_every: 6, radio_singer_volume: 100, radio_talk_after: 1.5, radio_music_level: 22, radio_chime: true,
  radio_story_chance: 50, radio_music_gap: 1.6, radio_music_peak: 65, radio_duck_seconds: 0.7, radio_fade_seconds: 2.4,
  radio_skip_intro: false,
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

export function openingClip(radio, song) {
  const lang = radio.songs[song]?.lang || Object.keys(radio.langs)[0];
  return radio.on && radio.langs[lang]?.opening?.[0];
}

export const stationBed = (radio, n) => radio.beds?.length ? radio.beds[n % radio.beds.length] : null;

// Work backwards from the last beat so the music resolves after the final word.
export const stationOffset = (length, duration) => (length - duration % length) % length;

// If Radio was selected halfway through a song, welcome the listener at its end.
export function breakClips({ n, song, next, radio, cfg, now = new Date(), weather = null, heard = [], opened = false, joining = false, random = Math.random }) {
  const of = radio.songs[song] || {}, to = radio.songs[next] || {};
  const lang = radio.langs[of.lang] ? of.lang : Object.keys(radio.langs)[0];
  const says = radio.langs[lang];
  if (!radio.on || !says) return [];
  const one = (list) => list?.length && list[Math.floor(random() * list.length)];
  const before = [], after = [];
  const stories = of.stories?.filter((s) => !heard.includes(s.clip));
  const welcome = joining && !n && openingClip(radio, song);
  if (welcome) before.push({ what: "opening", clip: welcome });
  else if (stories?.length && random() * 100 < cfg.radio_story_chance) before.push({ what: "story", ...one(stories) });
  else if (of.out) before.push({ what: "out", clip: of.out });
  const add = (what, clip) => { if (clip) after.push({ what, clip }); };
  // The station at the first break (with a greeting), and when there is nothing else to say.
  if (n === 0) {
    if (!opened && !welcome) add("ident", says.hello?.[partOfDay(now.getHours())] || one(says.ident));
  }
  else if (due(cfg.radio_ident_every, n)) add("ident", one(says.ident));
  if (due(cfg.radio_time_every, n + 1)) add("time", says.time?.[timeClip(now)]);
  if (weather && due(cfg.radio_weather_every, n + 1)) {
    add("weather", says.sky?.[weather.sky]);
    add("weather", says.temp?.[String(weather.temp)]);
  }
  if (radio.messages.length && due(cfg.radio_message_every, n + 1)) {
    add("message", radio.messages[(Math.round((n + 1) / cfg.radio_message_every) - 1) % radio.messages.length]);
  }
  if (!before.length && !after.length && !(opened && n === 0)) add("ident", one(says.ident));
  if (to.next) add("next", to.next);
  else if (next) add("next", one(radio.langs[to.lang]?.next || says.next));
  const all = [...before, ...after];
  const ident = all.findIndex((x) => x.what === "ident");
  if (ident >= 0 && cfg.radio_chime && radio.chime && !stationBed(radio, n)) all.splice(ident, 0, { what: "chime", clip: radio.chime });
  return all;
}
export const weatherDue = (n, cfg) => due(cfg.radio_weather_every, n + 1);

// Keep the song audible between sentences. Chime and station ID form a single unit.
// Times are relative to the start of the break. The last rise trails into the next song.
export function talkPlan(sounds, cfg) {
  if (sounds[0]?.what === "opening") {
    const bedAt = sounds[0].buffer.duration;
    if (sounds.length === 1) return { starts: [0], gains: [], duration: bedAt };
    // The opener already contains its own music. Fade the playing song out at
    // the top and bring up the next bed only after the opener's closing chord.
    const rest = talkPlan(sounds.slice(1), cfg);
    return { bedAt, fadeOut: cfg.radio_duck_seconds, duration: bedAt + rest.duration,
      starts: [0, ...rest.starts.map(t => t + bedAt)],
      gains: [[cfg.radio_duck_seconds, 0], [bedAt, 0], ...rest.gains.map(([t,v]) => [t + bedAt, v])] };
  }
  const level = cfg.radio_music_level / 100, peak = cfg.radio_music_peak / 100;
  const fade = cfg.radio_fade_seconds, gap = cfg.radio_music_gap;
  let t = cfg.radio_duck_seconds;
  const gains = [[t, level]];
  const starts = sounds.map(({ what, buffer }, i) => {
    const start = t;
    t += buffer.duration;
    const last = i === sounds.length - 1;
    const pause = last ? fade : what === "chime" ? 0 : gap;
    if (pause) {
      gains.push([t, level], [t + pause / 2, peak], [t + pause, last ? 0 : level]);
      t += pause;
    }
    return start;
  });
  return { starts, gains, duration: t };
}

// For a short outro, crossfade to the middle of this song's instrumental. No lyrics,
// extra download or dependency on the following song being ready.
export function bedStart(duration, remaining, length, spans) {
  const covers = (at) => !spans || spans.some(([a, b]) => a <= at && at + length <= b);
  if (remaining >= length && covers(duration - remaining)) return null;
  const middle = Math.max(0, (duration - length) / 2);
  if (!spans?.length || covers(middle)) return middle;
  const [a, b] = spans.reduce((best, x) => x[1] - x[0] > best[1] - best[0] ? x : best);
  return Math.max(0, Math.min(duration - length, (a + b - length) / 2));
}

export function talk(ctx, sounds, { music, to, plan, bed, done }) {
  const start = ctx.currentTime, end = start + plan.duration;
  const sources = [];
  function play(buffer, target, when, offset = 0, loop = false) {
    const s = ctx.createBufferSource();
    s.buffer = buffer;
    s.loop = loop;
    s.connect(target);
    s.start(when, offset);
    sources.push(s);
    return s;
  }

  const mix = ctx.createGain();
  mix.connect(to);
  const original = music.gain, now = original.value;
  original.cancelScheduledValues(start);
  original.setValueAtTime(now, start);
  let gain = original;
  if (bed) {
    original.linearRampToValueAtTime(0, start + (plan.fadeOut ?? plan.starts[0]));
    const layer = ctx.createGain();
    layer.connect(mix);
    gain = layer.gain;
    gain.setValueAtTime(0, start);
    play(bed.buffer, layer, start + (plan.bedAt || 0), bed.offset, true).stop(end);
  }
  for (const [at, value] of plan.gains) gain.linearRampToValueAtTime(value, start + at);
  sounds.forEach(({ buffer }, i) => play(buffer, mix, start + plan.starts[i]));
  // Use the audio clock even in the background. Wait for the music after the last word.
  const last = play(ctx.createBuffer(1, 1, ctx.sampleRate), mix, end);
  last.onended = done;
  return () => {
    last.onended = null;
    mix.disconnect();
    for (const s of sources) s.stop();
    original.cancelScheduledValues(ctx.currentTime);
  };
}
