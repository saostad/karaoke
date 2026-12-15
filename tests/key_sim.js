// Runs the song's key shifter of karaoke/static/app.js (KeyShifter) for test_key.py:
//   node key_sim.js <app.js> <JSON job: { semitones }>
// A tone, clicks and a stereo chord go through it; what comes out is measured.
const src = require("fs").readFileSync(process.argv[2], "utf8").replace(/\r\n/g, "\n");
const { KeyShifter, KEY_MOST } = new Function(src.slice(src.indexOf("const KEY_MOST"), src.indexOf("const KEY_WORKLET")) + "\nreturn { KeyShifter, KEY_MOST };")();
const { semitones } = JSON.parse(process.argv[3]), rate = 48000;
function through(chans) {
  const k = new KeyShifter(rate, chans.length);
  k.setKey(semitones);
  const out = chans.map((x) => new Float32Array(x.length));
  for (let i = 0; i + 128 <= chans[0].length; i += 128) k.process(chans.map((x) => x.subarray(i, i + 128)), out.map((y) => y.subarray(i, i + 128)));
  return { out, latency: k.latency };
}
const result = { most: KEY_MOST };
// A 440 Hz tone from 0.5 s: its pitch after, its level, and when it begins.
const tone = new Float32Array(rate * 3);
for (let i = rate / 2; i < tone.length; i++) tone[i] = 0.5 * Math.sin((2 * Math.PI * 440 * i) / rate);
const t = through([tone]), y = t.out[0];
let crossings = 0, peak = 0, begins = 0;
for (let i = 1.5 * rate + 1; i < 2.5 * rate; i++) { if (y[i - 1] < 0 && y[i] >= 0) crossings++; peak = Math.max(peak, Math.abs(y[i])); }
for (let i = 0; i < y.length; i++) if (Math.abs(y[i]) > 0.25) { begins = i / rate - 0.5; break; }
Object.assign(result, { cents: 1200 * Math.log2(crossings / (440 * 2 ** (semitones / 12))), level: peak, begins, latency: t.latency });
// Clicks every half second: still half a second apart.
const clicks = new Float32Array(rate * 5);
for (let s = 1; s < 5; s += 0.5) for (let j = 0; j < 200; j++) clicks[Math.round(s * rate) + j] = Math.sin((2 * Math.PI * 1000 * j) / rate) * Math.sin((Math.PI * j) / 200);
const c = through([clicks]).out[0], at = [];
for (let i = 0, last = -rate; i < c.length; i++) if (Math.abs(c[i]) > 0.2 && i - last > rate * 0.2) { at.push(i); last = i; }
result.gaps_ms = at.slice(1).map((v, i) => Math.round(((v - at[i]) / rate) * 1000));
// A chord, the same in both channels but for a small delay in one: left and right heard together
// (as on a phone's one speaker) are as loud as before.
let seed = 3;
const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
const L = new Float32Array(rate * 4), R = new Float32Array(rate * 4);
for (const f of [220, 277.2, 329.6, 440, 554.4]) { const ph = rnd() * 6; for (let i = 0; i < L.length; i++) { L[i] += 0.1 * Math.sin((2 * Math.PI * f * i) / rate + ph); R[i] += 0.1 * Math.sin((2 * Math.PI * f * (i - 24)) / rate + ph); } }
const s = through([L, R]).out;
const both = (a, b, from) => { let e = 0; for (let i = from; i < a.length; i++) e += ((a[i] + b[i]) / 2) ** 2; return Math.sqrt(e / (a.length - from)); };
result.together = both(s[0], s[1], rate) / both(L, R, rate);
console.log(JSON.stringify(result));
