// Album: dawne sesje do posluchania i zapisania w MP3. Tylko czyta.
const params = new URLSearchParams(location.search);
const key = params.get("k") ?? "";
const inApp = params.has("app");
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const GONE = "Program już nie działa. Otwórz go ponownie, a album wróci.";

const trackUrl = (id, save = false) =>
  `/album.mp3?id=${encodeURIComponent(id)}&k=${encodeURIComponent(key)}${save ? "&save=1" : ""}`;

// ---------------------------------------------------------------- budowa ---
const status = el("p", { className: "note" });
status.setAttribute("role", "status");
const audio = el("audio", { controls: true, hidden: true });
const player = el("footer", { className: "album-player", hidden: true }, status, audio);
const body = el("div", { className: "album-body" });
const close = el("button", { type: "button" }, "Zamknij");
const dialog = el("dialog", { id: "album" },
  el("header", {}, el("h2", {}, "Album sesji"), close), body, player);
dialog.setAttribute("aria-label", "Album sesji");
document.body.append(dialog);

let playing = null; // sesja w odtwarzaczu
let busy = false; // program przygotowuje nagranie
let liveWasOn = false; // dzwiek na zywo wylaczony na czas odsluchu
let rows = new Map();

const say = (text) => {
  status.textContent = text;
  player.hidden = !text && audio.hidden;
};

// ----------------------------------------------------------------- teksty ---
const DATE = new Intl.DateTimeFormat("pl", {
  day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit",
});
const PLURAL = new Intl.PluralRules("pl");
const turns = (n) => `${n} ${{ one: "tura", few: "tury" }[PLURAL.select(n)] ?? "tur"}`;

function hours(seconds) {
  const minutes = Math.round(seconds / 60);
  if (minutes < 1) return `${Math.round(seconds)} s`;
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")} min`;
}

function music(seconds) {
  const s = Math.round(seconds);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

const STATE = {
  recording: ["Nagrywa się. Posłuchasz jej, gdy się skończy.", ""],
  cut: ["Zapis się urwał. Posłuchasz tego, co zdążyło się nagrać.", ""],
  short: ["Za krótka, żeby coś zagrać.", ""],
  dry: ["Próba bez grzybni, na samej elektronice. Nie ma tu muzyki.", ""],
  broken: ["Nie umiem odczytać tej sesji, pliki są uszkodzone.", "bad"],
};

function details(s) {
  const kind = { true: "symulator", false: s.live ? "prawdziwa grzybnia" : "prawdziwy układ" }[s.simulated];
  return [kind, s.recorded_s && `${hours(s.recorded_s)} pomiaru`, s.turns && turns(s.turns),
    s.music_s >= 1 && `${music(s.music_s)} muzyki`].filter(Boolean).join(" · ");
}

// ------------------------------------------------------------------ lista ---
function makeRow(s) {
  const title = DATE.format(new Date(s.created));
  const ready = s.state === "done" || s.state === "cut";
  const text = el("div", {}, el("b", {}, title), el("p", { className: "note" }, details(s)));
  text.title = s.folder;
  if (STATE[s.state]) {
    const [words, tone] = STATE[s.state];
    text.append(el("p", { className: `state ${tone}` }, words));
  }
  const root = el("li", { className: "album-row" }, text);
  if (ready) {
    const listen = el("button", { type: "button", onclick: () => toggle(s, title) }, "Posłuchaj");
    const save = el("button", { type: "button", onclick: () => saveTrack(s) }, "Zapisz MP3");
    listen.setAttribute("aria-label", `Posłuchaj sesji: ${title}`);
    save.setAttribute("aria-label", `Zapisz MP3 z sesji: ${title}`);
    root.append(el("div", { className: "album-actions" }, listen, save));
    rows.set(s.id, { root, listen, save, title });
  }
  return root;
}

async function load() {
  if (!rows.size) body.replaceChildren(el("p", { className: "note" }, "Przeglądam sesje…"));
  let sessions;
  try {
    const reply = await fetch(`/api/album?k=${encodeURIComponent(key)}`);
    const data = await reply.json();
    if (!reply.ok) throw new Error(data.error);
    sessions = data.sessions;
  } catch (error) {
    body.replaceChildren(el("p", { className: "note" },
      error instanceof TypeError ? GONE : `Nie udało się: ${error.message}`));
    return;
  }
  rows = new Map();
  body.replaceChildren(
    el("p", { className: "note" },
      "Gra ta sama orkiestra, co w panelu, tylko co najmniej 30 razy szybciej. Stuknięcia to rytm, który dostała grzybnia."),
    sessions.length
      ? el("ul", {}, ...sessions.map(makeRow))
      : el("p", { className: "note" }, "Nie ma tu jeszcze żadnej sesji."));
  showButtons();
}

function showButtons() {
  for (const [id, row] of rows) {
    const on = id === playing && !audio.paused;
    row.root.classList.toggle("on", id === playing);
    row.listen.textContent = on ? "Pauza" : "Posłuchaj";
    row.listen.disabled = row.save.disabled = busy;
  }
}

// ---------------------------------------------------------------- odsluch ---
// Pierwsze pytanie o nagranie kaze programowi je zlozyc. Odtwarzacz nie
// pokazalby bledu, wiec pytamy sami, o jeden bajt.
async function prepare(id) {
  busy = true;
  showButtons();
  say("Przygotowuję nagranie. Przy długiej sesji to może potrwać kilkanaście sekund…");
  try {
    const reply = await fetch(trackUrl(id), { headers: { Range: "bytes=0-0" } });
    if (!reply.ok) throw new Error((await reply.json()).error);
    say("");
    return true;
  } catch (error) {
    say(error instanceof TypeError ? GONE : `Nie udało się: ${error.message}`);
    return false;
  } finally {
    busy = false;
    showButtons();
  }
}

async function toggle(s, title) {
  if (playing === s.id && !audio.error) {
    if (audio.paused) audio.play(); else audio.pause();
    return;
  }
  audio.pause();
  if (!(await prepare(s.id)) || !dialog.open) return;
  playing = s.id;
  audio.src = trackUrl(s.id);
  audio.hidden = false;
  audio.setAttribute("aria-label", `Sesja: ${title}`);
  say(`Gra sesja: ${title}`);
  try {
    await audio.play();
  } catch (error) {
    // telefon po dlugim skladaniu nagrania chce jeszcze jednego dotkniecia
    if (error.name === "NotAllowedError") say(`Gotowe: ${title}. Naciśnij odtwarzanie.`);
  }
}

async function saveTrack(s) {
  if (!(await prepare(s.id))) return;
  const link = el("a", { href: trackUrl(s.id, true), download: "" });
  link.click();
  say(inApp ? "Nagranie gotowe. Wybierz w okienku, gdzie je zapisać." : "Nagranie gotowe. Plik trafi do pobranych.");
}

// Nuty z biezacego pomiaru nie moga grac razem z nagraniem.
const live = $("sound");
const liveOn = () => live.getAttribute("aria-pressed") === "true";
audio.addEventListener("play", () => {
  if (liveOn()) { liveWasOn = true; live.click(); }
  showButtons();
});
for (const event of ["pause", "ended"]) audio.addEventListener(event, showButtons);
audio.addEventListener("error", () => {
  if (!playing) return;
  playing = null;
  audio.hidden = true;
  say("Odtwarzanie się przerwało. Spróbuj jeszcze raz.");
  showButtons();
});

$("album-open").onclick = () => { dialog.showModal(); load(); };
close.onclick = () => dialog.close();
dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
dialog.addEventListener("close", () => {
  audio.pause();
  if (liveWasOn && !liveOn()) live.click();
  liveWasOn = false;
});
