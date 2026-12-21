// The web player (karaoke/web.py publishes it): the same pages, played from a website with no
// Karaoke computer behind it. This answers the questions the pages ask the server, from the
// files published with the songs. What each viewer changes (a song's sync, the background) is
// kept in their own browser.

const LANG_MAP = {
  "ي": "ی", "ى": "ی", "ئ": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه", "ؤ": "و",
  "أ": "ا", "إ": "ا", "ٱ": "ا",
  "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4", "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
};
// ---------- search: the same as karaoke/search.py (tests/test_web.py compares the two) ----------
const DIACRITICS = /[ً-ٰٟـۖ-ۭ]/g;
const WORD = /[\p{L}\p{N}]+/gu;
const ARABIC = /[؀-ۿ]/;
const MIN_INSIDE = 2;
const PERSIAN = {};
for (const [group, to] of Object.entries({
  "ب": "b", "پ": "p", "تط": "t", "ثسص": "s", "جژ": "j", "چ": "c", "حه": "h", "خ": "x",
  "د": "d", "ذزضظ": "z", "ر": "r", "ش": "$", "ف": "f", "کگغق": "k", "ل": "l", "م": "m", "ن": "n",
})) for (const c of group) PERSIAN[c] = to;
const LATIN = { gh: "k", kh: "x", sh: "$", ch: "c", zh: "j", ph: "f", ck: "k", c: "k", g: "k", q: "k" };
for (const c of "bdfhjklmnprstxz") LATIN[c] = c;
const LATIN_PART = new RegExp(Object.keys(LATIN).sort((a, b) => b.length - a.length).join("|"), "g");

export function plain(text) {
  const t = String(text ?? "").replace(DIACRITICS, "").replace(/./gu, (c) => LANG_MAP[c] ?? c)
    .replace(/[‌‍]/g, "").replace(/آ/g, "ا").replace(/['’]/g, "");
  return t.normalize("NFD").replace(/\p{Mn}/gu, "").toLowerCase().replace(/ß/g, "ss");
}
export const wordsOf = (text) => plain(text).match(WORD) || [];

export function sound(word) {
  const parts = ARABIC.test(word) ? [...word].map((c) => PERSIAN[c] ?? "") : (word.match(LATIN_PART) || []).map((m) => LATIN[m]);
  const out = parts.join("").replace(/(.)\1+/gu, "$1");
  return out.endsWith("h") && out.length > 1 ? out.slice(0, -1) : out;
}
function soundsLike(typed, word) {
  const a = sound(typed), b = sound(word);
  if (!a) return false;
  if (ARABIC.test(typed) === ARABIC.test(word)) return (a.length >= 3 && b.startsWith(a)) || (a.length === 2 && a === b);
  return a.length >= 2 ? b.startsWith(a) : a === b;
}
function rank(typed, words) {
  if (words.some((w) => w.startsWith(typed))) return 0;
  if (typed.length >= MIN_INSIDE && words.some((w) => w.includes(typed))) return 1;
  return words.some((w) => soundsLike(typed, w)) ? 2 : null;
}
// Is a (with at most one character wrong, missing, extra or swapped) the start of word?
function nearly(typed, word) {
  if (typed.length < 3) return false;
  for (let i = 0; i < typed.length; i++) {
    if (typed[i] === word[i]) continue;
    const rest = typed.slice(i + 1), after = word.slice(i);
    return after.slice(1).startsWith(rest) || after.slice(1).startsWith(typed.slice(i)) || after.startsWith(rest)
      || (typed[i] === word[i + 1] && typed[i + 1] === word[i] && word.slice(i + 2).startsWith(typed.slice(i + 2)));
  }
  return true;
}
// Does a singer's name fit what was typed, in either alphabet? Each word typed has to.
export function nameFits(query, name) {
  const words = wordsOf(name);
  return wordsOf(query).every((t) => rank(t, words) !== null || words.some((w) => nearly(t, w)));
}
// songs: of the catalog, each with find = {title: words, artist: words, lines: [[text, " its words"]]}.
// Returns [{id, line}], the best first.
export function search(query, songs, lyricsFrom) {
  const typed = wordsOf(query);
  if (!typed.length) return [];
  const phrase = " " + typed.join(" "), together = typed.join("");
  const ranked = [];
  for (const song of songs) {
    const { title, artist, lines } = song.find;
    const ranks = typed.map((t) => rank(t, [...title, ...artist]));
    if (!ranks.includes(null)) ranked.push([Math.max(...ranks), { id: song.id, line: null }]);
    else if (typed.length > 1 && title.join("").includes(together)) ranked.push([1, { id: song.id, line: null }]);
    else if (lyricsFrom && together.length >= lyricsFrom) {
      const at = lines.findIndex(([, p], k) => { const i = (p + (lines[k + 1]?.[1] ?? "")).indexOf(phrase); return i >= 0 && i < p.length; });
      if (at >= 0) ranked.push([3, { id: song.id, line: lines[at][0] }]);
    }
  }
  return ranked.sort((a, b) => a[0] - b[0]).map(([, found]) => found);
}

// ---------- filters: as Service.filter_songs ----------
export function filterSongs(catalog, language = "", singer = "") {
  if (language && !catalog.languages.some((l) => l.code === language)) {
    throw Object.assign(new Error(`language must be one of ${catalog.languages.map((l) => l.code).join(", ")}`), { status: 400 });
  }
  const ready = catalog.songs, count = (list, key) => list.reduce((n, s) => n.set(s[key], (n.get(s[key]) || 0) + 1), new Map());
  const inLang = ready.filter((s) => !language || s.language === language);
  const songsOf = count(inLang.filter((s) => s.singer), "singer");
  const counted = count(ready.filter((s) => !singer || s.singer === singer), "language");
  const filters = {
    languages: catalog.languages.filter((l) => counted.get(l.code) || l.code === language).map((l) => ({ ...l, count: counted.get(l.code) || 0 })),
    singers: catalog.singers.filter((x) => songsOf.has(x.key)).map((x) => ({ ...x, count: songsOf.get(x.key) })),
  };
  if (singer && !songsOf.has(singer)) {
    filters.singers.push({ key: singer, name: catalog.singers.find((x) => x.key === singer)?.name ?? singer, count: 0 });
  }
  return { songs: inLang.filter((s) => !singer || s.singer === singer), filters };
}

// ---------- what this viewer changed ----------
function mine(name) {
  try { return JSON.parse(localStorage.getItem(`karaoke.web.${name}`)) || {}; } catch (e) {
    console.warn("[karaoke] this browser's own choices can't be read; using the published ones", { name, fallback: true }, e);
    return {};
  }
}
function keep(name, value) {
  try { localStorage.setItem(`karaoke.web.${name}`, JSON.stringify(value)); } catch (e) {
    throw new Error("This browser doesn't let the page remember it (private window?). It lasts until the page is closed.", { cause: e });
  }
}

// ---------- the answers ----------
export function webServer(get = (path, opts) => fetch(path, opts)) {
  let catalog = null, settings = null;
  let catalogTag = null, loading = null;
  const songs = new Map();
  const randomPicked = new Map();
  let lastRandom = null;
  async function json(path, what) {
    let res;
    const library = path === "/catalog.json";
    const headers = library && catalogTag ? { "If-None-Match": catalogTag } : null;
    try { res = await get(path, headers ? { headers } : undefined); } catch (e) {
      throw new Error(`Can't load ${what}. Check the internet connection.`, { cause: e });
    }
    if (res.status === 304 && headers) return catalog;
    if (!res.ok) throw Object.assign(new Error(res.status === 404 ? `${what[0].toUpperCase()}${what.slice(1)} is not on this website.` : `Can't load ${what} (error ${res.status}).`), { status: res.status });
    const body = await res.json();
    if (library) {
      if (!Array.isArray(body?.songs) || !body.settings) throw new Error("Incomplete song catalog.");
      catalogTag = res.headers?.get("ETag") || null;
    }
    return body;
  }
  function loadCatalog(refresh) {
    if (loading) return loading;
    if (catalog && !refresh) return catalog;
    loading = json("/catalog.json", "the songs").then(next => {
      if (next !== catalog) {
        catalog = next;
        settings = next.settings;
        songs.clear();
      }
    }).finally(() => { loading = null; });
    return loading;
  }
  const loadSong = async (id) => {
    if (!songs.has(id)) songs.set(id, await json(`/songs/${encodeURIComponent(id)}.json`, "this song"));
    return songs.get(id);
  };
  function backgrounds(song, fresh = false) {
    const chosen = mine("backgrounds"), all = chosen.all ?? null, own = chosen.songs?.[song?.id];
    const list = { choices: catalog.backgrounds, for_all: all ?? catalog.background, brightness: chosen.brightness ?? settings.background_brightness };
    if (song) {
      let now = own ?? all ?? song.background;
      if (own == null && all == null && (song.background === catalog.background || song.background === "original")) {
        const visuals = list.choices.filter((c) => c.kind === "visual");
        if (fresh && visuals.length) {
          const pool = visuals.filter((c) => c.id !== lastRandom);
          const pickFrom = pool.length ? pool : visuals;
          const picked = pickFrom[Math.floor(Math.random() * pickFrom.length)].id;
          randomPicked.set(song.id, picked);
          lastRandom = picked;
        }
        if (randomPicked.has(song.id)) now = randomPicked.get(song.id);
      }
      list.now = list.choices.some((c) => c.id === now) ? now : catalog.background;
      list.own = own != null;
    }
    return list;
  }
  const backgroundNow = (song, fresh = false) => {
    const list = backgrounds(song, fresh);
    return { ...list.choices.find((c) => c.id === list.now), brightness: list.brightness, notice: null };
  };
  const unavailable = () => Object.assign(new Error("This website only plays the songs. Add and change them in Karaoke on the computer."), { status: 405 });

  return async function answer(path, opts = {}) {
    const url = new URL(path, "http://web"), method = (opts.method || (opts.json !== undefined ? "POST" : "GET")).toUpperCase();
    const body = opts.json || {};
    try { await loadCatalog(opts.refreshCatalog); }
    catch (error) {
      if (!catalog || !opts.onStale) throw error;
      console.warn("[karaoke] catalog refresh failed, using last library", { fallback: true, path }, error);
      opts.onStale();
    }
    let m;
    if (url.pathname === "/api/settings" && method === "GET") return { values: settings, schema: [], warnings: [] };
    if (url.pathname === "/api/songs" && method === "GET") {
      const p = url.searchParams, q = p.get("q") || "";
      const { songs: list, filters } = filterSongs(catalog, p.get("language") || "", p.get("singer") || "");
      return {
        songs: list, filters, runtime: null, found: q.trim() ? search(q, list, settings.search_lyrics_from) : null,
        refresh_seconds: settings.song_list_refresh_seconds, tv_songs_per_row: settings.tv_songs_per_row,
      };
    }
    if (url.pathname === "/api/moods" && method === "GET") {
      return { moods: Object.fromEntries(catalog.songs.filter((s) => s.mood).map((s) => [s.id, s.mood])) };
    }
    if (url.pathname === "/api/radio" && method === "GET") {
      return catalog.radio || { on: false, langs: {}, messages: [], songs: {} };
    }
    if (url.pathname === "/api/radio/weather" && method === "GET") return json("/weather", "the weather");
    if (url.pathname === "/api/backgrounds" && method === "GET") {
      const id = url.searchParams.get("song_id");
      return backgrounds(id ? await loadSong(id) : null);
    }
    if ((m = url.pathname.match(/^\/api\/songs\/(\w+)$/)) && method === "GET") {
      const song = await loadSong(m[1]);
      const offset = mine("offsets")[song.id];
      const fresh = url.searchParams.get("play") === "1";
      const pic = catalog.songs.find((s) => s.id === song.id)?.singer_picture;
      return { ...song, offset_ms: offset ?? song.offset_ms, background_now: backgroundNow(song, fresh), ...(pic ? { singer_picture: pic } : {}) };
    }
    if ((m = url.pathname.match(/^\/api\/songs\/(\w+)\/offset$/)) && method === "PUT") {
      const offsets = mine("offsets");
      offsets[m[1]] = Number(body.offset_ms) || 0;
      keep("offsets", offsets);
      return { offset_ms: offsets[m[1]] };
    }
    if ((m = url.pathname.match(/^\/api\/songs\/(\w+)\/background$/)) && method === "PUT") {
      const song = await loadSong(m[1]), chosen = mine("backgrounds");
      if (body.background != null && !catalog.backgrounds.some((c) => c.id === body.background)) {
        throw Object.assign(new Error("This background is not in the list any more"), { status: 404 });
      }
      if (body.brightness != null) chosen.brightness = Math.min(1, Math.max(0, Number(body.brightness)));
      if (body.background != null && body.for_all) { chosen.all = body.background; chosen.songs = {}; randomPicked.clear(); }
      else if (body.background != null) { chosen.songs = { ...chosen.songs, [song.id]: body.background }; randomPicked.delete(song.id); }
      keep("backgrounds", chosen);
      return backgrounds(song);
    }
    // A song was played (app.js counts it): kept on the website until the computer collects it
    // (cloudflare/worker.js POST /played), so the Library's play counts include the website.
    if ((m = url.pathname.match(/^\/api\/songs\/(\w+)\/played$/)) && method === "POST") {
      const res = await get("/played", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: m[1], device: "web" }) });
      if (!res.ok) throw Object.assign(new Error(`The play was not counted (error ${res.status})`), { status: res.status });
      return {};
    }
    // Song requests: kept on the website for the owner (cloudflare/worker.js POST /requests).
    if (url.pathname === "/api/requests" && method === "GET") return catalog.requests ?? { on: false };
    if (url.pathname === "/api/requests" && method === "POST") {
      let res;
      try {
        res = await get("/requests", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      } catch (e) { throw new Error("Can't send the request. Check the internet connection.", { cause: e }); }
      const said = await res.json().catch(() => ({}));
      if (!res.ok) throw Object.assign(new Error(said.error || `The request was not sent (error ${res.status}). Try again.`), { status: res.status });
      return said;
    }
    throw unavailable();
  };
}
