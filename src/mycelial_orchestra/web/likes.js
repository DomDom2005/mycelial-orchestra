// Ekran "Co polubiła grzybnia". Liczy serwer (preferences.py), tu tylko rysujemy.
const key = new URLSearchParams(location.search).get("k") ?? "";
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const fmt = (value) => (Number(value.toFixed(1)) + 0).toFixed(1).replace(".", ",").replace("-", "−");
const times = (n) => (n === 1 ? "1 raz" : `${n} razy`);
const REFRESH_MS = 15000;

const MARK = { yes: "✓", no: "–", careful: "⚠", wait: "…" };
const SHAPES = ["ring", "diamond", "square"]; // znaczniki kontroli rozni ksztalt, nie sam kolor

let chosen = "";
let box = "";
let timer = 0;
let shown = "";
let asked = 0;

$("likes-open").onclick = () => {
  $("likes").showModal();
  load();
  timer = setInterval(load, REFRESH_MS);
};
$("likes").addEventListener("close", () => clearInterval(timer));
$("likes-set").onchange = (event) => { chosen = event.target.value; box = ""; load(); };
$("likes-box").onchange = (event) => { box = event.target.value; load(); };

async function load() {
  const mine = ++asked;
  if (!shown) message("Liczę…");
  let data;
  try {
    const reply = await fetch(`/api/likes?k=${encodeURIComponent(key)}&set=${encodeURIComponent(chosen)}&box=${encodeURIComponent(box)}`);
    data = await reply.json();
    if (!reply.ok) throw new Error(data.error);
  } catch (error) {
    if (mine !== asked) return;
    // zakonczony program juz nie odpowiada; ostatni wynik zostaje na ekranie
    if (!shown) {
      message(error instanceof TypeError
        ? "Program już nie działa. Otwórz go ponownie, żeby zobaczyć wynik."
        : `Nie udało się: ${error.message}`);
    }
    return;
  }
  if (mine !== asked) return; // w tym czasie wybrano inne dane
  const text = JSON.stringify(data);
  if (text === shown) return;
  shown = text;
  show(data);
}

const message = (text) => $("likes-body").replaceChildren(el("p", { className: "note" }, text));

function show(d) {
  $("likes-choice").hidden = d.sets.length < 2;
  $("likes-set").replaceChildren(...d.sets.map((s) =>
    el("option", { value: s.id, selected: s.id === d.set }, s.label)));
  $("likes-boxes").hidden = !d.boxes.length;
  $("likes-box").replaceChildren(
    el("option", { value: "" }, "średnia z żywych"),
    ...d.boxes.map((name) => el("option", { value: name, selected: name === d.box }, name)));
  const parts = [];
  if (d.simulated) {
    parts.push(el("p", { className: "likes-sim" }, el("b", {}, "To symulator, nie grzyb. "),
      "Te upodobania wylosował program. O prawdziwej grzybni nic nie mówią."));
  }
  parts.push(verdict(d.verdict));
  if (d.phrases.length) parts.push(ranking(d));
  if (d.rare.length) parts.push(rare(d));
  if (d.phrases.length) parts.push(days(d));
  parts.push(about(d));
  $("likes-body").replaceChildren(...parts);
}

const verdict = (v) => el("div", { className: `likes-verdict ${v.tone}` },
  el("span", { className: "likes-mark", ariaHidden: "true" }, MARK[v.tone]),
  el("div", {}, el("h3", {}, v.title), el("p", {}, v.text)));

// Wzor rytmu; osiem pol powtorzonych cztery razy pokazujemy raz.
function mini(pattern, levels) {
  const short = pattern.slice(0, 8);
  if (!levels && pattern === short.repeat(pattern.length / 8)) pattern = short;
  const long = pattern.length > 8;
  const box = el("span", { className: long ? "mini long" : "mini", role: "img" });
  box.setAttribute("aria-label", `rytm ${pattern}`);
  [...pattern].forEach((c, i) => {
    const cell = el("i", { className: c === "x" ? "x" : "" });
    if (long && c === "x") cell.style.height = `${(16 * Number(levels[i] || 9)) / 9}px`;
    box.append(cell);
  });
  return box;
}

function ranking(d) {
  const values = d.phrases.flatMap((p) => [p.mean, ...Object.values(p.controls).filter((v) => v != null)]);
  // Kreski niepewnosci moga wystawac: bez tego trzy tury splaszczylyby reszte.
  const top = Math.max(1, ...values) * 1.25;
  const bottom = Math.min(0, ...values) * 1.25;
  const X = (v) => (100 * (Math.min(top, Math.max(bottom, v)) - bottom)) / (top - bottom);
  const rows = d.phrases.map((p) => {
    const bar = el("i", { className: "likes-bar" });
    bar.style.left = `${Math.min(X(0), X(p.mean))}%`;
    bar.style.width = `${Math.abs(X(p.mean) - X(0))}%`;
    const reach = el("i", { className: "likes-reach" });
    reach.style.left = `${X(p.low)}%`;
    reach.style.width = `${X(p.high) - X(p.low)}%`;
    const zero = el("i", { className: "likes-zero" });
    zero.style.left = `${X(0)}%`;
    const dots = d.groups.map((g, i) => {
      if (p.controls[g.group] == null) return "";
      const dot = el("i", { className: `likes-dot ${SHAPES[i]}` });
      dot.style.left = `${X(p.controls[g.group])}%`;
      return dot;
    });
    const plot = el("div", { className: "likes-plot", role: "img" }, bar, reach, zero, ...dots);
    const spoken = [`żywa grzybnia ${fmt(p.mean)}, pewne w granicach od ${fmt(p.low)} do ${fmt(p.high)}`,
      ...d.groups.filter((g) => p.controls[g.group] != null).map((g) => `${g.label} ${fmt(p.controls[g.group])}`)].join("\n");
    plot.title = spoken;
    plot.setAttribute("aria-label", spoken);
    const tag = p.stands > 0 ? "▲ wyraźnie mocniej niż reszta" : p.stands < 0 ? "▼ wyraźnie słabiej niż reszta" : "";
    return el("li", {},
      el("div", { className: "likes-name" }, el("b", {}, p.name), mini(p.pattern, p.levels),
        el("small", {}, `${times(p.turns)}${p.ai ? `, z tego ${p.ai} z wyboru AI` : ""}`)),
      plot,
      el("div", { className: "likes-value" }, el("b", {}, fmt(p.mean)), el("small", {}, tag)));
  });
  return el("section", {},
    el("h3", {}, "Siła reakcji na frazę"),
    el("p", { className: "likes-legend" },
      el("span", {}, el("i", { className: "swatch" }), "żywa grzybnia"),
      el("span", {}, el("i", { className: "reach" }), "tu pewnie leży prawdziwa wartość"),
      ...d.groups.map((g, i) => el("span", {}, el("i", { className: `likes-dot ${SHAPES[i]}` }), g.label))),
    el("ol", { className: "likes-rows" }, ...rows),
    el("p", { className: "note" }, "0 znaczy: tak jak w ciszy. 1 znaczy: o tyle mocniej, ile sygnał zwykle waha się sam z siebie. " +
      "Im krótsza kreska, tym pewniejszy wynik."));
}

const rare = (d) => el("details", { className: "likes-rare" },
  el("summary", {}, `Za mało powtórek, żeby ocenić: ${d.rare.length}`),
  el("ul", {}, ...d.rare.map((p) => el("li", {}, el("b", {}, p.name), " ", mini(p.pattern, p.levels),
    el("small", {}, ` ${p.turns} z ${d.need}`)))));

function days(d) {
  const section = el("section", {}, el("h3", {}, "Dzień po dniu"), verdict(d.change));
  if (d.days.length < 2) return section;
  const top = Math.max(1, ...d.phrases.flatMap((p) => p.days.map((x) => x?.mean ?? 0)));
  const cell = (x) => {
    if (!x) return el("td", { className: "none", title: "tego dnia nie grała" }, "·");
    const td = el("td", { title: `średnia z tur: ${x.n}` }, fmt(x.mean), el("small", {}, `${x.n}×`));
    td.style.setProperty("--heat", `${Math.round(75 * Math.min(1, Math.max(0, x.mean / top)))}%`);
    return td;
  };
  const word = (t) => (t == null ? "za mało tur" : t > 0 ? "▲ coraz mocniej" : t < 0 ? "▼ coraz słabiej" : "bez pewnej zmiany");
  const body = d.phrases.map((p) => el("tr", {},
    el("th", { scope: "row" }, p.name), ...p.days.map(cell), el("td", { className: "trend" }, word(p.trend))));
  if (d.control_days) {
    body.push(el("tr", { className: "control" }, el("th", { scope: "row" }, "Kontrole razem"),
      ...d.control_days.map(cell), el("td", { className: "trend" }, "")));
  }
  section.append(
    el("div", { className: "likes-scroll", tabIndex: 0 }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Fraza"),
        ...d.days.map((x) => el("th", { scope: "col" }, x)), el("th", { scope: "col" }, "Zmiana"))),
      el("tbody", {}, ...body))),
    el("p", { className: "note" }, "Jaśniejsze pole to mocniejsza reakcja żywej grzybni. Mała liczba mówi, ile razy fraza zagrała tego dnia: " +
      "przy 1× i 2× to jeszcze niewiele znaczy."));
  return section;
}

function about(d) {
  return el("section", { className: "likes-about" }, el("h3", {}, "Skąd to wiadomo"),
    ...d.caveats.map((text) => el("p", {}, text)),
    el("p", {}, `Policzone z ${d.turns} tur z frazą i ${d.silences} z ciszą. Program tasuje wyniki tysiące razy i sprawdza, ` +
      "czy taką różnicę dałby sam przypadek. Mimo to mniej więcej raz na dwadzieścia ocen może się pomylić."));
}
