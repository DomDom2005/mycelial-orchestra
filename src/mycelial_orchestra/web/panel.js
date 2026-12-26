import { Colony } from "/colony.js";
import { concertMode } from "/concert.js";
import { filmSection } from "/film.js";
import { Orchestra } from "/orchestra.js";

const params = new URLSearchParams(location.search);
const key = params.get("k") ?? "";
const inApp = params.has("app"); // wlasne okno programu, bez paska adresu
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
const narrow = matchMedia("(max-width: 1000px)"); // ta sama granica co w panel.css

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

async function command(path, data = {}, say = note) {
  try {
    const reply = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Myco-Key": key },
      body: JSON.stringify(data),
    });
    const body = await reply.json();
    if (!reply.ok) throw new Error(body.error);
    return body;
  } catch (error) {
    say(`Nie udało się: ${error.message}`);
    return false;
  }
}

const HANDLERS = {
  hello(m) {
    S = m;
    build();
    orchestra.build(S.channels.map((c) => ({ ...c, subtitle: subtitle(c) })), S.instruments, S.orchestra);
    showNow();
    showControls();
    showTurns();
    showAlerts();
    showLog();
    showEar();
    showFilm();
    concert.hello();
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
    for (const [i, mv] of m.pulses) {
      colonies[i].pulse(mv);
      concert.pulse(i, mv);
    }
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
    concert.rhythm(m.rhythm);
  },
  result(m) {
    S.turns.push(m.turn);
    S.ear = m.ear;
    S.film = m.film;
    showFilm();
    showTurns();
    showEar();
  },
  controls(m) {
    Object.assign(S, { queue: m.queue, phrases: m.phrases, autopilot: m.autopilot, stopping: m.stopping });
    showControls();
  },
  alert(m) {
    S.alerts.push(m.alert);
    S.active = m.active;
    showNow();
    showAlerts();
    showLog();
  },
  film(m) { S.film = m.film; showFilm(); },
  orchestra(m) {
    S.orchestra = m.orchestra;
    orchestra.show(m.orchestra);
  },
  stage(m) { concert.stage(m.on); },
  notes(m) {
    playNotes(m.notes);
    concert.notes(m.notes);
  },
  reload() { events.close(); location.reload(); }, // program przeszedl do nowej sesji
  finished() {
    S.finished = true;
    if (!inApp) events.close(); // okno programu dziala dalej i czeka na film
    $("source").textContent = "Pomiar zakończony";
    $("phase").textContent = "Koniec";
    $("remaining").textContent = "Wykresy zostają na ekranie, dane są zapisane na dysku." +
      (inApp ? " Aby zagrać jeszcze raz, zamknij okno i otwórz program ponownie." : "");
    showControls();
    showFilm();
    concert.update();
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
  if (!cells.length) buildCells(S.tap_slots);
}

// Rytm z palca powtarza sie co 8 pol, wiec wystarczy pokazac pierwsze 8.
// Fraza z instrumentu ma 32 pola o roznej wysokosci, zaleznie od glosnosci.
function mini(pattern, levels = "") {
  if (pattern.startsWith("♪")) return el("span", {}, pattern.replace("♪", "♪ "));
  const n = S.tap_slots;
  if (pattern.length > n && !levels && pattern === pattern.slice(0, n).repeat(pattern.length / n)) {
    pattern = pattern.slice(0, n);
  }
  const long = pattern.length > n;
  const box = el("span", { className: long ? "mini long" : "mini", role: "img" });
  box.setAttribute("aria-label", pattern === "ai" ? "wybierze AI" : `rytm ${pattern}`);
  if (pattern === "ai") return el("span", {}, "AI");
  [...pattern].forEach((c, i) => {
    const cell = el("i", { className: c === "x" ? "x" : "" });
    if (long && c === "x") cell.style.height = `${(16 * Number(levels[i] || 9)) / 9}px`;
    box.append(cell);
  });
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
      el("td", {}, mini(t.pattern, t.levels)),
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

const sendRhythm = (text) => send("/api/rhythm", { pattern: text });
const sendPhrase = (name) => send("/api/phrase", { name });

async function send(path, data) {
  if (!(await command(path, data))) return false;
  const place = S.queue.length;
  note(S.now.waiting
    ? "Gram teraz."
    : place > 1
      ? `W kolejce na miejscu ${place}.`
      : `Przyjęte. Zagram za około ${clock(untilRhythm())}.`);
  return true;
}

$("drum").addEventListener("pointerdown", (event) => { event.preventDefault(); tap(); });
$("drum").addEventListener("keydown", (event) => {
  if (["Enter", " "].includes(event.key) && !event.repeat) { event.preventDefault(); tap(); }
});
document.addEventListener("keydown", (event) => {
  if (event.code !== "Space" || event.repeat || event.target !== document.body) return;
  if (S?.mode !== "play" || !$("tapping").open) return;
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
  $("repertoire").hidden = !S.phrases.length;
  $("chips").replaceChildren(...S.phrases.map((p) =>
    el("button", { type: "button", disabled: Boolean(S.stopping || S.finished), onclick: () => sendPhrase(p.name) },
      `♪ ${p.name} `, el("span", {}, p.key))));
  for (const id of ["drum", "ask-ai", "autopilot", "mic", "midi", "upload", "draft-play"]) $(id).disabled = Boolean(S.stopping || S.finished);
  $("stop").disabled = Boolean(S.stopping || S.finished);
  if (S.stopping) $("stop").textContent = "Kończę po tej turze…";
  showPad();
}

// ------------------------------------------------------------------ dzwiek ---
const PLAYER = 15; // kanal, na ktorym brzmi to, co zagral muzyk
let audio = null;

function voice(at, duration, frequency, volume, drum, plucked = false) {
  const gain = audio.context.createGain();
  gain.connect(audio.out);
  const end = at + duration + (drum ? 0.05 : plucked ? 0.25 : 1.2);
  gain.gain.setValueAtTime(0, at);
  gain.gain.linearRampToValueAtTime(volume, at + (drum || plucked ? 0.004 : Math.min(0.15, duration / 3)));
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
  if (!audio?.on || recorder) return; // mikrofon nie moze slyszec odpowiedzi grzybni
  const start = audio.context.currentTime + 0.05;
  for (const [t, duration, midi, velocity, channel, box = -1] of notes) {
    if (box >= 0) {
      orchestra.play(box, start + t, duration, midi, velocity);
      continue;
    }
    const drum = channel === 9;
    voice(start + t, duration, drum ? 170 : 440 * 2 ** ((midi - 69) / 12),
      (velocity / 127) * (drum ? 0.5 : channel === PLAYER ? 0.2 : 0.12), drum, channel === PLAYER);
  }
}

const click = () => { if (audio?.on) voice(audio.context.currentTime, 0.05, 240, 0.4, true); };

$("sound").onclick = () => switchSound(!audio?.on);

async function switchSound(on) {
  if (!audio) {
    const context = new AudioContext();
    const limiter = context.createDynamicsCompressor();
    limiter.connect(context.destination);
    audio = { context, out: limiter, on: false };
    orchestra.connect(context, limiter);
  }
  audio.on = on;
  await (audio.on ? audio.context.resume() : audio.context.suspend());
  $("sound").setAttribute("aria-pressed", String(audio.on));
  $("sound").textContent = audio.on ? "Wyłącz dźwięk" : "Włącz dźwięk";
  orchestra.sound(audio.on);
}

const orchestra = new Orchestra({
  root: $("orchestra"), note: $("orchestra-note"), el, command,
  listen: async () => { if (!audio?.on) await switchSound(true); },
  recording: () => Boolean(recorder),
});

// -------------------------------------------------------------- instrumenty ---
const END_SILENCE_MS = 2000;
const HINT = $("instrument-note").textContent;
const tell = (text) => { $("instrument-note").textContent = text; };
let recorder = null;
let draft = null;

// Mikrofon przegladarka daje tylko stronie z tego komputera (127.0.0.1), a nie
// z telefonu po http. Na telefonie zostaje wgranie nagrania z dyktafonu.
$("mic").hidden = !navigator.mediaDevices?.getUserMedia;
$("midi").hidden = !navigator.requestMIDIAccess;

async function upload(path, body, type) {
  tell("Rozpoznaję dźwięki…");
  try {
    const reply = await fetch(path, {
      method: "POST", headers: { "Content-Type": type, "X-Myco-Key": key }, body,
    });
    const data = await reply.json();
    if (!reply.ok) throw new Error(data.error);
    showDraft(data.phrase);
    tell(HINT);
  } catch (error) {
    tell(`Nie udało się: ${error.message}`);
  }
}

// Kazde nagranie sprowadzamy do tego samego: mono, 16 bitow, stala czestotliwosc.
async function sendRecording(blob) {
  let sound;
  try {
    sound = await new OfflineAudioContext(1, 1, S.audio_rate).decodeAudioData(await blob.arrayBuffer());
  } catch {
    tell("Nie umiem odczytać tego pliku. Spróbuj m4a, mp3 albo wav.");
    return;
  }
  const n = Math.min(sound.length, Math.floor(S.max_phrase_s * S.audio_rate));
  const pcm = new DataView(new ArrayBuffer(2 * n));
  const tracks = Array.from({ length: sound.numberOfChannels }, (_, c) => sound.getChannelData(c));
  for (let i = 0; i < n; i++) {
    const x = tracks.reduce((sum, t) => sum + t[i], 0) / tracks.length;
    pcm.setInt16(2 * i, Math.max(-1, Math.min(1, x)) * 32767, true);
  }
  await upload("/api/audio", pcm.buffer, "application/octet-stream");
}

$("mic").onclick = async () => {
  if (recorder) { stopRecording(); return; }
  let stream;
  try {
    // ulepszacze mowy tna wybrzmiewanie strun, wiec je wylaczamy
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
    });
  } catch {
    tell(inApp
      ? "Nie mogę włączyć mikrofonu. Sprawdź, czy jest podłączony. Potem otwórz Ustawienia Windows, Prywatność i zabezpieczenia, " +
        "Mikrofon, i zezwól na mikrofon aplikacjom klasycznym."
      : "Przeglądarka blokuje mikrofon. Kliknij ikonę po lewej stronie adresu, zezwól na mikrofon i spróbuj jeszcze raz.");
    return;
  }
  const chunks = [];
  const context = new AudioContext();
  const analyser = context.createAnalyser();
  context.createMediaStreamSource(stream).connect(analyser);
  recorder = new MediaRecorder(stream);
  recorder.ondataavailable = (event) => chunks.push(event.data);
  const limit = setTimeout(stopRecording, 60000);
  const watch = setInterval(listen, 50);
  recorder.onstop = () => {
    clearTimeout(limit);
    clearInterval(watch);
    stream.getTracks().forEach((track) => track.stop());
    context.close();
    const type = recorder.mimeType;
    recorder = null;
    showRecording(false);
    sendRecording(new Blob(chunks, { type }));
  };
  const samples = new Float32Array(analyser.fftSize);
  const started = performance.now();
  let peak = 0, room = 0, startedPlaying = 0, loudAt = 0;
  function listen() {
    analyser.getFloatTimeDomainData(samples);
    const level = Math.sqrt(samples.reduce((sum, x) => sum + x * x, 0) / samples.length);
    $("level").value = Math.min(1, level * 5);
    const now = performance.now();
    if (now - started < 400) { room = Math.max(room, level); return; }
    if (!startedPlaying && level > Math.max(3 * room, 0.004)) startedPlaying = loudAt = now;
    if (!startedPlaying) return;
    peak = Math.max(peak, level);
    if (level > Math.max(1.5 * room, 0.04 * peak)) loudAt = now;
    if (now - loudAt > END_SILENCE_MS || now - startedPlaying > S.max_phrase_s * 1000) stopRecording();
  }
  recorder.start();
  showRecording(true);
};

const stopRecording = () => { if (recorder?.state === "recording") recorder.stop(); };

function showRecording(on) {
  $("mic").classList.toggle("on", on);
  $("mic").replaceChildren(el("b", {}, on ? "Słucham…" : "Nagraj gitarę"),
    el("span", {}, on ? "kliknij, żeby skończyć" : "przez mikrofon"));
  $("level").hidden = !on;
  if (on) tell("Graj. Dwie sekundy ciszy kończą frazę.");
}

$("upload").onchange = async (event) => {
  const [file] = event.target.files;
  if (file) await sendRecording(file);
  event.target.value = "";
};

// --- pianino MIDI: fraza zaczyna sie pierwszym klawiszem, konczy cisza ---
let piano = null; // { notes, held, start, last } biezacej frazy

$("midi").onclick = async () => {
  let access;
  try {
    access = await navigator.requestMIDIAccess();
  } catch {
    $("midi").replaceChildren(el("b", {}, "Pianino zablokowane"), el("span", {}, inApp ? "Windows nie dał dostępu" : "przeglądarka nie dała dostępu"));
    tell(inApp
      ? "Nie mogę otworzyć MIDI. Zamknij inne programy muzyczne, podłącz pianino jeszcze raz i kliknij ten przycisk ponownie."
      : "Przeglądarka blokuje MIDI. Kliknij ikonę klawiszy po prawej stronie paska adresu albo ikonę " +
      "po lewej stronie adresu i zezwól na MIDI. Potem kliknij ten przycisk jeszcze raz, a jeśli to nie pomoże, odśwież stronę.");
    return;
  }
  const connect = () => {
    const inputs = [...access.inputs.values()].filter((i) => i.state !== "disconnected");
    for (const input of inputs) input.onmidimessage = onMidi;
    $("midi").setAttribute("aria-pressed", String(inputs.length > 0));
    $("midi").replaceChildren(
      el("b", {}, inputs.length ? "Pianino gotowe" : "Nie widzę pianina"),
      el("span", {}, inputs.length ? inputs.map((i) => i.name).join(", ") : "podłącz kabel i włącz je"));
    if (inputs.length) tell("Graj na pianinie. Dwie sekundy ciszy kończą frazę.");
  };
  access.onstatechange = connect;
  connect();
};

function onMidi({ data: [status, note, velocity], timeStamp }) {
  const kind = status & 0xf0;
  if ((kind !== 0x90 && kind !== 0x80) || (status & 0x0f) === 9 || S?.mode !== "play") return;
  if (S.stopping || S.finished) return;
  const down = kind === 0x90 && velocity > 0;
  if (!piano) {
    if (!down) return;
    piano = { notes: [], held: new Map(), start: timeStamp, last: timeStamp };
    piano.timer = setInterval(checkPiano, 100);
  }
  piano.last = timeStamp;
  release(note, timeStamp);
  if (down) piano.held.set(note, [timeStamp, velocity]);
  tell(`Słucham pianina: ${piano.notes.length + piano.held.size} dźwięków…`);
}

function release(note, at) {
  const held = piano.held.get(note);
  if (!held) return;
  piano.held.delete(note);
  piano.notes.push([(held[0] - piano.start) / 1000, (at - held[0]) / 1000, note, held[1]]);
}

function checkPiano() {
  const now = performance.now();
  const done = !piano.held.size && now - piano.last > END_SILENCE_MS;
  if (!done && now - piano.start < S.max_phrase_s * 1000) return;
  clearInterval(piano.timer);
  for (const note of [...piano.held.keys()]) release(note, now);
  const { notes } = piano;
  piano = null;
  upload("/api/notes", JSON.stringify({ notes }), "application/json");
}

// --- co program uslyszal ---
function showDraft(phrase) {
  draft = phrase;
  $("draft").hidden = !phrase;
  if (!phrase) return;
  $("draft-text").replaceChildren("Usłyszałem ", el("b", {}, phrase.key),
    `, uderzeń: ${phrase.strokes}, ${fmt(phrase.duration)} s`);
  drawRoll($("draft-roll"), phrase);
}

function drawRoll(canvas, phrase) {
  const [w, h] = [canvas.clientWidth, canvas.clientHeight];
  const ratio = devicePixelRatio || 1;
  canvas.width = Math.round(w * ratio);
  canvas.height = Math.round(h * ratio);
  const g = canvas.getContext("2d");
  g.scale(ratio, ratio);
  const roll = h - 34;
  const pitches = phrase.notes.map((n) => n[2]);
  const low = Math.min(...pitches) - 1;
  const high = Math.max(...pitches) + 1;
  const row = Math.min(9, roll / (high - low + 1));
  // Nuty i impulsy maja wspolna os czasu, wiec impuls lezy pod swoja nuta.
  const span = Math.max(phrase.duration, (phrase.pattern.lastIndexOf("x") + 1) * phrase.step);
  for (const [t, duration, pitch, velocity] of phrase.notes) {
    g.fillStyle = `rgb(91 141 239 / ${0.35 + (0.65 * velocity) / 127})`;
    g.fillRect((t / span) * w, ((high - pitch) / (high - low + 1)) * roll,
      Math.max(3, (duration / span) * w - 1), row);
  }
  // na dole impulsy dla grzybni: wysokosc to sila, szerokosc to dlugosc
  const slot = (phrase.step / span) * w;
  g.fillStyle = "#34313f";
  g.fillRect(0, h - 1, w, 1);
  g.fillStyle = "#d08a1c";
  [...phrase.pattern].forEach((c, i) => {
    if (c !== "x") return;
    const height = (22 * Number(phrase.levels[i])) / 9;
    g.fillRect(i * slot, h - 1 - height, (slot * 0.8 * Number(phrase.tones[i])) / 9, height);
  });
  canvas.setAttribute("aria-label",
    `Nuty frazy i impulsy dla grzybni, ${phrase.strokes} uderzeń, ${phrase.key}`);
}

$("draft-play").onclick = async () => { if (await sendPhrase(draft.name)) showDraft(null); };
$("draft-drop").onclick = () => showDraft(null);
$("draft-hear").onclick = async () => {
  if (!audio?.on) await switchSound(true);
  playNotes(draft.notes.map((n) => [...n, PLAYER]));
};

// -------------------------------------------------------------------- film ---
const film = filmSection({ $, key, command, inApp, onPlay: () => { if (audio?.on) switchSound(false); } });
const showFilm = () => film.show(S.film, S.finished);

// ---------------------------------------------------------- tryb koncertowy ---
const concert = concertMode({
  $, el, key, command, inApp, still, tap, pattern,
  state: () => S,
  colonies: () => colonies,
  remaining: () => clock(S.turn[S.now.phase] - phaseOffset()),
  lost: connectionLost,
  soundOn: () => { if (!audio?.on) switchSound(true); },
  tapping: () => Boolean(tapping),
});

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
  // W waskim oknie rysunek jest niski, zeby zmiescil sie nad przyciskami.
  const compact = narrow.matches;
  const columns = !compact ? Math.min(4, n) : w / n >= 84 ? n : Math.ceil(n / 2);
  const rows = Math.ceil(n / columns);
  const tile = w / columns;
  const radius = Math.min(tile * 0.45, compact ? 90 : 190);
  const height = 2 * radius + (compact ? 50 : 58);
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
    const y = height * Math.floor(i / columns) + radius + (compact ? 8 : 14);
    colony.draw(g, x, y, radius, ratio, now, still.matches);
    g.textAlign = "center";
    g.fillStyle = "#ece8e1";
    g.font = `600 ${compact ? 13 : 14}px system-ui, sans-serif`;
    g.fillText(colony.name, x, y + radius + 16);
    const trouble = broken.get(colony.name);
    g.fillStyle = trouble ? "#eb6263" : "#a7a2b0";
    g.font = `${compact ? 11 : 13}px system-ui, sans-serif`;
    g.fillText(trouble ? "⚠ sprawdź pudełko" : subtitle(S.channels[i]), x, y + radius + (compact ? 31 : 34), tile - 4);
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
  if (!concert.open) drawStage(now);
  if (now - slowAt > 120) {
    slowAt = now;
    measure();
    if (concert.open) return; // panelu i tak nie widac
    charts.forEach(drawChart);
    showTip();
  }
}
requestAnimationFrame(frame);
