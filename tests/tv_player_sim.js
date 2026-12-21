// Runs the player code of karaoke/static/app.js for test_tv_player.py, on simulated time:
//   node tv_player_sim.js <app.js> frames|song|video|grid|typing <JSON input>
const fs = require("fs");
const path = require("path");
const { pathToFileURL } = require("url");
const src = fs.readFileSync(process.argv[2], "utf8").replace(/\r\n/g, "\n");
const grab = (start, end) => {
  const at = src.indexOf(start);
  if (at < 0) throw new Error(`${start} not found in app.js`);
  return src.slice(at, src.indexOf(end, at) + end.length);
};
const input = JSON.parse(process.argv[4]);
const mp3 = grab("const MP3_FRAME", ";") + grab("const MP3_KBPS", ";") + grab("const UNREADABLE", ";") + grab("class Mp3Stream {", "\n}\n") + grab("function mp3Frames(", "\n}\n");

function frames() {
  const { at, ...rest } = new Function(mp3 + "return mp3Frames;")()(new Uint8Array(fs.readFileSync(input.file)));
  return { frames: at.length - 1, end: at.at(-1), ...rest };
}

// Plays a made-up song. Decoding a piece takes input.decode[piece] ?? 0.2 seconds.
async function song() {
  let wall = 0, timerId = 0;
  const timers = new Map();
  // steady: not a page timer (decoding), which Android doesn't hold back in the background
  const later = (fn, ms, steady = false) => { timers.set(++timerId, { fn, at: wall + ms / 1000, steady }); return timerId; };
  // An AudioParam that keeps what is planned for it: [what, value, when].
  const param = () => ({ value: 1, plan: [], cancelScheduledValues() { this.plan = []; },
    setValueAtTime(v, t) { this.plan.push(["set", v, t]); }, linearRampToValueAtTime(v, t) { this.plan.push(["ramp", v, t]); } });
  const SAMPLES = Math.round(input.seconds * 44100), SKIP = 1105;
  const log = { plays: [], holds: 0, late: 0, ended: false, errors: [] };
  class Ctx {
    constructor() { this.t = 0; this.on = true; this.mark = 0; this.live = []; }
    get currentTime() { if (this.on) this.t += wall - this.mark; this.mark = wall; return this.t; }
    suspend() { this.currentTime; this.on = false; log.holds++; }
    async resume() { this.currentTime; this.on = true; }
    close() {}
    createGain() { return { gain: param(), connect() {}, disconnect() {} }; }
    createDelay() { return { delayTime: param(), connect() {}, disconnect() {} }; }
    createConstantSource() {
      const s = { offset: param(), connect() {}, disconnect() {},
        start: () => this.live.push(s), stop: (at) => { s.end = at ?? this.currentTime; } };
      return s;
    }
    createBufferSource() {
      const s = { connect() {}, stop() { s.end = -1; }, start: (when, offset, length) => {
        if (when < this.currentTime) log.late++;
        const heard = Math.max(when, this.currentTime);  // a start in the past is now
        s.end = heard + length; this.live.push(s);
        log.plays.push({ when, heard, from: s.buffer.first * 1152 - SKIP + offset * 44100, length: length * 44100,
          warmup: offset * 44100, fits: (offset + length) * 44100 <= s.buffer.frames * 1152 + 0.01 });
      } };
      return s;
    }
    decodeAudioData({ a, b }) {
      const n = Math.max(0, Math.round((a * 1152) / (384 * 1152)));
      return new Promise((r) => later(() => r({ first: a, frames: b - a }), (input.decode[n] ?? 0.2) * 1000, true));
    }
  }
  const { fadeSong } = await import(pathToFileURL(path.join(path.dirname(process.argv[2]), "radio.js")).href);
  const Player = new Function("window", "setTimeout", "clearTimeout", "console", "fadeSong",
    grab("class StemPlayer {", "\n}\n") + mp3 + grab("const STEM_RATE", ";") + grab("const PIECE", ";") + grab("class TvStemPlayer", "\n}\n") + "return TvStemPlayer;")(
    { AudioContext: Ctx }, later, (id) => timers.delete(id), { warn() {} }, fadeSong);
  const p = new Player();
  const count = Math.ceil((SAMPLES + 1920) / 1152);
  const track = () => ({ at: Array.from({ length: count + 1 }, (_, i) => i), frames: count, ready: async () => {}, skip: SKIP, samples: SAMPLES, bytes: { slice: (a, b) => ({ buffer: { a, b } }) }, stop: { abort() {} } });
  p.tracks = { instrumental: track(), vocals: track() };
  p.samples = SAMPLES; p.duration = SAMPLES / 44100;
  p.onended = () => { log.ended = true; log.endAt = p.ctx.currentTime - p.startedAt; };
  p.onerror = (e) => log.errors.push(e.message);
  if (input.radio) p.setRadioFade(input.radio);
  p.fadeIn = input.fadeIn ?? 0;
  const settle = () => new Promise((r) => setImmediate(r));
  // input.throttle = [from, to, every]: meanwhile the page's timers run only every `every`
  // seconds, as Android does with an app in the background.
  const [tFrom, tTo, every] = input.throttle || [0, 0, 0];
  const due = ({ at: t, steady }) => (steady || t < tFrom || t >= tTo ? t : Math.min(tTo, tFrom + Math.ceil((t - tFrom) / every) * every));
  const until = async (end) => {
    for (;;) {
      await settle();
      const next = [...timers].sort((x, y) => due(x[1]) - due(y[1]))[0];
      wall = Math.min(end, next ? due(next[1]) : Infinity, wall + 0.25);
      if (next && due(next[1]) <= wall) { timers.delete(next[0]); next[1].fn(); }
      for (const s of p.ctx.live.filter((x) => x.end <= p.ctx.currentTime)) { p.ctx.live = p.ctx.live.filter((x) => x !== s); if (s.end >= 0) s.onended?.(); }
      log.most = Math.max(log.most || 0, p.pieces.size + p.ctx.live.length / 2);
      if (wall >= end) return;
    }
  };
  p.play();
  if (input.off) { await until(input.off); p.setRadioFade(null); }
  for (const [at, to] of input.seeks || []) { await until(at); p.seek(to); p.seek(to); log.plays = []; }
  // The plan for the whole song's volume once each start has begun, and when the sound starts.
  const volume = [];
  if (input.restarts) {
    await until(0.5); volume.push({ plan: p.gainAll.gain.plan, sound: p.startedAt });
    for (const [at, fade] of input.restarts) {
      await until(at); if (fade !== null) p.fadeIn = fade; p.seek(0);  // null: a plain move
      await until(at + 0.5); volume.push({ plan: p.gainAll.gain.plan, sound: p.startedAt });
    }
  }
  await until(input.until ?? input.seconds + 30);
  return { ...log, volume, startedAt: p.startedAt, time: p.time, playing: p.playing, piece: 384 * 1152 };
}

// A video next to a song that moves 60 s ahead after 5 s. Each jump takes input.jump seconds,
// and the picture runs at input.speed of what was asked.
function video() {
  let now = 0, done = 0, shown = 0, jumps = 0, pos = 0;
  const v = { duration: 400, readyState: 4, playbackRate: 1, get seeking() { return now < done; },
    get currentTime() { return pos; }, set currentTime(x) { pos = x; done = now + input.jump; jumps++; } };
  const VideoSync = new Function(grab("const VIDEO_OK", ";") + grab("class VideoSync {", "\n}\n") + "return VideoSync;")();
  const sync = new VideoSync(v), step = 1 / 60;
  let t = 0, moved = false;
  for (; now < input.seconds; now += step, t += step) {
    if (!moved && now > 5) { moved = true; t += 60; sync.moveTo(t); }
    if (now >= done) { pos += step * v.playbackRate * input.speed; shown += step; }
    sync.follow(t, now * 1000);
  }
  return { jumps, shown: shown / input.seconds, behind: t - pos, rate: v.playbackRate };
}

// Presses the D-pad in a grid of rows with input.rows boxes each; returns where each press goes.
function grid() {
  const gridStep = new Function(grab("function gridStep(", "\n}\n") + "return gridStep;")();
  const boxes = input.rows.flatMap((n, r) => Array.from({ length: n }, (_, c) => ({ x: c * 450, y: r * 340 + (c % 2) / 2 })));
  let at = input.from;
  return input.press.map((dir) => { const to = gridStep(dir, boxes, at); if (to >= 0) at = to; return to; });
}

// Presses the Singer buttons (1 = +, -1 = −), from input.from; returns the volume after each.
function singer() {
  const singerStep = new Function(grab("function singerStep(", "\n}\n") + "return singerStep;")();
  let at = input.from;
  return input.press.map((dir) => (at = singerStep(at, dir, input.steps)));
}

// Types each [query, ms until its answer] of input.typed, 10 ms apart; returns what was shown.
async function typing() {
  const shown = [], api = (url) => new Promise((r) => setTimeout(() => r({ songs: [], found: [], url }), answers.shift()));
  const answers = input.typed.map(([, ms]) => ms);
  const searcher = new Function("api", grab("function songsUrl(", "\n}\n") + grab("function foundSongs(", "\n}\n") + grab("function searcher(", "\n}\n") + "return searcher;")(api);
  const ask = searcher((_found, query) => shown.push(query), () => shown.push("failed"));
  for (const [query] of input.typed) { ask(query, 0); await new Promise((r) => setTimeout(r, 10)); }
  await new Promise((r) => setTimeout(r, 60));
  return shown;
}

// Where each of input.songs ({ lines, offset_ms, skip, before }) starts playing.
function intro() {
  const introSkip = new Function(grab("function introSkip(", "\n}\n") + "return introSkip;")();
  return input.songs.map((x) => introSkip(x.lines, x.offset_ms, x.skip, x.before));
}

function quickPlay() {
  const events = [];
  const pick = () => events.push("singers");
  const play = (kind, ready, all) => events.push([kind, ready.map((s) => s.id), all.map((s) => s.id)]);
  const quick = new Function("playMix", "window", grab("function tvQuickPlay(", "\n}\n") + "return tvQuickPlay;")(
    play, { KaraokeHome: { toast: (msg) => events.push(msg) } });
  for (const kind of input.kinds) quick(kind, input.songs, pick);
  return events;
}

Promise.resolve({ quickPlay, frames, song, video, grid, singer, typing, intro }[process.argv[3]]()).then((r) => console.log(JSON.stringify(r)));
