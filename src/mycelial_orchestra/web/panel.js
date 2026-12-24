import { Colony } from "/colony.js";

const key = new URLSearchParams(location.search).get("k") ?? "";
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
// Dodanie zera zamienia "minus zero" na zwykle zero.
const round = (value, digits) => Number(value.toFixed(digits)) + 0;
const fmt = (value, digits = 1) =>
  round(value, digits).toFixed(digits).replace(".", ",").replace("-", "−");
const signed = (value, digits = 1) => (round(value, digits) > 0 ? "+" : "") + fmt(value, digits);
const still = matchMedia("(prefers-reduced-motion: reduce)");

const PHASES = ["baseline", "stimulus", "listen", "rest"];
const PHASE_TEXT = {
  baseline: "Cisza przed rytmem",
  stimulus: "Gra rytm",
  listen: "Słucham odpowiedzi",
  rest: "Przerwa",
};
const WHO = {
  human: "człowiek", thompson: "AI", ucb: "AI", random: "los",
  probe: "powtórka", none: "cisza", ucho: "ucho",
};
// Przy ilu miliwoltach odchylenia pudelko swieci pelnym swiatlem.
const FULL_GLOW_MV = 4;
// Ponizej tego odchylenia nie swieci wcale: tyle samo robia kontrole.
const DIM_MV = 0.3;

let S = null; // stan pomiaru, taki jak w wiadomosci "hello" z serwera
let colonies = [];
let charts = [];
let heardAt = 0;

// ------------------------------------------------------------- polaczenie ---
const events = new EventSource(`/events?k=${encodeURIComponent(key)}`);
events.onmessage = (event) => {
  const message = JSON.parse(event.data);
  heardAt = performance.now();
  (HANDLERS[message.type] ?? (() => {}))(message);
};
events.onerror = () => {
  if (S?.finished) return;
  $("source").textContent = "Brak połączenia z programem. Próbuję ponownie…";
  $("source").classList.add("lost");
};

async function command(path, data = {}) {
  try {
    const reply = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Myco-Key": key },
      body: JSON.stringify(data),
    });
    const body = await reply.json();
    if (!reply.ok) throw new Error(body.error);
    return true;
  } catch (error) {
    note(`Nie udało się: ${error.message}`);
    return false;
  }
}

const HANDLERS = {
  hello(m) {
    S = m;
    build();
    showNow();
    showControls();
    showTurns();
    showAlerts();
    showLog();
    showEar();
    $("source").classList.remove("lost");
    $("source").textContent = S.finished
      ? "Pomiar zakończony"
      : S.simulated
        ? `Symulator, czas ${S.speed === 1 ? "rzeczywisty" : `${S.speed}× szybszy`}`
        : "Prawdziwy układ, na żywo";
  },
  block(m) {
    const keep = 2 * turnLength() * S.rate;
    S.history.t.push(...m.t);
    m.v.forEach((row, i) => S.history.v[i].push(...row));
    const extra = S.history.t.length - keep;
    if (extra > 0) {
      S.history.t.splice(0, extra);
      S.history.v.forEach((v) => v.splice(0, extra));
    }
    S.now = m.now;
    for (const [i, mv] of m.pulses) colonies[i].pulse(mv);
    showNow();
  },
  turn() { S.rhythm = null; },
  waiting() { S.now.waiting = true; showNow(); },
  rhythm(m) {
    S.rhythm = m.rhythm;
    S.marks.push(m.rhythm);
    S.queue = m.queue;
    note("");
    showControls();
  },
  result(m) {
    S.turns.push(m.turn);
    S.ear = m.ear;
    showTurns();
    showEar();
  },
  controls(m) {
    Object.assign(S, { queue: m.queue, autopilot: m.autopilot, stopping: m.stopping });
    showControls();
  },
  alert(m) {
    S.alerts.push(m.alert);
    S.active = m.active;
    showNow();
    showAlerts();
    showLog();
  },
  notes(m) { playNotes(m.notes); },
  finished() {
    S.finished = true;
    events.close();
    $("source").textContent = "Pomiar zakończony";
    $("phase").textContent = "Koniec";
    $("remaining").textContent = "Wykresy zostają na ekranie, dane są zapisane na dysku.";
    showControls();
  },
};

// ------------------------------------------------------------------ czasy ---
const turnLength = () => PHASES.reduce((sum, p) => sum + S.turn[p], 0);

// Ile sekund sygnalu minelo w tej fazie; miedzy paczkami danych zgadujemy z zegara.
function phaseOffset() {
  const guess = ((performance.now() - heardAt) / 1000) * S.speed;
  const ahead = S.now.waiting || S.finished ? 0 : Math.min(guess, S.speed * 0.6);
  return Math.min(S.turn[S.now.phase] ?? Infinity, S.now.offset + ahead);
}

function clock(seconds) {
  const s = Math.max(0, Math.round(seconds / S.speed));
  if (s < 60) return `${s} s`;
  if (s >= 600) return `${Math.round(s / 60)} min`;
  return `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
}

const turnsRun = () => S.mode !== "listen";
const connectionLost = () => S.active.some((a) => a.key === "connection");

function untilRhythm() {
  const { phase } = S.now;
  if (!phase) return 0;
  const left = S.turn[phase] - phaseOffset();
  if (phase === "baseline") return left;
  const after = PHASES.slice(PHASES.indexOf(phase) + 1).reduce((sum, p) => sum + S.turn[p], 0);
  return left + after + S.turn.baseline;
}

function showNow() {
  const { phase, waiting, temperature, humidity } = S.now;
  $("temperature").textContent = temperature == null ? "–" : `${fmt(temperature)}°C`;
  $("humidity").textContent = humidity == null ? "–" : `${Math.round(humidity)}%`;
  if (S.finished) return;
  if (connectionLost()) {
    $("phase").textContent = "Brak łączności z układem";
    $("remaining").textContent = turnsRun()
      ? "Łączę się ponownie. Przerwana tura zagra od początku."
      : "Łączę się ponownie.";
  } else if (!turnsRun()) {
    $("phase").textContent = phase ? "Sam nasłuch, bez rytmów" : "Czekam na dane";
  } else if (waiting) {
    $("phase").textContent = "Grzybnia czeka na rytm";
    $("remaining").textContent = "Zapis trwa. Wystukaj coś i wyślij.";
  } else {
    $("phase").textContent = PHASE_TEXT[phase] ?? "Czekam na dane";
  }
}

// ------------------------------------------------------------ budowa strony ---
function build() {
  colonies = S.channels.map((c, i) => new Colony(c.name, c.group, i + 1));
  const total = turnLength();
  for (const span of $("track").querySelectorAll("span")) {
    span.style.flex = `${S.turn[span.dataset.phase] / total} 1 0`;
  }
  $("track").hidden = !turnsRun();
  $("pad").hidden = S.mode !== "play";
  $("ear").hidden = !S.ear;
  $("turns-title").parentElement.hidden = !turnsRun();
  if (S.ear) $("turns-note").textContent = "Siła odpowiedzi w odchyleniach od typowej tury.";
  charts = S.channels.map((c, i) => makeChart(c, i));
  $("charts").replaceChildren(...charts.map((c) => c.root));
  if (!cells.length) buildCells(S.slots);
}

function mini(pattern) {
  const box = el("span", { className: "mini", role: "img" });
  box.setAttribute("aria-label", pattern === "ai" ? "wybierze AI" : `rytm ${pattern}`);
  if (pattern === "ai") return el("span", {}, "AI");
  for (const c of pattern) box.append(el("i", { className: c === "x" ? "x" : "" }));
  return box;
}

// Opornik nazywa sie tak samo jak jego grupa: nie powtarzamy tego dwa razy.
const subtitle = (channel) => (channel.label === channel.name ? "" : channel.label);

const controlsMean = (response) => {
  const values = Object.entries(response).filter(([g]) => g !== "live").map(([, z]) => z);
  return values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
};

function showTurns() {
  const rows = S.turns.slice(S.ear ? -4 : -6).reverse().map((t) => {
    const live = t.response.live;
    const control = controlsMean(t.response);
    return el("tr", {},
      el("td", {}, mini(t.pattern)),
      el("td", {}, WHO[t.agent] ?? t.agent),
      el("td", {}, live == null ? "–" : signed(live)),
      el("td", {}, control == null ? "–" : signed(control)));
  });
  if (!rows.length) {
    rows.push(el("tr", {}, el("td", { colSpan: 4, className: "note" }, "Pierwsza tura jeszcze trwa.")));
  }
  $("turns").replaceChildren(...rows);
}

function showAlerts() {
  $("alerts").replaceChildren(...S.active.map((a) =>
    el("div", { className: `alert ${a.level}` }, el("b", {}, a.title), el("p", {}, a.message))));
}

function sessionTime(t) {
  const h = Math.floor(t / 3600);
  return `${h} h ${String(Math.floor((t % 3600) / 60)).padStart(2, "0")} m`;
}

function showLog() {
  $("log-empty").hidden = S.alerts.length > 0;
  $("log").replaceChildren(...S.alerts.slice(-12).reverse().map((a) =>
    el("li", {}, el("time", {}, sessionTime(a.t_s)),
      el("div", {}, el("b", {}, a.title), el("p", {}, a.message)))));
}

function showEar() {
  if (!S.ear) return;
  const labels = Object.fromEntries(S.channels.map((c) => [c.group, c.label]));
  $("ear-board").replaceChildren(...Object.entries(S.ear.score).map(([group, [hits, tries]]) => {
    const fill = el("i");
    fill.style.width = `${tries ? (100 * hits) / tries : 0}%`;
    const chance = el("u", { title: "tyle dałoby zgadywanie na ślepo" });
    chance.style.left = `${100 * S.ear.chance}%`;
    return el("div", { className: "ear-row" },
      el("span", {}, labels[group]),
      el("span", { className: "score" }, el("b", {}, `${hits}`), ` z ${tries}`),
      el("div", { className: `bar ${group === "live" ? "live" : ""}` }, fill, chance));
  }));
  const last = S.ear.last;
  if (!last) {
    $("ear-last").textContent = "Najpierw dwie rundy nauki, potem zgadywanie. Kreska pokazuje ślepy traf.";
    return;
  }
  const guess = last.guesses.live;
  $("ear-last").replaceChildren("Zagrano ", mini(last.truth),
    ...(guess ? [", żywa grzybnia podpowiedziała ", mini(guess), guess === last.truth ? " ✓ trafione" : " ✗ pudło"] : []));
}

// -------------------------------------------------------- wystukiwanie rytmu ---
const TAP_SLOT_MS = 350;
let cells = [];
let tapping = null;

function buildCells(n) {
  cells = Array.from({ length: n }, (_, i) => {
    const cell = el("button", { type: "button" });
    cell.setAttribute("aria-label", `pole ${i + 1}`);
    cell.setAttribute("aria-pressed", "false");
    cell.onclick = () => {
      if (tapping) return;
      setCell(i, cell.getAttribute("aria-pressed") !== "true");
      showPad();
    };
    return cell;
  });
  $("cells").replaceChildren(...cells);
}

const setCell = (i, on) => cells[i].setAttribute("aria-pressed", String(on));
const pattern = () =>
  cells.map((c) => (c.getAttribute("aria-pressed") === "true" ? "x" : ".")).join("");
const note = (text) => { $("pad-note").textContent = text; };

function showPad() {
  const ready = pattern().includes("x") && !tapping && !S.stopping && !S.finished;
  $("send").disabled = !ready;
  $("wipe").disabled = !ready;
}

// Pierwsze stukniecie to pole 1, kazde nastepne trafia do najblizszego pola.
function tap() {
  const now = performance.now();
  $("drum").classList.add("hit");
  setTimeout(() => $("drum").classList.remove("hit"), 90);
  navigator.vibrate?.(12);
  click();
  if (!tapping) {
    cells.forEach((_, i) => setCell(i, false));
    note("");
    tapping = { start: now };
    $("drum-hint").textContent = "Stukaj dalej…";
    requestAnimationFrame(followTaps);
  }
  const slot = Math.round((now - tapping.start) / TAP_SLOT_MS);
  if (slot < cells.length) setCell(slot, true);
  showPad();
}

function followTaps() {
  const slot = (performance.now() - tapping.start) / TAP_SLOT_MS;
  cells.forEach((c, i) => c.classList.toggle("now", i === Math.round(slot)));
  if (slot < cells.length - 0.4) {
    requestAnimationFrame(followTaps);
    return;
  }
  tapping = null;
  cells.forEach((c) => c.classList.remove("now"));
  $("drum-hint").textContent = "Popraw pola albo wystukaj jeszcze raz";
  showPad();
}

async function sendRhythm(text) {
  if (!(await command("/api/rhythm", { pattern: text }))) return;
  const place = S.queue.length;
  note(S.now.waiting
    ? "Gram teraz."
    : place > 1
      ? `W kolejce na miejscu ${place}.`
      : `Przyjęte. Zagram za około ${clock(untilRhythm())}.`);
}

$("drum").addEventListener("pointerdown", (event) => { event.preventDefault(); tap(); });
$("drum").addEventListener("keydown", (event) => {
  if (["Enter", " "].includes(event.key) && !event.repeat) { event.preventDefault(); tap(); }
});
document.addEventListener("keydown", (event) => {
  if (event.code !== "Space" || event.repeat || event.target !== document.body) return;
  if (S?.mode !== "play") return;
  event.preventDefault();
  tap();
});
$("send").onclick = () => sendRhythm(pattern());
$("ask-ai").onclick = () => sendRhythm("ai");
$("wipe").onclick = () => { cells.forEach((_, i) => setCell(i, false)); note(""); showPad(); };
$("autopilot").onchange = (event) => command("/api/autopilot", { on: event.target.checked });
$("stop").onclick = () => command("/api/stop");

function showControls() {
  $("autopilot").checked = S.autopilot;
  const box = $("queue");
  box.hidden = !S.queue.length || S.finished;
  $("footer").hidden = S.mode !== "play" || S.finished;
  if (S.finished) {
    note("");
    $("phone").hidden = true;
  }
  if (S.queue.length) {
    box.replaceChildren("Czekają:", ...S.queue.map(mini),
      el("button", { type: "button", onclick: () => command("/api/clear") }, "Usuń wszystkie"));
  }
  for (const id of ["drum", "ask-ai", "autopilot"]) $(id).disabled = Boolean(S.stopping || S.finished);
  $("stop").disabled = Boolean(S.stopping || S.finished);
  if (S.stopping) $("stop").textContent = "Kończę po tej turze…";
  showPad();
}

// ------------------------------------------------------------------ dzwiek ---
let audio = null;

function voice(at, duration, frequency, volume, drum) {
  const gain = audio.context.createGain();
  gain.connect(audio.out);
  const end = at + duration + (drum ? 0.05 : 1.2);
  gain.gain.setValueAtTime(0, at);
  gain.gain.linearRampToValueAtTime(volume, at + (drum ? 0.003 : Math.min(0.15, duration / 3)));
  gain.gain.exponentialRampToValueAtTime(0.0001, end);
  for (const [type, ratio, detune] of drum
    ? [["sine", 1, 0]]
    : [["triangle", 1, -4], ["sine", 1, 5], ["sine", 2, 0]]) {
    const osc = audio.context.createOscillator();
    osc.type = type;
    osc.frequency.setValueAtTime(frequency * ratio, at);
    if (drum) osc.frequency.exponentialRampToValueAtTime(frequency / 2.5, at + 0.08);
    osc.detune.value = detune;
    osc.connect(gain);
    osc.start(at);
    osc.stop(end);
  }
}

function playNotes(notes) {
  if (!audio?.on) return;
  const start = audio.context.currentTime + 0.05;
  for (const [t, duration, midi, velocity, channel] of notes) {
    const drum = channel === 9;
    voice(start + t, duration, drum ? 170 : 440 * 2 ** ((midi - 69) / 12),
      (velocity / 127) * (drum ? 0.5 : 0.12), drum);
  }
}

const click = () => { if (audio?.on) voice(audio.context.currentTime, 0.05, 240, 0.4, true); };

$("sound").onclick = async () => {
  if (!audio) {
    const context = new AudioContext();
    const limiter = context.createDynamicsCompressor();
    limiter.connect(context.destination);
    audio = { context, out: limiter, on: false };
  }
  audio.on = !audio.on;
  await (audio.on ? audio.context.resume() : audio.context.suspend());
  $("sound").setAttribute("aria-pressed", String(audio.on));
  $("sound").textContent = audio.on ? "Wyłącz dźwięk" : "Włącz dźwięk";
};

// ----------------------------------------------------------------- telefon ---
fetch(`/phone.svg?k=${encodeURIComponent(key)}`).then((reply) => {
  if (!reply.ok || S?.finished || matchMedia("(pointer: coarse)").matches) return;
  $("phone").hidden = false;
  $("phone").onclick = () => {
    $("qr").src = `/phone.svg?k=${encodeURIComponent(key)}`;
    $("phone-dialog").showModal();
  };
});

// ----------------------------------------------------------------- wykresy ---
let pointer = null; // czas pod kursorem, wspolny dla wszystkich wykresow

function makeChart(channel, index) {
  const canvas = el("canvas", { tabIndex: 0, role: "img" });
  const value = el("output");
  const root = el("div", { className: "chart" },
    el("header", {}, el("div", {}, el("b", {}, channel.name), " ", el("span", {}, subtitle(channel))), value),
    canvas);
  const chart = { root, canvas, value, channel, index };
  canvas.addEventListener("pointermove", (event) => {
    const box = canvas.getBoundingClientRect();
    const part = (event.clientX - box.left - AXIS) / (box.width - AXIS);
    pointer = part < 0 ? null : { part: Math.min(1, part), x: event.clientX, y: event.clientY };
  });
  canvas.addEventListener("pointerleave", () => { pointer = null; });
  canvas.addEventListener("keydown", (event) => {
    const step = { ArrowLeft: -0.01, ArrowRight: 0.01 }[event.key];
    if (!step) return;
    event.preventDefault();
    const box = canvas.getBoundingClientRect();
    const part = Math.min(1, Math.max(0, (pointer?.part ?? 1) + step));
    pointer = { part, x: box.left + AXIS + part * (box.width - AXIS), y: box.top + 20 };
  });
  canvas.addEventListener("blur", () => { pointer = null; });
  return chart;
}

const AXIS = 34;

const median = (values) => {
  const v = values.filter((x) => x != null).sort((a, b) => a - b);
  return v.length ? v[v.length >> 1] : 0;
};

function niceStep(range) {
  const raw = range / 2;
  const power = 10 ** Math.floor(Math.log10(raw));
  return power * [1, 2, 5, 10].find((m) => m * power >= raw * 0.7);
}

let scaleMv = 1;
let middles = [];

function measure() {
  const { t, v } = S.history;
  if (!t.length) return;
  middles = v.map(median);
  // Odpadnieta elektroda ma setki miliwoltow: nie moze splaszczyc reszty.
  const broken = new Set(S.active.map((a) => a.key.split(":")[1]).filter(Boolean));
  let top = 1;
  v.forEach((row, i) => {
    if (broken.has(S.channels[i].name)) return;
    for (const x of row) if (x != null) top = Math.max(top, Math.abs(x - middles[i]));
  });
  scaleMv += (top * 1.08 - scaleMv) * 0.3;
  const recent = Math.max(1, Math.round(S.rate * 5));
  const quiet = S.now.phase === "stimulus" || (S.now.phase === "listen" && S.now.offset <= S.guard_s);
  v.forEach((row, i) => {
    const now = median(row.slice(-recent)) - middles[i];
    const known = row.length && row[row.length - 1] != null;
    colonies[i].target = quiet || !known || broken.has(S.channels[i].name) ? 0 : Math.min(1, Math.max(0, Math.abs(now) - DIM_MV) / FULL_GLOW_MV) ** 0.8;
    colonies[i].now = known ? now : null;
    charts[i].value.textContent = known ? `${signed(now, 2)} mV` : "brak danych";
  });
}

function drawChart(chart) {
  const { canvas, channel, index } = chart;
  const [w, h] = [canvas.clientWidth, canvas.clientHeight];
  const ratio = devicePixelRatio || 1;
  if (canvas.width !== Math.round(w * ratio)) {
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
  }
  const g = canvas.getContext("2d");
  g.setTransform(ratio, 0, 0, ratio, 0, 0);
  g.clearRect(0, 0, w, h);
  const { t, v } = S.history;
  if (!t.length) return;
  const span = 2 * turnLength();
  const end = t[t.length - 1];
  const bottom = h - 18;
  const X = (time) => AXIS + ((time - end + span) / span) * (w - AXIS);
  const Y = (mv) => bottom / 2 - (mv / scaleMv) * (bottom / 2 - 4);

  g.font = "11px system-ui, sans-serif";
  g.fillStyle = "#a7a2b0";
  g.strokeStyle = "#2c2a36";
  g.lineWidth = 1;
  const step = niceStep(scaleMv);
  g.textAlign = "right";
  g.textBaseline = "middle";
  for (const mv of [-step, 0, step]) {
    const y = Math.round(Y(mv)) + 0.5;
    g.beginPath();
    g.moveTo(AXIS, y);
    g.lineTo(w, y);
    g.stroke();
    g.fillText(fmt(mv, step < 1 ? 1 : 0), AXIS - 6, y);
  }
  g.textBaseline = "alphabetic";
  g.fillText("teraz", w, h - 3);
  g.textAlign = "left";
  g.fillText(`${clock(span)} temu`, AXIS, h - 3);

  g.save();
  g.beginPath();
  g.rect(AXIS, 0, w - AXIS, bottom);
  g.clip();
  g.strokeStyle = "#5b8def";
  g.lineWidth = 2;
  for (const mark of S.marks) {
    if (mark.end < end - span || !mark.pattern.includes("x")) continue;
    const slots = mark.pattern.length * S.repeats;
    for (let i = 0; i < slots; i++) {
      if (mark.pattern[i % mark.pattern.length] !== "x") continue;
      const time = mark.t + i * S.slot_s;
      if (time > end) break;
      g.beginPath();
      g.moveTo(X(time), bottom);
      g.lineTo(X(time), bottom - 9);
      g.stroke();
    }
  }
  const row = v[index];
  g.strokeStyle = channel.group === "live" ? "#d08a1c" : "#8f8a9b";
  g.lineJoin = "round";
  g.beginPath();
  let pen = false;
  for (let i = 0; i < t.length; i++) {
    if (row[i] == null || (i && t[i] - t[i - 1] > 2.5 / S.rate)) pen = false;
    if (row[i] == null) continue;
    g[pen ? "lineTo" : "moveTo"](X(t[i]), Y(row[i] - middles[index]));
    pen = true;
  }
  g.stroke();
  // slad impulsow: rytm i minuta po nim
  g.fillStyle = "rgb(27 26 34 / .62)";
  for (const mark of S.marks) {
    if (mark.pattern.includes("x")) g.fillRect(X(mark.t), 0, X(mark.t + S.turn.stimulus + S.guard_s) - X(mark.t), bottom - 10);
  }
  g.restore();
  if (pointer) {
    const x = AXIS + pointer.part * (w - AXIS);
    g.strokeStyle = "#a7a2b0";
    g.lineWidth = 1;
    g.beginPath();
    g.moveTo(x, 0);
    g.lineTo(x, bottom);
    g.stroke();
  }
}

function showTip() {
  const tip = $("tip");
  const { t, v } = S.history;
  if (!pointer || !t.length) { tip.hidden = true; return; }
  const span = 2 * turnLength();
  const time = t[t.length - 1] - span * (1 - pointer.part);
  let i = t.findIndex((x) => x >= time);
  if (i < 0) i = t.length - 1;
  if (Math.abs(t[i] - time) > span / 50) { tip.hidden = true; return; }
  tip.replaceChildren(el("p", { className: "note" }, `${clock(t[t.length - 1] - t[i])} temu`),
    ...S.channels.map((c, k) => el("div", { className: c.group === "live" ? "live" : "" },
      el("b", {}, v[k][i] == null ? "brak" : `${signed(v[k][i] - middles[k], 2)} mV`),
      el("span", { className: "note" }, c.name))));
  tip.hidden = false;
  const box = tip.getBoundingClientRect();
  tip.style.left = `${Math.min(innerWidth - box.width - 8, pointer.x + 14)}px`;
  tip.style.top = `${Math.max(8, Math.min(innerHeight - box.height - 8, pointer.y - box.height / 2))}px`;
}

// ------------------------------------------------------------------- scena ---
let lastSlot = -1;

function drawStage(now) {
  const canvas = $("stage");
  const w = canvas.parentElement.clientWidth;
  const n = colonies.length;
  const columns = w < 480 ? Math.min(2, n) : Math.min(4, n);
  const rows = Math.ceil(n / columns);
  const tile = w / columns;
  const radius = Math.min(tile * 0.45, 190);
  const height = 2 * radius + 58;
  const ratio = Math.min(2, devicePixelRatio || 1);
  if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(rows * height * ratio)) {
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(rows * height * ratio);
    canvas.style.height = `${rows * height}px`;
  }
  const g = canvas.getContext("2d");
  g.setTransform(ratio, 0, 0, ratio, 0, 0);
  g.clearRect(0, 0, w, rows * height);
  const broken = new Map(S.active.filter((a) => a.key.includes(":")).map((a) => [a.key.split(":")[1], a]));
  colonies.forEach((colony, i) => {
    const x = tile * ((i % columns) + 0.5);
    const y = height * Math.floor(i / columns) + radius + 14;
    colony.draw(g, x, y, radius, ratio, now, still.matches);
    g.textAlign = "center";
    g.fillStyle = "#ece8e1";
    g.font = "600 14px system-ui, sans-serif";
    g.fillText(colony.name, x, y + radius + 16);
    const trouble = broken.get(colony.name);
    g.fillStyle = trouble ? "#eb6263" : "#a7a2b0";
    g.font = "13px system-ui, sans-serif";
    g.fillText(trouble ? "⚠ sprawdź pudełko" : subtitle(S.channels[i]), x, y + radius + 34);
  });
}

// Blysk igiel w rytm uderzen, ktore wlasnie graja.
function followRhythm() {
  if (S.now.phase !== "stimulus" || !S.rhythm) { lastSlot = -1; return; }
  const { pattern: p } = S.rhythm;
  const slot = Math.floor(phaseOffset() / S.slot_s);
  if (slot === lastSlot || slot >= p.length * S.repeats) return;
  lastSlot = slot;
  if (p[slot % p.length] === "x") colonies.forEach((c) => c.hit());
}

function showProgress() {
  if (!turnsRun() || !S.now.phase) return;
  const { phase } = S.now;
  for (const span of $("track").querySelectorAll("span")) span.classList.toggle("on", span.dataset.phase === phase);
  const before = PHASES.slice(0, PHASES.indexOf(phase)).reduce((sum, p) => sum + S.turn[p], 0);
  $("head").style.left = `${(100 * (before + phaseOffset())) / turnLength()}%`;
  if (!S.now.waiting && !S.finished && !connectionLost()) {
    $("remaining").textContent = `jeszcze ${clock(S.turn[phase] - phaseOffset())}`;
  }
}

let slowAt = 0;
function frame(now) {
  requestAnimationFrame(frame);
  if (!S) return;
  if (S.now.phase) {
    followRhythm();
    showProgress();
  }
  drawStage(now);
  if (now - slowAt > 120) {
    slowAt = now;
    measure();
    charts.forEach(drawChart);
    showTip();
  }
}
requestAnimationFrame(frame);
