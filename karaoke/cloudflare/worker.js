// The web player's Cloudflare Worker. The pages are its static assets (deployed from GitHub by
// .github/workflows/ci.yml); this serves the songs from the R2 bucket: the song list, each song's
// lyrics, music and picture, at the same paths. Karaoke on the computer publishes them
// (karaoke/web.py) with the key only it and this Worker know. No song is made or changed here.
//
// Bindings (wrangler.jsonc): BUCKET (R2); PUBLISH_KEY (secret).

const PUBLISH = "/_publish";
const LIST_PAGE = 1000;  // R2: at most 1000 a call

const problem = (status, error, extra = {}) => Response.json({ error, ...extra }, { status, headers: { "Cache-Control": "no-store" } });

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    try {
      if (url.pathname === PUBLISH || url.pathname.startsWith(`${PUBLISH}/`)) return await publish(request, env, url);
      if (request.method !== "GET" && request.method !== "HEAD") return problem(405, "This website only plays the songs.");
      return await serve(request, env, url);
    } catch (e) {
      console.error(JSON.stringify({ level: "error", message: "request failed", path: url.pathname, method: request.method, error: String(e?.stack || e) }));
      return problem(500, "Something went wrong on the website. Try again.");
    }
  },
};

// What is published (karaoke/web.py): the list, each song's lyrics, and its files.
const PUBLISHED = /^(catalog\.json|songs\/\w+\.json|media\/\w+\/(instrumental\.mp3|vocals\.mp3|levels|thumb\.jpg))$/;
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
  headers.set("Cache-Control", "no-cache");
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
      for (const o of page.objects) files[o.key] = o.customMetadata?.md5 ?? null;
      cursor = page.truncated ? page.cursor : undefined;
    } while (cursor);
    return Response.json({ files }, { headers: { "Cache-Control": "no-store" } });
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
  return problem(405, "GET /_publish, PUT /_publish/<path> or POST /_publish/delete");
}
