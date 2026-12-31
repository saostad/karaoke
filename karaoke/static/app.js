// Karaoke web UI: library, player, lyrics editor, settings, phone remote. No build step.
import { Levels, Visual } from "./visuals.js";
import { categories, categoryName, djQueue, fromVideo, homeRows, localDay, matchesType, shuffleQueue, surpriseQueue } from "./home.js";
import { RadioAhead, bedStart, breakClips, clockAt, timeClip, dueSegment, insertSegment, DEFAULTS as RADIO_DEFAULTS, fadeSong, openingClip, radioPool, radioSlot, stationBed, stationOffset, talk, talkPlan, weatherDue } from "./radio.js";
import { nameFits, webServer, wordsOf } from "./web.js";
import { mountCarLayout } from "./car-layout.js";

const $app = document.getElementById("app");
const $playerHost = document.getElementById("playerHost");
const $miniPlayer = document.getElementById("miniPlayer");
let cleanup = null; // teardown for the current view
let activePlayer = null; // persistent non-TV player that survives navigation as a mini-player
let lastBrowseHash = "#/"; // return here when minimizing the player
let settingsCache = null;
let tvHome = null, tvMini = null, tvContinueBrowsing = null;
let tvShare = null, tvReturnToPlayer = null;

function closeActivePlayer(opts = {}) {
  const cur = activePlayer;
  activePlayer = null;
  if (cur) {
    try { cur.close(opts); } catch (e) { report(e, "Could not stop the song"); }
  }
  if ($playerHost) { $playerHost.hidden = true; $playerHost.innerHTML = ""; }
  if ($miniPlayer) { $miniPlayer.hidden = true; $miniPlayer.innerHTML = ""; }
  document.body.classList.remove("has-mini");
}

// TV mode: the Android TV app opens /?tv=1. Big focusable UI driven by the remote's D-pad.
const TV = new URLSearchParams(location.search).has("tv");
const PHONE_APP = !TV && "KaraokeTV" in window;  // in the Android app on a phone or tablet
// A browser on a phone or tablet: it plays all its sound to one output, the one the phone chose.
const ANDROID_BROWSER = !TV && !PHONE_APP && /Android/i.test(navigator.userAgent);
const PHONE_BROWSER = ANDROID_BROWSER || (!TV && !PHONE_APP && (/iPad|iPhone|iPod/.test(navigator.userAgent)
  || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)));
if (TV) { document.body.classList.add("tv"); document.documentElement.classList.add("tv"); }
// The web player (karaoke/web.py): these pages on a website, with the songs published there and
// no Karaoke computer behind them. Only the songs and the player; web.js answers for the server.
const WEB = document.documentElement.dataset.mode === "web";
// Android can show the last library using the bundled player before any network replies.
const PHONE_LIBRARY = WEB && PHONE_APP && location.origin === "https://karaoke.invalid";
let webApi = WEB ? webServer(PHONE_LIBRARY ? phoneFetch : undefined) : null;
let phoneSource = "Cached", savedList = "";
if (PHONE_APP && !WEB && window.KaraokeTV.rememberSongs) {
  // A phone may have left Wi-Fi while the app was in the background.
  window.karaokeCheckHome = async () => {
    if (busyHere() || document.querySelector("dialog[open]")) return;
    try { await api("/api/web", { signal: AbortSignal.timeout?.(3000) }); }
    catch (e) { if (!e.status && !busyHere()) window.KaraokeTV.serverLost(); }
  };
}
if (PHONE_LIBRARY) {
  window.karaokeCanConnect = () => location.hash === "#/" && !busyHere() &&
    !document.querySelector("dialog[open]") && !!document.getElementById("homeFeed");
  window.karaokeLibraryUpdated = (source, changed) => {
    phoneSource = source;
    const button = document.getElementById("phoneServer");
    if (button) button.textContent = source;
    if (changed) {
      webApi = webServer(phoneFetch);
      settingsCache = null;
      window.dispatchEvent(new Event("libraryupdated"));
    }
  };
}

async function phoneFetch(path, opts) {
  if (path === "/played") {
    window.KaraokeTV.webPlayed(JSON.parse(opts.body).id);
    return { ok: true };
  }
  const res = await fetch(path, opts);
  if (path !== "/catalog.json" || !res.ok) return res;
  const catalog = await res.json();
  // Home and older Android Auto lists have no lyric index. They can still be searched
  // by title and artist until the full published catalogue is available.
  const singers = new Map(), languages = new Set();
  for (const s of catalog.songs) {
    s.status = "ready";
    s.notices ??= [];
    s.find ??= { title: wordsOf(s.title), artist: wordsOf(s.artist), lines: [] };
    if (s.artist) {
      s.singer ||= s.artist;
      singers.set(s.singer, s.artist);
    }
    if (s.language) languages.add(s.language);
  }
  catalog.singers ??= Array.from(singers, ([key, name]) => ({ key, name }));
  catalog.languages ??= Array.from(languages, (code) => ({ code, name: code }));
  catalog.backgrounds ??= [{ id: "original", kind: "original", label: "Song picture" }];
  catalog.background ??= "original";
  catalog.settings = {
    singer_steps: "0, 1, 5, 10, 15, 20, 25, 50, 75, 100", song_list_refresh_seconds: 15,
    player_controls_hide_seconds: 3, lead_in_seconds: 1.5, lyrics_clear_gap: 5, lyrics_clear_after: 2,
    skip_intro: true, skip_intro_seconds: 17, autoplay_next: true, autoplay_wait_seconds: 8,
    countdown_enabled: true, countdown_min_gap: 6, countdown_seconds: 3, background_brightness: .35,
    ...catalog.settings,
  };
  return { ok: true, json: async () => catalog };
}

function rememberLibrary({ songs, filters }) {
  if (!Array.isArray(songs)) return;
  const list = JSON.stringify({
    songs: songs.filter((s) => s.status === "ready").map((s) => ({
      id: s.id, title: s.title, artist: s.artist, duration: s.duration, language: s.language,
      singer: s.singer, singer_picture: s.singer_picture, source_video: fromVideo(s), created_at: s.created_at,
    })),
    singers: filters?.singers, languages: filters?.languages,
  });
  if (list === savedList) return;
  savedList = list;
  window.KaraokeTV.rememberSongs(list);
}

if (WEB) document.querySelectorAll("[data-local]").forEach((a) => a.remove());
// The TV app asks the page to handle its Back button first: true = handled here.
window.karaokeBack = () => false;
// Left the TV or phone app (Home, another app, the screen went off), or it lost the server and
// covers the page: the song pauses and nothing starts until it is back. The app says so
// (karaokeAway; lost: the server is gone); the page also sees itself hidden.
// The phone app is a music player, though: a song that plays when the phone is locked or the app
// is left goes on, and autoplay goes on to the next one (bgPlay). Its notification and the lock
// screen have ❚❚ / ▶ / ⏭ (karaokeMedia); KaraokeTV.playing tells the app what plays.
let appLeft = false, onAway = null, bgPlay = false;
const BG_APP = PHONE_APP && typeof window.KaraokeTV?.playing === "function";  // an app that can
const appAway = () => (TV || PHONE_APP) && (appLeft || document.hidden);
window.karaokeAway = (left, lost) => {
  appLeft = !!left;
  if (!appAway()) bgPlay = false; else onAway?.(!!lost);
};
document.addEventListener("visibilitychange", () => {
  if (appAway()) onAway?.(false); else if (!appLeft) bgPlay = false;
});
let mediaActs = {};  // the player's ❚❚ ▶ ⏭ …, for the app's notification (and navigator.mediaSession)
window.karaokeMedia = (act) => {  // "seekto:<ms>" too
  const [name, ms] = String(act).split(":");
  mediaActs[name]?.(ms ? { seekTime: Number(ms) / 1000 } : undefined);
};
// A tap or key press on the visible page means the app is in front again, even if the app's
// "back" was lost (it reconnected to the server without reloading this page).
for (const type of ["pointerdown", "keydown"]) {
  document.addEventListener(type, () => { if (!document.hidden) appLeft = false; }, true);
}

// ---------- helpers ----------
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function toast(msg, kind = "") {
  if (TV && window.KaraokeHome?.toast && (tvMini || !location.hash || location.hash === "#/") && !tvShare) {
    window.KaraokeHome.toast(msg);
    return;
  }
  // The same message again (a button pressed over and over): the one shown stays longer.
  const shown = [...document.getElementById("toasts").children].find((t) => t.textContent === msg);
  if (shown) { clearTimeout(shown.timer); shown.timer = setTimeout(() => shown.remove(), kind === "err" ? 8000 : 3500); return; }
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  document.getElementById("toasts").appendChild(el);
  el.timer = setTimeout(() => el.remove(), kind === "err" ? 8000 : 3500);
}

async function api(path, opts = {}) {
  if (WEB) return webApi(path, opts);
  const init = { ...opts, headers: { ...(opts.headers || {}) } };
  if (PHONE_APP && (path.startsWith("/api/songs") || path === "/api/playlists") && !opts.method && !opts.json && !opts.signal && AbortSignal.timeout) {
    init.signal = AbortSignal.timeout(6000);
  }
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
  notePages(res.headers.get("X-Karaoke-Pages"));
  const text = await res.text().catch(() => "");
  // opts.since: { text } of the last answer. The same again: null, nothing to read or draw.
  if (res.ok && opts.since) { if (text === opts.since.text) return null; opts.since.text = text; }
  let data = {};
  try { data = JSON.parse(text); } catch {}
  if (!res.ok) {
    const err = new Error(data.error || `Request failed (${res.status})`);
    err.fields = data.fields;
    err.status = res.status;
    throw err;
  }
  if (PHONE_APP && path === "/api/songs" && window.KaraokeTV.rememberSongs) rememberLibrary(data);
  return data;
}

// Public tabs can stay open for days. The phone refreshes its catalog natively,
// and the home server already serves the current library on every request.
async function latestLibrary(path, opts = {}) {
  if (!WEB || PHONE_LIBRARY) return api(path, opts);
  return webApi(path, {
    refreshCatalog: true,
    onStale: () => toast("Could not refresh songs. Using the last library until the next check.", "err"),
  });
}

// After an update, the pages reload themselves: the TV and phone apps keep a page open for days,
// and coming back to the app shows that same page. Never during a song, while someone types, or
// while the TV's search is open: then when the next page is opened.
let pagesLoaded = null, pagesChanged = false;
function notePages(version) {
  if (!version) return;  // an older server
  pagesLoaded ??= version;
  pagesChanged ||= version !== pagesLoaded;
  if (pagesChanged && !busyHere()) newPages();
}
function busyHere() {
  const hash = (location.hash || "#/").split("?")[0];
  const typing = [...document.querySelectorAll("input, textarea")].some((el) => el === document.activeElement || (el.type === "search" && el.value));
  const playing = !!activePlayer && (activePlayer.isPlaying() || activePlayer.isRecording());
  return !["#/", "#", "#/search", "#/library", "#/remote", "#/guest"].includes(hash) || typing || playing || !!document.querySelector("#finder:not([hidden])");
}
function newPages() {
  console.warn("[karaoke] the server has new pages; loading them");
  sessionSet("updated", "1");
  location.reload();
}
if (sessionGet("updated")) { sessionSet("updated", null); setTimeout(() => toast("Karaoke was updated", "ok"), 500); }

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
  [/^#\/?$/, viewHome],
  [/^#\/search$/, viewSearch],
  [/^#\/library(?:\?(.*))?$/, viewLibrary],
  [/^#\/singers$/, viewSingers],
  [/^#\/playlists$/, viewPlaylists],
  [/^#\/playlist\/(\w+)$/, viewPlaylist],
  [/^#\/play\/(\w+)$/, viewPlayer],
  [/^#\/edit\/(\w+)$/, viewEditor],
  [/^#\/settings(?:\?(.*))?$/, viewSettings],
  [/^#\/connect$/, viewConnect],  // the Karaoke menu's "Connect a phone or TV…"
  [/^#\/remote$/, viewRemote],
  [/^#\/add\?(.*)$/, viewAddLink],
  [/^#\/guest$/, viewGuest],  // /add: the TV's "Add a new song" QR code
];

function recentIds() {
  try {
    const arr = JSON.parse(localStorageGet("recent", "[]"));
    return Array.isArray(arr) ? arr : [];
  } catch { return []; }
}
function recordRecent(id) {
  const next = [id, ...recentIds().filter((x) => x !== id)].slice(0, 20);
  localStorageSet("recent", JSON.stringify(next));
}
function shuffled(items) {
  const arr = [...items];
  for (let i = arr.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [arr[i], arr[j]] = [arr[j], arr[i]];
  }
  return arr;
}
function greeting() {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

const varietySeed = Math.floor(Math.random() * 4294967296); // stable through Home refreshes
let songEnded = false;  // the player closed because its song was over: the list starts on it

// Autoplay: the songs in the order the list shows them (search results, filter), without the one
// sung last moved to the top, so the song after this one is the next one down.
let orderRevision = 0;
function saveOrder(ids, playlist = null) {
  orderRevision++;
  sessionSet("playOrder", ids ? JSON.stringify(ids) : null);
  sessionSet("playPlaylist", playlist || null);
}
function keepPlayOrder(songs, playlist) { radioOff(); saveOrder(songs.map((x) => x.id), playlist); }
// A list on the page. While a song plays in the mini-player, what it goes on to stays: the list
// is the play order only once a song is picked from it.
let listed = null;
function keepListOrder(songs, playlist = null) {
  listed = { ids: songs.map((x) => x.id), playlist };
  if (TV || !activePlayer) playFromList();
}
function playFromList() {
  if (!listed) return;
  radioOff();
  saveOrder(listed.ids, listed.playlist);
}
// Radio: the songs of a mix with a presenter between them, until something else is picked.
const radioOn = () => sessionGet("radio") !== null;
function radioOff() {
  if (!radioOn()) return;
  radioAhead.clear();
  sessionSet("radio", null);
  sessionSet("radioOpening", null);
  activePlayer?.showRadio();
}
function savedOrder(id) {
  let order = null;
  try { order = JSON.parse(sessionGet("playOrder") || "null"); } catch (e) { console.warn("[karaoke] autoplay order unreadable", e); }
  return Array.isArray(order) && order.includes(id) ? order : null;
}
function upcomingIds(order, id) {
  const at = order.indexOf(id);
  return at < 0 ? order : order.slice(at + 1).concat(order.slice(0, at));
}
async function upcomingSongs(id, order = savedOrder(id)) {
  // On TV the queue, both skip buttons and autoplay all resolve the same ready songs.
  // A named playlist can be edited on another screen while this song is playing.
  const revision = orderRevision;
  const playlist = TV && order && sessionGet("playPlaylist");
  const [{ songs }, lists] = await Promise.all([api("/api/songs"), playlist ? playlistsSync() : []]);
  const ready = new Map(songs.filter((s) => s.status === "ready").map((s) => [s.id, s]));
  const list = lists.find((p) => p.id === playlist);
  if (list) {
    const ids = list.songs.map((s) => s.id);
    // If the current song was removed, keep its place until it finishes.
    if (!ids.includes(id)) ids.splice(order.indexOf(id), 0, id);
    order = ids;
    if (revision === orderRevision) saveOrder(ids, playlist);
  }
  const resolve = (ids) => upcomingIds(ids, id).map((key) => ready.get(key)).filter(Boolean);
  if (order && (!playlist || list)) {
    const queue = resolve(order);
    if (queue.length || !TV || list) return queue;
  }
  // A single-song TV shelf or search has no neighbour. Continue through the library.
  // Save the fallback too so the next track can't pick up an unrelated old order.
  const library = [...ready.keys()];
  if (TV && revision === orderRevision) saveOrder(library);
  return resolve(library);
}
async function songAfter(id, step = 1) {
  const order = savedOrder(id);
  if (!TV && order && step === 1) {
    const [next] = upcomingIds(order, id);
    if (!next) return null;
    // Usually just one lookup. If another device removed the song, skip it as the queue does.
    try {
      const song = await api(`/api/songs/${next}`);
      if (song.status === "ready") return song;
    } catch (e) { if (e.status !== 404) throw e; }
  }
  const songs = await upcomingSongs(id, order);
  return songs[step < 0 ? songs.length - 1 : 0] || null;
}
// The song that was opened last comes first in the list, ready to be sung again.
function lastFirst(songs, id) {
  return [...songs.filter((s) => s.id === id), ...songs.filter((s) => s.id !== id)];
}

let routeSeq = 0;  // which route() call is the latest: a retry of an older one is dropped
async function route() {
  const seq = ++routeSeq;
  if (TV && tvShare) window.karaokeBack();
  listed = null;
  if (pagesChanged && !busyHere()) { newPages(); return; }  // not on the way to a song
  const hash = location.hash || "#/";
  const navBase = hash.split("?")[0] === "#" ? "#/" : hash.split("?")[0];
  const playMatch = hash.match(/^#\/play\/(\w+)$/);
  if (!playMatch && !navBase.startsWith("#/edit")) lastBrowseHash = hash;
  // Keep the non-TV player alive as a bottom mini-player when browsing or searching.
  if (!TV && activePlayer) {
    if (!playMatch) {
      if (!activePlayer.minimized) activePlayer.minimize();
      if (navBase.startsWith("#/edit")) activePlayer.pause();
    }
  }
  if (cleanup) { try { cleanup(); } catch (e) { report(e, "Could not close the last page"); } cleanup = null; }
  document.body.classList.remove("stage-mode", "guest");
  document.querySelectorAll(".top-nav a, .bottom-nav a").forEach((a) =>
    a.classList.toggle("active", a.getAttribute("href") === navBase));
  const headerSearch = document.getElementById("topSearch");
  const searchingSettings = navBase === "#/settings";
  headerSearch.title = searchingSettings ? "Search settings" : "Search";
  headerSearch.setAttribute("aria-label", headerSearch.title);
  headerSearch.href = searchingSettings ? "#/settings" : "#/search";
  const topActions = document.getElementById("topActions");
  if (topActions) topActions.innerHTML = "";
  // Full screen is the player's; it stays on when a phone switches to another song, and when a
  // song ended by itself: the next one is chosen from the list in between.
  const between = songEnded && (navBase === "#/" || navBase === "#/library");
  if (fsElement() && !hash.startsWith("#/play/") && !between) {
    fsExit().catch((e) => report(e, "Could not leave full screen"));
  }
  window.karaokeBack = () => false;
  if (navBase !== "#/") window.KaraokeHome?.showWeb?.();  // the TV app's own home screen steps aside
  if (TV && (hash === "#/" || hash === "#")) {
    try { await viewTvLibrary(); } catch (e) {
      $app.innerHTML = `<div class="notice err">${esc(e.message)}</div>`;
      report(e, "Could not load songs");
    }
    return;
  }
  for (const [re, view] of routes) {
    const m = hash.match(re);
    if (m && WEB && ![viewHome, viewSearch, viewSingers, viewLibrary, viewPlayer, viewPlaylists, viewPlaylist].includes(view)) break;
    if (m) {
      try { await view(...m.slice(1)); } catch (e) {
        if (seq !== routeSeq) return;
        if (PHONE_LIBRARY && view === viewPlayer) {
          console.warn("[karaoke] Phone playback unavailable", e);
          if (TV) { cleanup?.(); cleanup = null; } else closeActivePlayer();
          document.body.classList.remove("stage-mode");
          $app.innerHTML = `<div class="notice">This song couldn't be loaded. Check your connection or download it in Car for offline playback. <a href="#/">Back to songs</a></div>`;
          return;
        }
        if (!e.status) {
          // The server did not answer (restarted, Wi-Fi dropped): open this page again as soon
          // as it is back, instead of leaving the error until someone goes back. The apps also
          // look for the server again, which may now be at another address.
          $app.innerHTML = `<div class="notice err">${esc(e.message)} Trying again…</div>`;
          console.warn("[karaoke] page not opened; the server did not answer, trying again", e);
          if (!WEB && (TV || PHONE_APP)) window.KaraokeTV?.serverLost?.();
          setTimeout(() => { if (seq === routeSeq && (location.hash || "#/") === hash) route(); }, 3000);
        } else {
          $app.innerHTML = `<div class="notice err">${esc(e.message)}</div>`;
          report(e, "Could not open this page");
        }
      }
      return;
    }
  }
  location.hash = "#/";
}
window.addEventListener("hashchange", route);
document.addEventListener("click", (ev) => {
  const id = ev.target.closest?.("a[href^='#/play/']")?.getAttribute("href").slice("#/play/".length);
  if (id && id !== activePlayer?.id) playFromList();  // before the page's own click handlers
}, true);
// The header's search icon goes straight to typing. The page is opened within the tap itself:
// an iPhone shows its keyboard only for a box focused during one.
document.getElementById("topSearch").onclick = (e) => {
  if (e.metaKey || e.ctrlKey || e.shiftKey) return;  // a new tab or window
  e.preventDefault();
  if (location.hash.split("?")[0] === "#/settings") {
    document.getElementById("settingsFind")?.focus();
    return;
  }
  if (location.hash !== "#/search") { history.pushState(null, "", "#/search"); route(); }
  document.getElementById("sfind")?.focus();
};

// ---------- remote control: screens ----------
// The TV and the computer that runs Karaoke wait on their song list for a phone's "Play
// there". Only while the page is visible: one screen, and one connection, per computer.
const BIG_SCREEN = TV || ["localhost", "127.0.0.1"].includes(location.hostname);
let playNow = null;  // the song a phone asked for: start it when its player opens
const PLAY_COUNTS_AFTER = 30;  // seconds of a song played before it counts as played (viewPlayer)
const PLAY_DEVICE = WEB ? "web" : TV ? "tv" : PHONE_APP ? "phone" : BIG_SCREEN ? "computer" : "browser";
function playSong(id) {
  if (TV && tvMini === id) { tvReturnToPlayer?.(); return; }
  playNow = id;
  location.hash = `#/play/${id}`;
}
const SCREEN_ID = (() => {
  let sid = sessionGet("screenId");
  if (!sid) { sid = Math.random().toString(36).slice(2, 10); sessionSet("screenId", sid); }
  return sid;
})();
const SCREEN_NAME = (() => {
  if (TV) return "Karaoke TV";
  if (PHONE_APP) return "Android Phone";
  const ua = navigator.userAgent;
  if (/iPhone/i.test(ua)) return "iPhone";
  if (/iPad/i.test(ua)) return "iPad";
  if (/Android/i.test(ua)) return "Android Browser";
  if (/Macintosh|Mac OS/i.test(ua)) return "Mac Browser";
  if (/Windows/i.test(ua)) return "Windows Browser";
  return "Web Browser";
})();
// Full screen: the standard API, or Safari's webkit one (an iPad, an older Mac). An iPhone's
// Safari has neither for a page: there, Karaoke fills the screen once added to the Home Screen.
const fsElement = () => document.fullscreenElement || document.webkitFullscreenElement || null;
const fsEnabled = () => !!(document.fullscreenEnabled || document.webkitFullscreenEnabled);
function fsEnter() {
  const el = document.documentElement;
  return el.requestFullscreen ? el.requestFullscreen() : Promise.resolve(el.webkitRequestFullscreen());
}
function fsExit() {
  return document.exitFullscreen ? document.exitFullscreen() : Promise.resolve(document.webkitExitFullscreen());
}
// Opened from the Home Screen (an installed web app): no browser bars, so already full screen.
const INSTALLED = matchMedia("(display-mode: standalone), (display-mode: fullscreen)").matches
  || navigator.standalone === true;
// display=1: the TV app and the Karaoke computer, which a phone's "On TV" can send a song to.
const remoteEventsUrl = () =>
  `/api/remote/events?screen=${TV ? "tv" : 1}&id=${encodeURIComponent(SCREEN_ID)}&name=${encodeURIComponent(SCREEN_NAME)}${BIG_SCREEN ? "&display=1" : ""}`;

// A phone's 📺 "On TV" buttons show only while a Karaoke display is open to play the song on:
// the TV app, or the song list on the Karaoke computer (body.tv-on, see style.css).
const TV_BUTTONS = !WEB && !BIG_SCREEN;
const tvButton = (id) => (TV_BUTTONS
  ? `<span class="card-tv tv-only" role="button" tabindex="0" data-card-tv="${id}" title="Play on the TV" aria-label="Play on the TV">📺</span>` : "");
// A song can appear in several shelves. Keep the originating shelf for direct casts and holds.
const homeShelves = new WeakMap();
function homeShelf(target) { return homeShelves.get(target.closest("[data-home-row]")); }
function watchDisplays() {
  if (!TV_BUTTONS) return;
  const check = async () => {
    if (document.hidden) return;
    try {
      const { screens } = await api("/api/remote/screens");
      document.body.classList.toggle("tv-on", screens.length > 0);
    } catch (e) {
      if (e.status) console.warn("[karaoke] could not tell if a Karaoke display is open", e);  // else: the server is away
    }
  };
  check();
  setInterval(check, 8000);
  document.addEventListener("visibilitychange", check);
  // The 📺 on a song card, which is a link to the player: play it on the TV instead.
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-card-tv]");
    if (!b) return;
    ev.preventDefault(); ev.stopPropagation();
    playOnScreen(b.dataset.cardTv, { shelf: homeShelf(b) });
  }, true);
  document.addEventListener("keydown", (ev) => {
    const b = ev.target.closest?.("[data-card-tv]");
    if (b && (ev.key === "Enter" || ev.key === " ")) { ev.preventDefault(); ev.stopPropagation(); playOnScreen(b.dataset.cardTv, { shelf: homeShelf(b) }); }
  }, true);
}

function receiveSong(message, currentId, resume) {
  const { id, order, playlist } = message;
  if (TV) {
    const valid = Array.isArray(order) && order.includes(id) && order.every((key) => typeof key === "string");
    saveOrder(valid ? [...new Set(order)] : null, valid && typeof playlist === "string" ? playlist : null);
  }
  if (id !== currentId) playSong(id);
  else resume?.();
}

function listenForSongs() {
  if (!BIG_SCREEN || WEB) return () => {};
  let es = null;
  const update = () => {
    es?.close(); es = null;
    if (document.hidden) return;
    es = new EventSource(remoteEventsUrl());
    es.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.action === "play_song") receiveSong(m); };
  };
  document.addEventListener("visibilitychange", update);
  update();
  return () => { document.removeEventListener("visibilitychange", update); es?.close(); };
}

// The list can also send to the computer. An explicit "Play on TV" needs a TV.
async function playOnScreen(id, { tvOnly = false, shelf } = {}) {
  const noTV = () => toast("Open Karaoke on the TV, then try again.", "err");
  try {
    const command = { action: "play_song", id };
    // Send the selected list (including a shuffle) along with the song. Remote has no queue.
    const from = !shelf && listed?.ids.includes(id) ? listed : null;
    const order = shelf ? shelf.songs.map((s) => s.id) : from ? from.ids : location.hash !== "#/remote" && savedOrder(id);
    if (order) {
      command.order = order;
      command.playlist = shelf ? shelf.playlist : from ? from.playlist : sessionGet("playPlaylist");
    }
    if (tvOnly) {
      // Check now, even if the TV wasn't open at the last poll. Never send the player to itself.
      const { screens } = await api("/api/remote/screens");
      command.target = screens.find((s) => s.kind === "tv" && s.id !== SCREEN_ID)?.id;
      if (!command.target) { noTV(); return false; }
    }
    const r = await api("/api/remote", { json: command });
    if (!r.delivered) { noTV(); return false; }
    if (!TV && activePlayer) closeActivePlayer();
    const where = r.tv ? "the TV" : "the computer";
    toast(`Playing on ${where}. Use Remote to control playback.`, "ok");
    return true;
  } catch (e) { report(e, "Could not play it on the TV"); }
  return false;
}

// ---------- search ----------
function songsUrl(query, filter = null) {
  const p = new URLSearchParams();
  if (query.trim()) p.set("q", query);
  if (filter?.language) p.set("language", filter.language);
  if (filter?.singer) p.set("singer", filter.singer);
  const q = p.toString();
  return q ? `/api/songs?${q}` : "/api/songs";
}
// The songs to show for an answer of songsUrl: [{ song, line }], the best first. line: the line
// of the lyrics the song was found by.
function foundSongs({ songs, found }) {
  if (!found) return songs.map((song) => ({ song, line: null }));
  const byId = new Map(songs.map((s) => [s.id, s]));
  return found.map((f) => ({ song: byId.get(f.id), line: f.line }));
}
// Search while typing: waits for a short pause, and drops answers that come after a newer one.
function searcher(show, failed, filter = null) {
  let turn = 0, timer = null;
  const ask = (query, wait = 150) => {
    const mine = ++turn;
    clearTimeout(timer);
    timer = setTimeout(async () => {
      try {
        const res = await api(songsUrl(query, filter));
        if (mine === turn) show(foundSongs(res), query, res);
      } catch (e) { if (mine === turn) failed(e); }
    }, wait);
  };
  ask.stop = () => { turn++; clearTimeout(timer); };
  return ask;
}
const searchBox = (id) => `<div class="finder">${icon("search", "find-ic")}<input type="search" id="${id}" placeholder="Search songs, singers or lyrics…" aria-label="Find a song by title, singer or lyrics" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" enterkeyhint="search" dir="auto"></div>`;
// On a phone the search box moves to the top, or the keyboard would cover the songs found.
function roomForKeyboard(box, list) {
  box.onkeydown = (e) => { if (e.key === "Enter") box.blur(); };  // puts the keyboard away
  if (!matchMedia("(hover: none)").matches) return;
  box.onfocus = () => { list.style.minHeight = "100vh"; box.parentElement.scrollIntoView({ block: "start", behavior: "smooth" }); };
  box.onblur = () => { if (!box.value) list.style.minHeight = ""; };
}
// ---------- filters ----------
// Only the ready songs in a language and by a singer. Remembered on this device, for each page.
function songFilter(page) {
  let chosen = {};
  try { chosen = JSON.parse(localStorageGet(`filter.${page}`, "{}")) || {}; } catch (e) {
    console.warn("[karaoke] forgot an unreadable song filter", { page, fallback: true }, e);
  }
  return {
    get language() { return chosen.language || ""; },
    get singer() { return chosen.singer || ""; },
    get on() { return !!(chosen.language || chosen.singer); },
    set(language, singer) { chosen = { language, singer }; localStorageSet(`filter.${page}`, JSON.stringify(chosen)); },
  };
}
// What a filter shows, in words: "Persian songs of Googoosh".
function filterName(filter, filters) {
  const lang = filters?.languages.find((x) => x.code === filter.language)?.name;
  const singer = filters?.singers.find((x) => x.key === filter.singer)?.name;
  return [lang ? `${lang} songs` : "Songs", singer && `of ${singer}`].filter(Boolean).join(" ");
}
const filterBar = (id) => `<div class="filters" id="${id}" hidden>
  <select data-f="language" aria-label="Language of the songs to show"></select>
  <select data-f="singer" aria-label="Singer of the songs to show" dir="auto"></select></div>`;
// The two lists of filterBar. Returns show(filters) for each answer of the server.
function filterControls(box, filter, changed) {
  const [lang, singer] = box.querySelectorAll("select");
  box.onchange = () => { filter.set(lang.value, singer.value); changed(); };
  const fill = (select, html, value) => {
    if (select.dataset.html !== html) { select.dataset.html = html; select.innerHTML = html; }
    select.value = value;
  };
  return (filters) => {
    if (!filters) return;  // an older server still running
    box.hidden = !(filter.on || filters.languages.length > 1 || filters.singers.length > 1);
    const opt = (value, text) => `<option value="${esc(value)}">${esc(text)}</option>`;
    fill(lang, opt("", "All languages") + filters.languages.map((x) => opt(x.code, `${x.name} (${x.count})`)).join(""), filter.language);
    fill(singer, opt("", "All singers") + filters.singers.map((x) => opt(x.key, `${x.name} (${x.count})`)).join(""), filter.singer);
  };
}
const noneInFilter = (filter, filters) => `No ${esc(filterName(filter, filters).replace(/^Songs/, "songs"))} are ready. <button data-act="allSongs">Show all songs</button>`;

const nothingFound = (query) => `No song found for “<span dir="auto">${esc(query.trim())}</span>”. Try part of the title, the singer, or words from the lyrics.`;
const foundLine = (line) => (line ? `<div class="found small" dir="auto">“${esc(line)}”</div>` : "");

// The picture in front of a song's name, as on the TV.
const songPic = (s) => `<span class="song-pic" style="${artStyle(s)}">${icon(s.has_video ? "video" : "note")}${artImg(s)}</span>`;

// ---------- library ----------
const STEP_LABEL = { download: "Download", extract: "Read", separate: "Split vocals", transcribe: "Transcribe", correct: "Check words", align: "Time words" };

const warnCount = (s) => `${s.notices.length} warning${s.notices.length === 1 ? "" : "s"}`;

// Warnings (fallbacks, passages that could not be heard...) are behind the icon next to the
// song's name, for whoever looks after the songs (computer, phone). Not on the player, where
// nothing may cover the stage, and not on the TV, which is for people who just want to sing.
// How often a song was sung, and when last (the server counts: see PLAY_COUNTS_AFTER).
const AGO = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
function whenAgo(at) {
  const days = (Date.now() / 1000 - at) / 86400;
  if (days < 1) return "today";
  if (days < 7) return AGO.format(-Math.round(days), "day");
  if (days < 60) return AGO.format(-Math.round(days / 7), "week");
  return AGO.format(-Math.round(days / 30), "month");
}
function playsText(s) {
  if (s.plays == null) return "";  // the web player, or an older server: not counted
  if (!s.plays) return "Never played";
  return `${s.plays} ${s.plays === 1 ? "play" : "plays"}, last ${whenAgo(s.last_played)}`;
}

function songRow(s, warningsOpen = false, last = false, line = null, artistView = false) {
  const steps = (s.steps || []).filter((st) => !(st.name === "download" && !s.source_url)).map((st) =>
    `<span class="step ${st.status}" title="${esc(st.error || st.detail?.reason || "")}">${STEP_LABEL[st.name]}</span>`).join("");
  const playable = s.status === "ready";
  const track = artistView && playable;
  const meta = [!track && s.artist, s.duration ? fmt(s.duration) : "", s.has_video ? "Video" : "", playable ? playsText(s) : ""].filter(Boolean).map(esc).join(" · ");
  const warning = s.notices.length ? `<button class="warn-btn" data-act="warnings" aria-expanded="${warningsOpen}" aria-label="${warnCount(s)} about this song" title="${warnCount(s)}: click to read">${icon("warn")}</button>` : "";
  const notices = `<div class="warnings" ${warningsOpen ? "" : "hidden"}>${s.notices.map((n) => `<div class="notice" dir="auto">${esc(n)}</div>`).join("")}</div>`;
  const attrs = `data-id="${s.id}" data-title="${esc(s.title)}" data-artist="${esc(s.artist || "")}"`;
  const toList = playable ? `<button class="icon-btn" data-act="playlist" title="Add to a playlist" aria-label="Add to a playlist">${icon("add")}</button>` : "";
  if (track) return `<div class="song artist-track${last ? " last" : ""}" ${attrs}>
    <div class="track-main">
      <a class="song-hit" href="#/play/${s.id}" aria-label="Play ${esc(s.title)}"><span class="track-play">${icon("play")}</span></a>
      <div class="info">
        <div class="title-line"><div class="title" dir="auto">${esc(s.title)}</div>${warning}</div>
        <div class="track-meta">${meta}</div>${foundLine(line)}
      </div>
      <div class="song-acts">
        ${TV_BUTTONS ? `<button class="icon-btn tv-only" data-act="tv" title="Play on TV" aria-label="Play on TV">${icon("cast")}</button>` : ""}
        ${toList}
        <button class="icon-btn" data-act="more" aria-haspopup="dialog" aria-label="More options for ${esc(s.title)}" title="More options">${icon("more")}</button>
      </div>
    </div>${notices}
  </div>`;
  const info = `${songPic(s)}
    <div class="info">
      <div class="title-line"><div class="title" dir="auto">${esc(s.title)}</div>${warning}</div>
      <div class="muted small" dir="auto">${meta}</div>
      ${foundLine(line)}
      ${s.steps ? `<div class="steps">${steps}</div>` : ""}
      ${s.error ? `<div class="notice err">${esc(s.error)}</div>` : ""}
      ${notices}
    </div>`;
  return `<div class="song${last ? " last" : ""}" ${attrs}>
    ${playable ? `<a class="song-hit" href="#/play/${s.id}">${info}</a>` : `<div class="song-hit">${info}</div>`}
    <div class="song-acts">
      ${WEB ? `${toList}<a class="btn icon-btn primary" href="#/play/${s.id}">▶ Sing</a>`
        : `${!playable ? `<span class="badge ${s.status}">${esc(s.status)}</span>` : ""}
           ${toList}${playable ? `<a class="btn icon-btn primary" href="#/play/${s.id}" title="Sing on this device">▶ Sing</a>`
             : `<button class="icon-btn" data-act="process" ${["queued", "processing"].includes(s.status) ? "disabled" : ""}>Process</button>`}
           ${playable && !BIG_SCREEN ? `<button class="icon-btn tv-only" data-act="tv" title="Play on the TV" aria-label="Play on the TV">📺</button>` : ""}
           <a class="btn icon-btn" href="#/edit/${s.id}" title="Edit title, singer and lyrics" aria-label="Edit title, singer and lyrics">✎</a>
           <button class="icon-btn danger" data-act="delete" title="Remove" aria-label="Remove">✕</button>`}
    </div>
  </div>`;
}

// ---------- Spotify-style shared cards, top actions & Add Song drawer ----------
const quickCard = (s) => `<a class="quick-card" href="#/play/${s.id}" data-song-id="${s.id}">
  <span class="quick-art" style="${artStyle(s)}">${icon(s.has_video ? "video" : "note")}${artImg(s)}</span>
  <span class="quick-title" dir="auto">${esc(s.title)}</span>
  ${tvButton(s.id)}
  <span class="quick-play" aria-hidden="true">${icon("play")}</span>
</a>`;

const mediaCard = (s) => `<a class="media-card" href="#/play/${s.id}" data-song-id="${s.id}">
  <span class="media-art" style="${artStyle(s)}">
    ${icon(s.has_video ? "video" : "note")}${artImg(s)}
    ${s.has_video ? `<span class="media-tag">Video</span>` : ""}
    ${s.duration ? `<span class="media-dur">${fmt(s.duration)}</span>` : ""}
    ${tvButton(s.id)}
    <span class="media-fab" aria-hidden="true">${icon("play")}</span>
  </span>
  <span class="media-title" dir="auto">${esc(s.title)}</span>
  <span class="media-sub" dir="auto">${esc(s.artist || (s.has_video ? "Music video" : "Karaoke"))}</span>
</a>`;

function heroCardHtml(s, index, active) {
  const meta = [s.artist, s.duration ? fmt(s.duration) : "", s.has_video ? "Music video" : "Audio karaoke"].filter(Boolean).map(esc).join(" · ");
  return `<div class="hero-card" style="${artStyle(s)}" data-hero-id="${s.id}" ${index === active ? "" : "inert"}>
    <span class="hero-art" style="${artStyle(s)}">${icon(s.has_video ? "video" : "note")}${artImg(s)}</span>
    <div class="hero-body">
      <div class="hero-eyebrow">${icon("star")} ${index ? "Today’s mix" : "Pick of the day"}</div>
      <div class="hero-title" dir="auto">${esc(s.title)}</div>
      <div class="hero-sub" dir="auto">${meta}</div>
      <div class="hero-actions">
        <a class="btn hero-play" href="#/play/${s.id}">▶ Sing now</a>
        ${TV_BUTTONS ? `<button class="hero-ghost tv-only" data-hero-tv="${s.id}">📺 On TV</button>` : ""}
      </div>
    </div>
  </div>`;
}

function dailyPicksHtml(picks, active) {
  return `<div data-home-row="picks" class="hero-carousel" role="region" aria-label="Daily picks" aria-roledescription="carousel">
    ${picks.map((s, i) => heroCardHtml(s, i, active)).join("")}
    ${picks.length > 1 ? `<button class="hero-shuffle" id="heroShuffle" title="Next daily pick" aria-label="Next daily pick">${icon("chevron")}</button>
      <span class="hero-dots" aria-hidden="true">${picks.map((_, i) => `<i class="${i === active ? "on" : ""}"></i>`).join("")}</span>` : ""}
  </div>`;
}

function watchDailyPicks(banner, index, onChange) {
  const cards = [...banner.querySelectorAll(".hero-card")];
  if (cards.length < 2) return () => {};
  const dots = banner.querySelectorAll(".hero-dots i");
  const next = banner.querySelector("#heroShuffle");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let timer, finger, blockClick = false, visible = true;
  const wrap = (step) => (index + step + cards.length) % cards.length;
  function schedule() {
    clearTimeout(timer);
    if (finger || !visible || document.hidden || reduced.matches) return;
    timer = setTimeout(() => {
      if (appAway() || document.querySelector("dialog[open]") || banner.querySelector(":focus-visible")
          || (matchMedia("(hover: hover)").matches && banner.matches(":hover"))) schedule();
      else slide(1);
    }, 5000);
  }

  // Only the visible card and its neighbour move. Even with two picks, either side loops.
  const translate = (x) => `translateX(${x}px)`;
  function slide(step, dx = 0, commit = true) {
    const width = banner.clientWidth, incoming = wrap(step);
    const move = (card, from, to) => {
      card.style.removeProperty("transform");
      card.style.removeProperty("visibility");
      if (!reduced.matches) card.animate([
        { transform: translate(from), visibility: "visible" },
        { transform: translate(to), visibility: "visible" },
      ], { duration: 280, easing: "cubic-bezier(.2,.75,.25,1)" });
    };
    move(cards[index], dx, commit ? -step * width : 0);
    move(cards[incoming], dx + step * width, commit ? 0 : step * width);
    if (commit) {
      cards[index].inert = true;
      dots[index].classList.remove("on");
      index = incoming;
      cards[index].inert = false;
      dots[index].classList.add("on");
      onChange(index);
    }
    schedule();
  }

  banner.ondragstart = () => false;
  banner.onpointerdown = (e) => {
    if (!e.isPrimary || e.button !== 0) return;
    clearTimeout(timer);
    blockClick = false;
    finger = { id: e.pointerId, x: e.clientX, y: e.clientY, dx: 0 };
    // Artwork can be replaced as it loads. Capture on a stable element, preserving link taps.
    e.target.closest("a, button, .hero-card, .hero-carousel").setPointerCapture(e.pointerId);
  };
  banner.onpointermove = (e) => {
    if (e.pointerId !== finger?.id) return;
    const dx = e.clientX - finger.x;
    if (!blockClick && Math.abs(dx) <= Math.max(10, Math.abs(e.clientY - finger.y))) return;
    blockClick = true;
    const width = banner.clientWidth;
    finger.dx = Math.max(-width, Math.min(width, dx));
    const step = dx < 0 ? 1 : -1;
    cards.forEach((card, i) => {
      if (i === index) card.style.transform = translate(finger.dx);
      else if (i === wrap(step)) {
        card.style.visibility = "visible";
        card.style.transform = translate(finger.dx + step * width);
      } else card.style.removeProperty("visibility");
    });
  };
  banner.onpointerup = banner.onpointercancel = banner.onlostpointercapture = (e) => {
    if (e.pointerId !== finger?.id) return;
    const { dx } = finger;
    finger = null;
    if (!blockClick) { schedule(); return; }
    slide(dx < 0 ? 1 : -1, dx, e.type === "pointerup" && Math.abs(dx) >= Math.min(55, banner.clientWidth * .12));
  };
  banner.addEventListener("click", (e) => {
    if (!blockClick || !e.detail) return;
    e.preventDefault();
    e.stopPropagation();
  }, true);
  next.onclick = () => slide(1);
  next.onkeydown = (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    slide(e.key === "ArrowLeft" ? -1 : 1);
  };
  cards.forEach((card, i) => {
    card.setAttribute("role", "group");
    card.setAttribute("aria-label", `Pick ${i + 1} of ${cards.length}`);
  });
  const observer = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    schedule();
  });
  observer.observe(banner);
  document.addEventListener("visibilitychange", schedule);
  reduced.addEventListener("change", schedule);
  return () => {
    clearTimeout(timer);
    observer.disconnect();
    document.removeEventListener("visibilitychange", schedule);
    reduced.removeEventListener("change", schedule);
  };
}

function artistCardsHtml(singers, songs, limit = 16) {
  const byName = new Map();
  for (const s of songs) {
    if (s.status !== "ready" || !s.artist) continue;
    const k = s.artist.trim().toLowerCase();
    if (!byName.has(k) || s.has_video) byName.set(k, s);
  }
  const ranked = [...singers].sort((a, b) => b.count - a.count || a.name.localeCompare(b.name)).slice(0, limit);
  return ranked.map((ar) => {
    const sample = byName.get(ar.name.trim().toLowerCase());
    const initial = esc((ar.name.trim()[0] || "♪").toUpperCase());
    const style = sample ? artStyle(sample) : artStyle({ id: ar.key, title: ar.name });
    return `<button class="artist-card" data-artist="${esc(ar.key)}">
      <span class="artist-av" style="${style}">${initial}${ar.picture ? singerImg(ar.picture) : sample ? artImg(sample) : ""}</span>
      <span class="artist-name" dir="auto">${esc(ar.name)}</span>
      <span class="artist-count">${ar.count} ${ar.count === 1 ? "song" : "songs"}</span>
    </button>`;
  }).join("");
}

function shelfHtml(title, bodyHtml, { action = "", id = "" } = {}) {
  if (!bodyHtml) return "";
  return `<section class="shelf"${id ? ` id="${id}"` : ""}>
    <div class="shelf-head"><h2>${esc(title)}</h2>${action}</div>
    <div class="shelf-row">${bodyHtml}</div>
  </section>`;
}

const addDrawerHtml = () => WEB ? `<div id="askBox"></div>` : `
  <div id="connectBox"></div>
  <div class="card add-panel" id="addPanel" hidden>
    <form class="linkbar" id="linkForm">
      <input type="url" id="link" placeholder="Paste a YouTube link" title="A song or a playlist link" inputmode="url" autocomplete="off" required>
      <button class="primary" id="linkBtn">Make karaoke</button>
    </form>
    <label class="drop" id="drop">
      <input type="file" id="file" multiple accept="audio/*,video/*,.mp3,.m4a,.mp4,.webm,.mkv,.wav,.flac,.ogg,.opus" hidden>
      <span class="drop-main">${icon("plus")} <strong>${PHONE_APP ? "Choose audio or video files" : "Drop or choose audio / video files"}</strong></span>
      <span class="drop-sub">Lyrics are transcribed automatically (or add a matching .txt/.lrc in inbox).</span>
    </label>
    <div id="uploadStatus" class="muted small"></div>
  </div>`;

async function toggleConnectCard() {
  const box = document.getElementById("connectBox");
  if (!box) return;
  if (box.innerHTML) { box.innerHTML = ""; return; }
  try {
    const c = await api("/api/connect");
    const labelHost = (u) => {
      const h = new URL(u).hostname;
      const m = /^100\.(\d+)\.\d+\.\d+$/.exec(h);
      const vpn = m && +m[1] >= 64 && +m[1] <= 127;
      return vpn ? `${h} (Tailscale)` : h;
    };
    box.innerHTML = c.urls.length ? `<div class="card row" style="margin:10px 0 12px">
      <div class="qr">${c.qrs[0]}</div>
      <div class="qr-text"><strong>Scan with your phone's camera</strong> (same Wi-Fi or Tailscale).<br>
      Or open: <code id="qrUrl">${esc(c.urls[0])}</code><br>
      ${c.urls.length > 1 ? `<span class="small">This computer is on ${c.urls.length} networks. Pick an address for home Wi-Fi or Tailscale:
        ${c.urls.map((u, i) => `<button class="qr-pick" data-i="${i}" aria-pressed="${!i}">${esc(labelHost(u))}</button>`).join(" ")}</span><br>` : ""}
      <span class="muted small">On the phone you can upload songs, sing on the phone itself, or open <b>Remote</b> to control the player on this computer or the TV.</span><br>
      ${c.tv.announced ? `<span class="small">📺 TV & phone app: open <b>Karaoke</b> on Wi-Fi to connect automatically. Once connected, it remembers both home Wi-Fi and Tailscale.</span>`
        : `<span class="notice small">📺 The TV app can't find this server by itself (${esc(c.tv.error)}). On the TV, choose <b>Enter the address</b> and type ${esc(c.urls[0])}</span>`}</div></div>`
      : `<div class="notice">Could not find this computer's Wi-Fi address. Check that you are connected to Wi-Fi.</div>`;
    const picks = box.querySelectorAll(".qr-pick");
    picks.forEach((b) => (b.onclick = () => {
      box.querySelector(".qr").innerHTML = c.qrs[b.dataset.i];
      document.getElementById("qrUrl").textContent = c.urls[b.dataset.i];
      picks.forEach((p) => p.setAttribute("aria-pressed", p === b));
    }));
  } catch (e) { report(e, "Could not get phone link"); }
}

function mountHeaderTools(onChanged) {
  const host = document.getElementById("topActions");
  if (!host) return { setAddOpen: () => {}, detach: () => {} };
  if (PHONE_LIBRARY) {
    host.innerHTML = `<button id="phoneServer" class="lib-btn" title="Connect to home server">${phoneSource}</button>
      <button id="car" class="lib-btn" title="Songs for the car and web player address">${icon("car")} Car</button>`;
    host.querySelector("#phoneServer").onclick = () => window.KaraokeTV.phoneServer();
    host.querySelector("#car").onclick = () => window.KaraokeTV.carSongs("");
    window.addEventListener("libraryupdated", onChanged);
    return { setAddOpen: () => {}, detach: () => window.removeEventListener("libraryupdated", onChanged) };
  }
  if (WEB) {
    host.innerHTML = `<button id="ask" class="lib-btn primary" hidden>🎵 Request</button>`;
    askForSongs();
    return { setAddOpen: () => {}, detach: () => {} };
  }
  host.innerHTML = `
    <button id="addToggle" class="lib-btn primary" aria-expanded="false" aria-controls="addPanel">${icon("plus")} Add</button>
    ${PHONE_APP && window.KaraokeTV.carSongs ? `<button id="car" class="lib-btn" title="Songs for the car">${icon("car")} Car</button>`
      : !PHONE_APP ? `<button id="connect" class="lib-btn" title="Connect a phone or TV">📱 Phone</button>` : ""}`;
  const addPanel = document.getElementById("addPanel");
  const addToggle = document.getElementById("addToggle");
  const setAddOpen = (open) => {
    if (!addPanel || !addToggle) return;
    addPanel.hidden = !open;
    addToggle.setAttribute("aria-expanded", String(open));
    addToggle.classList.toggle("open", open);
    if (open) document.getElementById("link")?.focus();
  };
  if (addToggle) addToggle.onclick = () => setAddOpen(addPanel.hidden);
  const car = document.getElementById("car");
  if (car) car.onclick = async () => {
    let url = "";
    try { url = (await api("/api/web")).url; } catch (e) { report(e, "Could not get the web player's address; the phone asks for it"); }
    window.KaraokeTV.carSongs(url || "");
  };
  const connectBtn = document.getElementById("connect");
  if (connectBtn) connectBtn.onclick = toggleConnectCard;
  const linkForm = document.getElementById("linkForm");
  if (linkForm) linkForm.onsubmit = async (ev) => {
    ev.preventDefault();
    const field = document.getElementById("link"), btn = document.getElementById("linkBtn");
    btn.disabled = true; btn.textContent = "Reading link…";
    try {
      if (await addLink(field.value)) field.value = "";
    } finally {
      btn.disabled = false; btn.textContent = "Make karaoke";
      onChanged?.();
    }
  };
  const input = document.getElementById("file"), drop = document.getElementById("drop");
  const upload = async (files) => {
    if (!files.length) return;
    const status = document.getElementById("uploadStatus");
    for (const f of files) {
      if (status) status.textContent = `Uploading ${f.name}…`;
      const fd = new FormData();
      fd.append("files", f);
      try {
        const res = await api("/api/upload", { method: "POST", body: fd });
        toast(`Added ${f.name}`, "ok");
        openWhenReady(res.songs);
      } catch (e) { report(e, `Upload of ${f.name} failed`); }
    }
    if (status) status.textContent = "";
    onChanged?.();
  };
  if (input && drop) {
    input.onchange = () => upload([...input.files]);
    drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", (e) => {
      e.preventDefault(); drop.classList.remove("over"); upload([...e.dataTransfer.files]);
    });
  }
  const onDragFiles = (e) => {
    if (addPanel?.hidden && [...(e.dataTransfer?.types || [])].includes("Files")) setAddOpen(true);
  };
  window.addEventListener("dragenter", onDragFiles);
  window.karaokeBack = () => {
    if (addPanel && !addPanel.hidden) { setAddOpen(false); return true; }
    return false;
  };
  return { setAddOpen, detach: () => window.removeEventListener("dragenter", onDragFiles) };
}

function wireSongListActions(container, warningsOpen, onRefresh) {
  container.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-act]");
    if (!btn) return;
    ev.preventDefault();
    ev.stopPropagation();
    const row = btn.closest(".song");
    if (!row) return;
    const id = row.dataset.id;
    if (btn.dataset.act === "more") { songMenu(id); return; }
    if (btn.dataset.act === "tv") { playOnScreen(id); return; }
    if (btn.dataset.act === "playlist") { addToPlaylist({ id, title: row.dataset.title, artist: row.dataset.artist }); return; }
    if (btn.dataset.act === "warnings") {
      const open = !warningsOpen.has(id);
      if (open) warningsOpen.add(id); else warningsOpen.delete(id);
      btn.setAttribute("aria-expanded", open);
      row.querySelector(".warnings").hidden = !open;
      return;
    }
    try {
      if (btn.dataset.act === "process") {
        await api(`/api/songs/${id}/process`, { json: { from_step: "extract" } });
        toast("Processing started");
      } else if (btn.dataset.act === "delete") {
        if (!confirm("Remove this song from the library? (Your original file in the inbox is kept.)")) return;
        const res = await api(`/api/songs/${id}`, { method: "DELETE" });
        if (res.warning) toast(res.warning, "err");
        forgetInPlaylists(id);
      }
      onRefresh();
    } catch (e) { report(e, "Action failed"); }
  });
}

// ---------- playlists ----------
// Each one is { id, name, songs: [{ id, title, artist }] }. A song's title and singer are kept with
// it, so one that isn't here (any more) still shows, as not available.
// Pages from the Karaoke server (the computer, the phone app, the TV): the server keeps them, so
// every device has the same ones. This device keeps a copy, so they show at once and while the
// server can't be reached; what changed meanwhile is sent once it can be. The web player (WEB):
// kept in this browser only.
const PL_SHARED = !WEB;
function playlistsGet() {
  try {
    const list = JSON.parse(localStorageGet("playlists", "[]"));
    return Array.isArray(list) ? list.filter((p) => p && typeof p.id === "string" && Array.isArray(p.songs)) : [];
  } catch (e) { console.warn("[karaoke] playlists unreadable", e); return []; }
}
function playlistsSave(list) {
  try {
    localStorage.setItem("karaoke.playlists", JSON.stringify(list));
    if (PHONE_APP && !WEB) window.KaraokeTV.carPlaylists?.(JSON.stringify(list.map((p) =>
      ({ id: p.id, name: p.name, songs: p.songs.map((s) => s.id) }))));
  }
  catch (e) { report(e, "Could not save the playlists on this device"); }
}
// Changed here and not sent to the server yet: { id: number of changes }, and the deleted ids.
const plJson = (k, dflt) => { try { return JSON.parse(localStorageGet(k, "")) || dflt; } catch { return dflt; } };
const plUnsent = () => plJson("playlistsUnsent", {});
const plDeleted = () => plJson("playlistsDeleted", []);
function playlistChanged(id) {
  if (!PL_SHARED) return;
  const unsent = plUnsent();
  unsent[id] = (unsent[id] || 0) + 1;
  localStorageSet("playlistsUnsent", JSON.stringify(unsent));
  playlistsSend();
}
function playlistNew(name, songs = []) {
  const list = playlistsGet();
  const p = { id: Math.random().toString(36).slice(2, 10).padEnd(8, "0"), name: name.trim().slice(0, 60) || `Playlist ${list.length + 1}`, songs };
  playlistsSave([...list, p]);
  playlistChanged(p.id);
  return p;
}
function playlistUpdate(id, change) {
  const list = playlistsGet(), p = list.find((x) => x.id === id);
  if (!p) return null;
  change(p);
  playlistsSave(list);
  playlistChanged(id);
  return p;
}
// A song deleted from the library: out of every playlist too, so none keeps a song that isn't there.
function forgetInPlaylists(songId) {
  for (const list of playlistsGet()) {
    if (list.songs.some((x) => x.id === songId)) playlistUpdate(list.id, (x) => { x.songs = x.songs.filter((r) => r.id !== songId); });
  }
}
function playlistDelete(id) {
  playlistsSave(playlistsGet().filter((x) => x.id !== id));
  if (!PL_SHARED) return;
  localStorageSet("playlistsDeleted", JSON.stringify([...new Set([...plDeleted(), id])]));
  playlistsSend();
}
// Sends what changed here, one change after another. Fails quietly: sent with the next change
// or the next playlistsSync.
let plSending = Promise.resolve();
function playlistsSend() {
  plSending = plSending.then(async () => {
    for (const id of plDeleted()) {
      await api(`/api/playlists/${id}`, { method: "DELETE" });
      localStorageSet("playlistsDeleted", JSON.stringify(plDeleted().filter((x) => x !== id)));
    }
    for (const [id, n] of Object.entries(plUnsent())) {
      const p = playlistsGet().find((x) => x.id === id);
      if (p) {
        const r = await api(`/api/playlists/${id}`, { method: "PUT", json: { name: p.name, songs: p.songs } });
        if (r.deleted) playlistsSave(playlistsGet().filter((x) => x.id !== id));  // deleted on another device
      }
      const unsent = plUnsent();
      if (unsent[id] === n) { delete unsent[id]; localStorageSet("playlistsUnsent", JSON.stringify(unsent)); }  // else changed again meanwhile
    }
  }).catch((e) => console.warn("[karaoke] playlists not sent to the server yet", e));
  return plSending;
}
// The server's playlists, with what changed here and isn't sent yet. Without the server: this
// device's copy.
async function playlistsSync() {
  if (!PL_SHARED) return playlistsGet();
  if (localStorageGet("playlistsShared", "") !== "1") {  // made here before the server kept them
    const unsent = plUnsent();
    for (const p of playlistsGet()) unsent[p.id] = (unsent[p.id] || 0) + 1;
    localStorageSet("playlistsUnsent", JSON.stringify(unsent));
    localStorageSet("playlistsShared", "1");
  }
  await playlistsSend();
  try {
    const { playlists, deleted } = await api("/api/playlists");
    const unsent = plUnsent(), gone = new Set(deleted);
    const mine = playlistsGet().filter((p) => unsent[p.id] && !gone.has(p.id));
    const merged = playlists.map((p) => mine.find((x) => x.id === p.id) || p);
    playlistsSave([...merged, ...mine.filter((p) => !merged.some((x) => x.id === p.id))]);
  } catch (e) { console.warn("[karaoke] playlists: this device's copy, the server can't be reached", e); }
  return playlistsGet();
}
const PL_WHERE = PL_SHARED ? "on all your devices that use this Karaoke server" : "in this browser only";
const songRef = (s) => ({ id: s.id, title: s.title || "", artist: s.artist || "" });

// "Add to playlist" (＋ next to a song, and in the player): tick the playlists it is in.
function addToPlaylist(song) {
  document.querySelector("dialog.pl-dialog")?.remove();
  const dlg = document.createElement("dialog");
  dlg.className = "pl-dialog";
  const draw = () => {
    const lists = playlistsGet();
    dlg.innerHTML = `<form method="dialog">
      <h3>Add to playlist</h3>
      <div class="muted small pl-song" dir="auto">${esc(song.title)}${song.artist ? ` · ${esc(song.artist)}` : ""}</div>
      <div class="pl-choices">${lists.map((p) => `<label class="pl-choice">
          <input type="checkbox" data-pl="${p.id}" ${p.songs.some((x) => x.id === song.id) ? "checked" : ""}>
          <span class="pl-name" dir="auto">${esc(p.name)}</span><span class="muted small">${p.songs.length}</span></label>`).join("")
        || `<div class="muted small">No playlists yet: name your first one.</div>`}</div>
      <div class="pl-new"><input id="plName" maxlength="60" placeholder="New playlist" autocomplete="off" dir="auto">
        <button type="button" class="primary" id="plCreate">Create</button></div>
      <div class="pl-foot"><span class="muted small">${PL_SHARED ? "The same on all your devices." : "Kept in this browser only."}</span><button value="done">Done</button></div>
    </form>`;
  };
  draw();
  playlistsSync().then(() => {  // the server's, unless a name is being typed
    const name = dlg.querySelector("#plName");
    if (dlg.isConnected && !name.value && document.activeElement !== name) draw();
  });
  dlg.addEventListener("change", (ev) => {
    const box = ev.target.closest("[data-pl]");
    if (!box) return;
    playlistUpdate(box.dataset.pl, (p) => {
      p.songs = p.songs.filter((x) => x.id !== song.id);
      if (box.checked) p.songs.push(songRef(song));
    });
  });
  const create = () => {
    const name = dlg.querySelector("#plName").value;
    const p = playlistNew(name, [songRef(song)]);
    toast(`Added to “${p.name}”.`);
    draw();
  };
  dlg.addEventListener("click", (ev) => { if (ev.target.id === "plCreate") create(); });
  dlg.addEventListener("keydown", (ev) => {
    ev.stopPropagation();  // the player's keys (space: play) are not for this box
    if (ev.key === "Enter" && ev.target.id === "plName") { ev.preventDefault(); create(); }
  });
  dlg.addEventListener("close", () => dlg.remove());
  dlg.addEventListener("click", (ev) => { if (ev.target === dlg) dlg.close(); });  // outside the box
  document.body.append(dlg);
  dlg.showModal();
}

// A song touched and held (or right-clicked): sing it, on the TV, add it to a playlist, delete it.
// The TV's home screen has its own (OK held: tv-app TvHome / QuickMenu, or karaokeHome below).
async function songMenu(id, shelf) {
  let song;
  try { song = (await api("/api/songs")).songs.find((s) => s.id === id); } catch (e) { report(e, "Could not open the song"); return; }
  if (!song) return;
  const ready = song.status === "ready";
  document.querySelector("dialog.pl-dialog")?.remove();
  const dlg = document.createElement("dialog");
  dlg.className = "pl-dialog song-menu";
  const head = `<h3 dir="auto">${esc(song.title)}</h3>
    <div class="muted small pl-song" dir="auto">${[song.artist, song.duration ? fmt(song.duration) : "", ready ? "" : song.status].filter(Boolean).map(esc).join(" · ")}</div>`;
  const choices = () => `<form method="dialog">${head}
    <div class="pl-remove">
      ${ready ? `<button value="play" class="primary">${icon("play")} Sing ${PHONE_APP ? "on this phone" : "here"}</button>` : ""}
      ${ready && !WEB && !TV ? `<button value="tv">${icon("cast")} Play on TV</button>` : ""}
      ${ready ? `<button value="playlist">${icon("playlist")}<strong>Add to playlist<span>${playlistsGet().filter((p) => p.songs.some((x) => x.id === id)).map((p) => esc(p.name)).join(", ") || "Or a new one"}</span></strong></button>` : ""}
      ${ready && !TV ? `<button value="share">${icon("share")} Share</button>` : ""}
      ${WEB ? "" : `<button value="edit">${icon("edit")} Edit song and lyrics</button>
        <button value="ask" class="danger">${icon("trash")} Delete from the library</button>`}
    </div>
    <div class="pl-foot"><span></span><button value="">Cancel</button></div></form>`;
  const ask = () => `<form method="dialog">${head}
    <div class="pl-remove">
      <button value="delete" class="danger">Delete “${esc(song.title)}”<span>Gone from Karaoke on every device and from every playlist. Your original file in the inbox is kept.</span></button>
    </div>
    <div class="pl-foot"><span></span><button value="back">Cancel</button></div></form>`;
  dlg.innerHTML = choices();
  dlg.addEventListener("click", (ev) => { if (ev.target === dlg) dlg.close(); });  // outside the box
  dlg.addEventListener("submit", (ev) => {
    const value = ev.submitter?.value;
    if (value !== "ask" && value !== "back") return;
    ev.preventDefault();  // the same box, a step on
    dlg.innerHTML = value === "ask" ? ask() : choices();
    dlg.querySelector(value === "ask" ? "[value=back]" : "[value=ask]")?.focus();
  });
  dlg.addEventListener("close", async () => {
    dlg.remove();
    const value = dlg.returnValue;
    if (value === "play") {
      if (!TV && !PHONE_APP) getWebAudioBridge().ctx.resume().catch(() => {});  // the tap lets it play sound
      if (activePlayer?.id !== id) {
        if (shelf) keepPlayOrder(shelf.songs, shelf.playlist); else playFromList();
      }
      playSong(id);
    } else if (value === "tv") playOnScreen(id, { tvOnly: true, shelf });
    else if (value === "edit") location.hash = `#/edit/${id}`;
    else if (value === "playlist") addToPlaylist(song);
    else if (value === "share") shareSong(song);
    else if (value === "delete") {
      if (!await deleteFromLibrary(song)) return;
      // Off this page at once (its next refresh agrees).
      document.querySelectorAll(`[data-song-id="${CSS.escape(id)}"], .song[data-id="${CSS.escape(id)}"], .song-hit[href="#/play/${CSS.escape(id)}"]`)
        .forEach((el) => (el.closest(".song") || el).remove());
    }
  });
  document.body.append(dlg);
  dlg.showModal();
}
// Share a song: its page on the web player, which opens for anyone (the home server's address
// works only at home). The phone's own share sheet, or a box with the usual choices.
async function songShareUrl(song) {
  let site = PHONE_LIBRARY ? window.KaraokeTV.webSite?.() : WEB ? location.origin : "";
  if (!WEB) {
    const web = await api("/api/web");
    site = web.url;
    if (site && web.finished && song.created_at > web.finished) {
      toast(web.auto ? "This song is still on its way to the website. The link works in a few minutes."
        : "This song isn't on the website yet. Publish it in Settings → Web player.", "err");
    }
  }
  if (!site) throw new Error("the web player's address isn't set (Settings → Web player)");
  return `${site.replace(/\/+$/, "")}/#/play/${encodeURIComponent(song.id)}`;
}
async function shareSong(song) {
  try {
    const url = await songShareUrl(song);
    const title = [song.title, song.artist].filter(Boolean).join(" – ");
    if (PHONE_APP && window.KaraokeTV.share) { window.KaraokeTV.share(title, `${title}\n${url}`); return; }
    if (navigator.share && matchMedia("(hover: none)").matches) {
      try { await navigator.share({ title, text: title, url }); return; } catch (e) {
        if (e.name === "AbortError") return;  // closed without choosing
        console.warn("[karaoke] share sheet unavailable, showing Karaoke's own choices", { fallback: true }, e);
      }
    }
    shareBox(title, url);
  } catch (e) { report(e, "Could not share the song"); }
}
function shareBox(title, url) {
  const text = encodeURIComponent(`${title}\n${url}`);
  const places = {
    whatsapp: ["chat", "WhatsApp", `https://wa.me/?text=${text}`],
    telegram: ["send", "Telegram", `https://t.me/share/url?url=${encodeURIComponent(url)}&text=${encodeURIComponent(title)}`],
    sms: ["sms", "Text message", `sms:?&body=${text}`],
    email: ["mail", "Email", `mailto:?subject=${encodeURIComponent(title)}&body=${text}`],
  };
  document.querySelector("dialog.pl-dialog")?.remove();
  const dlg = document.createElement("dialog");
  dlg.className = "pl-dialog song-menu";
  dlg.innerHTML = `<form method="dialog"><h3>Share</h3><div class="muted small pl-song" dir="auto">${esc(title)}</div>
    <input class="share-link" readonly aria-label="Link to the song" value="${esc(url)}">
    <div class="pl-remove">
      <button value="copy" class="primary" autofocus>${icon("link")} Copy link</button>
      ${Object.entries(places).map(([id, [pic, name]]) => `<button value="${id}">${icon(pic)} ${name}</button>`).join("")}
    </div>
    <div class="pl-foot"><span></span><button value="">Cancel</button></div></form>`;
  dlg.addEventListener("click", (ev) => { if (ev.target === dlg) dlg.close(); });  // outside the box
  dlg.addEventListener("submit", async (ev) => {
    const value = ev.submitter?.value;
    if (value !== "copy") {
      const link = places[value]?.[2];
      if (link?.startsWith("https:")) window.open(link, "_blank", "noopener");
      else if (link) location.href = link;
      return;
    }
    ev.preventDefault();  // open until the link is copied
    const field = dlg.querySelector(".share-link");
    try {
      // Works on the home server's plain http pages too, which have no clipboard API.
      field.focus();  // Safari copies only from the focused field
      field.select();
      if (!document.execCommand("copy")) {
        if (!navigator.clipboard) throw new Error("the browser refused");
        await navigator.clipboard.writeText(url);
      }
      dlg.close();
      toast("Link copied");
    } catch (e) { field.select(); report(e, "Could not copy; the link is selected, copy it from there"); }
  });
  dlg.addEventListener("close", () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
}
async function deleteFromLibrary(song) {
  try {
    const res = await api(`/api/songs/${song.id}`, { method: "DELETE" });
    if (res.warning) toast(res.warning, "err");
    else toast(`“${song.title}” was deleted from the library.`);
    forgetInPlaylists(song.id);
    if (activePlayer?.id === song.id) closeActivePlayer();
    return true;
  } catch (e) { report(e, "Could not delete the song"); return false; }
}
// Touch and hold, on a phone; right-click, with a mouse. Not on the TV: its remote has no touch.
function watchSongHolds() {
  if (TV) return;
  const HOLD_MS = 500;
  const idOf = (target) => {
    const el = target?.closest?.("[data-song-id], .song[data-id], [data-hero-id], a[href^='#/play/']");
    if (!el || el.closest("dialog, .stage, .player, .mini-player")) return null;
    return el.dataset.songId || el.dataset.id || el.dataset.heroId || el.getAttribute("href")?.slice("#/play/".length) || null;
  };
  let timer = 0, from = null, held = false;
  const cancel = () => { clearTimeout(timer); timer = 0; };
  const open = (id, target) => { held = true; navigator.vibrate?.(12); songMenu(id, homeShelf(target)); };
  document.addEventListener("pointerdown", (ev) => {
    held = false;
    cancel();
    if (ev.pointerType === "mouse") return;  // a mouse right-clicks
    const id = idOf(ev.target);
    if (!id) return;
    from = [ev.clientX, ev.clientY];
    timer = setTimeout(() => { timer = 0; open(id, ev.target); }, HOLD_MS);
  }, { passive: true });
  document.addEventListener("pointermove", (ev) => {
    if (timer && Math.hypot(ev.clientX - from[0], ev.clientY - from[1]) > 10) cancel();  // scrolling
  }, { passive: true });
  document.addEventListener("pointerup", cancel, { passive: true });
  document.addEventListener("pointercancel", cancel, { passive: true });
  // The browser's own long press (link menu, text selection): this menu instead.
  document.addEventListener("contextmenu", (ev) => {
    const id = idOf(ev.target);
    if (!id) return;
    ev.preventDefault();
    const touch = timer !== 0;
    cancel();
    if (held) return;
    if (touch) open(id, ev.target); else songMenu(id, homeShelf(ev.target));
  });
  // Letting go after a hold is not a tap: on the song, or on the menu that opened under the finger.
  document.addEventListener("click", (ev) => {
    if (!held) return;
    held = false;
    ev.preventDefault();
    ev.stopPropagation();
  }, true);
}

// A playlist's songs as this server (or the web player) has them; missing ones: { gone: true }.
async function playlistSongs(p) {
  const { songs } = await api("/api/songs");
  const byId = new Map(songs.map((s) => [s.id, s]));
  return p.songs.map((ref) => {
    const s = byId.get(ref.id);
    return s && s.status === "ready" ? s : { ...ref, notices: [], gone: true };
  });
}
// Play the playlist from its first song (or shuffled): autoplay goes on down the playlist.
function playPlaylist(songs, shuffle = false, playlist = null) {
  const ready = songs.filter((s) => !s.gone);
  if (!ready.length) { toast("None of this playlist's songs can play here.", "err"); return; }
  const order = shuffle ? ready.map((s) => [Math.random(), s]).sort((a, b) => a[0] - b[0]).map((x) => x[1]) : ready;
  keepPlayOrder(order, shuffle ? null : playlist);
  if (!TV && !PHONE_APP) getWebAudioBridge().ctx.resume().catch(() => {});  // the tap lets it play sound
  playSong(order[0].id);
}
const playlistLength = (songs) => fmt(songs.reduce((t, s) => t + (s.gone ? 0 : s.duration || 0), 0));

// Home's mixes and the radio. Android Auto has its own layout in Settings.
const mixesHtml = () => `<div class="home-mixes" role="group" aria-label="Quick play">${[
  ["radio", esc(settingsCache?.values.radio_name || RADIO_DEFAULTS.radio_name), "Songs without end, with a presenter between them"],
  ["dj", "DJ Mix", "Songs in the mood of the one playing"], ["surprise", "Surprise me", "Songs you haven't sung lately"],
  ["shuffle", "Shuffle all", "All the songs, shuffled"], ["singers", "Pick a singer", "All the singers"],
].map(([id, name, hint]) => `<button class="mix-tile ${id}" data-mix="${id}" title="${hint}"><i>${icon({ surprise: "sparkle", singers: "mic" }[id] || id)}</i><span>${name}</span></button>`).join("")}</div>`;
let mixing = false, radioSchedule = null, radioFades = null, radioContact = null;
const segmentHistory = () => localStorageGet("radioSegments", "").split(",").filter(Boolean);
function rememberSegment(segments, used) {
  const heard = new Set([...segmentHistory(), used.what + used.id]);
  localStorageSet("radioSegments", segments.map(x => x.what + x.id).filter(key => heard.has(key)).join(","));
}
function scheduledSongs(slot, songs) {
  if (!slot) return songs;
  const pool = radioPool(slot, songs), all = radioPool(slot, songs, true);
  if (pool.length < 2 && pool.length < all.length) {
    console.warn("[karaoke] too few scheduled songs, using the selection", { fallback: true, part: slot.part });
    toast("Too few songs for this time of day. Mixing your whole selection.", "err");
  }
  return all;
}

function recordingId(slot, id) { return slot?.copies?.[id] || id; }
// Every song gets its turn: those not heard lately on any screen in random order (this time of
// day's first), then the rest, the longest ago first. No song is favored for its mood or singer.
function stationQueue(slot, seed, pool, options) {
  if (!slot) return djQueue(seed, pool, options);
  const key = song => recordingId(slot, song.id);
  const own = [...new Set(options.recent.map(id => recordingId(slot, id)))].slice(0, slot.repeatGap ?? 0);
  const heard = new Map([...new Set([...own, ...(slot.heard || [])])].map((id, i) => [id, i]));
  const now = new Set(slot.ids);
  const next = seed ? pool.filter(song => key(song) !== key(seed)) : pool;
  const fresh = next.filter(song => !heard.has(key(song)));
  const queue = seed ? [seed] : [];
  for (const part of [fresh.filter(song => now.has(key(song))), fresh.filter(song => !now.has(key(song)))])
    queue.push(...shuffleQueue(part, Math.random, options.artistGap, queue));
  const again = next.filter(song => heard.has(key(song))).sort((a, b) => heard.get(key(b)) - heard.get(key(a)));
  return [...queue.slice(seed ? 1 : 0), ...again];
}
function radioMembers(slot) {
  return slot && JSON.stringify([slot.ids, slot.copies, slot.repeatGap]);
}

// A long session can cross a programme boundary. Keep the current track and
// the listener's filters, and decide the queue before announcing the next song.
async function tuneRadio(id, radio, cfg) {
  radioSchedule = radio.schedule;
  if (radio.fades) radioFades = radio.fades;
  if ("contact" in radio) radioContact = radio.contact;
  const slot = radioSlot(radio);
  if (!slot) return;
  const members = radioMembers(slot);
  if (sessionGet("radioSlot") === slot.part && sessionGet("radioMembers") === members) return;
  const revision = orderRevision;
  const { songs } = await api("/api/songs");
  if (!radioOn() || revision !== orderRevision) return;
  const selected = sessionGet("radioSelection");
  const selection = selected && new Set(selected.split(","));
  const current = songs.find(s => s.id === id);
  const pool = scheduledSongs(slot, songs.filter(s => s.status === "ready" && (!selection || selection.has(s.id))));
  if (!current || !pool.length) return;
  const queue = stationQueue(slot, current, pool, { recent: recentIds(), artistGap: cfg.dj_artist_gap });
  saveOrder([id, ...queue.map(s => s.id)]);
  sessionSet("radioSlot", slot.part);
  sessionSet("radioMembers", members);
}

async function playMix(kind, songs, all) {
  if (kind === "singers") { location.hash = "#/singers"; return; }
  if (mixing || !songs.length) return;
  mixing = true;
  if (!PHONE_APP && !TV) getWebAudioBridge().ctx.resume().catch(() => {});  // the tap lets it play sound
  try {
    const recent = recentIds();
    if (kind === "surprise" || kind === "shuffle") { startMix(kind === "surprise" ? surpriseQueue(songs, recent) : shuffleQueue(songs)); return; }
    const [{ moods }, { values: cfg }, station] = await Promise.all([
      api("/api/moods"), getSettings(), kind === "radio" ? api("/api/radio") : null,
    ]);
    const slot = station && radioSlot(station);
    const selection = new Set(songs.map(s => s.id));
    const filtered = all.some(s => s.status === "ready" && !selection.has(s.id));
    if (slot) songs = scheduledSongs(slot, songs);
    const onAir = (fresh) => {
      if (kind !== "radio") return;
      radioSchedule = station.schedule;
      radioFades = station.fades || {};
      radioContact = station.contact;
      sessionSet("radio", "0");
      sessionSet("radioOpening", fresh ? "pending" : "joining");
      sessionSet("radioQuiet", null);
      sessionSet("radioStories", null);
      sessionSet("radioSlot", slot?.part || null);
      sessionSet("radioMembers", radioMembers(slot) || null);
      sessionSet("radioGreeted", slot?.part || null);
      sessionSet("radioSelection", filtered ? [...selection].join(",") : null);
      activePlayer?.showRadio();
    };
    const last = [activePlayer?.id, sessionGet("lastSung"), ...recent].find((id) => id && all.some((s) => s.id === id));
    const continuing = activePlayer?.isPlaying() && activePlayer.id === last;
    const options = { moods, recent: slot ? [last, ...recent].filter(Boolean) : recent, variety: cfg.dj_variety, artistGap: cfg.dj_artist_gap };
    const seed = ((!slot || continuing) && all.find(s => s.id === last)) ||
      (slot ? stationQueue(slot, null, songs, options)[0] : songs[Math.floor(Math.random() * songs.length)]);
    if (!slot && !moods[seed.id]) {
      console.warn("[karaoke] DJ Mix without the song's mood", { fallback: true, song: seed.id });
      toast("This song's mood isn't known yet, so DJ Mix goes by language and length.", "err");
    }
    const queue = stationQueue(slot, seed, songs, options);
    if (activePlayer?.id === seed.id && activePlayer.isPlaying()) {  // the song goes on; the mix comes after it
      keepPlayOrder([seed, ...queue]);
      await autoplayOn();
      onAir();
      toast(!queue.length ? "There are no other songs to mix." : `${kind === "radio" ? cfg.radio_name || "Radio" : "DJ Mix"}: “${queue[0].title}” is next.`);
    } else { startMix(!slot && last && queue.length ? queue : [seed, ...queue]); onAir(true); }
  } catch (e) { report(e, "Could not start the mix"); } finally { mixing = false; }
}
function startMix(songs) {
  if (songs.length > 1 && songs[0].id === activePlayer?.id) songs.push(songs.shift());  // another song than now
  autoplayOn().catch((e) => report(e, "Could not turn on Autoplay"));
  playPlaylist(songs);
}
// A mix is more than one song: Autoplay goes on with it, and says so if it was off.
async function autoplayOn() {
  if (localStorageGet("autoplay", (await getSettings()).values.autoplay_next ? "1" : "0") === "1") return;
  if (activePlayer) activePlayer.autoplayOn();
  localStorageSet("autoplay", "1");
  toast("Autoplay on: the next song plays when this one ends.");
}

// Every singer, the most songs first (Home's "Pick a singer").
async function viewSingers() {
  $app.innerHTML = `${addDrawerHtml()}<h1 class="lib-title">Singers <span class="lib-count" id="singerCount"></span></h1>
    <div class="finder">${icon("search", "find-ic")}<input type="search" id="singerFind" placeholder="Search singers…" aria-label="Search singers" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" enterkeyhint="search" dir="auto"></div>
    <div class="artist-grid" id="singers"><div class="muted">Loading…</div></div>`;
  const grid = document.getElementById("singers"), find = document.getElementById("singerFind");
  let songs = [], singers = [], alive = true;
  const draw = () => {
    const found = singers.filter((s) => nameFits(find.value, s.name));
    document.getElementById("singerCount").textContent = found.length || "";
    grid.innerHTML = found.length ? artistCardsHtml(found, songs, found.length) : `<div class="muted">No singer found.</div>`;
  };
  const load = async () => {
    const res = await api("/api/songs");
    if (!alive) return;
    songs = res.songs;
    singers = res.filters.singers;
    draw();
  };
  const tools = mountHeaderTools(() => load().catch((e) => report(e, "Could not load the singers")));
  cleanup = () => { alive = false; tools.detach(); };
  roomForKeyboard(find, grid);
  find.oninput = draw;
  grid.onclick = (ev) => {
    const card = ev.target.closest("[data-artist]");
    if (card) location.hash = `#/library?singer=${encodeURIComponent(card.dataset.artist)}`;
  };
  await load();
}

async function viewPlaylists() {
  const draw = async () => {
    const lists = await playlistsSync();
    let songs = [];
    try { songs = (await api("/api/songs")).songs; } catch (e) { report(e, "Could not load the songs"); }
    const byId = new Map(songs.map((s) => [s.id, s]));
    $app.innerHTML = `
      <div class="lib-bar"><h1 class="lib-title">Playlists <span class="lib-count">${lists.length || ""}</span></h1>
        <span class="spacer"></span><button class="lib-btn primary" id="plNew">${icon("add")} New playlist</button></div>
      <p class="muted small">Your own lists of songs, ${PL_WHERE}.
        Add songs with ${icon("add")} next to a song, or in the player.</p>
      <div class="pl-new" id="plNewBox" hidden><input id="plName" maxlength="60" placeholder="Playlist name" autocomplete="off" dir="auto">
        <button class="primary" id="plCreate">Create</button></div>
      <div class="pl-grid">${lists.map((p) => {
        const first = p.songs.map((r) => byId.get(r.id)).find(Boolean);
        return `<a class="pl-card" href="#/playlist/${p.id}">
          <span class="pl-art" style="${first ? artStyle(first) : artStyle({ id: p.id, title: p.name })}">${icon("playlist")}${first ? artImg(first) : ""}</span>
          <span class="pl-info"><b dir="auto">${esc(p.name)}</b><span class="muted small">${p.songs.length} song${p.songs.length === 1 ? "" : "s"}</span></span>
          <button class="pl-play" data-pl-play="${p.id}" title="Play" aria-label="Play ${esc(p.name)}" ${p.songs.length ? "" : "disabled"}>${icon("play")}</button>
        </a>`;
      }).join("") || `<div class="card muted">No playlists yet. Make one with <b>New playlist</b>, or with ${icon("add")} next to any song.</div>`}</div>`;
    const box = document.getElementById("plNewBox"), name = document.getElementById("plName");
    document.getElementById("plNew").onclick = () => { box.hidden = false; name.focus(); };
    const create = () => { const p = playlistNew(name.value); location.hash = `#/playlist/${p.id}`; };
    document.getElementById("plCreate").onclick = create;
    name.onkeydown = (ev) => { if (ev.key === "Enter") create(); };
    $app.querySelectorAll("[data-pl-play]").forEach((b) => b.onclick = async (ev) => {
      ev.preventDefault(); ev.stopPropagation();
      const p = playlistsGet().find((x) => x.id === b.dataset.plPlay);
      if (p) playPlaylist(p.songs.map((r) => byId.get(r.id)?.status === "ready" ? byId.get(r.id) : { ...r, gone: true }), false, p.id);
    });
  };
  await draw();
}

async function viewPlaylist(id) {
  let p = (await playlistsSync()).find((x) => x.id === id);
  if (!p) { $app.innerHTML = `<div class="notice">This playlist isn't here (it may have been deleted). <a href="#/playlists">All playlists</a></div>`; return; }
  let songs = await playlistSongs(p), renaming = false;
  const draw = () => {
    const ready = songs.filter((s) => !s.gone);
    keepListOrder(ready, p.id);  // a song opened from here: autoplay goes on down the playlist
    $app.innerHTML = `
      <a class="muted small pl-back" href="#/playlists">← Playlists</a>
      <div class="pl-head">
        <span class="pl-art big" style="${ready[0] ? artStyle(ready[0]) : artStyle({ id: p.id, title: p.name })}">${icon("playlist")}${ready[0] ? artImg(ready[0]) : ""}</span>
        <div class="pl-head-info">
          ${renaming ? `<div class="pl-new"><input id="plRename" maxlength="60" value="${esc(p.name)}" dir="auto"><button class="primary" id="plRenameOk">Save</button></div>`
            : `<h1 class="lib-title" dir="auto">${esc(p.name)}</h1>`}
          <div class="muted small">${songs.length} song${songs.length === 1 ? "" : "s"}${ready.length ? ` · ${playlistLength(songs)}` : ""}</div>
          <div class="pl-acts">
            <button class="lib-btn primary" data-pl="play" ${ready.length ? "" : "disabled"}>${icon("play")} Play</button>
            <button class="lib-btn" data-pl="shuffle" ${ready.length > 1 ? "" : "disabled"}>🔀 Shuffle</button>
            <button class="lib-btn" data-pl="rename">✎ Rename</button>
            <button class="lib-btn" data-pl="delete">✕ Delete</button>
          </div>
        </div>
      </div>
      <div class="songs">${songs.map((s, i) => `<div class="song pl-row${s.gone ? " gone" : ""}" data-i="${i}">
          ${s.gone ? `<div class="song-hit">${songPic(s)}<div class="info"><div class="title" dir="auto">${esc(s.title || "A song")}</div>
              <div class="muted small" dir="auto">${esc(s.artist || "")}${s.artist ? " · " : ""}not available here</div></div></div>`
            : `<a class="song-hit" href="#/play/${s.id}">${songPic(s)}<div class="info"><div class="title" dir="auto">${esc(s.title)}</div>
              <div class="muted small" dir="auto">${[s.artist, s.duration ? fmt(s.duration) : ""].filter(Boolean).map(esc).join(" · ")}</div></div></a>`}
          <div class="song-acts">
            <button class="icon-btn" data-move="-1" ${i ? "" : "disabled"} title="Move up" aria-label="Move up">↑</button>
            <button class="icon-btn" data-move="1" ${i < songs.length - 1 ? "" : "disabled"} title="Move down" aria-label="Move down">↓</button>
            <button class="icon-btn danger" data-remove title="Remove…" aria-label="Remove…">✕</button>
          </div></div>`).join("")
        || `<div class="card muted">No songs yet. Add some with ${icon("add")} next to a song in <a href="#/library">Library</a> or <a href="#/search">Search</a>, or in the player.</div>`}</div>`;
    if (renaming) {
      const input = document.getElementById("plRename");
      input.focus(); input.select();
      const save = () => { p = playlistUpdate(id, (x) => { x.name = input.value.trim().slice(0, 60) || x.name; }) || p; renaming = false; draw(); };
      document.getElementById("plRenameOk").onclick = save;
      input.onkeydown = (ev) => { if (ev.key === "Enter") save(); if (ev.key === "Escape") { renaming = false; draw(); } };
    }
  };
  const save = (change) => { p = playlistUpdate(id, change) || p; };
  $app.onclick = (ev) => {
    const act = ev.target.closest("[data-pl]")?.dataset.pl;
    if (act === "play") playPlaylist(songs, false, p.id);
    else if (act === "shuffle") playPlaylist(songs, true);
    else if (act === "rename") { renaming = true; draw(); }
    else if (act === "delete") {
      if (!confirm(`Delete the playlist “${p.name}”? (The songs stay in the library.)`)) return;
      playlistDelete(id);
      location.hash = "#/playlists";
    }
    const row = ev.target.closest(".pl-row");
    const btn = ev.target.closest("[data-move], [data-remove]");
    if (!row || !btn) return;
    ev.preventDefault();
    const i = Number(row.dataset.i);
    if (btn.dataset.move) {
      const j = i + Number(btn.dataset.move);
      [songs[i], songs[j]] = [songs[j], songs[i]];
      save((x) => { [x.songs[i], x.songs[j]] = [x.songs[j], x.songs[i]]; });
    } else if (WEB || songs[i].gone) takeOut(i);  // nothing to delete in the library here
    else askRemove(i);
    draw();
  };
  const takeOut = (i) => {
    songs.splice(i, 1);
    save((x) => { x.songs.splice(i, 1); });
  };
  // ✕: out of this playlist only, or out of the library (and so out of every playlist).
  function askRemove(i) {
    const song = songs[i];
    document.querySelector("dialog.pl-dialog")?.remove();
    const dlg = document.createElement("dialog");
    dlg.className = "pl-dialog";
    dlg.innerHTML = `<form method="dialog">
      <h3>Remove this song?</h3>
      <div class="muted small pl-song" dir="auto">${esc(song.title)}${song.artist ? ` · ${esc(song.artist)}` : ""}</div>
      <div class="pl-remove">
        <button value="playlist" class="primary">Take out of “${esc(p.name)}”<span>It stays in the library and in other playlists.</span></button>
        <button value="library" class="danger">Delete from the library<span>Gone from Karaoke on every device and from every playlist. Your original file in the inbox is kept.</span></button>
      </div>
      <div class="pl-foot"><span></span><button value="">Cancel</button></div>
    </form>`;
    dlg.addEventListener("click", (ev) => { if (ev.target === dlg) dlg.close(); });  // outside the box
    dlg.addEventListener("close", async () => {
      dlg.remove();
      const at = songs.indexOf(song);  // the list may have changed meanwhile
      if (at < 0) return;
      if (dlg.returnValue === "playlist") { takeOut(at); draw(); return; }
      if (dlg.returnValue !== "library") return;
      try {
        const res = await api(`/api/songs/${song.id}`, { method: "DELETE" });
        if (res.warning) toast(res.warning, "err");
        else toast(`“${song.title}” was deleted from the library.`);
      } catch (e) { report(e, "Could not delete the song"); return; }
      forgetInPlaylists(song.id);
      p = playlistsGet().find((x) => x.id === id) || p;
      songs = songs.filter((s) => s.id !== song.id);
      draw();
    });
    document.body.append(dlg);
    dlg.showModal();
  }
  draw();
}

const fmtBytes = (n) => (n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.round(n / 1e6)} MB`);

// The AI components (downloaded on demand by the server; see karaoke/runtime.py).
// Returns a card for the Songs page / Settings, or "" when there is nothing to tell.
function aiCard(rt, { always = false } = {}) {
  if (!rt) return "";
  const notice = rt.notice ? `<div class="notice">${esc(rt.notice)}</div>` : "";
  if (rt.state === "installing") {
    const pct = rt.total_bytes ? Math.round((rt.done_bytes / rt.total_bytes) * 100) : 0;
    return `<div class="card ai-card">${notice}<strong>${esc(rt.message)}</strong>
      <div class="ai-bar"><i style="width:${pct}%"></i></div>
      <div class="muted small">${rt.total_bytes ? `${fmtBytes(rt.done_bytes)} of ${fmtBytes(rt.total_bytes)}` : "Starting…"}${rt.current ? ` · ${esc(rt.current)}` : ""}
        · songs you add wait for this and then start by themselves.</div></div>`;
  }
  if (rt.state === "error") {
    return `<div class="notice err ai-card">${esc(rt.message)}
      <button class="primary" data-ai="install">Retry</button></div>${notice}`;
  }
  if (rt.state === "missing" && always) {
    return `<div class="card ai-card">${notice}<strong>AI components: not downloaded yet.</strong>
      <div class="muted small">${esc(rt.message)}</div>
      <button class="primary" data-ai="install">Download now</button></div>`;
  }
  if (always) return `<div class="card ai-card">${notice}<strong>AI components: ${rt.state === "builtin" ? "built in" : "ready"}.</strong>
    <div class="muted small">${esc(rt.message)}</div></div>`;
  return notice;
}
// Click handler for the card's Download / Retry button.
async function aiAction(ev, after) {
  if (!ev.target.closest("[data-ai=install]")) return;
  try {
    await api("/api/runtime/install", { json: {} });
    toast("Downloading the AI components…");
    after?.();
  } catch (e) { report(e, "Could not start the download"); }
}

// The Home page with the phone / TV connection box (QR code and address) open.
async function viewConnect() {
  await viewHome();
  await toggleConnectCard();
}

// ---------- Home (Spotify-style Discovery Feed) ----------
async function viewHome() {
  $app.innerHTML = `
    ${addDrawerHtml()}
    <div id="aiBox"></div>
    <div id="webNote"></div>
    <div id="voiceRequests"></div>
    <div id="requestsBox"></div>
    <div class="home-head">
      <h1 class="home-greet">${greeting()}</h1>
    </div>
    <div class="chip-row" id="homeChips"></div>
    <div id="homeQueue"></div>
    <div id="homeFeed"><div class="muted">Loading your karaoke…</div></div>`;

  const aiBox = document.getElementById("aiBox");
  const webNote = document.getElementById("webNote");
  const queueEl = document.getElementById("homeQueue");
  const feedEl = document.getElementById("homeFeed");
  const chipsEl = document.getElementById("homeChips");
  const warningsOpen = new Set();
  let timer = null, alive = true, activeChip = "all", lastSongs = [], lastFilters = null;
  let pickIndex = 0, mixSeed, queues = new Map(), lastFeedKey = "";
  let stopPicks = () => {};

  const tools = mountHeaderTools(() => {
    if (PHONE_LIBRARY) lastFeedKey = ""; // web artwork can now replace the offline placeholders
    clearTimeout(timer);
    load();
  });
  aiBox.onclick = (ev) => aiAction(ev, () => { clearTimeout(timer); load(); });
  wireSongListActions(queueEl, warningsOpen, () => { clearTimeout(timer); load(); });
  queueEl.addEventListener("click", (ev) => {
    if (!ev.target.closest("[data-queue-toggle]")) return;
    localStorageSet("queueOpen", localStorageGet("queueOpen", "0") === "1" ? "0" : "1");
    clearTimeout(timer); load();
  });

  function filteredReady() {
    return lastSongs.filter((s) => s.status === "ready" && (activeChip.startsWith("lang:")
      ? s.language === activeChip.slice(5) : matchesType(s, activeChip)));
  }

  function renderChips() {
    const ready = lastSongs.filter((s) => s.status === "ready");
    const chips = [{ id: "all", label: "All" }];
    for (const lang of lastFilters?.languages || []) chips.push({ id: "lang:" + lang.code, label: lang.name });
    for (const [id, category] of Object.entries(categories)) {
      if (ready.some(category.matches) && (id !== "audio" || ready.some(fromVideo))) {
        chips.push({ id, label: categoryName(id, WEB) });
      }
    }
    if (!chips.some((c) => c.id === activeChip)) activeChip = "all";
    const html = chips.map((c) =>
      `<button class="chip" data-chip="${esc(c.id)}" aria-pressed="${c.id === activeChip}">${esc(c.label)}</button>`
    ).join("");
    if (chipsEl.innerHTML !== html) chipsEl.innerHTML = html;
  }

  function renderFeed() {
    const ready = filteredReady(), recent = recentIds(), playlists = playlistsGet(), day = localDay();
    const key = JSON.stringify([day, activeChip, recent, playlists, lastFilters, mixSeed,
      ready.map((s) => [s.id, s.title, s.artist, s.duration, fromVideo(s), s.language, s.singer_picture])]);
    if (key === lastFeedKey) return;
    lastFeedKey = key;
    stopPicks();
    if (!ready.length) {
      feedEl.innerHTML = `<div class="card muted">${PHONE_LIBRARY ? "Looking for songs. Tap the connection status above to enter your home server, or open Car to set your web player address."
        : WEB ? "No songs have been published here yet."
        : "No songs yet. Tap <b>+ Add</b> above to paste a YouTube link or upload music files."}</div>`;
      if (!WEB && !lastSongs.length) tools.setAddOpen(true);
      return;
    }
    keepListOrder(ready);
    const rows = homeRows(ready, { recent, playlists, languages: lastFilters?.languages, day, web: WEB, varietySeed, mixSeed });
    queues = new Map(rows.map((row) => [row.key, row]));
    const picks = queues.get("picks").songs;
    pickIndex %= picks.length;
    const lang = activeChip.startsWith("lang:") ? activeChip.slice(5) : "";
    const type = activeChip !== "all" && !lang ? activeChip : "";
    const link = (href, label = "See all →") => `<a class="shelf-link" href="${esc(href)}">${label}</a>`;
    function library(options = {}) {
      const params = new URLSearchParams({ sort: "newest", ...options });
      if (lang) params.set("lang", lang);
      if (type) params.set("type", type);
      return "#/library?" + params;
    }
    const counts = new Map();
    for (const s of ready) counts.set(s.singer, (counts.get(s.singer) || 0) + 1);
    const singers = (lastFilters?.singers || []).filter((a) => counts.has(a.key))
      .map((a) => ({ ...a, count: counts.get(a.key) }));
    const artists = shelfHtml("Popular artists", artistCardsHtml(singers, ready, 16), {
      action: link("#/search", "Browse all →"),
    });
    feedEl.innerHTML = rows.map((r) => {
      const attr = `data-home-row="${esc(r.key)}"`;
      if (r.key === "picks") return dailyPicksHtml(picks, pickIndex) + mixesHtml();
      if (r.key === "library") return "";
      // The chips already give direct access to languages and the selected category.
      if (r.language || (r.type && (type || r.songs.length === ready.length))) return "";
      let action = "";
      if (r.key === "new") action = link(library(), "All songs →");
      if (r.featured && r.songs[0].singer) action = link(library({ singer: r.songs[0].singer }), "Artist →");
      if (r.playlist) action = link("#/playlist/" + r.playlist, "Playlist →");
      if (r.type) action = link(library({ type: r.type }));
      if (r.key === "mix") action = `<button class="shelf-link" id="reshuffleHome">${icon("restart")} Shuffle</button>`;
      const compact = r.key === "again" || (r.key === "new" && !queues.has("again"));
      const cards = compact
        ? `<section class="shelf"><div class="shelf-head"><h2>${esc(r.title)}</h2>${action}</div>
            <div class="quick-grid">${r.songs.slice(0, 6).map(quickCard).join("")}</div></section>`
        : shelfHtml(r.title, r.songs.slice(0, 20).map(mediaCard).join(""), { action });
      return `<div ${attr}>${cards}</div>` + (r.key === "new" ? artists : "");
    }).join("");
    for (const el of feedEl.querySelectorAll("[data-home-row]")) homeShelves.set(el, queues.get(el.dataset.homeRow));
    stopPicks = watchDailyPicks(feedEl.querySelector(".hero-carousel"), pickIndex, (i) => { pickIndex = i; });
  }

  async function load() {
    clearTimeout(timer);
    try {
      const [res] = await Promise.all([latestLibrary("/api/songs"), playlistsSync(), getSettings()]);
      if (!alive) return;
      lastSongs = res.songs;
      lastFilters = res.filters;
      aiBox.innerHTML = aiCard(res.runtime);
      webNote.innerHTML = res.web_error && !TV ? `<div class="notice err">The songs could not be published to the web player: ${esc(res.web_error)} <a href="#/settings">Settings → Web player</a>.</div>` : "";
      const busy = lastSongs.filter((s) => ["queued", "processing", "error"].includes(s.status));
      if (await openProcessedSong(lastSongs)) return;

      // Folded (the default): only how many songs are processing, waiting or failed; a tap on
      // the heading shows them all. Each screen remembers which.
      const open = localStorageGet("queueOpen", "0") === "1";
      const count = (st) => busy.filter((s) => s.status === st).length;
      const now = busy.find((s) => s.status === "processing");
      const summary = [now ? `Now: <span dir="auto">${esc(now.title)}</span>` : "",
        count("queued") ? `${count("queued")} waiting` : "", count("error") ? `<span class="q-err">${count("error")} failed</span>` : ""]
        .filter(Boolean).join(" · ");
      queueEl.innerHTML = busy.length ? `<section class="shelf"><button class="shelf-head queue-toggle" data-queue-toggle aria-expanded="${open}">
          <h2>In progress <span class="lib-count">${busy.length}</span></h2>
          <span class="queue-more">${open ? "Hide" : "Show all"} ${icon("chevron")}</span></button>
        <div class="muted small queue-sum">${summary}</div>
        ${open ? `<div class="songs">${busy.map((s) => songRow(s, warningsOpen.has(s.id))).join("")}</div>` : ""}</section>` : "";
      renderChips();
      renderFeed();
      if (alive) timer = setTimeout(load, busy.length || res.runtime?.state === "installing" ? 2000 : 12000);
    } catch (e) {
      if (!alive) return;
      if (PHONE_APP && !WEB && !e.status) { window.KaraokeTV.serverLost(); return; }
      report(e, "Could not load songs");
      if (alive) timer = setTimeout(load, 5000);
    }
  }

  chipsEl.onclick = (ev) => {
    const btn = ev.target.closest("[data-chip]");
    if (!btn) return;
    if (activeChip === btn.dataset.chip) return;
    activeChip = btn.dataset.chip;
    pickIndex = 0;
    mixSeed = undefined;
    renderChips();
    chipsEl.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
    renderFeed();
  };

  feedEl.addEventListener("click", (ev) => {
    const mix = ev.target.closest("[data-mix]");
    if (mix) { playMix(mix.dataset.mix, filteredReady(), lastSongs); return; }
    const tvBtn = ev.target.closest("[data-hero-tv]");
    if (tvBtn) { playOnScreen(tvBtn.dataset.heroTv, { shelf: homeShelf(tvBtn) }); return; }
    if (ev.target.closest("#reshuffleHome")) {
      mixSeed = Math.floor(Math.random() * 4294967296);
      renderFeed();
      feedEl.querySelector("#reshuffleHome")?.focus({ preventScroll: true });
      return;
    }
    const row = homeShelf(ev.target);
    const opened = ev.target.closest("a[href^='#/play/']")?.getAttribute("href").slice("#/play/".length);
    if (row && opened && opened !== activePlayer?.id) keepPlayOrder(row.songs, row.playlist);
    const artistBtn = ev.target.closest("[data-artist]");
    if (artistBtn) {
      const params = new URLSearchParams({ singer: artistBtn.dataset.artist });
      if (activeChip.startsWith("lang:")) params.set("lang", activeChip.slice(5));
      else if (activeChip !== "all") params.set("type", activeChip);
      location.hash = "#/library?" + params;
      return;
    }
  });

  const stopListening = listenForSongs();
  cleanup = () => { alive = false; clearTimeout(timer); stopPicks(); stopListening(); tools.detach(); };
  load();
  if (!WEB && PHONE_APP) phoneInbox(document.getElementById("voiceRequests"));
  if (!WEB) songRequests(document.getElementById("requestsBox"), () => { clearTimeout(timer); load(); });
}

// ---------- Search (Spotify-style Search + Vibrant Browse Categories) ----------
const CAT_PALETTE = [
  ["#7c3aed", "#4c1d95"],
  ["#db2777", "#831843"],
  ["#0891b2", "#164e63"],
  ["#059669", "#064e3b"],
  ["#d97706", "#78350f"],
  ["#e11d48", "#881337"],
  ["#4f46e5", "#312e81"],
  ["#9333ea", "#3b0764"],
];

async function viewSearch() {
  $app.innerHTML = `
    ${addDrawerHtml()}
    <h1 class="lib-title" style="margin-bottom:6px">Search</h1>
    <div class="finder">${icon("search", "find-ic")}<input type="search" id="sfind" placeholder="What do you want to sing? Title, singer, lyrics…" aria-label="Search songs, singers or lyrics" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" enterkeyhint="search" dir="auto"></div>
    <div id="searchBody"><div class="muted" style="margin-top:12px">Loading…</div></div>`;

  const input = document.getElementById("sfind");
  const body = document.getElementById("searchBody");
  const warningsOpen = new Set();
  let alive = true, turn = 0, typing = null, allSongs = [], allFilters = null;

  const tools = mountHeaderTools(() => {
    refreshBrowse();
    if (input.value.trim()) runSearch();
  });
  roomForKeyboard(input, body);
  wireSongListActions(body, warningsOpen, () => { if (input.value.trim()) runSearch(); else refreshBrowse(); });

  function renderBrowse() {
    const ready = allSongs.filter((s) => s.status === "ready");
    const cats = [];
    for (const lang of allFilters?.languages || []) {
      const sample = ready.find((s) => s.language === lang.code);
      cats.push({ title: lang.name, sub: `${lang.count} songs`, href: `#/library?lang=${encodeURIComponent(lang.code)}`, sample });
    }
    for (const [type, category] of Object.entries(categories)) {
      const songs = ready.filter(category.matches);
      if (!songs.length) continue;
      const hint = { quick: " · up to 4 min", long: " · 5 min or more" }[type] || "";
      cats.push({ title: categoryName(type, WEB), sub: `${songs.length} ${songs.length === 1 ? "song" : "songs"}${hint}`,
        href: `#/library?type=${type}`, sample: songs[0] });
    }
    if (ready.length) cats.push({ title: "Newest First", sub: "Freshly added", href: "#/library?sort=newest", sample: ready[0] });
    if (ready.length >= 2) cats.push({ title: "Surprise Mix", sub: "Shuffled karaoke", href: "#/library?mix=1", sample: ready[Math.floor(Math.random() * ready.length)] });

    const tilesHtml = cats.map((cat, idx) => {
      const [c1, c2] = CAT_PALETTE[idx % CAT_PALETTE.length];
      return `<button class="cat-tile" style="--c1:${c1};--c2:${c2}" data-href="${esc(cat.href)}">
        <span class="cat-title">${esc(cat.title)}</span>
        <span class="cat-sub">${esc(cat.sub)}</span>
        <span class="cat-deco">${cat.sample ? artImg(cat.sample) : "♪"}</span>
      </button>`;
    }).join("");

    const artistsHtml = allFilters?.singers?.length ? artistCardsHtml(allFilters.singers, ready, 16) : "";
    body.innerHTML = `
      <h2 style="margin-top:14px">Browse all</h2>
      <div class="cat-grid">${tilesHtml}</div>
      ${artistsHtml ? shelfHtml("Artists", artistsHtml, { action: `<a class="shelf-link" href="#/library">All songs →</a>` }) : ""}`;
  }

  async function runSearch() {
    const q = input.value.trim();
    if (!q) { renderBrowse(); return; }
    const asked = ++turn;
    try {
      const res = await api(songsUrl(q, { language: "", singer: "" }));
      if (!alive || asked !== turn) return;
      const list = res.found ? foundSongs(res) : [];
      keepListOrder(list.map((x) => x.song).filter((x) => x.status === "ready"));
      body.innerHTML = list.length
        ? `<div class="muted small" style="margin:10px 0 4px">${list.length} ${list.length === 1 ? "result" : "results"}</div>
           <div class="songs">${list.map(({ song: s, line }) => songRow(s, warningsOpen.has(s.id), false, line)).join("")}</div>`
        : `<div class="card muted" style="margin-top:10px">${nothingFound(q)}</div>`;
    } catch (e) {
      if (alive && asked === turn) report(e, "Search failed");
    }
  }

  async function refreshBrowse() {
    try {
      const res = await api("/api/songs");
      if (!alive) return;
      allSongs = res.songs;
      allFilters = res.filters;
      if (!input.value.trim()) renderBrowse();
    } catch (e) {
      if (!alive) return;
      if (PHONE_APP && !WEB && !e.status) { window.KaraokeTV.serverLost(); return; }
      report(e, "Could not load categories");
    }
  }

  input.oninput = () => {
    clearTimeout(typing);
    if (!input.value.trim()) { turn++; renderBrowse(); return; }
    typing = setTimeout(runSearch, 150);
  };
  body.addEventListener("click", (ev) => {
    const tile = ev.target.closest("[data-href]");
    if (tile) { location.hash = tile.dataset.href; return; }
    const artistBtn = ev.target.closest("[data-artist]");
    if (artistBtn) { location.hash = `#/library?singer=${encodeURIComponent(artistBtn.dataset.artist)}`; }
  });

  cleanup = () => { alive = false; clearTimeout(typing); tools.detach(); };
  refreshBrowse();
  if (!matchMedia("(hover: none)").matches) input.focus();
}

// ---------- Library (Full Collection, Artist View & Category View) ----------
async function viewLibrary(qs = "") {
  const params = new URLSearchParams(qs || "");
  const initLang = params.get("lang");
  const initSinger = params.get("singer");
  let typeMode = params.get("type") || "all";
  let sortMode = params.get("sort") || "newest";  // newest | title | short | long | most | least
  let isMix = params.get("mix") === "1";
  let mixOrder = null;
  const sorts = { newest: "Newest", title: "A–Z", short: "Shortest", long: "Longest",
    ...(!WEB && { most: "Most played", least: "Least played" }) };
  if (!Object.hasOwn(sorts, sortMode)) sortMode = "newest";
  if (!Object.hasOwn(categories, typeMode)) typeMode = "all";

  $app.innerHTML = `
    ${addDrawerHtml()}
    <div id="aiBox"></div>
    <div id="webNote"></div>
    <div id="voiceRequests"></div>
    <div id="requestsBox"></div>
    <div id="libraryView">
    <div id="mixBanner"></div>
    <div class="lib-bar">
      <button id="artistBack" class="artist-only">${icon("back")} All songs</button>
      <h1 class="lib-title">Library <span class="lib-count" id="libCount"></span></h1>
      <span class="spacer"></span>
      ${WEB ? "" : `<button id="scan" class="lib-btn" title="Scan inbox folder">${icon("restart")} Scan</button>`}
    </div>
    <div id="libBanner"></div>
    <div class="chip-row" id="libChips"></div>
    ${searchBox("find")}
    <div id="libFilters">
      ${filterBar("filters")}
      <select id="artistType" class="artist-only" aria-label="Song type">
        <option value="all">All song types</option>
        ${Object.keys(categories).map((k) => `<option value="${k}">${esc(categoryName(k, WEB))}</option>`).join("")}
      </select>
    </div>
    <div class="artist-only track-heading">
      <h2 id="trackHeading">Songs</h2>
      <label class="track-sort">${icon("sort")}<span></span>${icon("chevron")}
        <select aria-label="Sort songs" id="artistSort">
          ${Object.entries(sorts).map(([key, label]) => `<option value="${key}">${label}</option>`).join("")}
        </select>
      </label>
    </div>
    <div class="muted small lib-note" id="playsNote" hidden></div>
    <div class="songs" id="songs"><div class="muted">Loading…</div></div>
    </div>`;

  const library = document.getElementById("libraryView");
  const songsEl = document.getElementById("songs");
  const bannerEl = document.getElementById("libBanner");
  const mixBanner = document.getElementById("mixBanner");
  const countEl = document.getElementById("libCount");
  const chipsEl = document.getElementById("libChips");
  const aiBox = document.getElementById("aiBox");
  const tools = mountHeaderTools(() => { clearTimeout(timer); refresh(); });
  aiBox.onclick = (ev) => aiAction(ev, () => { clearTimeout(timer); refresh(); });

  let timer = null, alive = true, shown = null, ended = songEnded;
  songEnded = false;
  const last = sessionGet("lastSung");
  const warningsOpen = new Set();
  const find = document.getElementById("find");
  const searchHint = find.placeholder;
  const typeSelect = document.getElementById("artistType"), sortSelect = document.getElementById("artistSort");
  const filterPanel = document.getElementById("libFilters");
  find.insertAdjacentHTML("afterend", `<button id="artistFilters" class="artist-only" aria-label="Filters"
    title="Filters" aria-controls="libFilters" aria-expanded="false">${icon("sliders")}</button>`);
  const filterButton = document.getElementById("artistFilters");
  filterButton.onclick = () => {
    filterPanel.hidden = !filterPanel.hidden;
    filterButton.setAttribute("aria-expanded", !filterPanel.hidden);
  };
  typeSelect.onchange = () => { typeMode = typeSelect.value; isMix = false; refresh(); };
  sortSelect.onchange = () => { sortMode = sortSelect.value; isMix = false; refresh(); };
  let turn = 0, typing = null;
  find.oninput = () => { clearTimeout(typing); typing = setTimeout(refresh, 150); };
  roomForKeyboard(find, songsEl);

  const filter = songFilter("songs");
  if (initLang !== null || initSinger !== null) {
    filter.set(initLang || "", initSinger || "");
  } else if (isMix || params.has("type") || params.has("sort")) {
    filter.set("", "");
  }
  const showFilters = filterControls(document.getElementById("filters"), filter, () => { isMix = false; refresh(); });
  let filters = null, lastList = [], lastHero = "";

  function renderChips() {
    const items = [];
    items.push({ k: "type:all", label: "All", on: typeMode === "all" && !isMix });
    for (const type of Object.keys(categories)) {
      if (type === typeMode || (!WEB && ["video", "audio"].includes(type))) {
        items.push({ k: "type:" + type, label: categoryName(type, WEB), on: typeMode === type });
      }
    }
    for (const [key, label] of Object.entries(sorts)) items.push({ k: "sort:" + key, label, on: sortMode === key && !isMix });
    items.push({ k: "mix:1", label: "🎲 Shuffle", on: isMix });
    chipsEl.innerHTML = items.map((x) =>
      `<button class="chip" data-lchip="${esc(x.k)}" aria-pressed="${x.on}">${esc(x.label)}</button>`
    ).join("");
  }

  function renderBanner(songs, librarySongs, searching) {
    const artist = !!filter.singer;
    if (library.classList.contains("artist-view") !== artist) {
      library.classList.toggle("artist-view", artist);
      filterPanel.hidden = artist;
      filterButton.setAttribute("aria-expanded", false);
      find.placeholder = artist ? "Search songs" : searchHint;
    }
    if (artist) {
      mixBanner.innerHTML = "";
      typeSelect.value = typeMode;
      sortSelect.value = sortMode;
      sortSelect.parentElement.hidden = searching;
      sortSelect.parentElement.querySelector("span").textContent = sorts[sortMode];
      filterButton.classList.toggle("filtered", !!filter.language || typeMode !== "all");
      const ready = songs.filter((s) => s.status === "ready");
      document.getElementById("trackHeading").textContent = searching ? `Results (${ready.length})`
        : typeMode === "all" ? "Songs" : categoryName(typeMode, WEB);
      const ar = filters?.singers.find((x) => x.key === filter.singer);
      const name = ar?.name || filter.singer;
      const tracks = librarySongs.filter((s) => s.status === "ready");
      const sample = tracks[0];
      const initial = esc((name.trim()[0] || "♪").toUpperCase());
      const minutes = Math.round(tracks.reduce((sum, s) => sum + (s.duration || 0), 0) / 60);
      const time = [minutes >= 60 && `${Math.floor(minutes / 60)} hr`, minutes % 60 && `${minutes % 60} min`].filter(Boolean).join(" ");
      const disabled = ready.length ? "" : "disabled";
      const html = `<section class="artist-hero" aria-labelledby="artistName">
        ${ar?.picture ? `<div class="artist-wash">${singerImg(ar.picture)}</div>` : ""}
        <span class="artist-av" style="${artStyle({ id: filter.singer, title: name })}">${initial}${ar?.picture ? singerImg(ar.picture) : sample ? artImg(sample) : ""}</span>
        <div class="artist-info">
          <h1 dir="auto" id="artistName">${esc(name)}</h1>
          <div>${tracks.length} ${tracks.length === 1 ? "song" : "songs"}${time ? ` · ${time}` : ""}</div>
        </div>
        <div class="artist-actions">
          <button class="primary" id="bannerPlay" ${disabled}>${icon("play")} Play</button>
          <button id="bannerShuffle" ${disabled}>${icon("shuffle")} Shuffle</button>
        </div>
      </section>`;
      if (html !== lastHero) { bannerEl.innerHTML = html; lastHero = html; }
      return;
    }
    lastHero = "";
    bannerEl.innerHTML = "";
    renderChips();
    if (isMix) {
      const ready = songs.filter((s) => s.status === "ready");
      mixBanner.innerHTML = `<div class="artist-banner" style="--h1:285;--h2:335">
        <span class="artist-av" style="--h1:285;--h2:335">🎲</span>
        <div class="artist-banner-body">
          <h1>Surprise Mix</h1>
          <div class="muted small">${ready.length} shuffled songs</div>
          <div class="artist-banner-actions">
            ${ready.length ? `<a class="btn primary" href="#/play/${ready[0].id}">▶ Play mix</a>
              <button id="bannerReshuffle">${icon("restart")} Reshuffle</button>` : ""}
            <button id="bannerClear">← All songs</button>
          </div>
        </div>
      </div>`;
      return;
    }
    mixBanner.innerHTML = "";
  }

  function applySortAndType(songs) {
    const out = songs.filter((s) => matchesType(s, typeMode));
    if (isMix) {
      const byId = new Map(out.map((s) => [s.id, s]));
      if (!mixOrder || !mixOrder.some((id) => byId.has(id))) {
        mixOrder = shuffled(out.filter((s) => s.status === "ready")).slice(0, 30).map((s) => s.id);
      }
      return mixOrder.map((id) => byId.get(id)).filter(Boolean);
    }
    if (sortMode === "title") out.sort((a, b) => a.title.localeCompare(b.title));
    else if (sortMode === "short") out.sort((a, b) => (a.duration || 9999) - (b.duration || 9999));
    else if (sortMode === "long") out.sort((a, b) => (b.duration || 0) - (a.duration || 0));
    else if (sortMode === "most") out.sort((a, b) => (b.plays || 0) - (a.plays || 0) || (b.last_played || 0) - (a.last_played || 0));
    else if (sortMode === "least") {  // never played, the oldest first: what a cleanup looks at
      out.sort((a, b) => (a.plays || 0) - (b.plays || 0) || (a.last_played || 0) - (b.last_played || 0) || a.created_at - b.created_at);
    }
    return out;
  }

  async function refresh() {
    clearTimeout(timer);
    const asked = ++turn, query = find.value;
    try {
      const path = songsUrl(query, filter);
      const res = await (query.trim() ? api(path) : latestLibrary(path)), { songs, runtime } = res;
      if (asked !== turn || !alive) return;
      filters = res.filters;
      showFilters(filters);
      aiBox.innerHTML = aiCard(runtime);
      document.getElementById("webNote").innerHTML = res.web_error && !TV ? `<div class="notice err">The songs could not be published to the web player: ${esc(res.web_error)} <a href="#/settings">Settings → Web player</a> has Publish; it also tries again by itself.</div>` : "";
      const busy = songs.filter((s) => ["queued", "processing"].includes(s.status));
      if (await openProcessedSong(songs)) return;

      const list = res.found
        ? foundSongs(res).filter(({ song }) => matchesType(song, typeMode))
        : applySortAndType(sortMode === "newest" && !isMix && !filter.singer ? lastFirst(songs, last) : songs).map((song) => ({ song, line: null }));
      lastList = list.map((x) => x.song);
      countEl.textContent = list.length ? `${list.length}` : "";
      const note = document.getElementById("playsNote");
      note.hidden = !["most", "least"].includes(sortMode) || isMix || !!res.found;
      note.textContent = `A song counts as played after ${PLAY_COUNTS_AFTER} seconds of it, on any device: this computer, the phone app, the TV, the web player and Android Auto. The web player's and the car's plays come in within a few minutes. `
        + (res.plays_since ? `Counted since ${new Date(res.plays_since * 1000).toLocaleDateString(undefined, { dateStyle: "medium" })}.` : "None counted yet.");
      renderBanner(lastList, songs, !!res.found);
      keepListOrder(lastList.filter((x) => x.status === "ready"));

      const html = list.length ? list.map(({ song: s, line }) => songRow(s, warningsOpen.has(s.id), s.id === last, line, !!filter.singer)).join("") :
        res.found ? `<div class="card muted">${nothingFound(query)}</div>` :
        filter.on || typeMode !== "all" ? `<div class="card muted">${noneInFilter(filter, filters)}</div>` :
        WEB ? `<div class="card muted">No songs have been published here yet.</div>` :
        `<div class="card muted">No songs yet. Tap “+ Add” above to paste a YouTube link or upload files, or press “Scan”.</div>`;
      if (!WEB && !songs.length && !query && !filter.on) tools.setAddOpen(true);
      if (html !== shown) { shown = html; songsEl.innerHTML = html; }
      if (ended) {
        ended = false;
        const again = songsEl.querySelector(".song.last a.primary, .artist-track.last .song-hit");
        again?.focus({ preventScroll: true });
        again?.closest(".song").scrollIntoView({ block: "nearest" });
      }
      if (alive) timer = setTimeout(refresh, busy.length || runtime?.state === "installing" ? 2000 : 10000);
    } catch (e) {
      if (asked !== turn) return;
      if (PHONE_APP && !WEB && !e.status) { window.KaraokeTV.serverLost(); return; }
      report(e, "Could not load songs");
      if (alive) timer = setTimeout(refresh, 5000);
    }
  }

  chipsEl.onclick = (ev) => {
    const btn = ev.target.closest("[data-lchip]");
    if (!btn) return;
    const [kind, val] = btn.dataset.lchip.split(":");
    if (kind === "type") { typeMode = val; isMix = false; }
    else if (kind === "sort") { sortMode = val; isMix = false; }
    else if (kind === "mix") { isMix = true; mixOrder = null; }
    shown = null;
    refresh();
  };

  function allSongs() {
    filter.set("", ""); typeMode = "all"; sortMode = "newest"; isMix = false; mixOrder = null;
    find.value = "";
    if (location.hash !== "#/library") location.hash = "#/library";
    else refresh();
  }
  document.getElementById("artistBack").onclick = allSongs;
  bannerEl.onclick = (ev) => {
    const button = ev.target.closest("button");
    if (button) playPlaylist(lastList.filter((s) => s.status === "ready"), button.id === "bannerShuffle");
  };
  mixBanner.onclick = (ev) => {
    if (ev.target.closest("#bannerClear")) { allSongs(); return; }
    if (ev.target.closest("#bannerReshuffle")) {
      mixOrder = null; shown = null; refresh();
    }
  };

  songsEl.addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-act=allSongs]");
    if (btn) { allSongs(); return; }
    const track = ev.target.closest(".artist-track .song-hit");
    if (track && !ev.metaKey && !ev.ctrlKey && !ev.shiftKey && !ev.altKey) {
      ev.preventDefault();
      if (!TV && !PHONE_APP) getWebAudioBridge().ctx.resume().catch(() => {});
      playSong(track.closest(".song").dataset.id);
    }
  });
  const closeDrawer = window.karaokeBack;
  window.karaokeBack = () => {
    const dialog = document.querySelector("dialog.pl-dialog[open]");
    if (dialog) { dialog.close(); return true; }
    if (filter.singer && !filterPanel.hidden) { filterButton.click(); return true; }
    return closeDrawer();
  };
  wireSongListActions(songsEl, warningsOpen, () => { clearTimeout(timer); refresh(); });

  const scanBtn = document.getElementById("scan");
  if (scanBtn) scanBtn.onclick = async () => {
    try {
      const res = await api("/api/songs/scan", { json: {} });
      toast(`Found ${res.songs.length} song(s) in ${res.folder}`, "ok");
      for (const f of res.failed) toast(`${f.file}: ${f.error}`, "err");
      clearTimeout(timer); refresh();
    } catch (e) { report(e, "Scan failed"); }
  };

  const stopListening = listenForSongs();
  cleanup = () => { alive = false; clearTimeout(timer); clearTimeout(typing); stopListening(); tools.detach(); };
  refresh();
  if (!WEB && PHONE_APP) phoneInbox(document.getElementById("voiceRequests"));
  if (!WEB) songRequests(document.getElementById("requestsBox"), () => { clearTimeout(timer); refresh(); });
}

// ---------- adding by link ----------
function sessionGet(k) { try { return sessionStorage.getItem(`karaoke.${k}`); } catch { return null; } }
function sessionSet(k, v) {
  try { v === null ? sessionStorage.removeItem(`karaoke.${k}`) : sessionStorage.setItem(`karaoke.${k}`, v); }
  catch (e) { console.warn("[karaoke] session storage unavailable", e); }
}

function openWhenReady(songs) {
  // Remember the first song this browser added so the library can open it once processed.
  // Not in the phone app: there, songs are sent to be sung on the computer or the TV.
  if (PHONE_APP) return;
  const first = (songs || []).find((s) => s.status !== "error");
  if (first) sessionSet("openWhenReady", first.id);
}

async function openProcessedSong(songs) {
  const waiting = sessionGet("openWhenReady");
  const mine = waiting && songs.find((s) => s.id === waiting);
  if (!mine || !["ready", "error"].includes(mine.status)) return false;
  sessionSet("openWhenReady", null);
  if (mine.status === "error" || !(await getSettings()).values.open_player_when_ready) return false;
  // A radio session in the mini-player picks up this song through its schedule.
  if (activePlayer && radioOn()) return false;
  toast(`“${mine.title}” is ready. Sing!`, "ok");
  location.hash = `#/play/${mine.id}`;
  return true;
}

async function addLink(url) {
  // Returns true when at least one song was added (or was already in the library).
  try {
    return added(await api("/api/songs/url", { json: { url } }));
  } catch (e) {
    report(e, "Could not add that link");
    return false;
  }
}

// What adding a link did (Service.add_url), told in toasts. True when a song is in the library.
function added(res) {
  const fresh = res.songs.filter((s) => !s.already_added);
  const retried = res.songs.filter((s) => s.retried);
  const known = res.songs.length - fresh.length - retried.length;
  for (const s of retried) toast(`“${s.title}” failed before. Trying it again…`);
  if (fresh.length) {
    toast(res.playlist ? `Added ${fresh.length} song(s) from “${res.playlist}”` :
      `Added “${fresh[0].title}”. Downloading and making the karaoke…`, "ok");
  }
  if (known) toast(known === 1 && !res.playlist ? `“${res.songs[0].title}” is already in your library` :
    `${known} song(s) were already in your library`);
  for (const f of res.failed) toast(f.error, "err");
  for (const w of res.warnings || []) toast(`YouTube: ${w}`);
  for (const n of res.notices || []) toast(n, "err");
  openWhenReady(res.songs);
  return res.songs.length > 0;
}

// ---------- song requests (Settings → Web player) ----------
// On the web player: visitors ask for a song by its YouTube link (static/web.js sends it to the
// website, which keeps it for the owner).
async function askForSongs() {
  const btn = document.getElementById("ask"), box = document.getElementById("askBox");
  let rules;
  try { rules = await api("/api/requests"); } catch (e) { report(e, "Could not check whether this website takes song requests"); return; }
  if (!rules.on) return;
  btn.hidden = false;
  btn.onclick = () => {
    if (box.innerHTML) { box.innerHTML = ""; return; }
    box.innerHTML = `<form class="card ask-form" id="askForm">
      <strong>Ask for a song</strong>
      <div class="muted small">Paste the song's link from YouTube (Share → Copy link). The owner of this website sees your request and may add the song.</div>
      <input type="text" id="askLink" placeholder="YouTube link" aria-label="YouTube link" inputmode="url" autocomplete="off" autocapitalize="off" spellcheck="false" required>
      <input type="text" id="askName" placeholder="Your name (optional)" aria-label="Your name" maxlength="${rules.text_max}" dir="auto" autocomplete="name">
      <input type="text" id="askNote" placeholder="A message (optional)" aria-label="A message" maxlength="${rules.text_max}" dir="auto" autocomplete="off">
      <div class="row"><button class="primary" id="askSend">Send request</button><button type="button" id="askClose">Close</button></div>
      <div id="askMsg" aria-live="polite"></div></form>`;
    const field = (id) => document.getElementById(id), msg = field("askMsg");
    field("askLink").focus();
    field("askClose").onclick = () => { box.innerHTML = ""; };
    field("askForm").onsubmit = async (ev) => {
      ev.preventDefault();
      const send = field("askSend");
      send.disabled = true; send.textContent = "Sending…"; msg.innerHTML = "";
      try {
        const res = await api("/api/requests", { json: { url: field("askLink").value, name: field("askName").value, note: field("askNote").value } });
        msg.innerHTML = res.already ? `<div class="notice">“${esc(res.already.title)}” is already here. <a href="#/play/${esc(res.already.id)}">▶ Sing it</a></div>`
          : `<div class="notice ok">Thanks! Your request${res.title ? ` for “${esc(res.title)}”` : ""} was sent.</div>`;
        field("askLink").value = ""; field("askNote").value = "";
      } catch (e) {
        console.error("[karaoke] song request not sent", e);
        msg.innerHTML = `<div class="notice err">${esc(e.message)}</div>`;
      } finally { send.disabled = false; send.textContent = "Send request"; }
    };
  };
}

// On the computer: the songs asked for on the web player, to add or dismiss (web.Requests).
async function songRequests(box, changed) {
  if (!box) return;
  async function show() {
    let got;
    try { got = await api("/api/web/requests"); } catch (e) {
      console.error("[karaoke] song requests not checked", e);
      box.innerHTML = `<div class="notice err ai-card">${esc(e.message)} <button data-req="again">Try again</button></div>`;
      return;
    }
    const when = (at) => { const d = new Date(at); return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString(undefined, { month: "short", day: "numeric" }); };
    box.innerHTML = got.requests.length ? `<div class="card requests"><strong>Song requests from ${esc(got.url.replace(/^https?:\/\//, ""))} (${got.requests.length})</strong>
      ${got.requests.map((r) => `<div class="request" data-video="${esc(r.video)}">
        <div class="info"><a href="${esc(r.url)}" target="_blank" rel="noopener" dir="auto">${esc(r.title || "A YouTube video")}</a>${r.channel ? ` <span class="muted small" dir="auto">${esc(r.channel)}</span>` : ""}
          ${r.asked.map((a) => `<div class="small"><bdi>${esc(a.name || "Someone")}</bdi>${a.note ? `: “<bdi>${esc(a.note)}</bdi>”` : ""} <span class="muted">${when(a.at)}</span></div>`).join("")}
          ${r.song ? `<div class="small">In your library: “${esc(r.song.title)}” (${esc(r.song.status)})</div>` : ""}
          ${r.notices.map((n) => `<div class="notice small">${esc(n)}</div>`).join("")}</div>
        ${r.song ? "" : `<button class="primary" data-req="add">Add</button>`}<button data-req="dismiss">${r.song ? "Done" : "Dismiss"}</button></div>`).join("")}</div>` : "";
  }
  box.onclick = async (ev) => {
    const btn = ev.target.closest("button[data-req]");
    if (!btn) return;
    if (btn.dataset.req === "again") { show(); return; }
    const video = btn.closest(".request").dataset.video;
    btn.disabled = true;
    try {
      if (btn.dataset.req === "add") { btn.textContent = "Reading link…"; added(await api(`/api/web/requests/${video}/add`, { json: {} })); changed(); }
      else await api(`/api/web/requests/${video}`, { method: "DELETE" });
    } catch (e) { report(e, btn.dataset.req === "add" ? "Could not add the song" : "Could not dismiss the request"); }
    show();
  };
  show();
}

async function viewAddLink(query) {
  // Target of the phone's share sheet (/share redirects here with ?url=...).
  const url = new URLSearchParams(query).get("url") || "";
  $app.innerHTML = `<div class="muted">Adding the shared link…</div>`;
  if (!url) toast("The shared item did not contain a link. Share the video from the YouTube app, or paste its link.", "err");
  else await addLink(url);
  location.replace("#/");
}

// What a guest reads after adding a link: [{kind, text}], errors included.
function addedMessages(res) {
  const out = [];
  const fresh = res.songs.filter((s) => !s.already_added);
  if (res.playlist && fresh.length) out.push({ kind: "ok", text: `Added ${fresh.length} song${fresh.length === 1 ? "" : "s"} from “${res.playlist}”.` });
  else for (const s of fresh) out.push({ kind: "ok", text: `Added “${s.title}”.` });
  for (const s of res.songs.filter((x) => x.already_added)) {
    out.push(s.retried ? { kind: "ok", text: `“${s.title}” failed before. Trying it again.` }
      : s.status === "ready" ? { kind: "ok", text: `“${s.title}” is already here, ready to sing.` }
      : { kind: "", text: `“${s.title}” was already added.` });
  }
  for (const f of res.failed) out.push({ kind: "err", text: f.error });
  for (const w of res.warnings || []) out.push({ kind: "", text: `YouTube: ${w}` });
  return out;
}

// The songs a guest sees: the queue in the order it is processed, then what became of the
// ones added from this phone.
function guestList(songs, mine) {
  const queue = songs.filter((s) => ["processing", "queued"].includes(s.status)).sort((a, b) =>
    (a.status === "queued") - (b.status === "queued") || a.updated_at - b.updated_at);
  return { queue, done: songs.filter((s) => mine.includes(s.id) && !queue.includes(s)) };
}

// For people at the party: paste a link, watch the queue. No settings, deleting or editing.
async function viewGuest() {
  document.body.classList.add("guest");
  $app.innerHTML = `<h1>Add a song</h1>
    <p class="muted">In YouTube, open the song and tap <b>Share → Copy link</b>. Then paste it here.</p>
    <form class="guest-form" id="guestForm">
      <input type="text" id="guestLink" placeholder="Paste a YouTube link" aria-label="YouTube link" inputmode="url" autocomplete="off" autocapitalize="off" spellcheck="false">
      <button class="primary" id="guestBtn">Add song</button>
    </form>
    <div id="guestMsg" aria-live="polite"></div>
    <div id="guestAi"></div>
    <div id="guestSongs"><div class="muted">Loading…</div></div>`;
  const $ = (id) => document.getElementById(id);
  const list = $("guestSongs"), msg = $("guestMsg");
  const mine = new Set(JSON.parse(sessionGet("guestSongs") || "[]"));
  const say = (messages) => {
    msg.innerHTML = messages.map((m) => `<div class="notice ${m.kind}" dir="auto">${esc(m.text)}</div>`).join("");
  };
  let alive = true, timer = null;

  const row = (s, right, below = "") => `<div class="song">${songPic(s)}<div class="info">
      <div class="title" dir="auto">${esc(s.title)}</div>
      ${s.artist ? `<div class="muted small" dir="auto">${esc(s.artist)}</div>` : ""}${below}</div>${right}</div>`;
  const yours = (s) => (mine.has(s.id) ? `<span class="badge">yours</span>` : "");

  async function refresh() {
    clearTimeout(timer);
    try {
      const { songs, runtime, refresh_seconds } = await api("/api/songs");
      if (!alive) return;
      serverRuntime = runtime;
      if (refresh_seconds) listRefreshMs = refresh_seconds * 1000;
      const { queue, done } = guestList(songs, [...mine]);
      $("guestAi").innerHTML = runtime?.state === "error"
        ? `<div class="notice err">New songs can't be prepared right now. Ask whoever runs Karaoke to look at the computer.</div>` : "";
      list.innerHTML = `
        ${done.length ? `<h2>Your songs</h2><div class="songs">${done.map((s) => (s.status === "ready"
          ? row(s, `<span class="badge ready">ready to sing</span>`)
          : s.status === "error" ? row(s, `<span class="badge error">failed</span>`, `<div class="notice err">${esc(s.error)}</div>`)
          : row(s, `<span class="badge">not started</span>`, `<div class="muted small">Someone has to press Process on the computer.</div>`))).join("")}</div>` : ""}
        <h2>In the queue</h2>
        ${queue.length ? `<div class="songs">${queue.map((s) => {
          const p = preparing(s);
          return row(s, yours(s), `<div class="guest-prep small">${esc(p.text)}<span class="ai-bar"><i style="width:${p.pct}%"></i></span></div>`);
        }).join("")}</div>` : `<div class="muted">No songs are waiting.</div>`}`;
    } catch (e) {
      if (!alive) return;
      console.error("[karaoke] guest page refresh failed", e);
      list.innerHTML = `<div class="notice err">${esc(e.status ? e.message : "Can't reach Karaoke. Check that your phone is on the same Wi-Fi as the TV.")} Trying again…</div>`;
    }
    if (alive) timer = setTimeout(refresh, listRefreshMs);
  }
  cleanup = () => { alive = false; clearTimeout(timer); };

  $("guestForm").onsubmit = async (ev) => {
    ev.preventDefault();
    const field = $("guestLink"), btn = $("guestBtn");
    if (!field.value.trim()) { say([{ kind: "err", text: "Paste a YouTube link first." }]); field.focus(); return; }
    btn.disabled = true; btn.textContent = "Reading link…"; say([]);
    try {
      const res = await api("/api/songs/url", { json: { url: field.value } });
      if (!alive) return;
      for (const s of res.songs) mine.add(s.id);
      sessionSet("guestSongs", JSON.stringify([...mine]));
      say(addedMessages(res));
      if (res.songs.length) { field.value = ""; field.blur(); }
    } catch (e) {
      console.error("[karaoke] guest could not add a link", e);
      if (alive) say([{ kind: "err", text: e.message }]);
    } finally {
      btn.disabled = false; btn.textContent = "Add song";
    }
    if (alive) refresh();
  };
  await refresh();
}

// ---------- player ----------
// The − and + buttons of 🎤 Singer: the next stop up (dir 1) or down (-1) from `now`, in %.
function singerStep(now, dir, steps) {
  const next = steps.split(",").map(Number).filter((s) => (s - now) * dir > 0);
  return next.length ? (dir > 0 ? Math.min(...next) : Math.max(...next)) : now;
}
// The same on the player and the Remote page. Returns { show(percent) }; `set` gets a percentage.
const singerControl = (value) => `<button data-singer="-1" aria-label="Singer quieter">−</button>
  <input type="range" min="0" max="100" value="${value}" aria-label="Singer volume">
  <button data-singer="1" aria-label="Singer louder">+</button><b>${value}%</b>`;
function singerControls(box, steps, set) {
  const slider = box.querySelector("input"), text = box.querySelector("b");
  const show = (v) => { slider.value = v; text.textContent = `${v}%`; };
  const change = (v) => { show(v); set(v); };
  slider.oninput = () => change(Number(slider.value));
  box.querySelectorAll("button").forEach((b) => (b.onclick = () => change(singerStep(Number(slider.value), Number(b.dataset.singer), steps))));
  return { show };
}

// The context time that is leaving an output at performance.now() = now. It includes the
// delay the device reports (Bluetooth headphones: often more than 0.1 s).
function heardTime(ctx, now) {
  const ts = ctx.getOutputTimestamp();
  if (ts.contextTime > 0) return ts.contextTime + (now - ts.performanceTime) / 1000;
  return ctx.currentTime - (ctx.outputLatency || 0);  // it has only just started
}

// The singer's headphones: the original song (music and voice, whatever the Singer slider
// says) on a second output, in time with what the audience hears. Each output has its own
// clock and delay, so the position is compared every SYNC_EVERY ms: small differences are
// caught up by playing a touch faster or slower, large ones by starting again in place.
const SYNC_EVERY = 1000, SYNC_OK = 0.006, SYNC_JUMP = 0.08, SYNC_RATE = 0.004;  // ms; s; s; share
class HeadphoneMix {
  constructor(player, ctx) {
    this.player = player; this.ctx = ctx; this.sources = []; this.lead = 0; this.rate = 1;
    this.gain = ctx.createGain(); this.gain.connect(ctx.destination);
    this.into = ctx.createGain(); this.into.connect(this.gain);  // the song, in its key on the way
    this.keyShift = null; this.keyDelay = 0;
  }
  // In the same key as the speakers (their own delay allowed for in target).
  async setKey(semitones) {
    const run = (this.keyRun = (this.keyRun || 0) + 1), made = semitones ? await keyNode(this.ctx, semitones) : null;
    if (run !== this.keyRun) { made?.node.disconnect(); return; }
    this.into.disconnect(); this.keyShift?.node.disconnect();
    this.keyShift = made; this.keyDelay = made ? made.latency : 0;
    if (made) { this.into.connect(made.node); made.node.connect(this.gain); } else this.into.connect(this.gain);
    this.start();
  }
  // Where the song should be in the headphones now. lead: seconds ahead, for headphones that
  // are later than the device says.
  target(now) { return heardTime(this.player.ctx, now) - this.player.startedAt + this.lead - (this.player.keyDelay || 0) + this.keyDelay; }
  error(now) {
    const heard = heardTime(this.ctx, now);
    this.pos += (heard - this.at) * this.rate; this.at = heard;
    return this.target(now) - this.pos;
  }
  start() {
    this.stop();
    if (!this.player.playing) return;
    if (!this.player.buffers.instrumental) {  // the song's start is playing while the rest comes
      this.player.whole?.then(() => { if (this.player.playing && !this.sources.length) this.start(); }, () => {});
      return;
    }
    const now = performance.now(), begin = this.ctx.currentTime + 0.1;
    const pos = this.target(now) + begin - heardTime(this.ctx, now);  // when `begin` is heard
    const wait = Math.max(0, -pos);
    this.sources = Object.values(this.player.buffers).filter((b) => pos < b.duration).map((b) => {
      const s = this.ctx.createBufferSource(); s.buffer = b; s.connect(this.into);
      s.start(begin + wait, Math.max(0, pos)); return s;
    });
    this.rate = 1; this.at = begin; this.pos = pos;
    this.timer = setInterval(() => this.sync(), SYNC_EVERY);
  }
  sync() {
    const err = this.error(performance.now());
    if (Math.abs(err) > SYNC_JUMP) { this.start(); return; }
    this.rate = Math.abs(err) < SYNC_OK ? 1 : 1 + Math.sign(err) * Math.min(SYNC_RATE, Math.abs(err) / (SYNC_EVERY / 1000));
    for (const s of this.sources) s.playbackRate.value = this.rate;
  }
  stop() {
    clearInterval(this.timer);
    for (const s of this.sources) s.stop();
    this.sources = [];
  }
  close() { this.stop(); return this.ctx.close(); }
}

// What to do with the chosen outputs, from the browser's device list. "" = the computer's
// own choice. Never the same output for both: the audience would hear the original voice.
function pickOutputs(devices, audienceId, headphonesId) {
  const outs = devices.filter((d) => d.kind === "audiooutput" && d.label);
  const real = outs.filter((d) => !["default", "communications"].includes(d.deviceId));
  const system = outs.find((d) => d.deviceId === "default");
  const systemId = system ? real.find((d) => system.label.endsWith(d.label))?.deviceId : undefined;
  const has = (id) => real.some((d) => d.deviceId === id);
  const audienceLost = !!audienceId && !has(audienceId);
  const audience = audienceLost ? "" : audienceId;
  const problem = !headphonesId ? "off" : !has(headphonesId) ? "missing"
    : (audience || systemId) === headphonesId ? "same" : "";
  return { real, systemId, audience, audienceLost, headphones: problem ? null : headphonesId, problem };
}

// Persistent audio bridge for web browsers so songs keep playing when a phone screen turns off
// (mobile Chrome/Safari suspend bare Web Audio contexts on lock unless routed through / anchored
// by a real <audio> element, and reusing one context + element lets autoplay start the next song
// while locked without a fresh user gesture).
let _webAudioBridge = null;
function silentWavUrl() {
  const rate = 8000, len = rate, buf = new Uint8Array(44 + len), v = new DataView(buf.buffer);
  const put = (at, s) => { for (let i = 0; i < s.length; i++) buf[at + i] = s.charCodeAt(i); };
  put(0, "RIFF"); v.setUint32(4, 36 + len, true); put(8, "WAVE"); put(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate, true); v.setUint16(32, 1, true);
  v.setUint16(34, 8, true); put(36, "data"); v.setUint32(40, len, true);
  buf.fill(128, 44);  // 8-bit unsigned PCM midpoint = silence
  let bin = "";
  for (let i = 0; i < buf.length; i++) bin += String.fromCharCode(buf[i]);
  return `data:audio/wav;base64,${btoa(bin)}`;
}
class WebAudioBridge {
  constructor() {
    this.ctx = new (window.AudioContext || window.webkitAudioContext)();
    this.master = this.ctx.createGain();
    this.onExternalPause = null;
    this.onExternalPlay = null;
    this.wantPlaying = false;
    this.isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent)
      || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    if (this.isIOS) {
      try { if (navigator.audioSession) navigator.audioSession.type = "playback"; } catch {}
      this.master.connect(this.ctx.destination);
      this.usingStream = false;
      this.el = document.createElement("audio");
      this.el.loop = true; this.el.playsInline = true; this.el.hidden = true;
      this.el.src = silentWavUrl();
      document.body.appendChild(this.el);
    } else if (typeof this.ctx.createMediaStreamDestination === "function") {
      this.dest = this.ctx.createMediaStreamDestination();
      this.master.connect(this.dest);
      this.usingStream = true;
      this.el = document.createElement("audio");
      this.el.playsInline = true; this.el.hidden = true;
      this.el.srcObject = this.dest.stream;
      document.body.appendChild(this.el);
    } else {
      this.master.connect(this.ctx.destination);
      this.usingStream = false;
      this.el = null;
    }
    if (this.el) {
      // These events come a moment later: by then it may play (or be paused) again, by the page.
      this.el.addEventListener("pause", () => { if (this.wantPlaying && this.el.paused) { this.wantPlaying = false; this.onExternalPause?.(); } });
      this.el.addEventListener("play", () => { if (!this.wantPlaying && !this.el.paused) { this.onExternalPlay?.(); } });
    }
  }
  async ensurePlaying() {
    this.wantPlaying = true;
    if (this.ctx.state === "suspended") await this.ctx.resume();
    if (!this.el || !this.el.paused) return;
    try {
      await this.el.play();
    } catch (e) {
      if (this.usingStream) {
        // Fallback to direct Web Audio destination if a browser refuses MediaStream <audio>.
        console.warn("[karaoke] background audio stream unavailable; using direct output", e);
        this.usingStream = false;
        try { this.master.disconnect(this.dest); } catch {}
        this.master.connect(this.ctx.destination);
      }
    }
  }
  pause() {
    this.wantPlaying = false;
    if (!this.el || this.el.paused) return;
    this.el.pause();
  }
}
function getWebAudioBridge() {
  if (!_webAudioBridge) _webAudioBridge = new WebAudioBridge();
  return _webAudioBridge;
}

class StemPlayer {
  // Plays instrumental + vocals in perfect sync through Web Audio, with a vocal volume.
  constructor(options) {
    this.bridge = options?.bridge || null;
    this.ctx = this.bridge ? this.bridge.ctx : new (window.AudioContext || window.webkitAudioContext)(options);
    this.gainI = this.ctx.createGain(); this.gainV = this.ctx.createGain();
    // All of it, for a fade-in: music and voice, whatever the Singer slider says.
    this.gainAll = this.ctx.createGain();
    // Screen mirroring (AirPlay) shows the picture late: the sound waits as long, this.lag seconds.
    this.lag = 0; this.lagNode = this.ctx.createDelay(10);
    this.gainAll.connect(this.lagNode);
    this.lagNode.connect(this.bridge ? this.bridge.master : this.ctx.destination);
    // The song's own sound (music and original singer) goes through `music`, where the key is
    // moved; a recorded voice through `voices`, which waits as long as moving the key takes, so
    // the two stay together.
    this.music = this.ctx.createGain(); this.voices = this.ctx.createDelay(1);
    this.gainI.connect(this.music); this.gainV.connect(this.music);
    this.music.connect(this.gainAll); this.voices.connect(this.gainAll);
    this.key = 0; this.keyDelay = 0; this.keyShift = null;
    this.fadeIn = 0;  // seconds: the next start comes up from silence (once)
    this.buffers = {}; this.sources = []; this.playing = false; this.offset = 0; this.startedAt = 0;
    this.tracks = {}; this.head = null; this.whole = null; this.headTimer = 0; this.waiting = 0;
    this.onended = null;
    this.onerror = null;  // the sound stopped by itself (see TvStemPlayer)
    this.headphones = null;  // a HeadphoneMix while the singer uses headphones
    this.taking = null;  // a VoiceTake while the singer is recorded
    this.mine = null;  // the singer's recording, played with the song: { buffer, shift (s), input }
  }
  setLag(s) { this.lag = Math.max(0, Math.min(10, s)); this.lagNode.delayTime.value = this.lag; }
  // Only route through the recording master when there's a take to mix in.
  setRecordingMix(on) {
    if (!!this.mixBus === on) return;
    if (on) this.backingLevel ??= backingGain(this.buffers.instrumental);
    this.gainAll.disconnect();
    this.mixBus = on ? mixOutput(this.ctx, this.lagNode) : null;
    this.music.gain.value = on ? this.backingLevel : 1;
    this.gainAll.connect(this.mixBus || this.lagNode);
  }
  // The song `semitones` up or down (0: as it is, nothing in the way).
  async setKey(semitones) {
    const want = Math.max(-KEY_MOST, Math.min(KEY_MOST, Math.round(semitones) || 0)), run = (this.keyRun = (this.keyRun || 0) + 1);
    const made = want ? await keyNode(this.ctx, want) : null;
    if (run !== this.keyRun) { made?.node.disconnect(); return; }  // changed again meanwhile
    this.music.disconnect();
    this.keyShift?.node.disconnect();
    this.keyShift = made; this.key = want; this.keyDelay = made ? made.latency : 0;
    if (made) { this.music.connect(made.node); made.node.connect(this.gainAll); } else this.music.connect(this.gainAll);
    this.voices.delayTime.value = this.keyDelay;
    this.headphones?.setKey?.(want);
  }
  openTracks(urls, tell, prepared) {
    return Object.fromEntries(Object.entries(urls).map(([k, url]) => {
      const progress = (got, all) => tell(k, got, all);
      const track = prepared?.tracks[k];
      if (!track || track.error) return [k, new Mp3Stream(url, k, progress)];
      track.progress = progress;
      progress(track.got, track.total);
      return [k, track];
    }));
  }
  // Decode just the playable opening. The normal whole-song decode takes over later.
  async decodeStart(tracks, from) {
    const duration = Math.max(...Object.values(tracks).map(t => t.samples / t.rate));
    const until = Math.min(duration, from + HEAD);
    const first = await Promise.all(Object.entries(tracks).map(async ([k, t]) => {
      const a = Math.max(0, t.frameAt(from) - 4), b = Math.min(t.frames, t.frameAt(until) + 1);
      await t.ready(b);
      const buffer = await this.ctx.decodeAudioData(t.bytes.slice(t.at[a], t.at[b]).buffer);
      return [k, { buffer, from: (a * MP3_FRAME - t.skip) / t.rate, until }];
    }));
    return { from, buffers: Object.fromEntries(first) };
  }
  // Downloads the tracks ({ track: its MP3 file }; tell(track, bytes so far, all bytes)) and
  // resolves once the song can start at `from` seconds: when the first HEAD seconds from there
  // are here, decoded, and the rest comes fast enough to be decoded whole before they are over
  // (see startsEarly). Else, and for files it can't read as they come, once all of it is
  // decoded. this.whole: all of it decoded, in this.buffers.
  async load(urls, tell = () => {}, from = 0, prepared = null) {
    this.tracks = this.openTracks(urls, tell, prepared);
    const tracks = Object.values(this.tracks), streams = this.tracks;
    this.whole = (async () => {
      await Promise.all(tracks.map((t) => t.finished));
      // A track's bytes go to the decoder whole (it may keep them); the pieces were copies.
      // A copy: the decoder may keep what it is given, and the start may still be read from it.
      this.buffers = Object.fromEntries(await Promise.all(Object.entries(this.tracks).map(async ([k, t]) =>
        [k, await this.ctx.decodeAudioData(t.bytes.slice(0, t.got).buffer)])));
      this.duration = Math.max(...Object.values(this.buffers).map((x) => x.duration));
      this.tracks = {};
      this.toWhole();
    })();
    this.whole.catch(() => {});  // whoever waits for it shows the error
    const head = (async () => {
      try { await Promise.all(tracks.map((t) => t.head)); } catch (e) {
        console.warn("[karaoke] the song starts once all of it is loaded", { fallback: true, why: e.message });
        return this.whole;
      }
      this.duration = Math.max(...tracks.map((t) => t.samples / t.rate));
      const until = Math.min(this.duration, from + HEAD), want = tracks.map((t) => t.frameAt(until) + 1);
      await Promise.all(tracks.map((t, i) => t.ready(want[i])));
      if (this.buffers.instrumental) return;  // all of it came first
      // The rest must be here and decoded before the start runs out (unless it plays to the end).
      const decode = 1 + this.duration / 100;
      await startsEarly(tracks, until >= this.duration - 0.01 ? this.duration - from - START_EARLY_MARGIN
        : until - from - decode - START_EARLY_MARGIN);
      const decoded = prepared?.head?.from === from ? prepared.head : await this.decodeStart(streams, from);
      if (!this.buffers.instrumental) this.head = decoded.buffers;
    })();
    await Promise.race([this.whole, head]);
  }
  // The instrumental for a short radio outro. The TV decodes just this excerpt.
  async radioBed(from, length) {
    if (this.whole) await this.whole;
    if (this.buffers.instrumental) return { buffer: this.buffers.instrumental, offset: from };
    const t = this.tracks.instrumental;
    const a = Math.max(0, t.frameAt(from) - 4), b = Math.min(t.frames, t.frameAt(from + length) + 1);
    await t.ready(b);
    const buffer = await this.ctx.decodeAudioData(t.bytes.slice(t.at[a], t.at[b]).buffer);
    return { buffer, offset: from - (a * MP3_FRAME - t.skip) / t.rate };
  }
  // Can play from `t` with what is decoded now.
  playable(t) { return !!this.buffers.instrumental || (!!this.head && t >= this.head.instrumental.from && t < this.head.instrumental.until - 1); }
  get time() {
    return Math.max(0, this.playing ? this.ctx.currentTime - this.startedAt : this.offset);
  }
  setVocals(v) { this.gainV.gain.value = v; }
  // The sound starts at `at` (the audio clock): full, or from silence over this.fadeIn seconds.
  rampUp(at) {
    const g = this.gainAll.gain;
    g.cancelScheduledValues(0);
    g.setValueAtTime(this.fadeIn > 0 ? 0 : 1, at);
    if (this.fadeIn > 0) g.linearRampToValueAtTime(1, at + this.fadeIn);
    this.fadeIn = 0;
    this.scheduleFade(at - this.offset, at);
  }
  setRadioFade(cue) {
    this.cancelFade?.();
    this.cancelFade = null;
    // Joining mid-song or seeking past the edit must never cut immediately.
    this.radioCue = cue && this.time < cue[0] / 1000 && !this.taking ? cue : null;
    if (this.playing) this.scheduleFade(this.startedAt);
  }
  scheduleFade(startedAt, playingAt) {
    if (!this.radioCue) return;
    this.cancelFade = fadeSong(this.ctx, this.gainAll, this.radioCue, startedAt, () => {
      this.cancelFade = null;
      if (!this.playing) return;
      this.pause({ keepBridge: true });
      this.offset = 0;
      this.onended?.();
    }, playingAt);
  }
  async play() {
    if (this.playing) return;
    if (this.bridge) await this.bridge.ensurePlaying();
    else if (this.ctx.state === "suspended") await this.ctx.resume();
    if (this.playing) return;  // started meanwhile (the sound was waiting for a click)
    const offset = Math.max(0, this.offset);
    this.offset = offset;
    if (!this.playable(offset)) {  // moved past what is here yet: plays once all of it is
      const wait = ++this.waiting;
      await this.whole;
      if (wait === this.waiting && !this.playing) await this.play();
      return;
    }
    const at = this.ctx.currentTime + 0.05;
    this.rampUp(at);
    this.sources = this.tracksAt(at, offset);
    if (!this.buffers.instrumental) {  // the start of the song: all of it takes over (toWhole) before it is over
      clearTimeout(this.headTimer);
      this.headTimer = setTimeout(() => {
        if (!this.playing || this.buffers.instrumental) return;
        console.warn("[karaoke] the rest of the song came late; it waits for it", { fallback: true });
        this.pause();
        this.play().catch((e) => this.onerror?.(e));
      }, (this.head.instrumental.until - offset - 0.5) * 1000);
    }
    const from = offset - (this.mine?.shift || 0);
    if (this.mine && from < this.mine.buffer.duration) {
      const s = this.ctx.createBufferSource(); s.buffer = this.mine.buffer; s.connect(this.mine.input);
      s.start(at + Math.max(0, -from), Math.max(0, from)); this.sources.push(s);
    }
    this.startedAt = at - offset; this.playing = true;
    this.taking?.started(at + this.lag, this.startedAt + this.lag);  // heard (and sung to) that late
    if (this.headphones) {
      this.headphones.ctx.resume().catch((e) => report(e, "The headphones could not start"));
      this.headphones.start();
    }
  }
  // The two tracks from song time `offset`, heard from `at` (audio clock): all of the song, or
  // its start (this.head), each through a fade so one can take over from the other.
  tracksAt(at, offset, fadeIn = 0) {
    const tracks = [["instrumental", this.gainI], ["vocals", this.gainV]].map(([k, g]) => {
      const whole = this.buffers[k], part = whole ? null : this.head[k], s = this.ctx.createBufferSource(), fade = this.ctx.createGain();
      s.buffer = whole || part.buffer; s.connect(fade); fade.connect(g); s.fade = fade;
      if (fadeIn) { fade.gain.setValueAtTime(0, at); fade.gain.linearRampToValueAtTime(1, at + fadeIn); }
      s.start(at, Math.max(0, Math.min(offset - (part ? part.from : 0), s.buffer.duration))); return s;
    });
    // Stems can differ in length. A short instrumental must never stop the singer.
    let remaining = tracks.length;
    for (const track of tracks) track.onended = () => {
      if (--remaining || !this.playing || !this.buffers.instrumental) return;
      this.stopSources(); this.playing = false; this.offset = 0; this.onended?.();
    };
    return tracks;
  }
  // All of the song is decoded while its start plays: it takes over, without a sound.
  toWhole() {
    const head = this.head;
    this.head = null;
    clearTimeout(this.headTimer);
    if (!head) return;
    // Browsers differ in the silence they leave in front of a piece (Safari takes the decoder's
    // out): all of the song goes on from what is heard, and the clock follows it.
    const at = this.ctx.currentTime + 0.1, lag = headLag(head.instrumental, this.buffers.instrumental, this.playing ? at - this.startedAt : this.offset);
    if (lag) console.info("[karaoke] the song's start was decoded a little apart; all of it goes on from what is heard", { ms: Math.round(lag * 1000) });
    this.startedAt += lag; this.offset = Math.max(0, this.offset - lag);
    if (!this.playing) return;
    const FADE = 0.02, [i, v, ...rest] = this.sources;
    for (const s of [i, v]) {
      s.onended = null;
      s.fade.gain.setValueAtTime(1, at); s.fade.gain.linearRampToValueAtTime(0, at + FADE);
      try { s.stop(at + FADE + 0.01); } catch {}
    }
    this.sources = [...this.tracksAt(at, at - this.startedAt, FADE), ...rest];
  }
  stopSources() {
    this.cancelFade?.(); this.cancelFade = null;
    clearTimeout(this.headTimer); this.taking?.stopped(this.ctx.currentTime); this.headphones?.stop();
    for (const s of this.sources) { s.onended = null; try { s.stop(); } catch {} }
    this.sources = [];
  }
  pause({ keepBridge = false } = {}) {
    this.waiting++;
    if (!this.playing) return;
    this.offset = Math.max(0, this.time); this.stopSources(); this.playing = false;
    if (this.bridge && !keepBridge) this.bridge.pause();
  }
  seek(t) {
    const was = this.playing; this.pause({ keepBridge: was });
    this.offset = Math.max(0, Math.min(t, this.duration - 0.1));
    if (was) this.play();
  }
  close({ keepBridge = false } = {}) {
    this.waiting++;
    for (const t of Object.values(this.tracks)) t.stop.abort();  // what is still coming isn't needed
    this.stopSources(); this.headphones?.close(); this.headphones = null;
    if (this.bridge) {
      try { this.gainAll.disconnect(); this.lagNode.disconnect(); } catch {}
      if (!keepBridge) this.bridge.pause();
    } else {
      this.ctx.close();
    }
  }
}

// A song's MP3 file (as Karaoke writes them: MPEG-1 layer III, a LAME "Info" frame first) as it
// downloads: where its frames start (at) is known as they come, so the song can start before all
// of it is here. skip: the encoder's and the decoder's silence in front of the song, in samples.
const MP3_FRAME = 1152, MP3_DECODER_DELAY = 529;  // samples
const MP3_KBPS = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320], MP3_HZ = [44100, 48000, 32000];
const UNREADABLE = "This song's sound can't be read. Process the song again on the computer.";
class Mp3Stream {
  // Fetches url now (name: the track, for errors; tell(bytes so far, all bytes)), or reads `bytes`.
  constructor(url, name, tell = () => {}, bytes = null) {
    this.at = []; this.pos = null; this.got = 0; this.total = 0; this.bytes = bytes; this.firstByte = 0;
    this.rate = 0; this.frames = 0; this.skip = 0; this.samples = 0; this.done = false; this.error = null;
    this.waiters = []; this.stop = new AbortController();
    this.head = new Promise((ok, no) => { this.known = { ok, no }; });  // its Info frame is read
    this.head.catch(() => {});
    if (bytes) {
      this.got = this.total = bytes.length;
      this.parse(); this.end();
      this.finished = this.error ? Promise.reject(this.error) : Promise.resolve();
    } else {
      this.progress = tell;
      this.finished = this.fetch(url, name, (got, all) => this.progress(got, all));
    }
    this.finished.catch(() => {});  // whoever waits for it shows the error
  }
  async fetch(url, name, tell) {
    try {
      const res = await fetch(url, { signal: this.stop.signal });
      if (!res.ok) throw new Error(`Could not load the ${name} track (${res.status})`);
      this.total = Number(res.headers.get("content-length")) || 0;
      tell(0, this.total);
      if (!res.body || !this.total) {
        this.bytes = new Uint8Array(await res.arrayBuffer());
        this.got = this.total = this.bytes.length; this.firstByte = performance.now();
      } else {
        this.bytes = new Uint8Array(this.total);
        const reader = res.body.getReader();
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          this.firstByte ||= performance.now();
          if (this.got + value.length > this.bytes.length) {  // more than it said
            const more = new Uint8Array(Math.max(this.bytes.length * 2, this.got + value.length));
            more.set(this.bytes.subarray(0, this.got)); this.bytes = more;
          }
          this.bytes.set(value, this.got); this.got += value.length;
          this.parse(); this.wake();
          try { tell(this.got, Math.max(this.total, this.got)); } catch (e) { console.error("[karaoke] the download's progress can't be shown", e); }
        }
        this.total = this.got;
      }
      this.parse(); this.end();
      if (this.error) throw this.error;
    } catch (e) {
      this.fail(e);
      throw e;
    }
  }
  // Reads the frames that have come in full.
  parse() {
    const b = this.bytes, got = this.got;
    if (this.pos === null) {  // after the ID3 tag
      if (got < 10) return;
      this.pos = b[0] === 0x49 && b[1] === 0x44 && b[2] === 0x33 ? 10 + ((b[6] << 21) | (b[7] << 14) | (b[8] << 7) | b[9]) : 0;
    }
    while (!this.ended && !this.error && this.pos + 4 <= got) {
      const p = this.pos, kbps = MP3_KBPS[b[p + 2] >> 4], hz = MP3_HZ[(b[p + 2] >> 2) & 3];
      if (b[p] !== 0xff || (b[p + 1] & 0xfe) !== 0xfa || !kbps || !hz) { this.ended = true; break; }  // past the song (a tag)
      const size = Math.floor((144000 * kbps) / hz) + ((b[p + 2] >> 1) & 1);
      if (p + size > got) return;
      if (this.rate) this.at.push(p);
      else this.info(p, hz);
      this.pos = p + size;
    }
  }
  // The first frame describes the file: "Info" or "Xing", how many frames, then the encoder's silence.
  info(p, hz) {
    const b = this.bytes, tag = p + ((b[p + 3] >> 6) === 3 ? 21 : 36), d = tag + 141;
    const u32 = (i) => ((b[i] << 24) | (b[i + 1] << 16) | (b[i + 2] << 8) | b[i + 3]) >>> 0;
    if (!["Info", "Xing"].includes(String.fromCharCode(...b.subarray(tag, tag + 4))) || !(u32(tag + 4) & 1)) {
      this.fail(new Error(UNREADABLE));
      return;
    }
    this.rate = hz; this.frames = u32(tag + 8);
    this.delay = (b[d] << 4) | (b[d + 1] >> 4); this.padding = ((b[d + 1] & 15) << 8) | b[d + 2];
    this.skip = this.delay + MP3_DECODER_DELAY;
    this.samples = this.frames * MP3_FRAME - this.delay - this.padding;
    this.known.ok();
  }
  end() {
    if (this.error) return;
    if (!this.rate || this.at.length < 1) { this.fail(new Error(UNREADABLE)); return; }
    this.at.push(this.pos);  // the end of the last frame
    this.frames = this.at.length - 1;  // as it is, if it was cut off
    this.samples = this.frames * MP3_FRAME - this.delay - this.padding;
    this.done = true; this.wake();
  }
  fail(e) {
    if (this.error) return;
    this.error = e; this.known.no(e); this.wake();
  }
  wake() {
    this.waiters = this.waiters.filter((w) => {
      if (this.error) w.no(this.error);
      else if (this.at.length > w.i || this.done) w.ok();
      else return true;
      return false;
    });
  }
  // Resolves once at[i] is known: all of frame i − 1 is here.
  ready(i) {
    if (this.error) return Promise.reject(this.error);
    if (this.at.length > i || this.done) return Promise.resolve();
    return new Promise((ok, no) => this.waiters.push({ i, ok, no }));
  }
  // The frame song time t (seconds) is in.
  frameAt(t) { return Math.max(0, Math.min(this.frames, Math.floor((Math.round(t * this.rate) + this.skip) / MP3_FRAME))); }
}
const radioAhead = new RadioAhead((url, name) => new Mp3Stream(url, name));
const stemUrls = id => ({ instrumental: `/media/${id}/instrumental.mp3`, vocals: `/media/${id}/vocals.mp3` });

// The frames of a whole MP3 file (tests).
function mp3Frames(bytes) {
  const t = new Mp3Stream(null, "", () => {}, bytes);
  if (t.error) throw t.error;
  return { at: t.at, rate: t.rate, skip: t.skip, samples: t.samples };
}

// How much later (seconds) the song's start decoded on its own ({ buffer, from }) is than all of
// it (an AudioBuffer), around song time t: 0 if that can't be told (silence there).
function headLag(part, whole, t) {
  const rate = whole.sampleRate, W = whole.getChannelData(0), H = part.buffer.getChannelData(0), N = 4096, MOST = 1500;
  const w0 = Math.round(t * rate), h0 = Math.round((t - part.from) * rate);
  if (w0 < 0 || w0 + N > W.length || h0 - MOST < 0 || h0 + MOST + N > H.length) return 0;
  const match = (lag) => {
    let s = 0, e1 = 0, e2 = 0;
    for (let j = 0; j < N; j++) { const x = W[w0 + j], y = H[h0 + lag + j]; s += x * y; e1 += x * x; e2 += y * y; }
    return e1 > 1e-6 && e2 > 1e-6 ? s / Math.sqrt(e1 * e2) : 0;
  };
  let best = 0, at = 0;
  for (let lag = -MOST; lag <= MOST; lag += 4) { const c = match(lag); if (c > best) { best = c; at = lag; } }
  for (let lag = at - 3; lag <= at + 3; lag++) { const c = match(lag); if (c > best) { best = c; at = lag; } }
  return best > 0.9 ? at / rate : 0;
}

// Resolves with true once the rest of these downloads (Mp3Stream) will be here within `seconds`
// at the speed they come; at once when they are all here.
const START_EARLY_MARGIN = 5;  // seconds the rest must be here before it is needed
async function startsEarly(tracks, seconds) {
  for (;;) {
    const err = tracks.find((t) => t.error)?.error;
    if (err) throw err;
    const got = tracks.reduce((n, t) => n + t.got, 0), left = tracks.reduce((n, t) => n + Math.max(0, t.total - t.got), 0);
    if (!left || tracks.every((t) => t.done)) return true;
    const took = (performance.now() - Math.min(...tracks.map((t) => t.firstByte || Infinity))) / 1000;
    if (took >= 0.25 && left / (got / took) <= seconds) return true;  // after a quarter of a second, to know the speed
    await new Promise((r) => setTimeout(r, 100));
  }
}
const HEAD = 30;  // seconds of a song decoded first, to start it while the rest comes (StemPlayer)

// For the TV: decodes a song piece by piece while it plays. Decoded at once, a song takes
// 46 MB per minute, and a TV's browser runs out of memory on a long one and crashes. The
// pieces join exactly; each fades into the next for FADE samples, where both are the same.
const STEM_RATE = 44100;  // what the vocal separation writes
// LATE_START: a piece that comes late starts this long from now, where the song is then.
const PIECE = 384 * MP3_FRAME, FADE = 441, AHEAD = 10, LATE_START = 0.05;  // samples; samples; s; s
class TvStemPlayer extends StemPlayer {
  constructor() {
    super({ sampleRate: STEM_RATE });
    this.tracks = {}; this.pieces = new Map(); this.run = 0; this.starting = false; this.next = 0;
  }
  // Resolves once the piece the song starts with (at `from` seconds) is decoded and the rest
  // of the song comes fast enough to be here before it is played (else once all of it is here).
  async load(urls, tell = () => {}, from = 0, prepared = null) {
    this.tracks = this.openTracks(urls, tell, prepared);
    const tracks = Object.values(this.tracks);
    await Promise.all(tracks.map((t) => t.head));
    if (tracks.some((t) => t.rate !== STEM_RATE)) throw new Error(UNREADABLE);
    this.samples = Math.max(...tracks.map((t) => t.samples));
    this.duration = this.samples / STEM_RATE;
    const n = Math.floor(Math.round(from * STEM_RATE) / PIECE);
    if (prepared?.head?.piece === n) this.pieces.set(n, Promise.resolve(prepared.head.buffers));
    await this.piece(n);
    await startsEarly(tracks, this.duration - from - START_EARLY_MARGIN);
  }
  async decodeStart(tracks, from) {
    const piece = Math.floor(Math.round(from * STEM_RATE) / PIECE);
    return { piece, buffers: await this.decodePiece(tracks, piece) };
  }
  decodePiece(tracks, n) {
    const decode = async ([k, t]) => {
      // MP3 frames build on the ones before them: start a few early.
      const a = Math.max(0, Math.floor((n * PIECE + t.skip) / MP3_FRAME) - 4);
      const b = Math.min(t.frames, Math.ceil(((n + 1) * PIECE + FADE + t.skip) / MP3_FRAME) + 1);
      if (a >= b) return [k, null];  // this track is shorter
      await t.ready(b);  // still coming: the song waits for it (fill)
      const buffer = await this.ctx.decodeAudioData(t.bytes.slice(t.at[a], t.at[b]).buffer);
      return [k, { buffer, from: a * MP3_FRAME - t.skip }];
    };
    return Promise.all(Object.entries(tracks).map(decode)).then(Object.fromEntries);
  }
  // Piece n of every track: { track: { buffer, from } }, from = the song's sample it starts at.
  piece(n) {
    if (!this.pieces.has(n)) {
      const p = this.decodePiece(this.tracks, n);
      p.catch(() => this.pieces.delete(n));  // whoever waits for it shows the error
      this.pieces.set(n, p);
    }
    return this.pieces.get(n);
  }
  schedule(n, piece, begin) {
    const end = Math.min((n + 1) * PIECE, this.samples), last = end === this.samples;
    const when = (sample) => this.startedAt + sample / STEM_RATE;
    // Late (the TV app was in the background, where Android runs the page's timers seldom): from
    // where the song is now, not from the piece's start, which would play over what follows.
    const first = Math.max(n * PIECE, begin), late = this.ctx.currentTime > when(first);  // its time has passed
    const start = late ? Math.max(first, Math.min(end, Math.ceil((this.ctx.currentTime + LATE_START - this.startedAt) * STEM_RATE))) : first;
    if (late) {
      console.warn("[karaoke] a piece of the song came late; it plays from where the song is", { fallback: true, piece: n, skipped: (start - first) / STEM_RATE });
      this.onskip?.((start - first) / STEM_RATE);
    }
    if (start >= end) {  // all of it is over
      this.next = n + 1;
      if (last && !this.sources.length && this.playing) { this.halt(); this.offset = 0; this.onended?.(); }
      return;
    }
    for (const [k, out] of [["instrumental", this.gainI], ["vocals", this.gainV]]) {
      if (!piece[k]) continue;
      const { buffer, from } = piece[k];
      const s = this.ctx.createBufferSource(), fade = this.ctx.createGain();
      s.buffer = buffer; s.connect(fade); fade.connect(out);
      if (start > begin) { fade.gain.setValueAtTime(0, when(start)); fade.gain.linearRampToValueAtTime(1, when(start + FADE)); }
      if (!last) { fade.gain.setValueAtTime(1, when(end)); fade.gain.linearRampToValueAtTime(0, when(end + FADE)); }
      s.start(when(start), (start - from) / STEM_RATE, (end - start + (last ? 0 : FADE)) / STEM_RATE);
      s.onended = () => {
        this.sources = this.sources.filter((x) => x !== s); fade.disconnect();
        if (last && !this.sources.length && this.playing) { this.halt(); this.offset = 0; this.onended?.(); }
      };
      this.sources.push(s);
    }
    this.next = n + 1;
    for (const k of this.pieces.keys()) if (k < n || k > n + 1) this.pieces.delete(k);
  }
  async play() {
    if (this.playing || this.starting) return;
    const run = ++this.run;
    this.starting = true;
    try {
      const begin = Math.max(0, Math.round(this.offset * STEM_RATE)), n = Math.floor(begin / PIECE);
      const [piece] = await Promise.all([this.piece(n), this.ctx.resume()]);  // fill() may have just held it
      if (run !== this.run) return;  // moved or closed meanwhile
      // On a whole sample, so the pieces are played as they are and not resampled.
      this.startedAt = (Math.ceil((this.ctx.currentTime + 0.05) * STEM_RATE) - begin) / STEM_RATE;
      this.rampUp(this.startedAt + begin / STEM_RATE);
      this.playing = true;
      this.schedule(n, piece, begin);
      this.fill(run, begin);
    } finally { if (run === this.run) this.starting = false; }
  }
  // Keeps the next pieces ready. If one is late, the song waits for it: sound, lyrics and all.
  async fill(run, begin) {
    try {
      while (run === this.run && this.next * PIECE < this.samples) {
        const n = this.next, left = () => (n * PIECE) / STEM_RATE - this.time;
        if (left() > AHEAD) { await new Promise((r) => setTimeout(r, 500)); continue; }
        let held = false;
        const late = setTimeout(() => {
          if (run !== this.run) return;
          held = true; this.ctx.suspend();
          console.warn("[karaoke] the TV is decoding too slowly; the song waits", { piece: n });
        }, Math.max(0, left() - 0.2) * 1000);
        let piece;
        try { piece = await this.piece(n); } finally { clearTimeout(late); }
        if (run !== this.run) return;
        this.schedule(n, piece, begin);
        if (held) await this.ctx.resume();
      }
    } catch (e) {
      if (run !== this.run) return;
      this.pause(); this.onerror?.(e);
    }
  }
  halt() { this.run++; this.starting = false; this.stopSources(); this.playing = false; }
  pause() { if (this.playing) this.offset = Math.max(0, this.time); this.halt(); }
  seek(t) {
    const was = this.playing || this.starting;
    this.pause();
    this.offset = Math.max(0, Math.min(t, this.duration - 0.1));
    if (was) this.play().catch((e) => this.onerror?.(e));
  }
  close() { this.run++; super.close(); this.pieces.clear(); this.tracks = {}; }
}

// Adds up downloads: returns tell(name, bytes so far, all bytes), which calls show(0…1) once
// the size of every name is known.
function tally(names, show) {
  const parts = {};
  return (name, got, total) => {
    parts[name] = [got, total];
    if (names.some((n) => !parts[n])) return;
    const sum = (i) => Object.values(parts).reduce((a, p) => a + p[i], 0);
    show(sum(1) ? sum(0) / sum(1) : 1);
  };
}

// Downloads a video of up to maxBytes completely, so it never waits for the network while it
// plays. Returns { src, ahead }: a larger one is played from the server (ahead: false).
function videoAhead(url, maxBytes, tell, signal) {
  return new Promise((resolve) => {
    const x = new XMLHttpRequest();  // not fetch: the browser keeps the file out of the page's memory
    const stream = () => { tell("video", 0, 0); resolve({ src: url, ahead: false }); };
    const failed = (why) => {
      if (signal.aborted) return;
      console.warn("[karaoke] video not loaded ahead; playing it from the server", { fallback: true, url, why });
      if (!TV) toast("The video could not be loaded before the song. It may pause while it plays.", "err");
      stream();
    };
    x.open("GET", url);
    x.responseType = "blob";
    x.onreadystatechange = () => {
      if (x.readyState !== 2 || x.status !== 200) return;
      const size = Number(x.getResponseHeader("content-length"));
      if (size && size <= maxBytes) tell("video", 0, size);
      else { x.onreadystatechange = x.onload = x.onerror = null; x.abort(); stream(); }
    };
    x.onprogress = (e) => { if (x.status === 200 && e.total) tell("video", e.loaded, e.total); };
    x.onload = () => {
      if (x.status === 200) resolve({ src: URL.createObjectURL(x.response), ahead: true });
      else failed(`status ${x.status}`);
    };
    x.onerror = () => failed("network");
    signal.addEventListener("abort", () => x.abort());
    x.send();
  });
}

// How far the video is loaded without a gap from where it plays, in seconds.
function bufferedUntil(v) {
  for (let i = 0; i < v.buffered.length; i++) {
    if (v.buffered.start(i) <= v.currentTime + 0.5 && v.currentTime <= v.buffered.end(i)) {
      return v.buffered.end(i) >= v.duration - 1 ? Infinity : v.buffered.end(i);  // to its end
    }
  }
  return v.currentTime;
}

// Keeps the (silent) video with the sound. Small differences are caught up by playing a bit
// faster or slower. A jump is for large ones: the picture freezes until it is done, longer on
// a TV than the difference itself, so it aims ahead by as much as the last one came out late,
// and jumps that don't help get rarer instead of following each other without end.
const VIDEO_OK = 0.12, VIDEO_EXACT = 0.03, VIDEO_JUMP = 1, VIDEO_RATE = 0.25;  // s; s; s; share
class VideoSync {
  constructor(video) { this.video = video; this.lead = 0; this.jumped = false; this.rest(); }
  rest() { this.pause = 2000; this.lastJump = -Infinity; }  // ms between jumps
  jump(t) {
    this.video.currentTime = Math.min(t + this.lead, this.video.duration || Infinity);
    this.jumped = true;
  }
  // The song starts or was moved to t.
  moveTo(t) { this.rest(); if (Math.abs(this.video.currentTime - t) > VIDEO_OK) this.jump(t); }
  follow(t, now) {
    const v = this.video;
    if (v.seeking || v.readyState < 3 || t >= v.duration) return;  // busy, or the video is over
    const behind = t - v.currentTime;
    if (this.jumped) { this.jumped = false; this.lead = Math.max(0, Math.min(3, this.lead + behind)); }
    if (Math.abs(behind) > VIDEO_JUMP && now - this.lastJump > this.pause) {
      this.pause = now - this.lastJump > 60000 ? 2000 : Math.min(60000, this.pause * 2);
      this.lastJump = now;
      this.jump(t);
      return;
    }
    // In steps of 5%, and left alone while it is close, so the rate isn't changed all the time.
    const rate = Math.abs(behind) < (v.playbackRate === 1 ? VIDEO_OK : VIDEO_EXACT) ? 1
      : 1 + Math.max(-VIDEO_RATE, Math.min(VIDEO_RATE, Math.ceil(Math.abs(behind) * 10) / 20 * Math.sign(behind)));
    if (v.playbackRate !== rate) v.playbackRate = rate;
  }
}

// The player's 🎧 button and panel: which output the singer's headphones and the audience
// use, the headphones' volume and timing. Remembered in this browser, as outputs belong to
// the computer it runs on. Returns { open(), close() }.
function headphonePanel(player, button, panel) {
  const saved = (k, dflt) => localStorageGet(`headphones.${k}`, dflt);
  const save = (k, v) => localStorageSet(`headphones.${k}`, v);
  let closed = false, problem = "off", devices = [], queue = Promise.resolve(), mixId = null, asked = false;
  const unsupported = !navigator.mediaDevices
    ? `The browser only allows this on the computer that runs Karaoke: open it there with <b>Open Karaoke</b> in its menu, or at <code>http://localhost:${esc(location.port)}</code>.`
    : !("setSinkId" in AudioContext.prototype) ? "This browser can't play to two outputs at once. Open Karaoke in Chrome or Edge." : "";
  const lead = (id) => Number(saved(`lead.${id}`, "0"));

  async function apply() {
    if (closed) return;
    devices = await navigator.mediaDevices.enumerateDevices();
    const name = saved("name", "Your headphones");
    const before = problem, want = pickOutputs(devices, saved("audience", ""), saved("id", ""));
    problem = want.problem;
    if (want.headphones !== mixId && player.headphones) {  // first: never leave the voice on a wrong output
      const old = player.headphones;
      player.headphones = null; mixId = null;
      await old.close();
    }
    if ((player.ctx.sinkId || "") !== want.audience) await player.ctx.setSinkId(want.audience);
    if (want.audienceLost) {
      console.warn("[karaoke] audience output missing; using the computer's default", { fallback: true });
      toast("The audience's speakers are not connected. Using the computer's own sound output.", "err");
      save("audience", "");
    }
    if (want.headphones && !player.headphones) {
      const ctx = new AudioContext();
      try { await ctx.setSinkId(want.headphones); } catch (e) { await ctx.close(); throw e; }
      if (closed) { await ctx.close(); return; }
      const mix = new HeadphoneMix(player, ctx);
      if (player.key) await mix.setKey(player.key);
      mix.gain.gain.value = Number(saved("volume", "1")); mix.lead = lead(want.headphones) / 1000;
      player.headphones = mix; mixId = want.headphones;
      if (player.playing) { await ctx.resume(); mix.start(); }
      if (before === "missing") toast(`${name} connected again`, "ok");
    }
    if (problem !== before) {
      if (problem === "missing") toast(`${name} are not connected. The original song plays there again when they are.`, "err");
      if (problem === "same") toast("The audience and the headphones use the same output. Press 🎧 and choose another one for the audience.", "err");
    }
    show();
  }
  // One change at a time; a failure is shown and the headphones stay off.
  function update() {
    queue = queue.then(apply).catch(async (e) => {
      if (closed) return;  // left the player meanwhile; its outputs are closed
      const old = player.headphones;
      player.headphones = null; mixId = null; problem = "failed";
      report(e, "Could not use that sound output");
      await old?.close().catch((err) => report(err, "Could not stop the headphones"));
      show();
    });
    return queue;
  }
  // Chrome lists the outputs (and their names) only to pages that may use the microphone.
  async function allow() {
    asked = true;
    try {
      const mic = await navigator.mediaDevices.getUserMedia({ audio: true });
      mic.getTracks().forEach((t) => t.stop());
    } catch (e) {
      report(new Error(e.name === "NotAllowedError" ? "allow the microphone for this page in the browser's address bar, then try again."
        : e.name === "NotFoundError" ? "the browser needs a microphone connected to show the sound outputs." : e.message), "Can't see your headphones");
    }
    await update();
  }

  function show() {
    button.classList.toggle("on", !!player.headphones);
    button.classList.toggle("bad", ["missing", "same", "failed"].includes(problem));
    if (panel.hidden) return;
    if (unsupported) { panel.innerHTML = `<h3>🎧 Singer's headphones</h3><p>${unsupported}</p>`; return; }
    const { real, systemId } = pickOutputs(devices, "", "");
    const id = saved("id", ""), audience = saved("audience", "");
    const option = (value, label, chosen) => `<option value="${esc(value)}" ${value === chosen ? "selected" : ""}>${esc(label)}</option>`;
    const system = real.find((d) => d.deviceId === systemId);
    panel.innerHTML = `<h3>🎧 Singer's headphones</h3>
      <p class="muted small">The singer hears the original song with the voice. The audience hears the music, with as much of the voice as 🎤 Singer allows.</p>
      ${real.length ? `<label>Headphones <select data-hp="id">${option("", "Off", id)}${real.map((d) => option(d.deviceId, d.label, id)).join("")}
          ${id && !real.some((d) => d.deviceId === id) ? option(id, `${saved("name", "Headphones")} (not connected)`, id) : ""}</select></label>
        <label>Audience <select data-hp="audience">${option("", `Computer's choice${system ? ` (${system.label})` : ""}`, audience)}${real.map((d) => option(d.deviceId, d.label, audience)).join("")}</select></label>
        ${problem === "same" ? `<div class="notice">Both use the same output, so the headphones are off. Choose another output for the audience.</div>` : ""}
        ${problem === "missing" ? `<div class="notice">These headphones are not connected.</div>` : ""}
        ${problem === "failed" ? `<div class="notice err">That output could not be used. Choose it again or pick another one.</div>` : ""}
        ${id ? `<label>Volume <input type="range" data-hp="volume" min="0" max="100" value="${Math.round(Number(saved("volume", "1")) * 100)}"></label>
        <div class="hp-lead" title="If the headphones are behind the speakers (Bluetooth), play them earlier">Timing
          <span><button data-lead="-10">Later</button> <b>${lead(id)} ms</b> <button data-lead="10">Earlier</button></span></div>` : ""}`
      : asked ? `<p>The browser doesn't list this device's sound outputs, so it can't play the song to two of them at once. The singer's headphones work in Chrome or Edge on a computer, with the headphones and the speakers both connected to it.</p>`
      : `<p>To find your headphones, the browser asks for the <b>microphone</b>: it shows sound outputs only to pages that may use it. Karaoke doesn't listen or record.</p>
        <button class="primary" data-hp-allow>Find my headphones</button>`}`;
  }
  panel.onchange = (e) => {
    const k = e.target.dataset.hp;
    if (k !== "id" && k !== "audience") return;
    save(k, e.target.value);
    if (k === "id") save("name", devices.find((d) => d.deviceId === e.target.value)?.label || "");
    problem = problem === "failed" ? "off" : problem;
    update();
  };
  panel.oninput = (e) => {
    if (e.target.dataset.hp !== "volume") return;
    save("volume", String(e.target.value / 100));
    if (player.headphones) player.headphones.gain.gain.value = e.target.value / 100;
  };
  panel.onclick = (e) => {
    const by = e.target.closest("[data-lead]")?.dataset.lead;
    if (by) {
      const id = saved("id", ""), ms = Math.max(-500, Math.min(500, lead(id) + Number(by)));
      save(`lead.${id}`, String(ms));
      if (player.headphones) { player.headphones.lead = ms / 1000; player.headphones.start(); }
      show();
    }
    if (e.target.closest("[data-hp-allow]")) allow();
  };
  button.onclick = () => { panel.hidden = !panel.hidden; show(); };
  if (!unsupported) {
    navigator.mediaDevices.addEventListener("devicechange", update);
    update();
  }
  return {
    isOpen: () => !panel.hidden,
    hide: () => { panel.hidden = true; },
    close: () => { closed = true; navigator.mediaDevices?.removeEventListener("devicechange", update); },
  };
}

// ---------- recording the singer ----------
// All-in-one studio vocal packs (Settings → Recording; config.py lists the same keys).
// Each pack combines auto-leveling, sculpted EQ + de-essing, dual-stage vocal compression,
// analog tube/tape warmth, stereo micro-doubler, Abbey-Road shaped reverb, and musical echo so
// raw phone or regular microphone recordings sit naturally in a mastered karaoke track.
const VOICE_EFFECTS = {
  studio: {
    label: "Studio Pop",
    desc: "Clear, warm, radio-ready studio sound that fits almost any song.",
    eq: [["highpass", 85, 0.7, 0], ["peaking", 280, 1.1, -1.8],
         ["peaking", 3200, 0.9, 1.8], ["highshelf", 10500, 0.7, 1.5]],
    comp: { fast: [-12, 3, 0.003, 0.07], smooth: [-20, 1.8, 0.02, 0.22], trim: 0.96 },
    warmth: 0.18,
    doubler: { share: 0.07, l: 0.011, r: 0.019, rate: 0.55, depth: 0.0004 },
    reverb: { seconds: 1.5, preDelay: 0.024, damp: 0.48, share: 0.22, hp: 260, lp: 5800 },
    echo: { left: 0.28, right: 0.42, keep: 0.2, share: 0.045, lp: 3000 },
  },
  warm: {
    label: "Warm Ballad",
    desc: "Rich, velvety, intimate tone — great for slow and emotional songs.",
    eq: [["highpass", 75, 0.7, 0], ["peaking", 210, 0.9, 2], ["peaking", 420, 1.2, -2],
         ["peaking", 2800, 1.0, 1.5], ["peaking", 6500, 2.0, -3.5], ["highshelf", 9500, 0.7, 1.5]],
    comp: { fast: [-13, 3, 0.005, 0.09], smooth: [-21, 1.9, 0.025, 0.28], trim: 0.94 },
    warmth: 0.48,
    doubler: { share: 0.12, l: 0.013, r: 0.022, rate: 0.45, depth: 0.00035 },
    reverb: { seconds: 2.3, preDelay: 0.034, damp: 0.72, share: 0.32, hp: 220, lp: 4200 },
    echo: { left: 0.36, right: 0.54, keep: 0.25, share: 0.12, lp: 2400 },
  },
  bright: {
    label: "Pop Star",
    desc: "Crisp, wide, upfront vocal with stereo doubler for upbeat songs.",
    eq: [["highpass", 100, 0.7, 0], ["peaking", 260, 1.0, -3.5], ["peaking", 3800, 0.85, 4],
         ["peaking", 7200, 2.5, -2.5], ["highshelf", 11000, 0.7, 4.5]],
    comp: { fast: [-11, 3.5, 0.002, 0.055], smooth: [-19, 2, 0.015, 0.18], trim: 0.95 },
    warmth: 0.38,
    doubler: { share: 0.26, l: 0.012, r: 0.021, rate: 0.7, depth: 0.00055 },
    reverb: { seconds: 1.35, preDelay: 0.018, damp: 0.35, share: 0.2, hp: 320, lp: 7000 },
    echo: { left: 0.24, right: 0.36, keep: 0.24, share: 0.14, lp: 3600 },
  },
  stage: {
    label: "Live Stage",
    desc: "Punchy live-venue presence with tight slapback and room ambience.",
    eq: [["highpass", 105, 0.7, 0], ["peaking", 300, 1.1, -2.5], ["peaking", 2200, 0.9, 3.5],
         ["peaking", 6600, 2.0, -2], ["highshelf", 10000, 0.7, 2]],
    comp: { fast: [-12, 3.5, 0.003, 0.06], smooth: [-20, 2, 0.018, 0.2], trim: 0.95 },
    warmth: 0.35,
    reverb: { seconds: 1.75, preDelay: 0.02, damp: 0.52, share: 0.28, hp: 280, lp: 5200 },
    echo: { time: 0.11, keep: 0.12, share: 0.2, lp: 3200 },
  },
  hall: {
    label: "Concert Hall",
    desc: "Grand, soaring vocal in a spacious symphonic hall.",
    eq: [["highpass", 85, 0.7, 0], ["peaking", 260, 1.0, -2], ["peaking", 3200, 0.9, 2.5],
         ["peaking", 6800, 2.2, -2.5], ["highshelf", 10000, 0.7, 2.5]],
    comp: { fast: [-12, 3, 0.004, 0.08], smooth: [-20, 1.8, 0.022, 0.24], trim: 0.95 },
    warmth: 0.3,
    doubler: { share: 0.16, l: 0.014, r: 0.023, rate: 0.4, depth: 0.0004 },
    reverb: { seconds: 3.4, preDelay: 0.045, damp: 0.62, share: 0.42, hp: 240, lp: 4800 },
  },
  echo: {
    label: "Dreamy Echo",
    desc: "Lush stereo repeating echoes drifting into a silky hall.",
    eq: [["highpass", 90, 0.7, 0], ["peaking", 280, 1.0, -2.5], ["peaking", 3300, 0.9, 2.5],
         ["peaking", 6800, 2.0, -3], ["highshelf", 10000, 0.7, 2.5]],
    comp: { fast: [-12, 3, 0.003, 0.07], smooth: [-20, 1.8, 0.02, 0.22], trim: 0.95 },
    warmth: 0.35,
    doubler: { share: 0.14, l: 0.012, r: 0.02, rate: 0.5, depth: 0.0004 },
    reverb: { seconds: 2.0, preDelay: 0.028, damp: 0.6, share: 0.24, hp: 260, lp: 4800 },
    echo: { left: 0.34, right: 0.51, keep: 0.36, share: 0.32, lp: 2800 },
  },
  vintage: {
    label: "Warm Vintage",
    desc: "Classic analog tape warmth, cozy retro tone and tape slapback.",
    eq: [["highpass", 130, 0.8, 0], ["peaking", 320, 0.9, 2.5], ["peaking", 1800, 0.85, 3],
         ["lowpass", 7500, 0.7, 0]],
    comp: { fast: [-14, 3.5, 0.004, 0.08], smooth: [-22, 2, 0.02, 0.25], trim: 0.98 },
    warmth: 0.72,
    reverb: { seconds: 1.3, preDelay: 0.016, damp: 0.82, share: 0.24, hp: 320, lp: 3200 },
    echo: { time: 0.125, keep: 0.18, share: 0.24, lp: 2200 },
  },
  soft: {
    label: "Soft & Full",
    desc: "Forgiving: warm, smooth and doubled in a soft hall, so a rough or shaky voice sounds full and easy.",
    eq: [["highpass", 110, 0.7, 0], ["peaking", 240, 1.0, 1.5], ["peaking", 520, 1.2, -2],
         ["peaking", 3000, 1.1, -2.5], ["peaking", 5200, 1.6, 1], ["lowpass", 9000, 0.7, 0]],
    comp: { fast: [-15, 4, 0.003, 0.08], smooth: [-23, 2.3, 0.02, 0.3], trim: 0.95 },
    warmth: 0.42,
    doubler: { share: 0.32, l: 0.014, r: 0.024, rate: 0.5, depth: 0.0005 },
    reverb: { seconds: 2.6, preDelay: 0.03, damp: 0.7, share: 0.38, hp: 240, lp: 4500 },
    echo: { left: 0.3, right: 0.45, keep: 0.25, share: 0.12, lp: 2600 },
  },
  none: {
    label: "No effects (Raw)",
    desc: "Your original microphone recording, completely untouched.",
  },
};

// Soft asymmetric tube/tape saturation curve: unity gain at quiet levels, warm even+odd harmonics
// and gentle peak rounding when singing loud.
function warmthCurve(drive) {
  const n = 2048, curve = new Float32Array(n), k = Math.max(0.2, drive * 3.2);
  for (let i = 0; i < n; i++) {
    const x = (i * 2) / (n - 1) - 1;
    const y = Math.tanh(k * (x + 0.05 * x * x)) / k;
    curve[i] = Math.max(-1, Math.min(1, y));
  }
  return curve;
}

// Studio-shaped stereo reverb impulse: clean pre-delay, stereo early reflections, and a dense tail
// whose highs soften over time like a real room or plate. Deterministic so preview = download.
function roomSound(ctx, seconds, { preDelay = 0.02, damp = 0.55, earlyShare = 0.4 } = {}) {
  const rate = ctx.sampleRate, n = Math.ceil(seconds * rate);
  const pre = Math.min(n - 1, Math.round(preDelay * rate));
  const room = ctx.createBuffer(2, n, rate);
  let x = 0x9e3779b9;
  const rand = () => { x ^= x << 13; x ^= x >>> 17; x ^= x << 5; return (x >>> 0) / 2147483648 - 1; };
  const taps = [
    [[0.006, 0.72], [0.014, -0.58], [0.023, 0.45], [0.034, -0.34], [0.047, 0.25]],
    [[0.009, -0.68], [0.018, 0.55], [0.029, -0.42], [0.041, 0.31], [0.053, -0.22]],
  ];
  const fade = Math.max(1, Math.round(0.02 * rate));
  const baseAlpha = Math.max(0.08, Math.min(0.95, 1 - damp * 0.82));
  const tailLen = Math.max(1, n - pre);
  for (let c = 0; c < 2; c++) {
    const d = room.getChannelData(c);
    let lp = 0, energy = 0;
    for (let i = pre; i < n; i++) {
      const p = (i - pre) / tailLen;
      const env = Math.min(1, (i - pre) / fade) * Math.exp(-6.9 * p);
      const alpha = Math.max(0.04, baseAlpha * (1 - 0.65 * p));
      lp += alpha * (rand() - lp);
      const s = lp * env;
      d[i] = s;
      energy += s * s;
    }
    const norm = energy > 0 ? Math.sqrt((rate * 0.035) / energy) : 1;
    for (let i = pre; i < n; i++) d[i] *= norm;
    for (const [dt, amp] of taps[c]) {
      const idx = pre + Math.round(dt * rate);
      if (idx < n) d[idx] += amp * earlyShare * 0.35;
    }
  }
  return room;
}

// The pack `name` as Web Audio nodes: { input, output, dispose() }.
// `amount` scales ambient sends (reverb/echo/doubler; 1 = default pack balance); `level` applies
// auto-leveling gain before the vocal chain so quiet phone mics hit compression properly.
function voiceChain(ctx, name, amount = 1, level = 1) {
  const fx = VOICE_EFFECTS[name] || VOICE_EFFECTS.none;
  const input = ctx.createGain(), output = ctx.createGain();
  const lfos = [];
  const dispose = () => {
    for (const o of lfos) { try { o.stop(); } catch {} try { o.disconnect(); } catch {} }
    try { input.disconnect(); } catch {}
    try { output.disconnect(); } catch {}
  };
  if (!fx.eq && !fx.comp && !fx.warmth && !fx.reverb && !fx.echo && !fx.doubler) {
    input.connect(output);
    return { input, output, dispose };
  }
  input.gain.value = level;
  let last = input;
  const add = (node) => { last.connect(node); last = node; return node; };
  const filter = (type, hz, q = 0.7, db = 0) => {
    const f = ctx.createBiquadFilter();
    f.type = type; f.frequency.value = hz;
    // Web Audio high/low-pass Q is in dB. A linear 0.7 here would cause a resonant bump.
    f.Q.value = type === "highpass" || type === "lowpass" ? 20 * Math.log10(q) : q;
    f.gain.value = db;
    return f;
  };
  for (const [type, hz, q, db] of fx.eq || []) add(filter(type, hz, q, db));
  if (fx.comp) {
    // Both compressors already add makeup gain. Trim before the shaper so vowels
    // keep their dynamics and only the loudest peaks pick up noticeable warmth.
    const [ft, fr, fa, frel] = fx.comp.fast;
    const c1 = add(ctx.createDynamicsCompressor());
    c1.threshold.value = ft; c1.knee.value = 8; c1.ratio.value = fr; c1.attack.value = fa; c1.release.value = frel;
    const [st, sr, sa, srel] = fx.comp.smooth;
    const c2 = add(ctx.createDynamicsCompressor());
    c2.threshold.value = st; c2.knee.value = 18; c2.ratio.value = sr; c2.attack.value = sa; c2.release.value = srel;
    add(ctx.createGain()).gain.value = fx.comp.trim;
  }
  if (fx.warmth) {
    const shaper = add(ctx.createWaveShaper());
    shaper.curve = warmthCurve(fx.warmth);
    shaper.oversample = "2x";
    add(filter("highpass", 40, 0.7, 0));  // removes any tiny DC offset from asymmetric tube warmth
  }
  last.connect(output);
  // Subtle stereo vocal doubler (micro-shifted L/R with slow opposite LFO modulation)
  if (fx.doubler && amount > 0) {
    const { share, l, r, rate, depth } = fx.doubler;
    const hp = filter("highpass", 240, 0.7), lp = filter("lowpass", 6200, 0.7);
    const dL = ctx.createDelay(0.1), dR = ctx.createDelay(0.1);
    dL.delayTime.value = l; dR.delayTime.value = r;
    const lfo = ctx.createOscillator(), depthL = ctx.createGain(), depthR = ctx.createGain();
    lfo.type = "sine"; lfo.frequency.value = rate;
    depthL.gain.value = depth; depthR.gain.value = -depth;
    lfo.connect(depthL); depthL.connect(dL.delayTime);
    lfo.connect(depthR); depthR.connect(dR.delayTime);
    lfo.start(0); lfos.push(lfo);
    const merge = ctx.createChannelMerger(2), wet = ctx.createGain();
    wet.gain.value = share * amount;
    last.connect(hp); hp.connect(lp);
    lp.connect(dL); lp.connect(dR);
    dL.connect(merge, 0, 0); dR.connect(merge, 0, 1);
    merge.connect(wet); wet.connect(output);
  }
  // Abbey-Road shaped reverb: high-passed & low-passed send so space is warm, never muddy or hissy
  if (fx.reverb && amount > 0) {
    const { seconds, preDelay, damp, share, hp = 260, lp = 5500 } = fx.reverb;
    const sendHp = filter("highpass", hp, 0.7), sendLp = filter("lowpass", lp, 0.7);
    const room = ctx.createConvolver(), wet = ctx.createGain();
    room.buffer = roomSound(ctx, seconds, { preDelay, damp });
    wet.gain.value = share * amount;
    last.connect(sendHp); sendHp.connect(sendLp); sendLp.connect(room); room.connect(wet); wet.connect(output);
  }
  // Musical stereo ping-pong or warm mono slapback echo
  if (fx.echo && amount > 0) {
    const { time, left, right, keep, share, lp = 3200 } = fx.echo;
    const sendHp = filter("highpass", 320, 0.7), wet = ctx.createGain();
    wet.gain.value = share * amount;
    last.connect(sendHp);
    if (left && right) {
      const dL = ctx.createDelay(2), dR = ctx.createDelay(2);
      const dullL = filter("lowpass", lp, 0.7), dullR = filter("lowpass", lp, 0.7);
      const fbL = ctx.createGain(), fbR = ctx.createGain(), merge = ctx.createChannelMerger(2);
      dL.delayTime.value = left; dR.delayTime.value = right;
      fbL.gain.value = keep; fbR.gain.value = keep;
      sendHp.connect(dL);
      dL.connect(dullL); dullL.connect(merge, 0, 0); dullL.connect(fbL); fbL.connect(dR);
      dR.connect(dullR); dullR.connect(merge, 0, 1); dullR.connect(fbR); fbR.connect(dL);
      merge.connect(wet); wet.connect(output);
    } else {
      const delay = ctx.createDelay(2), dull = filter("lowpass", lp, 0.7), back = ctx.createGain();
      delay.delayTime.value = time; back.gain.value = keep;
      sendHp.connect(delay); delay.connect(dull); dull.connect(back); back.connect(delay);
      dull.connect(wet); wet.connect(output);
    }
  }
  return { input, output, dispose };
}

// ---------- auto-tune ----------
// Pulls each note of the recorded voice onto the nearest note of the song: the notes the original
// singer sings (their own track), so a song in a Persian mode keeps its quarter tones. Where the
// original sings near what was sung, the note they sing is the one aimed for. Natural moves each
// note as a whole and keeps the singer's own vibrato and slides; Strong holds every moment on the
// note, the robotic pop sound. Runs in its own thread (tuneVoice is sent to a Worker, so it uses
// nothing from outside itself).
const TUNE_MODES = {
  off: { label: "Off" },
  natural: { label: "Natural", desc: "Each note lands on the song's note; your vibrato and slides stay." },
  strong: { label: "Strong", desc: "Every moment held exactly on the note: the robotic pop sound." },
  follow: { label: "Follow the melody", desc: "Every note goes to the original singer's note, in your own voice and octave: even a wrong note comes out right." },
};
const TUNE_RATE = 12000;
// Help me sing: for a singer who isn't sure of their voice. Every note follows the original
// singer's melody, each line starts with theirs, a soft harmony sings along, the forgiving Soft &
// Full pack is used and the original singer stays faintly under the voice (at least this loud).
const HELP_DESC = "For when your voice needs help: every note follows the original singer's melody, each line starts with theirs, a soft harmony sings along and the Soft & Full pack smooths your voice.";  // the voices are listened to at about this rate for their notes
// job: { voice: Float32Array (the take, rate), rate, ref: Float32Array (the original singer, mono,
// ref_rate ≈ TUNE_RATE), ref_rate, mode: "natural" | "strong" | "follow", harmony: also a second
// voice a third above }. Returns { voice, harmony, notes } where voice is the tuned take (same
// length), harmony the second voice (or null) and notes says what it did.
// Follow: where the original singer sings, their note is the one aimed for however far off what
// was sung is (in the singer's own octave, decided for each phrase), so a wrong note comes out as
// the melody.
function tuneVoice({ voice, rate, ref, ref_rate: refRate, mode, harmony = false, key = 0 }) {
  const HOP = 0.01, FMIN = 70, FMAX = 1000;
  const cents = (f) => 1200 * Math.log2(f / 440);
  // Each HOP's pitch in cents from A4, NaN where there is none (silence, breath, consonants): YIN.
  function pitches(x, sr, hop) {
    const W = Math.round(0.025 * sr), tMin = Math.floor(sr / FMAX), tMax = Math.ceil(sr / FMIN);
    const n = Math.max(0, Math.floor((x.length - W - tMax - 2) / hop) + 1), out = new Float32Array(n).fill(NaN);
    const rms = new Float32Array(n);
    for (let f = 0; f < n; f++) {
      let s = 0;
      for (let j = f * hop, e = j + W; j < e; j++) s += x[j] * x[j];
      rms[f] = Math.sqrt(s / W);
    }
    const loud = Float32Array.from(rms).sort()[Math.floor(n * 0.95)] || 0, gate = Math.max(0.002, loud * 0.06);
    const d = new Float64Array(tMax + 2);
    for (let f = 0; f < n; f++) {
      if (rms[f] < gate) continue;
      const a = f * hop;
      for (let t = 1; t <= tMax + 1; t++) {
        let s = 0;
        for (let j = a, e = a + W; j < e; j++) { const v = x[j] - x[j + t]; s += v * v; }
        d[t] = s;
      }
      let sum = 0, best = -1;
      for (let t = 1; t <= tMax + 1; t++) { sum += d[t]; d[t] = sum > 0 ? (d[t] * t) / sum : 1; }
      for (let t = tMin; t <= tMax; t++) {
        if (d[t] < 0.15) { while (t + 1 <= tMax && d[t + 1] < d[t]) t++; best = t; break; }
      }
      if (best < 0) continue;
      const p = d[best - 1], q = d[best], r = d[best + 1], div = p - 2 * q + r;
      const tau = best + (div > 0 ? (0.5 * (p - r)) / div : 0);
      out[f] = cents(sr / tau);
    }
    // One odd frame (an octave slip) is taken out: the middle of each three.
    const med = Float32Array.from(out);
    for (let f = 1; f + 1 < n; f++) {
      const v = [out[f - 1], out[f], out[f + 1]];
      if (v.some(Number.isNaN)) continue;
      v.sort((u, w) => u - w); med[f] = v[1];
    }
    return med;
  }
  const down = Math.max(1, Math.round(rate / TUNE_RATE)), lowRate = rate / down;
  const low = new Float32Array(Math.floor(voice.length / down));
  for (let i = 0; i < low.length; i++) { let s = 0; for (let j = 0; j < down; j++) s += voice[i * down + j]; low[i] = s / down; }
  const hop = Math.round(HOP * lowRate), sung = pitches(low, lowRate, hop);
  const refHop = Math.round(HOP * refRate), orig = ref ? pitches(ref, refRate, refHop) : new Float32Array(0);
  if (key) for (let f = 0; f < orig.length; f++) orig[f] += key;  // sung with the song moved `key` cents
  const origAt = (t) => orig[Math.round(t / HOP)];

  // The song's notes near each moment: where the original singer's pitch most often sits, in 10
  // cent steps of the octave, over ±15 s (a song may change key), and over the whole song.
  const BINS = 120, BLOCK = 5, SPAN = 3, blocks = Math.ceil((orig.length * HOP) / BLOCK) + 1;
  const hist = Array.from({ length: blocks }, () => new Float32Array(BINS)), all = new Float32Array(BINS);
  let voiced = 0;
  orig.forEach((c, f) => {
    if (Number.isNaN(c)) return;
    const b = Math.round((((c % 1200) + 1200) % 1200) / 10) % BINS;
    hist[Math.floor((f * HOP) / BLOCK)][b]++; all[b]++; voiced++;
  });
  const CHROMATIC = Array.from({ length: 12 }, (_, i) => i * 100);
  function peaks(h) {
    const sm = new Float32Array(BINS), K = [1, 2, 3, 2, 1];
    for (let b = 0; b < BINS; b++) for (let k = -2; k <= 2; k++) sm[b] += K[k + 2] * h[(b + k + BINS) % BINS];
    const top = Math.max(...sm), found = [];
    for (let b = 0; b < BINS; b++) {
      const v = sm[b];
      if (v >= top * 0.12 && v >= sm[(b + 1) % BINS] && v > sm[(b - 1 + BINS) % BINS]) found.push({ c: b * 10, v });
    }
    found.sort((u, w) => w.v - u.v);
    const kept = [];
    for (const p of found) if (kept.every((k) => Math.min(Math.abs(k - p.c), 1200 - Math.abs(k - p.c)) >= 60)) kept.push(p.c);
    return kept.sort((u, w) => u - w);
  }
  const whole = voiced >= 200 ? peaks(all) : CHROMATIC;
  const scales = hist.map((_, i) => {
    const h = new Float32Array(BINS);
    let n = 0;
    for (let j = Math.max(0, i - SPAN); j <= Math.min(blocks - 1, i + SPAN); j++) for (let b = 0; b < BINS; b++) { h[b] += hist[j][b]; n += hist[j][b]; }
    if (n < 150) return whole;
    for (let b = 0; b < BINS; b++) h[b] += (all[b] * n * 0.25) / Math.max(1, voiced);
    return peaks(h);
  });
  const nearest = (c, scale) => {
    const k = Math.floor(c / 1200) * 1200;
    let best = Infinity;
    for (const s of scale) for (const o of [k - 1200, k, k + 1200]) if (Math.abs(o + s - c) < Math.abs(best - c)) best = o + s;
    return best;
  };

  // Where each moment is moved to, in cents (0 where nothing is sung).
  const n = sung.length, shift = new Float32Array(n), target = new Float32Array(n).fill(NaN);
  let prev = NaN, guided = 0, notes = 0;
  // Follow: the octave the original singer is moved to, for each phrase (what is sung with less
  // than 0.3 s of pause), where the singer's notes sit nearest the original's.
  const follow = mode === "follow" && orig.length > 0, octave = new Float32Array(n), bias = new Float32Array(n);
  for (let f = 0; follow && f < n;) {
    if (Number.isNaN(sung[f])) { f++; continue; }
    let e = f, gap = 0;
    for (let g = f; g < n; g++) { if (!Number.isNaN(sung[g])) { e = g; gap = 0; } else if (++gap > 30) break; }
    const diffs = [];
    for (let g = f; g <= e; g++) {
      const m = origAt(g * HOP);
      if (!Number.isNaN(sung[g]) && m !== undefined && !Number.isNaN(m)) diffs.push(sung[g] - m);
    }
    diffs.sort((a, b) => a - b);
    octave.fill(diffs.length ? 1200 * Math.round(diffs[diffs.length >> 1] / 1200) : 0, f, e + 1);
    f = e + 1;
  }
  // How far off the singer is, beside the octave, over the second around each moment (a singer
  // drifts): the middle of what was sung less the original's note.
  if (follow) {
    const off = new Float32Array(n).fill(NaN);
    for (let f = 0; f < n; f++) {
      const m = origAt(f * HOP);
      if (!Number.isNaN(sung[f]) && m !== undefined && !Number.isNaN(m)) off[f] = sung[f] - m - octave[f];
    }
    for (let f = 0; f < n; f++) {
      if (Number.isNaN(sung[f])) continue;
      const near = [];
      for (let g = Math.max(0, f - 50); g <= Math.min(n - 1, f + 50); g++) if (!Number.isNaN(off[g])) near.push(off[g]);
      near.sort((a, b) => a - b);
      bias[f] = near.length ? near[near.length >> 1] : 0;
    }
  }
  // Which moment of the original each moment sung is: the whole take lined up with the original
  // (dynamic time warping, at most 0.4 s apart), by the shape of the melody (how far off it is
  // sung taken away), so a line sung a little early or late, or a syllable held longer, follows
  // the original's note for that syllable.
  const matched = new Int32Array(n).fill(-1);
  if (follow) {
    const BAND = 40, W = 2 * BAND + 1, cost = new Float32Array(n * W).fill(Infinity), from = new Uint8Array(n * W);
    const local = (i, j) => {
      const m = j >= 0 && j < orig.length ? orig[j] : NaN, a = Number.isNaN(sung[i]), b = Number.isNaN(m);
      if (a && b) return 0;
      if (a || b) return 1.5;
      return Math.min(Math.abs(sung[i] - bias[i] - octave[i] - m), 400) / 100;
    };
    for (let i = 0; i < n; i++) {
      for (let k = 0; k < W; k++) {
        const j = i + k - BAND;
        if (j < 0) continue;
        const c = local(i, j);
        if (i === 0) { cost[k] = c + Math.abs(k - BAND) * 0.3; continue; }
        // From (i−1, j−1): the same slot; (i−1, j): one slot on; (i, j−1): one slot back.
        let best = cost[(i - 1) * W + k], how = 0;
        if (k + 1 < W && cost[(i - 1) * W + k + 1] + 1.5 < best) { best = cost[(i - 1) * W + k + 1] + 1.5; how = 1; }
        if (k > 0 && cost[i * W + k - 1] + 1.5 < best) { best = cost[i * W + k - 1] + 1.5; how = 2; }
        cost[i * W + k] = best + c; from[i * W + k] = how;
      }
    }
    let k = BAND;
    for (let q = 0; q < W; q++) if (cost[(n - 1) * W + q] + Math.abs(q - BAND) * 0.3 < cost[(n - 1) * W + k] + Math.abs(k - BAND) * 0.3) k = q;
    for (let i = n - 1; i >= 0;) {
      if (matched[i] < 0) matched[i] = i + k - BAND;
      const how = from[i * W + k];
      if (how === 0) i--;
      else if (how === 1) { i--; k++; }
      else k--;
    }
  }
  for (let f = 0; f < n; f++) {
    if (Number.isNaN(sung[f])) { prev = NaN; continue; }
    const near = [];  // what is sung around now (±40 ms): a glide into a note doesn't decide it
    for (let g = Math.max(0, f - 4); g <= Math.min(n - 1, f + 4); g++) if (!Number.isNaN(sung[g])) near.push(sung[g]);
    near.sort((a, b) => a - b);
    const u = near[near.length >> 1];
    const t = f * HOP, scale = scales[Math.min(scales.length - 1, Math.floor(t / BLOCK))] || whole;
    let aim = u, followed = false;
    if (follow) {  // the original's note for this moment, as lined up
      const m = orig[matched[f]];
      if (m !== undefined && !Number.isNaN(m)) { aim = m + octave[f]; followed = true; guided++; }
    }
    for (let dt = 0; !followed && dt <= 0.15; dt += HOP) {  // the original singer's note, if they sing near this
      const m = [origAt(t - dt), origAt(t + dt)].find((x) => x !== undefined && !Number.isNaN(x));
      if (m === undefined) continue;
      const o = m + 1200 * Math.round((u - m) / 1200);
      if (Math.abs(o - u) <= 250) { aim = o; guided++; }
      break;
    }
    // Follow: the original singer's own line, with their slides and ornaments (it is in tune).
    let goal = followed ? aim : nearest(aim, scale);
    if (followed) { /* as they sing it */ }
    else if (!Number.isNaN(prev) && Math.abs(u - prev) < Math.min(50, Math.abs(u - goal) + 15)) goal = prev;  // hold the note
    if (goal !== prev) notes++;
    target[f] = prev = goal;
  }
  // Natural: the note's middle (its pitch over 150 ms) is moved, so vibrato stays. Strong: each
  // moment. Follow: over 70 ms, so an unsteady voice is steadied but doesn't sound robotic; and as
  // far as a fifth (Natural and Strong: a minor third).
  const half = mode === "strong" ? 0 : mode === "follow" ? 3 : 7, most = mode === "follow" ? 700 : 300;
  const third = new Float32Array(n);  // harmony: the scale's note about a third above the target
  for (let f = 0; f < n; f++) {
    if (Number.isNaN(target[f])) continue;
    let s = 0, k = 0;
    for (let g = f - half; g <= f + half; g++) if (g >= 0 && g < n && !Number.isNaN(sung[g])) { s += sung[g]; k++; }
    shift[f] = Math.max(-most, Math.min(most, target[f] - s / k));
    if (harmony) {
      const scale = scales[Math.min(scales.length - 1, Math.floor((f * HOP) / BLOCK))] || whole;
      const up = nearest(target[f] + 380, scale);
      third[f] = up - target[f] >= 250 && up - target[f] <= 450 ? up - target[f] : 400;
    }
  }
  // Smoothly: Natural glides onto a note in about 50 ms, Strong in about 10; from and to 0 at the
  // edges of what is sung.
  const keep = mode === "strong" ? 0.3 : mode === "follow" ? 0.55 : 0.8;
  for (const x of harmony ? [shift, third] : [shift]) {
    for (let f = 1; f < n; f++) x[f] = keep * x[f - 1] + (1 - keep) * x[f];
    for (let f = n - 2; f >= 0; f--) x[f] = keep * x[f + 1] + (1 - keep) * x[f];
  }

  // TD-PSOLA: the voice cut into grains two periods long, laid back closer together (higher) or
  // further apart (lower), each where it was in time.
  const mid = Math.round(0.0125 * lowRate);  // a frame's pitch is that of its middle
  const frames = (i) => Math.min(n - 1, Math.max(0, Math.round((i / down - mid) / hop)));
  const period = (i) => { const c = sung[frames(i)]; return Number.isNaN(c) ? Math.round(rate * 0.005) : Math.round(rate / (440 * 2 ** (c / 1200))); };
  const marks = [], periods = [], hann = new Map();
  for (let a = 0; a < voice.length;) { const p = Math.max(16, period(a)); marks.push(a); periods.push(p); a += p; }
  function psola(cents) {
    const out = new Float32Array(voice.length), wsum = new Float32Array(voice.length);
    let k = 0;
    for (let ts = 0; ts < voice.length;) {
      while (k + 1 < marks.length && Math.abs(marks[k + 1] - ts) <= Math.abs(marks[k] - ts)) k++;
      const a = marks[k], p = periods[k];
      let w = hann.get(p);
      if (!w) { w = new Float32Array(2 * p + 1); for (let j = -p; j <= p; j++) w[j + p] = 0.5 * (1 + Math.cos((Math.PI * j) / p)); hann.set(p, w); }
      const from = Math.max(-p, -a, -Math.round(ts)), to = Math.min(p, voice.length - 1 - a, voice.length - 1 - Math.round(ts));
      const at = Math.round(ts);
      for (let j = from; j <= to; j++) { out[at + j] += voice[a + j] * w[j + p]; wsum[at + j] += w[j + p]; }
      ts += Math.max(1, p / 2 ** (cents(a) / 1200));
    }
    for (let i = 0; i < out.length; i++) out[i] = wsum[i] > 0.3 ? out[i] / wsum[i] : out[i] / 0.3;
    return out;
  }
  const out = psola((i) => shift[frames(i)]);
  // The harmony is only where a note is sung: elsewhere (breath, consonants) it is silent.
  let second = null;
  if (harmony) {
    second = psola((i) => shift[frames(i)] + third[frames(i)]);
    const on = new Float32Array(n);
    for (let f = 0; f < n; f++) on[f] = Number.isNaN(sung[f]) ? 0 : 1;
    for (let f = 1; f < n; f++) on[f] = Math.max(on[f], on[f - 1] * 0.8);  // fades out over ~50 ms
    for (let f = n - 2; f >= 0; f--) on[f] = Math.max(on[f], on[f + 1] * 0.8);  // and in
    for (let i = 0; i < second.length; i++) second[i] *= on[frames(i)];
  }
  let moved = 0, heard = 0;
  for (let f = 0; f < n; f++) if (!Number.isNaN(sung[f])) { heard++; moved += Math.abs(shift[f]); }
  return { voice: out, harmony: second, notes: { sung: heard * HOP, notes, guided: guided * HOP, average_cents: heard ? moved / heard : 0, scale: whole } };
}

// Takes what isn't the singer out of a take. Two kinds of noise:
// - Steady noise around the singer (the hiss and hum of the room, a fan, traffic): learned from
//   the quietest moments of the take, where the microphone hears only the room; each moment keeps
//   of each pitch only what stands above it.
// - Everything between the lines (a scratch or bump on the microphone, a door, someone talking):
//   only moments with a sung note in them (a pitch, at least as loud as `sensitivity` allows) and
//   the consonants just before and after are kept; the rest is turned down. Below 70 Hz (the
//   thumps of handling the phone) is always taken out.
// Light turns them down, so the voice stays natural; Strong takes them out entirely.
// Runs in the voice worker and shares voiceFFT with speaker cleanup.
const NOISE_MODES = {
  off: { label: "Off" },
  light: { label: "Light", desc: "Turns down the room's steady noise and what is heard between your lines (scratches, bumps, other voices)." },
  strong: { label: "Strong", desc: "Takes them out: silence between your lines. A soft voice can sound a little thinner." },
};

function voiceFFT(N) {
  // A radix-2 FFT in place on (re, im).
  const bits = Math.log2(N), rev = new Uint32Array(N), cos = new Float64Array(N / 2), sin = new Float64Array(N / 2);
  for (let i = 0; i < N; i++) { let r = 0; for (let b = 0; b < bits; b++) r |= ((i >> b) & 1) << (bits - 1 - b); rev[i] = r; }
  for (let i = 0; i < N / 2; i++) { cos[i] = Math.cos((2 * Math.PI * i) / N); sin[i] = Math.sin((2 * Math.PI * i) / N); }
  function fft(re, im, inverse) {
    for (let i = 0; i < N; i++) { const j = rev[i]; if (j > i) { let t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; } }
    const sign = inverse ? 1 : -1;
    for (let size = 2; size <= N; size *= 2) {
      const half = size / 2, step = N / size;
      for (let a = 0; a < N; a += size) {
        for (let j = 0; j < half; j++) {
          const c = cos[j * step], sn = sign * sin[j * step], p = a + j, q = p + half;
          const tr = re[q] * c - im[q] * sn, ti = re[q] * sn + im[q] * c;
          re[q] = re[p] - tr; im[q] = im[p] - ti; re[p] += tr; im[p] += ti;
        }
      }
    }
  }
  return fft;
}

// Measure the acoustic delay independently of Android/Web Audio latency estimates.
// Phase correlation needs a broadband match, not just the singer hitting a note.
function speakerDelays(voice, rate, start, samples) {
  const N = 2 ** Math.round(Math.log2(rate * 1.35)), hop = N / 2, fft = voiceFFT(N);
  const x = new Float64Array(N), xi = new Float64Array(N), y = new Float64Array(N), yi = new Float64Array(N);
  const win = Float64Array.from({ length: N }, (_, i) => Math.sin(Math.PI * i / N));
  const delays = [];
  let active = 0;
  for (let center = 0; center < samples.length + hop / 2; center += hop) {
    let power = 0;
    for (let i = 0; i < N; i++) {
      const j = center - hop + i;
      const w = win[i] * Math.max(0, Math.min(1, Math.min(j, samples.length - 1 - j) / (rate * 0.01)));
      x[i] = (samples[j] || 0) * w / 16384;
      y[i] = (voice[start + j] || 0) * w;
      power += x[i] * x[i];
    }
    if (power < N * 1e-7) { delays.push(null); continue; }
    active++;
    xi.fill(0); yi.fill(0);
    fft(x, xi, false); fft(y, yi, false);
    for (let k = 0; k < N; k++) {
      const scale = 1 / (Math.sqrt((x[k] ** 2 + xi[k] ** 2) * (y[k] ** 2 + yi[k] ** 2)) + 0.01);
      const re = (x[k] * y[k] + xi[k] * yi[k]) * scale;
      xi[k] = (x[k] * yi[k] - xi[k] * y[k]) * scale;
      x[k] = re;
    }
    fft(x, xi, true);
    let lag = 0, peak = 0;
    const limit = Math.min(hop - 1, Math.round(rate * 0.45));
    for (let d = -limit; d <= limit; d++) {
      const v = Math.abs(x[d < 0 ? N + d : d]);
      if (v > peak) { peak = v; lag = d; }
    }
    delays.push(peak > 0.055 * N ? lag : null);
  }
  // One peak could be a transient. Require repeated agreement, including
  // during most of the audible backing, before touching the mic.
  const hits = delays.filter(d => d !== null).sort((a, b) => a - b);
  const median = hits[Math.floor(hits.length / 2)];
  const stable = delays.map(d => d !== null && Math.abs(d - median) <= rate * 0.012 ? d : null);
  const matches = stable.filter(d => d !== null).length;
  if (matches < 2 || matches < active * 0.6 || Math.abs(median) >= samples.length) return null;
  return { delays: stable, hop, matches, delay: median / rate };
}

function reduceSpeakers(voice, rate, { start, samples }) {
  const timing = speakerDelays(voice, rate, start, samples);
  if (!timing) return null;
  const { delays, hop, matches, delay } = timing;
  // Keep the input intact until all sections pass the residual check.
  const cleaned = new Float32Array(samples.length);
  // Short windows track changes in volume and colour. Fit each frequency
  // over time, allowing different delays for direct sound and reflections.
  const N = 2 ** Math.round(Math.log2(rate * 0.085)), H = N / 4, B = N / 2 + 1;
  const fft = voiceFFT(N), win = Float64Array.from({ length: N }, (_, i) => Math.sin(Math.PI * i / N));
  // A sliding sum with ~320 ms on either side. Memory stays bounded on phones.
  const radius = 15, count = 2 * radius + 1;
  const spectrum = () => new Float64Array(N);
  const frames = Array.from({ length: count }, () => ({
    x: spectrum(), xi: spectrum(), y: spectrum(), yi: spectrum(), weight: new Float64Array(B),
  }));
  const xx = spectrum(), xy = spectrum(), cross = spectrum(), yy = spectrum();
  // A loud near-field vocal must not set the room response. Limit sudden
  // increases in the gain estimate and downweight mic-dominated bins.
  const transfer = spectrum().fill(0.1);
  const add = ({ x, xi, y, yi, weight }, sign) => {
    for (let k = 0; k < B; k++) {
      const a = x[k] ** 2 + xi[k] ** 2, b = y[k] ** 2 + yi[k] ** 2;
      if (sign > 0) {
        const t = transfer[k], ratio = b / (a + 0.0001);
        if (a > 1e-4) transfer[k] += Math.min(1, a / 0.02) * 0.07 * Math.min(t * 2, ratio - t);
        weight[k] = 1 / (a + 5 * b / (t + 0.001) + 1e-5);
      }
      const w = sign * weight[k];
      xx[k] += a * w; yy[k] += b * w;
      xy[k] += (x[k] * y[k] + xi[k] * yi[k]) * w;
      cross[k] += (x[k] * yi[k] - xi[k] * y[k]) * w;
    }
  };
  const re = spectrum(), im = spectrum(), tail = spectrum();
  const first = -N + H;
  // Check remaining coherent music against the input before allowing a mix.
  const power = spectrum(), beforeR = spectrum(), beforeI = spectrum(), afterR = spectrum(), afterI = spectrum();
  let lag = delay * rate;
  for (let f = 0; first + (f - radius) * H < samples.length; f++) {
    const frame = frames[f % count], { x, xi, y, yi } = frame;
    if (f >= count) add(frame, -1);
    // Interpolate sub-sample drift between reliable delay measurements.
    const at = first + f * H, pos = Math.max(0, (at + N / 2) / hop), a = Math.floor(pos);
    const left = delays[a] ?? delays[a + 1] ?? lag, right = delays[a + 1] ?? left;
    lag = Math.abs(right - left) < rate * 0.001 ? left + (right - left) * (pos - a) : left;
    const t = Math.floor(lag), frac = lag - t;
    for (let i = 0; i < N; i++) {
      const j = at + i, u = j - t;
      x[i] = ((samples[u] || 0) * (1 - frac) + (samples[u - 1] || 0) * frac) * win[i] / 16384;
      y[i] = (j >= 0 && j < samples.length ? voice[start + j] : 0) * win[i];
    }
    xi.fill(0); yi.fill(0);
    fft(x, xi, false); fft(y, yi, false);
    add(frame, 1);
    if (f < radius) continue;
    const mid = frames[(f - radius) % count];
    for (let k = 0; k < B; k++) {
      const coherence = (xy[k] ** 2 + cross[k] ** 2) / (xx[k] * yy[k] + 1e-9);
      const g = Math.min(1, Math.max(0, (coherence - 0.08) * 4)) / (xx[k] + 0.04);
      const r = g * (mid.x[k] * xy[k] - mid.xi[k] * cross[k]);
      const q = g * (mid.xi[k] * xy[k] + mid.x[k] * cross[k]);
      // Subtract the correlated component. Soften remaining reflections
      // only where the predicted echo dominates the residual.
      const v = mid.y[k] - r, u = mid.yi[k] - q;
      const err = v * v + u * u, music = r * r + q * q;
      const keep = Math.max(0.15, err / (err + 1.6 * music + 1e-9));
      re[k] = v * keep; im[k] = u * keep;
      if (k && k < B - 1) { re[N - k] = re[k]; im[N - k] = -im[k]; }
      power[k] += mid.x[k] ** 2 + mid.xi[k] ** 2;
      beforeR[k] += mid.x[k] * mid.y[k] + mid.xi[k] * mid.yi[k];
      beforeI[k] += mid.x[k] * mid.yi[k] - mid.xi[k] * mid.y[k];
      afterR[k] += mid.x[k] * re[k] + mid.xi[k] * im[k];
      afterI[k] += mid.x[k] * im[k] - mid.xi[k] * re[k];
    }
    fft(re, im, true);
    // Four overlapping sine windows sum to two after analysis and synthesis.
    for (let i = 0; i < N; i++) tail[i] += re[i] * win[i] / (2 * N);
    for (let i = 0; i < H; i++) {
      const j = at - radius * H + i;
      if (j >= 0 && j < samples.length && voice[start + j]) cleaned[j] = tail[i];
    }
    tail.copyWithin(0, H); tail.fill(0, N - H);
  }
  let before = 0, after = 0;
  for (let k = 0; k < B; k++) {
    before += (beforeR[k] ** 2 + beforeI[k] ** 2) / (power[k] + 1e-6);
    after += (afterR[k] ** 2 + afterI[k] ** 2) / (power[k] + 1e-6);
  }
  return { cleaned, matches, delay, reduction: 10 * Math.log10((before + 1e-9) / (after + 1e-9)) };
}

// job: { voice: Float32Array, rate, mode: "light" | "strong", sensitivity: 0–100 (how quiet a
// sung note may be and still be kept; 50 when not given) }. Returns { voice, notes } where voice
// is the take without the noise (same length) and notes says what was found.
function quietVoice({ voice, rate, mode, sensitivity = 50 }) {
  const N = 2 ** Math.round(Math.log2(rate * 0.043)), H = N / 2, B = N / 2 + 1;  // ~43 ms, half overlapping
  const over = mode === "strong" ? 4 : 2.5, floor = mode === "strong" ? 0.05 : 0.15;  // floor: −26 / −16 dB
  const SMOOTH = 0.6, RELEASE = 0.4;  // a pitch's power, and a gain falling, from frame to frame
  const GATE = mode === "strong" ? 0.003 : 0.1;  // between the lines: −50 / −20 dB
  const keepDb = -12 - 0.38 * Math.max(0, Math.min(100, sensitivity));  // a note this far below the loudest is kept
  const fft = voiceFFT(N);
  const win = new Float64Array(N);  // √Hann both ways: at half overlap the two add up to exactly 1
  for (let i = 0; i < N; i++) win[i] = Math.sqrt(0.5 - 0.5 * Math.cos((2 * Math.PI * i) / N));
  const count = Math.ceil((voice.length + N) / H), first = -N + H;  // every sample in two frames
  const re = new Float64Array(N), im = new Float64Array(N);
  function load(f) {  // frame f, windowed, into re/im; false where nothing was sung (all zeros)
    let any = false;
    for (let i = 0, at = first + f * H; i < N; i++, at++) {
      const v = at >= 0 && at < voice.length ? voice[at] : 0;
      if (v !== 0) any = true;
      re[i] = v * win[i]; im[i] = 0;
    }
    return any;
  }
  // The noise: the average spectrum of the quietest frames that have any sound (the quietest
  // tenth, and those up to twice as loud: noise is never quite steady).
  const energy = new Float64Array(count).fill(-1);
  for (let f = 0; f < count; f++) {
    let e = 0, any = false;
    for (let i = 0, at = first + f * H; i < N; i++, at++) {
      const v = at >= 0 && at < voice.length ? voice[at] : 0;
      if (v !== 0) any = true;
      e += v * v * win[i] * win[i];
    }
    if (any) energy[f] = e;
  }
  const heard = [...energy].filter((e) => e >= 0).sort((a, b) => a - b);
  if (heard.length < 20) return { voice: voice.slice(), notes: { noise_db: null, frames: heard.length } };
  const limit = heard[Math.max(1, Math.floor(heard.length * 0.1))], loud = heard[Math.floor(heard.length * 0.95)];
  // Sung without a pause, the quietest moments are the voice itself, not the room: no steady
  // noise is taken out then.
  const steady = limit <= heard[Math.floor(heard.length / 2)] * 0.1;
  const noise = new Float64Array(B);
  let used = 0;
  for (let f = 0; steady && f < count; f++) {
    if (energy[f] < 0 || energy[f] > 2 * limit || !load(f)) continue;  // the noise's own ups and downs too
    fft(re, im, false);
    for (let k = 0; k < B; k++) noise[k] += re[k] * re[k] + im[k] * im[k];
    used++;
  }
  for (let k = 0; k < B; k++) noise[k] = used ? noise[k] / used + 1e-20 : 0;
  const bin = rate / N, low = new Float64Array(B);  // below 70 Hz out, from 50 Hz up to 90 Hz in
  for (let k = 0; k < B; k++) low[k] = Math.max(0, Math.min(1, (k * bin - 50) / 40));

  // Where a note is sung: the moment's sound (the steady noise and all below 150 Hz and above
  // 4 kHz left out) repeats itself every period of a voice's pitch, 1–14 ms. Its autocorrelation,
  // from the power spectrum, against the window's own.
  const lag0 = Math.floor(rate / 1000), lag1 = Math.min(Math.floor(N / 3), Math.ceil(rate / 70));
  const wac = new Float64Array(lag1 + 1);
  for (let t = 0; t <= lag1; t++) { let q = 0; for (let i = 0; i + t < N; i++) q += win[i] * win[i] * win[i + t] * win[i + t]; wac[t] = q; }
  const lo = Math.ceil(150 / bin), hi = Math.min(B - 1, Math.floor(4000 / bin)), quiet = loud * 10 ** (keepDb / 10);
  const sung = new Uint8Array(count);
  let notes = 0;
  for (let f = 0; f < count; f++) {
    if (energy[f] < quiet || (steady && energy[f] < 3 * limit) || !load(f)) continue;
    fft(re, im, false);
    for (let k = 0; k < B; k++) {
      const p = k < lo || k > hi ? 0 : Math.max(0, re[k] * re[k] + im[k] * im[k] - 2 * noise[k]);
      re[k] = p; im[k] = 0;
      if (k > 0 && k < N / 2) { re[N - k] = p; im[N - k] = 0; }
    }
    fft(re, im, true);
    if (re[0] <= 0) continue;
    let best = 0;
    for (let t = lag0; t <= lag1; t++) best = Math.max(best, (re[t] / re[0]) * (wac[0] / wac[t]));
    if (best > 0.5) { sung[f] = 1; notes++; }
  }
  // Kept: from a little before a sung note (its first consonant) to a little after (its last),
  // and all of it if hardly any note was found (speech, a whisper: better kept than lost).
  const gate = new Float64Array(count).fill(1);
  const voiced = notes / heard.length;
  if (voiced >= 0.05) {
    const before = Math.ceil((0.12 * rate) / H), after = Math.ceil((0.2 * rate) / H);
    const open = new Uint8Array(count);
    for (let f = 0; f < count; f++) if (sung[f]) open.fill(1, Math.max(0, f - before), Math.min(count, f + after + 1));
    for (let f = 0; f < count; f++) gate[f] = open[f] ? 1 : Math.max(GATE, gate[f - 1] * 0.3 || GATE);  // closes over ~3 frames
    for (let f = count - 2; f >= 0; f--) if (!open[f]) gate[f] = Math.max(gate[f], gate[f + 1] * 0.3);  // and opens so
  }
  // Each frame: each pitch keeps what stands above the noise. A gain rises at once and falls
  // over a few frames, and is smoothed with its neighbours, so what is left doesn't warble.
  const out = new Float32Array(voice.length), gain = new Float64Array(B), was = new Float64Array(B).fill(1);
  const level = new Float64Array(B);  // each pitch's power: rises a little slowly (noise flickers), falls fast
  for (let f = 0; f < count; f++) {
    if (energy[f] < 0 || !load(f)) { was.fill(1); level.fill(0); continue; }
    fft(re, im, false);
    for (let k = 0; k < B; k++) {
      const p = re[k] * re[k] + im[k] * im[k];
      level[k] = p >= level[k] ? SMOOTH * level[k] + (1 - SMOOTH) * p : Math.max(p, level[k] * 0.5);
      const g = Math.max(floor, Math.sqrt(Math.max(0, 1 - (over * noise[k]) / (level[k] + 1e-20))));
      gain[k] = g >= was[k] ? g : RELEASE * was[k] + (1 - RELEASE) * g;
    }
    for (let k = 0; k < B; k++) {
      const g = ((gain[Math.max(0, k - 1)] + 2 * gain[k] + gain[Math.min(B - 1, k + 1)]) / 4) * low[k] * gate[f];
      was[k] = gain[k];
      re[k] *= g; im[k] *= g;
      if (k > 0 && k < N / 2) { re[N - k] = re[k]; im[N - k] = -im[k]; }
    }
    fft(re, im, true);
    for (let i = 0, at = first + f * H; i < N; i++, at++) if (at >= 0 && at < out.length) out[at] += (re[i] / N) * win[i];
  }
  // What wasn't sung (a run of zeros) stays silent: the frames at its edges spread a little into it.
  for (let i = 0; i < voice.length;) {
    if (voice[i] !== 0) { i++; continue; }
    let e = i;
    while (e < voice.length && voice[e] === 0) e++;
    if (e - i >= 64) out.fill(0, i, e);
    i = e;
  }
  let shut = 0;
  for (let f = 0; f < count; f++) if (energy[f] >= 0 && gate[f] < 0.5) shut++;
  return { voice: out, notes: { noise_db: steady ? 10 * Math.log10(limit / N + 1e-20) : null, frames: used, no_pause: !steady,
    sung: voiced, between: shut / heard.length } };
}

// Puts each line of a take where the original singer sings it: a line begun a little early or
// late is moved (up to 0.4 s) so it starts with theirs. The lines are the lyrics' lines
// ([start, end] in song seconds): each owns the take from halfway through the pause before it to
// halfway through the pause after. Without them, a line is what is sung with less than 0.15 s of
// pause. Where a line sits best is where the moments the singer is heard line up with the moments
// the original singer is.
// job: { voice, rate, ref (the original singer, mono), ref_rate, lines }. Returns { voice, notes }.
function timeVoice({ voice, rate, ref, ref_rate: refRate, lines = [] }) {
  const HOP = 0.01, MOST = 40, hop = Math.round(HOP * rate), rhop = Math.round(HOP * refRate);
  const level = (x, h) => {
    const n = Math.floor(x.length / h), db = new Float32Array(n);
    for (let f = 0; f < n; f++) {
      let e = 0;
      for (let j = f * h, end = j + h; j < end; j++) e += x[j] * x[j];
      db[f] = 10 * Math.log10(e / h + 1e-12);
    }
    return db;
  };
  // How much a moment is heard: 0 below the quiet, 1 at 20 dB above it.
  const heard = (db) => {
    const sorted = Float32Array.from(db).filter((v) => v > -110).sort();
    const top = sorted[Math.floor(sorted.length * 0.95)] ?? -120, quiet = top - 30;
    return Float32Array.from(db, (v) => Math.max(0, Math.min(1, (v - quiet) / 20)));
  };
  const mine = heard(level(voice, hop)), theirs = heard(level(ref, rhop)), n = mine.length;
  const at = (f) => (f >= 0 && f < theirs.length ? theirs[f] : 0);
  // The parts of the take that move together: [a, b) in frames.
  const parts = [];
  const sorted = lines.filter(([u, v]) => v > u).sort((x, y) => x[0] - y[0]);
  if (sorted.length >= 2) {
    const cuts = [Math.max(0, sorted[0][0] - 1)];
    for (let i = 1; i < sorted.length; i++) cuts.push(Math.max(sorted[i - 1][0], (sorted[i - 1][1] + sorted[i][0]) / 2));
    cuts.push(sorted.at(-1)[1] + 1);
    for (let i = 0; i < sorted.length; i++) {
      const pa = Math.round(cuts[i] / HOP), pb = Math.min(n, Math.round(cuts[i + 1] / HOP));
      if (pb > pa) parts.push({ a: pa, b: pb, line: [Math.round(sorted[i][0] / HOP), Math.round(sorted[i][1] / HOP)], lag: 0 });
    }
  } else {
    for (let f = 0; f < n;) {
      if (mine[f] < 0.3) { f++; continue; }
      let e = f, gap = 0;
      for (let g = f; g < n; g++) { if (mine[g] >= 0.3) { e = g; gap = 0; } else if (++gap > 15) break; }
      if (e - f >= 30) parts.push({ a: Math.max(0, f - 5), b: Math.min(n, e + 6), lag: 0 });
      f = e + 1;
    }
  }
  let moved = 0, sum = 0;
  for (const p of parts) {
    let sung = 0;
    for (let f = p.a; f < p.b; f++) sung += mine[f];
    if (sung < 20) continue;  // hardly anything sung here
    // Theirs: only within their line (the pauses around it are someone else's).
    const [la, lb] = p.line || [p.a - MOST, p.b + MOST], score = (lag) => {
      let s = 0;
      for (let f = p.a; f < p.b; f++) { const g = f + lag; if (g >= la && g < lb) s += mine[f] * at(g); }
      return s;
    };
    const here = score(0);
    let best = 0, top = here;
    for (let lag = -MOST; lag <= MOST; lag++) {
      const s = score(lag) - Math.abs(lag) * sung * 0.002;  // a little in favour of staying
      if (s > top) { top = s; best = lag; }
    }
    if (Math.abs(best) < 3 || top < here * 1.05 + 1) continue;  // close enough, or not clearly better
    p.lag = best; moved++; sum += Math.abs(best);
  }
  // Moved: each part faded out where it was and in where it goes, over 10 ms.
  const out = voice.slice(), fade = Math.round(0.01 * rate);
  const ramp = (i, a, b) => Math.max(0, Math.min(1, (i - a) / fade, (b - i) / fade));
  for (const p of parts) {
    if (!p.lag) continue;
    const a = p.a * hop, b = Math.min(voice.length, p.b * hop);
    for (let i = a; i < b; i++) out[i] -= voice[i] * ramp(i, a, b);
  }
  for (const p of parts) {
    if (!p.lag) continue;
    const a = p.a * hop, b = Math.min(voice.length, p.b * hop), d = p.lag * hop;
    for (let i = a; i < b; i++) if (i + d >= 0 && i + d < out.length) out[i + d] += voice[i] * ramp(i, a, b);
  }
  return { voice: out, notes: { lines: parts.length, moved, average_ms: moved ? (sum / moved) * 10 : 0 } };
}

// What a take goes through before it is heard: the noise taken out, the phrases put in time, then
// the notes tuned, and a harmony added under it.
// job: { voice, rate, noise: NOISE_MODES key, mode: TUNE_MODES key, timing, harmony, ref, ref_rate }.
const HARMONY_LEVEL = 0.3;  // the harmony's loudness under the voice (−10 dB)
function workVoice(job) {
  let voice = job.voice;
  const notes = {};
  if (job.speakers?.length) {
    notes.speakerMatches = 0;
    notes.speakerQuiet = true;
    let reliable = true;
    const corrections = [];
    for (const part of job.speakers) {
      // A vocals-only intro with Singer at zero can have almost no playback.
      // Skip sections below -60 dBFS RMS and explain why there was no change.
      let energy = 0;
      for (const v of part.samples) energy += v * v;
      if (energy < part.samples.length * (16384 * 0.001) ** 2) continue;
      notes.speakerQuiet = false;
      const result = reduceSpeakers(voice, job.rate, part);
      if (!result) { reliable = false; continue; }
      notes.speakerMatches += result.matches;
      // Require at least 6 dB less correlated power in every audible section.
      if (result.reduction < 6) reliable = false;
      corrections.push({ start: part.start, cleaned: result.cleaned, offset: Math.round(result.delay * job.rate) });
    }
    if (reliable && corrections.length) {
      // Correct each speaker section before pitch/timing analysis, without
      // moving headphone retakes or changing the original mic buffer.
      for (const { start, cleaned, offset } of corrections) {
        voice.fill(0, start, start + cleaned.length);
        const from = Math.max(0, offset), skip = Math.max(0, -offset);
        voice.set(cleaned.subarray(from, cleaned.length - skip), start + skip);
      }
      notes.speakerSynced = true;
    }
  }
  if (job.noise && job.noise !== "off") {
    const r = quietVoice({ voice, rate: job.rate, mode: job.noise, sensitivity: job.sensitivity });
    voice = r.voice; notes.noise = r.notes;
  }
  if (job.timing && job.ref) {
    const r = timeVoice({ voice, rate: job.rate, ref: job.ref, ref_rate: job.ref_rate, lines: job.lines });
    voice = r.voice; notes.timing = r.notes;
  }
  if (job.mode && job.mode !== "off") {
    const r = tuneVoice({ ...job, voice });
    voice = r.voice; Object.assign(notes, r.notes);
    if (r.harmony) for (let i = 0; i < voice.length; i++) voice[i] += HARMONY_LEVEL * r.harmony[i];
  }
  return { voice, notes };
}

// Runs workVoice in its own thread, so the page keeps moving (about a second a song on a computer,
// a few on a phone). Where a page can't start one, it runs here.
let workUrl = null;
function voiceInBackground(job) {
  workUrl ||= URL.createObjectURL(new Blob([`const TUNE_RATE = ${TUNE_RATE}, HARMONY_LEVEL = ${HARMONY_LEVEL};\n${tuneVoice}\n${voiceFFT}\n${speakerDelays}\n${reduceSpeakers}\n${quietVoice}\n${timeVoice}\n${workVoice}\n`
    + "onmessage = (e) => { try { const r = workVoice(e.data); postMessage(r, [r.voice.buffer]); } catch (err) { postMessage({ error: String(err && err.stack || err) }); } };"],
  { type: "text/javascript" }));
  return new Promise((resolve, reject) => {
    let w;
    try { w = new Worker(workUrl); } catch (e) {
      console.warn("[karaoke] the voice is worked on in the page: this browser can't start a thread for it", { fallback: true, error: String(e) });
      try { resolve(workVoice(job)); } catch (err) { reject(err); }
      return;
    }
    w.onmessage = (e) => { w.terminate(); if (e.data.error) reject(new Error(e.data.error)); else resolve(e.data); };
    w.onerror = (e) => { w.terminate(); reject(new Error(e.message || "the work on the voice stopped")); };
    w.postMessage(job, [job.voice.buffer, ...(job.ref ? [job.ref.buffer] : []),
      ...job.speakers.map((part) => part.samples.buffer)]);
  });
}
// The original singer's track, as tuneVoice listens to it: one channel at about TUNE_RATE.
function tuningReference(buffer) {
  if (!buffer) return { ref: null, ref_rate: TUNE_RATE };
  const d = Math.max(1, Math.round(buffer.sampleRate / TUNE_RATE));
  const chans = Array.from({ length: buffer.numberOfChannels }, (_, c) => buffer.getChannelData(c));
  const out = new Float32Array(Math.floor(buffer.length / d)), k = 1 / (d * chans.length);
  for (let i = 0; i < out.length; i++) {
    let s = 0;
    for (const ch of chans) for (let j = i * d, e = j + d; j < e; j++) s += ch[j];
    out[i] = s * k;
  }
  return { ref: out, ref_rate: buffer.sampleRate / d };
}


const levelWindow = (rate) => Math.max(1, Math.round(rate * 0.05));

// Measure phrases, ignoring pauses and the quiet floor. Exclude windows more than
// 24 dB below the loud passages so a long, noisy intro doesn't set the gain.
function activeLevel(data, rate, inputGains = null) {
  const win = levelWindow(rate), levels = [];
  for (let i = 0; i + win <= data.length; i += win) {
    let sum = 0;
    for (let j = i; j < i + win; j++) sum += data[j] * data[j];
    // Remove the manual gain from the measurement only. Otherwise auto-leveling
    // would turn a singer's deliberate boost back down (or undo a cut).
    const rms = Math.sqrt(sum / win) / (inputGains?.[i / win] || 1);
    if (rms > 0.006) levels.push(rms);
  }
  if (!levels.length) return 0;
  levels.sort((x, y) => x - y);
  const floor = levels[Math.floor(levels.length * 0.95)] * 0.063;
  const start = levels.findIndex((v) => v >= floor);
  return levels[start + Math.floor((levels.length - start) * 0.7)];
}

// A wideband de-esser. Detect short, bright bursts with a 5 kHz Butterworth
// high-pass on the detector only. Reduce up to 5 dB when that band dominates,
// easing back over ~40 ms. The vocal itself never passes through the filter.
function deEss(data, rate, level) {
  if (rate < 12000) return;
  const k = Math.tan(Math.PI * 5000 / rate), norm = 1 / (1 + Math.SQRT2 * k + k * k);
  const a1 = 2 * (k * k - 1) * norm, a2 = (1 - Math.SQRT2 * k + k * k) * norm;
  const hop = Math.round(rate * 0.004);
  let x1 = 0, x2 = 0, y1 = 0, y2 = 0, gain = 1;
  for (let i = 0; i < data.length; i += hop) {
    const end = Math.min(i + hop, data.length);
    let full = 0, high = 0;
    for (let j = i; j < end; j++) {
      const x = data[j], y = norm * (x - 2 * x1 + x2) - a1 * y1 - a2 * y2;
      x2 = x1; x1 = x; y2 = y1; y1 = y;
      full += x * x; high += y * y;
    }
    const bright = high / (full + 1e-12);
    const excess = Math.sqrt(high / hop) * level / 0.035 - 1;
    const target = 1 - 0.44 * Math.max(0, Math.min(1, (bright - 0.2) * 2, excess));
    const next = target < gain ? target : gain + 0.1 * (target - gain);
    if (gain !== 1 || next !== 1) {
      for (let j = i; j < end; j++) data[j] *= gain + (next - gain) * (j - i) / hop;
    }
    gain = next;
  }
}

// The singer's voice, recorded while the song plays: a sample for each moment of the song. A
// part that is sung again replaces what was there.
class VoiceTake {
  constructor(seconds, rate) {
    this.rate = rate; this.data = new Float32Array(Math.ceil(seconds * rate));
    this.runs = [];  // { from, to, startedAt }: from `from` to `to` (context time), song time = context time − startedAt
    this.speakerSpans = [];  // exact frame ranges recorded over speakers
    this.spans = [];  // [from, to] of the song, in seconds: what was sung
    this.version = 0;  // changes with what was sung (auto-tune keeps its work for one version)
  }
  started(from, startedAt) { this.runs.push({ from, to: Infinity, startedAt }); }
  stopped(at) { for (const r of this.runs) if (r.to === Infinity) r.to = at; }
  // Samples from the microphone, the first at context frame `frame`. The singer sang them
  // `late` seconds earlier: what the speakers and the microphone delay the sound by.
  add(frame, samples, late, inputGain = 1, speakerSinger = null) {
    const t0 = frame / this.rate - late, t1 = t0 + samples.length / this.rate;
    for (const r of this.runs) {
      const a = Math.max(t0, r.from), b = Math.min(t1, r.to);
      if (b <= a) continue;
      let part = samples.subarray(Math.round((a - t0) * this.rate), Math.round((b - t0) * this.rate));
      let at = Math.round((a - r.startedAt) * this.rate);
      if (at < 0) { part = part.subarray(-at); at = 0; }
      part = part.subarray(0, Math.max(0, this.data.length - at));
      if (!part.length) continue;
      this.data.set(part, at);
      const win = levelWindow(this.rate);
      // A headphone retake removes only the frames it actually replaces.
      // The rounded windows used by speaker cleanup can miss short fragments.
      const end = at + part.length;
      if (speakerSinger !== null) {
        this.speakerSpans = VoiceTake.merged(this.speakerSpans, at, end);
      } else if (this.hasSpeakers) {
        const kept = [];
        for (const [from, to] of this.speakerSpans) {
          if (from < at) kept.push([from, Math.min(to, at)]);
          if (to > end) kept.push([Math.max(from, end), to]);
        }
        this.speakerSpans = kept;
      }
      // Zero means headphones, 1 means speakers with Singer off.
      if (!this.key && (speakerSinger !== null || this.speakerMix)) {
        this.speakerMix ??= new Float32Array(Math.ceil(this.data.length / win));
        this.speakerMix.fill(speakerSinger === null ? 0 : 1 + speakerSinger,
          Math.round(at / win), Math.round(end / win));
      }
      // Keep one multiplier per analysis window, including replacement takes.
      // Unwritten windows and takes with no adjustment use unity.
      if (inputGain !== 1 || this.inputGains) {
        this.inputGains ??= new Float32Array(Math.ceil(this.data.length / win));
        this.inputGains.fill(inputGain, Math.round(at / win), Math.round((at + part.length) / win));
      }
      this.version++;
      this.spans = VoiceTake.merged(this.spans, at / this.rate, end / this.rate, 0.01);
    }
  }
  get hasSpeakers() { return this.speakerSpans.length > 0; }
  // Only the cleanup of this take can authorize adding the original song.
  // A saved mix preference or a change of output device cannot.
  canMix(speakerSynced) { return !this.hasSpeakers || (!this.key && speakerSynced === true); }
  // Downmix only the recorded sections, leaving the playback buffers intact.
  // A compact 16-bit reference keeps a long song affordable on phones.
  speakerReferences({ instrumental, vocals }) {
    const parts = [], mix = this.speakerMix;
    if (!mix || !instrumental) return parts;
    const win = levelWindow(this.rate);
    const mono = (buffer) => {
      const left = buffer.getChannelData(0), right = buffer.numberOfChannels > 1 ? buffer.getChannelData(1) : left;
      const ratio = buffer.sampleRate / this.rate;
      return (i) => {
        const p = i * ratio, j = Math.floor(p), f = p - j;
        if (j >= left.length) return 0;
        const v = left[j] + right[j];
        return (j + 1 < left.length ? v + f * (left[j + 1] + right[j + 1] - v) : v) / 2;
      };
    };
    const music = mono(instrumental), singer = vocals && mono(vocals);
    for (const [start, end] of this.speakerSpans) {
      const samples = new Int16Array(end - start);
      for (let i = 0; i < samples.length; i++) {
        const j = start + i, gain = Math.max(0, mix[Math.floor(j / win)] - 1);
        const value = music(j) + (gain && singer ? gain * singer(j) : 0);
        samples[i] = Math.max(-32768, Math.min(32767, Math.round(value * 16384)));
      }
      parts.push({ start, samples });
    }
    return parts;
  }
  static merged(spans, a, b, gap = 0) {
    const all = [...spans, [a, b]].sort((x, y) => x[0] - y[0]), out = [];
    for (const s of all) {
      const end = out.at(-1);
      if (end && s[0] <= end[1] + gap) end[1] = Math.max(end[1], s[1]); else out.push([...s]);
    }
    return out;
  }
  get sung() { return this.spans.reduce((sum, [a, b]) => sum + b - a, 0); }
  get peak() {  // the loudest sample sung: about 0 when the microphone sent only silence
    let top = 0;
    for (const [a, b] of this.spans) {
      for (let i = Math.floor(a * this.rate), e = Math.min(this.data.length, Math.ceil(b * this.rate)); i < e; i++) {
        const v = Math.abs(this.data[i]); if (v > top) top = v;
      }
    }
    return top;
  }
  get first() { return this.spans[0]?.[0] ?? 0; }
  get last() { return this.spans.at(-1)?.[1] ?? 0; }
  // Auto-leveling gain so quiet phone mics and loud close mics both hit the studio vocal chain
  // at the same sweet spot (~-17 dBFS active RMS). Ignores silent pauses between lines.
  levelGain(data = this.data) {
    const active = activeLevel(data, this.rate, this.inputGains);
    return active ? Math.max(0.25, Math.min(12, 0.14 / active)) : 1;
  }
  // Measure the voice after noise removal, tuning and harmony. Work on a copy
  // so changing packs or switching to Raw never processes the same audio twice.
  playback(ctx, data, effect) {
    const buffer = this.toBuffer(ctx, data);
    if (effect === "none") return { buffer, level: 1 };
    const level = this.levelGain(data);
    deEss(buffer.getChannelData(0), this.rate, level);
    return { buffer, level };
  }
  toBuffer(ctx, data = this.data) {  // data: the voice auto-tuned, else as sung
    const b = ctx.createBuffer(1, data.length, this.rate);
    b.copyToChannel(data, 0);
    return b;
  }
}

// Collects the microphone's sound with the context frame it came in at. Runs in the browser's
// sound thread, from a blob, so it needs no file of its own on the website.
const TAKE_CHUNK = 4096;  // samples sent at a time (85 ms)
const TAKER = `registerProcessor("karaoke-taker", class extends AudioWorkletProcessor {
  constructor() { super(); this.fresh(); }
  fresh() { this.samples = new Float32Array(${TAKE_CHUNK}); this.n = 0; }
  send() {
    this.port.postMessage({ frame: this.frame, samples: this.samples.subarray(0, this.n) }, [this.samples.buffer]);
    this.fresh();
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    if (this.n && currentFrame !== this.frame + this.n) this.send();
    if (!this.n) this.frame = currentFrame;
    this.samples.set(ch, this.n); this.n += ch.length;
    if (this.n + ch.length > this.samples.length) this.send();
    return true;
  }
});`;
let takerUrl = null;
const takerReady = new WeakMap();  // AudioContext → its addModule
function addTaker(ctx) {
  takerUrl ||= URL.createObjectURL(new Blob([TAKER], { type: "text/javascript" }));
  if (!takerReady.has(ctx)) takerReady.set(ctx, ctx.audioWorklet.addModule(takerUrl));
  return takerReady.get(ctx);
}

// ---------- the song's key ----------
const KEY_MOST = 6;  // semitones up or down a song can be moved
const keyText = (k) => (k > 0 ? `+${k}` : k < 0 ? `−${-k}` : "0");
// Moves music up or down in pitch, keeping its speed: a singer sings in their own range. The
// music is stretched in time by a phase vocoder (each frame's partials keep their phases locked
// to the nearest peak, so chords and voices stay clean) and read back faster or slower, so it
// takes as long as before. The phases are worked out once from all channels together and every
// channel is turned by as much, so left and right keep their places (and a phone's one speaker
// hears them add up as before). Works as it plays (an AudioWorklet, KEY_WORKLET), `latency`
// seconds late. Uses nothing from outside itself.
class KeyShifter {
  constructor(rate, channels = 2) {
    this.rate = rate;
    const N = (this.N = rate > 32000 ? 2048 : 1024), B = N / 2 + 1;
    this.Ha = N / 4;
    const bits = Math.log2(N);
    this.rev = new Uint32Array(N); this.cos = new Float64Array(N / 2); this.sin = new Float64Array(N / 2);
    for (let i = 0; i < N; i++) { let r = 0; for (let b = 0; b < bits; b++) r |= ((i >> b) & 1) << (bits - 1 - b); this.rev[i] = r; }
    for (let i = 0; i < N / 2; i++) { this.cos[i] = Math.cos((2 * Math.PI * i) / N); this.sin[i] = Math.sin((2 * Math.PI * i) / N); }
    this.win = Float64Array.from({ length: N }, (_, i) => 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / N));
    this.re = new Float64Array(N); this.im = new Float64Array(N);
    this.mag = new Float64Array(B); this.phase = new Float64Array(B); this.peak = new Int32Array(B);
    this.turnC = new Float64Array(B); this.turnS = new Float64Array(B);
    this.channels = channels;
    this.setKey(0);
  }
  // Semitones up (+) or down (−).
  setKey(semitones) {
    this.semitones = semitones;
    this.Hs = Math.round(this.Ha * 2 ** (semitones / 12));
    this.step = this.Hs / this.Ha;  // stretched this much, then read back this much faster
    const { N } = this, B = N / 2 + 1, keep = 8 * N;
    this.in = Array.from({ length: this.channels }, () => new Float32Array(N + 4096));  // blocks of up to 4096
    this.inLen = N - this.Ha;  // starts with N − Ha of silence: the first frame comes soon
    this.last = new Float64Array(B); this.syn = new Float64Array(B); this.first = true;
    this.st = Array.from({ length: this.channels }, () => new Float32Array(keep));
    this.sw = new Float32Array(keep); this.write = 0; this.read = 0; this.started = false;
  }
  // Seconds the music comes out later than it goes in.
  get latency() { return (this.N - this.Ha + this.Hs + this.N / 2 + 4) / this.rate / this.step + 128 / this.rate; }
  fft(inverse) {
    const { N, re, im, rev, cos, sin } = this;
    for (let i = 0; i < N; i++) { const j = rev[i]; if (j > i) { let t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; } }
    const sign = inverse ? 1 : -1;
    for (let size = 2; size <= N; size *= 2) {
      const half = size / 2, stride = N / size;
      for (let a = 0; a < N; a += size) {
        for (let j = 0; j < half; j++) {
          const c = cos[j * stride], sn = sign * sin[j * stride], p = a + j, q = p + half;
          const tr = re[q] * c - im[q] * sn, ti = re[q] * sn + im[q] * c;
          re[q] = re[p] - tr; im[q] = im[p] - ti; re[p] += tr; im[p] += ti;
        }
      }
    }
  }
  // One frame: the first N samples of each channel's input, stretched onto its output.
  frame() {
    const { N, Ha, Hs, re, im, win, mag, phase, peak, turnC, turnS } = this, B = N / 2 + 1;
    // All channels together decide how each bin's phase moves.
    for (let i = 0; i < N; i++) { let v = 0; for (const x of this.in) v += x[i]; re[i] = v * win[i]; im[i] = 0; }
    this.fft(false);
    for (let k = 0; k < B; k++) { mag[k] = Math.hypot(re[k], im[k]); phase[k] = Math.atan2(im[k], re[k]); }
    // The peaks, and for each bin the peak it belongs to (the nearest).
    let prevPeak = -1;
    for (let k = 0; k < B; k++) {
      const m = mag[k];
      if (m > (mag[k - 1] ?? 0) && m >= (mag[k + 1] ?? 0) && m > (mag[k - 2] ?? 0) && m >= (mag[k + 2] ?? 0)) {
        const from = prevPeak < 0 ? 0 : Math.floor((prevPeak + k) / 2) + 1;
        for (let j = from; j <= k; j++) peak[j] = k;
        prevPeak = k;
      } else peak[k] = prevPeak;
    }
    for (let k = 0; k < B; k++) if (peak[k] < 0) peak[k] = prevPeak < 0 ? k : prevPeak;
    for (let k = 0; k < B; k++) {
      if (peak[k] !== k) continue;
      if (this.first) { this.syn[k] = phase[k]; continue; }
      const w = (2 * Math.PI * k) / N;
      let d = phase[k] - this.last[k] - w * Ha;
      d -= 2 * Math.PI * Math.round(d / (2 * Math.PI));
      this.syn[k] += (w + d / Ha) * Hs;  // the partial's own frequency, carried over the longer hop
    }
    for (let k = 0; k < B; k++) {
      const p = peak[k];
      if (p !== k) this.syn[k] = this.syn[p] + phase[k] - phase[p];
      const turn = this.syn[k] - phase[k];  // how far this bin is turned
      turnC[k] = Math.cos(turn); turnS[k] = Math.sin(turn);
    }
    this.last.set(phase); this.first = false;
    for (let ch = 0; ch < this.channels; ch++) {
      const x = this.in[ch], st = this.st[ch];
      for (let i = 0; i < N; i++) { re[i] = x[i] * win[i]; im[i] = 0; }
      this.fft(false);
      for (let k = 0; k < B; k++) {
        const r = re[k] * turnC[k] - im[k] * turnS[k], m = re[k] * turnS[k] + im[k] * turnC[k];
        re[k] = r; im[k] = m;
        if (k > 0 && k < N / 2) { re[N - k] = r; im[N - k] = -m; }
      }
      this.fft(true);
      for (let i = 0; i < N; i++) st[this.write + i] += (re[i] / N) * win[i];
      x.copyWithin(0, Ha, this.inLen);
    }
    for (let i = 0; i < N; i++) this.sw[this.write + i] += win[i] * win[i];
    this.write += Hs; this.inLen -= Ha;
  }
  // inputs and outputs: a Float32Array for each channel (the same length).
  process(inputs, outputs) {
    const n = outputs[0].length, { N, step, sw } = this;
    for (let ch = 0; ch < this.channels; ch++) {
      const x = inputs[ch] || inputs[0], to = this.in[ch];
      for (let i = 0; i < n; i++) to[this.inLen + i] = x ? x[i] : 0;
    }
    this.inLen += n;
    while (this.inLen >= N) this.frame();
    if (!this.started && this.write - this.read >= this.Hs + N / 2 + 4) this.started = true;  // a little in hand
    for (let i = 0; i < n; i++) {
      const k = Math.floor(this.read), f = this.read - k, ok = this.started && k + 2 < this.write;
      for (let ch = 0; ch < this.channels; ch++) {
        const y = outputs[ch];
        if (!y) continue;
        if (!ok) { y[i] = 0; continue; }
        const st = this.st[ch], v0 = sw[k] > 1e-3 ? st[k] / sw[k] : 0, v1 = sw[k + 1] > 1e-3 ? st[k + 1] / sw[k + 1] : 0;
        y[i] = v0 + (v1 - v0) * f;
      }
      if (ok) this.read += step;
    }
    // What is read is let go: the buffers move down.
    const drop = Math.floor(this.read) - 2;
    if (drop > 4 * N) {
      const end = this.write + N;
      for (const st of this.st) { st.copyWithin(0, drop, end); st.fill(0, end - drop); }
      sw.copyWithin(0, drop, end); sw.fill(0, end - drop);
      this.read -= drop; this.write -= drop;
    }
  }
}
const KEY_WORKLET = `${KeyShifter}
registerProcessor("karaoke-key", class extends AudioWorkletProcessor {
  constructor(o) {
    super();
    this.shift = new KeyShifter(sampleRate, o.outputChannelCount?.[0] || 2);
    this.shift.setKey(o.processorOptions?.semitones || 0);
    this.port.onmessage = (e) => this.shift.setKey(e.data);
  }
  process(inputs, outputs) {
    const out = outputs[0];
    if (!out.length) return true;
    this.shift.process(inputs[0] || [], out);
    return true;
  }
});`;
let keyUrl = null;
const keyReady = new WeakMap();  // AudioContext → its addModule
function addKeyShifter(ctx) {
  keyUrl ||= URL.createObjectURL(new Blob([KEY_WORKLET], { type: "text/javascript" }));
  if (!keyReady.has(ctx)) keyReady.set(ctx, ctx.audioWorklet.addModule(keyUrl));
  return keyReady.get(ctx);
}
// A node moving what goes through it `semitones` up or down (2 channels), and how late it is.
const KEY_BLOCK = 2048;  // samples at a time where it runs on the page's own thread
async function keyNode(ctx, semitones) {
  if (!ctx.audioWorklet) {
    // No AudioWorklet where the page is not secure (the phone app's pages come from the computer
    // over http): the page's own thread does it, KEY_BLOCK samples at a time, which the browser
    // plays two blocks later. 128 at a time to the shifter, as in the worklet: as late as it says.
    const shift = new KeyShifter(ctx.sampleRate, 2), node = ctx.createScriptProcessor(KEY_BLOCK, 2, 2);
    shift.setKey(semitones);
    node.onaudioprocess = (e) => {
      const a = [0, 1].map((c) => e.inputBuffer.getChannelData(c)), b = [0, 1].map((c) => e.outputBuffer.getChannelData(c));
      for (let i = 0; i < KEY_BLOCK; i += 128) shift.process(a.map((x) => x.subarray(i, i + 128)), b.map((y) => y.subarray(i, i + 128)));
    };
    return { node, latency: shift.latency + (2 * KEY_BLOCK) / ctx.sampleRate };
  }
  await addKeyShifter(ctx);
  const node = new AudioWorkletNode(ctx, "karaoke-key", { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [2],
    channelCount: 2, channelCountMode: "explicit", processorOptions: { semitones } });
  const probe = new KeyShifter(ctx.sampleRate, 2); probe.setKey(semitones);
  return { node, latency: probe.latency };
}

// Leave room for the voice on loud masters. Use one gain for both stems to
// preserve the Singer slider's balance. No gain riding during quiet passages.
function backingGain(instrumental) {
  let power = 0;
  for (let c = 0; c < instrumental.numberOfChannels; c++) {
    power += activeLevel(instrumental.getChannelData(c), instrumental.sampleRate) ** 2;
  }
  const rms = Math.sqrt(power / instrumental.numberOfChannels);
  return rms ? Math.max(0.55, Math.min(1.35, 0.19 / rms)) : 1;
}

// Identical peak protection for replay and export. A WaveShaper clamps its
// input at ±1, so scale down first and restore unity inside the curve. Leave
// normal samples untouched, rounding only peaks and reserving space for AAC.
function mixOutput(ctx, destination) {
  const input = ctx.createGain(), ceiling = ctx.createWaveShaper();
  input.gain.value = 0.25;
  ceiling.curve = Float32Array.from({ length: 8193 }, (_, i) => {
    const x = (i - 4096) / 1024;
    if (Math.abs(x) <= 0.75) return x;
    return Math.sign(x) * (0.75 + 0.19 * Math.tanh((Math.abs(x) - 0.75) / 0.19));
  });
  input.connect(ceiling); ceiling.connect(destination);
  return input;
}

// The recording as heard: the music (and the original singer, as loud as 🎤 Singer) with the
// voice through its effect, or the voice alone. Made faster than it plays.
async function mixTake({ buffers, take, data = take.data, shift, effect, amount, voice, singer, music, speakerSynced, key = take.key || 0 }) {
  const rate = take.rate, canMix = take.canMix(speakerSynced);
  // Keep speaker downloads within the recorded range, as in the preview.
  const start = take.hasSpeakers ? take.first : 0;
  const length = take.hasSpeakers ? Math.max(1, Math.round((take.last - take.first) * rate)) : take.data.length;
  const ctx = new OfflineAudioContext(2, length, rate);
  const limit = mixOutput(ctx, ctx.destination);
  if (music && canMix) {
    // In the key it was sung in: the music starts as much further on as moving it delays it.
    const moved = key ? await keyNode(ctx, key) : null, to = moved ? moved.node : limit, skip = moved ? moved.latency : 0;
    if (moved) moved.node.connect(limit);
    const song = (buffer, gain) => {
      const s = ctx.createBufferSource(), g = ctx.createGain();
      s.buffer = buffer; g.gain.value = gain; s.connect(g); g.connect(to); s.start(0, start + skip);
    };
    const backing = backingGain(buffers.instrumental);
    song(buffers.instrumental, backing);
    if (singer > 0) song(buffers.vocals, singer * backing);
  }
  const { buffer, level } = take.playback(ctx, data, effect);
  const chain = voiceChain(ctx, effect, amount, level), out = ctx.createGain();
  out.gain.value = voice; chain.output.connect(out); out.connect(limit);
  const s = ctx.createBufferSource();
  s.buffer = buffer; s.connect(chain.input);
  const from = start - (canMix ? shift : 0);
  s.start(Math.max(0, -from), Math.max(0, from));
  return ctx.startRendering();
}

// A sound file anyone can play: 16-bit WAV.
function wavFile(buf) {
  const ch = buf.numberOfChannels, n = buf.length, size = n * ch * 2, file = new ArrayBuffer(44 + size), v = new DataView(file);
  const text = (at, s) => { for (let i = 0; i < s.length; i++) v.setUint8(at + i, s.charCodeAt(i)); };
  text(0, "RIFF"); v.setUint32(4, 36 + size, true); text(8, "WAVE"); text(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, ch, true); v.setUint32(24, buf.sampleRate, true);
  v.setUint32(28, buf.sampleRate * ch * 2, true); v.setUint16(32, ch * 2, true); v.setUint16(34, 16, true);
  text(36, "data"); v.setUint32(40, size, true);
  const out = new Int16Array(file, 44), chans = Array.from({ length: ch }, (_, c) => buf.getChannelData(c));
  for (let i = 0, p = 0; i < n; i++) {
    for (let c = 0; c < ch; c++, p++) {
      const x = Math.max(-1, Math.min(1, chans[c][i]));
      out[p] = x < 0 ? Math.round(x * 0x8000) : Math.round(x * 0x7fff);
    }
  }
  return file;
}

// A small sound file anyone can play: AAC in an .m4a, made by the browser's own encoder
// (WebCodecs), about a tenth of a WAV. null where the browser has none (then: wavFile).
const M4A_BITRATE = 128000;
async function m4aFile(buf) {
  const channels = Math.min(2, buf.numberOfChannels), rate = buf.sampleRate;
  const config = { codec: "mp4a.40.2", sampleRate: rate, numberOfChannels: channels, bitrate: M4A_BITRATE };
  if (typeof AudioEncoder === "undefined" || AAC_RATES.indexOf(rate) < 0) return null;
  try { if (!(await AudioEncoder.isConfigSupported(config)).supported) return null; } catch { return null; }
  const frames = [];
  let failed = null;
  const enc = new AudioEncoder({
    output: (chunk) => { const b = new Uint8Array(chunk.byteLength); chunk.copyTo(b); frames.push(b); },
    error: (e) => { failed = e; },
  });
  enc.configure(config);
  const STEP = 8192, chans = Array.from({ length: channels }, (_, c) => buf.getChannelData(c));
  for (let at = 0; at < buf.length; at += STEP) {
    const n = Math.min(STEP, buf.length - at), data = new Float32Array(n * channels);
    for (let c = 0; c < channels; c++) data.set(chans[c].subarray(at, at + n), c * n);
    const a = new AudioData({ format: "f32-planar", sampleRate: rate, numberOfFrames: n, numberOfChannels: channels,
      timestamp: Math.round((at / rate) * 1e6), data });
    enc.encode(a); a.close();
    if (enc.encodeQueueSize > 32) await new Promise((r) => setTimeout(r, 0));
  }
  await enc.flush(); enc.close();
  if (failed || !frames.length) return null;
  return mp4Audio(frames, rate, channels);
}
const AAC_RATES = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000];
// AAC frames (1024 samples each) in an MP4 (.m4a) file: one track, all in one chunk.
function mp4Audio(frames, rate, channels) {
  const u32 = (n) => [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255], u16 = (n) => [(n >> 8) & 255, n & 255];
  const text = (t) => [...t].map((c) => c.charCodeAt(0));
  const box = (type, ...parts) => { const body = parts.flat(Infinity); return [...u32(8 + body.length), ...text(type), ...body]; };
  const full = (type, version, flags, ...parts) => box(type, version, (flags >> 16) & 255, (flags >> 8) & 255, flags & 255, ...parts);
  const matrix = [0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000].map(u32);
  const samples = frames.length * 1024, fi = AAC_RATES.indexOf(rate);
  const asc = [(2 << 3) | (fi >> 1), ((fi & 1) << 7) | (channels << 3)];  // AAC-LC, its rate, its channels
  const desc = (tag, ...parts) => { const body = parts.flat(Infinity); return [tag, body.length, ...body]; };
  const esds = full("esds", 0, 0, desc(3, u16(1), 0,
    desc(4, 0x40, 0x15, 0, 0, 0, u32(M4A_BITRATE), u32(M4A_BITRATE), desc(5, asc)), desc(6, 2)));
  const mp4a = box("mp4a", 0, 0, 0, 0, 0, 0, u16(1), u32(0), u32(0), u16(channels), u16(16), u16(0), u16(0), u32(rate < 65536 ? rate * 65536 : 0), esds);
  const stbl = (offset) => box("stbl",
    full("stsd", 0, 0, u32(1), mp4a),
    full("stts", 0, 0, u32(1), u32(frames.length), u32(1024)),
    full("stsc", 0, 0, u32(1), u32(1), u32(frames.length), u32(1)),
    full("stsz", 0, 0, u32(0), u32(frames.length), frames.map((f) => u32(f.length))),
    full("stco", 0, 0, u32(1), u32(offset)));
  const moov = (offset) => box("moov",
    full("mvhd", 0, 0, u32(0), u32(0), u32(rate), u32(samples), u32(0x10000), u16(0x100), u16(0), u32(0), u32(0), matrix,
      Array(6).fill(u32(0)), u32(2)),
    box("trak",
      full("tkhd", 0, 3, u32(0), u32(0), u32(1), u32(0), u32(samples), u32(0), u32(0), u16(0), u16(0), u16(0x100), u16(0), matrix,
        u32(0), u32(0)),
      box("mdia",
        full("mdhd", 0, 0, u32(0), u32(0), u32(rate), u32(samples), u16(0x55c4), u16(0)),
        full("hdlr", 0, 0, u32(0), text("soun"), u32(0), u32(0), u32(0), text("SoundHandler"), 0),
        box("minf", full("smhd", 0, 0, u16(0), u16(0)),
          box("dinf", full("dref", 0, 0, u32(1), full("url ", 0, 1))), stbl(offset)))));
  const ftyp = box("ftyp", text("M4A "), u32(0), text("M4A "), text("isom"), text("mp42"));
  const data = frames.reduce((n, f) => n + f.length, 0), head = ftyp.length + moov(0).length;
  const file = new Uint8Array(head + 8 + data);
  file.set(ftyp, 0); file.set(moov(head + 8), ftyp.length);
  file.set([...u32(8 + data), ...text("mdat")], head);
  let at = head + 8;
  for (const f of frames) { file.set(f, at); at += f.length; }
  return file.buffer;
}

// Base64 helpers for the Android phone app's native microphone stream and chunked WAV saving.
function decodePcm16(b64) {
  const bin = atob(b64), n = bin.length >> 1, out = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    let v = bin.charCodeAt(i * 2) | (bin.charCodeAt(i * 2 + 1) << 8);
    if (v >= 0x8000) v -= 0x10000;
    out[i] = v / 32768;
  }
  return out;
}
function bytesToBase64(bytes) {
  const parts = [];
  for (let i = 0; i < bytes.length; i += 0x8000) {
    parts.push(String.fromCharCode(...bytes.subarray(i, i + 0x8000)));
  }
  return btoa(parts.join(""));
}

// Plays back what the singer recorded (with or without the music) right inside the recording
// panel. Routes the voice through the live voiceChain so effect, volume, timing and mix changes
// are heard immediately before downloading.
class TakePreview {
  constructor(ctx, voiceInput, destination = ctx.destination) {
    this.ctx = ctx; this.voiceInput = voiceInput;
    this.gainI = ctx.createGain(); this.gainV = ctx.createGain();
    this.gainI.connect(destination); this.gainV.connect(destination);
    this.buffers = null; this.voiceBuffer = null;
    this.startAt = 0; this.endAt = 0;  // song seconds: the recorded range
    this.shift = 0; this.music = true; this.singer = 0;
    this.sources = []; this.playing = false; this.offset = 0; this.startedAt = 0;
    this.run = 0;
    this.onended = null;
  }
  get duration() { return Math.max(0, this.endAt - this.startAt); }
  get time() {
    const t = this.playing ? this.ctx.currentTime - this.startedAt : this.offset;
    return Math.max(0, Math.min(this.duration, t));
  }
  setTake(take, buffers, { buffer = null, shift = 0, music = true, singer = 0, speakerSynced } = {}) {
    this.stop();
    const canMix = take?.canMix(speakerSynced);
    this.buffers = canMix ? buffers : null;
    this.voiceBuffer = take ? (buffer || take.toBuffer(this.ctx)) : null;
    this.startAt = take ? take.first : 0;
    this.endAt = take ? take.last : 0;
    this.shift = canMix ? shift : 0;
    this.setMix({ music, singer });
  }
  setMix({ music = this.music, singer = this.singer } = {}) {
    music = music && !!this.buffers;
    this.music = music; this.singer = singer;
    this.gainI.gain.value = music ? 1 : 0;
    this.gainV.gain.value = music ? singer : 0;
  }
  setShift(shift) {
    this.shift = shift;
    if (this.playing) this.seek(this.time);
  }
  async play() {
    if (this.playing || !this.voiceBuffer || this.duration <= 0) return;
    const run = ++this.run;
    if (this.ctx.state === "suspended") await this.ctx.resume();
    if (run !== this.run || this.playing || !this.voiceBuffer) return;
    if (this.offset >= this.duration - 0.05) this.offset = 0;
    const at = this.ctx.currentTime + 0.03;
    const songTime = this.startAt + this.offset;
    const remaining = this.endAt - songTime;
    if (remaining <= 0) { this.offset = 0; return; }
    const scheduled = [];
    for (const [k, g] of [["instrumental", this.gainI], ["vocals", this.gainV]]) {
      const buf = this.buffers?.[k];
      if (!buf || songTime >= buf.duration) continue;
      const dur = Math.min(remaining, buf.duration - songTime);
      if (dur <= 0) continue;
      const s = this.ctx.createBufferSource(); s.buffer = buf; s.connect(g);
      s.start(at, songTime, dur);
      scheduled.push({ s, end: dur });
    }
    const voiceFrom = songTime - this.shift;
    const voiceDelay = Math.max(0, -voiceFrom);
    const voiceOffset = Math.max(0, voiceFrom);
    const voiceDur = Math.min(remaining - voiceDelay, this.voiceBuffer.duration - voiceOffset);
    if (voiceDur > 0) {
      const s = this.ctx.createBufferSource(); s.buffer = this.voiceBuffer; s.connect(this.voiceInput);
      s.start(at + voiceDelay, voiceOffset, voiceDur);
      scheduled.push({ s, end: voiceDelay + voiceDur });
    }
    if (!scheduled.length) return;
    this.sources = scheduled.map((x) => x.s);
    this.startedAt = at - this.offset;
    this.playing = true;
    const ender = scheduled.reduce((a, b) => (b.end > a.end ? b : a)).s;
    ender.onended = () => {
      if (this.playing && this.run === run) {
        this.stopSources();
        this.playing = false;
        this.offset = 0;
        this.onended?.();
      }
    };
  }
  stopSources() {
    for (const s of this.sources) { s.onended = null; try { s.stop(); } catch {} }
    this.sources = [];
  }
  pause() {
    this.run++;
    if (!this.playing) return;
    this.offset = this.time;
    this.stopSources();
    this.playing = false;
  }
  stop() {
    this.run++;
    this.stopSources();
    this.playing = false;
    this.offset = 0;
  }
  seek(t) {
    const was = this.playing;
    this.pause();
    this.offset = Math.max(0, Math.min(t, this.duration));
    if (was && this.offset < this.duration - 0.05) this.play();
  }
  close() {
    this.stop();
    this.gainI.disconnect();
    this.gainV.disconnect();
  }
}

// Anchor a microphone stream once. Re-reading outputLatency on every block
// moves already consecutive samples apart or writes over the previous block.
// AudioWorklet frames already use the context clock. Android counts from zero,
// so align the end of its first block with the context time at delivery.
function micClock(ctx, inputLatency, keyDelay, nativeRate = 0) {
  const rate = nativeRate || ctx.sampleRate;
  // Some WebViews report several seconds of output latency. An invalid
  // estimate would discard the start of the take even if it never changed.
  const valid = (s) => Number.isFinite(s) && s >= 0 && s <= 1 ? s : 0;
  const delay = valid(ctx.baseLatency) + valid(ctx.outputLatency) + inputLatency + keyDelay;
  let origin = null;
  const frameAt = (index, count) => {
    if (origin === null) {
      const base = nativeRate ? Math.round(ctx.currentTime * rate) - index - count : 0;
      origin = base - Math.round(delay * rate);
    }
    return origin + index;
  };
  return { frameAt, delay };
}

// Both capture paths own their incoming Float32 chunks. Ramp changes over 10 ms
// to avoid clicks. Keep floating-point headroom until the final mix.
class MicGain {
  constructor() { this.current = 1; this.set(0); }
  set(db) {
    this.db = Math.max(-12, Math.min(12, db));
    this.target = 10 ** (this.db / 20);
    this.remaining = 0;
  }
  apply(samples, rate) {
    if (this.target === 1 && this.current === 1) return false;
    if (this.current !== this.target && !this.remaining) this.remaining = Math.max(1, Math.round(rate * 0.01));
    let clipped = false;
    for (let i = 0; i < samples.length; i++) {
      if (Math.abs(samples[i]) >= 0.98) clipped = true;
      if (this.remaining) {
        this.current += (this.target - this.current) / this.remaining;
        this.remaining--;
      }
      samples[i] *= this.current;
    }
    return clipped;
  }
}

// Read the same PCM we record, before cleanup. Show peaks immediately
// and fall at 48 dB/s, independent of the phone/browser's chunk size.
class MicMeter {
  constructor(el) {
    this.el = el;
    this.reset();
  }
  reset() {
    clearTimeout(this.timer);
    this.db = -54; this.last = 0; this.hotUntil = 0;
    this.draw(0);
  }
  read(samples, now = performance.now(), clipped = false) {
    let peak = 0;
    for (const v of samples) peak = Math.max(peak, Math.abs(v));
    const db = 20 * Math.log10(Math.max(peak, 1e-6));
    this.db = Math.min(0, Math.max(-54, db, this.db - 0.048 * (now - this.last)));
    this.last = now;
    if (clipped || peak >= 0.98) this.hotUntil = now + 800;
    this.draw(now);
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.reset(), 350);  // stalled input
  }
  draw(now) {
    const db = Math.round(this.db);
    this.el.style.setProperty("--mic-empty", `${(-db / 54) * 100}%`);
    this.el.setAttribute("aria-valuenow", db);
    this.el.setAttribute("aria-valuetext", db === -54 ? "Quiet" : `${db} dBFS`);
    this.el.classList.toggle("hot", now < this.hotUntil);
  }
}

// The player's ● button and panel: records the singer from the microphone while the song plays.
// Afterwards the recording can be played right inside the panel (with or without the music, and
// with a voice effect), played along with the song, and downloaded. It is kept only while the
// song is open. `ctl`: { play(), pause(), seek(t) } of the player.
// Returns { isOpen(), hide(), toggle(), togglePreview(), pausePreview(), setSinger(v), ended(), unsaved(), close() }.
function recordPanel(player, button, panel, badge, meterEl, song, cfg, ctl) {
  const meter = new MicMeter(meterEl.querySelector("[role=meter]"));
  const micGain = new MicGain();
  const gainUp = meterEl.querySelector(".mic-up"), gainDown = meterEl.querySelector(".mic-down");
  const gainReset = meterEl.querySelector(".mic-reset");
  function setGain(db) {
    micGain.set(db);
    const value = `${micGain.db > 0 ? "+" : ""}${micGain.db}`;
    gainReset.querySelector("b").textContent = value;
    gainReset.setAttribute("aria-label", `Mic gain ${value} dB. Reset to 0 dB`);
    gainUp.disabled = micGain.db === 12;
    gainDown.disabled = micGain.db === -12;
  }
  gainUp.onclick = () => setGain(micGain.db + 1);
  gainDown.onclick = () => setGain(micGain.db - 1);
  gainReset.onclick = () => setGain(0);
  setGain(0);
  const saved = (k, dflt) => localStorageGet(`record.${k}`, dflt);
  const save = (k, v) => localStorageSet(`record.${k}`, String(v));
  const choice = {
    effect: VOICE_EFFECTS[saved("effect", "")] ? saved("effect", "") : cfg.record_effect,
    tune: TUNE_MODES[saved("tune", "")] ? saved("tune", "") : TUNE_MODES[cfg.record_autotune] ? cfg.record_autotune : "off",
    noise: NOISE_MODES[saved("noise", "")] ? saved("noise", "") : NOISE_MODES[cfg.record_noise] ? cfg.record_noise : "off",
    sensitivity: Number(saved("sensitivity", cfg.record_mic_sensitivity ?? 50)),
    help: saved("help", cfg.record_help ? "1" : "0") === "1",
    amount: Number(saved("amount", cfg.record_effect_amount)),
    voice: Number(saved("voice", cfg.record_voice_volume)),
    shift: Number(saved("shift", "0")),  // ms: + plays the voice later
    echo: saved("echo", cfg.record_echo_cancellation === false ? "0" : "1") === "1",
    what: saved("what", "song"),
    hear: true,
  };
  const nativeRec = PHONE_APP && typeof window.KaraokeTV?.startRecording === "function";
  const selectMic = nativeRec && typeof window.KaraokeTV.startRecordingWithMic === "function";
  const soundOutput = () => {
    try { return nativeRec ? window.KaraokeTV.soundOutput?.() : null; } catch { return null; }
  };
  // Browsers cannot reliably identify the media output from the mic label.
  // Ask for this song only. Android reports the active output at capture time.
  let browserHeadphones = false, speakerCapture = false;
  let phoneMic = false;  // explicit override for this song only
  const unsupported = nativeRec ? ""
    : !navigator.mediaDevices?.getUserMedia
      ? `The browser lets a page use the microphone only over a secure connection. Record on the computer that runs Karaoke (open it with <b>Open Karaoke</b> in its menu, or at <code>http://localhost:${esc(location.port)}</code>), or on your Karaoke website.`
      : !window.AudioWorkletNode ? "This browser can't record here. Open Karaoke in Chrome, Edge, Firefox or Safari." : "";
  let take = null, mic = null, pendingMic = null, stopTimer = null;
  let usedMic = "", bluetoothMic = false;
  let nativeStopDone = null;
  let recording = false, starting = false, stopping = false, busy = false, keep = true, guessed = false, closed = false;
  // The recording plays through: mineIn → the effect → mineOut → the speakers.
  const mineIn = player.ctx.createGain(), mineOut = player.ctx.createGain();
  mineOut.connect(player.voices);
  const preview = new TakePreview(player.ctx, mineIn, player.music);
  let chain = null, previewRaf = 0, level = 1;
  function effect() {
    mineIn.disconnect(); chain?.dispose?.();
    chain = voiceChain(player.ctx, choice.effect, choice.amount / 100, level);
    mineIn.connect(chain.input); chain.output.connect(mineOut);
  }
  function hearing() {
    const on = !recording && (preview.playing || (choice.hear && !!player.mine));
    player.setRecordingMix(on);
    mineOut.gain.value = on ? choice.voice / 100 : 0;
  }
  effect(); hearing();
  function again() { if (player.playing) ctl.seek(player.time); }  // the sound starts again with the change
  // Background noise taken out and auto-tune: the take as worked on, kept for the take as it is
  // and the modes ({ key, data }), and the work under way ({ key, promise }).
  let tuned = null, tuning = null;
  // Never apply a saved headphone timing correction to a speaker take.
  let speakerTrim = 0;
  const speakerSynced = () => !!take && tuned?.key === tuneKey() && tuned.speakerSynced;
  const canMix = () => !!take && take.canMix(speakerSynced());
  const withSong = () => canMix() && choice.what === "song";
  const trim = () => take.hasSpeakers ? speakerTrim : choice.shift;
  const cleanSpeakers = () => choice.echo && !!take?.hasSpeakers && !take.key;
  const plain = () => choice.tune === "off" && choice.noise === "off" && !choice.help && !cleanSpeakers();
  const tuneKey = () => `${take.version}:${cleanSpeakers()}:${choice.noise}:${choice.noise === "off" ? "" : choice.sensitivity}:${choice.tune}:${choice.help}`;
  // The voice as it plays and downloads: worked on once that is ready.
  function voiceNow() {
    if (!take || plain()) return take?.data;
    return tuned?.key === tuneKey() ? tuned.data : take.data;
  }
  function voiceTuned() {  // resolves with the voice to download, worked on as asked
    if (!take || plain()) return Promise.resolve(take?.data);
    const key = tuneKey(), source = take;
    if (tuned?.key === key) return Promise.resolve(tuned.data);
    if (tuning?.key === key) return tuning.promise;
    const job = { voice: take.data.slice(), speakers: cleanSpeakers() ? take.speakerReferences(player.buffers) : [], rate: take.rate,
      noise: choice.noise, sensitivity: choice.sensitivity, mode: choice.tune,
      timing: choice.help, harmony: choice.help && choice.tune !== "off", lines: choice.help ? ctl.lines?.() || [] : [], key: (take.key || 0) * 100,
      ...(choice.tune === "off" && !choice.help ? {} : tuningReference(player.buffers?.vocals)) };
    const started = performance.now();
    const promise = voiceInBackground(job).then(({ voice, notes }) => {
      console.info("[karaoke] voice worked on", { denoise: job.noise, tune: job.mode, ms: Math.round(performance.now() - started), ...notes });
      if (tuning?.promise === promise) tuning = null;
      if (closed || take !== source || recording || tuneKey() !== key) return voiceNow();
      tuned = { key, data: voice, matches: notes.speakerMatches, quiet: notes.speakerQuiet, speakerSynced: notes.speakerSynced };
      setMine(); show();
      return voice;
    }, (e) => {
      if (tuning?.promise === promise) tuning = null;
      if (closed || take !== source || recording || tuneKey() !== key) return voiceNow();
      report(e, "Your voice couldn't be cleaned up or tuned; it is as you sang it");
      choice.tune = "off"; choice.noise = "off"; show();
      return take?.data;
    });
    tuning = { key, promise };
    show();
    return promise;
  }
  function setMine() {
    if (!take) { tuned = tuning = null; speakerTrim = 0; }
    if (take && !plain()) voiceTuned();  // plays as sung until the worked-on voice is ready
    const was = preview.playing, at = preview.time;
    const prepared = take?.playback(player.ctx, voiceNow(), choice.effect);
    const buffer = prepared?.buffer;
    level = prepared?.level ?? 1;
    const shift = take ? trim() / 1000 : 0;
    player.mine = buffer && canMix() ? { buffer, shift, input: mineIn } : null;
    preview.setTake(take, player.buffers, {
      buffer, shift, music: withSong(), singer: player.gainV.gain.value, speakerSynced: speakerSynced(),
    });
    effect(); hearing();
    again();
    if (was && buffer) { preview.offset = at; startPreview(); }  // tuned while listening: goes on
  }
  function stopTick() { cancelAnimationFrame(previewRaf); previewRaf = 0; }
  function syncPreviewUi() {
    const playBtn = panel.querySelector("[data-rec=play]");
    const seekEl = panel.querySelector("[data-rec=seek]");
    const timeEl = panel.querySelector(".rec-time");
    if (playBtn) {
      playBtn.innerHTML = `${icon(preview.playing ? "pause" : "play")} ${preview.playing ? "Pause" : "Play"}`;
      playBtn.setAttribute("aria-label", preview.playing ? "Pause your recording" : "Play your recording");
    }
    const dur = preview.duration, t = preview.time, pct = dur > 0 ? Math.min(1, t / dur) : 0;
    if (seekEl) {
      if (document.activeElement !== seekEl) seekEl.value = String(Math.round(pct * 1000));
      seekEl.style.setProperty("--at", `${(pct * 100).toFixed(1)}%`);
    }
    if (timeEl) timeEl.textContent = `${fmt(t)} / ${fmt(dur)}`;
  }
  function startTick() {
    stopTick();
    const step = () => {
      if (!preview.playing || closed) { previewRaf = 0; return; }
      syncPreviewUi();
      previewRaf = requestAnimationFrame(step);
    };
    previewRaf = requestAnimationFrame(step);
  }
  // The page's sound reaches the speakers through the bridge's <audio> (see WebAudioBridge):
  // the song's pause stops it, so the recording's own playback starts and stops it too.
  const quiet = () => { if (!player.playing) player.bridge?.pause(); };
  function pausePreview() {
    const was = preview.playing;
    preview.pause();
    if (was) quiet();
    stopTick();
    hearing();
    syncPreviewUi();
  }
  async function startPreview() {
    if (!take || recording || stopping || closed) return;
    if (player.playing) ctl.pause();
    player.gainAll.gain.cancelScheduledValues(0);
    player.gainAll.gain.setValueAtTime(1, player.ctx.currentTime);
    preview.setMix({ music: withSong(), singer: player.gainV.gain.value });
    mineOut.gain.value = choice.voice / 100;
    try {
      await player.bridge?.ensurePlaying();
      await preview.play();
      hearing();
      if (preview.playing) startTick();
      syncPreviewUi();
    } catch (e) {
      hearing();
      report(e, "Playback failed");
    }
  }
  const checkingSpeakers = () => cleanSpeakers() && tuning?.key === tuneKey() && !preview.playing;
  function togglePreview() {
    if (panel.hidden || !take || recording || stopping) return false;
    if (checkingSpeakers()) return true;
    if (preview.playing) pausePreview(); else startPreview();
    return true;
  }
  preview.onended = () => { quiet(); stopTick(); hearing(); syncPreviewUi(); };
  function hide() { panel.hidden = true; pausePreview(); }
  function release(m) {
    if (!m) return;
    m.node.port.onmessage = null;
    m.source.disconnect(); m.node.disconnect(); m.hush.disconnect();
    m.stream.getTracks().forEach((t) => { t.onended = null; t.stop(); });
  }
  function clearNativeHooks() {
    if (!nativeRec) return;
    window.karaokeMicStarted = null;
    window.karaokeMicError = null;
    window.karaokeMicChunk = null;
    window.karaokeMicStopped = null;
  }
  async function saveNativeRecording(filename, bytes) {
    const id = window.KaraokeTV.beginSaveRecording(filename);
    if (!id) throw new Error("Could not create the recording file");
    const CHUNK = 512 * 1024;
    try {
      for (let i = 0; i < bytes.length; i += CHUNK) {
        if (!window.KaraokeTV.writeRecordingChunk(id, bytesToBase64(bytes.subarray(i, i + CHUNK)))) {
          throw new Error("Could not write the recording file");
        }
        await new Promise((r) => setTimeout(r, 0));  // keep the page responsive on long songs
      }
      const res = window.KaraokeTV.finishSaveRecording(id);
      if (res !== "ok" && res !== "picking") throw new Error(res.replace(/^error:/, "") || "Could not save the recording");
      return res;
    } catch (e) {
      try { window.KaraokeTV.cancelSaveRecording(id); } catch {}
      throw e;
    }
  }
  const beforeUnload = (e) => { if (take && !keep) e.preventDefault(); };
  window.addEventListener("beforeunload", beforeUnload);

  function capture(frame, samples) {
    if (!take) return;
    const clipped = micGain.apply(samples, take.rate);
    if (recording && player.playing) meter.read(samples, performance.now(), clipped);
    // Also accept buffered samples after stop.
    take.add(frame, samples, 0, micGain.target, speakerCapture ? player.gainV.gain.value : null);
  }

  async function start() {
    if (recording || starting || stopping || closed) return;
    if (unsupported) { panel.hidden = false; show(); return; }
    if (take && (take.key || 0) !== player.key) {  // one take, one key
      toast(`This recording was sung in key ${keyText(take.key || 0)}. Set Key back to ${keyText(take.key || 0)} to record more of it, or delete it to start again.`, "err");
      return;
    }
    preview.stop(); stopTick();
    starting = true;
    const output = soundOutput();
    const headphones = nativeRec ? output === "bluetooth" || output === "wired" : browserHeadphones;
    const useBluetooth = selectMic && output === "bluetooth" && !phoneMic;
    // Preserve the unprocessed mic for reversible cleanup. Device speech
    // processing can gate sustained notes before we ever see the samples.
    // Only a transposed song lacks a matching reference for software cleanup.
    const deviceEcho = choice.echo && !headphones && player.key !== 0;
    let stream = null;
    try {
      await player.whole;  // the recording is heard with all of the song (it is soon after it starts)
      if (closed) return;
      if (nativeRec) {
        if (selectMic && !output) throw new Error("Could not confirm the audio device. Reconnect your headphones and try again.");
        if (useBluetooth) {
          if (player.playing) ctl.pause();  // don't miss a line while Android connects the headset
          toast("Connecting Bluetooth mic…", "ok");
        }
        if (player.ctx.state === "suspended") await player.ctx.resume();
        const { rate, latencyMs, micLabel } = await new Promise((resolve, reject) => {
          window.karaokeMicStarted = (r, ms, micLabel) => {
            window.karaokeMicStarted = null; window.karaokeMicError = null;
            resolve({ rate: r, latencyMs: ms, micLabel });
          };
          window.karaokeMicError = (reason) => {
            window.karaokeMicStarted = null; window.karaokeMicError = null;
            reject(new Error(reason === "denied"
              ? "allow the microphone for Karaoke when asked (or in your phone's app settings), then try again"
              : reason || "could not start recording"));
          };
          const requestedRate = Math.round(take ? take.rate : player.ctx.sampleRate);
          if (selectMic) window.KaraokeTV.startRecordingWithMic(requestedRate, deviceEcho, useBluetooth);
          else window.KaraokeTV.startRecording(requestedRate, deviceEcho);
        });
        if (closed) { window.KaraokeTV.stopRecording(); clearNativeHooks(); return; }
        usedMic = micLabel || "";
        bluetoothMic = usedMic === "Bluetooth mic";
        take ||= Object.assign(new VoiceTake(player.duration, rate), { key: player.key });
        const { frameAt } = micClock(player.ctx, (latencyMs || 0) / 1000, player.keyDelay, rate);
        window.karaokeMicChunk = (sampleIndex, b64) => {
          const samples = decodePcm16(b64);
          if (!samples.length || !take || player.ctx.state !== "running") return;
          capture(frameAt(sampleIndex, samples.length), samples);
        };
        window.karaokeMicStopped = (reason) => {
          if (nativeStopDone) { nativeStopDone(); return; }
          if (recording) { stop(); nativeStopDone?.(); }
          if (reason) toast(reason, "err");
        };
      } else {
        stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: deviceEcho, noiseSuppression: false, autoGainControl: false } });
        await addTaker(player.ctx);
        if (closed) { stream.getTracks().forEach((t) => t.stop()); return; }
        const source = player.ctx.createMediaStreamSource(stream), node = new AudioWorkletNode(player.ctx, "karaoke-taker"), hush = player.ctx.createGain();
        hush.gain.value = 0; source.connect(node); node.connect(hush); hush.connect(player.ctx.destination);  // the browser runs only what is heard
        const track = stream.getAudioTracks()[0], known = typeof track.getSettings().latency === "number" && "outputLatency" in player.ctx;
        usedMic = track.label || ""; bluetoothMic = /bluetooth|airpods|buds|hands-?free|\bhfp\b/i.test(usedMic);
        if (!known && !guessed) {
          guessed = true;
          console.warn("[karaoke] recording: the browser doesn't tell how late the microphone or speakers are; the voice is placed without that", { fallback: true, microphone: track.getSettings().latency, speakers: player.ctx.outputLatency });
        }
        take ||= Object.assign(new VoiceTake(player.duration, player.ctx.sampleRate), { key: player.key });
        const inputLatency = (track.getSettings().latency || 0) - (player.headphones?.lead || 0);
        const { frameAt, delay } = micClock(player.ctx, inputLatency, player.keyDelay);
        mic = { stream, source, node, hush, delay };
        node.port.onmessage = ({ data }) => capture(frameAt(data.frame, data.samples.length), data.samples);
        track.onended = () => { if (recording) { stop(); report(new Error("the microphone was disconnected"), "Recording stopped"); } };
      }
      speakerCapture = !headphones;
      micGain.current = micGain.target;
      recording = true; keep = false;
      player.setRadioFade(null);
      player.taking = take;
      hearing(); panel.hidden = true; show();
      if (nativeRec && usedMic) toast(`Recording with ${usedMic}.${bluetoothMic ? " Music may sound thinner until you stop." : ""}`, "ok");
      if (player.playing) take.started(player.ctx.currentTime, player.startedAt);
      else await ctl.play();
    } catch (e) {
      if (!mic) stream?.getTracks().forEach((t) => t.stop());
      if (nativeRec && !recording) clearNativeHooks();
      if (useBluetooth && !closed) { panel.hidden = false; show(); }
      report(new Error(e.name === "NotAllowedError" ? "allow the microphone for this page in the browser's address bar, then try again"
        : e.name === "NotFoundError" ? "no microphone is connected" : e.message), "Can't record");
      if (recording) stop();
    } finally { starting = false; }
  }
  // Bluetooth earphones play in call sound while their microphone is on: the music sounds flat.
  function bluetoothNote() {
    if (nativeRec) {
      const source = take && usedMic ? `<p class="muted small">Recorded with ${esc(usedMic)}</p>` : "";
      if (soundOutput() !== "bluetooth") return source;
      if (!selectMic) return `<p class="muted small">Update the Android app to record with a Bluetooth mic.</p>`;
      return `${source}<label class="rec-check"><input type="checkbox" data-rec="phoneMic" ${phoneMic ? "checked" : ""}> Use Phone mic instead of Bluetooth mic</label>
        <p class="muted small">Using the Bluetooth mic may reduce music quality during recording.</p>`;
    }
    if (PHONE_BROWSER) {
      return `<p class="muted small">Using a Bluetooth microphone may reduce music quality until you stop recording.</p>`;
    }
    return bluetoothMic ? `<div class="notice">Recorded with your Bluetooth earphones' microphone, so they played call sound. For clear music, choose the computer's microphone in its sound settings.</div>` : "";
  }
  function stop() {
    if (!recording) return;
    recording = false; stopping = true; player.taking = null; take.stopped(player.ctx.currentTime);
    meter.reset();
    if (player.playing) ctl.pause();
    const finish = () => {
      if (!stopping) return;
      clearTimeout(stopTimer); stopTimer = null; stopping = false; nativeStopDone = null;
      if (nativeRec) {
        clearNativeHooks();
      } else {
        const m = pendingMic; pendingMic = null;
        release(m);
      }
      if (closed) return;
      const silent = take?.sung && take.peak < 1e-4;  // below −80 dB: the microphone gave nothing
      if (!take?.sung || silent) {
        if (silent) console.warn("[karaoke] recording: the microphone sent only silence", { sung: take.sung, label: usedMic });
        take = null; keep = true; setMine(); hearing();
        panel.hidden = false; show();
        toast(silent ? "The microphone sent only silence. Check that no other app (a call, a voice assistant) is using it, and try again."
          : "Nothing was recorded. Check your microphone and try again.", "err");
        return;
      }
      setMine(); hearing();
      panel.hidden = false; show();
    };
    if (nativeRec) {
      nativeStopDone = finish;
      show();
      window.KaraokeTV.stopRecording();
      stopTimer = setTimeout(finish, 1500);
      return;
    }
    const m = mic; mic = null; pendingMic = m;
    // Flush the last buffered input even if playback has stopped.
    const wait = (TAKE_CHUNK / player.ctx.sampleRate + Math.max(0, m.delay)) * 1000 + 200;
    show();
    // What the microphone heard last is still on its way.
    stopTimer = setTimeout(finish, wait);
  }
  async function download() {
    busy = true; show();
    try {
      const source = take, key = tuneKey();
      const data = await voiceTuned();
      if (closed || source !== take || recording || key !== tuneKey()) return;
      const music = withSong();
      const mixed = await mixTake({ buffers: player.buffers, take, data, shift: trim() / 1000, speakerSynced: speakerSynced(),
        effect: choice.effect, amount: choice.amount / 100, voice: choice.voice / 100, singer: player.gainV.gain.value, music });
      const name = `${song.title.replace(/[\\/:*?"<>|]/g, "")} - ${music ? "my recording" : "my voice"}`;
      if (nativeRec && typeof window.KaraokeTV?.beginSaveRecording === "function") {
        // The phone app makes it small itself (an .m4a) on the way to Downloads.
        const res = await saveNativeRecording(`${name}.wav`, new Uint8Array(wavFile(mixed)));
        keep = true;
        if (res === "ok") toast("Your recording is in your Downloads.", "ok");
      } else {
        const m4a = await m4aFile(mixed), filename = `${name}.${m4a ? "m4a" : "wav"}`;
        const a = document.createElement("a");
        a.href = URL.createObjectURL(new Blob([m4a || wavFile(mixed)], { type: m4a ? "audio/mp4" : "audio/wav" }));
        a.download = filename;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 60000);
        keep = true;
        toast("Your recording is in your downloads.", "ok");
      }
    } catch (e) { report(e, "Could not make the sound file"); } finally { busy = false; show(); }
  }

  function speakerHint() {
    if (player.key) return "With Key changed, playback uses the mic alone. Only device echo cancellation is available.";
    if (!choice.echo) return "Playback and downloads will use the mic recording alone.";
    return "Karaoke reduces speaker music and syncs your voice to the song. If the match is weak, you’ll hear the mic alone.";
  }
  function show() {
    button.classList.toggle("live", recording);
    button.classList.toggle("on", !!take && !recording && !stopping);
    // A recorder's button: a red dot and REC, a stop square and STOP while it records.
    button.innerHTML = recording ? `<span class="rec-stop"></span><span class="rec-label">STOP</span>`
      : `<span class="rec-dot"></span><span class="rec-label">REC</span>`;
    const say = recording ? "Stop recording (R)" : "Record your singing (R)";
    button.title = say; button.setAttribute("aria-label", say);
    badge.hidden = !recording;
    if (recording && nativeRec) badge.innerHTML = `${icon("record")} Recording${usedMic ? " · " + esc(usedMic) : ""}`;
    meterEl.hidden = !recording;
    if (panel.hidden) return;
    const head = `<h3>${take && !recording && !stopping ? "Your recording" : "Record your singing"}</h3>`;
    if (unsupported) { panel.innerHTML = `${head}<p>${unsupported}</p>`; return; }
    if (recording) { panel.innerHTML = `${head}<p>Recording. Press ■ or R to stop.</p>`; return; }
    if (stopping) { panel.innerHTML = `${head}<p class="muted">Finishing your recording…</p>`; return; }
    if (!take) {
      panel.innerHTML = `${head}
        ${nativeRec ? "" : `<label class="rec-check"><input type="checkbox" data-rec="headphones" ${browserHeadphones ? "checked" : ""}> Music plays through headphones</label>`}
        ${(nativeRec ? ["bluetooth", "wired"].includes(soundOutput()) : browserHeadphones)
          ? `<p class="muted small">After recording, you can mix the song with your voice.</p>`
          : `<p class="muted small">Keep the speaker volume moderate so the mic can hear your voice clearly.</p>
          <label class="rec-check"><input type="checkbox" data-rec="echo" ${choice.echo ? "checked" : ""}> Reduce music picked up by the mic</label>
          <p class="muted small rec-echo-hint" aria-live="polite">${speakerHint()}</p>`}
        ${bluetoothNote()}
        <button class="primary" data-rec="start">${icon("record")} Start recording</button>`;
      return;
    }
    const option = (v, label, now, desc = "") => `<option value="${v}" ${v === now ? "selected" : ""} ${desc ? `title="${esc(desc)}"` : ""}>${esc(label)}</option>`;
    const pick = (key, label, modes, now, labelOf = (k, x) => x.label) => `<label title="${esc(modes[now]?.desc || "")}"><span>${label}</span>
      <select data-rec="${key}" aria-label="${label}">${Object.entries(modes).map(([k, x]) => option(k, labelOf(k, x), now, x.desc)).join("")}</select></label>`;
    const dur = preview.duration, t = preview.time, pct = dur > 0 ? Math.min(1, t / dur) : 0;
    const micOnly = !canMix();
    const speakerResult = tuned?.matches == null || tuned.key !== tuneKey() ? ""
      : tuned.quiet ? "The music was nearly silent in this section."
      : !micOnly ? "Speaker music reduced · Voice synced to the song"
      : tuned.matches ? "Cleanup wasn’t strong enough. Keeping the original mic audio." : "Couldn’t reliably match the speaker music.";
    const working = tuning?.key !== tuneKey() ? "" : cleanSpeakers() ? "Checking the mic track for speaker music…"
      : choice.help ? "Helping your voice: the melody, the timing, a harmony…"
      : choice.tune === "off" ? "Taking the background noise out…" : "Tuning your voice to the song's notes…";
    panel.innerHTML = `<h3>Your recording <span class="muted small" title="Kept only while this song is open: download it to keep it">${fmt(take.sung)} sung${take.first >= 1 ? ` · ${fmt(take.first)} – ${fmt(take.last)}` : ""}</span></h3>
      <div class="rec-player">
        <button class="primary rec-play" data-rec="play" ${checkingSpeakers() ? "disabled" : ""} aria-label="${preview.playing ? "Pause your recording" : "Play your recording"}">${icon(preview.playing ? "pause" : "play")} ${preview.playing ? "Pause" : "Play"}</button>
        <input type="range" class="rec-seek" data-rec="seek" min="0" max="1000" value="${Math.round(pct * 1000)}" style="--at:${(pct * 100).toFixed(1)}%" aria-label="Recording playback position">
        <span class="rec-time muted small">${fmt(t)} / ${fmt(dur)}</span>
      </div>
      ${micOnly && !working ? `<p class="muted small"><b>Mic recording only</b> · No backing track added.</p>` : ""}
      ${working || speakerResult ? `<p class="muted small">${working || speakerResult}</p>` : ""}
      <div class="rec-grid">
        ${take.hasSpeakers && !take.key ? `<label class="rec-check rec-help"><input type="checkbox" data-rec="echo" ${choice.echo ? "checked" : ""}> Reduce music picked up by the mic</label>` : ""}
        <label class="rec-check rec-help" title="${esc(HELP_DESC)}"><input type="checkbox" data-rec="help" ${choice.help ? "checked" : ""}> ✨ Help me sing</label>
        ${micOnly ? "" : `<label><span>Audio</span><select data-rec="what" aria-label="What to play and download">${option("song", "Song + my voice", choice.what)}${option("voice", "My voice only", choice.what)}</select></label>`}
        ${pick("effect", "Voice pack", VOICE_EFFECTS, choice.effect)}
        ${pick("tune", "Auto-tune", TUNE_MODES, choice.tune)}
        ${pick("noise", "Background noise", NOISE_MODES, choice.noise, (k, x) => (k === "off" ? "Keep" : `Take out: ${x.label}`))}
        ${choice.noise === "off" ? "" : `<label title="How quiet a sung note may be and still be kept. Lower: only your singing, and nothing between your lines. Higher: also your softest notes, and more of what is around you."><span>Mic sensitivity <b class="rec-sens">${choice.sensitivity}%</b></span><input type="range" data-rec="sensitivity" min="0" max="100" step="5" value="${choice.sensitivity}" aria-label="Mic sensitivity"></label>`}
        ${choice.effect === "none" ? "" : `<label title="How much room, echo and doubling the voice pack adds"><span>Room &amp; echo <b class="rec-amount">${choice.amount}%</b></span><input type="range" data-rec="amount" min="0" max="200" step="10" value="${choice.amount}" aria-label="Room and echo"></label>`}
        <label><span>My voice</span><input type="range" data-rec="voice" min="0" max="200" value="${choice.voice}" aria-label="My voice"></label>
        ${micOnly ? "" : `<div class="rec-timing" title="If your voice is ahead of the music or behind it"><span>Timing</span>
          <span><button data-shift="-10">Earlier</button><b>${trim()} ms</b><button data-shift="10">Later</button></span></div>
        <label class="rec-check"><input type="checkbox" data-rec="hear" ${choice.hear ? "checked" : ""}> Hear it with the song</label>`}
      </div>
      ${nativeRec || bluetoothMic ? bluetoothNote() : ""}
      ${!micOnly && (take.key || 0) !== player.key ? `<div class="notice">Sung in key ${keyText(take.key || 0)}: the song plays here in ${keyText(player.key)}. The download is in ${keyText(take.key || 0)}.</div>` : ""}
      ${!take.hasSpeakers && guessed ? `<div class="notice">This browser doesn't say how late its microphone is: if your voice is off the beat, move it with Timing.</div>` : ""}
      <div class="ex-row rec-actions">
        <button class="primary" data-rec="save" ${busy ? "disabled" : ""}>${icon("save")} ${busy ? "Making the file…" : "Download"}</button>
        <button data-rec="start" title="Sings over the song from where it is now: what you sing replaces that part">${icon("record")} Record again</button>
        <button class="rec-del" data-rec="delete" title="Delete this recording" aria-label="Delete this recording">${icon("trash")}</button>
      </div>`;
  }
  panel.onchange = (e) => {
    const k = e.target.dataset.rec;
    if (k === "phoneMic") phoneMic = e.target.checked;
    if (k === "headphones") { browserHeadphones = e.target.checked; show(); }
    if (k === "echo") {
      choice.echo = e.target.checked;
      save(k, choice.echo ? "1" : "0");
      if (take) { setMine(); show(); }
      else panel.querySelector(".rec-echo-hint").textContent = speakerHint();
    }
    if (k === "hear") { choice.hear = e.target.checked; hearing(); }
    if (k === "effect") {
      const wasRaw = choice.effect === "none";
      choice.effect = e.target.value; save(k, choice.effect);
      if (wasRaw !== (choice.effect === "none")) setMine(); else effect();
      show();
    }
    if (k === "tune" || k === "noise") { choice[k] = e.target.value; save(k, choice[k]); setMine(); show(); }
    if (k === "help") {  // on: the choices that help; off: back to what they were
      choice.help = e.target.checked; save(k, choice.help ? "1" : "0");
      if (choice.help) {
        save("before-help", JSON.stringify({ tune: choice.tune, effect: choice.effect, noise: choice.noise }));
        Object.assign(choice, { tune: "follow", effect: "soft", noise: choice.noise === "off" ? "light" : choice.noise });
      } else {
        let was = {};
        try { was = JSON.parse(saved("before-help", "{}")) || {}; } catch {}
        choice.tune = TUNE_MODES[was.tune] && was.tune !== "follow" ? was.tune : "natural";
        choice.effect = VOICE_EFFECTS[was.effect] && was.effect !== "soft" ? was.effect : "studio";
        choice.noise = NOISE_MODES[was.noise] ? was.noise : choice.noise;
      }
      for (const key of ["tune", "effect", "noise"]) save(key, choice[key]);
      setMine(); show();
    }
    if (k === "sensitivity") { choice.sensitivity = Number(e.target.value); save(k, choice.sensitivity); setMine(); show(); }  // when let go
    if (k === "what") {
      choice.what = e.target.value; save(k, choice.what); preview.setMix({ music: withSong() });
    }
    if (k === "amount") effect();  // the new room is heard when the slider is let go
  };
  panel.oninput = (e) => {
    const k = e.target.dataset.rec;
    if (k === "seek") {
      const val = Number(e.target.value);
      preview.seek((val / 1000) * preview.duration);
      if (preview.playing) startTick(); else stopTick();
      hearing();
      e.target.style.setProperty("--at", `${(val / 10).toFixed(1)}%`);
      const timeEl = panel.querySelector(".rec-time");
      if (timeEl) timeEl.textContent = `${fmt(preview.time)} / ${fmt(preview.duration)}`;
      const playBtn = panel.querySelector("[data-rec=play]");
      if (playBtn) {
        playBtn.innerHTML = `${icon(preview.playing ? "pause" : "play")} ${preview.playing ? "Pause" : "Play"}`;
        playBtn.setAttribute("aria-label", preview.playing ? "Pause your recording" : "Play your recording");
      }
      return;
    }
    if (k === "sensitivity") {
      const shown = panel.querySelector(".rec-sens");
      if (shown) shown.textContent = `${e.target.value}%`;
      return;
    }
    if (k === "amount") {
      choice.amount = Number(e.target.value); save(k, choice.amount);
      const shown = panel.querySelector(".rec-amount");
      if (shown) shown.textContent = `${choice.amount}%`;
      return;
    }
    if (k !== "voice") return;
    choice[k] = Number(e.target.value); save(k, choice[k]);
    hearing();
  };
  panel.onclick = (e) => {
    const by = e.target.closest("[data-shift]")?.dataset.shift;
    if (by) {
      const ms = Math.max(-1000, Math.min(1000, trim() + Number(by)));
      if (take.hasSpeakers) speakerTrim = ms;
      else { choice.shift = ms; save("shift", ms); }
      if (player.mine) player.mine.shift = trim() / 1000;
      preview.setShift(trim() / 1000);
      again(); show();
    }
    const act = e.target.closest("[data-rec]")?.dataset.rec;
    if (act === "play") togglePreview();
    if (act === "start") start();
    if (act === "save") download();
    if (act === "delete" && (keep || confirm("Delete your recording? It isn't downloaded."))) {
      stopTick(); take = null; setGain(0); keep = true; setMine(); hearing(); show();
    }
  };
  button.onclick = () => {
    if (recording) stop();
    else if (panel.hidden && !take && ["bluetooth", "wired"].includes(soundOutput())) start();
    else if (panel.hidden) { panel.hidden = false; show(); } else hide();
  };
  show();
  return {
    isOpen: () => !panel.hidden,
    hide,
    toggle: () => (recording ? stop() : start()),
    stopIfRecording: () => { if (recording) stop(); },
    recording: () => !!recording,
    keyChanged: () => show(),
    togglePreview,
    pausePreview,
    setSinger: (v) => preview.setMix({ singer: v }),
    // The song is over: a recording stops, and one that isn't downloaded keeps the player open.
    ended: () => {
      if (recording) { stop(); return true; }
      return !!take && !keep;
    },
    unsaved: () => recording || stopping || (!!take && !keep),
    close: () => {
      if (closed) return;
      closed = true;
      meter.reset(); meterEl.hidden = true;
      if (nativeRec && (recording || starting || stopping)) {
        try { window.KaraokeTV.stopRecording(); } catch {}
      }
      clearNativeHooks();
      clearTimeout(stopTimer); stopTimer = null; stopping = false; nativeStopDone = null;
      stopTick(); preview.close();
      chain?.dispose?.(); chain = null;
      if (take && !keep) toast("Your recording was not downloaded, so it's gone.", "err");
      recording = false; player.taking = null; player.mine = null;
      release(mic); mic = null;
      release(pendingMic); pendingMic = null;
      window.removeEventListener("beforeunload", beforeUnload);
    },
  };
}

// "Save as video": an MP4 of the song with the lyrics in it, for playing without Karaoke. The
// server makes it (karaoke/export.py), so this page can be left meanwhile.
// `now` tells what the player is set to: { singer: 0..1, offset_ms }; `background`: its name.
function exportRow(e) {
  const what = `Singer ${Math.round(e.singer * 100)}%${e.offset_ms ? ` · Sync ${e.offset_ms} ms` : ""}${e.background_label === "Original" ? "" : ` · ${esc(e.background_label)}`}`;
  const button = (label) => `<button data-del="${esc(e.id)}" ${label === "Delete" ? 'data-file="1"' : ""}>${label}</button>`;
  if (e.status === "done" && !e.missing) {
    return `<div class="ex-row"><span>${what} · ${fmtBytes(e.size)}</span><a class="btn primary" href="/api/exports/${esc(e.id)}/file" download>Download</a>${button("Delete")}</div>
      <div class="muted small ex-file" dir="auto">${esc(e.file)}</div>`;
  }
  if (e.status === "done") return `<div class="ex-row"><span>${what}: the file was moved or deleted</span>${button("Remove")}</div>`;
  if (e.status === "error") return `<div class="notice err">${esc(e.error)}</div><div class="ex-row"><span>${what}</span>${button("Remove")}</div>`;
  const pct = Math.round(e.progress * 100);
  return `<div class="ex-row"><span>${what} · ${e.status === "queued" ? "waiting for another video" : `making the video… ${pct}%`}</span>${button("Cancel")}</div>
    <div class="ai-bar"><i style="width:${pct}%"></i></div>`;
}

function exportPanel(id, button, panel, now, background) {
  let closed = false, timer = null, list = [], folder = "", problem = "", busy = false, shown = "";
  const active = () => list.some((e) => e.status === "queued" || e.status === "running");

  async function refresh() {
    clearTimeout(timer);
    const before = new Map(list.map((e) => [e.id, e.status]));
    try {
      ({ exports: list, folder } = await api(`/api/songs/${id}/exports`));
      problem = "";
    } catch (e) {
      if (!problem) console.error("[karaoke] video list", e);  // the panel shows it
      problem = e.message;
    }
    if (closed) return;
    for (const e of list) {
      const was = before.get(e.id);
      if (was !== "queued" && was !== "running") continue;
      if (e.status === "done") toast(`The video is ready.${panel.hidden ? " Press Save as video to download it." : ""}`, "ok");
      if (e.status === "error") toast(`The video was not made: ${e.error}`, "err");
    }
    show();
    if (active() || !panel.hidden) timer = setTimeout(refresh, 1000);
  }
  function show() {
    button.classList.toggle("on", active());
    if (panel.hidden) return;
    const { singer, offset_ms } = now();
    const html = `<h3>Save as video</h3>
      <p class="muted small">Makes an MP4 with the lyrics in it that plays anywhere, without Karaoke. It sounds and looks as it does now: <b>singer at ${Math.round(singer * 100)}%</b>${offset_ms ? `, <b>sync ${offset_ms} ms</b>` : ""}, background <b dir="auto">${esc(background())}</b>. To change that, use 🎤 Singer and Background first.</p>
      <button class="primary" data-make ${busy ? "disabled" : ""}>Make video</button>
      ${problem ? `<div class="notice err">${esc(problem)}</div>` : ""}
      ${list.map(exportRow).join("")}
      ${list.some((e) => e.status === "done" && !e.missing) ? `<p class="muted small">Also on the computer that runs Karaoke, in <span dir="ltr">${esc(folder)}</span></p>` : ""}`;
    if (html !== shown) { shown = html; panel.innerHTML = html; }  // keep a button that is being pressed
  }
  panel.onclick = async (ev) => {
    const del = ev.target.closest("[data-del]");
    if (!del && !ev.target.closest("[data-make]")) return;
    if (del?.dataset.file && !confirm("Delete this video? Copies you downloaded are kept.")) return;
    busy = true; show();
    try {
      if (del) {
        await api(`/api/exports/${del.dataset.del}`, { method: "DELETE" });
        list = list.filter((e) => e.id !== del.dataset.del);
      } else await api(`/api/songs/${id}/exports`, { json: now() });
    } catch (e) { report(e, del ? "Could not remove the video" : "Could not make the video"); }
    busy = false;
    if (!closed) refresh();
  };
  button.onclick = () => { panel.hidden = !panel.hidden; shown = ""; show(); refresh(); };
  refresh();  // one may be in the making
  return {
    isOpen: () => !panel.hidden,
    hide: () => { panel.hidden = true; },
    show,
    close: () => { closed = true; clearTimeout(timer); },
  };
}

// ---------- behind the lyrics ----------
// What is behind the lyrics in the player: the song's video or cover, an animation that moves
// with the music (visuals.js), or a picture or looping video of the user's own.
class Backdrop {
  constructor(box, song, player, cfg) {
    this.box = box; this.song = song; this.player = player; this.cfg = cfg;
    this.now = null; this.drop();
  }
  drop() {  // what is shown now, and what is still loading for it
    this.stop?.abort();
    if (this.vid) { this.vid.pause(); this.vid.removeAttribute("src"); this.vid.load(); }
    if (this.file?.ahead) URL.revokeObjectURL(this.file.src);
    this.visual?.close();
    this.vid = null;      // a video that is playing
    this.sync = null;     // ... kept with the song, if it is the song's own
    this.file = null;     // { src, ahead } of videoAhead
    this.visual = null;
    this.drawn = "";
    this.box.innerHTML = "";
  }
  usesVideo(bg) { return bg.kind === "original" && this.song.has_video; }
  // bg: background_now of the server. Returns when it can play; tell: see tally.
  async show(bg, tell = () => {}) {
    const same = this.now?.id === bg.id;
    this.now = bg;
    this.box.style.setProperty("--back", bg.brightness);
    if (this.visual) { this.visual.brightness = bg.brightness; this.drawn = ""; }
    if (same) return;
    this.drop();
    if (bg.notice) toast(bg.notice, "err");
    const { signal } = this.stop = new AbortController();
    const id = this.song.id;
    const failed = (what) => { if (!signal.aborted) report(new Error("Choose another background."), what); };
    if (this.usesVideo(bg)) {
      this.box.innerHTML = `<video muted playsinline preload="auto" ${TV ? `poster="/media/${id}/thumb.jpg"` : ""}></video>`;
      this.vid = this.box.firstChild; this.sync = new VideoSync(this.vid);
      const file = await Promise.race([videoAhead(`/media/${id}/video`, this.cfg.video_ahead_mb * 1e6, tell, signal),
        new Promise((done) => signal.addEventListener("abort", () => done(null)))]);
      if (signal.aborted) { if (file?.ahead) URL.revokeObjectURL(file.src); return; }
      this.file = file; this.vid.src = file.src;
      if (this.player.playing) this.play();
    } else if (bg.kind === "original") {
      this.box.innerHTML = `<div class="back-art" ${TV ? `style="${artStyle(this.song)}"` : ""}>${artImg(this.song)}</div>`;
    } else if (bg.kind === "picture") {
      this.box.innerHTML = `<img src="${esc(bg.url)}" alt="">`;
      this.box.firstChild.onerror = () => failed("The picture could not be shown");
    } else if (bg.kind === "loop") {
      this.box.innerHTML = `<video src="${esc(bg.url)}" muted loop playsinline preload="auto"></video>`;
      this.vid = this.box.firstChild;
      this.vid.onerror = () => failed("The video behind the lyrics could not be played");
      if (this.player.playing) this.play();
    } else if (bg.kind === "visual") {
      this.box.innerHTML = "<canvas></canvas>";
      try {
        this.visual = new Visual(this.box.firstChild, bg.id, TV ? this.cfg.visual_tv_width : this.cfg.visual_width);
      } catch (e) {
        console.warn("[karaoke] no animation, plain background instead", { fallback: true, style: bg.id, why: e.message });
        toast("This screen can't show the animation. The background stays plain.", "err");
        this.box.innerHTML = "";
        return;
      }
      this.visual.brightness = bg.brightness;
      this.follow(this.visual, signal);  // not waited for: until then it stands still
    }
  }
  async follow(visual, signal) {
    try {
      const resp = await fetch(`/media/${this.song.id}/levels`, { signal });
      if (!resp.ok) throw new Error((await resp.json().catch(() => ({}))).error || `status ${resp.status}`);
      const levels = new Levels(await resp.arrayBuffer(), this.player.gainV.gain.value, this.cfg.visual_strength);
      if (signal.aborted) return;
      visual.levels = levels; this.drawn = "";
    } catch (e) { if (!signal.aborted && !PHONE_LIBRARY) report(e, "The animation can't move with the music"); }
  }
  play() {
    if (!this.vid || (this.sync && !this.file)) return;  // still loading
    this.sync?.moveTo(this.player.time);
    this.vid.play().catch((e) => { if (e.name !== "AbortError") console.warn("[karaoke] video behind the lyrics not started", e); });
  }
  pause() { this.vid?.pause(); }
  moveTo(t) { if (this.file) this.sync?.moveTo(t); }
  setSinger(v) { if (this.visual?.levels) { this.visual.levels.singer = v; this.drawn = ""; } }
  // How far the song can play without waiting for its video, in seconds.
  loadedUntil() { return !this.sync || !this.file || this.file.ahead ? Infinity : bufferedUntil(this.vid); }
  tick(t, now) {
    if (this.player.playing && this.file) this.sync?.follow(t, now);
    if (!this.visual) return;
    const fps = TV ? this.cfg.visual_tv_fps : this.cfg.visual_fps;
    const what = `${t.toFixed(3)} ${innerWidth}x${innerHeight}`;
    // 3: the screen's own pictures don't come exactly on time.
    if (what === this.drawn || (this.drawn && now - this.drawnAt < 1000 / fps - 3)) return;
    this.drawn = what; this.drawnAt = now;
    this.visual.draw(t);
  }
  close() { this.drop(); }
}

const backgroundNow = (list) => ({ ...list.choices.find((c) => c.id === list.now), brightness: list.brightness });

// The choices for one song: in the player's panel, and on the phone's Remote page.
// changed(list) is called with what the server answers to a change, and while the slider moves.
function backgroundPicker(box, song, changed) {
  let list = null, closed = false, busy = "", problem = "";
  const picture = (c) => (c.id === "original" ? artImg(song) : c.thumb ? `<img src="${esc(c.thumb)}" alt="">` : "");
  function show() {
    if (closed) return;
    if (!list) { box.innerHTML = problem ? `<div class="notice err">${esc(problem)}</div>` : `<p class="muted small">Loading…</p>`; return; }
    const forAll = list.for_all === list.now && !list.own;
    box.innerHTML = `<div class="bg-tiles">${list.choices.map((c) => `<div class="bg-tile">
        <button class="bg-pick" data-id="${esc(c.id)}" aria-pressed="${c.id === list.now}" ${busy ? "disabled" : ""}>
          <span class="bg-pic">${picture(c)}</span><span class="bg-name" dir="auto">${esc(c.label)}</span></button>
        ${c.url && !WEB ? `<button class="bg-del" data-del="${esc(c.id)}" title="Delete" aria-label="Delete ${esc(c.label)}" ${busy ? "disabled" : ""}>✕</button>` : ""}</div>`).join("")}
        ${WEB ? "" : `<div class="bg-tile"><label class="bg-pick bg-add"><span class="bg-pic">${icon("plus")}</span><span class="bg-name">Add your own</span>
          <input type="file" accept="image/jpeg,image/png,image/webp,image/gif,video/*" hidden ${busy ? "disabled" : ""}></label></div>`}</div>
      ${busy ? `<p class="small">${esc(busy)}</p>` : ""}
      <label class="bg-light">Brightness <input type="range" min="0" max="100" value="${Math.round(list.brightness * 100)}"></label>
      ${forAll ? `<p class="muted small">Used for all songs. Choose another one to change it for this song.</p>`
        : `<button data-all ${busy ? "disabled" : ""}>Use for all songs</button>`}`;
  }
  const put = async (json) => { list = await api(`/api/songs/${song.id}/background`, { method: "PUT", json }); changed(list); };
  async function load() {
    try { list = await api(`/api/backgrounds?song_id=${song.id}`); } catch (e) { problem = e.message; console.error("[karaoke] backgrounds", e); }
    show();
  }
  box.onclick = async (ev) => {
    const pick = ev.target.closest("[data-id]"), del = ev.target.closest("[data-del]"), all = ev.target.closest("[data-all]");
    if (!pick && !del && !all) return;
    if (del && !confirm("Delete this background? Songs that use it show the one for all songs.")) return;
    try {
      if (del) {
        await api(`/api/backgrounds/${del.dataset.del}`, { method: "DELETE" });
        list = await api(`/api/backgrounds?song_id=${song.id}`); changed(list);
      } else await put(all ? { background: list.now, for_all: true } : { background: pick.dataset.id });
    } catch (e) { report(e, del ? "Could not delete the background" : "Could not change the background"); }
    show();
  };
  box.oninput = (ev) => { if (ev.target.type === "range") { list.brightness = ev.target.value / 100; changed(list); } };
  box.onchange = async (ev) => {
    const input = ev.target;
    if (input.type === "range") {
      try { await put({ brightness: input.value / 100 }); } catch (e) { report(e, "Could not change the brightness"); }
      return;
    }
    const file = input.files[0];
    if (!file) return;
    busy = `Adding ${file.name}…`; show();
    try {
      const form = new FormData();
      form.append("file", file);
      const added = await api("/api/backgrounds", { method: "POST", body: form });
      if (added.notice) toast(added.notice);
      await put({ background: added.id });
    } catch (e) { report(e, "Could not add the background"); }
    busy = ""; show();
  };
  show(); load();
  return { load, close: () => { closed = true; } };
}

function backgroundPanel(song, button, panel, changed, player) {
  let picker = null;
  // Screen mirroring to a TV shows the picture a couple of seconds late. The sound waits as
  // long, so the lyrics on the TV match what is heard. For this visit only: then it is off.
  const mirror = !TV && player;
  if (mirror) player.setLag(Number(sessionGet("mirrorLag")) || 0);
  const showLag = () => {
    button.classList.toggle("on", !!player?.lag);
    const out = panel.querySelector(".mirror-lag b");
    if (out) out.textContent = `${player.lag.toFixed(2)} s`;
  };
  showLag();
  button.onclick = () => {
    panel.hidden = !panel.hidden;
    if (panel.hidden) return;
    if (picker) { picker.load(); return; }
    panel.innerHTML = `<h3>Background</h3><div class="bg-picker"></div>
      ${mirror ? `<div class="mirror-lag"><div><b class="mirror-title">Screen mirroring to a TV</b>
          <div class="muted small">Picture late on the TV? Delay the sound to match it.</div></div>
        <span class="mirror-ctl"><button class="lib-btn" data-lag="-0.25" aria-label="Less sound delay">−</button>
          <b>${player.lag.toFixed(2)} s</b><button class="lib-btn" data-lag="0.25" aria-label="More sound delay">+</button></span></div>` : ""}`;
    picker = backgroundPicker(panel.querySelector(".bg-picker"), song, changed);
    panel.querySelector(".mirror-lag")?.addEventListener("click", (ev) => {
      const b = ev.target.closest("[data-lag]");
      if (!b) return;
      player.setLag(Math.round((player.lag + Number(b.dataset.lag)) * 100) / 100);
      sessionSet("mirrorLag", String(player.lag));
      showLag();
    });
  };
  return { isOpen: () => !panel.hidden, hide: () => { panel.hidden = true; }, close: () => picker?.close(),
    refresh: () => { if (!panel.hidden) picker?.load(); } };
}

// ---------- TV ----------
// Material-style icons (24px grid).
const ICON = {
  more: "M5 10a2 2 0 1 0 0 4 2 2 0 0 0 0-4m7 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4m7 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4",
  radio: "M20 6H8.3l8.26-3.34L15.88 1 3.24 6.15C2.51 6.43 2 7.17 2 8v12a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2M7 20a3 3 0 1 1 0-6 3 3 0 0 1 0 6m13-8h-2v-2h-2v2H4V8h16z",
  dj: "M5 13h3v7H5zm5.5-5h3v12h-3zM16 12h3v8h-3zM18.5 2l.9 2.6L22 5.5l-2.6.9-.9 2.6-.9-2.6L15 5.5l2.6-.9z",
  sparkle: "M10.5 5l2 5.5 5.5 2-5.5 2-2 5.5-2-5.5L3 12.5l5.5-2zM18.5 2l.9 2.6L22 5.5l-2.6.9-.9 2.6-.9-2.6L15 5.5l2.6-.9z",
  share: "M18 16.08c-.76 0-1.44.3-1.96.77L8.91 12.7c.05-.23.09-.46.09-.7s-.04-.47-.09-.7l7.05-4.11c.54.5 1.25.81 2.04.81 1.66 0 3-1.34 3-3s-1.34-3-3-3-3 1.34-3 3c0 .24.04.47.09.7L8.04 9.81C7.5 9.31 6.79 9 6 9c-1.66 0-3 1.34-3 3s1.34 3 3 3c.79 0 1.5-.31 2.04-.81l7.12 4.16c-.05.21-.08.43-.08.65 0 1.61 1.31 2.92 2.92 2.92s2.92-1.31 2.92-2.92-1.31-2.92-2.92-2.92z",
  link: "M3.9 12c0-1.71 1.39-3.1 3.1-3.1h4V7H7c-2.76 0-5 2.24-5 5s2.24 5 5 5h4v-1.9H7c-1.71 0-3.1-1.39-3.1-3.1zM8 13h8v-2H8v2zm9-6h-4v1.9h4c1.71 0 3.1 1.39 3.1 3.1s-1.39 3.1-3.1 3.1h-4V17h4c2.76 0 5-2.24 5-5s-2.24-5-5-5z",
  chat: "M20 2H4c-1.1 0-2 .9-2 2v18l4-4h14c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2z",
  send: "M2.01 21 23 12 2.01 3 2 10l15 2-15 2z",
  sms: "M20 2H4c-1.1 0-1.99.9-1.99 2L2 22l4-4h14c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2zM9 11H7V9h2v2zm4 0h-2V9h2v2zm4 0h-2V9h2v2z",
  mail: "M20 4H4c-1.1 0-1.99.9-1.99 2L2 18c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V6c0-1.1-.9-2-2-2zm0 4-8 5-8-5V6l8 5 8-5v2z",
  shuffle: "M3 5h3.5l4 4-1.4 1.4L5.7 7H3zm13-2h5v5l-1.8-1.8L6.5 19H3v-2h2.7L17.8 4.8zm-2.5 10.6 1.4-1.4 4.3 4.3L21 15v5h-5l1.8-2z",
  sliders: "M3 6h4V4h2v6H7V8H3zm8 0h10v2H11zM3 16h10v2H3zm12-2h2v2h4v2h-4v2h-2z",
  sort: "M3 5h18v2H3zm0 6h13v2H3zm0 6h7v2H3z",
  car: "M5 4h14l3 8v8h-3v-2H5v2H2v-8zm1.4 2-1.8 5h14.8l-1.8-5zM6 13a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3m12 0a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3",
  queue: "M3 5h18v2H3zm0 5h12v2H3zm0 5h12v2H3zm14-4v9l6-4.5z",
  back: "M15.4 4.6 8 12l7.4 7.4 1.4-1.4-6-6 6-6z",
  edit: "M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.42l-2.33-2.33a1 1 0 0 0-1.42 0l-1.83 1.83 3.75 3.75 1.83-1.83z",
  star: "M12 2L15 8.6 22.5 9.5 17 14.7 18.5 22 12 18.3 5.5 22 7 14.7 1.5 9.5 9 8.6Z",
  filter: "M10 18h4v-2h-4v2zM3 6v2h18V6H3zm3 7h12v-2H6v2z",
  play: "M8 5v14l11-7z",
  previous: "M6 6h2v12H6zm3 6 8.5 6V6z",
  next: "M6 18l8.5-6L6 6v12zM16 6v12h2V6h-2z",
  add: "M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6v2z",
  chevron: "M16.59 8.59 12 13.17 7.41 8.59 6 10l6 6 6-6z",
  close: "M19 6.41 17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z",
  playlist: "M15 6H3v2h12V6zm0 4H3v2h12v-2zM3 16h8v-2H3v2zM17 6v8.18c-.31-.11-.65-.18-1-.18-1.66 0-3 1.34-3 3s1.34 3 3 3 3-1.34 3-3V8h3V6h-5z",
  pause: "M6 19h4V5H6v14zm8-14v14h4V5h-4z",
  restart: "M12 5V1L7 6l5 5V7c3.31 0 6 2.69 6 6s-2.69 6-6 6-6-2.69-6-6H4c0 4.42 3.58 8 8 8s8-3.58 8-8-3.58-8-8-8z",
  rew: "M11 18V6l-8.5 6 8.5 6zm.5-6l8.5 6V6l-8.5 6z",
  ff: "M4 18l8.5-6L4 6v12zm9-12v12l8.5-6L13 6z",
  list: "M3 13h2v-2H3v2zm0 4h2v-2H3v2zm0-8h2V7H3v2zm4 4h14v-2H7v2zm0 4h14v-2H7v2zM7 7v2h14V7H7z",
  mic: "M12 14c1.66 0 2.99-1.34 2.99-3L15 5c0-1.66-1.34-3-3-3S9 3.34 9 5v6c0 1.66 1.34 3 3 3zm5.3-3c0 3-2.54 5.1-5.3 5.1S6.7 14 6.7 11H5c0 3.41 2.72 6.23 6 6.72V21h2v-3.28c3.28-.48 6-3.3 6-6.72h-1.7z",
  minus: "M19 13H5v-2h14v2z",
  record: "M12 5a7 7 0 1 0 0 14 7 7 0 0 0 0-14z",
  stop: "M6 6h12v12H6z",
  trash: "M6 19c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V7H6v12zM19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z",
  search: "M15.5 14h-.79l-.28-.27A6.47 6.47 0 0 0 16 9.5 6.5 6.5 0 1 0 9.5 16c1.61 0 3.09-.59 4.23-1.57l.27.28v.79l5 4.99L20.49 19l-4.99-5zm-6 0C7.01 14 5 11.99 5 9.5S7.01 5 9.5 5 14 7.01 14 9.5 11.99 14 9.5 14z",
  plus: "M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6v2z",
  sync: "M15 1H9v2h6V1zm-4 13h2V8h-2v6zm8.03-6.61l1.42-1.42c-.43-.51-.9-.99-1.41-1.41l-1.42 1.42C16.07 4.74 14.12 4 12 4c-4.97 0-9 4.03-9 9s4.02 9 9 9 9-4.03 9-9c0-2.12-.74-4.07-1.97-5.61zM12 20c-3.87 0-7-3.13-7-7s3.13-7 7-7 7 3.13 7 7-3.13 7-7 7z",
  warn: "M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z",
  headphones: "M12 3a9 9 0 0 0-9 9v7c0 1.1.9 2 2 2h4v-8H5v-1a7 7 0 0 1 14 0v1h-4v8h4c1.1 0 2-.9 2-2v-7a9 9 0 0 0-9-9z",
  save: "M19 9h-4V3H9v6H5l7 7 7-7zM5 18v2h14v-2H5z",
  background: "M4 4h7V2H4c-1.1 0-2 .9-2 2v7h2V4zm6 9l-4 5h12l-3-4-2.03 2.71L10 13zm7-4.5c0-.83-.67-1.5-1.5-1.5S14 7.67 14 8.5s.67 1.5 1.5 1.5S17 9.33 17 8.5zM20 2h-7v2h7v7h2V4c0-1.1-.9-2-2-2zm0 18h-7v2h7c1.1 0 2-.9 2-2v-7h-2v7zM4 13H2v7c0 1.1.9 2 2 2h7v-2H4v-7z",
  fullscreen: "M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z",
  windowed: "M5 16h3v3h2v-5H5v2zm3-8H5v2h5V5H8v3zm6 11h2v-3h3v-2h-5v5zm2-11V5h-2v5h5V8h-3z",
  video: "M17 10.5V7c0-.55-.45-1-1-1H4c-.55 0-1 .45-1 1v10c0 .55.45 1 1 1h12c.55 0 1-.45 1-1v-3.5l4 4v-11l-4 4z",
  note: "M12 3v10.55c-.59-.34-1.27-.55-2-.55-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4V7h4V3h-6z",
  cast: "M21 3H3c-1.1 0-2 .9-2 2v3h2V5h18v14h-7v2h7c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zM1 18v3h3c0-1.66-1.34-3-3-3zm0-4v2c2.76 0 5 2.24 5 5h2c0-3.87-3.13-7-7-7zm0-4v2c4.97 0 9 4.03 9 9h2c0-6.08-4.93-11-11-11z",
};
const icon = (name, cls = "") => `<svg class="ic ${cls}" viewBox="0 0 24 24" aria-hidden="true"><path d="${ICON[name]}"/></svg>`;

// Generated cover colours for songs without a picture: stable per song.
function artHue(s) {
  let h = 0;
  for (const ch of String(s)) h = (h * 31 + ch.codePointAt(0)) % 360;
  return h;
}
function artStyle(song) {
  const h = artHue(song.id + song.title);
  return `--h1:${h};--h2:${(h + 50) % 360}`;
}
// <img> for the song's artwork; on 404 the generated cover underneath shows instead.
// A song's own picture; if it has none, its singer's (server: singers.py); else the coloured
// square behind it shows.
const artImg = (song) => `<img class="art-img" src="/media/${song.id}/thumb.jpg" alt="" loading="lazy"${song.singer_picture ? ` data-alt="${esc(song.singer_picture)}"` : ""} onerror="artFailed(this)">`;
window.artFailed = (img) => {
  const alt = img.dataset.alt;
  if (!alt) { img.remove(); return; }
  delete img.dataset.alt;
  img.classList.add("singer-art");
  img.src = alt;
};
// A singer's picture in a round avatar, else the first letter of their name.
const singerImg = (picture) => (picture ? `<img class="art-img singer-art" src="${esc(picture)}" alt="" loading="lazy" onerror="this.remove()">` : "");

function clockText() {
  return new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

// Move focus to the nearest focusable element in the D-pad direction (geometry based).
function spatialMove(dir, selector, root = document) {
  const items = [...root.querySelectorAll(selector)].filter((el) => el.offsetParent !== null && !el.disabled);
  const cur = document.activeElement;
  if (!items.includes(cur)) { items[0]?.focus(); return !!items[0]; }
  const a = cur.getBoundingClientRect();
  const ax = a.left + a.width / 2, ay = a.top + a.height / 2;
  let best = null, bestScore = Infinity;
  for (const el of items) {
    if (el === cur) continue;
    const b = el.getBoundingClientRect();
    const dx = b.left + b.width / 2 - ax, dy = b.top + b.height / 2 - ay;
    const along = { left: -dx, right: dx, up: -dy, down: dy }[dir];
    if (along <= 1) continue;
    const across = dir === "left" || dir === "right" ? Math.abs(dy) : Math.abs(dx);
    const score = along + across * 2;
    if (score < bestScore) { bestScore = score; best = el; }
  }
  if (best) best.focus();
  return !!best;
}
// Which box of a grid the D-pad goes to from box i: boxes are { x, y } of their top left corner,
// in reading order. Up and down go to the next row, even if it has no box right there (the last
// row is often short). At an edge: -1.
function gridStep(dir, boxes, i) {
  const { x, y } = boxes[i], back = dir === "left" || dir === "up";
  const sameRow = (b) => Math.abs(b.y - y) <= 1;
  if (dir === "left" || dir === "right") {
    const next = i + (back ? -1 : 1);
    return boxes[next] && sameRow(boxes[next]) ? next : -1;
  }
  let best = -1;
  boxes.forEach((b, k) => {
    if (sameRow(b) || (b.y < y) !== back) return;
    const now = boxes[best], rowsApart = now ? Math.abs(b.y - y) - Math.abs(now.y - y) : -2;
    if (rowsApart < -1 || (rowsApart <= 1 && Math.abs(b.x - x) < Math.abs(now.x - x))) best = k;
  });
  return best;
}
// The same for elements on the screen, in any order: the one to go to from el, or undefined.
function gridNext(dir, els, el) {
  const boxes = els.map((e) => ({ e, x: e.offsetLeft, y: e.offsetTop }))  // not moved by the focus effect
    .sort((a, b) => (Math.abs(a.y - b.y) > 1 ? a.y - b.y : a.x - b.x));
  return boxes[gridStep(dir, boxes, boxes.findIndex((b) => b.e === el))]?.e;
}
const DPAD = { ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down" };

const STEP_DOING = { download: "Downloading", extract: "Reading", separate: "Removing the voice",
  transcribe: "Writing the lyrics", correct: "Checking the words", align: "Timing the words" };
let listRefreshMs = 4000;  // Settings → Display, once the server has answered
let serverRuntime = null;  // AI components status from the last /api/songs (see aiCard)
function preparing(song) {
  const steps = (song.steps || []).filter((s) => s.status !== "skipped");
  const done = steps.filter((s) => s.status === "done").length;
  const running = steps.find((s) => s.status === "running");
  if (!running && song.status === "queued" && serverRuntime?.state === "installing") {
    const pct = serverRuntime.total_bytes ? Math.round((serverRuntime.done_bytes / serverRuntime.total_bytes) * 100) : 0;
    return { pct, text: `Getting the AI ready on the server… ${pct}%` };
  }
  return { pct: steps.length ? Math.round((done / steps.length) * 100) : 0,
    text: running ? `${STEP_DOING[running.name] || running.name}…` : "Waiting in line…" };
}

// The TV's on-screen keyboard. Either one finds Persian songs (karaoke/search.py).
const TV_KEYS = { en: "abcdefghijklmnopqrstuvwxyz1234567890", fa: "ابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی" };

// Its letters, space, delete, and the other alphabet (Search and Filter).
function tvKeyboard(lang) {
  const other = lang === "fa" ? "en" : "fa";
  return `<div class="tvs-keys" dir="${lang === "fa" ? "rtl" : "ltr"}">${[...TV_KEYS[lang]].map((k) => `<button class="tvk" data-k="${k}">${k}</button>`).join("")}</div>
    <div class="tvs-keys"><button class="tvk wide" data-do="space">space</button><button class="tvk wide" data-do="delete">⌫ delete</button><button class="tvk wide" data-do="${other}" lang="${other}">${other === "fa" ? "فارسی" : "English"}</button></div>`;
}
// A singer's name for finding it: small letters, no accents, one form of each Persian letter.
const singerWords = (text) => text.normalize("NFKD").replace(/[\u0300-\u036f\u064b-\u065f\u0670]/g, "").toLowerCase()
  .replace(/[يى]/g, "ی").replace(/ك/g, "ک").replace(/[أإآ]/g, "ا").split(/[^\p{L}\p{N}]+/u).filter(Boolean);
// Every word typed is the start of a word of the name ("ali mol" finds Ali Molaei).
const singerFits = (name, words) => { const have = singerWords(name); return words.every((w) => have.some((h) => h.startsWith(w))); };
const PICK_SINGERS = 60;  // the most a filter list shows at once: more letters narrow it

const ADD_CARD = { id: "add" };  // "Add a new song" in the TV's list (song ids are longer)
// The TV's home screen is made once and kept while a song plays: back from a song it is there
// at once, on that song, and then only what changed meanwhile is drawn again.


// Use the same public song URL as Share on the phone. Decode the QR as an
// image so XML from a network response never becomes part of the page.
async function shareOnTv(song, fromHome = false) {
  if (!song || tvShare) return;
  const seq = routeSeq;
  const dlg = document.createElement("dialog");
  const back = window.karaokeBack;
  const was = document.activeElement;
  tvShare = dlg;
  dlg.className = "tv-share";
  dlg.innerHTML = `<h2 dir="auto">${esc(song.title)}</h2><p>Preparing link…</p><button>Close</button>`;
  const close = () => {
    if (tvShare !== dlg) return true;
    tvShare = null;
    dlg.remove();
    if (seq === routeSeq) {
      window.karaokeBack = back;
      if (fromHome) window.KaraokeHome.showHome("");
      else was?.focus();
    }
    return true;
  };
  dlg.querySelector("button").onclick = close;
  dlg.oncancel = close;
  window.karaokeBack = close;
  document.body.append(dlg);
  if (fromHome) window.KaraokeHome.showWeb();
  dlg.showModal();
  dlg.querySelector("button").focus();
  try {
    const [link, url] = await Promise.all([api(`/api/songs/${encodeURIComponent(song.id)}/share`), songShareUrl(song)]);
    if (tvShare !== dlg) return;
    if (link.url !== url) throw new Error("Web player address changed");
    const image = document.createElement("img");
    image.alt = "Scan on your phone to open this song";
    image.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(link.qr);
    const text = dlg.querySelector("p");
    text.textContent = url;
    text.before(image);
  } catch (e) {
    console.error("[karaoke] TV share failed", { status: e.status });
    if (tvShare === dlg) dlg.querySelector("p").textContent = "Cannot share this song. Check the web player in Settings.";
  }
}

function tvQuickPlay(kind, songs, picker) {
  if (kind === "singers") { picker(); return; }
  if (!["dj", "shuffle", "surprise", "radio"].includes(kind)) return;
  const ready = songs.filter((song) => song.status === "ready");
  if (!ready.length) { window.KaraokeHome.toast("No playable songs in this selection."); return; }
  return playMix(kind, ready, ready);
}

async function viewTvLibrary() {
  if (tvHome) { tvHome.resume(); return; }
  $app.innerHTML = `<div class="tvl">
    <div class="tvl-back"><div class="tvl-backimg" id="back0"></div><div class="tvl-backimg" id="back1"></div></div>
    <div class="tvl-scroll" id="scroller">
      <div class="tvl-head">
        <header class="tvl-top">
          <div class="tvl-brand"><img class="tvl-logo" src="/icon.svg" alt="">Karaoke</div>
          <div class="tvl-right">
            <button class="tvl-find" id="tvAdd" hidden>${icon("plus")}Add song</button>
            <button class="tvl-find" id="tvFilter">${icon("filter")}<span id="tvFilterText">All songs</span></button>
            <button class="tvl-find" id="tvFind">${icon("search")}Search</button>
            <div class="tvl-clock" id="tvClock">${clockText()}</div></div>
        </header>
        <section class="tvl-hero" id="hero"></section>
      </div>
      <div class="tvl-view"><div class="tvl-rows" id="rows"><div class="tvl-empty"><div class="tv-spinner"></div></div></div></div>
    </div>
    <div class="tva" id="adder" role="dialog" aria-label="Add a new song" hidden></div>
    <div class="tvs" id="finder" role="dialog" aria-label="Find a song" hidden></div>
    <div class="tvs" id="picker" role="dialog" aria-label="Choose which songs to show" hidden></div>
  </div>`;
  const rows = document.getElementById("rows"), hero = document.getElementById("hero");
  const clock = document.getElementById("tvClock"), scroller = document.getElementById("scroller");
  const backs = [document.getElementById("back0"), document.getElementById("back1")];
  let alive = true, timer = null, lastKey = "", songs = [], playlists = [], backLayer = 0, heroId = null;
  let perRow = 4, backTimer = null, lastMove = 0, order = [], firstShow = true;
  // The Android TV app draws this screen itself, as smoothly as the TV's own home screen
  // (tv-app TvHome.kt): this page works out what is on it and sends it there, and does Search,
  // Filter, Add a new song and the songs. Browsers, and older apps, draw it here.
  const NATIVE = typeof window.KaraokeHome?.home === "function";
  const listSeen = { text: "" };  // the song list as last read: unchanged, it isn't read again
  // The home screen's Radio button: the station's name, none if it is off in Settings.
  const radioName = () => (settingsCache?.values.radio_on === false ? "" : settingsCache?.values.radio_name || RADIO_DEFAULTS.radio_name);
  if (NATIVE) getSettings().catch((e) => console.warn("[karaoke] the radio button shows the default name, the settings can't be read", { fallback: true }, e));
  const last = sessionGet("lastSung");
  songEnded = false;
  let clockTimer = null;

  const adder = document.getElementById("adder"), addBtn = document.getElementById("tvAdd");
  addBtn.onclick = openAdder;
  let selectedGroup = null, shelfOrders = new Map();
  const byId = (id) => (id === ADD_CARD.id ? ADD_CARD : songs.find((x) => x.id === id));
  let knownIds = new Set();  // songs there were when "Add a new song" opened

  function showHero(song) {
    if (!song || song.id === heroId) return;
    heroId = song.id;
    const add = song.id === ADD_CARD.id, ready = song.status === "ready";
    const prep = add || ready ? null : preparing(song);
    const kind = song.has_video ? "Music video" : "Audio";
    const title = add ? "Add your first song" : song.title;
    const meta = add ? ["Scan a code with your phone and paste a YouTube link"]
      : [song.artist, song.duration ? fmt(song.duration) : ""].filter(Boolean);
    hero.innerHTML = `
      <div class="tvl-eyebrow">${icon(add ? "plus" : song.has_video ? "video" : "note")}${add ? "From your phone" : ready ? `${kind} karaoke` : "Being prepared"}</div>
      <h1 class="tvl-title" dir="auto">${esc(title)}</h1>
      <div class="tvl-meta">${meta.map((m) => `<span dir="auto">${esc(m)}</span>`).join("")}</div>
      ${prep ? `<div class="tvl-prep"><div class="bar"><i style="width:${prep.pct}%"></i></div><span>${esc(prep.text)}</span></div>`
        : `<div class="tvl-hint"><span class="key">OK</span>${add ? "Show QR code" : "Sing now"}</div>`}`;
    // Scale long titles down before resorting to an ellipsis. Keep the artist and cue still.
    const heading = hero.querySelector("h1");
    if (heading.scrollWidth > heading.clientWidth)
      heading.style.fontSize = `${Math.max(2.6, 4.5 * heading.clientWidth / heading.scrollWidth)}rem`;
    // Cross-fade the backdrop to this song's artwork (or its generated colours), once the
    // selection rests: a big picture for every song passed on the way would make moving slow.
    clearTimeout(backTimer);
    backTimer = setTimeout(() => {
      if (heroId !== song.id) return;
      backLayer ^= 1;
      const next = backs[backLayer], prev = backs[backLayer ^ 1];  // also while a song plays
      next.setAttribute("style", add ? "--h1:260;--h2:310" : artStyle(song));
      next.innerHTML = `<div class="tvl-record"></div>${add ? "" : artImg(song)}`;
      next.classList.add("on"); prev.classList.remove("on");
    }, 260);
  }

  function card(song, line = null) {
    const ready = song.status === "ready";
    const prep = ready ? null : preparing(song);
    return `<button class="tvc ${ready ? "" : "busy"}" data-id="${song.id}">
      <div class="tvc-art" style="${artStyle(song)}">
        <div class="tvl-record"></div>${artImg(song)}
        ${ready ? `<span class="tvc-dur">${fmt(song.duration)}</span>`
          : `<span class="tvc-busy"><span>${esc(prep.text)}</span><span class="bar"><i style="width:${prep.pct}%"></i></span></span>`}
      </div>
      <div class="tvc-title" dir="auto">${esc(song.title)}</div>
      <div class="tvc-sub" dir="auto">${line ? `“${esc(line)}”` : esc(song.artist || "")}</div>
    </button>`;
  }

  const addCard = `<button class="tvc add" data-id="${ADD_CARD.id}">
      <div class="tvc-art"><span class="tvc-gen">${icon("plus")}</span></div>
      <div class="tvc-title">Add a new song</div><div class="tvc-sub">With your phone</div></button>`;

  // "Add a new song": a QR code for the guests' page (viewGuest), and what they add.
  const adding = () => !adder.hidden;
  async function openAdder() {
    if (NATIVE) window.KaraokeHome.showWeb();
    knownIds = new Set(songs.map((x) => x.id));
    adder.innerHTML = `<div class="tva-qr" id="tvaQr"><div class="tv-spinner"></div></div>
      <div class="tva-side"><h1>Add a new song</h1>
        <ol><li>Connect your phone to the same Wi-Fi as this TV.</li>
          <li>Scan the code with the phone's camera.</li>
          <li>Paste a YouTube link. The song shows up here by itself.</li></ol>
        <div class="tva-url" id="tvaUrl"></div>
        <div class="tva-news" id="tvaNews" aria-live="polite"></div>
        <button class="tva-done" id="tvaDone">Done</button></div>`;
    adder.hidden = false;
    document.getElementById("tvaDone").onclick = closeAdder;
    document.getElementById("tvaDone").focus();
    const box = document.getElementById("tvaQr");
    try {
      const { add } = await api("/api/connect");
      if (!box.isConnected) return;
      if (add === undefined) throw new Error("Karaoke was updated on the computer. Restart its server there: Karaoke's menu → Restart server.");
      if (!add) throw new Error("The Karaoke computer is not connected to a network.");
      box.innerHTML = add.qr;
      document.getElementById("tvaUrl").innerHTML = `Or open <b>${esc(add.url.replace("http://", ""))}</b> in the phone's browser`;
    } catch (e) {
      console.error("[karaoke] could not make the add-a-song code", e);
      if (box.isConnected) { box.classList.add("failed"); box.textContent = `Can't show the code. ${e.message} Press Done and try again.`; }
    }
  }
  function closeAdder() {
    adder.hidden = true; adder.innerHTML = "";
    if (NATIVE) { window.KaraokeHome.showHome(":add"); return; }
    if (!addBtn.hidden) addBtn.focus({ preventScroll: true });
    else pick(cardOf(ADD_CARD.id) || firstCard(), "auto");
  }
  function showNews(problem = "") {
    const el = document.getElementById("tvaNews");
    if (!el) return;
    const fresh = songs.filter((x) => !knownIds.has(x.id));
    const state = (x) => ({ ready: "Ready to sing", error: "Could not be prepared", new: "Added" })[x.status] || preparing(x).text;
    const html = problem ? `<div class="err">${esc(problem)}</div>` : fresh.slice(0, 3).map((x) =>
      `<div><b dir="auto">${esc(x.title)}</b><span>${esc(state(x))}</span></div>`).join("")
      + (fresh.length > 3 ? `<div><span>and ${fresh.length - 3} more</span></div>` : "");
    if (el.innerHTML !== html) el.innerHTML = html;
  }

  // "Search": letters on the left, the songs found on the right.
  const finder = document.getElementById("finder"), findBtn = document.getElementById("tvFind");
  const picker = document.getElementById("picker"), filterBtn = document.getElementById("tvFilter");
  const filter = songFilter("tv");
  let filters = null;
  const filterText = document.getElementById("tvFilterText");  // kept: a song may be on the page
  function showFilterButton() {
    filterText.textContent = filter.on ? filterName(filter, filters) : "All songs";
    if (picking()) drawPicker();
  }
  // Filter: which songs to show, chosen with the remote. Languages are few: a row at the top.
  // Singers are many: type a few letters of a name, and the singers it fits are on the right,
  // those with the most songs first. OK on one shows their songs.
  const picking = () => !picker.hidden;
  let pickQuery = "", pickKeyEl = null, pickFound = null;  // pickFound: the server's singers for pickQuery
  const pickChip = (value, text, count, chosen) => `<button class="tvk tvf-chip" data-lang="${esc(value)}" aria-pressed="${chosen}">${esc(text)}${count === undefined ? "" : `<span>${count}</span>`}</button>`;
  function drawPicker() {
    if (!picking()) return;
    const at = document.activeElement;
    const langs = filters?.languages || [];
    const box = document.getElementById("tvfLangs");
    const html = pickChip("", "All languages", undefined, !filter.language)
      + langs.map((x) => pickChip(x.code, x.name, x.count, x.code === filter.language)).join("");
    if (html !== box.dataset.html) {
      box.dataset.html = html; box.innerHTML = html;
      if (at?.dataset?.lang !== undefined) box.querySelector(`.tvf-chip[data-lang="${at.dataset.lang}"]`)?.focus({ preventScroll: true });
    }
    drawSingers();
  }
  function drawSingers() {
    const all = filters?.singers || [], words = singerWords(pickQuery);
    // At once: names with the letters typed. Then the server's: also in the other alphabet.
    const fits = words.length && pickFound ? pickFound
      : (words.length ? all.filter((x) => singerFits(x.name, words)) : all).slice().sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
    const shown = fits.slice(0, PICK_SINGERS);
    document.getElementById("tvfQuery").innerHTML = pickQuery ? `<span dir="auto">${esc(pickQuery).replace(/ /g, "&nbsp;")}</span>` : `<em>Type a singer's name</em>`;
    const row = (key, name, count, picture) => `<button class="tvf-singer" data-singer="${esc(key)}" aria-pressed="${key === filter.singer}"><span class="tvf-av${key ? "" : " all"}" style="${key ? artStyle({ id: key, title: name }) : ""}">${key ? esc((name.trim()[0] || "♪").toUpperCase()) : icon("mic")}${singerImg(picture)}</span><span class="tvf-sname" dir="auto">${esc(name)}</span><span class="tvf-n">${count}</span></button>`;
    const total = all.reduce((n, x) => n + x.count, 0);
    const list = document.getElementById("tvfSingers");
    const focusKey = list.contains(document.activeElement) ? document.activeElement.dataset.singer : null;
    const html = `<h2>${words.length ? `${fits.length} ${fits.length === 1 ? "singer" : "singers"} for “${esc(pickQuery.trim())}”` : `${all.length} singers · most songs first`}</h2>
      ${words.length ? "" : row("", "All singers", total)}${shown.map((x) => row(x.key, x.name, x.count, x.picture)).join("")}
      ${fits.length > shown.length ? `<div class="tvs-note">${fits.length - shown.length} more: type more of the name</div>` : ""}
      ${!fits.length ? `<div class="tvs-note">No singer's name has “${esc(pickQuery.trim())}”.</div>` : ""}`;
    if (html === list.dataset.html) return;  // the songs refresh every few seconds: keep the place
    list.dataset.html = html;
    list.innerHTML = html;
    list.scrollTop = 0;
    if (focusKey !== null) (list.querySelector(`[data-singer="${CSS.escape(focusKey)}"]`) || list.querySelector(".tvf-singer") || pickKeyEl || picker.querySelector(".tvk:not(.tvf-chip)"))?.focus({ preventScroll: true });
  }
  function openPicker(singers = false) {
    if (NATIVE) window.KaraokeHome.showWeb();
    picker.innerHTML = `<div class="tvs-side"><div class="tvf-head"><h1>${icon("filter")}Show songs</h1><span class="tvf-btns"><button class="tva-done" id="tvfClear">Clear</button><button class="tva-done" id="tvfDone">Done</button></span></div>
        <div class="tvf-chips" id="tvfLangs"></div>
        <div class="tvs-query" id="tvfQuery"></div><div id="tvfKeys"></div></div>
      <div class="tvs-found tvf-singers" id="tvfSingers"></div>`;
    picker.hidden = false;
    pickQuery = ""; pickKeyEl = null;
    document.getElementById("tvfKeys").innerHTML = tvKeyboard(localStorageGet("tvKeys", "en") === "fa" ? "fa" : "en");
    drawPicker();
    const firstSinger = singers === true && picker.querySelector(".tvf-singer[data-singer]:not([data-singer=''])");
    (firstSinger || picker.querySelector(".tvf-singer[aria-pressed=true]") || picker.querySelector(".tvf-chip[aria-pressed=true]")).focus({ preventScroll: true });
  }
  function closePicker(then = ":filter") {
    picker.hidden = true; picker.innerHTML = "";
    if (NATIVE) window.KaraokeHome.showHome(then);
    else filterBtn.focus({ preventScroll: true });
  }
  function setPickQuery(text) {
    pickQuery = text; pickFound = null;
    drawSingers();
    if (!singerWords(text).length) return;
    const p = new URLSearchParams({ q: text, language: filter.language });
    api(`/api/singers?${p}`).then((r) => {
      if (text !== pickQuery || !picking() || !Array.isArray(r.singers)) return;  // typed on meanwhile
      pickFound = r.singers; drawSingers();
    }).catch((e) => console.warn("[karaoke] singers by their letters only: the server didn't answer", e));
  }
  filterBtn.onclick = openPicker;
  picker.onclick = async (e) => {
    if (e.target.closest("#tvfDone")) { closePicker(); return; }
    if (e.target.closest("#tvfClear")) {  // every language and singer, no letters typed
      filter.set("", "");
      setPickQuery("");
      await load();
      picker.querySelector(".tvf-singer[aria-pressed=true]")?.focus({ preventScroll: true });
      return;
    }
    const chip = e.target.closest(".tvf-chip"), singer = e.target.closest(".tvf-singer"), k = e.target.closest(".tvk");
    if (chip) {  // stays open: the singers of that language
      filter.set(chip.dataset.lang, filter.singer);
      await load();
      if (pickQuery) setPickQuery(pickQuery);
    } else if (singer) {  // their songs
      filter.set(filter.language, singer.dataset.singer);
      await load();
      closePicker(":first");
      pick(firstCard(), "auto");
    } else if (k?.dataset.k) setPickQuery(pickQuery + k.dataset.k);
    else if (k?.dataset.do === "space") { if (pickQuery && !pickQuery.endsWith(" ")) setPickQuery(`${pickQuery} `); }
    else if (k?.dataset.do === "delete") setPickQuery([...pickQuery].slice(0, -1).join(""));
    else if (k) {
      const lang = k.dataset.do;
      localStorageSet("tvKeys", lang);
      document.getElementById("tvfKeys").innerHTML = tvKeyboard(lang);
      picker.querySelector(`[data-do=${lang === "fa" ? "en" : "fa"}]`).focus();
    }
  };
  picker.addEventListener("focusin", (e) => {
    if (e.target.matches(".tvk:not(.tvf-chip)")) pickKeyEl = e.target;
    if (e.target.matches(".tvf-singer")) e.target.scrollIntoView({ block: "nearest" });
  });
  // ◀ ▶ ▲ ▼ go to the next box in the same group; past an edge, to the group beside it.
  function pickerKey(e) {
    const dir = DPAD[e.key], el = document.activeElement;
    if (!dir) {
      if (e.key === "Escape") closePicker();
      else if (e.key === "Backspace") { e.preventDefault(); setPickQuery([...pickQuery].slice(0, -1).join("")); }
      else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); setPickQuery(pickQuery + e.key); }  // a real keyboard
      return;
    }
    e.preventDefault();
    const chips = [...picker.querySelectorAll(".tvf-chip")], keys = [...picker.querySelectorAll(".tvk:not(.tvf-chip)")];
    const singers = [...picker.querySelectorAll(".tvf-singer")], done = document.getElementById("tvfDone"), clear = document.getElementById("tvfClear");
    const toKeys = () => (pickKeyEl?.isConnected ? pickKeyEl : keys[0]);
    const toSingers = () => singers.find((x) => x.getAttribute("aria-pressed") === "true") || singers[0];
    const toChips = () => chips.find((x) => x.getAttribute("aria-pressed") === "true") || chips[0];
    let to = null;
    if (chips.includes(el)) to = gridNext(dir, chips, el) || { down: toKeys(), up: clear, right: toSingers() }[dir];
    else if (keys.includes(el)) to = gridNext(dir, keys, el) || { up: toChips(), right: toSingers() }[dir];
    else if (singers.includes(el)) {
      const i = singers.indexOf(el);
      to = { up: singers[i - 1] || done, down: singers[i + 1], left: toKeys() }[dir];
    } else if (el === done) to = { down: toSingers() || toChips(), left: clear }[dir];
    else if (el === clear) to = { down: toChips(), right: done }[dir];
    else to = toChips();
    to?.focus({ preventScroll: true });
  }
  const finding = () => !finder.hidden;
  let query = "", found = [], lastKeyEl = null;
  const ask = searcher((list) => {
    found = list.filter(({ song }) => song.status !== "error");
    showFound(found.length ? `<div class="tvl-grid">${found.map(({ song, line }) => card(song, line)).join("")}</div>`
      : `<div class="tvs-note">${nothingFound(query)}</div>`);
  }, (e) => { console.error("[karaoke] search failed", e); showFound(`<div class="tvs-note err">Can't search: ${esc(e.message)}</div>`); });
  function showFound(html) {
    const box = document.getElementById("tvsFound");
    if (!box) return;
    const inside = box.contains(document.activeElement);
    box.innerHTML = html; box.scrollTop = 0;
    if (inside) refocus();
  }
  function setQuery(text) {
    query = text;
    document.getElementById("tvsQuery").innerHTML = query ? `<span dir="auto">${esc(query).replace(/ /g, "&nbsp;")}</span>` : `<em>Title, singer or lyrics</em>`;
    if (query.trim()) ask(query);
    else { ask.stop(); found = []; showFound(`<div class="tvs-note">The songs you find show up here.<br>You can also type words that are sung in the song.</div>`); }
  }
  function showKeys(lang) {
    localStorageSet("tvKeys", lang);
    document.getElementById("tvsKeys").innerHTML = tvKeyboard(lang);
  }
  function openFinder() {
    if (NATIVE) window.KaraokeHome.showWeb();
    finder.innerHTML = `<div class="tvs-side"><h1>${icon("search")}Find a song</h1><div class="tvs-query" id="tvsQuery"></div><div id="tvsKeys"></div></div>
      <div class="tvs-found" id="tvsFound"></div>`;
    finder.hidden = false;
    showKeys(localStorageGet("tvKeys", "en") === "fa" ? "fa" : "en");
    setQuery("");
    lastKeyEl = null;
    refocus();
  }
  function closeFinder() {
    ask.stop(); finder.hidden = true; finder.innerHTML = "";
    if (NATIVE) window.KaraokeHome.showHome(":find");
    else findBtn.focus({ preventScroll: true });
  }
  findBtn.onclick = openFinder;
  finder.onclick = (e) => {
    const k = e.target.closest(".tvk"), c = e.target.closest(".tvc");
    if (c) {
      keepPlayOrder(found.map(({ song }) => song).filter((s) => s.status === "ready"));
      sing(found.find(({ song }) => song.id === c.dataset.id)?.song);
    }
    else if (k?.dataset.k) setQuery(query + k.dataset.k);
    else if (k?.dataset.do === "space") { if (query && !query.endsWith(" ")) setQuery(`${query} `); }
    else if (k?.dataset.do === "delete") setQuery([...query].slice(0, -1).join(""));
    else if (k) { const lang = k.dataset.do; showKeys(lang); finder.querySelector(`[data-do=${lang === "fa" ? "en" : "fa"}]`).focus(); }
  };
  finder.addEventListener("focusin", (e) => {
    if (e.target.matches(".tvk")) lastKeyEl = e.target;
    else if (e.target.matches(".tvc")) e.target.scrollIntoView({ block: "center", behavior: "smooth" });
  });
  function finderKey(e) {
    const dir = DPAD[e.key], el = document.activeElement;
    if (dir) {
      e.preventDefault();
      const keys = [...finder.querySelectorAll(".tvk")], cards = [...finder.querySelectorAll(".tvc")];
      const from = keys.includes(el) ? keys : cards.includes(el) ? cards : null;
      if (!from) { refocus(); return; }
      let to = gridNext(dir, from, el);
      if (!to && from === keys && dir === "right") {  // over to the songs, the nearest one on the screen
        const y = el.getBoundingClientRect().top;
        const off = (c) => { const b = c.getBoundingClientRect(); return Math.abs(b.top - y) + b.left; };
        [to] = cards.sort((a, b) => off(a) - off(b));
      } else if (!to && from === cards && dir === "left") to = lastKeyEl?.isConnected ? lastKeyEl : keys[0];
      to?.focus({ preventScroll: true });
    } else if (e.key === "Escape") closeFinder();
    else if (e.key === "Backspace") { e.preventDefault(); setQuery([...query].slice(0, -1).join("")); }
    else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); setQuery(query + e.key); }  // a real keyboard
  }

  // Back: closes what is open; far down in the list, goes up to the first song.
  const back = () => {
    if (picking()) closePicker();
    else if (adding()) closeAdder();
    else if (finding()) closeFinder();
    else if (document.activeElement?.matches(".tvl-find")) pick(cardOf(heroId) || firstCard());
    else if (scroller.parentElement.classList.contains("deep")) pick(firstCard());
    else return false;
    return true;
  };

  // As on Netflix: the selected song's name stays at the top, and the line of songs it is in is
  // always in the same place under it; ▲ ▼ slide the lines by one, the first line of a list
  // with its name.
  //
  // Like the TV's own home screen, the page only has the lines of cards near the selected one
  // (WINDOW lines before it and after it), each where it belongs: a thousand songs are as quick
  // to move through as ten, on a TV whose graphics chip can only just fill the screen 60 times
  // a second. Moving is an animation of the graphics chip alone (transform): the lines slide,
  // and one frame glides from the card that was selected to the new one.
  const WINDOW = [2, 3];
  let model = { sections: [], lines: [], where: new Map() };  // what the lines are and where
  const shown = new Map(), heads = new Map();  // line / list number: its element in the page
  const ring = () => document.getElementById("tvRing");
  const made = (html) => { const tpl = document.createElement("template"); tpl.innerHTML = html.trim(); return tpl.content.firstElementChild; };
  function render(at) {  // the lines around line `at` are in the page, and no others
    const from = Math.max(0, at - WINDOW[0]), to = Math.min(model.lines.length - 1, at + WINDOW[1]);
    for (const [i, el] of shown) if (i < from || i > to) { el.remove(); shown.delete(i); }
    const lists = new Set();
    for (let i = from; i <= to; i++) {
      const ln = model.lines[i];
      if (ln.first) lists.add(ln.section);
      if (!shown.has(i)) {
        const el = made(`<div class="tvl-grid tvl-cards tvl-at" data-i="${i}" style="top:${ln.top}px">${ln.cards.join("")}</div>`);
        rows.insertBefore(el, ring()); shown.set(i, el);
      }
    }
    for (const [s, el] of heads) if (!lists.has(s)) { el.remove(); heads.delete(s); }
    for (const s of lists) if (!heads.has(s)) {
      const el = made(`<div class="tvl-row tvl-at" style="top:${model.sections[s].top}px">${model.sections[s].head}</div>`);
      rows.insertBefore(el, ring()); heads.set(s, el);
    }
  }
  // A song may appear in several shelves. Stay in the same one across a refresh or playback.
  const cardOf = (id, group = selectedGroup) => {
    const positions = model.where.get(id);
    const at = positions?.get(group) ?? positions?.values().next().value;
    if (at == null) return null;
    render(at);
    return shown.get(at).querySelector(`.tvc[data-id="${CSS.escape(id)}"]`);
  };
  // The first song, not "Add a new song" in front of it.
  const firstCard = () => cardOf([...model.where.keys()].find((id) => id !== ADD_CARD.id) ?? ADD_CARD.id, null);
  function showRow(card, behavior) {
    const line = card.closest(".tvl-cards");
    if (!line) return;
    const ln = model.lines[+line.dataset.i];
    selectedGroup = model.sections[ln.section].key;
    render(+line.dataset.i);
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    const y = Math.max(0, ln.first ? model.sections[ln.section].top - 1.4 * rem : ln.top - .7 * rem);  // the line before is just out of sight
    scroller.parentElement.classList.toggle("deep", y > 0);
    const art = card.querySelector(".tvc-art"), frame = ring();
    const still = behavior !== "smooth" || !frame.classList.contains("on");
    if (behavior !== "smooth") rows.style.transition = "none";
    if (still) frame.style.transition = "none";
    rows.style.transform = `translate3d(0, ${-y}px, 0)`;
    frame.style.width = `${art.offsetWidth}px`; frame.style.height = `${art.offsetHeight}px`;
    frame.style.transform = `translate3d(${art.offsetLeft}px, ${ln.top + art.offsetTop}px, 0)`;
    frame.classList.add("on");
    if (behavior !== "smooth" || still) { void rows.offsetHeight; rows.style.transition = ""; frame.style.transition = ""; }
  }
  // Show a card and select it.
  const pick = (card, behavior = "smooth") => { if (!card) return; showRow(card, behavior); card.focus({ preventScroll: true }); };
  // ◀ ▶ continue across line breaks within a list. ▲ ▼ can also change lists.
  function step(dir, el) {
    const line = el.closest(".tvl-cards"), cards = [...line.children], col = cards.indexOf(el);
    if (dir === "left" || dir === "right") {
      const delta = dir === "left" ? -1 : 1;
      if (cards[col + delta]) return cards[col + delta];
      const at = +line.dataset.i, to = at + delta;
      if (model.lines[to]?.section !== model.lines[at].section) return null;
      render(to);
      return delta < 0 ? shown.get(to).lastElementChild : shown.get(to).firstElementChild;
    }
    const to = +line.dataset.i + (dir === "up" ? -1 : 1);
    if (to < 0) return findBtn;
    if (to >= model.lines.length) return null;
    render(to);
    const next = shown.get(to).children;
    return next[Math.min(col, next.length - 1)];
  }
  // Where each list's name and each line of cards is, from the size of one of each.
  function lay(groups) {
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    const probe = made(`<div class="tvl-probe"><div class="tvl-row">${groups[0].head}</div><div class="tvl-grid tvl-cards">${groups[0].cards[0] || ""}</div></div>`);
    rows.append(probe);
    const h2 = probe.querySelector("h2"), headH = h2.offsetHeight + parseFloat(getComputedStyle(h2).marginBottom);
    const lineH = probe.querySelector(".tvl-cards").offsetHeight;
    probe.remove();
    const out = { sections: [], lines: [], where: new Map() };
    let y = 1.4 * rem;
    groups.forEach((g, s) => {
      out.sections.push({ key: g.key, head: g.head, top: y });
      const top = y + headH - 0.8 * rem;  // the line's padding: room for the frame
      const n = Math.max(1, Math.ceil(g.cards.length / perRow));
      for (let k = 0; k < n; k++) {
        const i = out.lines.length;
        out.lines.push({ section: s, first: k === 0, top: top + k * lineH, cards: g.cards.slice(k * perRow, (k + 1) * perRow) });
        for (const id of g.ids.slice(k * perRow, (k + 1) * perRow)) {
          if (!out.where.has(id)) out.where.set(id, new Map());
          out.where.get(id).set(g.key, i);
        }
      }
      y = top + n * lineH + 2.4 * rem;
    });
    return out;
  }

  async function load() {
    try {
      let seconds, across;
      const answer = await latestLibrary(songsUrl("", filter), { since: listSeen });
      if (answer) ({ songs, filters, runtime: serverRuntime, refresh_seconds: seconds, tv_songs_per_row: across } = answer);
      playlists = await playlistsSync();
      if (!alive) return;  // a song was picked meanwhile: this screen is put away, as it is
      showFilterButton();
      if (across) { perRow = across; rows.style.setProperty("--per-row", perRow); picker.style.setProperty("--per-row", perRow); }
      if (seconds) listRefreshMs = seconds * 1000;  // not sent by an older server still running
    } catch (e) {
      if (!alive) return;  // the song's page says if the server is away
      rows.innerHTML = `<div class="tvl-empty"><h2>Can't reach the Karaoke server</h2><p>${esc(e.message)} Trying again…</p></div>`;
      console.error("[karaoke] TV library refresh failed", e);
      // In the TV app: look for the server again (it may be back at another address).
      window.KaraokeTV?.serverLost();
      lastKey = "";
      showNews("Can't reach the Karaoke server. Trying again…");
      return;
    }
    showNews();
    const ready = songs.filter((x) => x.status === "ready").sort((a, b) => b.created_at - a.created_at);
    order = ready;
    const busy = songs.filter((x) => ["queued", "processing"].includes(x.status));
    // Each playlist is a row of its songs (the ones ready here), in its order; above all songs.
    const lists = filter.on ? [] : playlists.map((p) => ({ ...p, ready: p.songs.map((r) => byId(r.id)).filter((x) => x?.status === "ready") }))
      .filter((p) => p.ready.length);
    const again = filter.on ? [] : recentIds().map(byId).filter((x) => x?.status === "ready");
    const key = JSON.stringify([localDay(), again.map((x) => x.id),
      ready.map((x) => [x.id, x.title, x.artist, x.duration, x.language, fromVideo(x), x.singer_picture]),
      busy.map((x) => [x.id, preparing(x)]), filter.language, filter.singer,
      playlists.map((p) => [p.id, p.name, p.songs.map((x) => x.id)]), perRow, radioName()]);
    if (key === lastKey) return;  // keep focus and scroll stable while nothing changed
    lastKey = key;
    addBtn.hidden = WEB || !ready.length;
    const onFindBtn = document.activeElement?.matches(".tvl-find:not([hidden])") || picking();
    const focusedId = (rows.contains(document.activeElement) && document.activeElement.dataset.id) || heroId || last;
    // More rows can be below the screen.
    const count = [ready.length && `${ready.length} ${ready.length === 1 ? "song" : "songs"}`, busy.length && `${busy.length} being prepared`].filter(Boolean).join(" · ");
    // Older Android clients need the add card in the payload. Newer ones move it to the toolbar.
    const all = !WEB && (NATIVE || !ready.length) ? [ADD_CARD, ...ready] : ready;
    const songsOf = (p) => `${p.ready.length} ${p.ready.length === 1 ? "song" : "songs"}`;
    const mainTitle = filter.on ? filterName(filter, filters) : ready.length ? "Ready to sing" : "No songs to sing yet";
    const mainCount = filter.on && !ready.length ? "None ready. Choose another in Filter" : count;
    const shelves = [
      ...(again.length ? [{ key: "again", title: "Sing again", songs: again }] : []),
      ...lists.map((p) => ({ key: `playlist-${p.id}`, title: p.name, count: songsOf(p), playlist: p.id, songs: p.ready })),
      { key: "library", title: mainTitle, count: mainCount, songs: all },
      ...(busy.length ? [{ key: "busy", title: "Being prepared", songs: busy }] : []),
    ];
    if (NATIVE) {
      const languages = new Map((filters?.languages || []).map((l) => [l.code, l.name]));
      const item = (x, playlist = "") => (x === ADD_CARD ? { id: ADD_CARD.id } : {
        id: x.id, title: x.title, artist: x.artist || "", duration: x.duration ? fmt(x.duration) : "",
        language: languages.get(x.language) || "", seconds: x.duration || 0,
        ready: x.status === "ready", video: !!x.has_video, prep: x.status === "ready" ? null : preparing(x),
        hue: artHue(x.id + x.title), thumb: `/media/${x.id}/thumb.jpg`, alt: x.singer_picture || "", playlist });
      window.KaraokeHome.home(JSON.stringify({
        quickPlay: true, share: !WEB, radio: radioName(), perRow, filter: filter.on ? filterName(filter, filters) : "All songs", anyReady: ready.length > 0,
        playlists: playlists.map((p) => ({ id: p.id, name: p.name, songs: p.songs.map((r) => r.id) })),  // the quick menu's
        groups: shelves.map((g) => ({ ...g, playlist: !!g.playlist, songs: g.songs.map((x) => item(x, g.playlist)) })),
      }));
      if (firstShow && !adding() && !finding() && !picking()) window.KaraokeHome.showHome(last || ":first");
      firstShow = false;
      return;
    }
    const browse = filter.on || !ready.length ? shelves : [
      ...homeRows(ready, { recent: recentIds(), playlists, languages: filters?.languages, web: WEB, varietySeed, allArtists: true }),
      ...shelves.filter((g) => g.key === "busy"),
    ];
    shelfOrders = new Map(browse.map((g) => [g.key, g.songs]));
    const groups = browse.map((g) => ({
      key: g.key,
      head: `<h2>${g.playlist ? icon("playlist") : ""}<b dir="auto">${esc(g.title)}</b><span>${esc(g.count || "")}</span></h2>`,
      cards: g.songs.map((x) => x === ADD_CARD ? addCard : card(x)), ids: g.songs.map((x) => x.id),
    }));
    rows.innerHTML = `<div class="tvl-ring" id="tvRing"></div>`;
    shown.clear(); heads.clear();
    model = lay(groups);
    const target = (focusedId && cardOf(focusedId)) || firstCard();
    heroId = null;
    if (!target) return;
    showRow(target, "auto");
    if (!adding() && !finding() && !onFindBtn) target.focus({ preventScroll: true });
    else ring().classList.remove("on");
    showHero(byId(target.dataset.id));
  }
  // The lines are placed for one size of screen: a window made larger or smaller lays them out again.
  let resized = null;
  const relay = () => { clearTimeout(resized); resized = setTimeout(() => { lastKey = ""; load(); }, 200); };

  // Keep a card selected: when the TV app hands the page focus it can land on the row
  // container instead (Android WebView moves focus to the first focusable element).
  const refocus = () => {
    if (adding()) { document.getElementById("tvaDone").focus(); return; }
    if (finding()) {
      if (!document.activeElement?.closest?.(".tvk, .tvs .tvc")) (lastKeyEl?.isConnected ? lastKeyEl : finder.querySelector(".tvk")).focus();
      return;
    }
    if (picking()) {
      if (!picker.contains(document.activeElement)) (picker.querySelector(".tvf-singer[aria-pressed=true]") || picker.querySelector(".tvf-chip[aria-pressed=true]") || picker.querySelector("button"))?.focus();
      return;
    }
    if (document.activeElement?.closest?.(".tvl-rows .tvc, .tvl-find")) return;
    pick(cardOf(heroId) || firstCard());
  };
  scroller.addEventListener("focusin", (e) => {
    if (e.target.matches(".tvl-find")) { document.getElementById("tvRing")?.classList.remove("on"); return; }
    const c = e.target.closest(".tvc");
    if (!c) { refocus(); return; }
    showRow(c, "smooth");
    showHero(byId(c.dataset.id));
  });
  rows.onclick = (e) => {
    const c = e.target.closest(".tvc");
    if (!c) return;
    if (c.dataset.id === ADD_CARD.id) { openAdder(); return; }
    const line = model.lines[+c.closest(".tvl-cards").dataset.i];
    const key = model.sections[line.section].key;
    keepPlayOrder((shelfOrders.get(key) || order).filter((x) => x.status === "ready"),
      key.startsWith("playlist-") ? key.slice("playlist-".length) : null);
    sing(byId(c.dataset.id));
  };
  function sing(song) {
    if (!song) return;
    if (song.status !== "ready") { toast(`Still being prepared: ${preparing(song).text}`); return; }
    location.hash = `#/play/${song.id}`;
  }
  const onKey = (e) => {
    if (tvShare) return;
    if (adding()) {  // Done is the only button
      if (DPAD[e.key]) { e.preventDefault(); refocus(); } else if (e.key === "Escape") closeAdder();
      return;
    }
    if (finding()) { finderKey(e); return; }
    if (picking()) { pickerKey(e); return; }
    if (e.key === "BrowserSearch" || e.key === "/") { e.preventDefault(); openFinder(); return; }
    const dir = DPAD[e.key], el = document.activeElement;
    if (!dir) return;
    e.preventDefault();
    if (el.matches(".tvl-find")) {
      const buttons = [addBtn, filterBtn, findBtn].filter((b) => !b.hidden);
      if (dir === "down") pick(cardOf(heroId) || firstCard());
      else if (dir === "left" || dir === "right")
        buttons[buttons.indexOf(el) + (dir === "left" ? -1 : 1)]?.focus({ preventScroll: true });
      return;
    }
    if (!rows.contains(el)) { refocus(); return; }
    // Held down, a key repeats faster than the lines can slide: one line at a time.
    if (e.repeat && performance.now() - lastMove < 110) return;
    const to = step(dir, el);
    if (to === findBtn) { findBtn.focus({ preventScroll: true }); return; }
    if (!to && dir === "left" && !addBtn.hidden && el.closest(".tvl-cards")?.dataset.i === "0") {
      addBtn.focus({ preventScroll: true }); return;
    }
    if (to) lastMove = performance.now();
    pick(to);
  };
  const loop = async () => { await load(); if (alive) timer = setTimeout(loop, listRefreshMs); };
  const screen = $app.firstElementChild;
  let stopListening = () => {};
  function pause() {
    alive = false; clearTimeout(timer); clearInterval(clockTimer); stopListening(); ask.stop();
    document.removeEventListener("keydown", onKey); window.removeEventListener("focus", refocus);
    window.removeEventListener("resize", relay);
  }
  function listen() {
    alive = true;
    document.addEventListener("keydown", onKey); window.addEventListener("focus", refocus);
    window.addEventListener("resize", relay);
    stopListening = listenForSongs();
    clock.textContent = clockText();
    clockTimer = setInterval(() => { clock.textContent = clockText(); }, 15000);
    window.karaokeBack = back;
    cleanup = pause;
  }
  // What the TV app's home screen asks for (NATIVE).
  if (NATIVE) window.karaokeHome = {
    radio: () => tvQuickPlay("radio", songs),
    mix: (kind) => tvQuickPlay(kind, songs, () => openPicker(true)),
    share: (id) => shareOnTv(byId(id), true),
    resumePlayer: () => tvReturnToPlayer?.(),
    play(id, playlist, ids) {
      if (tvMini === id) { tvReturnToPlayer?.(); return; }
      radioOff();
      const list = playlist && playlists.find((p) => p.id === playlist);
      if (list) keepPlayOrder(list.songs, list.id);
      else if (ids?.includes(id)) saveOrder(ids);
      else keepPlayOrder(order);
      sing(byId(id));
    },
    find: () => openFinder(),
    filter: () => openPicker(),
    add: () => openAdder(),
    // The quick menu (OK held on a song): its playlists, and deleting it.
    playlist(songId, playlist, add) {
      const song = byId(songId);
      if (!song) return;
      playlistUpdate(playlist, (x) => {
        x.songs = x.songs.filter((r) => r.id !== songId);
        if (add) x.songs.push(songRef(song));
      });
      load();
    },
    newPlaylist(songId) {
      const song = byId(songId);
      if (!song) return;
      const p = playlistNew("", [songRef(song)]);
      window.KaraokeHome.toast?.(`Added to “${p.name}”. Rename it on your phone or computer.`);
      load();
    },
    async remove(songId) {
      const song = byId(songId);
      if (!song) return;
      try {
        const res = await api(`/api/songs/${songId}`, { method: "DELETE" });
        forgetInPlaylists(songId);
        if (tvMini === songId) location.hash = "#/";
        window.KaraokeHome.toast?.(res.warning || `“${song.title}” was deleted from the library.`);
      } catch (e) {
        console.error("[karaoke] could not delete the song", e);
        window.KaraokeHome.toast?.(`Could not delete “${song.title}”. ${e.message}`);
      }
      load();
    },
  };
  tvHome = {
    // Native shelves cover the live player. Mount only the home overlays for
    // searching, filtering and adding, without changing the song or queue.
    browse(id, title, restore) {
      const previous = { back: window.karaokeBack, cleanup };
      tvMini = id;
      document.body.append(screen);
      screen.classList.add("tv-browse");
      listen();
      timer = setTimeout(loop, listRefreshMs);
      const detach = () => {
        pause();
        screen.remove();
        screen.classList.remove("tv-browse");
        window.KaraokeHome.mini("");
        tvMini = tvReturnToPlayer = null;
        cleanup = previous.cleanup;
        window.karaokeBack = previous.back;
      };
      cleanup = () => { detach(); previous.cleanup(); };
      tvReturnToPlayer = () => { detach(); window.KaraokeHome.showWeb(); restore(); };
      window.KaraokeHome.mini(title);
      window.KaraokeHome.showHome(id);
    },
    resume() {
      songEnded = false;
      $app.replaceChildren(screen);
      listen();
      if (NATIVE) {  // back from a song: on it, or in Search if it was found there
        if (adding() || finding() || picking()) window.KaraokeHome.showWeb();
        else window.KaraokeHome.showHome(sessionGet("lastSung") || "");
        timer = setTimeout(loop, 400);
        return;
      }
      const sung = sessionGet("lastSung"), card = sung && cardOf(sung);
      if (card && !adding() && !finding() && !picking()) {
        pick(card, "auto"); showHero(byId(sung));
      } else refocus();
      timer = setTimeout(loop, 400);  // what changed while the song played, once the screen is up
    },
  };
  listen();
  await loop();
}

function provenance(lyr) {
  if (!lyr) return "";
  const who = { whisper: "Whisper", reference: "Word check", aligner: "Aligner", human: "You", agent: "Agent", file: "Lyrics file" }[lyr.source] || lyr.source;
  return `${who}${lyr.model ? ` · ${lyr.model}` : ""}${lyr.note ? ` · ${lyr.note}` : ""} · v${lyr.version}`;
}

// Which way a line is read, and filled in: Persian from the right.
function lineDir(line) { return line.words.some((w) => /[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]/.test(w.text)) ? "rtl" : "ltr"; }

// Countdown before singing starts again: lines that follow a pause in the singing of at
// least minGap seconds (the intro counts) get "3, 2, 1" in the current line's place.
function breakCues(lines, minGap) {
  const cues = new Set();
  let prevEnd = 0;
  lines.forEach((ln, i) => {
    if (ln.start != null && ln.start - prevEnd >= minGap) cues.add(i);
    prevEnd = ln.end ?? ln.start ?? prevEnd;
  });
  return cues;
}
// {line, n} while counting down (n = from … 1) to a cue line at lyric time t, else null.
function countdownAt(lines, cues, t, from) {
  const j = lines.findIndex((ln) => ln.start != null && ln.start > t);
  if (j < 0 || !cues.has(j)) return null;
  const left = lines[j].start - t;
  const prev = lines[j - 1];
  const prevEnd = prev ? (prev.end ?? prev.start ?? 0) : 0;
  if (left > from || t < prevEnd) return null;
  return { line: j, n: Math.ceil(left) };
}

// When each line becomes the current one: `lead` seconds before it starts, but never while
// the line above is still being sung (so its last word fills in completely), and never
// later than its own start. After a countdown break the countdown is the lead-in.
function lineShowTimes(lines, cues, lead) {
  return lines.map((ln, i) => {
    const start = ln.start ?? 0;
    if (cues.has(i)) return start;
    const prev = lines[i - 1];
    const prevEnd = prev ? (prev.end ?? prev.start ?? 0) : 0;
    return Math.min(start, Math.max(start - lead, prevEnd));
  });
}

// When each sung line leaves the screen: `hold` seconds after its last word if nothing is
// sung for at least minGap seconds then, or it is the last line. Infinity: it stays until the
// next line takes its place (also when minGap is 0: never clear).
function lineClearTimes(lines, minGap, hold) {
  return lines.map((ln, i) => {
    if (!minGap || ln.end == null) return Infinity;
    const next = lines.slice(i + 1).find((x) => x.start != null);
    return !next || next.start - ln.end >= minGap ? ln.end + hold : Infinity;
  });
}

// How the lines on screen get from one place to the next when the song goes on: the sung line
// shrinks and moves up, the next one grows into its place. before/after: what is on screen,
// { key: { y, size, light } }: the middle, the font size, and how visible it is (0..1).
// Returns the start of each line's move: `up` for those in `after`, `out` (where they go) for
// those that leave. Only moving, scaling and fading, so a TV's graphics chip can do it.
function lineMoves(before, after) {
  const keys = Object.keys(after), common = keys.filter((k) => before[k]);
  const up = {}, out = {};
  // A jump in the song: nothing to follow, so the new lines only fade in.
  if (!common.length) { for (const k of keys) up[k] = { dy: 0, scale: 1, light: 0 }; return { up, out }; }
  // Lines that come and go move as far as their neighbours do.
  const by = common.reduce((sum, k) => sum + before[k].y - after[k].y, 0) / common.length;
  for (const k of keys) {
    const a = after[k], b = before[k];
    up[k] = b ? { dy: b.y - a.y, scale: b.size / a.size, light: a.light ? Math.min(1, b.light / a.light) : 1 }
      : { dy: by, scale: 1, light: 0 };
  }
  for (const k of Object.keys(before)) if (!after[k] && before[k].light) out[k] = { dy: -by };
  return { up, out };
}

// Draws the lines anew with `draw` and lets them glide there for `ms`.
function glideLines(box, ms, draw) {
  const look = () => Object.fromEntries([...box.children].filter((el) => el.dataset.key && !el.dataset.leaving).map((el) => {
    const r = el.getBoundingClientRect(), css = getComputedStyle(el);
    const faint = css.color.match(/(?:\/|rgba\(.*,)\s*([\d.]+)\)$/);  // "rgb(1 2 3 / .5)", "rgba(1, 2, 3, .5)"
    const opacity = Number(css.opacity);
    return [el.dataset.key, { el, y: r.top + r.height / 2, size: parseFloat(css.fontSize), light: opacity * (faint ? Number(faint[1]) : 1),
      opacity, transform: css.transform, at: [el.offsetLeft, el.offsetTop, el.offsetWidth, el.offsetHeight] }];
  }));
  const before = ms && box.animate ? look() : {};
  draw();
  if (!Object.keys(before).length) return;
  const after = look(), { up, out } = lineMoves(before, after);
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;  // the computer's setting: only fade
  const move = (dy, scale) => (still ? "none" : `translateY(${dy.toFixed(1)}px) scale(${scale.toFixed(4)})`);
  const go = (el, from, to) => el.animate([from, to], { duration: ms, easing: "cubic-bezier(.3, 0, .2, 1)" });
  const middle = ({ at: [, top, , height] }) => top + height / 2;
  // The old drawing of a line, laid over the new one and fading: a line that leaves, and the
  // yellow of the one that was just sung.
  const fadeOut = (b, dy, scale) => {
    const [left, top, width] = b.at;
    b.el.dataset.leaving = "1";
    Object.assign(b.el.style, { position: "absolute", left: `${left}px`, top: `${top}px`, width: `${width + 1}px` });
    box.append(b.el);
    b.el.style.opacity = 0;  // when the animation is over, until it is removed
    go(b.el, { opacity: b.opacity, transform: b.transform }, { opacity: 0, transform: move(dy, scale) }).onfinish = () => b.el.remove();
  };
  for (const [k, m] of Object.entries(up)) {
    const a = after[k], b = before[k], sung = b?.el.classList.contains("current") && !a.el.classList.contains("current");
    if (m.dy || m.scale !== 1 || m.light !== 1) go(a.el, { opacity: (sung ? 0 : m.light) * a.opacity, transform: move(m.dy, m.scale) }, { opacity: a.opacity, transform: "none" });
    if (sung && b.light) fadeOut(b, middle(a) - middle(b), a.size / b.size);
  }
  for (const [k, m] of Object.entries(out)) fadeOut(before[k], m.dy, 1);
}

const DOUBLE_CLICK_MS = 250;  // how long a second click can take (browsers don't tell)

async function viewPlayer(id, { minimized: startMin = false } = {}) {
  // Re-expanding the song already playing in the mini-player: instant, zero audio hiccup.
  if (!TV && !startMin && activePlayer && activePlayer.id === id) {
    if (playNow === id) {
      playNow = null;
      if (!activePlayer.isPlaying()) activePlayer.toggle();
    }
    activePlayer.expand();
    return;
  }
  const openSeq = routeSeq;
  if (TV || !startMin) document.body.classList.add("stage-mode");
  const [song, { values: cfg }, station] = await Promise.all([
    api(`/api/songs/${id}?play=1`), getSettings(), radioOn() && !radioFades ? api("/api/radio") : null,
  ]);
  if (!startMin && openSeq !== routeSeq) return;
  if (station) { radioFades = station.fades || {}; radioContact = station.contact; }
  for (const k in RADIO_DEFAULTS) cfg[k] ??= RADIO_DEFAULTS[k];
  if (!song.stems.instrumental || !song.lyrics) throw new Error("This song is not processed yet.");
  if (!TV && activePlayer) closeActivePlayer({ handoff: true });
  const lines = song.lyrics.data.lines;
  sessionSet("lastSung", id);
  recordRecent(id);
  let offsetMs = song.offset_ms;
  const savedVocals = radioOn() ? Number(localStorageGet("radioVocals", cfg.radio_singer_volume / 100)) : Number(localStorageGet("vocals", "0.15"));
  const syncText = (ms) => `${ms > 0 ? "+" : ""}${(ms / 1000).toFixed(1)} s`;

  const host = TV ? $app : $playerHost;
  if (!TV) $playerHost.hidden = startMin;
  host.innerHTML = TV ? `<div class="stage tvp" id="stage">
    <div class="back" id="back"></div>
    <div class="tvp-scrim"></div>
    <div class="tvp-info">
      <div class="tvp-title" dir="auto">${esc(song.title)}</div>
      <div class="tvp-sub" dir="auto">${esc(song.artist || "")}</div>
      <div class="radio-chip" id="radioChip" hidden><i></i><span dir="auto">${esc(cfg.radio_name || "Radio")}</span></div>
    </div>
    <div class="lyrics" id="lyrics"></div>
    <div class="tvp-voice" id="radioVoice" hidden><img alt="QR"><span lang="fa">پیام صوتی</span></div>
    <div class="tvp-load" id="loading">
      <div class="tvp-loadart" style="${artStyle(song)}"><span class="tvc-gen">${icon(song.has_video ? "video" : "note")}</span>${artImg(song)}</div>
      <div class="tvp-loadtitle" dir="auto">${esc(song.title)}</div>
      <div class="tvp-loadbar"><i id="loadFill"></i></div>
      <div class="tvp-loadtext" id="loadText">Loading song…</div>
    </div>
    <div class="tvp-controls" id="tvBar">
      <div class="tvp-buttons">
        <button class="tvb" data-tv="restart" data-label="Start over">${icon("restart")}</button>
        <button class="tvb" data-tv="previous" data-label="Previous song" aria-label="Previous song">${icon("previous")}</button>
        <button class="tvb" data-tv="rew" data-label="Back 10 s">${icon("rew")}</button>
        <button class="tvb main" data-tv="toggle" id="play" data-label="Play">${icon("play")}</button>
        <button class="tvb" data-tv="ff" data-label="Forward 10 s">${icon("ff")}</button>
        <button class="tvb" data-tv="next" data-label="Next song" aria-label="Next song">${icon("next")}</button>
        <span class="tvp-pill">${icon("mic")}<span class="lbl">Singer</span>
          <button class="tvb sm" data-tv="vdown" data-label="Quieter">${icon("minus")}</button>
          <b id="vocVal"></b>
          <button class="tvb sm" data-tv="vup" data-label="Louder">${icon("plus")}</button></span>
        <span class="tvp-pill">${icon("sync")}<span class="lbl">Sync</span>
          <button class="tvb sm" data-tv="early" data-label="Lyrics earlier">${icon("minus")}</button>
          <b id="offVal"></b>
          <button class="tvb sm" data-tv="late" data-label="Lyrics later">${icon("plus")}</button></span>
        <button class="tvb" data-tv="back" id="backBtn">${icon("background")}</button>
        <button class="tvb" data-tv="auto" id="auto">Autoplay<span class="auto-track" aria-hidden="true"><i></i></span></button>
        <button class="tvb" data-tv="queue" data-label="Queue" aria-label="Queue">${icon("queue")}</button>
        <button class="tvb" data-tv="playlist" data-label="Playlists">${icon("playlist")}</button>
        ${!WEB ? `<button class="tvb" data-tv="share" data-label="Share" aria-label="Share">${icon("share")}</button>` : ""}
        ${tvHome && window.KaraokeHome?.mini ? `<button class="tvb" data-tv="browse" data-label="Browse songs" aria-label="Browse songs">${icon("windowed")}</button>` : ""}
      </div>
    </div>
    <div class="tvpl" id="tvPl" role="dialog" aria-label="Add to playlist" hidden></div>
    <div class="tvp-progress"><span id="clock">0:00</span><div class="tvp-track"><b id="ready"></b><i id="progFill"></i></div><span id="dur">${fmt(song.duration)}</span></div>
  </div>` : `<div class="stage" id="stage">
    <div class="back" id="back"></div>
    <div class="stage-top">
      <button class="btn" id="pMin" title="Minimize player" aria-label="Minimize player">${icon("chevron")}</button>
      <div class="t" title="${esc(provenance(song.lyrics))}">
        <strong dir="auto">${esc(song.title)}</strong>
        <div class="muted small" dir="auto">${esc(song.artist || "")}</div>
      </div>
      <button class="btn" id="pSearch" title="Search songs" aria-label="Search songs">${icon("search")}</button>
      <button class="btn" id="plAdd" title="Add to a playlist" aria-label="Add to a playlist">${icon("add")}</button>
      ${WEB ? "" : `<a class="btn edit-lyrics" href="#/edit/${id}" aria-label="Edit lyrics">${icon("edit")} Lyrics</a>`}
      ${WEB ? "" : `<button class="btn danger" id="deleteSong" title="Delete from library" aria-label="Delete from library">${icon("trash")}</button>`}
    </div>
    <div class="singing-area">
      <div class="mic-meter" id="micMeter" role="group" aria-label="Live microphone gain" hidden>
        <button class="mic-up" aria-label="Increase mic gain by 1 dB" title="Increase mic gain">${icon("plus")}</button>
        <div class="mic-level" role="meter" aria-label="Recording level" aria-valuemin="-54" aria-valuemax="0" aria-valuenow="-54">
          <span class="mic-track"></span>${icon("mic")}
        </div>
        <button class="mic-down" aria-label="Decrease mic gain by 1 dB" title="Decrease mic gain">${icon("minus")}</button>
        <button class="mic-reset" title="Reset mic gain to 0 dB"><b aria-live="polite">0</b>dB</button>
      </div>
      <div class="lyrics" id="lyrics"><div class="muted" id="loadText">Loading song…</div></div>
    </div>
    <div class="rec-badge" id="recBadge" hidden>${icon("record")} Recording</div>
    <div class="station-tools"><button class="radio-chip" id="radioChip" hidden><i></i><span dir="auto">${esc(cfg.radio_name || "Radio")}</span>${icon("close")}</button>
    <a id="radioVoice" class="radio-chip" lang="fa" dir="rtl" hidden target="_blank" rel="noopener noreferrer">${icon("mic")} پیام صوتی</a></div>
    <div class="controls">
      <div class="hp-panel" id="hpPanel" hidden></div>
      <div class="hp-panel" id="exPanel" hidden></div>
      <div class="hp-panel" id="bgPanel" hidden></div>
      <div class="hp-panel" id="recPanel" hidden></div>
      <div class="hp-panel" id="fsPanel" hidden>
        <h3>Full screen</h3>
        <p class="muted small">Safari on iPhone can't hide its bars for a web page. To fill the whole screen,
          add Karaoke to your Home Screen: tap Share, then <b>Add to Home Screen</b>, and open Karaoke from there.</p>
      </div>
      <div class="player-deck">
        <div class="timeline">
          <span id="clock">0:00</span>
          <input type="range" class="seek" id="seek" aria-label="Song position" min="0" max="1000" value="0">
          <span id="dur">${fmt(song.duration)}</span>
        </div>
        <div class="transport">
          <button id="rec" title="Record your singing (R)" aria-label="Record your singing (R)" ${!PHONE_APP || typeof window.KaraokeTV?.startRecording === "function" ? "" : "hidden"}><span class="rec-dot"></span><span class="rec-label">REC</span></button>
          <div class="playback">
            <button id="rew" aria-label="Back 10 seconds" title="Back 10 seconds">${icon("restart")}<span>10</span></button>
            <button class="play-btn" id="play" aria-label="Play" disabled>${icon("play")}</button>
            <button id="ff" aria-label="Forward 10 seconds" title="Forward 10 seconds">${icon("restart")}<span>10</span></button>
          </div>
          <button class="auto-switch" id="auto"><span class="auto-track" aria-hidden="true"><i></i></span>Autoplay</button>
        </div>
        <div class="mixer">
          <div class="singer" id="vocals" title="0 = pure karaoke, 100 = original singer">
            <span>${icon("mic")} Singer</span>${singerControl(Math.round(savedVocals * 100))}
          </div>
          <div class="stepper" title="Move the song lower or higher, to fit your voice (semitones)">
            <button id="keyMinus" aria-label="Key lower">${icon("minus")}</button>
            <span>Key<b id="keyVal">0</b></span>
            <button id="keyPlus" aria-label="Key higher">${icon("plus")}</button>
          </div>
          <div class="stepper" title="Move lyrics earlier/later if they are out of sync">
            <button id="offMinus" aria-label="Lyrics earlier">${icon("minus")}</button>
            <span>Sync<b id="offVal">${offsetMs} ms</b></span>
            <button id="offPlus" aria-label="Lyrics later">${icon("plus")}</button>
          </div>
        </div>
        <div class="player-tools">
          <button id="queue" title="Queue" aria-label="Queue" aria-haspopup="dialog">${icon("queue")}<span>Queue</span></button>
          <button id="share" title="Share" aria-label="Share">${icon("share")}<span>Share</span></button>
          ${WEB ? "" : `<button id="playTV" title="Play on TV" aria-label="Play on TV">${icon("cast")}<span>Play on TV</span></button>`}
          <button id="hp" title="Singer's headphones" aria-label="Singer's headphones" ${PHONE_APP || PHONE_BROWSER ? "hidden" : ""}>${icon("headphones")}<span>Headphones</span></button>
          <button id="bg" title="Background" aria-label="Background">${icon("background")}<span>Background</span></button>
          <button id="ex" title="Save as video" aria-label="Save as video" ${WEB ? "hidden" : ""}>${icon("save")}<span>Save video</span></button>
          <button id="fs" aria-label="Full screen" ${fsEnabled() || (!PHONE_APP && !INSTALLED) ? "" : "hidden"}>${icon(fsElement() ? "windowed" : "fullscreen")}<span>Full screen</span></button>
        </div>
      </div>
    </div>
  </div>`;

  const $ = (sel) => host.querySelector(`#${sel}`);
  const bridge = !TV && !PHONE_APP ? getWebAudioBridge() : null;
  const player = TV ? new TvStemPlayer() : new StemPlayer(bridge ? { bridge } : undefined);
  const backdrop = new Backdrop($("back"), song, player, cfg), lyricsEl = $("lyrics"), playBtn = $("play"), clock = $("clock");
  const seekEl = $("seek"), progFill = $("progFill"), stage = $("stage");
  let raf = 0, miniTimer = 0, minimized = !TV && startMin, loaded = false;
  let shownKey = "", shownGone = false, shownTime = "", shownAt = "", shownReady = "", wordEls = [], wordFill = [], es = null, stateTimer = null, saveOffTimer = null, playCounter = 0;
  const countFrom = cfg.countdown_enabled ? cfg.countdown_seconds : 0;
  const cues = countFrom ? breakCues(lines, cfg.countdown_min_gap) : new Set();
  const showAt = lineShowTimes(lines, cues, cfg.lead_in_seconds);
  const clearAt = lineClearTimes(lines, cfg.lyrics_clear_gap, cfg.lyrics_clear_after);
  let barTimer = null, clickTimer = null, alive = true, headphones = null, saving = null, backgrounds = null, recorder = null;
  let upNext = null;  // the next song's notice (autoplay); here, as leaving while the song loads stops it
  let handingOff = false, wakeLock = null, fsHelp = null;
  let resumeTalk = null;  // the break that was paused after its song had ended
  let radioTimer = 0, radioBreak = null, talking = null;  // the radio's next break, and while it is on
  player.setVocals(savedVocals);

  // Screen Wake Lock (keeps screen awake while actively watching lyrics; locking the phone still
  // turns the screen off and audio keeps playing through WebAudioBridge).
  async function syncWakeLock() {
    if (TV || PHONE_APP || !("wakeLock" in navigator)) return;
    if (alive && player.playing && !minimized && !document.hidden) {
      if (wakeLock) return;
      try {
        const lock = await navigator.wakeLock.request("screen");
        if (!alive || !player.playing || minimized || document.hidden) { lock.release().catch(() => {}); return; }
        wakeLock = lock;
        lock.addEventListener("release", () => { if (wakeLock === lock) wakeLock = null; });
      } catch {}
    } else if (wakeLock) {
      const lock = wakeLock; wakeLock = null;
      lock.release().catch(() => {});
    }
  }

  // Lock-screen & Bluetooth/car media controls on mobile and desktop web browsers.
  const ms = !TV && "mediaSession" in navigator ? navigator.mediaSession : null;
  function syncMediaSession() {
    // The phone app's notification and lock screen (BG_APP): what plays, and where in it.
    if (BG_APP && alive) {
      try {
        window.KaraokeTV.playing(sounding(), song.title, song.artist || "",
          Math.round((Number.isFinite(player.duration) ? player.duration : 0) * 1000), Math.round(Math.max(0, player.time) * 1000));
      } catch (e) { console.warn("[karaoke] could not tell the app what plays", e); }
    }
    if (!ms) return;
    ms.playbackState = sounding() ? "playing" : "paused";
    if (player.duration > 0 && Number.isFinite(player.duration) && ms.setPositionState) {
      try {
        ms.setPositionState({
          duration: player.duration,
          playbackRate: 1,
          position: Math.min(player.duration, Math.max(0, player.time)),
        });
      } catch {}
    }
  }
  if (ms && typeof MediaMetadata === "function") {
    try {
      ms.metadata = new MediaMetadata({
        title: song.title,
        artist: song.artist || "Karaoke",
        album: "Karaoke",
        artwork: [
          { src: new URL(`/media/${id}/thumb.jpg`, location.href).href, sizes: "512x512", type: "image/jpeg" },
          { src: new URL("/app-icon.png", location.href).href, sizes: "512x512", type: "image/png" },
        ],
      });
    } catch {}
  }

  // UI updates shared by the computer and TV layouts
  const vocalsNow = () => Math.round(player.gainV.gain.value * 100);
  const singer = TV ? null : singerControls($("vocals"), cfg.singer_steps, (v) => setVocals(v / 100));
  function renderMini() {
    if (TV || !$miniPlayer) return;
    $miniPlayer.innerHTML = `<div class="mini-progress" id="miniProg" aria-hidden="true"><i id="miniFill"></i></div>
      <button class="mini-open" id="miniOpen" aria-label="Open player for ${esc(song.title)}">
        <span class="mini-art" style="${artStyle(song)}">${icon(song.has_video ? "video" : "note")}${artImg(song)}</span>
        <span class="mini-info">
          <span class="mini-title" dir="auto">${esc(song.title)}</span>
          ${song.artist ? `<span class="mini-artist" dir="auto">${esc(song.artist)}</span>` : ""}
        </span>
      </button>
      <div class="mini-center">
        <button class="mini-btn mini-prev" id="miniPrev" title="Previous song" aria-label="Previous song">${icon("previous")}</button>
        <button class="mini-btn play" id="miniPlay" title="${sounding() ? "Pause" : "Play"}" aria-label="${sounding() ? "Pause" : "Play"}" ${loaded ? "" : "disabled"}>${icon(sounding() ? "pause" : "play")}</button>
        <button class="mini-btn" id="miniNext" title="Next song" aria-label="Next song">${icon("next")}</button>
        <span class="mini-time" id="miniTime">${fmt(player.time)} / ${fmt(player.duration || song.duration)}</span>
      </div>
      <div class="mini-right">
        <button class="mini-btn expand" id="miniExpand" title="Expand player" aria-label="Expand player">${icon("chevron")}</button>
        <button class="mini-btn close" id="miniClose" title="Stop and close" aria-label="Stop and close">${icon("close")}</button>
      </div>`;
    const openFull = () => { location.hash = `#/play/${id}`; };
    $miniPlayer.querySelector("#miniOpen").onclick = openFull;
    $miniPlayer.querySelector("#miniExpand").onclick = openFull;
    $miniPlayer.querySelector("#miniPlay").onclick = () => toggle();
    $miniPlayer.querySelector("#miniPrev").onclick = () => { if (player.time > 3) startOver(); else skipTrack(-1); };
    $miniPlayer.querySelector("#miniNext").onclick = () => skipTrack(1);
    $miniPlayer.querySelector("#miniClose").onclick = () => { if (canLeave()) closeActivePlayer(); };
    $miniPlayer.querySelector("#miniProg").onclick = (ev) => {
      if (!loaded || !player.duration) return;
      const rect = ev.currentTarget.getBoundingClientRect();
      const frac = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
      seekTo(frac * player.duration);
      syncMini();
    };
    syncMini();
  }
  function syncMini() {
    if (TV || !minimized || !$miniPlayer || $miniPlayer.hidden) return;
    const btn = $miniPlayer.querySelector("#miniPlay");
    if (btn) {
      btn.disabled = !loaded;
      const lbl = sounding() ? "Pause" : "Play";
      btn.innerHTML = icon(sounding() ? "pause" : "play");
      btn.title = lbl;
      btn.setAttribute("aria-label", lbl);
    }
    const dur = player.duration || song.duration || 0;
    const fill = $miniPlayer.querySelector("#miniFill");
    if (fill && dur > 0) fill.style.transform = `scaleX(${Math.max(0, Math.min(1, player.time / dur)).toFixed(4)})`;
    const tm = $miniPlayer.querySelector("#miniTime");
    if (tm) tm.textContent = `${fmt(player.time)} / ${fmt(dur)}`;
  }

  // The song, or the radio's presenter after its song has ended.
  const sounding = () => player.playing || !!talking;
  function showPlaying() {
    window.KaraokeTV?.keepAwake?.(player.playing && !minimized);  // keep screen awake on full-screen stage
    syncWakeLock();
    syncMediaSession();
    const label = sounding() ? "Pause" : "Play";
    playBtn.innerHTML = icon(sounding() ? "pause" : "play");
    playBtn.setAttribute("aria-label", label);
    syncMini();
    if (TV) {
      if (tvMini === id) window.KaraokeHome.mini(sounding() ? song.title : "Paused · " + song.title);
      playBtn.dataset.label = label;
      stage.classList.toggle("paused", !player.playing);
    } else if (!minimized) wake();
  }
  function showVocals() {
    backdrop.setSinger(player.gainV.gain.value);
    if (TV) $("vocVal").textContent = `${vocalsNow()}%`;
    else singer.show(vocalsNow());
    saving?.show();
    recorder?.setSinger(player.gainV.gain.value);
  }
  function showOffset() { $("offVal").textContent = TV ? syncText(offsetMs) : `${offsetMs} ms`; saving?.show(); }
  showVocals(); showOffset();
  let keyWant = null;  // the key asked for, while the player is still moving to it (nudgeKey)
  if (!TV) {  // Never start pitch processing on TV, even with a key saved by an older version.
    const k = Math.max(-KEY_MOST, Math.min(KEY_MOST, Math.round(Number(localStorageGet(`key.${id}`, "0"))) || 0));
    if (k) player.setKey(k).then(showKey, (e) => report(e, "Could not change the key"));
  }

  function showBackground(list) {  // of backgroundPicker
    backdrop.show(backgroundNow(list)).catch((e) => report(e, "Could not change the background"));
    if (TV) $("backBtn").dataset.label = `Background: ${backdrop.now.label}`;
    saving?.show();
  }
  let backTimer = null;  // the TV's button was pressed and the choice isn't saved yet
  async function followBackground() {  // it was changed on another screen
    if (backTimer) return;
    try {
      showBackground(await api(`/api/backgrounds?song_id=${id}`));
      backgrounds?.refresh();
    } catch (e) { if (alive) report(e, "Could not change the background"); }
  }
  const onWebVisibility = () => {
    if (!alive) return;
    syncWakeLock();
    if (!document.hidden && player.playing) {
      if (!minimized) {
        backdrop.moveTo(player.time);
        backdrop.play();
      }
      syncMediaSession();
    }
  };
  if (!TV) document.addEventListener("visibilitychange", onWebVisibility);

  const destroyPlayer = (opts = {}) => {
    if (!alive) return;
    const keepBridge = handingOff || !!opts.handoff;
    if (!handingOff) radioAhead.clear();
    alive = false; onAway = null; mediaActs = {};
    if (BG_APP && !keepBridge) { try { window.KaraokeTV.playing(false, "", "", 0, 0); } catch {} }
    if (bridge) { bridge.onExternalPause = null; bridge.onExternalPlay = null; }
    try { player.close({ keepBridge }); } catch (e) { report(e, "Could not stop the song"); }  // first: never left playing
    stopUpNext(); stopTalk(); clearInterval(radioTimer); backdrop.close(); backgrounds?.close();
    cancelAnimationFrame(raf); clearInterval(miniTimer); clearInterval(stateTimer); clearInterval(playCounter); clearTimeout(barTimer); clearTimeout(clickTimer); es?.close(); headphones?.close(); saving?.close(); recorder?.close();
    window.KaraokeTV?.keepAwake?.(false);
    if (wakeLock) { wakeLock.release().catch(() => {}); wakeLock = null; }
    document.removeEventListener("visibilitychange", onWebVisibility);
    document.removeEventListener("fullscreenchange", showFullScreen);
    document.removeEventListener("webkitfullscreenchange", showFullScreen);
    document.removeEventListener("keydown", onKey);
    if (ms && !keepBridge) {
      ms.playbackState = "none";
      for (const act of ["play", "pause", "stop", "seekbackward", "seekforward", "seekto", "nexttrack", "previoustrack"]) {
        try { ms.setActionHandler(act, null); } catch {}
      }
    }
    sendState(false, true);
  };
  let keyAttached = false;
  let onKey = () => {};
  let queue = null;
  let bindBack = () => {};
  const canLeave = () => !recorder?.unsaved() || confirm("Leave this song? Your recording isn't downloaded, so it will be lost.");
  const panels = () => [headphones, saving, backgrounds, recorder, fsHelp].filter((p) => p?.isOpen());
  const setKeyActive = (on) => {
    if (on === keyAttached) return;
    keyAttached = on;
    if (on) document.addEventListener("keydown", onKey);
    else document.removeEventListener("keydown", onKey);
  };
  if (TV) cleanup = () => destroyPlayer();
  else {
    $("pMin").onclick = () => { if (canLeave()) location.hash = lastBrowseHash || "#/"; };
    $("pSearch").onclick = () => { if (canLeave()) location.hash = "#/search"; };
    $("share").onclick = () => shareSong(song);  // works while the song still loads
    const minimize = () => {
      if (!alive || minimized) return;
      minimized = true;
      stopUpNext();
      if (queue?.open) queue.close();
      panels().forEach((p) => p.hide());
      backdrop.pause();
      cancelAnimationFrame(raf); raf = 0;
      clearTimeout(barTimer);
      setKeyActive(false);
      $playerHost.hidden = true;
      document.body.classList.remove("stage-mode");
      document.body.classList.add("has-mini");
      $miniPlayer.hidden = false;
      renderMini();
      clearInterval(miniTimer);
      miniTimer = setInterval(syncMini, 250);
      window.KaraokeTV?.keepAwake?.(false);
      syncWakeLock();
    };
    const expand = () => {
      if (!alive) return;
      minimized = false;
      clearInterval(miniTimer); miniTimer = 0;
      $miniPlayer.hidden = true;
      document.body.classList.remove("has-mini");
      document.body.classList.add("stage-mode");
      $playerHost.hidden = false;
      setKeyActive(true);
      bindBack();
      if (loaded) {
        backdrop.moveTo(player.time);
        if (player.playing) backdrop.play();
        if (!raf) raf = requestAnimationFrame(tick);
      }
      wake();
      window.KaraokeTV?.keepAwake?.(player.playing);
      syncWakeLock();
    };
    activePlayer = {
      id, song,
      get minimized() { return minimized; },
      minimize, expand,
      toggle: () => toggle(),
      pause: () => { if (sounding()) toggle(); },
      autoplayOn: () => { autoNext = true; showAuto(); },
      showRadio: () => showRadio(),
      close: (opts) => destroyPlayer(opts),
      isPlaying: () => sounding(),
      isRecording: () => !!recorder?.recording(),
    };
    if (startMin) {
      document.body.classList.add("has-mini");
      $miniPlayer.hidden = false;
      renderMini();
      miniTimer = setInterval(syncMini, 250);
    }
  }

  try {
    const tell = tally(["instrumental", "vocals", ...(backdrop.usesVideo(song.background_now) ? ["video"] : [])], (p) => {
      // The rest of the song still comes after it starts, when this is gone.
      if (!alive || !$("loadText") || $("loading")?.classList.contains("done")) return;
      $("loadText").textContent = p < 1 ? `Loading song… ${Math.round(p * 100)}%` : "Getting the music ready…";
      if (!TV) return;
      $("loading").classList.toggle("decoding", p === 1);
      $("loadFill").style.width = `${Math.round(p * 100)}%`;
    });
    const behind = backdrop.show(song.background_now, tell);
    if (TV) $("backBtn").dataset.label = `Background: ${song.background_now.label}`;
    // From where it starts (Skip the music before the singing): it plays once that part is here.
    const from = introSkip(lines, offsetMs, radioOn() ? cfg.radio_skip_intro : cfg.skip_intro, cfg.skip_intro_seconds);
    await Promise.all([player.load(stemUrls(id), tell, from, radioAhead.take(id)), behind]);
  } catch (e) {
    if (TV) { $("loadText").textContent = e.message; $("loading").classList.add("failed"); }
    else lyricsEl.innerHTML = `<div class="notice err">${esc(e.message)}</div>`;
    throw e;
  }
  if (!alive) return;  // left the page while loading
  loaded = true;
  if (TV) $("loading").classList.add("done");
  playBtn.disabled = false;
  lyricsEl.innerHTML = "";
  syncMini();

  const lineHtml = (i, cls) => (i < 0 || i >= lines.length ? `<div class="lyric-line" data-key="${i}">&nbsp;</div>`
    : `<div class="lyric-line ${cls}" data-key="${i}" dir="${lineDir(lines[i])}">${lines[i].words.map((w) => `<span class="w">${esc(w.text)}</span>`).join(" ")}</div>`);
  // gone: the line at idx was sung and has left the screen (it keeps its place, invisible).
  // A line from before such a break doesn't come back above the line after it.
  function renderLines(idx, count, gone) {
    const sung = (i) => lineHtml(i, gone || (i < idx && clearAt[i] < Infinity) ? "past gone" : "past");
    if (count) {  // countdown in the current line's place, the line to sing right under it
      const dots = Array.from({ length: countFrom }, (_, k) => `<i class="${k < count ? "on" : ""}"></i>`).join("");
      const label = TV ? "" : `<span class="cd-label">Get ready</span>`;
      lyricsEl.innerHTML = sung(idx)
        + `<div class="lyric-line cd" data-key="cd"><span class="cd-num">${count}</span><span class="cd-dots">${dots}</span>${label}</div>`
        + lineHtml(idx + 1, "") + lineHtml(idx + 2, "later");
      wordEls = [];
      return;
    }
    // previous, current, next, next+1
    lyricsEl.innerHTML = sung(idx - 1) + lineHtml(idx, gone ? "current gone" : "current")
      + lineHtml(idx + 1, "") + lineHtml(idx + 2, "later");
    const cur = lyricsEl.querySelector(".current");
    wordEls = cur ? [...cur.querySelectorAll(".w")] : [];
    wordFill = [];
  }

  function lineIndexAt(t) {
    let idx = -1;
    for (let i = 0; i < lines.length; i++) {
      if (showAt[i] <= t) idx = i; else break;
    }
    return idx;
  }

  function tick() {
    const t = player.time;
    const lt = t - offsetMs / 1000 - player.keyDelay; // lyric clock (the music is heard keyDelay late in another key)
    const idx = lineIndexAt(lt);
    const count = countFrom ? countdownAt(lines, cues, lt, countFrom)?.n || 0 : 0;
    const key = `${idx}:${count}`, gone = lt >= clearAt[idx];  // before the first line: false
    if (key !== shownKey || (shownGone && !gone)) glideLines(lyricsEl, cfg.line_scroll_ms, () => renderLines(idx, count, gone));
    else if (gone && !shownGone) {  // same elements, so they fade out
      lyricsEl.querySelectorAll(".current, .past").forEach((el) => el.classList.add("gone"));
    }
    shownKey = key; shownGone = gone;
    if (idx >= 0) {
      const ws = lines[idx].words;
      for (let k = 0; k < wordEls.length; k++) {
        const w = ws[k];
        const p = lt <= w.start ? 0 : lt >= w.end ? 1 : (lt - w.start) / Math.max(w.end - w.start, 0.01);
        if (wordFill[k] !== p) { wordFill[k] = p; wordEls[k].style.setProperty("--p", p.toFixed(3)); }
      }
    }
    if (TV) {
      progFill.style.transform = `scaleX(${Math.min(1, t / player.duration).toFixed(4)})`;
    } else {
      if (document.activeElement !== seekEl) seekEl.value = Math.round((t / player.duration) * 1000);
      const at = `${(seekEl.value / 10).toFixed(1)}%`;
      if (at !== shownAt) { shownAt = at; seekEl.style.setProperty("--at", at); }
    }
    // Only what changed: every write makes the browser draw again, which a TV can't do 60
    // times a second next to a video.
    const time = fmt(t);
    if (time !== shownTime) {
      shownTime = time;
      clock.textContent = time;
      if (!TV) {
        const duration = fmt(player.duration);
        if ($("dur").textContent !== duration) $("dur").textContent = duration;
        seekEl.setAttribute("aria-valuetext", `${time} of ${duration}`);
      }
    }
    // The light part of the bar: what is loaded. The sound always is, before the song starts.
    const ready = Math.min(1, backdrop.loadedUntil() / player.duration).toFixed(2);
    if (ready !== shownReady) {
      shownReady = ready;
      if (TV) $("ready").style.transform = `scaleX(${ready})`;
      else seekEl.style.setProperty("--ready", `${ready * 100}%`);
    }
    backdrop.tick(t, performance.now());
    if (!minimized) raf = requestAnimationFrame(tick);
    else raf = 0;
  }
  if (!minimized) raf = requestAnimationFrame(tick);
  // One more play of this song once it has played for PLAY_COUNTS_AFTER seconds (or to its end):
  // a song opened and left at once doesn't count. Time playing, not where in the song: seeking
  // doesn't count, and it goes on while the phone app plays in the background.
  let heard = 0, heardAt = performance.now();
  playCounter = setInterval(() => {
    const now = performance.now(), dt = Math.min(now - heardAt, 65_000);  // a hidden page ticks once a minute
    heardAt = now;
    if (!player.playing) return;
    heard += dt / 1000;
    if (heard < Math.min(PLAY_COUNTS_AFTER, Math.max(1, player.duration - 2))) return;
    clearInterval(playCounter);
    api(`/api/songs/${id}/played`, { json: { device: PLAY_DEVICE } })
      .catch((e) => console.warn("[karaoke] this play was not counted", e));
  }, 1000);

  async function toggle() {
    if (appAway() && !player.playing && !bgPlay) return;  // not while the app is in the background
    // Started from a phone, a browser may hold the sound back until someone clicks here.
    const blocked = setTimeout(() => {
      if (alive && player.ctx.state === "suspended") toast("Click this page once so the browser lets it play sound.", "err");
    }, 700);
    try {
      if (talking) { resumeTalk = talking.plan; stopTalk(); }  // only the presenter is on: a pause
      else if (resumeTalk && radioOn()) { const plan = resumeTalk; resumeTalk = null; await startTalk(plan); }
      else if (player.playing) { player.pause(); backdrop.pause(); }
      else if (radioOn() && sessionGet("radioOpening") === "pending") {
        sessionSet("radioOpening", null);
        await startTalk(planOpening());
      }
      else { recorder?.pausePreview(); await player.play(); if (player.playing && !minimized) backdrop.play(); }
      showPlaying();
      sendState(true);
    } catch (e) {
      if (talking?.plan.opening) stopTalk();
      if (alive) { showPlaying(); report(e, "Playback failed"); }
    } finally { clearTimeout(blocked); }
  }
  // Autoplay: on this screen, as chosen here with its button, else as in Settings → Display.
  let autoNext = localStorageGet("autoplay", cfg.autoplay_next ? "1" : "0") === "1";
  function showAuto() {
    const b = $("auto"), say = `Autoplay ${autoNext ? "on" : "off"}`;
    b.setAttribute("aria-pressed", autoNext);
    b.setAttribute("aria-label", say);
    if (TV) b.dataset.label = say; else b.title = `${say}: ${autoNext ? "the next song plays" : "nothing plays"} when this one ends`;
  }
  function toggleAuto() {
    autoNext = !autoNext;
    localStorageSet("autoplay", autoNext ? "1" : "0");
    showAuto();
    if (!autoNext) { stopUpNext(); radioOff(); if (TV) showRadio(); }
    if (!TV) toast(autoNext ? "Autoplay on: the next song plays when this one ends." : "Autoplay off.");
  }
  showAuto();
  // Reading the queue doesn't pause the song or prevent autoplay at the end.
  queue = document.createElement("dialog");
  queue.className = "play-queue";
  queue.setAttribute("aria-labelledby", "queueTitle");
  stage.append(queue);
  let moveQueue = null;
  queue.onclick = (e) => {
    e.stopPropagation();
    const track = e.target.closest("[data-track]");
    if (track) goToTrack(track.dataset.track);
    if (e.target === queue || e.target.closest("button")) queue.close();
  };
  queue.onclose = () => {
    if (queue.open) return;
    moveQueue = null;
    queue.replaceChildren();
    if (!alive || upNext || handingOff) return;
    if (TV) showBar("[data-tv=queue]"); else wake();
  };
  // Only mount one page on the TV, even when the whole library is queued.
  function tvQueue(list, songs) {
    const size = 6;
    let selected = -1, start = -1;
    const done = queue.querySelector("header button");
    const steps = { ArrowUp: -1, ArrowDown: 1, ArrowLeft: -size, ArrowRight: size };
    moveQueue = (key) => {
      if (!(key in steps)) return;
      if (document.activeElement === done && key === "ArrowDown") selected = 0;
      else if (selected === 0 && key === "ArrowUp") { done.focus(); return; }
      else selected = Math.max(0, Math.min(songs.length - 1, selected + steps[key]));
      const page = selected - selected % size;
      if (start !== page) {
        start = page;
        queue.querySelector("h3").textContent = `Queue · ${start + 1}–${Math.min(start + size, songs.length)} of ${songs.length}`;
        list.innerHTML = songs.slice(start, start + size).map((s, i) => `
          <button data-track="${esc(s.id)}"><span>${start + i + 1}</span>
            <span><strong dir="auto">${esc(s.title)}</strong><small dir="auto">${esc(s.artist || "")}</small></span>
            <span>${s.duration ? fmt(s.duration) : ""}</span></button>`).join("");
      }
      list.children[selected - start].focus();
    };
    moveQueue("ArrowDown");
  }
  async function openQueue() {
    queue.innerHTML = `<header><h3 id="queueTitle">Queue</h3><button autofocus>Done</button></header>
      <div class="muted">${autoNext ? "Up next" : "Autoplay is off. Turn it on to play these songs automatically."}</div>
      <div class="queue-list" aria-live="polite">Loading songs…</div>`;
    if (TV) queue.querySelector(".muted").textContent =
      (autoNext ? "Up next" : "Autoplay off") + "  ·  ↑ ↓ Select  ·  ← → Page  ·  OK Play";
    const list = queue.querySelector(".queue-list");
    queue.showModal();
    try {
      const songs = await upcomingSongs(id);
      if (!queue.open || !list.isConnected) return;
      if (TV && songs.length) { tvQueue(list, songs); return; }
      list.innerHTML = songs.length ? `<ol>${songs.map((s) => `<li>
        <div><strong dir="auto">${esc(s.title)}</strong>${s.artist ? `<div class="muted" dir="auto">${esc(s.artist)}</div>` : ""}</div>
        <span class="muted">${s.duration ? fmt(s.duration) : ""}</span></li>`).join("")}</ol>`
        : sessionGet("playPlaylist") ? "No other playable songs in this playlist." : "No other songs in this queue.";
    } catch (e) { list.textContent = `Could not load the queue. ${e.message}`; }
  }
  let leaving = false;
  async function leavePlayer(action) {
    if (WEB || leaving || !canLeave()) return;
    const deleting = action === "delete";
    if (deleting && !confirm(`Delete “${song.title}” from the library and all playlists on every device? Your original file in the inbox is kept.`)) return;
    stopUpNext();
    leaving = true;
    const done = deleting ? await deleteFromLibrary(song) : await playOnScreen(id, { tvOnly: true });
    if (!alive) return;
    if (!done) { leaving = false; return; }
    if (deleting) {
      sessionSet("lastSung", null);
      if (!TV) closeActivePlayer();
      location.replace("#/");
    } else {
      // Closing this player stops local audio and its remote listener once the TV accepts the song.
      if (!TV) closeActivePlayer();
      location.hash = "#/remote";
    }
  }
  function stopUpNext() {
    if (!upNext) return;
    clearInterval(upNext.timer); upNext.el.remove(); upNext = null;
    stage.classList.remove("between-songs");
  }
  function goToTrack(trackId) {
    stopUpNext(); stopTalk();
    if (!alive || handingOff || (appAway() && !bgPlay)) return;
    handingOff = true;
    if (TV && tvMini === id) tvContinueBrowsing = trackId;
    if (!TV && minimized) {
      playNow = trackId;
      viewPlayer(trackId, { minimized: true }).catch((e) => report(e, "Could not load the next song"));
      return;
    }
    playSong(trackId);
  }
  async function skipTrack(step) {
    if (!alive || leaving || handingOff || !canLeave()) return;
    stopUpNext();
    leaving = true;
    try {
      if (radioOn() && step > 0 && radioSchedule) await tuneRadio(id, { schedule: radioSchedule }, cfg);
      const next = await songAfter(id, step);
      if (next) goToTrack(next.id);
      else if (alive) toast("No other playable songs in this queue.");
    } catch (e) { if (alive) report(e, "Could not skip songs"); }
    finally { leaving = false; }
  }
  // "Next: <song> in 5…", with Play now and Stop. Stop: what happens without autoplay.
  async function playNext() {
    let next;
    try { next = await songAfter(id); } catch (e) {
      report(e, "Autoplay: could not find the next song");
      return false;
    }
    if (!next || !alive || leaving || handingOff || !autoNext || player.playing) return false;
    let left = Math.ceil(cfg.autoplay_wait_seconds);
    const go = () => goToTrack(next.id);
    if (!left || (!TV && (!PHONE_APP || bgPlay) && document.hidden)) { go(); return true; }
    const el = document.createElement("div");
    el.className = "up-next";
    const timer = `<span class="up-left">${left}</span>`;
    const heading = TV ? `<div class="up-heading"><strong>${icon("queue")} Up next</strong>
        <span>Starts in ${timer}s</span></div>
      <div class="up-progress" aria-hidden="true"><i style="animation-duration:${left}s"></i></div>`
      : `<div class="muted small">Next song</div>`;
    el.innerHTML = `${heading}<div class="up-title" id="upTitle" dir="auto">${esc(next.title)}</div>
      ${next.artist ? `<div class="up-artist muted small" dir="auto">${esc(next.artist)}</div>` : ""}
      <div class="row">
        <button class="primary" data-up="now">${icon("play")} Play now${TV ? "" : " " + timer}</button>
        <button data-up="stop">${TV ? icon("stop") : ""}Stop</button>
      </div>`;
    if (TV) {
      stage.classList.add("between-songs");
      el.setAttribute("role", "dialog");
      el.setAttribute("aria-labelledby", "upTitle");
    }
    stage.append(el);
    upNext = { el, timer: setInterval(() => {
      left -= 1;
      if (left <= 0) go(); else el.querySelector(".up-left").textContent = left;
    }, 1000) };
    el.onclick = (ev) => {
      const b = ev.target.closest("[data-up]");
      if (!b) return;
      if (b.dataset.up === "now") go(); else { stopUpNext(); afterEnd(); }
    };
    el.querySelector("[data-up=now]").focus();
    return true;
  }
  function afterEnd() {
    // Back to the songs, unless someone is using a panel or moving the slider here.
    if (cfg.songs_after_end && !panels().length && (TV || document.activeElement !== seekEl)) {
      songEnded = true; location.hash = "#/";
      return;
    }
    sendState(true);
    if (TV) showBar("[data-tv=restart]");
  }
  // ---------- radio: the presenter between songs ----------
  function showRadio() {
    player.setRadioFade(radioOn() && autoNext && radioFades?.[id]);
    const chip = $("radioChip");
    if (!chip) return;
    chip.hidden = !radioOn();
    showContact();
    if (!radioOn()) {
      const opening = talking?.plan.opening;
      if (talking) stopTalk();
      if (opening) toggle();
      radioBreak = null;
    }
  }
  function showContact() {
    const contact = $("radioVoice");
    if (contact) {
      const visible = radioOn() && /^https:\/\//.test(radioContact?.url);
      contact.hidden = !visible;
      if (visible && TV) contact.querySelector("img").src = "data:image/png;base64," + radioContact.qr;
      if (visible && !TV) {
        contact.href = radioContact.url;
        if (PHONE_APP) contact.target = "_self";
        contact.onclick = e => {
          e.stopPropagation();
          if (!TV && player.playing && !recorder?.recording()) toggle();
        };
      }
    }
  }
  if (!TV) $("radioChip").onclick = () => { radioOff(); toast("Radio off. The songs go on without a presenter."); };
  showRadio();
  async function loadClip(clip) {
    const res = await fetch(`/radio/${clip}`);
    if (!res.ok) throw new Error(`Missing radio clip (HTTP ${res.status})`);
    return player.ctx.decodeAudioData(await res.arrayBuffer());
  }
  function planOpening() {
    const plan = { opening: true, next: song, sounds: [] };
    plan.ready = (async () => {
      const radio = await api("/api/radio");
      const clip = openingClip(radio, id);
      if (clip) plan.sounds.push({ what: "opening", buffer: await loadClip(clip) });
      else if (radio.langs[radio.songs[id]?.lang]?.opening) throw new Error("Opening not ready");
    })().catch((e) => {
      console.error("[karaoke] radio intro unavailable", { fallback: true, song: id }, e);
      if (alive) toast("Radio intro unavailable. Starting the first song.", "err");
    });
    return plan;
  }
  function warmNext(next) {
    radioAhead.prepare(next.id, stemUrls(next.id), async tracks => {
      const details = next.lyrics ? next : await api(`/api/songs/${next.id}`);
      const from = introSkip(details.lyrics.data.lines, details.offset_ms, cfg.radio_skip_intro, cfg.skip_intro_seconds);
      await Promise.all(Object.values(tracks).map(t => t.head));
      return player.decodeStart(tracks, from);
    }, e => {
      console.warn("[radio] next track will load at playback", { fallback: true, song: next.id }, e);
      if (alive) toast("Could not preload the next song. It will load when needed.", "err");
    });
  }
  // The next song, and what is said before it: loaded ahead, so the break starts in time.
  function planBreak() {
    const n = Number(sessionGet("radio")) || 0;
    const plan = { n, next: null, sounds: [], weather: null };
    plan.ready = (async () => {
      const radio = await latestLibrary("/api/radio");
      await tuneRadio(id, radio, cfg);
      if (alive) showContact();
      const next = await songAfter(id);
      plan.next = next;
      if (!next || !alive || !radioOn() || handingOff) return;
      warmNext(next);
      const track = stationBed(radio, n);
      const theme = track && loadClip(track).catch((e) => {
        console.error("[karaoke] station music unavailable", { fallback: true, song: id }, e);
        if (alive) toast("Station music unavailable. Using the song’s instrumental.", "err");
      });
      const weather = weatherDue(n, cfg) && radio.on ? (async () => {
        try { return await api("/api/radio/weather"); } catch (e) {
          console.warn("[karaoke] radio without the weather", { fallback: true }, e);
          if (!PHONE_APP || !document.hidden) toast("The radio couldn't get the weather, so it leaves it out.", "err");
        }
      })() : null;
      plan.music = radio.songs[id]?.music;
      if (radio.songs[id]?.musicError && alive) toast("Music levels unavailable. Radio will use the song length.", "err");
      const heard = (sessionGet("radioStories") || "").split(",").filter(Boolean);
      const intro = sessionGet("radioOpening");
      plan.part = radioSlot(radio)?.part;
      plan.expired = () => plan.part !== radioSlot(radio)?.part;
      const newSlot = !!plan.part && sessionGet("radioGreeted") !== plan.part;
      const end = player.cancelFade ? player.radioCue[1] / 1000 : player.duration;
      const at = new Date(Date.now() + (player.playing ? Math.max(0, end - player.time) * 1000 : 0));
      const clips = breakClips({ n, song: id, next: next.id, radio, cfg, now: at, heard, newSlot,
        opened: intro === "done", joining: intro === "joining" });
      const feature = clips.find(c => c.what === "story" || c.what === "occasion" || c.what === "dialogue" || c.what === "duet");
      if (feature) plan.heard = [...heard, feature.clip].join(",");
      if (!clips.length && radio.on) throw new Error("the presenter's voice isn't ready yet");
      const normal = Promise.all(clips.map(async ({ what, clip }) => ({ what, buffer: await loadClip(clip) })));
      const special = dueSegment(radio, n, segmentHistory(), Date.now() / 1000, cfg.radio_preload_seconds);
      const extra = special && loadClip(special.clip).then(buffer => {
        plan.segments = radio.segments;
        plan.special = { ...special, buffer };
      }).catch(e => {
        console.error("[radio] segment unavailable", { fallback: true, type: special.what }, e);
        if (alive) toast("Radio segment unavailable. Continuing with the presenter.", "err");
      });
      // Optional weather never holds up the presenter. Insert it only if fully decoded in time.
      if (weather && clips[0]?.what !== "duet") {
        plan.checkingWeather = true;
        weather.then(async forecast => {
          if (!forecast || plan.started) return;
          const clips = breakClips({ n, song: id, next: next.id, radio, cfg, weather: forecast })
            .filter(c => c.what === "weather");
          const sounds = await Promise.all(clips.map(async c => ({ what: c.what, buffer: await loadClip(c.clip) })));
          if (!plan.started) { plan.weather = forecast; plan.forecast = sounds; }
        }).catch(e => {
          console.error("[radio] weather clips unavailable", { fallback: true }, e);
          if (alive) toast("Weather unavailable for this break.", "err");
        }).finally(() => { plan.checkingWeather = false; });
      }
      [plan.sounds, plan.theme] = await Promise.all([normal, theme, extra]);
      const index = clips.findIndex(c => c.what === "time");
      if (index !== -1) {
        const times = (radio.langs[radio.songs[id]?.lang] || Object.values(radio.langs)[0]).time;
        plan.clock = t => times[timeClip(new Date(t), times)];
        plan.voices = new Map([[clips[index].clip, plan.sounds[index].buffer]]);
        const target = clockAt(plan.sounds, cfg, at.getTime());
        // A minute on either side covers a boundary during buffering or a short pause.
        for (const name of new Set([target, target - 60000, target + 60000].map(plan.clock))) {
          if (!name || plan.voices.has(name)) continue;
          loadClip(name).then(buffer => plan.voices.set(name, buffer)).catch(e => {
            console.warn("[radio] clock preload failed", { fallback: true, clip: name }, e);
            if (alive) toast("Clock audio unavailable. The presenter may skip the time.", "err");
          });
        }
      }
    })().catch((e) => {
      console.warn("[karaoke] radio without its presenter", { fallback: true, song: id }, e);
      if (alive && !sessionGet("radioQuiet")) { sessionSet("radioQuiet", "1"); toast(`The radio goes on without its presenter: ${e.message}.`, "err"); }
    });
    return plan;
  }
  function stopTalk() {
    if (!talking) return;
    talking.stop?.(); talking.el.remove(); talking = null;
  }
  // The presenter plays before the first song or after the current one has finished.
  async function startTalk(plan) {
    const mine = talking = { plan, el: document.createElement("div") };
    if (plan.opening) {
      if (bridge) await bridge.ensurePlaying();
      else if (player.ctx.state === "suspended") await player.ctx.resume();
    }
    await plan.ready;
    if (talking !== mine) return true;  // stopped meanwhile
    const go = () => {
      if (talking !== mine) return;
      stopTalk();
      if (plan.opening) {
        if (plan.sounds.length) sessionSet("radioOpening", "done");
        if (alive && !leaving && !handingOff) toggle();
        return;
      }
      sessionSet("radio", String(plan.n + 1));
      goToTrack(plan.next.id);
    };
    if (!plan.next || !alive || leaving || handingOff) { stopTalk(); return false; }
    if (!plan.sounds.length && !plan.special) { go(); return true; }
    if (!plan.started) {
      plan.started = true;
      if (plan.forecast?.length) {
        const at = plan.sounds.findIndex(s => s.what === "message" || s.what === "next");
        plan.sounds.splice(at < 0 ? plan.sounds.length : at, 0, ...plan.forecast);
      } else if (plan.checkingWeather) {
        console.warn("[radio] forecast late, continuing without weather", { fallback: true });
        toast("Forecast delayed. Skipping weather for this break.", "err");
      }
    }
    const x = plan.special, now = Date.now() / 1000;
    const segment = x && now >= x.start && now < x.end && !segmentHistory().includes(x.what + x.id) ? x : null;
    const sounds = insertSegment(plan.sounds, segment);
    if (!segment && plan.clock) {
      const index = sounds.findIndex(s => s.what === "time");
      const buffer = plan.voices.get(plan.clock(clockAt(sounds, cfg, Date.now())));
      if (buffer) sounds[index] = { what: "time", buffer };
      else {
        sounds.splice(index, 1);
        console.warn("[radio] clock changed after preload", { fallback: true, action: "skip time" });
        toast("Time announcement skipped after the clock changed.", "err");
      }
    }
    if (!sounds.length) { go(); return true; }
    const timing = talkPlan(sounds, cfg);
    let bed;
    const length = (timing.bedEnd ?? timing.duration) - (timing.bedAt || 0);
    const from = !timing.gains.length || plan.theme ? null
      : bedStart(player.duration, length, plan.music);
    if (plan.theme && timing.gains.length) {
      bed = { buffer: plan.theme, offset: stationOffset(plan.theme.duration, length) };
    } else if (from !== null) {
      try { bed = await player.radioBed(from, length); }
      catch (e) {
        console.error("[karaoke] instrumental unavailable, playing speech alone", { fallback: true, song: id }, e);
        if (alive) toast("The instrumental couldn't load. The presenter will speak without music.", "err");
      }
      if (talking !== mine) return true;
    }
    const sky = { "clear-day": "☀️", "clear-night": "🌙", partly: "⛅", cloudy: "☁️", fog: "🌫️", rain: "🌧️", snow: "❄️", thunder: "⛈️" };
    const said = sounds.some((s) => s.what === "weather") && plan.weather;
    mine.el.className = "on-air";
    mine.el.innerHTML = `<div class="on-air-head"><i></i>${segment ? segment.what === "news" ? "خبرهای جورجیا" : "صدای شنونده" : "On air"}<b dir="auto">${esc(cfg.radio_name || "Radio")}</b></div>
      <div class="muted small">${new Date().toLocaleTimeString([], { timeStyle: "short" })}${said ? ` · ${sky[said.sky] || ""} ${said.temp}°${said.unit === "fahrenheit" ? "F" : said.unit === "celsius" ? "C" : ""} <a href="https://open-meteo.com/" target="_blank" rel="noopener">Open-Meteo.com</a>` : ""}</div>
      <div class="muted small">Next</div><div class="up-title" dir="auto">${esc(plan.next.title)}</div>
      ${plan.next.artist ? `<div class="muted small" dir="auto">${esc(plan.next.artist)}</div>` : ""}
      <button data-skip>${icon("next")} Skip</button>`;
    const skip = mine.el.querySelector("[data-skip]");
    skip.onclick = (ev) => { ev.stopPropagation(); go(); };
    stage.append(mine.el);
    if (TV) { hideBar(); skip.focus(); }  // the remote's OK skips to the next song
    mine.stop = talk(player.ctx, sounds, { to: player.lagNode, plan: timing, bed, done: go });
    if (segment) rememberSegment(plan.segments, segment);
    else {
      if (plan.heard) sessionSet("radioStories", plan.heard);
      if (plan.part) sessionSet("radioGreeted", plan.part);
    }
    if (plan.opening) showPlaying();
    return true;
  }
  // Preload for the radio edit or the full song. Only audio completion starts the break.
  radioTimer = setInterval(() => {
    if (radioBreak || !radioOn() || talking || !player.playing || !autoNext || recorder?.recording()) return;
    const end = player.cancelFade ? player.radioCue[1] / 1000 : player.duration;
    if (player.time >= end - cfg.radio_preload_seconds) radioBreak = planBreak();
  }, 250);
  player.onended = async () => {
    if (talking) return;
    if (radioOn() && autoNext && !recorder?.ended() && !leaving && !panels().length) {
      if (radioBreak?.expired?.()) radioBreak = null;
      try { if (await startTalk(radioBreak ||= planBreak())) return; } catch (e) { stopTalk(); report(e, "The radio presenter stopped"); }
    }
    queue.close();
    if (tvPlOpen()) closeTvPlaylists();
    showPlaying(); backdrop.pause();
    if (recorder?.ended()) { sendState(true); return; }  // a recording to hear or download first
    if (!TV && minimized) {
      if (!leaving && autoNext) {
        try {
          const next = await songAfter(id);
          if (next && alive && !leaving && !handingOff && !player.playing) { goToTrack(next.id); return; }
        } catch (e) { report(e, "Autoplay: could not find the next song"); }
      }
      sendState(true);
      return;
    }
    if (!leaving && autoNext && !panels().length && (TV || document.activeElement !== seekEl) && await playNext()) return;
    if (alive && !leaving && !handingOff && !player.playing) afterEnd();
  };
  player.onerror = (e) => { showPlaying(); backdrop.pause(); report(e, "Playback failed"); };
  let skipTold = false;
  player.onskip = () => {  // the TV app was in the background or too busy (TvStemPlayer.schedule)
    if (skipTold) return;
    skipTold = true;
    toast("The TV was busy, so a moment of the song was skipped.", "err");
  };
  onAway = (lost) => {
    // The phone app plays on in the background (not while recording: the microphone stops).
    if (BG_APP && !lost && (player.playing || upNext || talking) && !recorder?.recording()) { bgPlay = true; return; }
    bgPlay = false;
    stopUpNext();
    recorder?.pausePreview();
    recorder?.stopIfRecording();
    if (talking) { toggle(); return; }
    if (!player.playing && !player.starting) return;
    player.pause(); backdrop.pause(); showPlaying(); sendState(true);
  };
  function seekTo(t) { resumeTalk = null; player.seek(t); backdrop.moveTo(player.time); syncMediaSession(); sendState(true); }
  if (bridge) {
    bridge.onExternalPause = () => {
      if (alive && talking) { toggle(); return; }
      if (!alive || !player.playing) return;
      player.pause({ keepBridge: true }); backdrop.pause(); showPlaying(); sendState(true);
    };
    bridge.onExternalPlay = () => {
      if (alive && !sounding()) toggle();
    };
  }
  // The media buttons: the browser's (lock screen, headphones, car) and the phone app's notification.
  const acts = {
    play: () => { if (alive && !sounding()) toggle(); },
    pause: () => { if (alive && sounding()) toggle(); },
    stop: () => { if (alive && sounding()) toggle(); },
    seekbackward: (d) => { if (alive) seekTo(player.time - (d?.seekOffset || 10)); },
    seekforward: (d) => { if (alive) seekTo(player.time + (d?.seekOffset || 10)); },
    seekto: (d) => { if (alive && d?.seekTime != null) seekTo(d.seekTime); },
    nexttrack: () => skipTrack(1),
    previoustrack: () => {
      if (!alive) return;
      if (TV) return skipTrack(-1);
      if (player.time > 3) startOver(); else skipTrack(-1);
    },
  };
  // A focus gain belongs only to the player that actually paused. Keep the
  // same song position and allow background resumption even if Home came later.
  let pausedForFocus = false;
  if (!TV) mediaActs = {
    ...acts,
    interrupt: () => {
      if (alive && sounding()) { pausedForFocus = true; acts.pause(); }
    },
    resumeFocus: () => {
      if (!alive || !pausedForFocus) return;
      pausedForFocus = false;
      if (appAway()) bgPlay = true;
      acts.play();
    },
    pause: () => { pausedForFocus = false; acts.pause(); },
  };
  if (ms) {
    for (const act in acts) { try { ms.setActionHandler(act, acts[act]); } catch {} }
  }
  syncMediaSession();
  // The start of the singing, a few seconds early (Settings → Display: skip the intro).
  const singStart = () => introSkip(lines, offsetMs, radioOn() ? cfg.radio_skip_intro : cfg.skip_intro, cfg.skip_intro_seconds);
  // Songs come up from silence when they start, and when they start over.
  function startOver() { player.fadeIn = cfg.fade_in_seconds; seekTo(singStart()); }
  function setVocals(v) {
    player.setVocals(v); showVocals();
    localStorageSet(radioOn() ? "radioVocals" : "vocals", String(v));
  }
  // The song's key: semitones lower or higher, kept for this song in this browser.
  function showKey() { const el = $("keyVal"); if (el) el.textContent = keyText(keyWant ?? player.key); }
  async function nudgeKey(by) {
    if (recorder?.recording()) { toast("The key can't change while you record.", "err"); return; }
    const was = keyWant ?? player.key, want = Math.max(-KEY_MOST, Math.min(KEY_MOST, was + by));
    if (want === was) return;
    keyWant = want; showKey();
    localStorageSet(`key.${id}`, String(want));
    try { await player.setKey(want); } catch (e) { report(e, "Could not change the key"); }
    if (keyWant === want) keyWant = null;
    showKey(); recorder?.keyChanged();
  }

  function nudgeOffset(by) {
    offsetMs = Math.max(-10000, Math.min(10000, offsetMs + by));
    showOffset();
    clearTimeout(saveOffTimer);
    saveOffTimer = setTimeout(() => api(`/api/songs/${id}/offset`, { method: "PUT", json: { offset_ms: offsetMs } })
      .catch((e) => report(e, "Could not save sync offset")), 600);
  }

  // TV remote: OK toggles, ◀ ▶ seek, ▲ ▼ open the controls, Back closes them / leaves.
  const bar = TV ? $("tvBar") : null;
  function showBar(focusSel = "[data-tv=toggle]") {
    stage.classList.add("show-ui");
    if (!bar.contains(document.activeElement)) bar.querySelector(focusSel)?.focus();
    clearTimeout(barTimer);
    barTimer = setTimeout(hideBar, cfg.tv_controls_hide_seconds * 1000);
  }
  function hideBar() {
    clearTimeout(barTimer);
    if (!player.playing || tvPlOpen() || queue.open) return;  // paused: keep the controls on screen
    stage.classList.remove("show-ui");
    document.activeElement?.blur();
  }
  const barOpen = () => stage.classList.contains("show-ui");

  // Computer and phone: like a video player. While a song plays, the bars and the pointer
  // hide until the mouse moves, a key is pressed or the screen is tapped.
  const onBars = (el) => !!el.closest(".stage-top, .controls, .up-next, .mic-meter, .play-queue");
  const barsInUse = () => panels().length > 0 || !!stage.querySelector(".stage-top :focus-visible, .controls :focus-visible")
    || (matchMedia("(hover: hover)").matches && !!stage.querySelector(".stage-top:hover, .controls:hover"));
  function wake() {
    stage.classList.remove("idle");
    clearTimeout(barTimer);
    const after = cfg.player_controls_hide_seconds;  // 0: never hide
    if (player.playing && after) barTimer = setTimeout(rest, after * 1000);
  }
  function rest() {
    if (barsInUse()) wake();
    else if (player.playing) stage.classList.add("idle");
  }
  function toggleFullScreen() {
    if (!fsEnabled()) {  // an iPhone: how to get there (Add to Home Screen)
      if (fsHelp) fsHelp.toggle(); else toast("This browser can't show the player in full screen.", "err");
      return;
    }
    (fsElement() ? fsExit() : fsEnter()).catch((e) => report(e, "Full screen not available"));
  }
  function showFullScreen() {
    const on = !!fsElement();
    $("fs").innerHTML = icon(on ? "windowed" : "fullscreen") + `<span>${on ? "Exit full screen" : "Full screen"}</span>`;
    $("fs").title = `${on ? "Exit full screen" : "Full screen"} (F)`;
    $("fs").setAttribute("aria-label", on ? "Exit full screen" : "Full screen");
  }
  function browseTv() {
    if (!tvHome || !window.KaraokeHome?.mini || tvMini) return;
    clearTimeout(barTimer);
    backdrop.pause();
    minimized = true;
    tvHome.browse(id, sounding() ? song.title : "Paused · " + song.title, () => {
      minimized = false;
      backdrop.moveTo(player.time);
      if (player.playing) backdrop.play();
      if (!raf) raf = requestAnimationFrame(tick);
      showBar();
    });
  }
  const tvActs = {
    share: () => shareOnTv(song),
    browse: browseTv,
    previous: () => skipTrack(-1),
    next: () => skipTrack(1),
    restart: startOver,
    rew: () => seekTo(player.time - 10),
    ff: () => seekTo(player.time + 10),
    toggle: () => toggle(),
    vdown: () => setVocals(singerStep(vocalsNow(), -1, cfg.singer_steps) / 100),
    vup: () => setVocals(singerStep(vocalsNow(), 1, cfg.singer_steps) / 100),
    early: () => nudgeOffset(-100),
    late: () => nudgeOffset(100),
    back: nextBackground,
    auto: toggleAuto,
    queue: openQueue,
    playlist: () => openTvPlaylists(),
  };
  // The TV's "Add to playlist": the playlists (the same as on the phone), OK puts this song in
  // one or takes it out. ▲ ▼ move, Back closes.
  const tvPl = TV ? $("tvPl") : null;
  const tvPlOpen = () => !!tvPl && !tvPl.hidden;
  function drawTvPlaylists(lists, focusId) {
    tvPl.innerHTML = `<div class="tvpl-box">
      <h1>${icon("playlist")}Add to playlist</h1>
      <div class="tvpl-song" dir="auto">${esc(song.title)}</div>
      <div class="tvpl-list">${lists.map((p) => {
        const on = p.songs.some((x) => x.id === song.id);
        return `<button class="tvpl-item" data-pl="${p.id}" aria-pressed="${on}"><span class="tvpl-check">${on ? "✓" : ""}</span>
          <span class="tvpl-name" dir="auto">${esc(p.name)}</span><span class="tvpl-n">${p.songs.length}</span></button>`;
      }).join("")}
        <button class="tvpl-item" data-pl-new><span class="tvpl-check">${icon("add")}</span><span class="tvpl-name">New playlist with this song</span></button>
      </div>
      <button class="tva-done" data-pl-done>Done</button></div>`;
    (tvPl.querySelector(`[data-pl="${focusId}"]`) || tvPl.querySelector(".tvpl-item"))?.focus();
  }
  async function openTvPlaylists() {
    clearTimeout(barTimer);
    tvPl.hidden = false;
    drawTvPlaylists(playlistsGet());
    const lists = await playlistsSync();  // the server's: changed on the phone a moment ago
    if (tvPlOpen()) drawTvPlaylists(lists, document.activeElement?.dataset?.pl);
  }
  function closeTvPlaylists() {
    tvPl.hidden = true; tvPl.innerHTML = "";
    showBar("[data-tv=playlist]");
  }
  if (TV) tvPl.onclick = (e) => {
    if (e.target.closest("[data-pl-done]")) { closeTvPlaylists(); return; }
    if (e.target.closest("[data-pl-new]")) {
      const p = playlistNew("", [songRef(song)]);
      toast(`Added to “${p.name}”. Rename it on your phone or computer.`, "ok");
      drawTvPlaylists(playlistsGet(), p.id);
      return;
    }
    const b = e.target.closest("[data-pl]");
    if (!b) return;
    const add = b.getAttribute("aria-pressed") !== "true";
    const p = playlistUpdate(b.dataset.pl, (x) => {
      x.songs = x.songs.filter((r) => r.id !== song.id);
      if (add) x.songs.push(songRef(song));
    });
    if (p) toast(add ? `Added to “${p.name}”.` : `Taken out of “${p.name}”.`, "ok");
    drawTvPlaylists(playlistsGet(), b.dataset.pl);
  };
  function tvPlaylistsKey(e) {
    const items = [...tvPl.querySelectorAll("button")], at = items.indexOf(document.activeElement);
    if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      e.preventDefault();
      items[Math.max(0, Math.min(items.length - 1, at + (e.key === "ArrowUp" ? -1 : 1)))]?.focus();
    } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") e.preventDefault();
    else if (e.key === "Escape") { e.preventDefault(); closeTvPlaylists(); }
    else if (e.key === "Enter" && at < 0) { e.preventDefault(); items[0]?.focus(); }
  }
  async function nextBackground() {
    try {
      const list = await api(`/api/backgrounds?song_id=${id}`);
      const at = list.choices.findIndex((c) => c.id === backdrop.now.id);
      list.now = list.choices[(at + 1) % list.choices.length].id;
      showBackground(list);
      clearTimeout(backTimer);
      backTimer = setTimeout(() => {
        backTimer = null;
        api(`/api/songs/${id}/background`, { method: "PUT", json: { background: list.now } })
          .catch((e) => report(e, "Could not save the background"));
      }, 600);
    } catch (e) { report(e, "Could not change the background"); }
  }
  if (TV) {
    bar.onclick = async (e) => {
      const b = e.target.closest("[data-tv]");
      if (!b) return;
      await tvActs[b.dataset.tv]();
      if (alive && !tvMini && !tvShare && !tvPlOpen() && !queue.open) showBar();
    };
    window.karaokeBack = () => {
      if (queue.open) { queue.close(); return true; }
      if (tvPlOpen()) { closeTvPlaylists(); return true; }
      if (upNext) { stopUpNext(); afterEnd(); return true; }
      if (barOpen() && player.playing) { hideBar(); return true; }
      location.hash = "#/"; return true;
    };
  } else {
    $("rew").onclick = acts.seekbackward;
    playBtn.onclick = toggle;
    $("ff").onclick = acts.seekforward;
    seekEl.oninput = () => seekTo((seekEl.value / 1000) * player.duration);
    $("keyMinus").onclick = () => nudgeKey(-1);
    $("keyPlus").onclick = () => nudgeKey(1);
    $("offMinus").onclick = () => nudgeOffset(-100);
    $("offPlus").onclick = () => nudgeOffset(100);
    headphones = headphonePanel(player, $("hp"), $("hpPanel"));
    saving = WEB ? null : exportPanel(id, $("ex"), $("exPanel"), () => ({ singer: vocalsNow() / 100, offset_ms: offsetMs }), () => backdrop.now.label);
    backgrounds = backgroundPanel(song, $("bg"), $("bgPanel"), showBackground, player);
    const canRecord = !PHONE_APP || typeof window.KaraokeTV?.startRecording === "function";
    recorder = !canRecord ? null : recordPanel(player, $("rec"), $("recPanel"), $("recBadge"), $("micMeter"), song, cfg, {
      play: () => (player.playing ? null : toggle()), pause: () => (player.playing ? toggle() : null), seek: seekTo,
      lines: () => lines.filter((l) => l.words.length).map((l) => [l.words[0].start + offsetMs / 1000, l.words.at(-1).end + offsetMs / 1000]) });
    const fsPanel = $("fsPanel");
    fsHelp = fsEnabled() ? null : { isOpen: () => !fsPanel.hidden, hide: () => { fsPanel.hidden = true; },
      toggle: () => { fsPanel.hidden = !fsPanel.hidden; } };
    const open = { hp: headphones, bg: backgrounds, ...(saving && { ex: saving }), ...(recorder && { rec: recorder }),
      ...(fsHelp && { fs: fsHelp }) };
    for (const b in open) $(b).addEventListener("click", () => { for (const o in open) if (o !== b) open[o].hide(); });  // one at a time
    $("fs").onclick = toggleFullScreen;
    $("auto").onclick = toggleAuto;
    $("queue").onclick = openQueue;
    if (!WEB) {
      $("playTV").onclick = () => leavePlayer("tv");
      $("deleteSong").onclick = () => leavePlayer("delete");
    }
    bindBack = () => {
      window.karaokeBack = () => {
        if (queue?.open) { queue.close(); return true; }
        if (panels().length) { panels().forEach((p) => p.hide()); return true; }
        if (!canLeave()) return true;
        location.hash = lastBrowseHash || "#/";
        return true;
      };
    };
    if (!minimized) bindBack();
    $("plAdd").onclick = () => addToPlaylist(song);
    showFullScreen();
    document.addEventListener("fullscreenchange", showFullScreen);
    document.addEventListener("webkitfullscreenchange", showFullScreen);
    let touch = false, at = "";
    stage.onpointerdown = (e) => { touch = e.pointerType === "touch"; };
    // Give the keyboard back to the player after a button or slider was used with the mouse.
    stage.onpointerup = () => { if (document.activeElement?.matches("button, input[type=range]")) document.activeElement.blur(); };
    stage.onpointermove = (e) => {
      const now = `${e.screenX},${e.screenY}`;  // browsers also send moves when only the page changed
      if (e.pointerType !== "touch" && now !== at) { at = now; wake(); }
    };
    // Click: play or pause. Double-click: full screen, so a click waits for a second one.
    // Touch: a tap shows or hides the bars.
    stage.onclick = (e) => {
      if (e.target.closest(".mic-meter")) return;
      if (onBars(e.target) || !e.target.isConnected) { wake(); return; }  // not connected: a redrawn panel
      if (panels().length) { panels().forEach((p) => p.hide()); return; }
      if (touch) {
        if (stage.classList.contains("idle")) wake(); else if (player.playing) stage.classList.add("idle");
        return;
      }
      clearTimeout(clickTimer);
      if (e.detail === 1) clickTimer = setTimeout(toggle, DOUBLE_CLICK_MS);
    };
    stage.ondblclick = (e) => { if (!touch && !onBars(e.target)) toggleFullScreen(); };
  }
  onKey = (e) => {
    if (tvShare || (tvMini && !e.key.startsWith("Media"))) return;
    if (TV && (e.key === "MediaTrackNext" || e.key === "MediaTrackPrevious")) {
      e.preventDefault();
      if (!e.repeat) skipTrack(e.key === "MediaTrackNext" ? 1 : -1);
      return;
    }
    if (queue.open) {
      if (moveQueue && e.key.startsWith("Arrow")) { e.preventDefault(); moveQueue(e.key); }
      else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
        e.preventDefault();
        const list = queue.querySelector(".queue-list");
        list.scrollBy(0, (e.key === "ArrowUp" ? -1 : 1) * list.clientHeight * .8);
      } else if (e.key === "Escape") { e.preventDefault(); queue.close(); }
      return;
    }
    if (e.target.closest?.(".mic-meter") && (e.code === "Space" || e.key === "Enter")) return;
    if (upNext && !tvPlOpen()) {  // "Next song": its buttons take the keys; OK or Enter presses the one in focus
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        const bs = [...upNext.el.querySelectorAll("button")];
        bs[(bs.indexOf(document.activeElement) + 1) % bs.length].focus();
      } else if (e.key === "Escape") { stopUpNext(); afterEnd(); }
      return;
    }
    const slider = e.target.matches?.("input[type=range]");  // TV app sends media keys to document
    if (!slider && e.target.matches?.("input, textarea, select")) return;
    if (e.key === "MediaPlayPause" || e.key === "MediaPlay" || e.key === "MediaPause") { e.preventDefault(); toggle(); return; }
    if (e.key === "MediaFastForward") { seekTo(player.time + 10); return; }
    if (e.key === "MediaRewind") { seekTo(player.time - 10); return; }
    if (TV) {
      if (tvPlOpen()) { tvPlaylistsKey(e); return; }
      if (e.key === "Enter" && talking?.el.contains(document.activeElement)) { e.preventDefault(); document.activeElement.click(); return; }
      if (barOpen()) {  // controls open: D-pad moves between them, OK presses the focused one
        if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); spatialMove(DPAD[e.key], ".tvb", bar); showBar(); }
        else if (e.key === "ArrowDown") { e.preventDefault(); hideBar(); }
        else if (e.key === "ArrowUp") { e.preventDefault(); showBar(); }
        else if (e.key === "Enter" && !bar.contains(document.activeElement)) { e.preventDefault(); showBar(); }
        return;
      }
      if (e.key === "Enter") { e.preventDefault(); toggle(); showBar(); return; }
      if (e.key === "ArrowUp" || e.key === "ArrowDown") { e.preventDefault(); showBar(); return; }
      if (e.key === "ArrowRight") { e.preventDefault(); seekTo(player.time + 10); return; }
      if (e.key === "ArrowLeft") { e.preventDefault(); seekTo(player.time - 10); return; }
      return;
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return;  // the browser's own shortcuts
    wake();
    if (e.code === "Space") { e.preventDefault(); if (!recorder?.togglePreview()) toggle(); }
    if (e.code === "KeyF" && !e.repeat) toggleFullScreen();
    if (e.code === "KeyR" && !e.repeat) recorder?.toggle();
    if (slider) return;  // the arrow keys move it
    if (e.code === "ArrowRight") seekTo(player.time + 5);
    if (e.code === "ArrowLeft") seekTo(player.time - 5);
  };
  if (TV) {
    document.addEventListener("keydown", onKey);
    const prevCleanup = cleanup;
    cleanup = () => { document.removeEventListener("keydown", onKey); prevCleanup(); };
  } else if (!minimized) {
    setKeyActive(true);
  }
  const skipped = singStart();
  // On a cold vocal start the first word must already be at full volume.
  const vocalAt = lines.find((line) => line.words.length)?.words[0].start;
  player.fadeIn = radioOn() && vocalAt != null
    ? Math.max(0, Math.min(cfg.fade_in_seconds, vocalAt + offsetMs / 1000 - skipped))
    : cfg.fade_in_seconds;
  if (skipped) seekTo(skipped);  // quietly: Settings → Display → Skip the music before the singing
  if (TV) {  // on the TV, picking a song means "sing it now"
    await toggle();
    if (alive && tvContinueBrowsing === id) browseTv();
    else if (alive) showBar();
    tvContinueBrowsing = null;
  }

  // remote control (phone); not on the web, where no phone can reach this screen
  function sendState(force = false, closed = false) {
    if (WEB) return;
    const st = closed ? { action: "state", song_id: null } : {
      action: "state", song_id: id, title: song.title, playing: sounding(),
      t: player.time, duration: player.duration, vocals: player.gainV.gain.value, offset_ms: offsetMs,
    };
    fetch("/api/remote", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(st) })
      .catch((e) => { if (force) console.warn("[karaoke] remote state not sent", e); });
  }
  if (!WEB) {
    stateTimer = setInterval(() => sendState(), 1500);
    es = new EventSource(remoteEventsUrl());
    es.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.action === "toggle") toggle();
      else if (m.action === "seek_rel") seekTo(player.time + m.by);
      else if (m.action === "restart") startOver();
      else if (m.action === "vocals") setVocals(m.value);
      else if (m.action === "offset") nudgeOffset(m.by);
      else if (m.action === "background") followBackground();
      else if (m.action === "play_song") receiveSong(m, id, () => {
        stopUpNext(); queue.close();
        if (!player.playing) toggle();
      });
    };
  }
  if (!TV && (playNow === id || startMin)) toggle();
  playNow = null;
}

// Where a song starts: with skip_intro, `before` seconds before its first word is sung (on the
// song's clock, which Sync moves the lyrics on); else, or if that is in the first seconds, 0.
function introSkip(lines, offsetMs, skip, before) {
  const first = lines.find((l) => l.words.length)?.words[0].start;
  if (!skip || first == null) return 0;
  const at = first + offsetMs / 1000 - before;
  return at > 0 ? at : 0;
}

function localStorageGet(k, dflt) { try { return localStorage.getItem(`karaoke.${k}`) ?? dflt; } catch { return dflt; } }
function localStorageSet(k, v) { try { localStorage.setItem(`karaoke.${k}`, v); } catch {} }

// ---------- lyrics editor ----------
// What the word check (server: correct.py) did for this song: where the real lyrics came
// from and every place it fixed, or why it didn't.
function wordCheckCard(song) {
  const step = (song.steps || []).find((s) => s.name === "correct");
  const d = step?.detail || {}, ref = song.reference;
  if (ref && d.changes) {
    const song_ = [ref.artist, ref.title].filter(Boolean).join(" – ");
    const from = ref.provider === "agent" && ref.model ? `an agent (${ref.model})` : d.from;
    return `<div class="card wordcheck">
      <div>✓ Words checked with lyrics from ${ref.provider === "web" && /^https:/.test(ref.url) ? `<a href="${esc(ref.url)}" target="_blank" rel="noopener noreferrer">${esc(from)}</a>` : `<b>${esc(from)}</b>`}${ref.provider === "lrclib" && song_ ? ` (<span dir="auto">${esc(song_)}</span>)` : ""}
        · ${Math.round(d.match * 100)}% match · ${d.changes.length} ${d.changes.length === 1 ? "place" : "places"} fixed</div>
      ${d.changes.length ? `<details><summary>Show what changed</summary><table class="changes">
        <tr><th>At</th><th>The AI heard</th><th>The lyrics say</th></tr>
        ${d.changes.map((c) => `<tr><td>${c.at == null ? "" : fmt(c.at)}</td><td dir="auto">${esc(c.heard) || "<span class='muted'>(missed)</span>"}</td><td dir="auto">${esc(c.fixed) || "<span class='muted'>(removed)</span>"}</td></tr>`).join("")}
      </table></details>` : ""}
      <div class="row"><button id="online">Look online again</button>
        <span class="muted small">To undo, choose <b>Use</b> next to an earlier version under History.</span></div></div>`;
  }
  const why = step?.status === "done" ? "The lyrics were changed after their words were checked."
    : step?.detail?.reason || "The words are as the AI heard them.";
  return `<div class="card wordcheck"><div>${esc(why)} ${step?.detail?.fallback ? "If you have the lyrics, paste them below and press <b>Fix words from this text</b>." : ""}</div>
    <div class="row"><button id="online">Find the real lyrics online and fix the words</button></div></div>`;
}

async function viewEditor(id) {
  const song = await api(`/api/songs/${id}`);
  const text = song.lyrics ? song.lyrics.data.lines.map((l) => l.words.map((w) => w.text).join(" ")).join("\n") : "";
  $app.innerHTML = `<div class="editor">
    <div class="row"><a class="btn" href="#/">←</a><h1 dir="auto" style="margin:0" id="songTitle">${esc(song.title)}</h1></div>
    <form class="info-form" id="info"><label for="infoTitle">Title</label>
      <input id="infoTitle" dir="auto" required value="${esc(song.title)}">
      <label for="infoSinger">Singer</label>
      <input id="infoSinger" dir="auto" value="${esc(song.artist || "")}" placeholder="Not known">
      <button id="infoSave" hidden>Save</button></form>
    <div class="singer-pic" id="singerPic"></div>
    ${song.suggested_info ? `<div class="muted small" id="infoHint">${esc(song.suggested_info.source)} lists this song as <b dir="auto">${esc(song.suggested_info.title)}</b> by <b dir="auto">${esc(song.suggested_info.artist)}</b>. <button id="infoUse">Use these</button></div>` : ""}
    <p class="muted small">Fix any wrong words below: one lyric line per line. When you save, the words are re-timed against the singer's voice automatically.
    You can also paste the song's lyrics from a website, then choose <b>Fix words from this text</b>: only misheard words change, and repeated parts can be missing from what you paste.</p>
    ${song.notices.map((n) => `<div class="notice" dir="auto">${esc(n)}</div>`).join("")}
    ${song.lyrics ? `<div class="muted small">Current: ${esc(provenance(song.lyrics))}</div>` : `<div class="notice">No lyrics yet.</div>`}
    <div class="row lang-row"><label for="lang">Sung in</label>
      <select id="lang"><option value="">${song.language ? "Find out again" : "Not known yet"}</option>${Object.entries(song.languages).map(([c, n]) => `<option value="${c}" ${c === song.language ? "selected" : ""}>${esc(n)}</option>`).join("")}</select>
      <span class="muted small">${esc({ ai: "Recognized by listening.", human: "Chosen by you.", agent: "Chosen by an agent.", setting: "Chosen for all songs in Settings.", lyrics: "Recognized from the lyrics." }[song.language_source] || "")} Choosing another language writes the words down again.</span></div>
    ${song.lyrics ? wordCheckCard(song) : ""}
    <textarea id="txt" spellcheck="false" dir="auto">${esc(text)}</textarea>
    <div class="row" style="margin-top:10px">
      <button class="primary" id="save" title="Use exactly this text">Save &amp; re-time</button>
      ${song.lyrics ? `<button id="fix" title="Keep what was sung; use this text only to correct misheard words">Fix words from this text</button>` : ""}
      <a class="btn" href="/api/songs/${id}/lyrics.lrc" download>Export .lrc</a>
      <span class="spacer"></span>
      ${song.status === "ready" ? `<a class="btn" href="#/play/${id}">▶ Sing</a>` : ""}
    </div>
    <h2>History</h2>
    <table class="history"><tr><th>Ver</th><th>From</th><th>Model</th><th>Note</th><th>When</th><th></th></tr>
    ${song.lyrics_history.map((h) => `<tr><td>${h.version}</td><td>${esc(h.source)}</td><td>${esc(h.model || "")}</td>
      <td>${esc(h.note || "")}</td><td>${new Date(h.created_at * 1000).toLocaleString()}</td>
      <td>${h.version === song.lyrics_version ? "current" : `<button data-version="${h.version}">Use</button>`}</td></tr>`).join("")}
    </table></div>`;
  const $txt = document.getElementById("txt");
  const start = async (path, json, done, failed) => {
    try {
      await api(`/api/songs/${id}/${path}`, { json });
      toast(done, "ok");
      location.hash = "#/";
    } catch (e) {
      if (e.status === 409 && json.expected_version) toast("These lyrics were changed elsewhere. Reload the page to see the latest version.", "err");
      else report(e, failed);
    }
  };
  // Title and singer, as listed and filtered by. Save appears once something changed.
  const info = document.getElementById("info"), infoSave = document.getElementById("infoSave");
  const infoTitle = document.getElementById("infoTitle"), infoSinger = document.getElementById("infoSinger");
  info.oninput = () => { infoSave.hidden = infoTitle.value === song.title && infoSinger.value === (song.artist || ""); };
  info.onsubmit = async (ev) => {
    ev.preventDefault();
    try {
      const saved = await api(`/api/songs/${id}/info`, { method: "PUT", json: { title: infoTitle.value, artist: infoSinger.value } });
      Object.assign(song, { title: saved.title, artist: saved.artist });
      infoTitle.value = saved.title; infoSinger.value = saved.artist || "";
      document.getElementById("songTitle").textContent = saved.title;
      infoSave.hidden = true;
      song.singer = (await api(`/api/songs/${id}`)).singer;  // another singer: their picture
      drawSinger();
      document.getElementById("infoHint")?.remove();
      toast("Saved", "ok");
    } catch (e) { report(e, "Could not save the title and singer"); }
  };
  // The singer's picture (shown for songs with none of their own, and in the singer filter).
  const singerBox = document.getElementById("singerPic");
  const drawSinger = () => {
    const x = song.singer;
    singerBox.hidden = !x || WEB;
    if (singerBox.hidden) return;
    const from = x.source === "own" ? "Your own picture."
      : x.source ? `From ${x.page && /^https:/.test(x.page) ? `<a href="${esc(x.page)}" target="_blank" rel="noopener noreferrer">${x.source === "wikipedia" ? "Wikipedia" : "Deezer"}</a>` : esc(x.source)}${x.free ? "" : " (not put on the web player unless allowed in Settings)"}.`
      : x.refused ? "Removed: it wasn't this singer."
      : x.looked_up ? "No picture was found." : "Not looked for yet.";
    singerBox.innerHTML = `<span class="artist-av" style="${artStyle({ id: x.key, title: x.name })}">${esc((x.name.trim()[0] || "♪").toUpperCase())}${singerImg(x.picture)}</span>
      <div><div class="muted small"><b dir="auto">${esc(x.name)}</b>'s picture, for songs with none of their own. ${from}</div>
      <div class="row">${x.picture && x.source !== "own" ? `<button data-sp="wrong">Not this singer</button>` : ""}
        <label class="btn">Choose a picture…<input type="file" accept="image/*" data-sp="file" hidden></label>
        ${!x.looked_up ? `<button data-sp="find">Look online now</button>` : x.refused || x.source === "own" || !x.picture ? `<button data-sp="find">Look online again</button>` : ""}</div></div>`;
  };
  const singerUrl = (end) => `/api/singers/${encodeURIComponent(song.singer.key)}/picture${end}?name=${encodeURIComponent(song.singer.name)}`;
  const singerDone = (r) => { song.singer = r; drawSinger(); };
  singerBox.onclick = async (e) => {
    const b = e.target.closest("button[data-sp]");
    if (!b) return;
    b.disabled = true;
    try {
      if (b.dataset.sp === "wrong") singerDone(await api(singerUrl(""), { method: "DELETE" }));
      else {
        b.textContent = "Looking…";
        const r = await api(singerUrl("/find"), { method: "POST" });
        singerDone(r);
        toast(r.picture ? "Found a picture" : "No picture was found", r.picture ? "ok" : "");
      }
    } catch (err) { b.disabled = false; report(err, "Could not change the singer's picture"); }
  };
  singerBox.onchange = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const form = new FormData();
      form.append("file", file);
      singerDone(await api(singerUrl(""), { method: "PUT", body: form }));
    } catch (err) { report(err, "Could not use this picture"); }
  };
  drawSinger();
  document.getElementById("infoUse")?.addEventListener("click", () => {
    infoTitle.value = song.suggested_info.title; infoSinger.value = song.suggested_info.artist;
    info.requestSubmit();
  });
  document.getElementById("lang").onchange = async (ev) => {
    const name = ev.target.selectedOptions[0].textContent, code = ev.target.value || null;
    if (song.lyrics && !confirm(`${code ? `Write the words down again in ${name}?` : "Find out the language again and write the words down again?"} The lyrics you have now stay in the history below.`)) { ev.target.value = song.language || ""; return; }
    try {
      await api(`/api/songs/${id}/language`, { method: "PUT", json: { language: code } });
      toast("Writing the words down again…", "ok");
      location.hash = "#/";
    } catch (e) { ev.target.value = song.language || ""; report(e, "Could not change the language"); }
  };
  document.getElementById("online")?.addEventListener("click", () =>
    start("check-words", {}, "Looking for the real lyrics…", "Could not check the words"));
  document.getElementById("fix")?.addEventListener("click", () => {
    if ($txt.value.trim() === text.trim()) {
      toast("Paste the song's lyrics over the text first, then press Fix words from this text.", "err");
      return;
    }
    start("check-words", { text: $txt.value, source: "human" }, "Fixing the words…", "Could not fix the words");
  });
  document.querySelector("table.history").onclick = (ev) => {
    const b = ev.target.closest("button[data-version]");
    if (b) start("lyrics/restore", { version: Number(b.dataset.version), expected_version: song.lyrics_version },
      `Using version ${b.dataset.version} again`, "Could not use that version");
  };
  document.getElementById("save").onclick = async () => {
    const body = { text: $txt.value, source: "human", expected_version: song.lyrics_version };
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

// Only the home server can authorize a phone. Keep recordings out of the public catalog.
async function phoneInbox(box) {
  if (!box || WEB || !PHONE_APP) return;
  const root = "/api/radio/inbox";
  let previous, timer;
  async function check() {
    clearTimeout(timer);
    if (!box.isConnected) return;
    try {
      const state = await api(root + "/mobile");
      if (!box.isConnected) return;
      if (!state.enabled && !state.paired) { box.replaceChildren(); return; }
      if (!state.paired) {
        box.innerHTML = `<details class="voice-pair"><summary>Connect voice inbox</summary>
          <form><label>Code from the Mac · Settings → Radio → Voice inbox
            <input type="text" inputmode="numeric" pattern="[0-9]{8}" maxlength="8" autocomplete="off" required></label>
            <button type="submit">Connect</button></form></details>`;
        box.querySelector("form").onsubmit = async e => {
          e.preventDefault();
          const form = e.currentTarget, input = form.querySelector("input"), button = form.querySelector("button");
          const code = input.value;
          input.value = "";
          button.disabled = true;
          try {
            await api(root + "/pair", { json: { code }, headers: { "X-Radio-Studio": "1" } });
            await check();
          } catch (err) { report(err, "Could not pair this phone. Get a new code on the Mac."); }
          finally { button.disabled = false; }
        };
        return;
      }
      if (!box.querySelector("[data-voice-count]")) {
        box.innerHTML = `<details class="voice-review"><summary data-voice-count></summary><div data-review></div></details>`;
        const panel = box.querySelector("details"), inbox = box.querySelector("[data-review]");
        panel.ontoggle = () => {
          if (panel.open) voiceInbox(inbox, setCount);
          else inbox.replaceChildren();
        };
      }
      setCount(state.pending);
      timer = setTimeout(check, state.poll * 1000);
    } catch (e) {
      report(e, "Could not check listener messages");
      box.innerHTML = '<button type="button">Retry voice inbox</button>';
      box.querySelector("button").onclick = check;
    }
  }
  function setCount(count) {
    const summary = box.querySelector("[data-voice-count]");
    if (!summary) return;
    summary.textContent = count ? `Voice messages (${count})` : "Voice inbox";
    summary.parentElement.classList.toggle("waiting", count > 0);
    if (previous !== undefined && count > previous && summary.parentElement.open) {
      toast("New listener message. Tap Refresh to review.", "ok");
    }
    previous = count;
  }
  await check();
}

async function voiceInbox(box, mobileCount = null) {
  const path = "/api/radio/inbox";
  const studio = { "X-Radio-Studio": "1" };
  try {
    const { notes, errors, contact, paired } = await api(path);
    if (!box.isConnected) return;
    const pending = notes.filter(n => n.status === "pending" || n.status === "producer").length;
    mobileCount?.(pending);
    box.innerHTML = `<div class="card ai-card voice-inbox">
      <div class="row"><strong>${mobileCount ? "Review" : "Voice inbox"} · ${pending} waiting</strong>
      <button type="button" data-refresh>Refresh</button></div>
      ${errors.map(e => `<div class="notice err">${esc(e)}</div>`).join("")}
      ${mobileCount ? "" : `<div class="row">
        <button type="button" data-code>${paired ? "Replace phone" : "Pair phone"}</button>
        ${paired ? '<button type="button" data-revoke>Disconnect phone</button>' : ""}</div>
        <output data-pair-code hidden></output>
        ${contact ? `<a href="${esc(contact.url)}" target="_blank" rel="noopener">${esc(contact.url)}</a>` : ""}
        <details><summary>Telegram bot</summary><input type="password" autocomplete="off" aria-label="BotFather token" placeholder="Dedicated BotFather token">
        <button type="button" data-connect>Connect</button></details>`}
      ${notes.length ? `<input type="search" aria-label="Search voice notes" placeholder="Search by number or date"><button type="button" data-all>Show all</button>` : ""}
      <div data-notes></div></div>`;
    const reload = () => voiceInbox(box, mobileCount);
    const action = async (route, json) => {
      try { await api(path + route, { json, headers: studio }); await reload(); }
      catch (e) { report(e, "Could not update the voice inbox"); }
    };
    box.querySelector("[data-refresh]").onclick = reload;
    if (!mobileCount) {
      box.querySelector("[data-code]").onclick = async () => {
        const output = box.querySelector("[data-pair-code]");
        output.hidden = true;
        try {
          const { code, minutes } = await api(path + "/code", { json: {}, headers: studio });
          output.textContent = `Library → Connect voice inbox · ${code} · ${minutes} min`;
          output.hidden = false;
          setTimeout(() => { if (output.textContent.includes(code)) output.replaceChildren(); }, minutes * 60000);
        } catch (e) { report(e, "Could not create a pairing code"); }
      };
      const revoke = box.querySelector("[data-revoke]");
      if (revoke) revoke.onclick = () => action("/unpair", {});
      box.querySelector("[data-connect]").onclick = () => {
        const input = box.querySelector("input[type=password]");
        const token = input.value.trim();
        input.value = "";
        action("/connect", { token });
      };
    }
    if (!notes.length) return;
    const list = box.querySelector("[data-notes]"), all = box.querySelector("[data-all]");
    const search = box.querySelector("input[type=search]");
    let showAll = false;
    function display() {
      all.textContent = showAll ? "Waiting only" : "Show all";
      for (const card of list.children) {
        const query = search.value.toLowerCase().trim();
        card.hidden = (!showAll && card.dataset.approved === "true") ||
          (query && !matchesVoice(card.dataset.label, query));
      }
    }
    for (const n of notes) {
      const approved = n.status === "approved", canApprove = n.status === "pending";
      const card = document.createElement("article");
      const label = `#${n.id} · ${new Date(n.received * 1000).toLocaleString()}${n.status === "producer" ? " · Producer only" : ""}`;
      card.dataset.approved = String(approved);
      card.dataset.label = label.toLowerCase();
      card.innerHTML = `<div>${esc(label)} · ${Math.ceil(n.duration)}s ${approved ? n.ready ? "· Approved · Smart Voices · " + esc(n.model) : "· Preparing" : ""}</div>
        <audio controls preload="none" src="${path}/${n.id}"></audio><div class="row">
        ${canApprove ? '<button type="button" data-approve disabled>Approve for broadcast</button>' : ""}
        <button type="button" data-reject>${approved ? "Withdraw" : canApprove ? "Reject" : "Delete"}</button></div>`;
      card.querySelector("audio").onerror = () => {
        console.error("[radio] voice preview unavailable", { note: n.id });
        toast("Preview unavailable. Refresh the inbox or reconnect this phone.", "err");
      };
      if (canApprove) {
        const approve = card.querySelector("[data-approve]");
        card.querySelector("audio").onended = () => { approve.disabled = false; };
        approve.onclick = () => action(`/${n.id}/approve`, {});
      }
      card.querySelector("[data-reject]").onclick = () => action(`/${n.id}/reject`, {});
      list.append(card);
    }
    search.oninput = display;
    all.onclick = () => { showAll = !showAll; display(); };
    display();
  } catch (e) { report(e, "Could not load voice notes"); }
}
function matchesVoice(text, query) {
  if (text.includes(query)) return true;
  for (let i = 0; i < query.length; i++) {
    const a = query.slice(0, i), b = query.slice(i + 1);
    if (query.length > 1 && text.includes(a + b)) return true;
    if (b && text.includes(a + b[0] + query[i] + b.slice(1))) return true;
    for (let j = 0; j < text.length; j++) {
      if (text.startsWith(a, j) && (text.startsWith(b, j + i + 1) || text.startsWith(query.slice(i), j + i + 1))) return true;
    }
  }
  return false;
}

// ---------- settings ----------
function matchingSettings(items, query) {
  const terms = wordsOf(query);
  const literal = (words, term) => words.some(word => word.includes(term));
  const exact = items.filter(({ words }) => terms.every(term => literal(words, term)));
  // Don't let an approximate match like "new" bury the actual "News" settings.
  if (exact.length) return new Set(exact);
  const matches = new Set();
  let fewest = Infinity;
  for (const item of items) {
    const missing = terms.filter(term => !literal(item.words, term));
    if (missing.length > fewest || !missing.every(term => term.length > 1 &&
      item.words.some(word => matchesVoice(word, term)))) continue;
    if (missing.length < fewest) matches.clear();
    fewest = missing.length;
    matches.add(item);
  }
  return matches;
}

function settingsFilter(form, schema, input) {
  const labels = new Map(schema.map(f => [f.key, [f.group, f.key, f.label, f.help,
    ...(f.choices || [])].join(" ")]));
  const groups = [...form.querySelectorAll("[data-settings-group]")].map(section => {
    const items = [...section.querySelectorAll(".field, [data-settings-card]")].map(item => ({
      item, words: wordsOf(item.dataset.settingsCard || labels.get(item.dataset.field)),
    }));
    return { section, items };
  });
  const all = groups.flatMap(group => group.items);
  const none = document.getElementById("noSettings");
  function filter() {
    const matches = matchingSettings(all, input.value);
    for (const { section, items } of groups) {
      for (const entry of items) entry.item.hidden = !matches.has(entry);
      section.hidden = !items.some(entry => matches.has(entry));
    }
    none.hidden = matches.size > 0;
    form.querySelector("[type=submit]").hidden = ![...matches].some(({ item }) => item.dataset.field);
  }
  input.oninput = filter;
  filter();
}

async function viewSettings(query = "") {
  const [{ values, schema, warnings }, backs] = await Promise.all([getSettings(true), api("/api/backgrounds")]);
  const groups = [...new Set(schema.map((f) => f.group))];
  const input = (f) => {
    const v = values[f.key];
    if (f.kind === "bool") return `<input type="checkbox" id="f_${f.key}" ${v ? "checked" : ""}>`;
    if (f.kind === "choice") return `<select id="f_${f.key}">${f.choices.map((c) => `<option ${c === v ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>`;
    if (f.kind === "choices") {
      const on = v.split(", ");
      return `<div class="choices" id="f_${f.key}" role="group" aria-label="${esc(f.label)}">${f.choices.map((c) => `<label><input type="checkbox" value="${esc(c)}" ${on.includes(c) ? "checked" : ""}> ${esc(c)}</label>`).join("")}</div>`;
    }
    if (f.kind === "background") return `<select id="f_${f.key}">${backs.choices.map((c) => `<option value="${esc(c.id)}" ${c.id === v ? "selected" : ""}>${esc(c.label)}</option>`).join("")}</select>`;
    if (f.kind === "text") return `<textarea id="f_${f.key}" rows="2" dir="auto">${esc(v)}</textarea>`;
    const num = f.kind === "int" || f.kind === "float";
    return `<input id="f_${f.key}" ${num ? `type="number" step="${f.kind === "int" ? 1 : "any"}"` : 'type="text" dir="auto"'}
      ${f.min != null ? `min="${f.min}"` : ""} ${f.max != null ? `max="${f.max}"` : ""} value="${esc(v)}">`;
  };
  $app.innerHTML = `<h1>Settings</h1>
    <div class="finder">${icon("search", "find-ic")}<input id="settingsFind" type="search" placeholder="Search settings…" aria-label="Search settings" autocomplete="off"></div>
    <p class="muted" id="noSettings" hidden>No matching settings</p>
    ${warnings.map((w) => `<div class="notice">${esc(w)}</div>`).join("")}
    <form id="form">${groups.map((g) => `<section data-settings-group><h2>${esc(g)}</h2>` + (g === "AI components" ? `<div id="aiBox" data-settings-card="AI components models download"></div>` : g === "Web player" ? `<div id="webBox" data-settings-card="Web player publish"></div>` : g === "Radio" ? `<div id="radioBox" data-settings-card="Radio presenter news Georgia اخبار رادیو"></div>` : "") + schema.filter((f) => f.group === g).map((f) => f.kind === "car_layout" ?
      `<div id="carLayout" data-settings-card="Android Auto car home layout quick play radio DJ Mix surprise shuffle singer categories daily picks drag drop order اندروید اتو ماشین چیدمان رادیو"></div>` : `
      <div class="field" data-field="${f.key}"><label for="f_${f.key}">${esc(f.label)}</label>${input(f)}
      <div class="help">${esc(f.help)} <span class="muted">Default: ${esc(String(f.default))}</span></div>
      <div class="ferr" id="e_${f.key}"></div></div>`).join("") + "</section>").join("")}
    <div class="row" style="margin:16px 0"><button class="primary" type="submit">Save settings</button></div></form>`;
  const resume = document.getElementById("f_car_resume_radio");
  if (resume) resume.onchange = async () => {
    const checked = resume.checked;
    resume.disabled = true;
    try {
      const result = await api("/api/settings", { method: "PUT", json: { car_resume_radio: checked }, keepalive: true });
      if (result.values?.car_resume_radio !== checked) throw new Error("Radio setting was not saved.");
      settingsCache = null;
      toast("Radio setting saved", "ok");
    } catch (e) {
      resume.checked = !checked;
      report(e, "Could not save radio resumption. Try again.");
    } finally { resume.disabled = false; }
  };
  const layout = schema.find(f => f.kind === "car_layout");
  const closeLayout = layout && mountCarLayout(document.getElementById("carLayout"), layout, values, {
    icon, esc, report,
    async save(order) {
      const result = await api("/api/settings", { method: "PUT", json: { [layout.key]: order }, keepalive: true });
      if (result.values?.[layout.key] !== order) throw new Error("Could not verify the saved layout.");
      settingsCache = null;
    },
  });
  const aiBox = document.getElementById("aiBox");
  let aiTimer = null, alive = true;
  async function aiRefresh() {
    try {
      const rt = await api("/api/runtime");
      if (aiBox) aiBox.innerHTML = aiCard(rt, { always: true });
      if (alive) aiTimer = setTimeout(aiRefresh, rt.state === "installing" ? 1500 : 15000);
    } catch (e) {
      report(e, "Could not check the AI components");
      if (alive) aiTimer = setTimeout(aiRefresh, 10000);
    }
  }
  if (aiBox) {
    aiBox.onclick = (ev) => { ev.preventDefault(); aiAction(ev, () => { clearTimeout(aiTimer); aiRefresh(); }); };
    aiRefresh();
  }
  const webBox = document.getElementById("webBox");
  let webTimer = null;
  async function webRefresh() {
    try {
      webBox.innerHTML = webCard(await api("/api/web"));
      if (alive && webBox.querySelector("[data-busy]")) webTimer = setTimeout(webRefresh, 1000);
    } catch (e) { report(e, "Could not check the web player"); }
  }
  if (webBox) {
    webBox.onclick = async (ev) => {
      if (!ev.target.closest("[data-web=publish]")) return;
      ev.preventDefault();
      try { await api("/api/web/publish", { json: {} }); } catch (e) { report(e, "Could not publish"); }
      clearTimeout(webTimer); webRefresh();
    };
    webRefresh();
  }
  const radioBox = document.getElementById("radioBox");
  if (radioBox && ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname)) {
    const studio = document.createElement("div");
    studio.id = "studio";
    studio.dataset.settingsCard = "Radio voice inbox listener messages approval Telegram pair phone پیام صوتی شنونده رادیو";
    radioBox.after(studio);
    voiceInbox(studio);
  }
  const find = document.getElementById("settingsFind");
  find.value = new URLSearchParams(query).get("find") || "";
  settingsFilter(document.getElementById("form"), schema, find);
  let radioPoll = null;
  async function radioRefresh() {
    try {
      const p = await api("/api/radio/presenter");
      if (!alive) return;
      const speaking = p.state === "speaking";
      radioPoll = setTimeout(radioRefresh, speaking ? 2000 : 10000);
      if (radioBox.querySelector("[data-news-review][open]")) return;
      radioBox.innerHTML = p.state === "error" ? `<div class="notice err ai-card">The presenter can't speak: ${esc(p.error)} ${p.done} of ${p.total} sentences are ready.</div>`
        : speaking ? `<div class="card ai-card"><strong>${p.updating ? "Updating Persian pronunciations…" : "Speaking the presenter's sentences…"}</strong><div class="ai-bar"><i style="width:${Math.round(p.done / p.total * 100)}%"></i></div><div class="muted small">${p.done} of ${p.total}</div></div>`
        : p.state === "ready" ? `<div class="card ai-card"><strong>The presenter is ready.</strong> <span class="muted small">${p.done} sentences${p.model ? " · " + esc(p.model) : ""}</span>${p.echo_warning ? `<div class="notice err">Dorna echo unavailable for an unmatched voice. Using the original recording. Check the Persian voice and match setting.</div>` : ""}${p.retakes ? `<div class="notice">${p.retakes} Ravi recordings needed shorter takes or alternate punctuation.</div>` : ""}${p.skipped ? `<div class="notice err">${p.skipped} sentences skipped. Check Smart Voices.</div>` : ""}</div>` : "";
      if (p.news) {
        const a = p.news;
        const description = { scheduled: "Scheduled", checking: "Checking sources…", speaking: "Recording…",
          ready: "Ready", empty: "No new eligible stories. Regular music break.", short: "Too little verified material. Regular music break.",
          unverified: "Unverified audio withheld. Regular music break.",
          error: a.issue || "News unavailable. Check Smart Voices. Retrying automatically." }[a.state];
        const time = new Date(a.start * 1000).toLocaleString([], { timeZone: "America/New_York", dateStyle: "short", timeStyle: "short" });
        radioBox.insertAdjacentHTML("beforeend", `<div class="card ai-card"><strong>Georgia news · ${esc(time)} ET</strong>
          <div>${esc(description)} ${a.seconds ? " · " + a.seconds + "s" : ""}${a.model ? " · Smart Voices · " + esc(a.model) : ""}</div>
          ${a.checks?.length ? `<div class="muted small">${a.checks.length} checked · ${a.checks.filter(c => c.cached).length} reused · ${esc(a.recognition)}</div>` : ""}
          ${a.withheld && !a.review ? `<div class="notice">${a.withheld} withheld · Review on the radio computer or a paired phone</div>` : ""}
          ${a.review?.length ? `<details class="notice" data-news-review>
            <summary>Radio quality review · ${a.review.length} withheld${a.review_start ? " · " + esc(new Date(a.review_start * 1000).toLocaleString()) : ""}</summary>
            ${a.review.map(r => `<div><strong>${esc(({time: "Check date or time", date: "Check date or time", number: "Check temperature", name: "Check place name", speech: "Reading mismatch", vowel: "Check short vowels", pause: "Long pause", pitch: "Sustained pitch change", repeated: "Repeated word", unreadable: "Unclear voice"})[r.reason] || "Unverified")}</strong>
              <div dir="rtl" lang="fa">${esc(r.text)}</div>
              ${r.heard ? `<div class="muted small" dir="rtl" lang="fa">بازخوانی خودکار · ${esc(r.heard)}</div>` : ""}
              ${r.preview ? `<audio aria-label="Withheld reading" style="max-width:100%" controls preload="none" src="/api/radio/quality/${encodeURIComponent(r.preview)}"></audio>` : ""}</div>`).join("")}
          </details>` : ""}
          ${a.alerts?.issue ? `<div class="notice err">${esc(a.alerts.issue)}</div>` : ""}
          ${a.alerts?.items.length ? `<details><summary>Weather alerts · ${a.alerts.items.length}</summary>${a.alerts.items.map(x => `<div dir="rtl" lang="fa">${esc(x)}</div>`).join("")}</details>` : ""}
          ${a.notices?.map(x => `<div class="notice err">${esc(x)}</div>`).join("") || ""}
          ${a.skipped?.length ? `<div class="notice err">Sources unavailable · ${esc(a.skipped.join(", "))}</div>` : ""}
          ${a.items?.map(i => `<div dir="rtl" lang="fa">${i.intro ? `<strong>${esc(i.intro)}</strong><br>` : ""}${esc(i.text)} <a dir="ltr" href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.source)}</a></div>`).join("") || ""}</div>`);
      }
    } catch (e) { report(e, "Could not check the radio presenter"); }
  }
  if (radioBox) radioRefresh();
  cleanup = () => { alive = false; closeLayout?.(); clearTimeout(aiTimer); clearTimeout(webTimer); clearTimeout(radioPoll); };
  document.getElementById("form").onsubmit = async (ev) => {
    ev.preventDefault();
    document.querySelectorAll(".ferr").forEach((e) => (e.textContent = ""));
    const out = {};
    for (const f of schema) {
      if (f.kind === "car_layout" || f.key === "car_resume_radio") continue; // Saved independently.
      const el = document.getElementById(`f_${f.key}`);
      out[f.key] = f.kind === "bool" ? el.checked : f.kind === "choices" ? [...el.querySelectorAll("input:checked")].map((c) => c.value).join(", ") : f.kind === "int" || f.kind === "float" ? Number(el.value) : el.value;
    }
    try {
      await api("/api/settings", { method: "PUT", json: out });
      settingsCache = null;
      toast("Settings saved", "ok");
    } catch (e) {
      if (e.fields) { find.value = ""; find.oninput(); }
      for (const [k, msg] of Object.entries(e.fields || {})) {
        const el = document.getElementById(`e_${k}`); if (el) el.textContent = msg;
      }
      report(e, "Settings not saved");
    }
  };
}

// Settings → Web player: publishing the songs there (karaoke/web.py), and how it went.
function webCard(w) {
  const link = w.url ? `<a href="${esc(w.url)}" target="_blank" rel="noopener">${esc(w.url.replace(/^https?:\/\//, ""))}</a>` : "";
  const button = (label) => `<button class="primary" data-web="publish" ${w.url ? "" : "disabled"}>${label}</button>`;
  if (!w.url) return `<div class="card ai-card"><strong>Web player: not set up.</strong>
    <div class="muted small">Write its address below and save the settings. The README's “Web player” part says how to make one.</div></div>`;
  if (w.state === "publishing") {
    const pct = w.total_bytes ? Math.round((w.done_bytes / w.total_bytes) * 100) : 0;
    return `<div class="card ai-card" data-busy><strong>Publishing the songs to ${link}…</strong>
      <div class="ai-bar"><i style="width:${pct}%"></i></div>
      <div class="muted small">${w.total_bytes ? `${fmtBytes(w.done_bytes)} of ${fmtBytes(w.total_bytes)} sent` : esc(w.current || "")}</div></div>`;
  }
  const by = w.by === "auto" ? " by itself" : "";
  const when = w.finished ? ` (${new Date(w.finished * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })})` : "";
  if (w.state === "error") return `<div class="notice err ai-card">Publishing${by} failed${when}: ${esc(w.error)}${w.auto ? " It tries again by itself." : ""} ${button("Try again now")}</div>`;
  const done = w.state === "done" ? `<div class="small">Published${by}${when}: ${w.songs} song${w.songs === 1 ? "" : "s"}${w.sent ? `: sent ${w.sent} file${w.sent === 1 ? "" : "s"} (${fmtBytes(w.bytes)})` : ", nothing had changed"}${w.removed ? `, removed ${w.removed} no longer here` : ""}.</div>
    ${w.notices.map((n) => `<div class="notice small" dir="auto">${esc(n)}</div>`).join("")}` : "";
  return `<div class="card ai-card"><strong>Web player: ${link}</strong>
    <div class="muted small">Anyone with this address can sing the songs published there, on a phone, computer or TV browser, without this computer. Publishing sends the songs that are ready now, without their videos, and removes those you deleted here.${w.auto ? " New and changed songs are published by itself (turn it off below)." : ""}</div>
    ${done}${button("Publish songs to the web")}</div>`;
}

// ---------- phone remote ----------
async function viewRemote() {
  $app.innerHTML = `<h1>Remote</h1>
    <p class="muted small">Control the player that is open on the computer or the TV.</p>
    <div class="card" id="now"><span class="muted">Nothing playing on the big screen. Pick a song below.</span></div>
    <div class="remote-big">
      <button data-a="back">⏪ 10s</button><button data-a="toggle" class="primary">⏯</button><button data-a="fwd">10s ⏩</button>
      <button data-a="restart">⏮ Start</button><button data-a="early">Lyrics −</button><button data-a="late">Lyrics +</button>
    </div>
    <div class="ctl-group singer" id="rv">🎤 Singer ${singerControl(15)}</div>
    <div id="rback" hidden><h2>Background</h2><div class="card bg-picker"></div></div>
    <h2>Play on big screen</h2>${searchBox("rfind")}${filterBar("rfilters")}<div class="songs" id="rsongs"></div>`;
  const send = (m) => api("/api/remote", { json: m }).then((r) => {
    if (!r.delivered) toast("No screen is listening. Open Karaoke on the computer or the TV first.", "err");
  }).catch((e) => report(e, "Remote command failed"));
  const acts = { back: { action: "seek_rel", by: -10 }, fwd: { action: "seek_rel", by: 10 }, toggle: { action: "toggle" },
    restart: { action: "restart" }, early: { action: "offset", by: -100 }, late: { action: "offset", by: 100 } };
  document.querySelectorAll(".remote-big button").forEach((b) => (b.onclick = () => send(acts[b.dataset.a])));
  const { singer_steps } = (await getSettings()).values;
  let sungAt = 0, sending = null;  // the big screen tells its volume every 1.5 s: not older than ours
  const singer = singerControls(document.getElementById("rv"), singer_steps, (v) => {
    sungAt = Date.now();
    clearTimeout(sending);
    sending = setTimeout(() => send({ action: "vocals", value: v / 100 }), 80);  // while sliding
  });
  const filter = songFilter("remote");
  const all = await api(songsUrl("", filter)), { songs } = all;
  const list = document.getElementById("rsongs"), find = document.getElementById("rfind");
  const showFilters = filterControls(document.getElementById("rfilters"), filter, () => ask(find.value, 0));
  const showSongs = (found, query = "", res = all) => {
    showFilters(res.filters);
    list.innerHTML = found.filter(({ song }) => song.status === "ready").map(({ song: s, line }) =>
      `<div class="song">${songPic(s)}<div class="info"><div class="title" dir="auto">${esc(s.title)}</div><div class="muted small" dir="auto">${esc(s.artist || "")}</div>${foundLine(line)}</div>
       <button data-id="${s.id}">Play there</button></div>`).join("")
      || `<div class="muted">${query.trim() ? nothingFound(query) : filter.on ? noneInFilter(filter, res.filters) : "No ready songs yet."}</div>`;
  };
  const ask = searcher(showSongs, (e) => report(e, "Could not search"), filter);
  showSongs(foundSongs(all));
  find.oninput = () => ask(find.value);
  roomForKeyboard(find, list);
  list.onclick = (e) => {
    if (e.target.closest("[data-act=allSongs]")) { filter.set("", ""); ask(find.value, 0); return; }
    const b = e.target.closest("button[data-id]"); if (b) playOnScreen(b.dataset.id);
  };
  const now = document.getElementById("now"), rback = document.getElementById("rback");
  let picker = null, picked = null;  // for the song on the big screen
  const showPicker = (id) => {
    if (id === picked) return;
    picked = id; picker?.close(); rback.hidden = !id;
    picker = id ? backgroundPicker(rback.lastChild, songs.find((s) => s.id === id) || { id, title: "" }, () => {}) : null;
  };
  const show = (st) => {
    showPicker(st?.song_id || null);
    if (st?.song_id && Date.now() - sungAt > 2500) singer.show(Math.round(st.vocals * 100));
    now.innerHTML = st && st.song_id ? `<div dir="auto"><strong>${esc(st.title)}</strong></div>
      <div class="muted small">${st.playing ? "Playing" : "Paused"} · ${fmt(st.t)} / ${fmt(st.duration)} · sync ${st.offset_ms} ms</div>`
      : `<span class="muted">Nothing playing on the big screen.</span>`;
  };
  show(await api("/api/remote/state").catch(() => null));
  const es = new EventSource("/api/remote/events");
  es.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.action === "state") show(m); else if (m.action === "background") picker?.load(); };
  es.onerror = () => console.warn("[karaoke] remote event stream reconnecting");
  cleanup = () => { es.close(); picker?.close(); ask.stop(); };
}

watchDisplays();
watchSongHolds();
route();
