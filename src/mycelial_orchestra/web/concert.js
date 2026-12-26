// Tryb koncertowy: caly ekran dla publicznosci. Cyfrowa grzybnia rosnie z fraz
// zagranych przez czlowieka i odrasta z zapisanych sesji. Swiatlo jest na zywo:
// jasnosc i fale biora sie z napiecia zywej grzybni, a blyski galezi z jej nut.

import { Mycelium } from "/mycelium.js";

const INK = [236, 228, 214];
const OLD_INK = [126, 116, 150];
const GLOW = "255, 184, 84";
const HUMAN = "122, 162, 250";
const FULL_PULSE_MV = 3;
const WAVE_MS = 3600;
const FRESH_MS = 60000; // tyle ostatnia fraza stygnie z niebieskiego
const IDLE_MS = 3000;
const LABELS = { fraza: ["fraza", "frazy", "fraz"], sesja: ["sesja", "sesje", "sesji"] };
const PLURAL = new Intl.PluralRules("pl");
const DAY = new Intl.DateTimeFormat("pl", { day: "numeric", month: "long", year: "numeric" });
const many = (n, word) => `${n} ${LABELS[word][{ one: 0, few: 1 }[PLURAL.select(n)] ?? 2]}`;
const REOPEN = "koncert"; // po przejsciu do nowej sesji strona wczytuje sie od nowa

export function concertMode({ $, el, key, command, inApp, state, colonies, remaining, lost, still, soundOn, tap, tapping, pattern }) {
  // okno na drugim ekranie: tylko dla publicznosci, bez przyciskow
  const audience = new URLSearchParams(location.search).has("concert");
  const canvas = el("canvas");
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", "Cyfrowa grzybnia, która rośnie z każdą zagraną frazą");
  const source = el("p", { className: "soft" });
  const now = el("p", { className: "now" });
  const time = el("p", { className: "soft time" });
  const count = el("p", { className: "count" });
  const since = el("p", { className: "soft" });
  const desk = el("div", { className: "concert-desk" });
  const root = el("section", { className: "concert", hidden: true, tabIndex: -1 }, canvas,
    el("div", { className: "concert-top" },
      el("div", {}, el("p", { className: "title" }, "Mycelial Orchestra"), source)),
    el("div", { className: "concert-foot" }, el("div", {}, now, time), el("div", { className: "memory" }, count, since)),
    desk);
  root.setAttribute("aria-label", "Tryb koncertowy");
  document.body.append(root);

  let shape = new Mycelium();
  let memory = []; // sesje z serwera
  let current = null; // identyfikator trwajacej sesji
  let settled = new Set(); // galezie, ktore sa juz na nieruchomym rysunku
  let growing = []; // { branch, from, length }
  let fresh = null; // ostatnia fraza czlowieka i kiedy wyrosla
  let waves = [];
  let sparks = [];
  let level = 0;
  let loading = 0;
  let failed = false;
  let open = false;
  let movedAt = 0;

  // ---------------------------------------------------------------- pamiec ---
  async function load(animate) {
    const turn = ++loading;
    let sessions;
    try {
      const reply = await fetch(`/api/concert?k=${encodeURIComponent(key)}`);
      if (!reply.ok) throw new Error();
      ({ sessions } = await reply.json());
      failed = false;
    } catch {
      if (turn !== loading) return;
      failed = true; // to, co juz uroslo, zostaje na ekranie
      loading = 0;
      showText();
      return;
    }
    if (turn !== loading) return;
    loading = 0;
    memory = sessions;
    shape = new Mycelium();
    settled = new Set();
    growing = [];
    waves = [];
    sparks = [];
    fresh = null;
    const planned = [shape.germ];
    for (const session of sessions) {
      planned.push(shape.session(session.id));
      if (session.current) current = session.id;
      for (const phrase of session.phrases) {
        if (!shape.has(session.id, phrase.index)) planned.push(shape.phrase(session.id, phrase));
      }
    }
    if (animate && !still.matches) {
      // Kolejne galezie zachodza na siebie, a calosc trwa najwyzej kilkanascie sekund.
      const total = Math.min(13000, 1800 + 380 * planned.length);
      const step = total / (planned.length + 3);
      const start = performance.now() + 300;
      growing = planned.map((branch, i) => ({ branch, from: start + i * step, length: Math.max(700, 3 * step) }));
    } else {
      planned.forEach((b) => settled.add(b));
    }
    redraw();
    if (state()?.rhythm) rhythm(state().rhythm); // ktos zagral, zanim to przyszlo
    showText();
  }

  // ------------------------------------------------------------- wydarzenia ---
  function rhythm(r) {
    if (!open || loading || !current) return;
    const own = shape.phrases.find((b) => b.session === current && b.info.index === r.index);
    if (r.agent !== "human" || !r.pattern.includes("x")) {
      // AI wybrala fraze, ktora juz tu rosnie: niech ja bedzie widac
      const known = shape.phrases.findLast((b) => b.session === current && b.info.name === r.name);
      if (known) spark(known, performance.now(), 3500, 1, HUMAN);
      return;
    }
    if (own) return;
    const branch = shape.phrase(current, r);
    const at = performance.now();
    if (still.matches) {
      settled.add(branch);
      redraw();
    } else {
      growing.push({ branch, from: at, length: Math.max(5000, ((r.end - r.t) / state().speed) * 1000) });
    }
    fresh = { branch, at };
    showText();
  }

  function pulse(box, mv) {
    if (!open || still.matches || state().channels[box].group !== "live") return;
    waves.push({ at: performance.now(), power: Math.min(1, Math.abs(mv) / FULL_PULSE_MV) });
    if (waves.length > 6) waves.shift();
  }

  // Kazda nuta zywej grzybni, ktora slychac, rozswietla jedna galaz.
  function notes(list) {
    if (!open || still.matches) return;
    const S = state();
    const start = performance.now() + 50;
    const grown = shape.phrases.filter((b) => settled.has(b));
    const choice = grown.length ? grown : shape.branches.filter((b) => settled.has(b));
    if (!choice.length) return;
    for (const [t, duration, midi, velocity, , box = -1] of list) {
      if (box < 0 || S.channels[box].group !== "live" || !(S.orchestra[box]?.volume > 0)) continue;
      spark(choice[(midi * 7 + box * 13) % choice.length], start + 1000 * t, 500 + 1000 * Math.min(2, duration), 0.35 + (0.65 * velocity) / 127, GLOW);
    }
  }

  function spark(branch, at, length, power, color) {
    sparks.push({ branch, at, length, power, color });
    if (sparks.length > 240) sparks.shift();
  }

  // ---------------------------------------------------------------- rysunek ---
  // Nieruchome galezie leza na dwoch gotowych obrazach: kolonia i jej poswiata.
  const ink = document.createElement("canvas");
  const glow = document.createElement("canvas");
  let view = null; // co widac teraz: { x, y, scale }
  let drawn = null; // dla jakiego widoku sa gotowe obrazy
  let rings = []; // strzepki pogrupowane wedlug drogi od srodka, dla fal swiatla
  let paths = new Map(); // gotowe sciezki galezi, zeby nie liczyc ich co klatke

  function target() {
    const { left, right, top, bottom } = shape.box;
    const [w, h] = [canvas.width, canvas.height];
    const margin = 5;
    const half = { x: Math.max(44, (right - left) / 2 + margin), y: Math.max(24, (bottom - top) / 2 + margin) };
    return {
      x: (left + right) / 2, y: (top + bottom) / 2,
      scale: Math.min((0.96 * w) / (2 * half.x), (0.82 * h) / (2 * half.y)),
    };
  }

  function redraw() {
    drawn = null;
    paths = new Map();
    rings = [];
  }

  function place(g, v) {
    g.setTransform(v.scale, 0, 0, v.scale, canvas.width / 2 - v.x * v.scale, canvas.height / 2 - v.y * v.scale);
  }

  // Strzepki o podobnej grubosci w jednej sciezce: setki galezi w jednej klatce.
  function pathsUntil(branch, part) {
    const groups = [];
    let tip = null;
    for (const [x0, y0, x1, y1, , width, order] of branch.segments) {
      if (order > part) continue;
      const group = (groups[Math.min(5, Math.floor(width * 3.4))] ??= { path: new Path2D(), width: 0, n: 0 });
      group.path.moveTo(x0, y0);
      group.path.lineTo(x1, y1);
      group.width += width;
      group.n += 1;
      if (!tip || order > tip.order) tip = { x: x1, y: y1, order };
    }
    return { groups: groups.filter(Boolean).map((p) => ({ path: p.path, width: p.width / p.n })), tip };
  }

  function pathsOf(branch) {
    if (!paths.has(branch)) paths.set(branch, pathsUntil(branch, 1).groups);
    return paths.get(branch);
  }

  const lineWidth = (width, scale, extra = 1) => Math.min(5 / scale, Math.max(1.1 / scale, 0.3 * width)) * extra;

  function stroke(g, branch, scale, color, alpha, extra = 1) {
    strokeGroups(g, pathsOf(branch), scale, color, alpha, extra);
  }

  function strokeGroups(g, groups, scale, color, alpha, extra) {
    for (const { path, width } of groups) {
      g.strokeStyle = `rgba(${color}, ${alpha * (0.5 + 0.5 * Math.min(1, width))})`;
      g.lineWidth = lineWidth(width, scale, extra);
      g.stroke(path);
    }
  }

  function beads(g, branch, scale, color, alpha, until = 1) {
    g.fillStyle = `rgba(${color}, ${alpha})`;
    g.beginPath();
    for (const [x, y, strength, order] of branch.beads) {
      if (order > until) continue;
      const r = Math.max(1.3 / scale, 0.18 + 0.26 * strength);
      g.moveTo(x + r, y);
      g.arc(x, y, r, 0, 2 * Math.PI);
    }
    g.fill();
  }

  // Dawne sesje sa ciemniejsze i chlodniejsze, wiec widac, co przybylo dzisiaj.
  function age(branch) {
    const order = memory.findIndex((s) => s.id === branch.session);
    return memory.length < 2 || order < 0 ? 1 : 0.25 + (0.75 * order) / (memory.length - 1);
  }

  function colorOf(branch) {
    const a = age(branch);
    return [INK.map((c, i) => Math.round(OLD_INK[i] + (c - OLD_INK[i]) * a)).join(", "), 0.55 + 0.4 * a];
  }

  function stamp(branch) {
    const [color, alpha] = colorOf(branch);
    const g = ink.getContext("2d");
    place(g, drawn);
    g.lineCap = "round";
    stroke(g, branch, drawn.scale, color, alpha);
    beads(g, branch, drawn.scale, color, alpha);
    const l = glow.getContext("2d");
    place(l, drawn);
    l.lineCap = "round";
    stroke(l, branch, drawn.scale, GLOW, 0.07, 7);
    stroke(l, branch, drawn.scale, GLOW, 0.8, 1.2);
    for (const [x0, y0, x1, y1, d] of branch.segments) {
      const ring = (rings[Math.floor(d)] ??= new Path2D());
      ring.moveTo(x0, y0);
      ring.lineTo(x1, y1);
    }
  }

  function prepare(at) {
    const goal = target();
    // odrastanie po otwarciu: od razu widok na calosc
    if (!view || still.matches || (growing.length && !settled.size)) view = { ...goal };
    const moving = Math.abs(goal.scale / view.scale - 1) > 0.002
      || Math.hypot(goal.x - view.x, goal.y - view.y) * view.scale > 0.5;
    if (moving) for (const k of ["x", "y", "scale"]) view[k] += (goal[k] - view[k]) * 0.035;
    else view = goal;
    const apart = drawn && (Math.abs(drawn.scale / view.scale - 1) > 0.05
      || Math.hypot(drawn.x - view.x, drawn.y - view.y) * view.scale > 0.05 * canvas.width);
    const same = drawn && drawn.x === view.x && drawn.y === view.y && drawn.scale === view.scale;
    if (!drawn || ink.width !== canvas.width || ink.height !== canvas.height || apart || (!moving && !same)) {
      for (const layer of [ink, glow]) {
        layer.width = canvas.width; // to tez czysci
        layer.height = canvas.height;
      }
      drawn = { ...view };
      rings = [];
      settled.forEach(stamp);
    }
    growing = growing.filter((g) => {
      if (at < g.from + g.length) return true;
      settled.add(g.branch);
      stamp(g.branch);
      return false;
    });
  }

  function layer(g, image, alpha) {
    const k = view.scale / drawn.scale;
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.globalAlpha = alpha;
    g.drawImage(image,
      canvas.width / 2 + (drawn.x - view.x) * view.scale - (k * canvas.width) / 2,
      canvas.height / 2 + (drawn.y - view.y) * view.scale - (k * canvas.height) / 2,
      k * canvas.width, k * canvas.height);
    g.globalAlpha = 1;
  }

  function halo(g, x, y, radius, color, alpha) {
    const light = g.createRadialGradient(x, y, 0, x, y, radius);
    light.addColorStop(0, `rgba(${color}, ${alpha})`);
    light.addColorStop(1, `rgba(${color}, 0)`);
    g.fillStyle = light;
    g.fillRect(x - radius, y - radius, 2 * radius, 2 * radius);
  }

  function drawGrowing(g, at) {
    for (const { branch, from, length } of growing) {
      const part = (at - from) / length;
      if (part <= 0) continue;
      const mine = fresh?.branch === branch;
      const [color, alpha] = mine ? [HUMAN, 1] : colorOf(branch);
      const { groups, tip } = pathsUntil(branch, part);
      strokeGroups(g, groups, view.scale, color, alpha, 1);
      beads(g, branch, view.scale, color, alpha, part);
      if (tip) halo(g, tip.x, tip.y, mine ? 6 : 3, mine ? HUMAN : GLOW, mine ? 0.6 : 0.3);
    }
  }

  function drawWaves(g, at) {
    waves = waves.filter((w) => at - w.at < WAVE_MS * 1.3);
    if (!waves.length) return;
    const tail = 0.26 * shape.far;
    for (const wave of waves) {
      const front = ((at - wave.at) / WAVE_MS) * shape.far;
      for (let d = Math.max(0, Math.ceil(front - tail)); d <= front; d++) {
        if (!rings[d]) continue;
        const light = 1 - (front - d) / tail;
        g.strokeStyle = `rgba(${GLOW}, ${wave.power * light ** 1.6})`;
        g.lineWidth = Math.min(4 / view.scale, Math.max(1.6 / view.scale, 0.15 + 0.2 * light));
        g.stroke(rings[d]);
      }
    }
  }

  function drawSparks(g, at) {
    sparks = sparks.filter((s) => at < s.at + s.length);
    for (const s of sparks) {
      const part = (at - s.at) / s.length;
      if (part < 0) continue;
      const light = s.power * Math.min(1, part * 12) * (1 - part) ** 1.5;
      if (quality === 1) stroke(g, s.branch, view.scale, s.color, 0.16 * light, 5);
      stroke(g, s.branch, view.scale, s.color, 0.9 * light, 1.3);
      halo(g, s.branch.tip.x, s.branch.tip.y, 5, s.color, 0.5 * light);
    }
  }

  // Duzy ekran przy slabym komputerze: gdy rysunek sie zacina, traci na
  // ostrosci, a nie na plynnosci.
  let quality = 1;
  let watched = { at: 0, frames: 0 };
  function keepSmooth(at) {
    watched.frames += 1;
    const passed = at - watched.at;
    if (passed < 3000) return;
    const fps = (1000 * watched.frames) / passed;
    // dluzsza przerwa to zaslonieta karta, a nie wolny komputer
    if (watched.at && passed < 4000 && fps < 20 && quality > 0.5) quality *= 0.75;
    watched = { at, frames: 0 };
  }

  function draw(at) {
    keepSmooth(at);
    const ratio = quality * Math.min(devicePixelRatio || 1, Math.max(1, 2560 / innerWidth));
    const [w, h] = [Math.round(innerWidth * ratio), Math.round(innerHeight * ratio)];
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
      view = null;
    }
    prepare(at);
    const live = colonies().filter((c) => c.group === "live");
    const aim = live.length ? live.reduce((sum, c) => sum + c.target, 0) / live.length : 0;
    level += (aim - level) * 0.04;

    const g = canvas.getContext("2d");
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, w, h);
    halo(g, w / 2, h / 2, 0.6 * w, "74, 58, 96", 0.3 + 0.25 * level);
    layer(g, ink, 1);
    g.globalCompositeOperation = "lighter";
    if (level > 0.01) layer(g, glow, Math.min(0.85, level));
    g.globalCompositeOperation = "source-over";
    place(g, view);
    g.lineCap = "round";
    if (fresh && settled.has(fresh.branch)) {
      const left = 1 - (at - fresh.at) / FRESH_MS;
      if (left > 0) {
        stroke(g, fresh.branch, view.scale, HUMAN, 0.12 * left, 6);
        stroke(g, fresh.branch, view.scale, HUMAN, 0.9 * left, 1.2);
      }
    }
    drawGrowing(g, at);
    g.globalCompositeOperation = "lighter";
    drawWaves(g, at);
    drawSparks(g, at);
    g.globalCompositeOperation = "source-over";
  }

  // ----------------------------------------------------------------- napisy ---
  function put(node, text) {
    if (node.textContent !== text) node.textContent = text;
  }

  function title(S) {
    if (S.finished) return "Koniec koncertu";
    if (lost()) return "Brak łączności z układem";
    if (S.mode === "listen") return "Słucham grzybni";
    if (S.now.waiting) return "Grzybnia czeka na frazę";
    const { phase } = S.now;
    if (phase === "stimulus" && S.rhythm) {
      const name = S.rhythm.phrase ? S.rhythm.name : "rytm";
      if (S.rhythm.agent === "human") return `Grzybnia słucha: ${name}`;
      if (!S.rhythm.pattern.includes("x")) return "Tura z ciszą";
      return ["thompson", "ucb"].includes(S.rhythm.agent) ? `AI gra: ${name}` : `Program gra: ${name}`;
    }
    return { baseline: "Cisza przed rytmem", stimulus: "Gra rytm", listen: "Słuchamy odpowiedzi", rest: "Przerwa" }[phase] ?? "Czekam na dane";
  }

  function showText() {
    const S = state();
    if (!S || !open) return;
    const at = performance.now();
    const next = title(S);
    put(now, next);
    now.classList.toggle("human", S.now.phase === "stimulus" && S.rhythm?.agent === "human" && !S.finished);
    now.classList.toggle("trouble", !S.finished && lost());
    put(time, S.finished ? "Wszystko zapisane." : S.mode === "listen" || S.now.waiting || lost() || !S.now.phase ? "" : `jeszcze ${remaining()}`);
    put(source, S.simulated ? "Symulowana grzybnia" : "Żywa grzybnia, na żywo");

    // W czasie odrastania licznik i data ida razem z rysunkiem.
    const waiting = new Set(growing.filter((g) => at < g.from).map((g) => g.branch));
    const grown = shape.phrases.filter((b) => !waiting.has(b)).length;
    const begun = memory.filter((s) => !waiting.has(shape.sessions.get(s.id)?.branch));
    const last = begun[begun.length - 1];
    if (failed && !memory.length) {
      put(count, "");
      put(since, "Nie mogę wczytać dawnych sesji.");
    } else if (!last) {
      put(count, "");
      put(since, "");
    } else if (begun.length < memory.length || (waiting.size && !last.current)) {
      put(count, many(grown, "fraza"));
      put(since, DAY.format(new Date(last.created)));
    } else {
      put(count, grown ? `${many(grown, "fraza")} · ${many(memory.length, "sesja")}` : S.mode === "play" ? "Zagraj pierwszą frazę" : many(memory.length, "sesja"));
      const simulated = memory.filter((s) => s.simulated).length;
      put(since, !grown
        ? "Każda Twoja fraza to nowa gałąź"
        : simulated && simulated < memory.length
          ? `od ${DAY.format(new Date(memory[0].created))}, w tym ${many(simulated, "sesja")} z symulatora`
          : `od ${DAY.format(new Date(memory[0].created))}`);
    }
  }

  // --------------------------------------------------------------- przyciski ---
  // Granie zostaje w panelu, ktory lezy pod spodem. Tu sa tylko skroty do niego.
  const press = (id) => () => $(id).click();
  function copyOf(id, text) {
    const b = $(id);
    return b.hidden ? [] : [el("button", { type: "button", disabled: b.disabled, onclick: press(id) }, text ?? b.querySelector("b")?.textContent ?? b.textContent)];
  }

  let shown = "";
  function showDesk() {
    if (!open || audience) return;
    const S = state();
    const play = S?.mode === "play" && !S.finished && !S.stopping;
    const drafted = play && !$("draft").hidden;
    const beat = pattern();
    const tapped = play && !drafted && (tapping() || beat.includes("x"));
    const recording = $("mic").classList.contains("on");
    desk.classList.toggle("needed", Boolean(drafted || tapped || recording));
    const hint = !play ? "Esc kończy tryb koncertowy"
      : recording ? $("instrument-note").textContent
        : [$("pad-note").textContent, "Spacja wystukuje rytm, Esc kończy tryb koncertowy"].filter(Boolean).join(" · ");
    const parts = [];
    if (drafted) {
      parts.push(el("div", { className: "concert-card" }, el("p", {}, $("draft-text").textContent),
        el("div", { className: "concert-buttons" },
          el("button", { type: "button", className: "primary", disabled: $("draft-play").disabled, onclick: press("draft-play") }, "Zagraj to grzybni (Enter)"),
          ...copyOf("draft-hear"), ...copyOf("draft-drop"))));
    } else if (tapped) {
      const cells = el("div", { className: "cells" }, ...[...$("cells").children].map((c, i) =>
        el("i", { className: `${beat[i] === "x" ? "x" : ""} ${c.classList.contains("now") ? "now" : ""}` })));
      parts.push(el("div", { className: "concert-card" }, cells,
        el("div", { className: "concert-buttons" },
          el("button", { type: "button", className: "primary", disabled: $("send").disabled, onclick: sendTapped }, "Zagraj ten rytm (Enter)"),
          ...copyOf("wipe"))));
    }
    parts.push(el("div", { className: "concert-buttons" },
      ...(play ? [...copyOf("mic"), ...copyOf("midi")] : []), ...copyOf("sound"),
      el("button", { type: "button", onclick: close }, "Zakończ koncert")));
    parts.push(el("p", { className: "hint" }, hint));
    // przebudowa tylko po zmianie, inaczej przycisk znikalby spod kursora
    const look = parts.map((p) => p.outerHTML + [...p.querySelectorAll("button")].map((b) => b.disabled)).join();
    if (look === shown) return;
    shown = look;
    const focused = desk.contains(document.activeElement);
    desk.replaceChildren(...parts);
    if (focused) root.focus();
  }

  function sendTapped() {
    $("send").click();
    $("wipe").click(); // wyslany: karta ma zniknac z ekranu
  }

  const queued = () => { if (open) requestAnimationFrame(showDesk); };
  for (const id of ["pad", "sound"]) {
    new MutationObserver(queued).observe($(id), { subtree: true, childList: true, characterData: true, attributes: true });
  }

  document.addEventListener("keydown", (event) => {
    if (!open) return;
    movedAt = event.key === "Tab" ? performance.now() : movedAt;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopImmediatePropagation();
      close();
      return;
    }
    if (audience || event.repeat || event.target.closest?.("button")) return;
    if (event.code === "Space") {
      event.preventDefault();
      event.stopImmediatePropagation();
      if (state()?.mode === "play" && !state().finished && !state().stopping && $("draft").hidden) tap();
    } else if (event.key === "Enter") {
      const main = desk.querySelector(".concert-card .primary");
      if (main && !main.disabled) main.click();
    }
  }, true);
  root.addEventListener("pointermove", (event) => {
    if (event.movementX || event.movementY) movedAt = performance.now();
  });
  root.addEventListener("pointerdown", () => { movedAt = performance.now(); });
  // po kliknieciu myszka spacja i Enter maja znow grac, a nie klikac ten sam guzik
  desk.addEventListener("click", (event) => { if (event.detail) root.focus(); });

  // ------------------------------------------------------------ pelny ekran ---
  let lock = null;
  async function stayAwake() {
    try {
      if (open && !document.hidden) lock = await navigator.wakeLock.request("screen");
      if (!open) await lock?.release();
    } catch { /* starsza przegladarka: ekran moze zgasnac jak zwykle */ }
  }
  document.addEventListener("visibilitychange", stayAwake);

  function show() {
    if (open) return;
    open = true;
    root.hidden = false;
    for (const node of document.body.children) if (node !== root && node.tagName !== "SCRIPT") node.inert = true;
    document.documentElement.style.overflow = "hidden";
    sessionStorage.setItem(REOPEN, "1");
    movedAt = performance.now();
    watched = { at: 0, frames: 0 };
    view = null;
    shown = "";
    root.focus();
    stayAwake();
    showDesk();
    if (state()) load(true);
    requestAnimationFrame(frame);
  }

  function hide() {
    open = false;
    root.hidden = true;
    for (const node of document.body.children) node.inert = false;
    document.documentElement.style.overflow = "";
    sessionStorage.removeItem(REOPEN);
    stayAwake();
    $("concert-open").focus();
  }

  async function start() {
    const S = state();
    if (S?.stage) { command("/api/stage", { on: false }, say); return; }
    soundOn(); // klikniecie pozwala przegladarce grac
    if (!inApp) {
      show();
      // iPhone nie umie pelnego ekranu: koncert i tak zajmuje cale okno
      document.documentElement.requestFullscreen?.().catch(() => {});
      return;
    }
    const reply = await command("/api/stage", { on: true }, say);
    if (reply && reply.where !== "screen") show();
  }

  function say(text) { $("source").textContent = text; }

  function close() {
    if (inApp) command("/api/stage", { on: false }, say);
    if (audience && inApp) return; // okno zniknie samo
    hide();
    if (document.fullscreenElement) document.exitFullscreen();
  }

  // Esc w przegladarce najpierw wychodzi z pelnego ekranu, bez zdarzenia klawisza.
  document.addEventListener("fullscreenchange", () => {
    if (!document.fullscreenElement && open) hide();
  });

  let slowAt = 0;
  function frame(at) {
    if (!open) return;
    requestAnimationFrame(frame);
    if (!state()) return;
    const busy = desk.classList.contains("needed") || desk.querySelector(":focus-visible");
    root.classList.toggle("idle", at - movedAt > IDLE_MS && !busy);
    draw(at);
    if (at - slowAt > 100) {
      slowAt = at;
      showText();
    }
  }

  $("concert-open").onclick = start;
  if (audience || sessionStorage.getItem(REOPEN)) show();

  return {
    get open() { return open; },
    hello() {
      stage(state().stage);
      if (open) load(!memory.length);
      showDesk();
    },
    stage,
    rhythm, pulse, notes,
    update: showDesk,
  };

  function stage(on) {
    if (state()) state().stage = on;
    $("concert-open").textContent = on ? "Zakończ koncert" : "Tryb koncertowy";
  }
}
