// Skullcandy Desktop Companion — UI logic.
// Polls /api/status and posts preset / heartbeat commands to /api/*.

const $ = (id) => document.getElementById(id);

const state = {};

function setStatus(text, cls) {
  const el = $("connection");
  el.textContent = text;
  el.className = "sub " + (cls || "");
}

function fmtRtt(ms) {
  if (ms == null) return "–";
  return `${ms < 20 ? ms.toFixed(1) : Math.round(ms)} ms`;
}

function render() {
  const connected = !!state.connected;

  setStatus(
    connected ? "Connected" : "Not connected – keep the headphones powered on",
    connected ? "ok" : "bad"
  );

  const batt = state.battery;
  const battEl = $("battery");
  battEl.textContent = batt == null ? "–" : `${batt}%`;
  battEl.title = batt == null ? "Battery unknown" : `Battery ${batt}%`;

  $("model").textContent = state.model || "–";
  $("firmware").textContent = state.firmware || "–";
  $("serial").textContent = state.serial || "–";

  document.querySelectorAll(".preset").forEach((btn) => {
    btn.disabled = !connected;
    btn.classList.toggle("active", state.preset != null && btn.dataset.index == state.preset);
  });

  const hbFresh = state.last_heartbeat && Date.now() / 1000 - state.last_heartbeat < 15;
  $("hb-status").textContent = hbFresh ? "alive" : state.connected ? "waiting" : "–";
  $("hb-rtt").textContent = hbFresh ? fmtRtt(state.last_heartbeat_rtt_ms) : "–";

  $("hb-now").disabled = !connected;

  $("error").textContent = connected ? "" : (state.error || "");
}

async function refreshStatus() {
  try {
    const r = await fetch("/api/status");
    if (!r.ok) throw new Error(`status ${r.status}`);
    const next = await r.json();
    Object.assign(state, next);
    render();
  } catch {
    setStatus("Companion server unreachable", "bad");
  }
}

document.querySelectorAll(".preset").forEach((btn) =>
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      await fetch("/api/preset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ index: Number(btn.dataset.index) }),
      });
      setTimeout(refreshStatus, 600);
    } finally {
      btn.disabled = false;
    }
  })
);

$("hb-now").addEventListener("click", async () => {
  $("hb-now").disabled = true;
  try {
    await fetch("/api/heartbeat", { method: "POST" });
    setTimeout(refreshStatus, 600);
  } finally {
    $("hb-now").disabled = false;
  }
});

render();
refreshStatus();
setInterval(refreshStatus, 2000);
