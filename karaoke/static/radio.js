// Radio: songs one after another, with a presenter between songs (karaoke/radio.py speaks
// every sentence beforehand). What is said when, and playing it; app.js has the player.

// For a song list published before the radio (the same as karaoke/config.py: tests/test_radio.py).
export const DEFAULTS = {
  radio_on: true, radio_name: "Dorna Radio", radio_message_every: 3, radio_ident_every: 2, radio_time_every: 3,
  radio_weather_every: 6, radio_singer_volume: 100, radio_preload_seconds: 90, radio_music_level: 22, radio_chime: true,
  radio_dialogue_every: 0, radio_story_chance: 50, radio_music_gap: 1.6, radio_music_peak: 65, radio_duck_seconds: 0.7, radio_fade_seconds: 2.4,
  radio_skip_intro: false,
};

const due = (every, n) => every > 0 && n % every === 0;
const partOfDay = (hour) => (hour < 5 ? "night" : hour < 11 ? "morning" : hour < 14 ? "noon" : hour < 18 ? "afternoon" : "evening");
// A published schedule is shared by every player. Older stations only have greetings.
export function radioSlot(radio, hour = new Date().getHours()) {
  const slots = radio.schedule;
  if (!slots?.length) return null;
  return slots.reduce((current, slot) => hour >= slot.hour ? slot : current, slots[slots.length - 1]);
}

export function radioPool(slot, songs, whole = false) {
  const ids = new Set(slot?.ids), copies = slot?.copies || {};
  const unique = new Map();
  for (const song of songs) {
    const key = copies[song.id] || song.id;
    if (!whole && !ids.has(key)) continue;
    // A filtered or offline collection may have only the secondary file.
    if (!unique.has(key) || song.id === key) unique.set(key, song);
  }
  return [...unique.values()];
}

// Both stems follow one smoothstep envelope. The audio clock finishes the
// edit even if this tab's animation frames and timers are throttled.
export function fadeSong(ctx, output, cue, startedAt, done, playingAt = ctx.currentTime) {
  const [begin, end] = cue.map(ms => startedAt + ms / 1000);
  if (!(end > begin && end > playingAt)) return null;
  const gain = output.gain;
  const clock = ctx.createConstantSource();
  clock.offset.value = 0;
  clock.connect(output);
  const at = Math.max(begin, playingAt);
  const progress = (at - begin) / (end - begin);
  const curve = t => 1 - t * t * (3 - 2 * t);
  gain.setValueAtTime(curve(progress), at);
  // Linear segments permit cancelling or seeking in the middle of the envelope.
  for (const t of [0.125, 0.25, 0.375, 0.5, 0.625, 0.75, 0.875, 1]) {
    if (t > progress) gain.linearRampToValueAtTime(curve(t), begin + (end - begin) * t);
  }
  clock.onended = () => { clock.disconnect(); done(); };
  clock.start(at);
  clock.stop(end);
  return () => {
    clock.onended = null;
    clock.stop();
    clock.disconnect();
    gain.cancelScheduledValues(at);
    gain.setValueAtTime(1, ctx.currentTime);
  };
}

// Minute keys distinguish just before and just after. Older catalogs use five-minute keys.
export function timeClip(at, times) {
  const minute = `${at.getHours() % 12 || 12}:${String(at.getMinutes()).padStart(2, "0")}`;
  if (times?.[minute]) return minute;
  const five = Math.round((at.getHours() * 60 + at.getMinutes()) / 5) * 5 % 1440;
  return `${Math.floor(five / 60) % 12 || 12}:${String(five % 60).padStart(2, "0")}`;
}

// Include the speech and music before the clock, not the time the song was preloaded.
export function clockAt(sounds, cfg, start) {
  const index = sounds.findIndex(s => s.what === "time");
  return start + 1000 * talkPlan(sounds, cfg).starts[index];
}

// Undated dedications double as ordinary "next" clips for older players.
function birthday(radio, song, month) {
  const track = radio.songs[song], wishes = radio.langs[track?.lang]?.birthdays;
  return wishes?.any && track?.next === wishes.any ? wishes[month] || wishes.any : null;
}

export function openingClip(radio, song, hour = new Date().getHours(), month = new Date().getMonth() + 1) {
  const lang = radio.songs[song]?.lang || Object.keys(radio.langs)[0];
  const says = radio.langs[lang];
  return radio.on && ((month && birthday(radio, song, month)) || says?.openings?.[radioSlot(radio, hour)?.part] || says?.opening?.[0]);
}

export const stationBed = (radio, n) => radio.beds?.length ? radio.beds[n % radio.beds.length] : null;

// Work backwards from the last beat so the music resolves after the final word.
export const stationOffset = (length, duration) => (length - duration % length) % length;

// Use the listener's local date, including leap years. The celebration is on
// the Tuesday before the last Wednesday of Esfand, even if Nowruz is a Wednesday.
export function iranianOccasion(now) {
  const calendar = new Intl.DateTimeFormat("en-US-u-ca-persian", { month: "numeric", day: "numeric" });
  if (calendar.resolvedOptions().calendar !== "persian") throw new Error("Persian calendar unavailable");
  const date = new Date(now);
  const part = (key) => Number(calendar.formatToParts(date).find(p => p.type === key).value);
  const month = part("month"), day = part("day");
  if (month === 9 && day === 30) return "yalda";
  if (month === 1 && day === 1) return "nowruz";
  if (month === 1 && day === 13) return "sizdah";
  if (month === 12 && date.getDay() === 2) {
    date.setDate(date.getDate() + 1);
    if (part("month") !== 12) return null;
    date.setDate(date.getDate() + 7);
    if (part("month") === 1) return "suri";
  }
  return null;
}

// If Radio was selected halfway through a song, welcome the listener at its end.
export function breakClips({ n, song, next, radio, cfg, now = new Date(), weather = null, heard = [], opened = false, joining = false, occasion = null, newSlot = false, random = Math.random }) {
  const of = radio.songs[song] || {}, to = radio.songs[next] || {};
  const lang = radio.langs[of.lang] ? of.lang : Object.keys(radio.langs)[0];
  const says = radio.langs[lang];
  if (!radio.on || !says) return [];
  const one = (list) => list?.length && list[Math.floor(random() * list.length)];
  const before = [], after = [];
  const stories = of.stories?.filter((s) => !heard.includes(s.clip));
  const hour = now.getHours();
  const part = radioSlot(radio, hour)?.part || partOfDay(hour);
  const wish = birthday(radio, next, now.getMonth() + 1);
  // Joining mid-song must never dedicate the song that just ended.
  const welcome = joining && !n && openingClip(radio, song, hour, null);
  const greeting = says.occasions?.[occasion];
  const slot = !wish && of.lang === "fa" && due(cfg.radio_dialogue_every, n + 1);
  const duet = slot && one(says.duets?.filter(clip => !heard.includes(clip)));
  const dialogues = slot && says.dialogues?.filter(clip => !heard.includes(clip));
  if (welcome) before.push({ what: "opening", clip: welcome });
  else if (greeting && !Object.values(radio.langs).some(s => heard.includes(s.occasions?.[occasion]))) {
    before.push({ what: "occasion", clip: greeting });
  }
  else if (duet && !newSlot) return [{ what: "duet", clip: duet }];
  else if (dialogues?.length) before.push({ what: "dialogue", clip: one(dialogues) });
  else if (stories?.length && random() * 100 < cfg.radio_story_chance) before.push({ what: "story", ...one(stories) });
  else if (of.out) before.push({ what: "out", clip: of.out });
  const add = (what, clip) => { if (clip) after.push({ what, clip }); };
  // The station at the first break (with a greeting), and when there is nothing else to say.
  if (n === 0 || newSlot) {
    if ((!opened || newSlot) && !welcome) add("ident", says.hello?.[part] || one(says.ident));
  }
  else if (due(cfg.radio_ident_every, n)) add("ident", one(says.ident));
  if (due(cfg.radio_time_every, n + 1)) add("time", says.time?.[timeClip(now, says.time)]);
  if (weather && due(cfg.radio_weather_every, n + 1)) {
    add("weather", says.sky?.[weather.sky]);
    const degrees = String(weather.temp);
    const local = weather.unit === "fahrenheit" ? says.fahrenheit?.[degrees] : null;
    add("weather", local || says.temp?.[degrees]);
  }
  if (radio.messages.length && due(cfg.radio_message_every, n + 1)) {
    add("message", radio.messages[(Math.round((n + 1) / cfg.radio_message_every) - 1) % radio.messages.length]);
  }
  if (!before.length && !after.length && !(opened && n === 0)) add("ident", one(says.ident));
  if (to.next) add("next", wish || to.next);
  else if (next) add("next", one(radio.langs[to.lang]?.next || says.next));
  const all = [...before, ...after];
  const ident = all.findIndex((x) => x.what === "ident");
  const bed = stationBed(radio, n);
  const closing = bed ? radio.endings?.[bed] : ident >= 0 && radio.chime;
  if (all.length && cfg.radio_chime && closing) all.push({ what: "closing", clip: closing });
  if (all.length && !welcome && radio.interludes?.length && due(radio.interludeEvery, n + 1)) {
    const turn = (n + 1) / radio.interludeEvery - 1;
    const pick = radio.interludes[turn % radio.interludes.length];
    if (pick.song !== song && pick.song !== next) {
      const music = { what: "interlude", clip: pick.clip };
      if (turn % 2) all.push(music);
      else all.unshift(music);
    }
  }
  return all;
}
export const weatherDue = (n, cfg) => due(cfg.radio_weather_every, n + 1);

// Bring up the background music between sentences. The ending plays only on the speech timeline.
// Times are relative to the start of the break. The last rise trails into the next song.
export function talkPlan(sounds, cfg) {
  if (["opening", "interlude", "duet"].includes(sounds[0]?.what)) {
    const bedAt = sounds[0].buffer.duration;
    if (sounds.length === 1) return { starts: [0], gains: [], duration: bedAt };
    // The opener already has music. Start the next bed after its closing chord.
    const rest = talkPlan(sounds.slice(1), cfg);
    return { bedAt, duration: bedAt + rest.duration,
      starts: [0, ...rest.starts.map(t => t + bedAt)],
      gains: rest.gains.map(([t,v]) => [t + bedAt, v]) };
  }
  if (sounds.at(-1)?.what === "interlude") {
    const speech = talkPlan(sounds.slice(0, -1), cfg);
    return { ...speech, bedEnd: speech.duration, starts: [...speech.starts, speech.duration],
      duration: speech.duration + sounds.at(-1).buffer.duration };
  }
  const level = cfg.radio_music_level / 100, peak = cfg.radio_music_peak / 100;
  const fade = cfg.radio_fade_seconds, gap = cfg.radio_music_gap;
  let t = cfg.radio_duck_seconds;
  const gains = [[t, level]];
  const starts = sounds.map(({ what, buffer }, i) => {
    const start = t;
    t += buffer.duration;
    const last = i === sounds.length - 1;
    if (what === "closing") {
      gains.push([start, level], [t, 0]);
      return start;
    }
    const closing = sounds[i + 1]?.what === "closing" && sounds[i + 1].buffer.duration;
    const pause = last ? fade : closing ? Math.max(0, fade - closing) : what === "chime" ? 0 : gap;
    if (pause) {
      gains.push([t, level], [t + pause / 2, peak], [t + pause, last ? 0 : level]);
      t += pause;
    }
    return start;
  });
  return { starts, gains, duration: t };
}

// With station music off, reuse an instrumental passage after the song ends.
export function bedStart(duration, length, spans) {
  const covers = (at) => !spans || spans.some(([a, b]) => a <= at && at + length <= b);
  const middle = Math.max(0, (duration - length) / 2);
  if (!spans?.length || covers(middle)) return middle;
  const [a, b] = spans.reduce((best, x) => x[1] - x[0] > best[1] - best[0] ? x : best);
  return Math.max(0, Math.min(duration - length, (a + b - length) / 2));
}

export function talk(ctx, sounds, { to, plan, bed, done }) {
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
  if (bed) {
    const layer = ctx.createGain();
    layer.connect(mix);
    const at = start + (plan.bedAt || 0);
    layer.gain.setValueAtTime(0, at);
    for (const [time, value] of plan.gains) layer.gain.linearRampToValueAtTime(value, start + time);
    play(bed.buffer, layer, at, bed.offset, true).stop(start + (plan.bedEnd ?? plan.duration));
  }
  sounds.forEach(({ buffer }, i) => play(buffer, mix, start + plan.starts[i]));
  // Use the audio clock even in the background. Wait for the music after the last word.
  const last = play(ctx.createBuffer(1, 1, ctx.sampleRate), mix, end);
  last.onended = done;
  return () => {
    last.onended = null;
    mix.disconnect();
    for (const s of sources) s.stop();
  };
}

// Preload ahead of the clock, then re-check at the actual end of the song.
// Slot IDs are Atlanta instants, independent of the listener's time zone.
export function dueSegment(radio, n, heard, now = Date.now() / 1000, ahead = 0) {
  const eligible = (radio.segments || []).filter(x => x.start <= now + ahead && now < x.end &&
    /^[a-f0-9]{16}\.mp3$/.test(x.clip) && !heard.includes(x.what + x.id));
  return eligible.find(x => x.what === "news") ||
    ((n + 1) % radio.contact?.every === 0 ? eligible.find(x => x.what === "listener") : null);
}
export function insertSegment(sounds, segment) {
  return segment ? [segment, ...sounds.filter(x => x.what === "next" || x.what === "closing")] : sounds;
}

// One upcoming song. Hand over the streams themselves, including an unfinished download.
// The next player can start from the decoded opening without decoding two full songs at once.
export class RadioAhead {
  constructor(make) { this.make = make; }
  clear() {
    const old = this.pending;
    this.pending = null;
    if (old) for (const stream of Object.values(old.tracks)) stream.stop.abort();
  }
  prepare(id, urls, warm, warn) {
    if (this.pending?.id === id) return;
    this.clear();
    const tracks = Object.fromEntries(Object.entries(urls).map(([k, url]) => [k, this.make(url, k)]));
    const entry = this.pending = { id, tracks };
    const failed = e => {
      if (this.pending !== entry) return;
      this.clear();
      warn(e);
    };
    for (const stream of Object.values(tracks)) stream.finished.catch(failed);
    warm(tracks).then(head => { entry.head = head; }, failed);
  }
  take(id) {
    if (this.pending?.id !== id) { this.clear(); return null; }
    const prepared = this.pending;
    this.pending = null;
    return prepared;
  }
}
