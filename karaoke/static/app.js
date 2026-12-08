// Karaoke web UI: library, player, lyrics editor, settings, phone remote. No build step.

const $app = document.getElementById("app");
let cleanup = null; // teardown for the current view
let settingsCache = null;

// ---------- helpers ----------
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  document.getElementById("toasts").appendChild(el);
  setTimeout(() => el.remove(), kind === "err" ? 8000 : 3500);
}

async function api(path, opts = {}) {
  const init = { ...opts, headers: { ...(opts.headers || {}) } };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers["Content-Type"] = "application/json";
    init.method = opts.method || "POST";
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (e) {
    throw new Error("Cannot reach the karaoke server. Is it still running?");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || `Request failed (${res.status})`);
    err.fields = data.fields;
    err.status = res.status;
    throw err;
  }
  return data;
}

function report(e, context) {
  // No error tracker in this local app: log with context and always show the user.
  console.error(`[karaoke] ${context}:`, e);
  toast(`${context}: ${e.message}`, "err");
}

const fmt = (t) => {
  t = Math.max(0, t || 0);
  return `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
};

async function getSettings(force = false) {
  if (!settingsCache || force) settingsCache = await api("/api/settings");
  return settingsCache;
}

// ---------- router ----------
const routes = [
  [/^#\/?$/, viewLibrary],
  [/^#\/play\/(\w+)$/, viewPlayer],
  [/^#\/edit\/(\w+)$/, viewEditor],
  [/^#\/settings$/, viewSettings],
  [/^#\/remote$/, viewRemote],
  [/^#\/add\?(.*)$/, viewAddLink],
];

async function route() {
  if (cleanup) { try { cleanup(); } catch (e) { console.error(e); } cleanup = null; }
  document.body.classList.remove("stage-mode");
  const hash = location.hash || "#/";
  document.querySelectorAll(".topbar nav a").forEach((a) =>
    a.classList.toggle("active", a.getAttribute("href") === hash));
  for (const [re, view] of routes) {
    const m = hash.match(re);
    if (m) {
      try { await view(...m.slice(1)); } catch (e) {
        $app.innerHTML = `<div class="notice err">${esc(e.message)}</div>`;
        report(e, "Could not open this page");
      }
      return;
    }
  }
  location.hash = "#/";
}
window.addEventListener("hashchange", route);

// ---------- library ----------
const STEP_LABEL = { download: "Download", extract: "Read", separate: "Split vocals", transcribe: "Transcribe", align: "Time words" };

function songRow(s) {
  const steps = (s.steps || []).filter((st) => !(st.name === "download" && !s.source_url)).map((st) =>
    `<span class="step ${st.status}" title="${esc(st.error || st.detail?.reason || "")}">${STEP_LABEL[st.name]}</span>`).join("");
  const playable = s.status === "ready";
  return `<div class="song" data-id="${s.id}">
    <div class="info">
      <div class="title" dir="auto">${esc(s.title)}</div>
      <div class="muted small" dir="auto">${[s.artist, s.duration ? fmt(s.duration) : "", s.has_video ? "video" : ""].filter(Boolean).map(esc).join(" · ")}</div>
      ${s.steps ? `<div class="steps">${steps}</div>` : ""}
      ${s.error ? `<div class="notice err">${esc(s.error)}</div>` : ""}
    </div>
    <span class="badge ${s.status}">${esc(s.status)}</span>
    ${playable ? `<a class="btn primary" href="#/play/${s.id}">▶ Sing</a>` :
      `<button data-act="process" ${["queued", "processing"].includes(s.status) ? "disabled" : ""}>Process</button>`}
    <a class="btn" href="#/edit/${s.id}" title="Edit lyrics">✎</a>
    <button class="danger" data-act="delete" title="Remove">✕</button>
  </div>`;
}

async function viewLibrary() {
  $app.innerHTML = `
    <div class="row"><h1>Songs</h1><span class="spacer"></span>
      <button id="scan">Scan inbox folder</button>
      <button id="connect">📱 Use your phone</button></div>
    <div id="connectBox"></div>
    <form class="linkbar" id="linkForm">
      <input type="url" id="link" placeholder="Paste a YouTube link" title="A song or a playlist link" inputmode="url" autocomplete="off" required>
      <button class="primary" id="linkBtn">Make karaoke</button>
    </form>
    <label class="drop" id="drop">
      <input type="file" id="file" multiple accept="audio/*,video/*,.mp3,.m4a,.mp4,.webm,.mkv,.wav,.flac,.ogg,.opus" hidden>
      <strong>Drop music or video files here</strong>, or tap to choose.<br>
      <span class="small">Works from your phone too. Persian songs are transcribed automatically; put a .txt/.lrc with the same name in the inbox to supply lyrics.</span>
    </label>
    <div id="uploadStatus" class="muted small"></div>
    <div class="songs" id="songs"><div class="muted">Loading…</div></div>`;

  const songsEl = document.getElementById("songs");
  let timer = null, alive = true;

  async function refresh() {
    try {
      const { songs } = await api("/api/songs");
      const busy = songs.filter((s) => ["queued", "processing"].includes(s.status));
      // fetch step details for busy/error songs so progress is visible
      const detailed = await Promise.all(songs.map((s) =>
        ["queued", "processing", "error"].includes(s.status) ? api(`/api/songs/${s.id}`) : s));
      const waiting = sessionGet("openWhenReady");
      const mine = waiting && detailed.find((s) => s.id === waiting);
      if (mine && mine.status === "ready") {
        sessionSet("openWhenReady", null);
        if ((await getSettings()).values.open_player_when_ready) {
          toast(`“${mine.title}” is ready. Sing!`, "ok");
          location.hash = `#/play/${mine.id}`;
          return;
        }
      } else if (mine && mine.status === "error") sessionSet("openWhenReady", null);
      songsEl.innerHTML = detailed.length ? detailed.map(songRow).join("") :
        `<div class="card muted">No songs yet. Drop a file above, or put files in your inbox folder and press “Scan inbox folder”.</div>`;
      if (alive) timer = setTimeout(refresh, busy.length ? 2000 : 10000);
    } catch (e) {
      report(e, "Could not load songs");
      if (alive) timer = setTimeout(refresh, 5000);
    }
  }
  cleanup = () => { alive = false; clearTimeout(timer); };
  refresh();

  songsEl.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-act]");
    if (!btn) return;
    const id = btn.closest(".song").dataset.id;
    try {
      if (btn.dataset.act === "process") {
        await api(`/api/songs/${id}/process`, { json: { from_step: "extract" } });
        toast("Processing started");
      } else if (btn.dataset.act === "delete") {
        if (!confirm("Remove this song from the library? (Your original file in the inbox is kept.)")) return;
        await api(`/api/songs/${id}`, { method: "DELETE" });
      }
      clearTimeout(timer); refresh();
    } catch (e) { report(e, "Action failed"); }
  });

  document.getElementById("scan").onclick = async () => {
    try {
      const res = await api("/api/songs/scan", { json: {} });
      toast(`Found ${res.songs.length} song(s) in ${res.folder}`, "ok");
      for (const f of res.failed) toast(`${f.file}: ${f.error}`, "err");
      clearTimeout(timer); refresh();
    } catch (e) { report(e, "Scan failed"); }
  };

  document.getElementById("connect").onclick = async () => {
    const box = document.getElementById("connectBox");
    if (box.innerHTML) { box.innerHTML = ""; return; }
    try {
      const c = await api("/api/connect");
      box.innerHTML = c.urls.length ? `<div class="card row" style="margin-bottom:12px">
        <div class="qr">${c.qr}</div>
        <div><strong>Scan with your Pixel camera</strong> (same Wi-Fi as this laptop).<br>
        Or open: ${c.urls.map((u) => `<code>${esc(u)}</code>`).join(" or ")}<br>
        <span class="muted small">On the phone you can upload songs, sing on the phone itself, or open <b>Remote</b> to control the laptop screen. To show lyrics on a TV, cast this browser tab from Chrome.</span></div></div>`
        : `<div class="notice">Could not find this computer's Wi-Fi address. Check that you are connected to Wi-Fi.</div>`;
    } catch (e) { report(e, "Could not get phone link"); }
  };

  document.getElementById("linkForm").onsubmit = async (ev) => {
    ev.preventDefault();
    const field = document.getElementById("link"), btn = document.getElementById("linkBtn");
    btn.disabled = true; btn.textContent = "Reading link…";
    try {
      if (await addLink(field.value)) field.value = "";
    } finally {
      btn.disabled = false; btn.textContent = "Make karaoke";
      clearTimeout(timer); refresh();
    }
  };

  const input = document.getElementById("file"), drop = document.getElementById("drop");
  input.onchange = () => upload([...input.files]);
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => {
    e.preventDefault(); drop.classList.remove("over"); upload([...e.dataTransfer.files]);
  });

  async function upload(files) {
    if (!files.length) return;
    const status = document.getElementById("uploadStatus");
    for (const f of files) {
      status.textContent = `Uploading ${f.name}…`;
      const fd = new FormData();
      fd.append("files", f);
      try {
        const res = await api("/api/upload", { method: "POST", body: fd });
        toast(`Added ${f.name}`, "ok");
        openWhenReady(res.songs);
      } catch (e) { report(e, `Upload of ${f.name} failed`); }
    }
    status.textContent = "";
    clearTimeout(timer); refresh();
  }
}

// ---------- adding by link ----------
function sessionGet(k) { try { return sessionStorage.getItem(`karaoke.${k}`); } catch { return null; } }
function sessionSet(k, v) {
  try { v === null ? sessionStorage.removeItem(`karaoke.${k}`) : sessionStorage.setItem(`karaoke.${k}`, v); }
  catch (e) { console.warn("[karaoke] session storage unavailable", e); }
}

function openWhenReady(songs) {
  // Remember the first song this browser added so the library can open it once processed.
  const first = (songs || []).find((s) => s.status !== "error");
  if (first) sessionSet("openWhenReady", first.id);
}

async function addLink(url) {
  // Returns true when at least one song was added (or was already in the library).
  try {
    const res = await api("/api/songs/url", { json: { url } });
    const fresh = res.songs.filter((s) => !s.already_added);
    const known = res.songs.length - fresh.length;
    if (fresh.length) {
      toast(res.playlist ? `Added ${fresh.length} song(s) from “${res.playlist}”` :
        `Added “${fresh[0].title}”. Downloading and making the karaoke…`, "ok");
    }
    if (known) toast(known === 1 && !res.playlist ? `“${res.songs[0].title}” is already in your library` :
      `${known} song(s) were already in your library`);
    for (const f of res.failed) toast(f.error, "err");
    for (const w of res.warnings || []) toast(`YouTube: ${w}`);
    openWhenReady(res.songs);
    return res.songs.length > 0;
  } catch (e) {
    report(e, "Could not add that link");
    return false;
  }
}

async function viewAddLink(query) {
  // Target of the phone's share sheet (/share redirects here with ?url=...).
  const url = new URLSearchParams(query).get("url") || "";
  $app.innerHTML = `<div class="muted">Adding the shared link…</div>`;
  if (!url) toast("The shared item did not contain a link. Share the video from the YouTube app, or paste its link.", "err");
  else await addLink(url);
  location.replace("#/");
}

// ---------- player ----------
class StemPlayer {
  // Plays instrumental + vocals in perfect sync through Web Audio, with a vocal volume.
  constructor() {
    this.ctx = new (window.AudioContext || window.webkitAudioContext)();
    this.gainI = this.ctx.createGain(); this.gainV = this.ctx.createGain();
    this.gainI.connect(this.ctx.destination); this.gainV.connect(this.ctx.destination);
    this.buffers = {}; this.sources = []; this.playing = false; this.offset = 0; this.startedAt = 0;
    this.onended = null;
  }
  async load(urls) {
    const entries = await Promise.all(Object.entries(urls).map(async ([k, u]) => {
      const res = await fetch(u);
      if (!res.ok) throw new Error(`Could not load ${k} track (${res.status})`);
      return [k, await this.ctx.decodeAudioData(await res.arrayBuffer())];
    }));
    this.buffers = Object.fromEntries(entries);
    this.duration = Math.max(...Object.values(this.buffers).map((b) => b.duration));
  }
  get time() { return this.playing ? this.ctx.currentTime - this.startedAt : this.offset; }
  setVocals(v) { this.gainV.gain.value = v; }
  async play() {
    if (this.playing) return;
    if (this.ctx.state === "suspended") await this.ctx.resume();
    const at = this.ctx.currentTime + 0.05;
    this.sources = [["instrumental", this.gainI], ["vocals", this.gainV]].map(([k, g]) => {
      const s = this.ctx.createBufferSource(); s.buffer = this.buffers[k]; s.connect(g);
      s.start(at, Math.min(this.offset, s.buffer.duration)); return s;
    });
    this.sources[0].onended = () => {
      if (this.playing && this.time >= this.duration - 0.2) { this.stopSources(); this.playing = false; this.offset = 0; this.onended?.(); }
    };
    this.startedAt = at - this.offset; this.playing = true;
  }
  stopSources() { for (const s of this.sources) { s.onended = null; try { s.stop(); } catch {} } this.sources = []; }
  pause() { if (!this.playing) return; this.offset = this.time; this.stopSources(); this.playing = false; }
  seek(t) {
    const was = this.playing; this.pause();
    this.offset = Math.max(0, Math.min(t, this.duration - 0.1));
    if (was) this.play();
  }
  close() { this.stopSources(); this.ctx.close(); }
}

function provenance(lyr) {
  if (!lyr) return "";
  const who = { whisper: "Whisper", aligner: "Aligner", human: "You", agent: "Agent", file: "Lyrics file" }[lyr.source] || lyr.source;
  return `${who}${lyr.model ? ` · ${lyr.model}` : ""}${lyr.note ? ` · ${lyr.note}` : ""} · v${lyr.version}`;
}

async function viewPlayer(id) {
  document.body.classList.add("stage-mode");
  const [song, { values: cfg }] = await Promise.all([api(`/api/songs/${id}`), getSettings()]);
  if (!song.stems.instrumental || !song.lyrics) throw new Error("This song is not processed yet.");
  const lines = song.lyrics.data.lines;
  let offsetMs = song.offset_ms;
  const savedVocals = Number(localStorageGet("vocals", "0.15"));

  $app.innerHTML = `<div class="stage">
    ${song.has_video ? `<video id="vid" src="/media/${id}/source" muted playsinline preload="auto"></video>` : ""}
    <div class="stage-top">
      <a class="btn" href="#/">←</a>
      <div class="t"><div dir="auto"><strong>${esc(song.title)}</strong> <span class="muted">${esc(song.artist || "")}</span></div>
        <div class="muted small" title="Where these lyrics came from">${esc(provenance(song.lyrics))}</div></div>
      <a class="btn" href="#/edit/${id}">✎ Lyrics</a>
      <button id="fs" title="Full screen">⤢</button>
    </div>
    ${song.notices.map((n) => `<div class="notice" style="margin:0 16px">${esc(n)}</div>`).join("")}
    <div class="lyrics" id="lyrics"><div class="muted">Loading tracks…</div></div>
    <div class="controls">
      <input type="range" class="seek" id="seek" min="0" max="1000" value="0">
      <div class="row">
        <button class="play-btn" id="play" disabled>▶</button>
        <span id="clock" class="muted small">0:00</span>
        <span class="spacer"></span>
        <label class="ctl-group" title="0 = pure karaoke, 100 = original singer">🎤 Singer
          <input type="range" id="vocals" min="0" max="100" value="${Math.round(savedVocals * 100)}"></label>
        <span class="ctl-group" title="Move lyrics earlier/later if they are out of sync">Sync
          <button id="offMinus">−</button><span id="offVal">${offsetMs} ms</span><button id="offPlus">+</button></span>
      </div>
    </div>
  </div>`;

  const player = new StemPlayer();
  const vid = document.getElementById("vid");
  const lyricsEl = document.getElementById("lyrics");
  const seekEl = document.getElementById("seek"), playBtn = document.getElementById("play");
  const clock = document.getElementById("clock");
  let raf = 0, currentIdx = -2, wordEls = [], es = null, stateTimer = null, saveOffTimer = null;
  player.setVocals(savedVocals);

  cleanup = () => {
    cancelAnimationFrame(raf); clearInterval(stateTimer); es?.close(); player.close();
    sendState(false, true);
  };

  try {
    await player.load({ instrumental: `/media/${id}/instrumental.mp3`, vocals: `/media/${id}/vocals.mp3` });
  } catch (e) {
    lyricsEl.innerHTML = `<div class="notice err">${esc(e.message)}</div>`;
    throw e;
  }
  playBtn.disabled = false;
  lyricsEl.innerHTML = "";

  function renderLines(idx) {
    // previous, current, next, next+1
    const show = [idx - 1, idx, idx + 1, idx + 2];
    lyricsEl.innerHTML = show.map((i) => {
      if (i < 0 || i >= lines.length) return `<div class="lyric-line">&nbsp;</div>`;
      const cls = i === idx ? "current" : i < idx ? "past" : "";
      return `<div class="lyric-line ${cls}">${lines[i].words.map((w) => `<span class="w">${esc(w.text)}</span>`).join(" ")}</div>`;
    }).join("");
    const cur = lyricsEl.querySelector(".current");
    wordEls = cur ? [...cur.querySelectorAll(".w")] : [];
  }

  function lineIndexAt(t) {
    const lead = cfg.lead_in_seconds;
    let idx = -1;
    for (let i = 0; i < lines.length; i++) {
      if ((lines[i].start ?? 0) - lead <= t) idx = i; else break;
    }
    return idx;
  }

  function tick() {
    const t = player.time;
    const lt = t - offsetMs / 1000; // lyric clock
    const idx = lineIndexAt(lt);
    if (idx !== currentIdx) { currentIdx = idx; renderLines(idx); }
    if (idx === -1 && lines.length) {
      const wait = (lines[0].start ?? 0) - lt;
      if (wait > 0 && wait < 30) {
        const first = lyricsEl.querySelector(".lyric-line");
        if (first) first.innerHTML = `<span class="countdown">${"● ".repeat(Math.min(3, Math.ceil(wait)))}</span>`;
      }
    }
    if (idx >= 0) {
      const ws = lines[idx].words;
      for (let k = 0; k < wordEls.length; k++) {
        const w = ws[k];
        const p = lt <= w.start ? 0 : lt >= w.end ? 1 : (lt - w.start) / Math.max(w.end - w.start, 0.01);
        wordEls[k].style.setProperty("--p", p.toFixed(3));
      }
    }
    if (document.activeElement !== seekEl) seekEl.value = Math.round((t / player.duration) * 1000);
    clock.textContent = `${fmt(t)} / ${fmt(player.duration)}`;
    if (vid && player.playing && Math.abs(vid.currentTime - t) > 0.3) vid.currentTime = t;
    raf = requestAnimationFrame(tick);
  }
  raf = requestAnimationFrame(tick);

  async function toggle() {
    try {
      if (player.playing) { player.pause(); vid?.pause(); }
      else { await player.play(); if (vid) { vid.currentTime = player.time; vid.play().catch(() => {}); } }
      playBtn.textContent = player.playing ? "❚❚" : "▶";
      sendState(true);
    } catch (e) { report(e, "Playback failed"); }
  }
  player.onended = () => { playBtn.textContent = "▶"; vid?.pause(); sendState(true); };
  function seekTo(t) { player.seek(t); if (vid) vid.currentTime = player.time; sendState(true); }
  function setVocals(v) {
    player.setVocals(v); document.getElementById("vocals").value = Math.round(v * 100);
    localStorageSet("vocals", String(v));
  }
  function nudgeOffset(by) {
    offsetMs = Math.max(-10000, Math.min(10000, offsetMs + by));
    document.getElementById("offVal").textContent = `${offsetMs} ms`;
    clearTimeout(saveOffTimer);
    saveOffTimer = setTimeout(() => api(`/api/songs/${id}/offset`, { method: "PUT", json: { offset_ms: offsetMs } })
      .catch((e) => report(e, "Could not save sync offset")), 600);
  }

  playBtn.onclick = toggle;
  seekEl.oninput = () => seekTo((seekEl.value / 1000) * player.duration);
  document.getElementById("vocals").oninput = (e) => setVocals(e.target.value / 100);
  document.getElementById("offMinus").onclick = () => nudgeOffset(-100);
  document.getElementById("offPlus").onclick = () => nudgeOffset(100);
  document.getElementById("fs").onclick = () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else document.documentElement.requestFullscreen?.().catch((e) => report(e, "Full screen not available"));
  };
  const onKey = (e) => {
    if (e.target.matches("input, textarea")) return;
    if (e.code === "Space") { e.preventDefault(); toggle(); }
    if (e.code === "ArrowRight") seekTo(player.time + 5);
    if (e.code === "ArrowLeft") seekTo(player.time - 5);
  };
  document.addEventListener("keydown", onKey);
  const prevCleanup = cleanup;
  cleanup = () => { document.removeEventListener("keydown", onKey); prevCleanup(); };

  // remote control (phone)
  function sendState(force = false, closed = false) {
    const st = closed ? { action: "state", song_id: null } : {
      action: "state", song_id: id, title: song.title, playing: player.playing,
      t: player.time, duration: player.duration, vocals: player.gainV.gain.value, offset_ms: offsetMs,
    };
    fetch("/api/remote", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(st) })
      .catch((e) => { if (force) console.warn("[karaoke] remote state not sent", e); });
  }
  stateTimer = setInterval(() => sendState(), 1500);
  es = new EventSource("/api/remote/events");
  es.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.action === "toggle") toggle();
    else if (m.action === "seek_rel") seekTo(player.time + m.by);
    else if (m.action === "restart") seekTo(0);
    else if (m.action === "vocals") setVocals(m.value);
    else if (m.action === "offset") nudgeOffset(m.by);
    else if (m.action === "play_song" && m.id !== id) location.hash = `#/play/${m.id}`;
  };
}

function localStorageGet(k, dflt) { try { return localStorage.getItem(`karaoke.${k}`) ?? dflt; } catch { return dflt; } }
function localStorageSet(k, v) { try { localStorage.setItem(`karaoke.${k}`, v); } catch {} }

// ---------- lyrics editor ----------
async function viewEditor(id) {
  const song = await api(`/api/songs/${id}`);
  const text = song.lyrics ? song.lyrics.data.lines.map((l) => l.words.map((w) => w.text).join(" ")).join("\n") : "";
  $app.innerHTML = `<div class="editor">
    <div class="row"><a class="btn" href="#/">←</a><h1 dir="auto" style="margin:0">${esc(song.title)}</h1></div>
    <p class="muted small">Fix any wrong words below: one lyric line per line. When you save, the words are re-timed against the singer's voice automatically.
    You can also paste lyrics you found online, or an .lrc file.</p>
    ${song.lyrics ? `<div class="muted small">Current: ${esc(provenance(song.lyrics))}</div>` : `<div class="notice">No lyrics yet.</div>`}
    <textarea id="txt" spellcheck="false" dir="rtl">${esc(text)}</textarea>
    <div class="row" style="margin-top:10px">
      <button class="primary" id="save">Save &amp; re-time</button>
      <a class="btn" href="/api/songs/${id}/lyrics.lrc" download>Export .lrc</a>
      <span class="spacer"></span>
      ${song.status === "ready" ? `<a class="btn" href="#/play/${id}">▶ Sing</a>` : ""}
    </div>
    <h2>History</h2>
    <table class="history"><tr><th>Ver</th><th>From</th><th>Model</th><th>Note</th><th>When</th></tr>
    ${song.lyrics_history.map((h) => `<tr><td>${h.version}</td><td>${esc(h.source)}</td><td>${esc(h.model || "")}</td>
      <td>${esc(h.note || "")}</td><td>${new Date(h.created_at * 1000).toLocaleString()}</td></tr>`).join("")}
    </table></div>`;
  document.getElementById("save").onclick = async () => {
    const body = { text: document.getElementById("txt").value, source: "human", expected_version: song.lyrics_version };
    try {
      await api(`/api/songs/${id}/lyrics`, { method: "PUT", json: body });
      toast("Saved. Re-timing the words now…", "ok");
      location.hash = "#/";
    } catch (e) {
      if (e.status === 409) toast("These lyrics were changed elsewhere (maybe by an agent). Reload the page to see the latest version before saving.", "err");
      else report(e, "Could not save lyrics");
    }
  };
}

// ---------- settings ----------
async function viewSettings() {
  const { values, schema, warnings } = await getSettings(true);
  const groups = [...new Set(schema.map((f) => f.group))];
  const input = (f) => {
    const v = values[f.key];
    if (f.kind === "bool") return `<input type="checkbox" id="f_${f.key}" ${v ? "checked" : ""}>`;
    if (f.kind === "choice") return `<select id="f_${f.key}">${f.choices.map((c) => `<option ${c === v ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>`;
    if (f.kind === "text") return `<textarea id="f_${f.key}" rows="2" dir="auto">${esc(v)}</textarea>`;
    const num = f.kind === "int" || f.kind === "float";
    return `<input id="f_${f.key}" ${num ? `type="number" step="${f.kind === "int" ? 1 : "any"}"` : 'type="text" dir="auto"'}
      ${f.min != null ? `min="${f.min}"` : ""} ${f.max != null ? `max="${f.max}"` : ""} value="${esc(v)}">`;
  };
  $app.innerHTML = `<h1>Settings</h1>
    ${warnings.map((w) => `<div class="notice">${esc(w)}</div>`).join("")}
    <form id="form">${groups.map((g) => `<h2>${esc(g)}</h2>` + schema.filter((f) => f.group === g).map((f) => `
      <div class="field"><label for="f_${f.key}">${esc(f.label)}</label>${input(f)}
      <div class="help">${esc(f.help)} <span class="muted">Default: ${esc(String(f.default))}</span></div>
      <div class="ferr" id="e_${f.key}"></div></div>`).join("")).join("")}
    <div class="row" style="margin:16px 0"><button class="primary" type="submit">Save settings</button></div></form>`;
  document.getElementById("form").onsubmit = async (ev) => {
    ev.preventDefault();
    document.querySelectorAll(".ferr").forEach((e) => (e.textContent = ""));
    const out = {};
    for (const f of schema) {
      const el = document.getElementById(`f_${f.key}`);
      out[f.key] = f.kind === "bool" ? el.checked : f.kind === "int" || f.kind === "float" ? Number(el.value) : el.value;
    }
    try {
      await api("/api/settings", { method: "PUT", json: out });
      settingsCache = null;
      toast("Settings saved", "ok");
    } catch (e) {
      for (const [k, msg] of Object.entries(e.fields || {})) {
        const el = document.getElementById(`e_${k}`); if (el) el.textContent = msg;
      }
      report(e, "Settings not saved");
    }
  };
}

// ---------- phone remote ----------
async function viewRemote() {
  $app.innerHTML = `<h1>Remote</h1>
    <p class="muted small">Control the player that is open on the laptop / TV screen.</p>
    <div class="card" id="now"><span class="muted">Nothing playing on the big screen. Open a song there, or pick one below.</span></div>
    <div class="remote-big">
      <button data-a="back">⏪ 10s</button><button data-a="toggle" class="primary">⏯</button><button data-a="fwd">10s ⏩</button>
      <button data-a="restart">⏮ Start</button><button data-a="early">Lyrics −</button><button data-a="late">Lyrics +</button>
    </div>
    <label class="ctl-group">🎤 Singer voice <input type="range" id="rv" min="0" max="100" value="15" style="flex:1"></label>
    <h2>Play on big screen</h2><div class="songs" id="rsongs"></div>`;
  const send = (m) => api("/api/remote", { json: m }).then((r) => {
    if (!r.delivered) toast("No screen is listening. Open the karaoke page on the laptop first.", "err");
  }).catch((e) => report(e, "Remote command failed"));
  const acts = { back: { action: "seek_rel", by: -10 }, fwd: { action: "seek_rel", by: 10 }, toggle: { action: "toggle" },
    restart: { action: "restart" }, early: { action: "offset", by: -100 }, late: { action: "offset", by: 100 } };
  document.querySelectorAll(".remote-big button").forEach((b) => (b.onclick = () => send(acts[b.dataset.a])));
  document.getElementById("rv").onchange = (e) => send({ action: "vocals", value: e.target.value / 100 });
  const { songs } = await api("/api/songs");
  document.getElementById("rsongs").innerHTML = songs.filter((s) => s.status === "ready").map((s) =>
    `<div class="song"><div class="info"><div class="title" dir="auto">${esc(s.title)}</div><div class="muted small" dir="auto">${esc(s.artist || "")}</div></div>
     <button data-id="${s.id}">Play there</button></div>`).join("") || `<div class="muted">No ready songs yet.</div>`;
  document.getElementById("rsongs").onclick = (e) => {
    const b = e.target.closest("button[data-id]"); if (b) send({ action: "play_song", id: b.dataset.id });
  };
  const now = document.getElementById("now");
  const show = (st) => {
    now.innerHTML = st && st.song_id ? `<div dir="auto"><strong>${esc(st.title)}</strong></div>
      <div class="muted small">${st.playing ? "Playing" : "Paused"} · ${fmt(st.t)} / ${fmt(st.duration)} · sync ${st.offset_ms} ms</div>`
      : `<span class="muted">Nothing playing on the big screen.</span>`;
  };
  show(await api("/api/remote/state").catch(() => null));
  const es = new EventSource("/api/remote/events");
  es.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.action === "state") show(m); };
  es.onerror = () => console.warn("[karaoke] remote event stream reconnecting");
  cleanup = () => es.close();
}

route();
