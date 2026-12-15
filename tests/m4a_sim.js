// Puts made-up AAC frames into an .m4a with mp4Audio of karaoke/static/app.js, for
// test_download.py: node m4a_sim.js <app.js> <JSON job: { frames: [sizes], rate, channels }>
// Prints the file as base64.
const src = require("fs").readFileSync(process.argv[2], "utf8").replace(/\r\n/g, "\n");
const code = src.slice(src.indexOf("const M4A_BITRATE"), src.indexOf("// Base64 helpers"));
const { mp4Audio } = new Function(code + "\nreturn { mp4Audio };")();
const { frames, rate, channels } = JSON.parse(process.argv[3]);
const made = frames.map((n, i) => new Uint8Array(n).fill(i % 256));
process.stdout.write(Buffer.from(mp4Audio(made, rate, channels)).toString("base64"));
