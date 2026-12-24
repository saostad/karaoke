// Shared by the phone, desktop, web player and browser TV grid. See Discovery.kt for Android.
export function localDay(now = new Date()) {
  return Math.floor((now.getTime() - now.getTimezoneOffset() * 60000) / 86400000);
}

// A published song keeps its source category, even though only audio is streamed.
export const fromVideo = (s) => !!(s.has_video || s.source_video);
export const categories = {
  video: { title: "Music videos", matches: fromVideo },
  audio: { title: "Audio tracks", matches: (s) => !fromVideo(s) },
  short: { title: "Under 3 minutes", matches: (s) => s.duration > 0 && s.duration < 180 },
  quick: { title: "Quick sings", matches: (s) => s.duration > 0 && s.duration <= 240 },
  long: { title: "Epic classics", matches: (s) => s.duration >= 300 },
};
export const categoryName = (type, web) => type === "video" && web ? "From music videos" : categories[type].title;
export const matchesType = (song, type) => !Object.prototype.hasOwnProperty.call(categories, type) || categories[type].matches(song);

const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
const artist = (s) => (s.artist || "").trim().toLowerCase();
function grouped(songs, key) {
  const groups = new Map();
  for (const s of songs) {
    const k = key(s);
    if (!k) continue;
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(s);
  }
  return groups;
}

export function homeRows(songs, { recent = [], playlists = [], languages = [], day = localDay(), web = false,
  allArtists = false, varietySeed = 0, mixSeed = varietySeed } = {}) {
  if (!songs.length) return [];
  const byId = new Map(songs.map((s) => [s.id, s]));
  const sorted = [...songs].sort((a, b) => compare(a.id, b.id));
  const covers = sorted.filter((s) => fromVideo(s) || s.cover || s.singer_picture);
  const rotate = (list) => list.slice(day % list.length).concat(list.slice(0, day % list.length));
  const pool = rotate(covers.length >= 5 ? covers : sorted);
  const daily = [...grouped(pool, (s) => artist(s) || s.id).values()].slice(0, 5).map((tracks) => tracks[0]);
  const artists = [...grouped(songs, artist)].map(([key, tracks]) =>
    ({ key: "artist:" + key, title: tracks[0].artist.trim(), songs: tracks }))
    .sort((a, b) => b.songs.length - a.songs.length || compare(a.key, b.key));
  const featured = artists.filter((a) => a.songs.length >= 4);
  const withVideo = featured.filter((a) => a.songs.some(fromVideo));
  const candidates = withVideo.length ? withVideo : featured;
  const spotlight = candidates.length && candidates[day % candidates.length];
  // Match Discovery.kt. Shuffle ties per shelf, then balance the visible cards.
  // Remember the first screen especially, so overlapping categories lead with different songs.
  const shown = new Map(), leading = new Map();
  const singers = new Map(songs.map((s) => [s.id, artist(s) || s.id]));
  const count = (map, key) => map.get(key) || 0;
  const rows = [];
  const row = (key, title, tracks, extra = {}) => {
    if (!tracks.length) return;
    rows.push({ key, title, songs: tracks, ...extra });
    tracks.slice(0, 20).forEach((s, i) => {
      shown.set(s.id, count(shown, s.id) + (i < 5 ? 2 : 1));
      const who = singers.get(s.id);
      if (i < 5) leading.set(who, count(leading, who) + 1);
    });
  };
  function varied(key, tracks) {
    const list = [...tracks].sort((a, b) => compare(a.id, b.id));
    let seed = day ^ (key === "mix" ? mixSeed : varietySeed);
    for (let i = 0; i < key.length; i++) seed = (Math.imul(seed, 31) + key.charCodeAt(i)) | 0;
    for (let i = list.length - 1; i > 0; i--) {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      const j = Math.floor(seed / 4294967296 * (i + 1));
      [list[i], list[j]] = [list[j], list[i]];
    }
    const used = new Map();
    let last;
    for (let i = 0; i < Math.min(list.length, 20); i++) {
      let best = i, lowest = Infinity;
      for (let j = i; j < list.length; j++) {
        const s = list[j], who = singers.get(s.id);
        const score = 8 * count(shown, s.id) + 4 * count(used, who) + (last === who ? 6 : 0)
          + (i < 5 ? count(leading, who) : 0);
        if (score < lowest) { best = j; lowest = score; }
        if (!score) break;
      }
      [list[i], list[best]] = [list[best], list[i]];
      last = singers.get(list[i].id);
      used.set(last, count(used, last) + 1);
    }
    return list;
  }
  row("picks", "Pick of the day", daily);
  row("again", "Sing again", [...new Set(recent)].map((id) => byId.get(id)).filter(Boolean).slice(0, 20));
  row("new", "Recently added", songs.slice(0, 20));
  if (spotlight) row(spotlight.key, spotlight.title,
    [...spotlight.songs].sort((a, b) => Number(fromVideo(b)) - Number(fromVideo(a))), { featured: true });
  const videos = songs.filter(fromVideo);
  if (videos.length) {
    row("videos", categoryName("video", web), varied("videos", videos), { type: "video" });
    row("audio", categories.audio.title, varied("audio", songs.filter(categories.audio.matches)), { type: "audio" });
  }
  for (const p of playlists) row("playlist-" + p.id, p.name, p.songs.map((ref) => byId.get(ref.id)).filter(Boolean), { playlist: p.id });
  const short = songs.filter(categories.short.matches), quick = songs.filter(categories.quick.matches);
  row("short", categories.short.title, varied("short", short), { type: "short" });
  if (quick.length !== short.length) row("quick", categories.quick.title, varied("quick", quick), { type: "quick" });
  row("long", categories.long.title, varied("long", songs.filter(categories.long.matches)), { type: "long" });
  if (songs.length > 1) row("mix", "Rediscover", varied("mix", sorted).slice(0, 20));
  const names = new Map(languages.map((l) => [l.code, l.name]));
  const byLanguage = grouped(songs, (s) => names.get(s.language));
  for (const name of [...byLanguage.keys()].sort()) {
    const tracks = byLanguage.get(name);
    if (tracks.length < songs.length) row("lang:" + name, name, varied("lang:" + name, tracks), { language: tracks[0].language });
  }
  row("library", "All songs", songs);
  if (allArtists) rows.push(...artists.filter((a) => a !== spotlight));
  return rows;
}

// ---------- mixes: DJ Mix, Surprise me, Shuffle all (CarDj.kt is the same for the car) ----------
// How different two songs sound (0 = alike). moods: { id: visuals.mood }.
export function moodDistance(a, b, moods = {}) {
  const x = moods[a.id], y = moods[b.id];
  let far = 0;
  if (x && y) {
    const apart = (k) => Math.abs(x[k] - y[k]) / 100;
    far += 1.6 * apart("e") + 1.8 * apart("r") + 1.1 * apart("h") + apart("p") + .9 * apart("b") + .5 * apart("v");
    // Half and double tempo feel alike; with hardly any beat, the tempo measured says little.
    const tempo = Math.min(Math.abs(x.t - y.t), Math.abs(x.t - y.t * 2), Math.abs(x.t * 2 - y.t));
    far += 1.4 * Math.min(x.r, y.r) / 100 * Math.min(1, tempo / 45);
  } else if (fromVideo(a) !== fromVideo(b)) far += .15;
  if (a.language && b.language && a.language !== b.language) far += .95;
  if (a.duration > 0 && b.duration > 0) far += .25 * Math.min(1, Math.abs(a.duration - b.duration) / 180);
  return far;
}
// All the songs in an order that flows from seed (which is not in it): each is close in mood to
// the one before and to the seed, with singers apart and songs sung lately later.
export function djQueue(seed, songs, { moods = {}, recent = [], variety = 8, artistGap = 4, random = Math.random } = {}) {
  const lately = new Set(recent);
  const pool = songs.filter((s) => s.id !== seed.id)
    .map((song) => ({ song, who: artist(song), base: .35 * moodDistance(seed, song, moods) + (lately.has(song.id) ? .3 : 0) }));
  const queue = [], singers = [artist(seed)];
  let now = seed;
  while (pool.length) {
    const top = [];  // the closest, best first: [score, place in pool]
    for (let i = 0; i < pool.length; i++) {
      const { song, who, base } = pool[i];
      let score = base + .65 * moodDistance(now, song, moods);
      if (who) score += who === artist(now) ? 1.6 : singers.includes(who) ? .55 : 0;
      if (top.length === variety && score >= top[top.length - 1][0]) continue;
      let at = top.length;
      while (at && top[at - 1][0] > score) at--;
      top.splice(at, 0, [score, i]);
      if (top.length > variety) top.pop();
    }
    const weights = top.map(([score]) => 1 / (score - top[0][0] + .12) ** 2);
    let r = random() * weights.reduce((a, b) => a + b, 0), k = 0;
    while (k < top.length - 1 && (r -= weights[k]) > 0) k++;
    [{ song: now }] = pool.splice(top[k][1], 1);
    queue.push(now);
    singers.push(artist(now));
    if (singers.length > artistGap) singers.shift();
  }
  return queue;
}
// Shuffled, with gap songs (after these) before the same singer again where possible.
export function shuffleQueue(songs, random = Math.random, gap = 1, after = []) {
  const left = [...songs], queue = [], singers = after.map(artist);
  for (let i = left.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1));
    [left[i], left[j]] = [left[j], left[i]];
  }
  while (left.length) {
    let at = -1;
    for (let near = gap; at < 0 && near > 0; near--) {
      const lately = singers.slice(-near).filter(Boolean);
      at = left.findIndex((s) => !lately.includes(artist(s)));
    }
    const [song] = left.splice(Math.max(0, at), 1);
    queue.push(song);
    singers.push(artist(song));
  }
  return queue;
}
// Shuffled, songs not sung lately first.
export function surpriseQueue(songs, recent = [], random = Math.random) {
  const lately = new Set(recent);
  return [...shuffleQueue(songs.filter((s) => !lately.has(s.id)), random),
    ...shuffleQueue(songs.filter((s) => lately.has(s.id)), random)];
}
