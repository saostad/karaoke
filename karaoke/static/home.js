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
