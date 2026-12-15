// Runs the recording code of karaoke/static/app.js for test_record.py:
//   node record_sim.js <app.js> <JSON job>
// The real code, with a small fake of the browser's sound graph: nodes remember what they are
// connected to.
const src = require("fs").readFileSync(process.argv[2], "utf8").replace(/\r\n/g, "\n");
const start = src.indexOf("// ---------- recording the singer ----------");
const code = src.slice(start, src.indexOf("\n// The player's ● button", start));
const { VOICE_EFFECTS, VoiceTake, voiceChain, wavFile, decodePcm16, bytesToBase64, TakePreview, TUNE_MODES, TUNE_RATE, tuneVoice, NOISE_MODES, quietVoice, workVoice, timeVoice, micClock, MicGain, MicMeter, mixTake, mixOutput, backingGain } = new Function(
  code + "\nreturn { VOICE_EFFECTS, VoiceTake, voiceChain, wavFile, decodePcm16, bytesToBase64, TakePreview, TUNE_MODES, TUNE_RATE, tuneVoice, NOISE_MODES, quietVoice, workVoice, timeVoice, micClock, MicGain, MicMeter, mixTake, mixOutput, backingGain };")();
const job = JSON.parse(process.argv[3]);
const out = {};

(async () => {
  if (job.clock) {
    const native = job.clock === "android", rate = 48000, count = 4096;
    const ctx = { currentTime: 2 + count / rate, sampleRate: rate, baseLatency: 0.01, outputLatency: 0.04 };
    const { frameAt } = micClock(ctx, 0.02, 0.03, native ? rate : 0);
    const take = new VoiceTake(4, rate);
    take.started(1, 1);
    // Audio delivery and the reported speaker latency vary. The microphone
    // sample indices stay consecutive, including the short final block.
    const expected = [];
    for (let i = 0; i < 24; i++) {
      const n = i === 23 ? 800 : count;
      const samples = new Float32Array(n).fill((i + 1) / 32);
      const frame = frameAt((native ? 0 : 2 * rate) + i * count, n);
      take.add(frame, samples, 0);
      expected.push(...samples);
      ctx.currentTime += i % 2 ? 0.02 : 0.15;
      ctx.outputLatency = i % 2 ? 0.1 : 0;
    }
    const offset = 43200;  // 2 s minus 100 ms total delay minus 1 s song start
    out.clock = {
      contiguous: expected.every((x, i) => take.data[offset + i] === x),
      spans: take.spans, length: expected.length,
      next: micClock(ctx, 0.02, 0.03, native ? rate : 0).frameAt(native ? 0 : 2 * rate, count),
      invalid: micClock({ ...ctx, outputLatency: 16.97 }, 0.02, 0.03, native ? rate : 0).delay,
      now: ctx.currentTime,
    };
  }

  if (job.speakers) {
    const { rate, delay, enabled, leak } = job.speakers;
    let seed = 71;
    const random = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 2147483648 - 1;
    const music = Float32Array.from({ length: 4 * rate }, (_, i) =>
      0.12 * random() + 0.1 * Math.sin(2 * Math.PI * 329 * i / rate));
    const singer = Float32Array.from(music, () => 0.15 * random());
    const buffer = (samples) => ({ sampleRate: rate, numberOfChannels: 1, getChannelData: () => samples });
    const buffers = { instrumental: buffer(music), vocals: buffer(singer) };
    const clean = Float32Array.from(music, (_, i) =>
      0.16 * Math.sin(2 * Math.PI * 220 * i / rate) + 0.002 * random());
    const take = new VoiceTake(4, rate);
    const reference = (i) => (music[i] || 0) + (i >= 2 * rate ? 0.8 * (singer[i] || 0) : 0);
    const mic = Float32Array.from(clean, (v, i) => {
      const t = i - (job.speakers.jump && i >= 2 * rate ? -delay : delay);
      const room = job.speakers.room ? 0.32 * reference(t - 441) - 0.24 * reference(t - 815) : 0;
      return v + leak * (reference(t) + 0.2 * reference(t - 170) + room);
    });
    // Record partway through, change Singer, then replace the end with a headphone take.
    take.started(1, 0);
    take.add(rate, mic.subarray(rate, 2 * rate), 0, 1, enabled ? 0 : null);
    take.add(2 * rate, mic.subarray(2 * rate), 0, 1, enabled ? 0.8 : null);
    take.stopped(4);
    take.started(5, 2);
    take.add(5 * rate, clean.subarray(3 * rate), 0);
    const speakers = take.speakerReferences(buffers), original = take.data.slice();
    if (job.speakers.quiet) speakers.forEach(({ samples }) => samples.fill(1));
    const { voice, notes } = workVoice({ voice: take.data.slice(), rate, speakers, noise: "off", mode: "off" });
    const error = (data, a, b) => {
      let power = 0;
      const offset = data === voice && notes.speakerSynced ? delay : 0;
      for (let i = a; i < b; i++) power += (data[i] - clean[i + offset]) ** 2;
      return power;
    };
    out.speakers = {
      synced: !!notes.speakerSynced, matches: notes.speakerMatches, quiet: notes.speakerQuiet, unchanged: original.every((v, i) => v === voice[i]),
      outside: voice.every((v, i) => (i >= rate && i < 3 * rate) || v === original[i]),
      reduction: [1, 2].map((t) => {
        const a = Math.round((t + 0.15) * rate), b = Math.round((t + 0.85) * rate);
        return 10 * Math.log10(error(original, a, b) / error(voice, a, b));
      }),
    };
  }

  if (job.meter) {
    const state = {};
    const meter = new MicMeter({
      setAttribute(k, v) { state[k] = v; },
      style: { setProperty(k, v) { state[k] = parseFloat(v); } },
      classList: { toggle(k, v) { state[k] = v; } },
    });
    const gain = new MicGain();
    out.meter = job.meter.map(([now, samples, db]) => {
      if (samples) {
        const chunk = Float32Array.from(samples);
        if (db !== undefined) gain.set(db);
        const clipped = gain.apply(chunk, 1000);
        meter.read(chunk, now, clipped);
      } else meter.reset();
      return { ...state };
    });
    meter.reset();
  }

  if (job.dynamics) {
    const rate = job.dynamics;
    const take = new VoiceTake(1, rate);
    const ctx = {
      createBuffer(ch, n, sampleRate) {
        const data = new Float32Array(n);
        return { sampleRate, numberOfChannels: ch, getChannelData: () => data, copyToChannel: (a) => data.set(a) };
      },
      createWaveShaper: () => ({ connect() {} }),
      createGain: () => ({ gain: {}, connect(node) { this.next = node; } }),
    };
    // A sustained vowel, a loud sibilant and another vowel.
    const data = Float32Array.from({ length: rate }, (_, i) =>
      0.2 * Math.sin(2 * Math.PI * (i >= rate * 0.4 && i < rate * 0.6 ? 7500 : 220) * i / rate));
    const original = data.slice();
    const { buffer, level } = take.playback(ctx, data, "studio");
    const raw = take.playback(ctx, data, "none");
    const ratio = (t) => {
      let before = 0, after = 0;
      for (let i = Math.round(t * rate); i < (t + 0.05) * rate; i++) {
        before += original[i] ** 2; after += buffer.getChannelData(0)[i] ** 2;
      }
      return Math.sqrt(after / before);
    };
    const input = mixOutput(ctx, {}), curve = input.next.curve;
    const output = (x) => curve[Math.round((1 + x * input.gain.value) * (curve.length - 1) / 2)];
    out.dynamics = {
      level, vowel: ratio(0.2), sibilant: ratio(0.5), recovered: ratio(0.9),
      untouched: original.every((v, i) => v === data[i] && v === raw.buffer.getChannelData(0)[i]) && raw.level === 1,
      peaks: [-4, -1, -0.5, 0, 0.5, 1, 4].map(output),
      backing: [0, 0.1, 0.4].map((v) => backingGain(take.toBuffer(ctx, new Float32Array(rate).fill(v)))),
    };
  }

  if (job.take) {
    const take = new VoiceTake(job.take.seconds, job.take.rate);
    const gain = new MicGain();
    for (const step of job.take.steps) {
      if (step.started) take.started(...step.started);
      if (step.stopped !== undefined) take.stopped(step.stopped);
      if (step.add) {
        const [frame, n, value, late] = step.add;
        const samples = new Float32Array(n).fill(value);
        if (step.db !== undefined) gain.set(step.db);
        gain.apply(samples, job.take.rate);
        take.add(frame, samples, late, gain.target);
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
    take.key = job.preview.key || 0;
    for (const [a, b, speakerSinger = null] of job.preview.spans) {
      take.started(a, 0);
      take.add(Math.round(a * 100), new Float32Array(Math.round((b - a) * 100)).fill(0.5), 0, 1, speakerSinger);
      take.stopped(b);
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
    if (job.preview.export) {
      preview.stop();
      started.length = 0;
      globalThis.OfflineAudioContext = class {
        constructor(channels, length, rate) {
          Object.assign(this, ctx, { sampleRate: rate, length });
        }
        createWaveShaper() { return { connect() {} }; }
        startRendering() {
          return { length: this.length, sources: started.map(({ buf, offset }) => ({ buf, offset })) };
        }
      };
      out.render = await mixTake({ take, buffers, effect: "none", amount: 0, voice: 1, ...job.preview.opts });
    }
  }

  if (job.tune) {  // auto-tune: a voice-like tone singing notes [[seconds, cents from A4]]
    const { rate, notes, ref, mode, vibrato = 0, harmony = false } = job.tune;
    const tone = (list, vib) => {
      const x = new Float32Array(Math.round(list.reduce((s, [d]) => s + d, 0) * rate));
      let i = 0, ph = 0;
      for (const [d, c] of list) {
        const m = Math.round(d * rate);
        for (let j = 0; j < m; j++, i++) {
          ph += (2 * Math.PI * 440 * 2 ** ((c + vib * Math.sin(2 * Math.PI * 5.5 * (i / rate))) / 1200)) / rate;
          let s = 0;
          for (let h = 1; h <= 8; h++) s += Math.sin(h * ph) / h;
          x[i] = 0.2 * s * Math.min(1, j / 960, (m - j) / 960);
        }
      }
      return x;
    };
    const down = Math.round(rate / TUNE_RATE), low = (x) => Float32Array.from({ length: Math.floor(x.length / down) }, (_, i) => {
      let s = 0;
      for (let j = 0; j < down; j++) s += x[i * down + j];
      return s / down;
    });
    // The pitch (cents from A4) of a stretch of sound: YIN.
    const pitch = (x, a) => {
      const seg = x.subarray(a), W = 2400, d = new Float64Array(800);
      for (let t = 1; t < 800; t++) { let q = 0; for (let j = 0; j < W; j++) { const v = seg[j] - seg[j + t]; q += v * v; } d[t] = q; }
      let sum = 0, bt = 40;
      for (let t = 1; t < 800; t++) { sum += d[t]; d[t] = (d[t] * t) / sum; }
      for (let t = 40; t < 799; t++) if (d[t] < 0.1) { while (d[t + 1] < d[t]) t++; bt = t; break; }
      const p = d[bt - 1], q = d[bt], r = d[bt + 1];
      return Math.round(1200 * Math.log2(rate / (bt + (0.5 * (p - r)) / (p - 2 * q + r)) / 440));
    };
    const voice = tone(notes, vibrato), started = Date.now();
    const got = tuneVoice({ voice: voice.slice(), rate, ref: ref ? low(tone(ref, 0)) : null, ref_rate: rate / down, mode, harmony });
    let t = 0;
    const middles = notes.map(([d]) => { const a = Math.round((t + d * 0.45) * rate); t += d; return a; });
    // Through a note: how far the pitch swings (vibrato).
    const swing = (x) => {
      const p = [];
      for (let a = 0.4 * rate; a < 1.1 * rate; a += 0.02 * rate) p.push(pitch(x, Math.round(a)));
      return Math.max(...p) - Math.min(...p);
    };
    out.tune = {
      before: middles.map((a) => pitch(voice, a)), after: middles.map((a) => pitch(got.voice, a)),
      scale: got.notes.scale, same_length: got.voice.length === voice.length, ms: Date.now() - started,
      ...(got.harmony && { harmony: middles.map((a) => pitch(got.harmony, a)) }),
      ...(vibrato && { swing_before: swing(voice), swing_after: swing(got.voice) }),
    };
  }

  if (job.noise) {
    // A voice that sings lines with pauses between them (a tone with harmonics, rising and
    // falling), in a room's steady noise: hiss, rumble and a 100 Hz hum.
    const { rate, mode, level, pauses = true, scratches = false, soft = 1, sensitivity } = job.noise, n = rate * 12;
    let seed = 7, rumble = 0;
    const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647 * 2 - 1;
    const voice = new Float32Array(n), room = new Float32Array(n);
    let phase = 0;
    for (let i = 0; i < n; i++) {
      const t = i / rate, sung = !pauses || t % 2 < 1.4;
      phase += (2 * Math.PI * 220 * 2 ** (Math.sin(t * 3) / 6)) / rate;
      const env = sung ? Math.min(1, (t % 2) * 20, (1.4 - (t % 2)) * 20) || 1 : 0;
      const line = Math.floor(t / 2) === 3 ? soft : 1;  // the fourth line: as soft as `soft`
      voice[i] = 0.25 * line * env * (Math.sin(phase) + 0.5 * Math.sin(2 * phase) + 0.25 * Math.sin(3 * phase));
      rumble = 0.98 * rumble + 0.02 * rnd();
      room[i] = level * (0.6 * rnd() + 4 * rumble + 0.3 * Math.sin((2 * Math.PI * 100 * i) / rate));
    }
    // A scratch or bump on the microphone between each two lines: 80 ms, as loud as the voice.
    for (let at = Math.round(1.66 * rate); scratches && at < n; at += 2 * rate) {
      let lp = 0;
      for (let j = 0, len = Math.round(0.08 * rate); j < len; j++) {
        const env = Math.sin((Math.PI * j) / len);
        lp = 0.7 * lp + 0.3 * rnd();
        room[at + j] += 0.2 * env * (rnd() > 0.7 ? rnd() : lp) + 0.1 * env * Math.sin((2 * Math.PI * 40 * j) / rate);
      }
    }
    const sung = (t) => t % 2 > 0.1 && t % 2 < 1.3;
    const lead = rate, mixed = new Float32Array(n + 2 * lead);  // not sung before and after: zeros
    for (let i = 0; i < n; i++) mixed[lead + i] = voice[i] + room[i];
    const started = Date.now(), got = (job.noise.through === "work" ? workVoice : quietVoice)(
      job.noise.through === "work" ? { voice: mixed.slice(), rate, noise: mode, mode: "off", sensitivity } : { voice: mixed.slice(), rate, mode, sensitivity });
    const power = (x, keep) => { let s = 0, c = 0; for (let i = 0; i < n; i++) if (keep(i / rate)) { s += x[lead + i] ** 2; c++; } return s / Math.max(1, c); };
    const between = (t) => t % 2 > 1.5 && t % 2 < 1.9, within = (t) => t % 2 > 0.1 && t % 2 < 1.3;
    let err = 0, sig = 0, errIn = 0;
    for (let i = 0; i < n; i++) if (within(i / rate)) { sig += voice[i] ** 2; err += (got.voice[lead + i] - voice[i]) ** 2; errIn += room[i] ** 2; }
    const db = (x) => Math.round(10 * Math.log10(x + 1e-30) * 10) / 10;
    const lineKept = (k) => db(power(got.voice, (t) => Math.floor(t / 2) === k && sung(t)) / power(mixed, (t) => Math.floor(t / 2) === k && sung(t)));
    out.noise = {
      pauses_db: pauses ? db(power(got.voice, between) / power(mixed, between)) : null,
      voice_snr_before: db(sig / errIn), voice_snr_after: db(sig / err),
      unchanged: got.voice.every((v, i) => v === mixed[i]),
      silent_kept: got.voice.subarray(0, lead).every((v) => v === 0) && got.voice.subarray(lead + n).every((v) => v === 0),
      same_length: got.voice.length === mixed.length, notes: got.notes.noise || got.notes, ms: Date.now() - started,
      soft_line_db: lineKept(3), loud_line_db: lineKept(2),
    };
  }

  if (job.timing) {
    // The original singer sings phrases (a tone with pauses); the take sings the same phrases,
    // each begun `late` ms later (or earlier). Where do the take's phrases begin after timeVoice?
    const { rate, late, refRate = 12000, lines = false } = job.timing, seconds = 2 * late.length + 1;
    const phrase = (r, starts) => {
      const x = new Float32Array(Math.round(seconds * r));
      starts.forEach((t0) => {
        for (let i = Math.round(t0 * r), e = Math.round((t0 + 1.2) * r), ph = 0; i < e && i < x.length; i++) {
          ph += (2 * Math.PI * 220) / r;
          x[i] = 0.2 * (Math.sin(ph) + 0.5 * Math.sin(2 * ph)) * Math.min(1, (i / r - t0) * 50, (t0 + 1.2 - i / r) * 50);
        }
      });
      return x;
    };
    const theirs = late.map((_, k) => 0.5 + 2 * k), mine = theirs.map((t, k) => t + late[k] / 1000);
    const got = timeVoice({ voice: phrase(rate, mine), rate, ref: phrase(refRate, theirs), ref_rate: refRate,
      lines: lines ? theirs.map((t) => [t, t + 1.2]) : [] });
    const starts = [], h = Math.round(rate * 0.005);  // where each phrase begins: 5 ms steps
    for (let f = 0, quiet = 100; (f + 1) * h <= got.voice.length; f++) {
      let e = 0;
      for (let i = f * h; i < (f + 1) * h; i++) e += got.voice[i] ** 2;
      if (Math.sqrt(e / h) > 0.03) { if (quiet >= 20) starts.push(f * 5); quiet = 0; } else quiet++;
    }
    out.timing = { theirs: theirs.map((t) => Math.round(t * 1000)), starts, notes: got.notes, same_length: got.voice.length === phrase(rate, mine).length };
  }

  out.effects = Object.keys(VOICE_EFFECTS);
  out.noise_modes = Object.keys(NOISE_MODES);
  out.tune_modes = Object.keys(TUNE_MODES);
  console.log(JSON.stringify(out));
})();
