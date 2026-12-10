// Backgrounds that move with the music, drawn by the graphics chip (WebGL). The levels come from
// the server (karaoke/visuals.py), which draws the same pictures with the same formulas into
// exported videos: change both.

const FLOOR = -60, QUIETEST = -36, SWELL = 5, STARS = 600;  // see visuals.py
export const STYLES = ["waves", "bars", "ring", "stars"];

// How loud each band of the song is at any time.
export class Levels {
  constructor(buffer, singer, strength) {
    const head = new DataView(buffer);
    const magic = String.fromCharCode(...new Uint8Array(buffer, 0, 4));
    if (magic !== "KLV1") throw new Error("These are not the song's sound levels.");
    this.fps = head.getUint16(4, true); this.bands = head.getUint16(6, true); this.frames = head.getUint32(8, true);
    const size = this.bands * this.frames;
    this.music = new Uint8Array(buffer, 12, size); this.voice = new Uint8Array(buffer, 12 + size, size);
    this.singer = singer; this.strength = strength;
    this.moved = new Float64Array(this.frames);
    for (let k = 0, at = 0; k < this.frames; k++) {
      let sum = 0;
      for (let b = 0; b < this.bands; b++) sum += this.music[k * this.bands + b];
      at += (0.25 + 1.5 * (sum / this.bands / 255) ** 2) / this.fps;
      this.moved[k] = at;
    }
  }
  clamp(k) { return Math.min(Math.max(k, 0), this.frames - 1); }
  frame(k, add, weight) {  // adds weight * the levels of frame k
    const at = this.clamp(k) * this.bands, loud = this.singer ** 2;
    for (let b = 0; b < this.bands; b++) {
      const power = 10 ** ((this.music[at + b] / 255 - 1) * -FLOOR / 10) + loud * 10 ** ((this.voice[at + b] / 255 - 1) * -FLOOR / 10);
      add[b] += weight * Math.min(1.15, Math.max(0, 1 - 10 * Math.log10(power + 1e-9) / QUIETEST)) * this.strength;
    }
  }
  at(t) {
    const k = Math.floor(t * this.fps), part = t * this.fps - k, n = this.bands;
    const now = new Float64Array(n), swell = new Float64Array(n);
    this.frame(k, now, 1 - part); this.frame(k + 1, now, part);
    const levels = Array.from(now, (x, b) => now[Math.max(0, b - 1)] * 0.25 + x * 0.5 + now[Math.min(n - 1, b + 1)] * 0.25);
    let all = 0;
    for (let x = k - SWELL + 1; x <= k + SWELL; x++) all += 1 + Math.cos(Math.PI * (x - t * this.fps) / SWELL);
    for (let x = k - SWELL + 1; x <= k + SWELL; x++) this.frame(x, swell, (1 + Math.cos(Math.PI * (x - t * this.fps) / SWELL)) / all);
    const mean = (list) => list.reduce((a, b) => a + b, 0) / list.length;
    return { levels, groups: [0, 1, 2, 3].map((g) => mean(swell.slice(g * n / 4, (g + 1) * n / 4))), beat: mean(levels.slice(0, 5)),
      flow: this.moved[this.clamp(k)] * (1 - part) + this.moved[this.clamp(k + 1)] * part };
  }
}
// Until the levels are there.
const SILENCE = { levels: new Array(32).fill(0), groups: [0, 0, 0, 0], beat: 0, flow: 0 };

export function starTable() {
  const out = new Float32Array(STARS * 4);
  for (let k = 0, seed = 7; k < out.length; k++) { seed = seed * 48271 % 2147483647; out[k] = seed / 2147483647; }
  return out;
}

const COMMON = `
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform vec2 size, reach;   // of the picture in pixels, and half of it in the drawing's units
uniform sampler2D bands;
uniform vec4 groups;
uniform float beat, flow, brightness;
const vec3 PURPLE = vec3(.50, .16, 1.), PINK = vec3(1., .20, .62), BLUE = vec3(.12, .52, 1.), VIOLET = vec3(.30, .22, 1.);
const vec3 BACK = vec3(15., 11., 26.) / 255.;
float level(float b) { vec4 v = texture2D(bands, vec2((clamp(b, 0., 31.) + .5) / 32., .5)); return (v.r * 255. + v.a) * 2. / 255.; }
float smoothLevel(float b) { b = clamp(b, 0., 31.); return mix(level(floor(b)), level(floor(b) + 1.), fract(b)); }
vec4 develop(vec3 light) {
  // A grain too fine to see, so that dark colours run into each other without steps.
  float grain = fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(.06711056, .00583715)))) - .5;
  return vec4(1. - (1. - BACK) * exp(-light * 2.5 * brightness) + grain / 255., 1.);
}
`;
const STYLE = {
  waves: `
vec3 ribbon(vec2 p, float i, float level, vec3 color) {
  float f = .95 + .28 * i, amp = .08 + .72 * level, total = 0.;
  for (int n = 0; n < 3; n++) {
    float lag = float(n) * (.16 + .05 * i);
    float a = p.x * f + flow * (.9 - .13 * i) + i * 1.7 + lag, b = p.x * .55 - flow * .37 + i * 2.1 - lag * .5;
    float sa = sin(a), ca = cos(a), sb = sin(b), cb = cos(b);
    float line = amp * sa * cb + .16 * (i - 1.5), slope = amp * (ca * cb * f - sa * sb * .55);
    float d = abs(p.y - line) / sqrt(1. + slope * slope);
    total += .9 * exp(-d * 85.) + .20 * exp(-d * 9.);
  }
  return total * (.2 + level) * color;
}
vec3 draw(vec2 p, float pixel) {
  return ribbon(p, 0., groups.x, PURPLE) + ribbon(p, 1., groups.y, PINK) + ribbon(p, 2., groups.z, BLUE) + ribbon(p, 3., groups.w, VIOLET);
}`,
  bars: `
vec3 draw(vec2 p, float pixel) {
  float out_ = abs(p.x) / reach.x, place = out_ * 32., band = min(floor(place), 31.);
  float inside = clamp((.34 - abs(place - band - .5)) / (64. / size.x) + .5, 0., 1.);
  float height = .015 + 1.1 * pow(level(band), 1.5), above = p.y + .5, up = clamp(above / 1.1, 0., 1.);
  float on = step(0., above), bar = clamp((height - above) / pixel + .5, 0., 1.) * on;
  float top = exp(-abs(height - above) * 16.) * bar;
  float mirrored = clamp((height * .45 + above) / pixel + .5, 0., 1.) * (1. - on) * max(0., .34 + above * .9);
  float near = smoothLevel(place - .5);
  float haze = .5 * near * exp(-max(0., above - 1.1 * pow(near, 1.5)) * 5. - max(0., -above) * 7.);
  float light = (bar * .55 + top * 1.1 + mirrored) * inside;
  return (light * (1. - up) + haze * .5) * PURPLE + light * up * (1. - out_) * PINK + (light * up * out_ + haze * out_ * .4) * BLUE;
}`,
  ring: `
vec3 draw(vec2 p, float pixel) {
  float r = length(p), place = abs(atan(p.x, -p.y)) / 3.14159265 * 32., band = min(floor(place), 31.);
  float off = abs(place - band - .5) * 3.14159265 / 32. * r, side = clamp(.5 + p.x * .9 / reach.x, 0., 1.);
  float beyond = r - (.40 + .14 * beat), reached = .02 + .50 * pow(level(band), 1.6);
  float spokes = clamp((.016 - off) / pixel + .5, 0., 1.) * clamp((beyond - .03) / pixel, 0., 1.) * clamp((reached + .03 - beyond) / pixel + .5, 0., 1.);
  float line = .9 * exp(-abs(beyond) * 110.) + (.10 + .35 * beat) * exp(-abs(beyond) * 7.);
  float light = spokes * (.5 + 1.1 * clamp(beyond / .5, 0., 1.)) + line;
  return light * ((1. - side) * BLUE + side * PINK + .35 * PURPLE);
}`,
  stars: `
float cloud(vec2 p, vec2 at, float wide) { vec2 d = (p - at) / vec2(1.35, 1.); return exp(-dot(d, d) / (wide * wide) * 3.); }
vec3 draw(vec2 p, float pixel) {
  return cloud(p, vec2(-.95, -.25), 1.1) * (.10 + .55 * groups.x) * PURPLE + cloud(p, vec2(.95, .30), 1.) * (.10 + .55 * groups.z) * BLUE
    + cloud(p, vec2(.1, -.75), .9) * (.10 + .55 * groups.y) * PINK;
}`,
};
const STARS_VERTEX = `
attribute vec4 star;
uniform vec2 size, reach;
uniform float beat, flow;
varying float bright, wide, tint;
void main() {
  float z = 1. - fract(star.z + flow * .09);
  vec2 p = (star.xy * 2. - 1.) * reach / (z + .08);
  wide = (.0035 + .007 * pow(1. - z, 3.)) * (1. + .6 * beat);
  bright = min(1., (1. - z) * 2.2) * min(1., z * 12.) * (.7 + .8 * beat);
  tint = star.w;
  gl_Position = vec4(p / reach, 0., 1.);
  gl_PointSize = (wide * 3. / reach.y * size.y / 2. + 1.) * 2.;
}`;
const STARS_FRAGMENT = `
varying float bright, wide, tint;
void main() {
  vec2 d = (gl_PointCoord - .5) * (wide * 3. / reach.y * size.y / 2. + 1.) * 2. * (2. * reach.y / size.y);
  vec3 light = bright * exp(-dot(d, d) / (wide * wide)) * (.75 + .25 * (tint < .5 ? BLUE : PINK));
  gl_FragColor = vec4(1. - exp(-light * 2.5 * brightness), 1.);
}`;

// Draws one style into a canvas. Throws if the browser has no WebGL.
export class Visual {
  constructor(canvas, style, width) {
    this.canvas = canvas; this.style = style; this.width = width;
    this.levels = null; this.brightness = 0.4; this.lost = false;
    const gl = this.gl = canvas.getContext("webgl", { alpha: false, antialias: false, depth: false, stencil: false });
    if (!gl) throw new Error("This browser can't draw moving backgrounds (no WebGL).");
    // A TV takes the graphics memory back when another app needs it.
    canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); this.lost = true; });
    canvas.addEventListener("webglcontextrestored", () => { this.lost = false; this.prepare(); this.draw(this.t || 0); });
    this.prepare();
  }
  prepare() {
    const gl = this.gl;
    const program = (vertex, fragment) => {
      const p = gl.createProgram();
      for (const [type, src] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
        const s = gl.createShader(type);
        gl.shaderSource(s, src); gl.compileShader(s); gl.attachShader(p, s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS) && !gl.isContextLost()) throw new Error(`Moving background: ${gl.getShaderInfoLog(s)}`);
      }
      gl.linkProgram(p);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS) && !gl.isContextLost()) throw new Error(`Moving background: ${gl.getProgramInfoLog(p)}`);
      const at = {};
      for (const u of ["size", "reach", "bands", "groups", "beat", "flow", "brightness"]) at[u] = gl.getUniformLocation(p, u);
      return { p, at };
    };
    const buffer = (data) => { const b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW); return b; };
    this.sky = program("attribute vec2 p; void main() { gl_Position = vec4(p, 0., 1.); }",
      `${COMMON}${STYLE[this.style]}
void main() { gl_FragColor = develop(draw((gl_FragCoord.xy / size * 2. - 1.) * reach, 2. * reach.y / size.y)); }`);
    this.corners = buffer(new Float32Array([-1, -1, 3, -1, -1, 3]));
    if (this.style === "stars") {
      this.points = program(STARS_VERTEX.replace("attribute", "precision highp float;\nattribute"), COMMON + STARS_FRAGMENT);
      this.stars = buffer(starTable());
    }
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    for (const [k, v] of [["MIN_FILTER", "NEAREST"], ["MAG_FILTER", "NEAREST"], ["WRAP_S", "CLAMP_TO_EDGE"], ["WRAP_T", "CLAMP_TO_EDGE"]]) {
      gl.texParameteri(gl.TEXTURE_2D, gl[`TEXTURE_${k}`], gl[v]);
    }
  }
  draw(t) {  // the picture at time t of the song
    this.t = t;
    const gl = this.gl, c = this.canvas;
    if (this.lost || !c.clientWidth) return;
    const width = Math.round(Math.min(this.width, c.clientWidth * devicePixelRatio)), height = Math.max(1, Math.round(width * c.clientHeight / c.clientWidth));
    if (c.width !== width || c.height !== height) { c.width = width; c.height = height; }
    gl.viewport(0, 0, width, height);
    const s = this.levels ? this.levels.at(t) : SILENCE, aspect = width / height;
    const reach = aspect >= 1 ? [aspect, 1] : [1, 1 / aspect];  // upright phones: all of the width
    const bytes = new Uint8Array(64);  // each level in two bytes: one is too coarse for a tall bar
    s.levels.forEach((x, b) => { const v = Math.min(65535, Math.round(Math.max(0, x) / 2 * 65280)); bytes[2 * b] = v >> 8; bytes[2 * b + 1] = v & 255; });
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.LUMINANCE_ALPHA, 32, 1, 0, gl.LUMINANCE_ALPHA, gl.UNSIGNED_BYTE, bytes);
    const use = ({ p, at }, data, n) => {
      gl.useProgram(p);
      gl.uniform2f(at.size, width, height); gl.uniform2f(at.reach, ...reach); gl.uniform1i(at.bands, 0); gl.uniform4f(at.groups, ...s.groups);
      gl.uniform1f(at.beat, s.beat); gl.uniform1f(at.flow, s.flow); gl.uniform1f(at.brightness, this.brightness);
      gl.bindBuffer(gl.ARRAY_BUFFER, data); gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, n, gl.FLOAT, false, 0, 0);
    };
    gl.disable(gl.BLEND);
    use(this.sky, this.corners, 2);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    if (this.points) {
      gl.enable(gl.BLEND); gl.blendFunc(gl.ONE_MINUS_DST_COLOR, gl.ONE);  // the light of both together
      use(this.points, this.stars, 4);
      gl.drawArrays(gl.POINTS, 0, STARS);
    }
  }
  close() { this.gl.getExtension("WEBGL_lose_context")?.loseContext(); }  // a page may only have a few
}
