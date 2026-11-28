// Evo Companion UI. Talks to Python through window.pywebview.api; Python pushes state via evo.onState().
"use strict";

const $ = (id) => document.getElementById(id);
const FS = 48000;
const F_MIN = 20, F_MAX = 20000, DB_RANGE = 15, Q_MIN = 0.3, Q_MAX = 8;
const W = 1000, H = 300;

let api = null;
let S = null;                 // last snapshot from Python
let bands = [];               // the Custom EQ being edited (UI units)
let sel = 0;
let applyTimer = null, applying = false, applyQueued = false;
let pendingMode = null;
let bandsMode = null;         // which mode `bands` belongs to

// ------------------------------------------------------------------ presets --
// The headset exposes 5 writable bands (6-8 are fixed in firmware) and resets them to the
// factory Podcast values every time Custom is entered. The layout below keeps the factory shapes
// and frequencies, so presets differ only in gain and switching rewrites just a few parameters.
// Slot order (not frequency order): 600 Hz, 11 kHz, 3 kHz, 120 Hz, 1 kHz.
const FLAT = [
  { type: 13, freq: 600, q: 1.5 }, { type: 13, freq: 11000, q: 1.0 }, { type: 13, freq: 3000, q: 2.5 },
  { type: 13, freq: 120, q: 0.8 }, { type: 13, freq: 1000, q: 2.0 },
];
const byFreq = (gains120, g600, g1k, g3k, g11k) => [g600, g11k, g3k, gains120, g1k];
const GAINS = {
  "Flat":          byFreq(0, 0, 0, 0, 0),
  "Bass Boost":    byFreq(6, 1, 0, 0, 0),
  "Warm":          byFreq(3, 1.5, 0, -1.5, -2.5),
  "V-Shape":       byFreq(5, -1, -2, 2, 4),
  "Vocal Clarity": byFreq(-2, -1, 2, 3, 0),
  "Treble Air":    byFreq(0, 0, 0, 2, 5),
  "Footsteps":     byFreq(-3, -1, 1, 4, 2),
};
// Bands are shown numbered low to high whatever slot they live in.
const freqOrder = () => bands.map((b, i) => [b.freq, i]).sort((a, b) => a[0] - b[0]).map(([, i]) => i);
const presetBands = (name) => FLAT.map((b, i) => ({ ...b, gain: GAINS[name][i] }));
const TYPE_NAMES = { 13: "Peak", 10: "Low shelf", 11: "High shelf", 8: "High-pass", 7: "Low-pass", 0: "Off" };
const hasGain = (t) => t === 13 || t === 10 || t === 11;

// --------------------------------------------------------------- filter math --
function biquad({ type, freq, gain, q }) {
  const A = Math.pow(10, gain / 40), w0 = 2 * Math.PI * freq / FS;
  const c = Math.cos(w0), al = Math.sin(w0) / (2 * q), sA = 2 * Math.sqrt(A) * al;
  switch (type) {
    case 13: return [1 + al * A, -2 * c, 1 - al * A, 1 + al / A, -2 * c, 1 - al / A];
    case 10: return [A * ((A + 1) - (A - 1) * c + sA), 2 * A * ((A - 1) - (A + 1) * c), A * ((A + 1) - (A - 1) * c - sA),
                     (A + 1) + (A - 1) * c + sA, -2 * ((A - 1) + (A + 1) * c), (A + 1) + (A - 1) * c - sA];
    case 11: return [A * ((A + 1) + (A - 1) * c + sA), -2 * A * ((A - 1) + (A + 1) * c), A * ((A + 1) + (A - 1) * c - sA),
                     (A + 1) - (A - 1) * c + sA, 2 * ((A - 1) - (A + 1) * c), (A + 1) - (A - 1) * c - sA];
    case 7:  return [(1 - c) / 2, 1 - c, (1 - c) / 2, 1 + al, -2 * c, 1 - al];
    case 8:  return [(1 + c) / 2, -(1 + c), (1 + c) / 2, 1 + al, -2 * c, 1 - al];
    default: return null;
  }
}
function magDb(co, f) {
  if (!co) return 0;
  const [b0, b1, b2, a0, a1, a2] = co, w = 2 * Math.PI * f / FS;
  const c1 = Math.cos(w), s1 = Math.sin(w), c2 = Math.cos(2 * w), s2 = Math.sin(2 * w);
  const nr = b0 + b1 * c1 + b2 * c2, ni = -(b1 * s1 + b2 * s2);
  const dr = a0 + a1 * c1 + a2 * c2, di = -(a1 * s1 + a2 * s2);
  return 10 * Math.log10((nr * nr + ni * ni) / (dr * dr + di * di));
}
const fx = (f) => Math.log(f / F_MIN) / Math.log(F_MAX / F_MIN) * W;
const xf = (x) => F_MIN * Math.pow(F_MAX / F_MIN, x / W);
const gy = (g) => H / 2 - g / DB_RANGE * (H / 2);
const yg = (y) => (H / 2 - y) / (H / 2) * DB_RANGE;
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const fmtF = (f) => f >= 1000 ? `${(f / 1000).toFixed(f >= 10000 ? 1 : 2).replace(/\.?0+$/, "")} kHz` : `${Math.round(f)} Hz`;

function curvePath(list) {
  const cos = list.map(biquad);
  let d = "";
  for (let x = 0; x <= W; x += 4) {
    const f = xf(x);
    let g = 0;
    for (const co of cos) g += magDb(co, f);
    d += (x ? "L" : "M") + x.toFixed(1) + " " + gy(clamp(g, -DB_RANGE, DB_RANGE)).toFixed(1);
  }
  return d;
}

function drawGrid() {
  const g = $("eq-grid");
  let s = "";
  for (const f of [30, 50, 100, 200, 500, 1000, 2000, 5000, 10000]) {
    s += `<line x1="${fx(f)}" x2="${fx(f)}" y1="0" y2="${H}"/>`;
  }
  for (const db of [-12, -6, 0, 6, 12]) s += `<line class="${db ? "" : "zero"}" x1="0" x2="${W}" y1="${gy(db)}" y2="${gy(db)}"/>`;
  g.innerHTML = s;
  // axis labels live in HTML so they don't get stretched by the SVG aspect ratio
  const wrap = $("eq-wrap");
  wrap.querySelectorAll(".eq-axis").forEach((e) => e.remove());
  for (const f of [50, 100, 200, 500, 1000, 2000, 5000, 10000]) {
    const el = document.createElement("span");
    el.className = "eq-axis"; el.textContent = fmtF(f).replace(" kHz", "k").replace(" Hz", "");
    el.style.left = `calc(${fx(f) / 10}% + 4px)`; el.style.bottom = "4px";
    wrap.appendChild(el);
  }
  for (const db of [12, 6, -6, -12]) {
    const el = document.createElement("span");
    el.className = "eq-axis"; el.textContent = (db > 0 ? "+" : "") + db;
    el.style.left = "6px"; el.style.top = `calc(${gy(db) / 3}% - 7px)`;
    wrap.appendChild(el);
  }
}

// ------------------------------------------------------------------- EQ view --
// The real curve: your editable bands 1-5 + the mode's fixed bands 6-8 (Custom uses Music's).
function shownBands() {
  const mode = S?.headset?.mode, curves = S?.mode_curves || {};
  const fixed = curves[mode === "custom" ? "music" : mode] || curves.music || [];
  return [...bands, ...fixed.slice(bands.length)];
}
const EDITABLE = ["music", "movie", "podcast", "custom"];
function savedBands(mode) {
  const s = S?.settings || {};
  const b = mode === "custom" ? s.custom_bands : (s.mode_bands || {})[mode] || S?.signature_bands;
  return (b || presetBands("Flat")).map((x) => ({ ...x }));
}

function renderEq() {
  const list = shownBands();
  const d = curvePath(list);
  $("eq-curve").setAttribute("d", d);
  $("eq-curve-pink").setAttribute("d", d);
  $("eq-fill").setAttribute("d", d + `L${W} ${H / 2}L0 ${H / 2}Z`);
  const editable = isEditable();
  $("eq-band-curve").setAttribute("d", editable && bands[sel] ? curvePath([bands[sel]]) : "");

  const nodes = $("eq-nodes");
  if (nodes.children.length !== bands.length) {
    nodes.innerHTML = "";
    bands.forEach((_, i) => {
      const n = document.createElement("div");
      n.className = "node"; n.textContent = i + 1; n.dataset.i = i;
      attachDrag(n);
      nodes.appendChild(n);
    });
  }
  const order = freqOrder();
  [...nodes.children].forEach((n, i) => {
    const b = bands[i];
    n.textContent = order.indexOf(i) + 1;
    n.style.left = fx(b.freq) / 10 + "%";
    n.style.top = gy(hasGain(b.type) ? b.gain : 0) / 3 + "%";
    n.classList.toggle("sel", i === sel);
    n.classList.toggle("off", b.type === 0);
    n.title = `${TYPE_NAMES[b.type]} · ${fmtF(b.freq)}${hasGain(b.type) ? ` · ${b.gain > 0 ? "+" : ""}${b.gain} dB` : ""} · Q ${b.q}`;
  });
  renderEditor();
  renderChips();
}

function isEditable() { return !!S?.headset?.connected && EDITABLE.includes(S?.headset?.mode); }

function renderEditor() {
  const b = bands[sel];
  if (!b) return;
  const order = freqOrder();
  $("band-tabs").querySelectorAll("button").forEach((t, rank) => {
    t.dataset.i = order[rank];
    t.classList.toggle("sel", order[rank] === sel);
  });
  $("f-type").value = b.type;
  setRange("f-freq", fx(b.freq), 0, W); $("o-freq").textContent = fmtF(b.freq);
  setRange("f-gain", b.gain, -12, 12); $("o-gain").textContent = hasGain(b.type) ? `${b.gain > 0 ? "+" : ""}${b.gain.toFixed(1)} dB` : "—";
  $("f-gain").disabled = !hasGain(b.type);
  const qx = Math.log(b.q / Q_MIN) / Math.log(Q_MAX / Q_MIN) * 1000;
  setRange("f-q", qx, 0, 1000); $("o-q").textContent = b.q.toFixed(2);
  $("band-editor").classList.toggle("disabled", !isEditable());
}
function setRange(id, v, min, max) {
  const el = $(id);
  el.value = v;
  el.style.setProperty("--p", ((v - min) / (max - min)) * 100 + "%");
}

function renderChips() {
  const userP = S?.settings?.user_presets || {};
  const same = (a, b) => a.length === b.length && a.every((x, i) => x.type === b[i].type &&
    Math.abs(x.freq - b[i].freq) < 2 && Math.abs(x.gain - b[i].gain) < 0.11 && Math.abs(x.q - b[i].q) < 0.02);
  const items = [...Object.keys(GAINS).map((n) => ({ n, b: presetBands(n) })),
                 ...(S ? [{ n: "Signature", b: S.signature_bands }] : []),
                 ...Object.entries(userP).map(([n, b]) => ({ n, b, user: true }))];
  const key = items.map((i) => i.n).join("|");
  const chips = $("chips");
  if (chips.dataset.key !== key) {
    chips.dataset.key = key;
    chips.innerHTML = "";
    for (const it of items) {
      const c = document.createElement("button");
      c.className = "chip" + (it.user ? " user" : "");
      c.innerHTML = it.n.replace(/</g, "&lt;") + (it.user ? `<span class="x" title="Delete">✕</span>` : "");
      c.onclick = async (e) => {
        if (e.target.classList.contains("x")) {
          S = await call("delete_preset", it.n); render(); return;
        }
        if (!isEditable()) return;
        bands = it.b.map((x) => ({ ...x }));
        renderEq(); scheduleApply(0);
      };
      chips.appendChild(c);
    }
  }
  [...chips.children].forEach((c, i) => c.classList.toggle("on", isEditable() && same(bands, items[i].b)));
}

// --------------------------------------------------------------- editing ----
function attachDrag(n) {
  n.addEventListener("pointerdown", (e) => {
    if (!isEditable()) return;
    const i = +n.dataset.i;
    sel = i; n.setPointerCapture(e.pointerId); n.classList.add("drag");
    const rect = $("eq-wrap").getBoundingClientRect();
    const move = (ev) => {
      const b = bands[i];
      b.freq = Math.round(clamp(xf((ev.clientX - rect.left) / rect.width * W), F_MIN, F_MAX));
      if (hasGain(b.type)) b.gain = Math.round(clamp(yg((ev.clientY - rect.top) / rect.height * H), -12, 12) * 2) / 2;
      renderEq(); scheduleApply();
    };
    const up = () => { n.classList.remove("drag"); n.removeEventListener("pointermove", move); n.removeEventListener("pointerup", up); };
    n.addEventListener("pointermove", move); n.addEventListener("pointerup", up);
    renderEq();
  });
  n.addEventListener("wheel", (e) => {
    if (!isEditable()) return;
    e.preventDefault();
    const b = bands[+n.dataset.i];
    b.q = +clamp(b.q * (e.deltaY < 0 ? 1.12 : 1 / 1.12), Q_MIN, Q_MAX).toFixed(3);
    sel = +n.dataset.i; renderEq(); scheduleApply();
  }, { passive: false });
}

function bindEditor() {
  const tabs = $("band-tabs");
  for (let i = 0; i < FLAT.length; i++) {
    const t = document.createElement("button");
    t.textContent = i + 1; t.onclick = () => { sel = +t.dataset.i; renderEq(); };
    tabs.appendChild(t);
  }
  $("f-type").innerHTML = Object.entries(TYPE_NAMES).map(([v, n]) => `<option value="${v}">${n}</option>`).join("");
  $("f-type").onchange = (e) => { bands[sel].type = +e.target.value; renderEq(); scheduleApply(0); };
  $("f-freq").oninput = (e) => { bands[sel].freq = Math.round(xf(+e.target.value)); renderEq(); scheduleApply(); };
  $("f-gain").oninput = (e) => { bands[sel].gain = +e.target.value; renderEq(); scheduleApply(); };
  $("f-q").oninput = (e) => { bands[sel].q = +(Q_MIN * Math.pow(Q_MAX / Q_MIN, +e.target.value / 1000)).toFixed(3); renderEq(); scheduleApply(); };
  $("btn-reset").onclick = () => { bands = presetBands("Flat"); renderEq(); scheduleApply(0); };
  $("btn-save").onclick = () => {
    const chips = $("chips");
    if (chips.querySelector("input")) return;
    const inp = document.createElement("input");
    inp.className = "chip"; inp.placeholder = "Name it…"; inp.maxLength = 24;
    chips.appendChild(inp); inp.focus();
    inp.onkeydown = async (e) => {
      if (e.key === "Enter" && inp.value.trim()) { S = await call("save_preset", inp.value.trim(), bands); chips.dataset.key = ""; render(); toast(`Saved “${inp.value.trim()}”`); }
      if (e.key === "Escape" || e.key === "Enter") inp.remove();
    };
    inp.onblur = () => setTimeout(() => inp.remove(), 150);
  };
}

function scheduleApply(delay = 280) {
  if (!isEditable()) return;
  setSync("busy", "Shaping…");
  clearTimeout(applyTimer);
  applyTimer = setTimeout(doApply, delay);
}
async function doApply() {
  if (applying) { applyQueued = true; return; }
  applying = true;
  applyTimer = null;
  try {
    const snap = await call("apply_eq", bandsMode, bands.map((b) => ({ ...b })));
    if (snap) { S = snap; renderStatus(); }
    setSync("done", "Synced to headset ✓");
  } catch (e) {
    setSync("err", "Not synced");
    toast(String(e.message || e), true);
  } finally {
    applying = false;
    if (applyQueued) { applyQueued = false; doApply(); }
  }
}
function setSync(cls, text) { const s = $("sync"); s.className = "sync " + cls; s.textContent = text; }

// ------------------------------------------------------------------- modes --
async function setMode(mode, rerender = true) {
  if (!S?.headset?.connected) return toast("Headset not connected", true);
  pendingMode = mode; renderModes();
  setSync("busy", mode === "custom" ? "Loading your EQ…" : `Switching to ${mode}…`);
  try {
    S = await call("set_mode", mode);
    setSync("done", `${mode[0].toUpperCase() + mode.slice(1)} ✓`);
  } catch (e) {
    setSync("err", "Switch failed"); toast(String(e.message || e), true);
  } finally {
    pendingMode = null;
    if (rerender) render();
  }
}
// What the fixed bands 6-8 do in each mode (values read from the headset).
const MODE_INFO = {
  music: ["Music · nothing fixed on top", "Full bass. Your 5 bands shape the whole sound."],
  movie: ["Movie · fixed +3 dB dialogue lift at 4 kHz", "Your 5 bands sit on top of it."],
  podcast: ["Podcast · fixed 130 Hz bass cut", "Removes the low end for voices, so bass boosts and the slider do little here."],
  custom: ["Custom · your 4th mode", "Music's full-bass base with its own saved 5 bands, separate from Music's tuning."],
};
function renderModes() {
  const mode = S?.headset?.mode, ok = S?.headset?.connected;
  const tuned = S?.settings?.mode_bands || {};
  document.querySelectorAll(".mode").forEach((b) => {
    b.classList.toggle("on", b.dataset.mode === mode);
    b.classList.toggle("tuned", !!tuned[b.dataset.mode]);
    b.classList.toggle("pending", b.dataset.mode === pendingMode);
    b.disabled = !ok;
  });
  const wrap = $("eq-wrap"), lock = $("eq-lock");
  const editable = isEditable();
  wrap.classList.toggle("readonly", !editable);
  lock.classList.toggle("show", !editable);
  $("mode-caption").hidden = !editable;
  if (editable) {
    $("cap-title").textContent = MODE_INFO[mode][0];
    $("cap-text").textContent = MODE_INFO[mode][1];
    $("cap-btn").hidden = mode === "custom" || !tuned[mode];
  }
  if (!ok) {
    $("lock-title").textContent = S?.headset?.stale ? "Linking to your headset…" : "Waiting for your headset";
    $("lock-text").textContent = S?.headset?.stale
      ? "The control link takes about 10 seconds to wake up. Keep the app in the tray and it stays linked."
      : "Turn the Crusher Evo on and keep it paired with this PC. It will connect by itself.";
    $("lock-btn").hidden = true;
  } else {
    $("lock-title").textContent = "Tuned inside the headset";
    $("lock-text").textContent = "Switch to Custom to shape your own sound with 5 fully adjustable bands.";
    $("lock-btn").hidden = false; $("lock-btn").textContent = "Go Custom →";
  }
}

// ------------------------------------------------------------- status/hero --
function renderStatus() {
  const h = S.headset || {}, k = S.keepalive || {};
  const pill = $("link-pill");
  pill.className = "pill " + (h.connected ? "ok" : h.connecting || h.stale ? "wait" : "bad");
  $("link-text").textContent = h.connected ? "Connected" : h.connecting || h.stale ? "Linking…" : "Offline";

  document.body.classList.toggle("offline", !h.connected);
  $("hero").classList.toggle("live", !!k.active);
  $("fw-line").textContent = h.firmware ? `firmware ${h.firmware}` : (h.error || "looking for the headset…");

  const pct = h.battery;
  $("batt-pct").textContent = pct == null ? "--" : pct + "%";
  const off = 301.6 * (1 - (pct || 0) / 100);
  $("batt-ring").style.strokeDashoffset = off;
  $("batt-ring2").style.strokeDashoffset = off;
  document.querySelector(".ring").classList.toggle("low", pct != null && pct <= 20);
  $("batt-mv").textContent = h.battery_mv ? (h.battery_mv / 1000).toFixed(2) + " V" : "—";
  const r = h.rssi;
  const lvl = r == null ? 0 : r > -55 ? 4 : r > -67 ? 3 : r > -78 ? 2 : 1;
  $("rssi-bars").querySelectorAll("i").forEach((b, i) => b.classList.toggle("on", i < lvl));
  $("rssi").textContent = r == null ? "—" : `${r} dBm`;
  $("link-state").textContent = k.active ? "Held open" : "Idle · may sleep";


  document.querySelectorAll("[data-flag]").forEach((t) => {
    const v = h[t.dataset.flag];
    if (!t.matches(":active")) t.checked = !!v;
    t.disabled = !h.connected || v == null;
  });

  $("t-keepalive").checked = !!S.settings.keepalive;
  $("t-autostart").checked = !!S.settings.autostart;
  $("t-minimized").checked = !!S.settings.start_minimized;
  $("seg-signal").querySelectorAll("button").forEach((b) => b.classList.toggle("on", (b.dataset.noise === "1") === !!S.settings.keepalive_noise));
  renderKeepStatus();

  $("d-model").textContent = h.model || "—";
  $("d-serial").textContent = h.serial || "—";
  $("d-addr").textContent = h.address || "—";
}

function renderKeepStatus() {
  const k = S?.keepalive || {};
  const el = $("keep-status");
  if (k.active && !k.temporary) {
    const secs = Math.max(0, Math.floor(Date.now() / 1000 - k.since));
    const hms = secs >= 3600 ? `${Math.floor(secs / 3600)}h ${Math.floor(secs / 60) % 60}m` : secs >= 60 ? `${Math.floor(secs / 60)}m ${secs % 60}s` : `${secs}s`;
    el.innerHTML = `Stream held open · ${hms}<small>${k.device} · ${k.samplerate / 1000} kHz · ${k.noise ? "ultra-low noise" : "pure silence"}</small>`;
  } else if (k.enabled) {
    el.innerHTML = `Waiting for the headset's audio output…<small>it starts as soon as Windows lists the headphones</small>`;
  } else {
    el.innerHTML = `Off<small>Windows may put the stream to sleep and clip the start of sounds</small>`;
  }
}

function render() {
  if (!S) return;
  // Each mode has its own bands; the UI owns them once loaded (Python stores what we send).
  const mode = S.headset?.mode;
  if (EDITABLE.includes(mode) && mode !== bandsMode && !applying && !applyTimer) {
    bands = savedBands(mode); bandsMode = mode;
  } else if (!bands.length) {
    bands = savedBands("custom");
  }
  renderStatus(); renderModes(); renderEq();
}

// -------------------------------------------------------------- scope anim --
let phase = 0;
function scope() {
  const k = S?.keepalive || {};
  const live = !!k.active;
  phase = (phase + (live ? 2.2 : 0)) % 520;
  let d = "", p = "";
  for (let x = 0; x <= 400; x += 4) {
    let y = 35;
    if (live) {
      const t = x - phase + 60;                            // a soft "heartbeat" travelling across
      y -= 16 * Math.exp(-(t * t) / 120) - 7 * Math.exp(-((t - 14) * (t - 14)) / 60);
      if (k.noise) y += (Math.random() - .5) * 1.2;
    }
    d += (x ? "L" : "M") + x + " " + y.toFixed(1);
    p += (x ? "L" : "M") + x + " " + (live ? y + Math.sin(x / 9 + phase / 20) * .6 : 35).toFixed(1);
  }
  $("scope-line").setAttribute("d", d);
  $("scope-pink").setAttribute("d", p);
  $("scope-line").style.opacity = live ? 1 : .3;
  requestAnimationFrame(scope);
}

// ------------------------------------------------------------------- misc ---
function toast(msg, err = false) {
  const t = document.createElement("div");
  t.className = "toast" + (err ? " err" : ""); t.textContent = msg;
  $("toasts").appendChild(t);
  setTimeout(() => { t.style.transition = "opacity .4s"; t.style.opacity = 0; setTimeout(() => t.remove(), 400); }, 3800);
}

async function call(name, ...args) {
  if (!api) throw new Error("App backend not ready");
  try { return await api[name](...args); }
  catch (e) { throw new Error(e?.message || String(e)); }
}

function bindStatic() {
  document.querySelectorAll(".mode").forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));
  $("cap-btn").onclick = async () => {
    const mode = S?.headset?.mode;
    try {
      S = await call("reset_mode", mode);
      bands = savedBands(mode); bandsMode = mode;
      setSync("done", "Skullcandy tuning restored ✓");
    } catch (e) { toast(e.message, true); }
    render();
  };
  $("lock-btn").onclick = async () => {
    await setMode("custom", false);
    render(); scheduleApply(0);
  };
  document.querySelectorAll("[data-flag]").forEach((t) => (t.onchange = async () => {
    try { S = await call("set_flag", t.dataset.flag, t.checked); }
    catch (e) { t.checked = !t.checked; toast(e.message, true); }
    render();
  }));
  const setting = (id, name) => ($(id).onchange = async (e) => { S = await call("set_setting", name, e.target.checked); render(); });
  setting("t-keepalive", "keepalive"); setting("t-autostart", "autostart"); setting("t-minimized", "start_minimized");
  $("seg-signal").querySelectorAll("button").forEach((b) => (b.onclick = async () => { S = await call("set_setting", "keepalive_noise", b.dataset.noise === "1"); render(); }));
  setInterval(renderKeepStatus, 1000);
}

window.evo = {
  onState(snap) {
    const firstConnect = snap.headset?.connected && !S?.headset?.connected;
    S = snap; render();
    if (firstConnect) toast("Crusher Evo connected");
  },
};

// Browser preview without the Python side (open ui/index.html?mock).
function mockApi() {
  const P = (freq, gain, q) => ({ type: 13, freq, gain, q });
  const SIG = [P(600, 0, 1.5), P(11000, 3, 1), P(3000, -3, 2.5), P(120, 0, 3), P(1000, -2, 2)];
  const st = { headset: { connected: true, address: "00:11:22:33:44:55", model: "S6EVW", serial: "DEMO0000000000", firmware: "2.2.0",
      battery: 82, battery_mv: 4010, rssi: -48, preset: 0, mode: new URLSearchParams(location.search).get("mode") || "custom", bass_boost: false, enhance_3d: true, voice_prompts: true },
    keepalive: { enabled: true, noise: false, active: true, device: "Headphones (Crusher Evo)", samplerate: 48000, since: Date.now() / 1000 - 4000 },
    settings: { keepalive: true, keepalive_noise: false, autostart: false, start_minimized: false, custom_bands: presetBands("V-Shape"), mode_bands: {}, user_presets: {} },
    signature_bands: SIG, mode_curves: { music: [...SIG, P(1000, 0, .707), P(2000, 0, .707), P(4000, 0, .707)],
      movie: [...SIG, P(4000, 3, .5), P(2000, 0, .707), P(4000, 0, .707)],
      podcast: [...SIG, { type: 8, freq: 130, gain: 0, q: .75 }, { type: 8, freq: 130, gain: 0, q: .75 }, P(4000, 0, .707)] } };
  const snap = () => JSON.parse(JSON.stringify(st));
  return {
    get_state: async () => snap(),
    set_mode: async (m) => (await new Promise((r) => setTimeout(r, 500)), st.headset.mode = m, snap()),
    apply_eq: async (m, b) => (m === "custom" ? st.settings.custom_bands = b : st.settings.mode_bands[m] = b, snap()),
    reset_mode: async (m) => (delete st.settings.mode_bands[m], snap()),
    set_flag: async (n, v) => (st.headset[n] = v, snap()),
    set_setting: async (n, v) => (st.settings[n] = v, n === "keepalive" && (st.keepalive.active = v, st.keepalive.enabled = v), n === "keepalive_noise" && (st.keepalive.noise = v), snap()),
    save_preset: async (n, b) => (st.settings.user_presets[n] = b, snap()),
    delete_preset: async (n) => (delete st.settings.user_presets[n], snap()),
    minimize: async () => {}, hide: async () => {},
  };
}

async function boot() {
  if (location.search.includes("still")) document.body.classList.add("still");
  drawGrid(); bindEditor(); bindStatic(); requestAnimationFrame(scope);
  if (location.search.includes("mock")) api = mockApi();
  else await new Promise((res) => {
    if (window.pywebview?.api) return res();
    window.addEventListener("pywebviewready", res, { once: true });
  }).then(() => (api = window.pywebview.api));
  window.evo.onState(await call("get_state"));
}
boot();
