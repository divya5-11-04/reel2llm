"use strict";
const $ = id => document.getElementById(id);
const state = { file: null, job: null, result: null, cfg: {}, pack: "" };
const SECTIONS_STORE = "reel2llm.sections";
const KEY_STORE = "reel2llm.apiKey";

// ------------------------------------------------------------------ usage counts (anonymous)
// Only an event name and where the visitor came from (?ref=linkedin), never who they are.
const REF = (new URLSearchParams(location.search).get("ref") || localStorage.getItem("r2l_ref") || "direct")
  .toLowerCase().replace(/[^a-z0-9_-]/g, "").slice(0, 32) || "direct";
localStorage.setItem("r2l_ref", REF);
function track(event) {
  try { navigator.sendBeacon("/api/event", new Blob([JSON.stringify({ event, ref: REF })], { type: "application/json" })); } catch {}
}
if (!sessionStorage.getItem("r2l_visit")) { sessionStorage.setItem("r2l_visit", "1"); track("visit"); }
// First launch from the home screen / app list. iPhones never fire "appinstalled", so this is how they're counted.
const IS_APP = matchMedia("(display-mode: standalone)").matches || navigator.standalone;
if (IS_APP && !localStorage.getItem("r2l_app_opened")) { localStorage.setItem("r2l_app_opened", "1"); track("first_app_open"); }
window.addEventListener("appinstalled", () => track("installed"));

// ------------------------------------------------------------------ boot
(async function init() {
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  try { state.cfg = await (await fetch("/api/config")).json(); } catch {}
  if (state.cfg.browser_cookies) $("loginBox").hidden = false;
  renderSections();
  $("keyHint").textContent = state.cfg.server_key
    ? "This server has a shared key with an hourly limit. Add yours to skip the limit."
    : "This server has no shared key, so Ask Claude needs yours. Get one at console.anthropic.com.";
  $("apiKey").value = localStorage.getItem(KEY_STORE) || "";

  // Arrived from the phone share sheet (/share → /?u=...) or a deep link
  const params = new URLSearchParams(location.search);
  const shared = params.get("u");
  const jobId = params.get("job");
  if (shared) { $("url").value = shared; history.replaceState(null, "", "/"); start(); }
  else if (jobId) resume(jobId);
})();

// ------------------------------------------------------------------ input
$("pasteBtn").onclick = async () => {
  try { $("url").value = (await navigator.clipboard.readText()).trim(); clearFile(); }
  catch { toast("Your browser blocked clipboard access. Paste with Ctrl+V."); }
};
$("url").addEventListener("input", () => { if ($("url").value) clearFile(); });
$("file").onchange = e => setFile(e.target.files[0]);
["dragenter", "dragover"].forEach(ev => $("drop").addEventListener(ev, e => { e.preventDefault(); $("drop").classList.add("over"); }));
["dragleave", "drop"].forEach(ev => $("drop").addEventListener(ev, e => { e.preventDefault(); $("drop").classList.remove("over"); }));
$("drop").addEventListener("drop", e => setFile(e.dataTransfer.files[0]));
document.addEventListener("paste", e => {          // paste a link anywhere on the page
  if (e.target.tagName === "INPUT") return;
  const text = e.clipboardData.getData("text");
  if (/^https?:\/\//.test(text.trim())) { $("url").value = text.trim(); clearFile(); }
});

function setFile(f) {
  if (!f) return;
  const max = (state.cfg.max_upload_mb || 150) * 1024 * 1024;
  if (f.size > max) return showError(`That file is over ${state.cfg.max_upload_mb || 150} MB.`);
  state.file = f; $("url").value = "";
  $("dropText").textContent = `🎬 ${f.name} (${(f.size / 1048576).toFixed(1)} MB)`;
  $("drop").classList.add("has");
}
function clearFile() {
  state.file = null; $("file").value = "";
  $("dropText").innerHTML = "…or drop a video file here, or <u>choose one</u>";
  $("drop").classList.remove("has");
}

// ------------------------------------------------------------------ convert
$("form").onsubmit = e => { e.preventDefault(); start(); };

async function start() {
  const fd = new FormData();
  if (state.file) fd.append("file", state.file);
  else if ($("url").value.trim()) fd.append("url", $("url").value.trim());
  else return showError("Paste a link or choose a video file.");
  fd.append("cookies_browser", $("browser").value);

  showError(""); $("result").hidden = true; $("go").disabled = true;
  setProgress(3, state.file ? "Uploading…" : "Starting…");
  try {
    const r = await fetch("/api/jobs", { method: "POST", body: fd });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || "Couldn't start.");
    state.started = j.id;
    resume(j.id);
  } catch (err) { fail(err.message); }
}

async function resume(id) {
  state.job = id;
  $("go").disabled = true;
  history.replaceState(null, "", `/?job=${id}`);
  for (;;) {
    let j;
    try {
      const r = await fetch(`/api/jobs/${id}`);
      if (r.status === 404) { history.replaceState(null, "", "/"); return fail("That result has expired. Convert the video again."); }
      j = await r.json();
    } catch { await sleep(1500); continue; }
    setProgress(j.percent, j.stage);
    if (j.status === "done") { if (state.started === id) track("convert"); return show(j.result); }
    if (j.status === "error") { history.replaceState(null, "", "/"); return fail(j.error); }
    await sleep(900);
  }
}

function setProgress(pct, label) {
  $("progress").hidden = false;
  $("barFill").style.width = `${Math.max(pct, 3)}%`;
  $("stage").textContent = label + (pct > 3 && pct < 100 ? ` · ${pct}%` : "");
}
function fail(msg) { $("progress").hidden = true; $("go").disabled = false; showError(msg); }
function showError(msg) { $("error").hidden = !msg; $("error").textContent = msg; }

// ------------------------------------------------------------------ results
function show(res) {
  state.result = res;
  setTimeout(() => sheetBlob().catch(() => {}), 0);  // warm the image for instant copying
  $("go").disabled = false; $("progress").hidden = true;
  const m = res.meta;
  const bits = [m.platform && `<b>${esc(m.platform)}</b>`, m.creator && `@${esc(m.creator)}`,
    m.duration && fmt(m.duration), m.language && `spoken: ${esc(m.language)}`,
    `${res.transcript.length} transcript lines`, `${res.frames.length} key frames`].filter(Boolean);
  $("metaLine").innerHTML = "✓ " + bits.join(" · ");
  state.pack = res.markdown;
  refreshPack();
  $("sheet").src = file("contact_sheet.png");
  $("zipLink").href = `/api/jobs/${state.job}/zip`;
  $("shareBtn").hidden = !navigator.canShare;

  $("transcript").innerHTML = res.transcript.length
    ? res.transcript.map(s => `<p><span class="ts">${fmt(s.start)}</span> ${esc(s.text)}</p>`).join("")
    : "<p class='hint'>No speech in this video.</p>";
  $("frames").innerHTML = res.frames.map((f, i) => `<figure><img loading="lazy" src="${file("frames/" + f.path)}" alt="Frame ${i + 1}">
    <figcaption><span class="ts">${i + 1} · ${fmt(f.time)}</span> ${esc(f.text || "")}</figcaption></figure>`).join("");

  $("answer").textContent = "";
  selectTab("pack");
  $("result").hidden = false;
  $("result").scrollIntoView({ behavior: "smooth", block: "start" });
}

const file = name => `/api/jobs/${state.job}/files/${name}`;
document.querySelectorAll(".tab").forEach(t => t.onclick = () => selectTab(t.dataset.tab));
function selectTab(name) {
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".panel").forEach(p => p.hidden = p.dataset.panel !== name);
}
$("again").onclick = () => { $("result").hidden = true; clearFile(); $("url").value = ""; history.replaceState(null, "", "/"); $("url").focus(); window.scrollTo({ top: 0, behavior: "smooth" }); };

// ------------------------------------------------------------------ copy / open / share
// Fetched once and kept, so a copy finishes instantly (before the new chat tab takes focus)
let sheetCache = { url: "", blob: null };
function sheetBlob() {
  const url = file("contact_sheet.png");
  if (sheetCache.url !== url) {
    const c = sheetCache = { url, ready: null, blob: fetch(url).then(r => r.blob()) };
    c.blob.then(b => { c.ready = b; }, () => {});
  }
  return sheetCache.blob;
}
async function copyImage() {
  // Hand over the real image if it's already downloaded (most reliable); Safari also accepts a promise
  const blob = sheetCache.ready && sheetCache.url === file("contact_sheet.png") ? sheetCache.ready : sheetBlob();
  await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
}
$("copyPack").onclick = async () => { await navigator.clipboard.writeText(state.pack); toast("Prompt pack copied"); };
$("copyImg").onclick = async () => {
  try { await copyImage(); toast("Frames image copied. Paste it into the chat."); }
  catch { toast("Couldn't copy the image here. Use Download .zip instead."); }
};

const OPEN = {
  claude: t => `https://claude.ai/new?q=${encodeURIComponent(t)}`,
  chatgpt: t => `https://chatgpt.com/?q=${encodeURIComponent(t)}`,
  gemini: () => "https://gemini.google.com/app",
};
// Longest prompt we put in the link. Longer links get rejected by the AI sites.
const URL_LIMIT = 12000;
const enc = t => encodeURIComponent(t).length;
// If the pack is too long for a link, drop timestamps, then trim from the end.
function fitForLink(text) {
  if (enc(text) <= URL_LIMIT) return { text, cut: false };
  const t = text.replace(/^\[\d{2}:\d{2}(?::\d{2})?\] ?/gm, "");
  const q = t.search(QUESTION_RE);
  const tail = "\n\n[...cut to fit. The full version is on my clipboard...]\n\n---\n**My question:** ";
  let body = q > 0 ? t.slice(0, q) : t;
  if (enc(body + tail) <= URL_LIMIT) return { text: body.trimEnd() + "\n\n---\n**My question:** ", cut: true };
  while (enc(body + tail) > URL_LIMIT && body.length > 200) body = body.slice(0, Math.floor(body.length * 0.9));
  return { text: body.trimEnd() + tail, cut: true };
}
const QUESTION_RE = /\n*---\s*\*\*My question:\*\*\s*$/;
const PASTE_HINT = "\n\n(📎 Press Ctrl+V now to attach the frames image, then delete this line.)";
document.querySelectorAll("[data-open]").forEach(b => b.onclick = async () => {
  const which = b.dataset.open;
  const withImg = included().includes("frames");
  const prefill = which !== "gemini";  // Gemini has no way to pre-fill a prompt from a link
  let { text, cut } = prefill ? fitForLink(state.pack) : { text: "", cut: false };
  // Finish the copy BEFORE opening the tab: once the chat tab has focus, the browser cancels clipboard writes.
  // (The click still allows a new tab for a few seconds, and copying takes a fraction of that.)
  let copied = true;
  try {
    if (!prefill || cut) await navigator.clipboard.writeText(state.pack);
    else if (withImg) {
      await copyImage();
      // The hint goes inside the message box, because that's where you'll be looking
      const q = text.search(QUESTION_RE);
      if (q > 0) text = text.slice(0, q) + PASTE_HINT + text.slice(q);
    }
  } catch { copied = false; }
  const win = window.open(OPEN[which](text), "_blank");
  if (!win) return toast("Your browser blocked the new tab. Allow pop-ups for this site.");
  if (!copied) toast("Opened, but the copy was blocked. Use 'Copy frames image' and paste it in.");
  else if (!prefill) toast("Gemini can't be pre-filled: press Ctrl+V in the chat.");
  else if (cut) toast("Long video: a shortened pack is filled in. Ctrl+V pastes the full one.");
  else if (withImg) toast("Filled in. Press Ctrl+V in the chat to attach the frames image.");
  else toast("Everything ticked is filled in. Just add your question.");
});

$("shareBtn").onclick = async () => {
  const data = { title: "Reel context pack", text: state.pack };
  if (included().includes("frames")) data.files = [new File([await sheetBlob()], "reel_frames.png", { type: "image/png" })];
  try { await navigator.share(navigator.canShare(data) ? data : { text: state.pack }); } catch {}
};

// ------------------------------------------------------------------ ask Claude
document.querySelectorAll("#presets .chip").forEach(c => c.onclick = () => { $("question").value = c.textContent; ask(); });
$("askForm").onsubmit = e => { e.preventDefault(); ask(); };

async function ask() {
  const q = $("question").value.trim();
  if (!q) return $("question").focus();
  const out = $("answer");
  out.classList.add("cursor"); out.innerHTML = ""; $("askBtn").disabled = true;
  const headers = { "Content-Type": "application/json" };
  const key = localStorage.getItem(KEY_STORE);
  if (key) headers["X-Anthropic-Key"] = key;
  try {
    const r = await fetch(`/api/jobs/${state.job}/ask`, { method: "POST", headers, body: JSON.stringify({ question: q, include: included() }) });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      if (j.need_key) $("settings").showModal();
      throw new Error(j.error || `Request failed (${r.status})`);
    }
    const reader = r.body.getReader(), dec = new TextDecoder();
    let text = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      text += dec.decode(value, { stream: true });
      out.innerHTML = markdown(text);
    }
  } catch (err) { out.innerHTML = `<span class="error">${esc(err.message)}</span>`; }
  finally { out.classList.remove("cursor"); $("askBtn").disabled = false; }
}

// ------------------------------------------------------------------ what to pass on
function savedSections() {
  try { const v = JSON.parse(localStorage.getItem(SECTIONS_STORE)); if (Array.isArray(v)) return v; } catch {}
  return (state.cfg.sections || []).filter(s => s.default).map(s => s.key);
}
function renderSections() {
  const on = new Set(savedSections());
  $("sectionBoxes").innerHTML = (state.cfg.sections || []).map(s =>
    `<label class="box" title="${esc(s.hint)}"><input type="checkbox" value="${s.key}" ${on.has(s.key) ? "checked" : ""}> ${esc(s.label)}</label>`).join("");
  $("sectionBoxes").querySelectorAll("input").forEach(i => i.onchange = () => {
    localStorage.setItem(SECTIONS_STORE, JSON.stringify(included()));
    refreshPack();
  });
  syncTimestamps();
}
const included = () => [...$("sectionBoxes").querySelectorAll("input:checked")].map(i => i.value);
function syncTimestamps() {  // timestamps only mean something with the transcript or on-screen text
  const ts = $("sectionBoxes").querySelector('input[value="timestamps"]');
  if (ts) ts.disabled = !included().some(k => k === "transcript" || k === "ocr");
}
let packSeq = 0;
async function refreshPack() {
  syncTimestamps();
  const inc = included();
  $("sheet").classList.toggle("off", !inc.includes("frames"));
  $("copyImg").hidden = !inc.includes("frames");
  if (!state.job || !state.result) return;
  const seq = ++packSeq;
  try {
    const r = await fetch(`/api/jobs/${state.job}/pack?include=${inc.join(",")}`);
    if (!r.ok || seq !== packSeq) return;
    state.pack = await r.text();
  } catch { return; }
  $("md").textContent = state.pack;
  const words = state.pack.split(/\s+/).filter(Boolean).length;
  $("packSize").textContent = `· ~${Math.round(words * 1.35).toLocaleString()} tokens of text${inc.includes("frames") ? " + 1 image" : ""}`;
}

// ------------------------------------------------------------------ settings / install
$("settingsBtn").onclick = () => $("settings").showModal();
$("saveKey").onclick = () => {
  const v = $("apiKey").value.trim();
  v ? localStorage.setItem(KEY_STORE, v) : localStorage.removeItem(KEY_STORE);
  toast(v ? "Key saved in this browser" : "Key removed");
};
let installEvt;
window.addEventListener("beforeinstallprompt", e => { e.preventDefault(); installEvt = e; $("installBtn").hidden = false; });
$("installBtn").onclick = async () => { if (!installEvt) return; installEvt.prompt(); await installEvt.userChoice; $("installBtn").hidden = true; };

// ------------------------------------------------------------------ utils
function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }
function fmt(t) { t = Math.max(0, t); return `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(Math.floor(t % 60)).padStart(2, "0")}`; }
function esc(s) { return String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
let toastTimer;
function toast(msg) { const t = $("toast"); t.textContent = msg; t.classList.add("show"); clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove("show"), 3200); }

// Tiny Markdown renderer for Claude's answers (escaped first, so it's safe)
function markdown(src) {
  const inline = s => esc(s)
    .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*])\*(?!\s)(.+?)\*/g, "$1<i>$2</i>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\[(\d{1,2}:\d{2})\]/g, '<span class="ts">[$1]</span>');
  let html = "", list = null;
  const close = () => { if (list) { html += `</${list}>`; list = null; } };
  for (const line of src.split("\n")) {
    let m;
    if ((m = line.match(/^#{1,4}\s+(.*)/))) { close(); html += `<h3>${inline(m[1])}</h3>`; }
    else if ((m = line.match(/^\s*[-*•]\s+(.*)/))) { if (list !== "ul") { close(); html += "<ul>"; list = "ul"; } html += `<li>${inline(m[1])}</li>`; }
    else if ((m = line.match(/^\s*\d+[.)]\s+(.*)/))) { if (list !== "ol") { close(); html += "<ol>"; list = "ol"; } html += `<li>${inline(m[1])}</li>`; }
    else if (!line.trim()) { close(); }
    else { close(); html += `<p>${inline(line)}</p>`; }
  }
  close();
  return html;
}
