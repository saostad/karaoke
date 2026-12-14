// Runs the recording code of karaoke/static/app.js for test_record.py:
//   node record_sim.js <app.js> <JSON job>
// The real code, with a small fake of the browser's sound graph: nodes remember what they are
// connected to.
const src = require("fs").readFileSync(process.argv[2], "utf8").replace(/\r\n/g, "\n");
const start = src.indexOf("// ---------- recording the singer ----------");
const code = src.slice(start, src.indexOf("\n// The player's ● button", start));
const { VOICE_EFFECTS, VoiceTake, voiceChain, wavFile, decodePcm16, bytesToBase64, TakePreview } = new Function(
  code + "\nreturn { VOICE_EFFECTS, VoiceTake, voiceChain, wavFile, decodePcm16, bytesToBase64, TakePreview };")();
const job = JSON.parse(process.argv[3]);
const out = {};

(async () => {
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
    Object.assign(out, { runs, spans: take.spans, sung: take.sung, first: take.first, last: take.last, levelGain: take.levelGain() });
  }

  if (job.chain) {
    const nodes = [];
    const node = (kind) => {
      const n = {
        kind, to: [], stopped: false, started: false,
        connect(x) { if (nodes.includes(x)) n.to.push(x); },
        disconnect() { n.to = []; },
        start() { n.started = true; },
        stop() { n.stopped = true; },
      };
      for (const p of ["gain", "frequency", "Q", "threshold", "knee", "ratio", "attack", "release", "delayTime"]) n[p] = { value: 0 };
      nodes.push(n);
      return n;
    };
    const ctx = {
      sampleRate: 1000,
      createGain: () => node("gain"), createBiquadFilter: () => node("filter"), createDynamicsCompressor: () => node("compressor"),
      createConvolver: () => node("room"), createDelay: () => node("delay"),
      createWaveShaper: () => node("shaper"), createOscillator: () => node("lfo"), createChannelMerger: () => node("merger"),
      createBuffer: (ch, n) => { const d = Array.from({ length: ch }, () => new Float32Array(n)); return { length: n, getChannelData: (c) => d[c] }; },
    };
    const chain = voiceChain(ctx, job.chain.name, job.chain.amount, job.chain.level ?? 1);
    const index = (n) => nodes.indexOf(n);
    out.graph = nodes.map((n) => ({
      kind: n.kind, to: n.to.map(index), gain: n.gain.value, delay: n.delayTime.value,
      started: n.started,
      room: n.buffer ? [
        n.buffer.length,
        Math.abs(n.buffer.getChannelData(0)[0]),
        Math.max(...Array.from(n.buffer.getChannelData(0).subarray(20, 80), Math.abs)),
        Math.abs(n.buffer.getChannelData(0)[n.buffer.length - 1]),
      ] : null,
    }));
    out.input = index(chain.input); out.output = index(chain.output);
    chain.dispose();
    out.lfosStopped = nodes.filter((n) => n.kind === "lfo").every((n) => n.stopped);
  }

  if (job.wav) {
    const chans = job.wav.channels.map((c) => Float32Array.from(c));
    const file = wavFile({ numberOfChannels: chans.length, length: chans[0].length, sampleRate: job.wav.rate, getChannelData: (c) => chans[c] });
    out.wav = Buffer.from(file).toString("base64");
  }

  if (job.pcm16 !== undefined) {
    out.pcm16 = Array.from(decodePcm16(job.pcm16));
  }

  if (job.b64len !== undefined) {
    out.b64bytes = bytesToBase64(Uint8Array.from({ length: job.b64len }, (_, i) => i & 0xff));
  }

  if (job.preview) {
    let now = 0;
    const started = [];
    const gainNode = () => ({ gain: { value: 1 }, connect() {}, disconnect() {} });
    const ctx = {
      get currentTime() { return now; },
      state: "running",
      destination: { kind: "dest" },
      async resume() {},
      createGain: gainNode,
      createDelay: () => ({ delayTime: { value: 0 }, connect() {}, disconnect() {} }),
      createBuffer: (ch, n, rate) => {
        const d = Array.from({ length: ch }, () => new Float32Array(n));
        return { length: n, duration: n / rate, sampleRate: rate, copyToChannel: (a, c) => d[c].set(a), getChannelData: (c) => d[c] };
      },
      createBufferSource: () => {
        const s = {
          buffer: null, target: null, onended: null, stopped: false,
          connect(t) { s.target = t; },
          start(when, offset, duration) { started.push({ s, buf: s.buffer.name || "voice", when, offset, duration }); },
          stop() { s.stopped = true; },
        };
        return s;
      },
    };
    const take = new VoiceTake(job.preview.seconds, 100);
    for (const [a, b] of job.preview.spans) {
      take.started(a, 0); take.add(Math.round(a * 100), Float32Array.from({ length: Math.round((b - a) * 100) }, () => 0.5), 0); take.stopped(b);
    }
    const voiceInput = { name: "voiceIn" };
    const buffers = {
      instrumental: { name: "instrumental", duration: job.preview.seconds },
      vocals: { name: "vocals", duration: job.preview.seconds },
    };
    const preview = new TakePreview(ctx, voiceInput, ctx.destination);
    let endedCount = 0;
    preview.onended = () => { endedCount++; };
    preview.setTake(take, buffers, job.preview.opts || {});
    const events = [];
    for (const step of job.preview.steps) {
      if (step.now !== undefined) now = step.now;
      if (step.play) await preview.play();
      if (step.pause) preview.pause();
      if (step.stop) preview.stop();
      if (step.seek !== undefined) preview.seek(step.seek);
      if (step.mix) preview.setMix(step.mix);
      if (step.shift !== undefined) preview.setShift(step.shift);
      if (step.finish) {
        const active = started.find((x) => !x.s.stopped && x.s.onended);
        if (active) active.s.onended();
      }
      events.push({
        playing: preview.playing, time: Math.round(preview.time * 1000) / 1000,
        duration: Math.round(preview.duration * 1000) / 1000,
        gainI: preview.gainI.gain.value, gainV: preview.gainV.gain.value,
        endedCount,
        active: started.filter((x) => !x.s.stopped).map((x) => ({
          buf: x.buf, when: Math.round(x.when * 1000) / 1000,
          offset: Math.round(x.offset * 1000) / 1000, duration: Math.round(x.duration * 1000) / 1000,
        })),
      });
    }
    out.preview = events;
  }

  out.effects = Object.keys(VOICE_EFFECTS);
  console.log(JSON.stringify(out));
})();
