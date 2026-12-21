// Runs the web player's JavaScript in node for tests/test_web.py.
//   node web_sim.js answer <web.js> <json: {files: {path: json}, calls: [[path, opts]], storage}>
//     What static/web.js answers for the server, with the published files as the website.
//   node web_sim.js worker <worker.js> <json: {key, objects: {key: text}, requests: [...], youtube}>
//     What karaoke/cloudflare/worker.js answers, with a bucket that behaves like R2 and YouTube's
//     oEmbed answering from youtube: {video: [status, body]} ("offline": no connection), and
//     Open-Meteo from weather: [status, body]. A request's cf is what Cloudflare knows of it.
import { createHash } from "node:crypto";
import { pathToFileURL } from "node:url";

const [mode, file, input] = process.argv.slice(2);
const data = JSON.parse(input);
const mod = await import(pathToFileURL(file).href);

if (mode === "answer") {
  const store = new Map(Object.entries(data.storage || {}));
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true, writable: true,
    value: data.noStorage ? {
      getItem() { throw new Error("SecurityError"); }, setItem() { throw new Error("SecurityError"); },
    } : { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) },
  });
  const asked = [], sent = [];
  const answer = mod.webServer(async (path, init) => {
    asked.push(path);
    if (data.offline || (init?.method === "POST" && data.postOffline)) throw new TypeError("Failed to fetch");
    if (init?.method === "POST") {  // the website's answer: data.posted = [status, body]
      sent.push({ path, type: init.headers["Content-Type"], body: JSON.parse(init.body) });
      return new Response(JSON.stringify(data.posted[1]), { status: data.posted[0] });
    }
    const body = data.files[path];
    return body === undefined ? new Response("{}", { status: 404 }) : new Response(JSON.stringify(body));
  });
  const out = [];
  for (const [path, opts] of data.calls) {
    try { out.push({ ok: await answer(path, opts || {}) }); } catch (e) { out.push({ error: e.message, status: e.status ?? null }); }
  }
  console.log(JSON.stringify({ out, asked, sent, storage: Object.fromEntries(store) }));
}

if (mode === "worker") {
  // R2, as its Workers API behaves (developers.cloudflare.com/r2/api/workers/workers-api-reference).
  const md5 = (bytes) => createHash("md5").update(bytes).digest("hex");
  const objects = new Map();
  const R2Object = (key, o, extra = {}) => ({
    key, size: o.bytes.length, etag: o.etag, httpEtag: `"${o.etag}"`, customMetadata: o.custom,
    writeHttpMetadata(h) { if (o.type) h.set("Content-Type", o.type); }, ...extra,
  });
  const listCalls = [];
  const bucket = {
    async head(key) { const o = objects.get(key); return o ? R2Object(key, o) : null; },
    async get(key, { onlyIf, range } = {}) {
      const o = objects.get(key);
      if (!o) return null;
      const none = onlyIf?.get?.("If-None-Match");
      if (none && none.split(",").map((s) => s.trim()).includes(`"${o.etag}"`)) return R2Object(key, o);  // no body
      let offset = 0, length = o.bytes.length;
      const want = range?.get?.("Range")?.match(/^bytes=(\d*)-(\d*)$/);
      if (want) {
        if (want[1] === "") { length = Math.min(Number(want[2]), o.bytes.length); offset = o.bytes.length - length; }
        else {
          offset = Number(want[1]);
          if (offset >= o.bytes.length) throw new Error("get: The requested range is not satisfiable (10039)");
          const end = want[2] === "" ? o.bytes.length - 1 : Math.min(Number(want[2]), o.bytes.length - 1);
          length = end - offset + 1;
        }
      }
      const part = new Blob([o.bytes.slice(offset, offset + length)]);
      return R2Object(key, o, {  // R2ObjectBody: the body once, as a stream or read whole
        body: part.stream(), range: { offset, length },
        text: () => part.text(), json: async () => JSON.parse(await part.text()), arrayBuffer: () => part.arrayBuffer(),
      });
    },
    async put(key, value, opts = {}) {
      const bytes = typeof value === "string" ? new TextEncoder().encode(value) : new Uint8Array(value);
      const meta = new TextEncoder().encode(Object.entries(opts.customMetadata || {}).flat().join("")).length;
      if (meta > 8192) throw new Error("put: metadata too large (10012)");
      if (opts.md5 && opts.md5 !== md5(bytes)) throw new Error("put: The Content-MD5 you specified did not match what we received. (10037)");
      const o = { bytes, etag: md5(bytes), type: opts.httpMetadata?.contentType, custom: opts.customMetadata || {} };
      objects.set(key, o);
      return R2Object(key, o);
    },
    async list({ prefix = "", cursor, limit, include } = {}) {
      listCalls.push({ prefix, cursor: cursor ?? null, limit, include });
      const keys = [...objects.keys()].filter((k) => k.startsWith(prefix)).sort(), from = cursor ? Number(cursor) : 0, page = 2;  // small pages: R2 may return fewer
      const objs = keys.slice(from, from + page).map((k) => {
        const o = R2Object(k, objects.get(k));
        if (!include?.includes("customMetadata")) delete o.customMetadata;
        return o;
      });
      const truncated = from + page < keys.length;
      return { objects: objs, truncated, ...(truncated && { cursor: String(from + page) }), delimitedPrefixes: [] };
    },
    async delete(keys) {
      if ((Array.isArray(keys) ? keys : [keys]).length > 1000) throw new Error("delete: at most 1000 keys");
      for (const k of Array.isArray(keys) ? keys : [keys]) objects.delete(k);
    },
  };
  for (const [k, text] of Object.entries(data.objects || {})) await bucket.put(k, new TextEncoder().encode(text), { httpMetadata: { contentType: "audio/mpeg" }, customMetadata: { md5: md5(new TextEncoder().encode(text)) } });
  if (!crypto.subtle.timingSafeEqual) {  // Workers have it; node doesn't
    crypto.subtle.timingSafeEqual = (a, b) => a.byteLength === b.byteLength && Buffer.from(a).equals(Buffer.from(b));
  }
  const answers = new Map(), later = [];
  globalThis.caches = { default: {
    async match(url) { return answers.get(url)?.clone(); }, async put(url, res) { answers.set(url, res); },
  } };
  const env = { BUCKET: bucket, WEATHER_SECONDS: "900", WEATHER_TIMEOUT_MS: "5000", ...(data.key && { PUBLISH_KEY: data.key }) };
  const fetched = [], logs = [], print = console.log;
  for (const level of ["log", "warn", "error"]) console[level] = (line) => logs.push({ level, ...JSON.parse(line) });  // the Worker logs JSON
  globalThis.fetch = async (url, init = {}) => {  // the Worker's own requests: YouTube's oEmbed, the weather
    const u = new URL(url);
    if (u.hostname === "api.open-meteo.com") {
      fetched.push({ weather: Object.fromEntries(u.searchParams), timed: init.signal instanceof AbortSignal });
      if (data.weather === "offline") throw new TypeError("fetch failed");
      return new Response(JSON.stringify(data.weather[1]), { status: data.weather[0] });
    }
    if (u.origin + u.pathname !== "https://www.youtube.com/oembed") throw new Error(`unexpected fetch ${url}`);
    const video = new URL(u.searchParams.get("url")).searchParams.get("v");
    fetched.push({ video, format: u.searchParams.get("format"), timed: init.signal instanceof AbortSignal });
    const said = data.youtube?.[video];
    if (said === "offline" || said === undefined) throw new TypeError("fetch failed");
    return new Response(typeof said[1] === "string" ? said[1] : JSON.stringify(said[1]), { status: said[0] });
  };
  const out = [];
  for (const r of data.requests) {
    const headers = new Headers(r.headers || {});
    if (r.md5 === "auto") headers.set("X-Content-MD5", md5(new TextEncoder().encode(r.body)));
    const asked = Object.assign(new Request(`https://karaoke.example${r.path}`, { method: r.method || "GET", headers, body: r.binary ? Buffer.from(r.binary, "base64") : r.body ?? null }), { cf: r.cf });
    const res = await mod.default.fetch(asked, env, { waitUntil: (p) => later.push(p) });
    await Promise.all(later);
    const body = r.method === "HEAD" ? "" : await res.text();
    out.push({ status: res.status, headers: Object.fromEntries(res.headers), body });
  }
  const text = (k) => new TextDecoder().decode(objects.get(k).bytes);
  const stored = Object.fromEntries([...objects.keys()].filter((k) => k.startsWith("requests/")).map((k) => [k, { body: JSON.parse(text(k)), meta: objects.get(k).custom }]));
  print(JSON.stringify({ out, keys: [...objects.keys()].sort(), listCalls, fetched, stored, logs }));
}
