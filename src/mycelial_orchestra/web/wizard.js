// Kreator podlaczenia: plytka, elektrody, przejscie na zywa grzybnie.
// Stan trzyma program (wizard.py); ta strona go tylko pokazuje i wysyla polecenia.

const key = new URLSearchParams(location.search).get("k") ?? "";
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c != null && c !== false));
  return node;
};
const button = (text, onclick, props = {}) => el("button", { type: "button", onclick, ...props }, text);
const list = (steps, tag = "ol") => el(tag, {}, ...steps.map((s) => el("li", {}, s)));
const number = (value, digits) => value.toFixed(digits).replace(".", ",").replace("-", "−");

// Te same numery co w poradniku montazu i w `wizard.py`.
const WIRES = {
  1: ["ESP32: 3V3", "linia czerwona"],
  2: ["ESP32: GND", "linia niebieska"],
  3: ["ESP32: D21", "rząd 5"],
  4: ["ESP32: D22", "rząd 10"],
  5: ["ADS1115: +", "linia czerwona"],
  6: ["ADS1115: −", "linia niebieska"],
  7: ["ADS1115: D", "rząd 5"],
  8: ["ADS1115: C", "rząd 10"],
  9: ["SHT31: VCC, GND, SDA, SCL", "czerwona, niebieska, rząd 5, rząd 10"],
  10: ["opornik 10 kΩ", "linia czerwona i rząd 15"],
  11: ["drugi opornik 10 kΩ", "rząd 15 i linia niebieska"],
  12: ["kondensator „104”", "rząd 15 i linia niebieska"],
  13: ["ADS1115: niebieski pin A0", "rząd 20"],
  14: ["ADS1115: niebieski pin A1", "rząd 23"],
  15: ["ADS1115: niebieski pin A2", "rząd 26"],
  16: ["ADS1115: niebieski pin A3", "rząd 29"],
  17: ["opornik 100 kΩ", "rząd 20 i rząd 23"],
  18: ["drugi opornik 100 kΩ", "rząd 26 i rząd 29"],
  19: ["przewód", "rząd 23 i rząd 15"],
  20: ["przewód", "rząd 29 i rząd 15"],
  21: ["igła pomiarowa +", "rząd 20"],
  22: ["igła pomiarowa −", "rząd 23"],
  23: ["igła odniesienia", "rząd 15"],
};
const NEEDLES = [21, 22, 23];
const ONLY_DRY = [17, 19]; // to wyjmujemy, gdy wchodza igly

const BUSY = {
  find: "Szukam płytki. To może potrwać do 25 sekund…",
  check: "Sprawdzam połączenia…",
  switch: "Przełączam…",
};

const dialog = el("dialog", { className: "wizard", id: "wizard" });
dialog.setAttribute("aria-labelledby", "wizard-title");
const body = el("div", { className: "wizard-body" });
dialog.append(
  el("header", {},
    el("h2", { id: "wizard-title" }, "Podłącz żywą grzybnię"),
    button("Zamknij", () => dialog.close())),
  body);
document.body.append(dialog);

let W = null; // stan z programu
let shown = ""; // co juz jest na ekranie, zeby nie rysowac bez potrzeby
let failure = "";
const choice = { stage: "dry", editing: false, mains: false, stimulus: false };

async function ask(action, data = {}) {
  try {
    const reply = await fetch(`/api/wizard/${action}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Myco-Key": key },
      body: JSON.stringify(data),
    });
    const answer = await reply.json();
    if (!reply.ok) throw new Error(answer.error);
    W = answer.wizard;
    failure = "";
  } catch (error) {
    failure = error instanceof TypeError
      ? "Program nie odpowiada. Jeśli sesja się skończyła, otwórz go ponownie."
      : `Nie udało się: ${error.message}`;
  }
  render();
  return !failure;
}

// ------------------------------------------------------------------ czesci ---
function wireTable(numbers) {
  return el("table", { className: "wires" },
    el("thead", {}, el("tr", {}, ...["Nr", "Co", "Dokąd"].map((t) => el("th", { scope: "col" }, t)))),
    el("tbody", {}, ...numbers.map((n) =>
      el("tr", {}, el("td", {}, n > 20 ? "" : `${n}`), el("td", {}, WIRES[n][0]), el("td", {}, WIRES[n][1])))));
}

function command(text) {
  const copy = button("Kopiuj", async () => {
    try {
      await navigator.clipboard.writeText(text);
      copy.textContent = "Skopiowane";
    } catch { // np. na telefonie: zaznacz, zeby dalo sie skopiowac recznie
      getSelection().selectAllChildren(code);
    }
  });
  const code = el("code", {}, text);
  return el("div", { className: "command" }, code, copy);
}

function problemCard(p) {
  return el("section", { className: "card bad" },
    el("h3", {}, p.title),
    p.steps.length ? list(p.steps) : null,
    ...p.commands.map(command),
    p.link ? el("p", {}, el("a", { href: p.link[1], target: "_blank", rel: "noreferrer" }, p.link[0])) : null,
    p.wires.length ? wireTable(p.wires) : null);
}

const MARK = { ok: "✓ dobrze", warn: "! sprawdź", bad: "✗ do poprawy" };

function findingCard(f) {
  const numbers = f.level_mv == null ? null
    : `${number(f.level_mv, 2)} mV, szum ${number(f.noise_mv, 3)} mV`;
  return el("section", { className: `card ${f.status}` },
    el("p", { className: "card-head" },
      el("b", {}, f.name), el("span", { className: "mark" }, MARK[f.status])),
    el("p", {}, f.title),
    numbers ? el("p", { className: "note" }, numbers) : null,
    f.steps.length ? list(f.steps) : null,
    f.wires.length && f.status !== "ok" ? wireTable(f.wires) : null);
}

function check(id, text) {
  const box = el("input", { type: "checkbox", id: `wizard-${id}`, checked: choice[id] });
  box.onchange = () => { choice[id] = box.checked; render(true); };
  return el("label", { className: "switch" }, box, el("span", {}, text));
}

function stageChoice() {
  const option = (value, title, text) => {
    const radio = el("input", { type: "radio", name: "stage", value, id: `wizard-${value}`, checked: choice.stage === value });
    radio.onchange = () => { choice.stage = value; render(true); };
    return el("label", { className: "option" }, radio, el("span", {}, el("b", {}, title), el("br"), text));
  };
  return el("fieldset", {},
    el("legend", {}, "Co jest teraz podłączone?"),
    option("dry", "Oporniki, próba na sucho", "Zacznij od tego. Sprawdza samą elektronikę, zanim dotkniesz grzybni."),
    option("needles", "Igły w grzybni", "Gdy próba na sucho już się udała."));
}

function needleSteps() {
  return el("section", { className: "card" },
    el("h3", {}, "Jak przejść z oporników na igły"),
    list([
      "Odłącz płytkę od zasilania na czas przekładania.",
      "Wyjmij opornik 100 kΩ spomiędzy rzędów 20 i 23 oraz przewód między rzędami 23 i 15. Drugi opornik 100 kΩ zostaje.",
      "Wbij w blok trzy igły na 2–3 cm. Dwie pomiarowe w białej, zarośniętej części, 2 cm od siebie. Trzecią, odniesienia, co najmniej 5 cm od nich.",
      "Załóż krokodylki na metalowe uchwyty igieł i podłącz je według tabeli.",
      "Odłącz ładowarkę laptopa. Gdy igły są w grzybni, nic w układzie nie może być podłączone do gniazdka.",
      "Podłącz płytkę z powrotem. Od tej chwili nie dotykaj igieł.",
    ]),
    wireTable(NEEDLES));
}

// ------------------------------------------------------------------- ekrany ---
function liveView() {
  const { where, mode, stage } = W.current;
  const what = stage === "dry" ? "Program zapisuje próbę na opornikach"
    : mode === "listen" ? "Program słucha żywej grzybni" : "Program gra żywej grzybni";
  return [
    el("section", { className: "card ok" },
      el("h3", {}, what),
      el("p", {}, `Połączenie: ${where}.`),
      stage === "dry"
        ? el("p", {}, "Zostaw układ na noc, najlepiej na 12 godzin, i wyłącz usypianie laptopa. Linie na wykresach powinny być płaskie, a strażnik nie powinien zgłaszać kłopotów.")
        : el("p", {}, "Strażnik ostrzeże, gdy odpadnie igła albo zerwie się łączność. Wyłącz usypianie laptopa, bo inaczej zapis się przerwie.")),
    el("p", { className: "note" }, "Aby jeszcze raz sprawdzić igły, wróć najpierw do symulacji. To, co już nagrane, zostaje na dysku."),
    el("div", { className: "actions" },
      button("Wróć do symulacji", () => ask("simulate"), { disabled: Boolean(W.busy) })),
  ];
}

function findView() {
  const host = el("input", { type: "text", id: "wizard-host", placeholder: "192.168.1.42", inputMode: "decimal", value: choice.host ?? "" });
  host.oninput = () => { choice.host = host.value; };
  host.setAttribute("aria-label", "Adres płytki w sieci Wi-Fi");
  const form = el("form", { className: "row" }, host, el("button", { type: "submit" }, "Połącz"));
  form.onsubmit = (event) => { event.preventDefault(); ask("find", { host: host.value }); };
  return [
    el("p", {}, "Podłącz płytkę ESP32 kablem USB do komputera. Resztę zrobię sam: znajdę ją i sprawdzę, czy ma w sobie właściwy program."),
    W.problem ? problemCard(W.problem) : null,
    el("div", { className: "actions" },
      button(W.problem ? "Szukaj jeszcze raz" : "Szukaj płytki", () => ask("find"), { className: "primary", id: "wizard-find" })),
    W.ports.length > 1
      ? el("p", { className: "note" }, "Widzę kilka urządzeń USB. Sprawdź tylko jedno: ",
        ...W.ports.map((p) => button(p.label, () => ask("find", { port: p.device }))))
      : null,
    el("details", { open: Boolean(choice.wifi), ontoggle: (e) => { choice.wifi = e.target.open; } },
      el("summary", {}, "Płytka działa z powerbanku, przez Wi-Fi"),
      el("p", {}, "Poszukam jej w Twojej domowej sieci. Możesz też wpisać adres."),
      button("Szukaj w sieci Wi-Fi", () => ask("wifi")),
      form),
    el("details", {},
      el("summary", {}, "Pokaż, co z czym połączyć"),
      el("p", { className: "note" }, "Układ na próbę, z opornikami zamiast grzybni. Łącz przy odłączonym kablu USB. Rzędy to numery na płytce stykowej."),
      wireTable(Array.from({ length: 20 }, (_, i) => i + 1))),
  ];
}

function boardLine() {
  const b = W.board;
  return el("section", { className: "card ok" },
    el("p", { className: "card-head" }, el("b", {}, b.label), el("span", { className: "mark" }, "✓ znaleziona")),
    b.wifi_ip
      ? el("div", {},
        el("p", {}, `Płytka jest też w Wi-Fi pod adresem ${b.wifi_ip}. Do igieł w grzybni to lepsze połączenie: przełóż ją na powerbank i kliknij poniżej.`),
        button("Połącz przez Wi-Fi", () => ask("find", { host: b.wifi_ip })))
      : null,
    b.wifi_failed ? el("p", { className: "note" }, "Płytka nie połączyła się z Wi-Fi. Sprawdź nazwę sieci i hasło podane przy wgrywaniu programu oraz to, czy sieć działa w paśmie 2,4 GHz.") : null);
}

function checkView() {
  const bad = W.findings?.some((f) => f.status === "bad");
  return [
    boardLine(),
    W.problem ? problemCard(W.problem) : null,
    ...(W.findings ?? []).map(findingCard),
    bad ? el("p", {}, "Popraw to, co jest na czerwono, i sprawdź jeszcze raz. Przewody przekładaj przy odłączonym kablu USB.") : null,
    stageChoice(),
    choice.stage === "needles" ? needleSteps() : null,
    el("div", { className: "actions" },
      button(W.findings ? "Sprawdź jeszcze raz" : "Sprawdź połączenia",
        () => { choice.editing = false; ask("check", { stage: choice.stage }); }, { className: "primary", id: "wizard-check" }),
      button("Szukaj innej płytki", () => ask("find"))),
    el("p", { className: "note" }, "Trwa około 20 sekund. Program w tym czasie tylko słucha i nie wysyła impulsów."),
  ];
}

const filming = () => !$("film-progress").hidden;

function passedView() {
  const dry = W.stage === "dry";
  const again = button("Sprawdź jeszcze raz", () => ask("check", { stage: W.stage }));
  const head = [boardLine(), ...W.findings.map(findingCard)];
  if (dry) {
    return [
      ...head,
      el("section", { className: "card" },
        el("h3", {}, "Elektronika działa"),
        el("p", {}, "Jednej rzeczy program nie odróżni: opornika wpiętego dobrze od opornika, który w ogóle nie styka. Spójrz jeszcze na numery 17 i 18."),
        wireTable([17, 18]),
        el("p", {}, "Najpewniejszy test to nocny zapis na samych opornikach. Potem wbijesz igły.")),
      el("div", { className: "actions" },
        button("Zapisuj próbę na sucho", () => ask("switch", { mode: "listen" }), { className: "primary", id: "wizard-dry" }),
        button("Przejdź do igieł", () => { choice.stage = "needles"; choice.editing = true; render(true); }, { id: "wizard-needles-next" }),
        again),
    ];
  }
  return [
    ...head,
    el("section", { className: "card" },
      el("h3", {}, "Gotowe do przełączenia"),
      !filming() ? null
        : el("p", { className: "note" }, "Film, który teraz się robi, dokończy się sam. Znajdziesz go w folderze tamtej sesji."),
      check("mains", "Nic w układzie nie jest podłączone do gniazdka: ani laptop, ani płytka."),
      W.board.usb && W.on_mains ? el("p", { className: "alarm" }, "Laptop jest teraz na ładowarce. Odłącz ją.") : null,
      W.board.usb ? el("p", { className: "note" }, "Na baterii laptop wytrzyma kilka godzin. Do dłuższego zapisu płytka powinna działać z powerbanku, przez Wi-Fi.") : null,
      el("div", { className: "actions" },
        button("Słuchaj grzybni", () => ask("switch", { mode: "listen", no_mains: choice.mains }),
          { className: "primary", id: "wizard-listen", disabled: !choice.mains || (W.board.usb && W.on_mains === true) }),
        again),
      el("p", { className: "note" }, "To właściwy wybór dla pierwszego układu. Program zapisuje i pokazuje sygnał, ale nie wysyła impulsów.")),
    el("details", { open: Boolean(choice.play), ontoggle: (e) => { choice.play = e.target.open; } },
      el("summary", {}, "Mam już część, która wysyła impulsy, i chcę grać grzybni"),
      el("p", {}, `Pierwsza paczka jej nie zawiera. Potrzebne są: multiplekser CD74HC4067, dwie dodatkowe igły i opornik 10 kΩ w każdej linii impulsów. Schemat jest w pliku docs/hardware.md. Impulsy mają ${number(W.amplitude_v, 1)} V i program tego limitu nie zmienia.`),
      check("stimulus", "Tor impulsów jest złożony według schematu, a multimetr między igłą S− i igłą odniesienia pokazał w spoczynku mniej niż 0,05 V."),
      button("Graj grzybni", () => ask("switch", { mode: "play", no_mains: choice.mains, stimulus_ready: choice.stimulus }),
        { id: "wizard-play", disabled: !choice.mains || !choice.stimulus || (W.board.usb && W.on_mains === true) })),
  ];
}

function busyView() {
  const checking = W.busy === "check";
  return [
    el("p", { className: "busy", role: "status" }, BUSY[W.busy]),
    checking ? el("progress", { max: W.samples, value: W.progress }) : null,
    checking ? el("div", { className: "live" }, ...W.live.map((c) =>
      el("p", {}, el("b", {}, c.name), ` ${c.mv == null ? "brak danych" : `${number(c.mv, 2)} mV`}`))) : null,
    W.busy === "switch" ? null : el("div", { className: "actions" }, button("Przerwij", () => ask("cancel"))),
  ];
}

function render(force = false) {
  const open = $("wizard-open");
  if (W) {
    open.hidden = false;
    open.textContent = W.current ? "Układ podłączony" : "Podłącz grzybnię";
  }
  const now = JSON.stringify([W, failure, filming()]);
  if (!dialog.open || !W || (!force && now === shown)) return;
  shown = now;
  const passed = W.passed && !choice.editing;
  const step = !W.board ? 0 : passed && W.stage === "needles" ? 2 : 1;
  const focused = document.activeElement?.id;
  const top = body.scrollTop;
  body.replaceChildren(...[
    W.current ? null : el("ol", { className: "steps" }, ...["Płytka", "Połączenia", "Grzybnia"].map((name, i) => {
      const item = el("li", { className: i < step ? "done" : i === step ? "on" : "" }, name);
      if (i === step) item.setAttribute("aria-current", "step");
      return item;
    })),
    failure ? el("p", { className: "alarm", role: "alert" }, failure) : null,
    ...(W.busy ? busyView()
      : W.current ? liveView()
        : !W.board ? findView()
          : passed ? passedView() : checkView()),
  ].filter(Boolean));
  body.scrollTop = top;
  if (focused?.startsWith("wizard-")) $(focused)?.focus();
}

// ------------------------------------------------------------------- petla ---
let polling = false;
let retryAt = 0;

async function poll() {
  if (polling || !dialog.open) return;
  polling = true;
  await ask("state");
  // Kabel moze trafic do gniazda w kazdej chwili, wiec szukamy dalej sami.
  if (dialog.open && W && !W.busy && W.problem?.code === "no_port" && performance.now() > retryAt) {
    retryAt = performance.now() + 5000;
    await ask("find");
  }
  polling = false;
}
setInterval(poll, 500);

$("wizard-open").onclick = async () => {
  dialog.showModal();
  render(true);
  if ((await ask("state")) && !W.current && !W.board && !W.busy && !W.problem) ask("find");
};

// Po przelaczeniu strona wczytuje sie od nowa: pokaz wynik tam, gdzie kreator byl otwarty.
dialog.addEventListener("close", () => sessionStorage.removeItem("wizard"));
addEventListener("pagehide", () => { if (dialog.open) sessionStorage.setItem("wizard", "open"); });
if ((await ask("state")) && W.just_switched && sessionStorage.getItem("wizard")) {
  dialog.showModal();
  render(true);
}
