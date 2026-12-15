// Runs the headphone code of karaoke/static/app.js for test_headphones.py:
//   node headphones_sim.js <app.js> pick|simulate <JSON input>
const src = require("fs").readFileSync(process.argv[2], "utf8").replace(/\r\n/g, "\n");
const grab = (start, end) => {
  const at = src.indexOf(start);
  if (at < 0) throw new Error(`${start} not found in app.js`);
  return src.slice(at, src.indexOf(end, at) + end.length);
};
const input = JSON.parse(process.argv[4]);

if (process.argv[3] === "pick") {
  const pickOutputs = new Function(grab("function pickOutputs(", "\n}\n") + "return pickOutputs;")();
  const { real, ...rest } = pickOutputs(input.devices, input.audience, input.headphones);
  console.log(JSON.stringify(rest));
} else {
  // Two outputs with their own clock speed and delay, like real sound devices: a context's
  // time runs at the device's speed, and what it plays is heard `latency` later. Wall time is
  // simulated.
  let wall = 1000;  // ms
  const clock = { now: () => wall }, timers = new Map();
  let timerId = 0;
  class Ctx {
    constructor(speed, latency) { this.speed = speed; this.latency = latency; this.born = wall; this.destination = {}; }
    timeAt(ms) { return ((ms - this.born) / 1000) * this.speed; }
    get currentTime() { return this.timeAt(wall); }
    getOutputTimestamp() { return { contextTime: this.timeAt(wall) - this.latency, performanceTime: wall }; }
    createGain() { return { gain: { value: 1 }, connect() {} }; }
    createDelay() { return { delayTime: { value: 0 }, connect() {} }; }
    createBufferSource() {
      const ctx = this, segments = [];  // [context time, song position, rate]
      const s = { connect() {}, stopped: false, stop() { s.stopped = true; },
        start(at, offset) { segments.push([at, offset, 1]); live.push(s); },
        playbackRate: { set value(r) { const t = ctx.currentTime; segments.push([t, s.positionAt(t), r]); } },
        positionAt(t) { const g = segments.findLast((x) => x[0] <= t) || segments[0]; return g[1] + (t - g[0]) * g[2]; } };
      return s;
    }
  }
  const live = [];
  const HeadphoneMix = new Function("performance", "setInterval", "clearInterval",
    grab("function heardTime(", "\n}\n") + grab("const SYNC_EVERY", ";") + grab("class HeadphoneMix {", "\n}\n") + "return HeadphoneMix;")(
    clock, (fn, ms) => { timers.set(++timerId, { fn, ms, next: wall + ms }); return timerId; }, (id) => timers.delete(id));
  const main = new Ctx(input.mainSpeed, input.mainLatency);
  const hp = new Ctx(input.hpSpeed, input.hpLatency);
  wall += 5000;
  const player = { ctx: main, playing: true, buffers: { instrumental: { duration: 1e4 } }, startedAt: main.currentTime + 0.05 - input.from };
  const mix = new HeadphoneMix(player, hp);
  mix.lead = input.lead;
  mix.start();
  const starts = () => live.length, errors = [];
  for (let i = 0; i < input.seconds * 10; i++) {
    wall += 100;
    for (const t of [...timers.values()]) if (wall >= t.next) { t.next += t.ms; t.fn(); }
    const s = live.at(-1);
    // what each ear hears at this moment
    const speakers = main.currentTime - main.latency - player.startedAt;
    errors.push(s.positionAt(hp.currentTime - hp.latency) - speakers);
  }
  const settled = errors.slice(input.settle * 10);
  const running = live.filter((s) => !s.stopped).length;
  mix.stop();
  console.log(JSON.stringify({ worst: Math.max(...settled.map((e) => Math.abs(e - input.lead))), starts: starts(),
    running, left: live.filter((s) => !s.stopped).length, timers: timers.size }));
}
