// Runs the recording code of karaoke/static/app.js for test_record.py:
//   node record_sim.js <app.js> <JSON job>
// The real code, with a small fake of the browser's sound graph: nodes remember what they are
// connected to.
const src = require("fs").readFileSync(process.argv[2], "utf8").replace(/\r\n/g, "\n");
const start = src.indexOf("// ---------- recording the singer ----------");
const code = src.slice(start, src.indexOf("\n// The player's ● button", start));
const { VOICE_EFFECTS, VoiceTake, voiceChain, wavFile } = new Function(
  code + "\nreturn { VOICE_EFFECTS, VoiceTake, voiceChain, wavFile };")();
const job = JSON.parse(process.argv[3]);
const out = {};

if (job.take) {
  const take = new VoiceTake(job.take.seconds, job.take.rate);
  for (const step of job.take.steps) {
    if (step.started) take.started(...step.started);
    if (step.stopped !== undefined) take.stopped(step.stopped);
    if (step.add) {
      const [frame, n, value, late] = step.add;
      take.add(frame, Float32Array.from({ length: n }, () => value), late);
    }
  }
  // What was written: [first index, last index + 1, value] for each run of equal samples.
  const runs = [];
  take.data.forEach((v, i) => {
    const r = runs.at(-1);
    if (v === 0) return;
    if (r && r[1] === i && r[2] === v) r[1] = i + 1; else runs.push([i, i + 1, v]);
  });
  Object.assign(out, { runs, spans: take.spans, sung: take.sung, first: take.first });
}

if (job.chain) {
  const nodes = [];
  const node = (kind) => {
    const n = { kind, to: [], connect(x) { n.to.push(x); }, disconnect() { n.to = []; } };
    for (const p of ["gain", "frequency", "Q", "threshold", "knee", "ratio", "attack", "release", "delayTime"]) n[p] = { value: 0 };
    nodes.push(n);
    return n;
  };
  const ctx = {
    sampleRate: 1000,
    createGain: () => node("gain"), createBiquadFilter: () => node("filter"), createDynamicsCompressor: () => node("compressor"),
    createConvolver: () => node("room"), createDelay: () => node("delay"),
    createBuffer: (ch, n) => { const d = Array.from({ length: ch }, () => new Float32Array(n)); return { length: n, getChannelData: (c) => d[c] }; },
  };
  const { input, output } = voiceChain(ctx, job.chain.name, job.chain.amount);
  const index = (n) => nodes.indexOf(n);
  out.graph = nodes.map((n) => ({ kind: n.kind, to: n.to.map(index), gain: n.gain.value, delay: n.delayTime.value,
    room: n.buffer ? [n.buffer.length, Math.abs(n.buffer.getChannelData(0)[20]), Math.abs(n.buffer.getChannelData(0)[n.buffer.length - 1])] : null }));
  out.input = index(input); out.output = index(output);
}

if (job.wav) {
  const chans = job.wav.channels.map((c) => Float32Array.from(c));
  const file = wavFile({ numberOfChannels: chans.length, length: chans[0].length, sampleRate: job.wav.rate, getChannelData: (c) => chans[c] });
  out.wav = Buffer.from(file).toString("base64");
}
out.effects = Object.keys(VOICE_EFFECTS);
console.log(JSON.stringify(out));
