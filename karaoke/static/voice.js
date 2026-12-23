// A separate HTTPS page, so a listener's microphone never enters the karaoke player's mix.
const el = id => document.getElementById(id);
const record = el("record"), send = el("send"), permission = el("permission"), preview = el("preview");
const audience = () => permission.querySelector("input:checked")?.value;
let limit, recorder, stream, timer, recording;
const rate = 24000;

function error(e, message) {
  console.error("[radio] voice note", e.name);
  el("notice").textContent = message;
}
function time(seconds) {
  el("timer").textContent = [Math.floor(seconds / 60), seconds % 60].map(x => String(x).padStart(2, "0")).join(":");
}
function release() {
  clearInterval(timer);
  stream?.getTracks().forEach(track => track.stop());
  stream = null;
}
function reset() {
  preview.pause();
  if (preview.src) URL.revokeObjectURL(preview.src);
  preview.removeAttribute("src");
  preview.hidden = send.hidden = permission.hidden = true;
  for (const option of permission.elements) option.checked = false;
  send.textContent = "ارسال پیام";
  send.disabled = true;
  recording = null;
  time(0);
}
async function toWave(blob) {
  const context = new OfflineAudioContext(1, 1, rate);
  const decoded = await context.decodeAudioData(await blob.arrayBuffer());
  const audio = decoded.getChannelData(0);
  const length = Math.min(audio.length, limit * rate);
  const data = new ArrayBuffer(44 + length * 2);
  const v = new DataView(data);
  function tag(i, name) { for (const c of name) v.setUint8(i++, c.charCodeAt(0)); }
  tag(0, "RIFF"); v.setUint32(4, 36 + length * 2, true); tag(8, "WAVEfmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  tag(36, "data"); v.setUint32(40, length * 2, true);
  for (let i = 0; i < length; i++) v.setInt16(44 + i * 2, Math.max(-1, Math.min(1, audio[i])) * 32767, true);
  return new Blob([data], { type: "audio/wav" });
}
async function finish(blob) {
  release();
  recorder = null;
  record.setAttribute("aria-pressed", "false");
  record.disabled = true;
  try {
    recording = await toWave(blob);
    preview.src = URL.createObjectURL(recording);
    preview.hidden = send.hidden = permission.hidden = false;
    record.textContent = "ضبط دوباره";
  } catch (e) {
    record.textContent = "ضبط پیام";
    error(e, "ضبط خوانده نشد. لطفاً دوباره ضبط کنید.");
  } finally { record.disabled = false; }
}
record.onclick = async () => {
  if (recorder) {
    if (recorder.state === "recording") recorder.stop();
    return;
  }
  record.disabled = true;
  el("notice").textContent = "";
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } });
    const chunks = [];
    recorder = new MediaRecorder(stream);
    recorder.ondataavailable = e => chunks.push(e.data);
    recorder.onstop = () => finish(new Blob(chunks, { type: recorder.mimeType }));
    recorder.onerror = e => error(e.error, "ضبط متوقف شد. دوباره تلاش کنید.");
    reset();
    recorder.start();
    const start = performance.now();
    timer = setInterval(() => {
      const seconds = Math.floor((performance.now() - start) / 1000);
      time(Math.min(limit, seconds));
      if (seconds >= limit && recorder?.state === "recording") recorder.stop();
    }, 1000);
    record.textContent = "پایان ضبط";
    record.setAttribute("aria-pressed", "true");
  } catch (e) {
    release();
    recorder = null;
    error(e, "دسترسی به میکروفون را در مرورگر فعال کنید و دوباره تلاش کنید.");
  } finally { record.disabled = false; }
};
permission.onchange = () => {
  send.disabled = !audience();
  send.textContent = audience() === "producer" ? "ارسال فقط برای تهیه‌کننده" : "ارسال برای بررسی و پخش";
};
send.onclick = async () => {
  const choice = audience();
  if (!recording || !choice || send.disabled) return;
  record.disabled = permission.disabled = send.disabled = true;
  el("notice").textContent = "در حال ارسال…";
  try {
    const res = await fetch("/voice-note", { method: "POST", body: recording, headers: { "X-Voice-Consent": choice } });
    if (!res.ok || !(await res.json()).received) throw new Error("Upload");
    reset();
    el("notice").textContent = "";
    el("guide").textContent = choice === "producer"
      ? "پیام شما برای تهیه‌کننده ارسال شد و پخش نمی‌شه."
      : "پیام شما برای بررسی و پخش احتمالی به رادیو دورنا رسید.";
    record.closest("section").hidden = true;
  } catch (e) {
    record.disabled = permission.disabled = send.disabled = false;
    error(e, "پیام ارسال نشد. صدای ضبط‌شده هنوز اینجاست. دوباره تلاش کنید.");
  }
};
window.addEventListener("pagehide", release);
try {
  const res = await fetch("/voice-note", { cache: "no-store" });
  if (!res.ok) throw new Error("Inbox");
  limit = (await res.json()).seconds;
  if (!Number.isInteger(limit) || limit <= 0) throw new Error("Recording limit");
  el("guide").textContent = "حداکثر " + limit.toLocaleString("fa") + " ثانیه صحبت کنید. لطفاً اطلاعات شخصی نگویید. پیش از ارسال می‌توانید صدایتان را بشنوید.";
  record.disabled = false;
} catch (e) {
  el("guide").textContent = "";
  error(e, "صندوق پیام در دسترس نیست. کمی بعد دوباره امتحان کنید.");
}
