// The web player's Cloudflare Worker. The pages are its static assets (deployed from GitHub by
// .github/workflows/ci.yml); this serves the songs from the R2 bucket: the song list, each song's
// lyrics, music and picture, at the same paths. Karaoke on the computer publishes them
// (karaoke/web.py) with the key only it and this Worker know. No song is made or changed here.
// Visitors may ask for a song by its YouTube link (POST /requests); the requests wait in the
// bucket, unseen by other visitors, until the computer adds or dismisses them. Each song played
// here or in Android Auto (POST /played) waits there too, until the computer counts it.
//
// Bindings (wrangler.jsonc): BUCKET (R2); PUBLISH_KEY (secret); WEATHER_SECONDS, WEATHER_TIMEOUT_MS.

const PUBLISH = "/_publish";
const LIST_PAGE = 1000;  // R2: at most 1000 a call

const problem = (status, error, extra = {}) => Response.json({ error, ...extra }, { status, headers: { "Cache-Control": "no-store" } });

export default {
  async fetch(request, env, context) {
    const url = new URL(request.url);
    try {
      if (url.pathname === PUBLISH || url.pathname.startsWith(`${PUBLISH}/`)) return await publish(request, env, url);
      if (url.pathname === "/voice-note") return await voiceNote(request, env);
      if (url.pathname === "/requests") return await ask(request, env);
      if (url.pathname === "/played") return await played(request, env);
      if (url.pathname === "/weather") return await weather(request, env, context);
      if (request.method !== "GET" && request.method !== "HEAD") return problem(405, "This website only plays the songs.");
      return await serve(request, env, url);
    } catch (e) {
      console.error(JSON.stringify({ level: "error", message: "request failed", path: url.pathname, method: request.method, error: String(e?.stack || e) }));
      return problem(500, "Something went wrong on the website. Try again.");
    }
  },
};

// What is published (karaoke/web.py): the list, each song's lyrics, its files, the singers'
// pictures (named as karaoke/singers.py names them) and what the radio says (karaoke/radio.py).
const PUBLISHED = /^(catalog\.json|songs\/\w+\.json|media\/\w+\/(instrumental\.mp3|vocals\.mp3|levels|thumb\.jpg)|singers\/[0-9a-f]{12}-[0-9a-f]{6}\.jpg|radio\/[0-9a-f]{16}\.mp3)$/;
// The file's key in the bucket: the path without its first "/".
function keyOf(pathname) {
  const key = pathname.slice(1);
  return PUBLISHED.test(key) ? key : null;
}

async function serve(request, env, url) {
  const key = keyOf(url.pathname);
  if (key === null) return problem(404, "Not found");
  const rangeHeaders = request.headers.has("If-Range") ? undefined : request.headers;
  let object;
  try {
    object = await env.BUCKET.get(key, { onlyIf: request.headers, range: rangeHeaders });
  } catch (e) {
    if (e instanceof Error && e.message.endsWith("(10039)")) {  // a range past the end
      const head = await env.BUCKET.head(key);
      return new Response(null, { status: 416, headers: { "Content-Range": `bytes */${head?.size ?? 0}` } });
    }
    throw e;
  }
  if (object === null) return problem(404, key.startsWith("songs/") || key.startsWith("media/") ? "This song is not on this website any more." : "Not found");
  const headers = new Headers();
  object.writeHttpMetadata(headers);
  headers.set("ETag", object.httpEtag);
  // Browsers ask each time whether a file changed: a tiny "not modified" answer, so a song or
  // page published again is never played from an old copy.
  headers.set("Cache-Control", key.startsWith("radio/") ? "public, max-age=31536000, immutable" : "no-cache");
  headers.set("Accept-Ranges", "bytes");
  headers.set("X-Content-Type-Options", "nosniff");
  if (!("body" in object)) {  // a condition was not met
    const none = request.headers.has("If-None-Match") || request.headers.has("If-Modified-Since");
    return new Response(null, { status: none ? 304 : 412, headers });
  }
  const r = object.range;
  if (r && typeof r.offset === "number" && typeof r.length === "number" && r.length < object.size) {
    headers.set("Content-Range", `bytes ${r.offset}-${r.offset + r.length - 1}/${object.size}`);
    headers.set("Content-Length", String(r.length));
    return new Response(request.method === "HEAD" ? null : object.body, { status: 206, headers });
  }
  headers.set("Content-Length", String(object.size));
  return new Response(request.method === "HEAD" ? null : object.body, { status: 200, headers });
}

// Same length and bytes, in a time that doesn't tell how much of the key was right.
async function sameKey(given, key) {
  const enc = new TextEncoder();
  const [a, b] = await Promise.all([given, key].map((s) => crypto.subtle.digest("SHA-256", enc.encode(s))));
  return crypto.subtle.timingSafeEqual(a, b);
}

// GET /_publish: every file, {files: {key: md5}}. PUT /_publish/<key>: a file (header
// X-Content-MD5: its MD5 in hex, which R2 checks). POST /_publish/delete {keys}: removes them.
async function publish(request, env, url) {
  if (!env.PUBLISH_KEY) return problem(503, "Publishing is not set up on this website: its key is missing.");
  const auth = request.headers.get("Authorization") || "";
  if (!auth.startsWith("Bearer ") || !(await sameKey(auth.slice(7), env.PUBLISH_KEY))) return problem(401, "Wrong publishing key.");
  if (url.pathname === PUBLISH && request.method === "GET") {
    const files = {};
    let cursor;
    do {
      const page = await env.BUCKET.list({ cursor, limit: LIST_PAGE, include: ["customMetadata"] });
      for (const o of page.objects) if (!o.key.startsWith(REQUESTS) && !o.key.startsWith(PLAYS) && !o.key.startsWith(VOICE)) files[o.key] = o.customMetadata?.md5 ?? null;
      cursor = page.truncated ? page.cursor : undefined;
    } while (cursor);
    return Response.json({ files }, { headers: { "Cache-Control": "no-store" } });
  }
  if (url.pathname === PUBLISH + "/voice" && request.method === "GET") {
    const keys = (await listed(env, VOICE, LIST_PAGE)).map(o => o.key);
    return Response.json({ keys }, { headers: { "Cache-Control": "no-store" } });
  }
  if (url.pathname.startsWith(PUBLISH + "/voice/")) {
    const key = url.pathname.slice(PUBLISH.length + 1);
    if (request.method === "GET" && VOICE_KEY.test(key)) {
      const obj = await env.BUCKET.get(key);
      if (!obj) return problem(404, "Voice note missing.");
      const bytes = new Uint8Array(await obj.arrayBuffer());
      let binary = "";
      for (const byte of bytes) binary += String.fromCharCode(byte);
      return Response.json({ audio: btoa(binary) }, { headers: { "Cache-Control": "private, no-store" } });
    }
    if (request.method === "POST" && key === "voice/delete") {
      const data = await request.json();
      if (!VOICE_KEY.test(data?.key)) return problem(400, "Invalid voice note ID.");
      await env.BUCKET.delete(data.key);
      return Response.json({ ok: true });
    }
    return problem(400, "Invalid voice inbox request.");
  }
  if (url.pathname === PUBLISH + "/requests" && request.method === "GET") {
    const requests = [];
    for (const o of await listed(env, REQUESTS, Infinity)) {
      try { requests.push(JSON.parse(o.customMetadata.request)); } catch (e) {
        console.error(JSON.stringify({ level: "error", message: "a song request can't be read", key: o.key, error: String(e) }));
        requests.push({ video: o.key.split("/")[1], unreadable: true });
      }
    }
    return Response.json({ requests }, { headers: { "Cache-Control": "no-store" } });
  }
  if (url.pathname === `${PUBLISH}/requests/delete` && request.method === "POST") {
    const { videos } = await request.json().catch(() => ({}));
    if (!Array.isArray(videos) || !videos.every((v) => typeof v === "string" && YOUTUBE_ID.test(v))) return problem(400, "Send {videos: [YouTube video ids]}");
    const keys = [];
    for (const v of videos) keys.push(...(await listed(env, `${REQUESTS}${v}/`, Infinity)).map((o) => o.key));
    for (let i = 0; i < keys.length; i += LIST_PAGE) await env.BUCKET.delete(keys.slice(i, i + LIST_PAGE));
    return Response.json({ deleted: keys.length });
  }
  if (url.pathname === `${PUBLISH}/plays` && request.method === "GET") {
    const plays = [];
    for (const o of await listed(env, PLAYS, PLAYS_LISTED)) {
      const [at, , device, id] = o.key.slice(PLAYS.length).split("-");
      plays.push({ key: o.key, id, device, at: Number(at) / 1000 });
    }
    return Response.json({ plays }, { headers: { "Cache-Control": "no-store" } });
  }
  if (url.pathname === `${PUBLISH}/plays/delete` && request.method === "POST") {
    const { keys } = await request.json().catch(() => ({}));
    if (!Array.isArray(keys) || keys.some((k) => typeof k !== "string" || !k.startsWith(PLAYS))) return problem(400, "Send {keys: [plays/...]}");
    for (let i = 0; i < keys.length; i += LIST_PAGE) await env.BUCKET.delete(keys.slice(i, i + LIST_PAGE));
    return Response.json({ deleted: keys.length });
  }
  if (url.pathname === `${PUBLISH}/delete` && request.method === "POST") {
    const { keys } = await request.json().catch(() => ({}));
    if (!Array.isArray(keys) || keys.some((k) => typeof k !== "string")) return problem(400, "Send {keys: [...]}");
    // Anything in the bucket may go, also what an older version of Karaoke published there.
    for (let i = 0; i < keys.length; i += LIST_PAGE) await env.BUCKET.delete(keys.slice(i, i + LIST_PAGE));
    return Response.json({ deleted: keys.length });
  }
  if (request.method === "PUT") {
    const key = keyOf(url.pathname.slice(PUBLISH.length));
    const md5 = (request.headers.get("X-Content-MD5") || "").toLowerCase();
    if (key === null) return problem(400, "Not a file of the songs: catalog.json, songs/<id>.json or media/<id>/<file>");
    if (!/^[0-9a-f]{32}$/.test(md5)) return problem(400, "Send the file's MD5 in hex in X-Content-MD5.");
    const type = request.headers.get("Content-Type") || "application/octet-stream";
    let saved;
    try {
      saved = await env.BUCKET.put(key, await request.arrayBuffer(), { md5, httpMetadata: { contentType: type }, customMetadata: { md5 } });
    } catch (e) {
      console.error(JSON.stringify({ level: "error", message: "file not saved", key, error: String(e) }));
      return problem(400, "The file was not saved: it arrived damaged or the storage refused it. Publish again.");
    }
    return Response.json({ key: saved.key, size: saved.size });
  }
  return problem(405, "GET /_publish, PUT /_publish/<path>, POST /_publish/delete, GET /_publish/requests, POST /_publish/requests/delete, GET /_publish/plays or POST /_publish/plays/delete");
}

// The private spool is separate from PUBLISHED and the website sync inventory.
const VOICE = "voice/";
const VOICE_KEY = /^voice\/(?:producer-)?[a-f0-9-]+$/;
async function voiceNote(request, env) {
  if (!["GET", "POST"].includes(request.method)) return problem(405, "Use GET or POST.");
  const catalog = await env.BUCKET.get("catalog.json");
  const rules = catalog && (await catalog.json()).radio?.contact;
  if (!rules?.seconds || !rules.capacity) return problem(403, "Voice notes are off.");
  if (request.method === "GET") return Response.json({ seconds: rules.seconds }, { headers: { "Cache-Control": "no-store" } });
  const audience = request.headers.get("X-Voice-Consent");
  if (!["producer", "broadcast"].includes(audience) || request.headers.get("Content-Type") !== "audio/wav") {
    return problem(400, "Choose who may hear this recording and send WAV audio.");
  }
  const size = Number(request.headers.get("Content-Length"));
  if (size <= 44 || size > 44 + rules.seconds * 48000) return problem(413, "Recording length is invalid.");
  if ((await listed(env, VOICE, rules.capacity)).length >= rules.capacity) return problem(503, "Voice inbox full.");
  const data = await request.arrayBuffer(), wav = new DataView(data);
  if (data.byteLength !== size || wav.getUint32(0) !== 0x52494646 || wav.getUint32(8) !== 0x57415645 ||
      wav.getUint32(12) !== 0x666d7420 || wav.getUint32(16, true) !== 16 || wav.getUint16(20, true) !== 1 ||
      wav.getUint16(22, true) !== 1 || wav.getUint32(24, true) !== 24000 || wav.getUint16(34, true) !== 16 ||
      wav.getUint32(36) !== 0x64617461 || wav.getUint32(40, true) !== size - 44) return problem(400, "Invalid recording.");
  // Older studios reject producer keys before import. Existing broadcast keys stay valid.
  const key = VOICE + (audience === "producer" ? "producer-" : "") + crypto.randomUUID();
  await env.BUCKET.put(key, data, { httpMetadata: { contentType: "audio/wav" } });
  return Response.json({ received: true }, { status: 201 });
}

// ---------- song requests ----------
// requests/<video>/<time>-<random>.json, one for each time someone asks; what was asked is also
// in its customMetadata ("request"), so one list reads them all (R2: up to 8 KB a file).
const REQUESTS = "requests/";
const YOUTUBE_ID = /^[A-Za-z0-9_-]{11}$/;
const watch = (video) => `https://www.youtube.com/watch?v=${video}`;  // as Karaoke keeps the links

// The objects under a prefix, with their customMetadata; stops once it has `enough`.
async function listed(env, prefix, enough) {
  const out = [];
  let cursor;
  do {
    const page = await env.BUCKET.list({ prefix, cursor, limit: LIST_PAGE, include: ["customMetadata"] });
    out.push(...page.objects);
    cursor = page.truncated && out.length < enough ? page.cursor : undefined;
  } while (cursor);
  return out;
}

// The YouTube video a link is for (a phone's share sheet may send "Title https://..."), or why not.
function videoOf(text) {
  const link = String(text ?? "").match(/https?:\/\/\S+/i)?.[0];
  let u;
  try { u = new URL(link); } catch { return { why: "That is not a link. Copy the YouTube video's link (Share → Copy link) and paste it here." }; }
  const host = u.hostname.toLowerCase().replace(/^(www|m|music)\./, "");
  let id = null;
  if (host === "youtu.be") id = u.pathname.split("/")[1];
  else if (host === "youtube.com" || host === "youtube-nocookie.com") {
    id = u.pathname === "/watch" ? u.searchParams.get("v") : u.pathname.match(/^\/(?:shorts|live|embed|v)\/([^/]+)/)?.[1];
    if (!id && u.searchParams.get("list")) return { why: "That is a playlist. Send the link of one song." };
  } else return { why: "That is not a YouTube link. Only songs on YouTube can be asked for." };
  return id && YOUTUBE_ID.test(id) ? { video: id } : { why: "That YouTube link is not for a video. Open the song's video and copy its link." };
}

// The video's name and channel, from YouTube's oEmbed answer.
async function lookUp(video, seconds) {
  const fallback = (why) => {
    console.warn(JSON.stringify({ level: "warn", message: "song request kept without checking the video", video, why, fallback: true }));
    return { title: null, channel: null, unchecked: why };
  };
  let res;
  try {
    res = await fetch(`https://www.youtube.com/oembed?format=json&url=${encodeURIComponent(watch(video))}`, { signal: AbortSignal.timeout(seconds * 1000) });
  } catch (e) { return fallback(`YouTube did not answer (${e?.name === "TimeoutError" ? "too slow" : "no connection"})`); }
  if (res.status === 400 || res.status === 404) return { missing: true };
  // 401, 403: private, or not allowed on other websites; the computer finds out when adding it.
  if (!res.ok) return fallback(`YouTube did not say what this video is (error ${res.status})`);
  try {
    const j = await res.json();
    return { title: String(j.title || "").slice(0, 300) || null, channel: String(j.author_name || "").slice(0, 200) || null };
  } catch (e) { return fallback("YouTube's answer could not be read"); }
}

// POST /requests {url, name, note}: someone asks for a song. The rules come from the song list
// the computer published (Settings → Web player).
async function ask(request, env) {
  if (request.method !== "POST") return problem(405, "Send a song request with POST.");
  const published = await env.BUCKET.get("catalog.json");
  if (published === null) return problem(503, "This website has no songs yet, so it can't take requests.");
  const { requests: rules, songs } = await published.json();
  if (!rules?.on) return problem(403, "This website doesn't take song requests.");
  const most = (2 * rules.text_max + 2048) * 4;  // the link, name and message, in UTF-8
  if (Number(request.headers.get("Content-Length") || 0) > most) return problem(413, "That is too long.");
  const body = await request.json().catch(() => null);
  if (!body || typeof body !== "object") return problem(400, "Send {url, name, note}.");
  const { video, why } = videoOf(body.url);
  if (!video) return problem(400, why);
  const text = {};
  for (const [field, what] of [["name", "Your name"], ["note", "The message"]]) {
    text[field] = String(body[field] ?? "").trim();
    if ([...text[field]].length > rules.text_max) return problem(400, `${what} is too long: at most ${rules.text_max} letters.`);
  }
  const have = songs.find((s) => s.youtube === video);
  if (have) return Response.json({ video, already: { id: have.id, title: have.title } });
  if ((await listed(env, REQUESTS, rules.max)).length >= rules.max) {
    return problem(503, "The list of song requests is full right now. Try again in a few days.");
  }
  const found = await lookUp(video, rules.check_seconds);
  if (found.missing) return problem(404, "This video can't be found on YouTube. Check the link.");
  const asked = { video, url: watch(video), title: found.title, channel: found.channel, ...text, at: new Date().toISOString(), ...(found.unchecked && { unchecked: found.unchecked }) };
  const kept = JSON.stringify(asked);
  await env.BUCKET.put(`${REQUESTS}${video}/${Date.now()}-${crypto.randomUUID().slice(0, 8)}.json`, kept, {
    httpMetadata: { contentType: "application/json" }, customMetadata: { request: kept },
  });
  console.log(JSON.stringify({ level: "info", message: "song requested", video }));
  return Response.json({ video, title: found.title, already: null }, { status: 201 });
}

// ---------- plays ----------
// plays/<ms>-<random>-<device>-<song id>, empty: one for each song played on this website or in
// Android Auto, until the computer counts it (GET /_publish/plays) and removes it.
const PLAYS = "plays/";
const PLAYS_LISTED = 5000;  // the computer collects every few minutes, so this many is plenty
const PLAY_DEVICES = ["web", "car"];
const DAY = 86400_000;

// POST /played {id, device, at?}: the player counts a song once it has played 30 s. at (ms):
// when, for a play the car kept while it was offline; at most 30 days ago.
async function played(request, env) {
  if (request.method !== "POST") return problem(405, "Send a play with POST.");
  if (Number(request.headers.get("Content-Length") || 0) > 512) return problem(413, "That is too long.");
  const body = await request.json().catch(() => null);
  const id = body?.id, device = body?.device;
  if (typeof id !== "string" || !/^\w{4,40}$/.test(id) || !PLAY_DEVICES.includes(device)) return problem(400, `Send {id, device}: device is ${PLAY_DEVICES.join(" or ")}.`);
  if ((await env.BUCKET.head(`songs/${id}.json`)) === null) return problem(404, "This song is not on this website any more.");
  const now = Date.now(), asked = Number(body.at);
  const at = Number.isFinite(asked) && asked <= now && asked > now - 30 * DAY ? Math.round(asked) : now;
  await env.BUCKET.put(`${PLAYS}${at}-${crypto.randomUUID().slice(0, 8)}-${device}-${id}`, "");
  return Response.json({ counted: true }, { status: 201 });
}

// ---------- the radio's weather ----------
// WMO weather codes (open-meteo.com/en/docs) → what the presenter can say (karaoke/radio.py SKY).
function skyOf(code, day) {
  if (code <= 1) return day ? "clear-day" : "clear-night";
  if (code === 2) return "partly";
  if (code === 3) return "cloudy";
  if (code === 45 || code === 48) return "fog";
  if ((code >= 71 && code <= 77) || code === 85 || code === 86) return "snow";
  if (code >= 95) return "thunder";
  return code >= 51 ? "rain" : null;
}
const FAHRENHEIT = ["US", "BS", "BZ", "KY", "LR", "PW", "FM", "MH"];

// GET /weather: where who asks is, about (Cloudflare knows the city of an address; nothing is
// kept or sent on but that place, rounded to some 10 km): {sky, temp, unit}, from Open-Meteo.com.
async function weather(request, env, context) {
  if (request.method !== "GET") return problem(405, "Ask for the weather with GET.");
  const { latitude, longitude, country } = request.cf || {};
  const lat = Number(latitude), lon = Number(longitude);
  if (latitude == null || longitude == null || !Number.isFinite(lat) || !Number.isFinite(lon)) return problem(404, "It isn't known where you are.");
  const unit = FAHRENHEIT.includes(country) ? "fahrenheit" : "celsius";
  const ask = `https://api.open-meteo.com/v1/forecast?latitude=${lat.toFixed(1)}&longitude=${lon.toFixed(1)}&current=temperature_2m,weather_code,is_day&temperature_unit=${unit}`;
  const cache = caches.default, known = await cache.match(ask);
  let now = known && await known.json();
  if (!now) {
    let res;
    try { res = await fetch(ask, { signal: AbortSignal.timeout(Number(env.WEATHER_TIMEOUT_MS)) }); } catch (e) {
      console.error(JSON.stringify({ level: "error", message: "no weather", error: String(e) }));
      return problem(502, "The weather service did not answer.");
    }
    now = res.ok ? (await res.json().catch(() => null))?.current : null;
    if (!Number.isFinite(now?.temperature_2m)) {
      console.error(JSON.stringify({ level: "error", message: "no weather", status: res.status }));
      return problem(502, "The weather service did not answer.");
    }
    context.waitUntil(cache.put(ask, Response.json(now, { headers: { "Cache-Control": `public, max-age=${env.WEATHER_SECONDS}` } })));
  }
  return Response.json({ sky: skyOf(now.weather_code, now.is_day), temp: Math.round(now.temperature_2m), unit }, { headers: { "Cache-Control": "no-store" } });
}
