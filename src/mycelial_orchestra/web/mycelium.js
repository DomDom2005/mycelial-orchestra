// Ksztalt cyfrowej grzybni z trybu koncertowego: kazda sesja to sznur, kazda
// fraza to galaz, a kazde uderzenie frazy to boczna strzepka. Same liczby, bez
// rysowania. Ten sam ciag wywolan daje zawsze ten sam ksztalt, dlatego nie
// trzeba go zapisywac: odrasta z zapisanych sesji.

import { random } from "/colony.js";

const ASPECT = 1.9; // kolonia jest szersza niz wyzsza, jak telewizor
const GOLDEN = Math.PI * (3 - Math.sqrt(5));
const CELL = 1.4;
const FROM_CENTRE = 11; // tyle sznurow miesci sie w samym srodku
const cellOf = (x, y) => `${Math.round(x / CELL)},${Math.round(y / CELL)}`;
const spread = (x, y) => Math.hypot(x / ASPECT, y);

function seedOf(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return h >>> 0;
}

// Odcinek: [x0, y0, x1, y1, droga od srodka, grubosc, kiedy wyrasta 0..1].
class Branch {
  constructor(id, session, info) {
    this.id = id;
    this.session = session;
    this.info = info;
    this.segments = [];
    this.beads = []; // [x, y, sila 0..1, kiedy wyrasta]
    this.nodes = []; // miejsca, z ktorych moze wyrosnac nastepna galaz
    this.tip = { x: 0, y: 0 };
  }
}

export class Mycelium {
  constructor() {
    this.taken = new Map();
    this.sessions = new Map();
    this.phrases = [];
    this.branches = [];
    this.box = { left: 0, right: 0, top: 0, bottom: 0 };
    this.far = 1; // najdluzsza droga od srodka
    this.reach = 1; // promien kolonii
    this.germ = this.sprout();
  }

  // Zarodek: kilka krotkich strzepek, z ktorych wyrasta cala reszta.
  sprout() {
    const rand = random(7);
    const branch = new Branch(0, null, null);
    for (let i = 0; i < 9; i++) {
      const start = { x: 0, y: 0, d: 0, h: (2 * Math.PI * (i + 0.6 * rand())) / 9 };
      this.trunk(branch, start, 6 + Math.floor(7 * rand()), 0.75, rand, (at, k) => {
        if (k > 1 && rand() < 0.45) this.thread(branch, at, rand() < 0.5 ? -1 : 1, 0.5 + 0.5 * rand(), 3 + 4 * rand(), 0.45, k / 14, rand);
      });
    }
    this.branches.push(branch);
    return branch;
  }

  has(session, index) {
    return this.sessions.get(session)?.indexes.has(index) ?? false;
  }

  // Sznur nowej sesji.
  session(id) {
    const n = this.sessions.size;
    const rand = random(seedOf(id));
    const branch = new Branch(this.branches.length, id, null);
    const turn = -0.5 + n * GOLDEN;
    let start = { x: 0, y: 0, d: 0, h: Math.atan2(Math.sin(turn), ASPECT * Math.cos(turn)) };
    if (n >= FROM_CENTRE) start = this.findRoom(this.everywhere(), rand, 24);
    this.trunk(branch, start, 24, 1.7, rand, (at, i) => {
      if (i > 3 && rand() < 0.6) this.thread(branch, at, rand() < 0.5 ? -1 : 1, 0.5 + 0.6 * rand(), 3 + 7 * rand(), 0.55, i / 24, rand);
    });
    this.sessions.set(id, { branch, nodes: [...branch.nodes], indexes: new Set() });
    this.branches.push(branch);
    return branch;
  }

  // Galaz z frazy. Uderzenia leza w takiej samej odleglosci, jak w czasie.
  phrase(sessionId, { index, name, pattern, levels = "", tones = "" }) {
    const session = this.sessions.get(sessionId);
    const rand = random(seedOf(`${sessionId}/${index}/${pattern}/${levels}/${tones}`));
    const branch = new Branch(this.branches.length, sessionId, { index, name });
    const length = Math.max(12, pattern.lastIndexOf("x") + 4);
    let side = rand() < 0.5 ? -1 : 1;
    // sesja rosnie w jednym miejscu, dopoki ma gdzie
    let start = this.findRoom(session.nodes, rand, length);
    if (start.room < 0.6) start = this.findRoom(this.everywhere(), rand, length);
    this.trunk(branch, start, length, 1.15, rand, (at, i) => {
      if (pattern[i - 1] === "x") {
        const level = Number(levels[i - 1] || 9) / 9;
        const tone = Number(tones[i - 1] || 5) / 9;
        side = -side;
        branch.beads.push([at.x, at.y, level, (0.8 * i) / length]);
        this.thread(branch, at, side, 0.4 + 0.75 * tone, 5 + 11 * level, 0.5 + 0.35 * level, i / length, rand);
      } else if (rand() < 0.55) {
        this.thread(branch, at, rand() < 0.5 ? -1 : 1, 0.5 + 0.7 * rand(), 3 + 6 * rand(), 0.4, i / length, rand);
      }
    });
    session.nodes.push(...branch.nodes);
    session.indexes.add(index);
    this.branches.push(branch);
    this.phrases.push(branch);
    return branch;
  }

  everywhere() {
    return [].concat(...this.branches.map((b) => b.nodes));
  }

  // Z ktorego miejsca i w ktora strone jest najwiecej wolnego podloza.
  findRoom(nodes, rand, length) {
    let best = null;
    for (let k = 0; k < 70; k++) {
      const node = nodes[Math.floor(rand() * nodes.length)];
      const h = node.h + (rand() < 0.5 ? -1 : 1) * (0.45 + 1.1 * rand());
      let free = 0;
      for (let s = 2; s <= length; s++) {
        const [x, y] = [node.x + s * Math.cos(h), node.y + s * Math.sin(h)];
        // liczy sie tez miejsce na boczne strzepki
        for (const off of [-4, 0, 4]) {
          if (!this.taken.has(cellOf(x - off * Math.sin(h), y + off * Math.cos(h)))) free += off ? 0.4 : 1;
        }
      }
      const end = spread(node.x + length * Math.cos(h), node.y + length * Math.sin(h));
      const room = free / (1.8 * (length - 1));
      const score = room - (0.45 * end) / (this.reach + 12);
      if (!best || score > best.score) best = { x: node.x, y: node.y, d: node.d, h, score, room };
    }
    return best;
  }

  blocked(x, y, own) {
    const owner = this.taken.get(cellOf(x, y));
    return owner !== undefined && owner !== own;
  }

  add(branch, from, h, width, order, own) {
    const to = { x: from.x + Math.cos(h), y: from.y + Math.sin(h), d: from.d + 1, h };
    branch.segments.push([from.x, from.y, to.x, to.y, from.d, width, order]);
    const key = cellOf(to.x, to.y);
    if (!this.taken.has(key)) this.taken.set(key, own);
    this.far = Math.max(this.far, to.d);
    this.reach = Math.max(this.reach, spread(to.x, to.y));
    const b = this.box;
    b.left = Math.min(b.left, to.x);
    b.right = Math.max(b.right, to.x);
    b.top = Math.min(b.top, to.y);
    b.bottom = Math.max(b.bottom, to.y);
    return to;
  }

  // Glowna strzepka omija inne, ale zadna przeszkoda jej nie zatrzyma: fraza
  // ma byc widoczna takze w gestej kolonii.
  trunk(branch, start, length, width, rand, visit) {
    let at = start;
    let h = start.h;
    for (let i = 1; i <= length; i++) {
      h += (rand() - 0.5) * 0.34;
      let best = null;
      for (const turn of [0, -0.22, 0.22, -0.45, 0.45]) {
        let cost = Math.abs(turn);
        for (const s of [2, 4, 6]) if (this.blocked(at.x + s * Math.cos(h + turn), at.y + s * Math.sin(h + turn), branch.id)) cost += 2 / s;
        if (best === null || cost < best.cost) best = { cost, turn };
      }
      h += best.turn;
      at = this.add(branch, at, h, width * (1 - (0.55 * i) / length), (0.8 * (i - 1)) / length, branch.id);
      if (i > 2) branch.nodes.push(at);
      visit(at, i);
    }
    branch.tip = at;
  }

  // Cienka strzepka: rozwidla sie i konczy, gdy natrafi na cudza.
  thread(branch, from, side, angle, length, width, order, rand) {
    let at = from;
    let h = from.h + side * angle;
    for (let i = 1; i <= length; i++) {
      h += (rand() - 0.5) * 0.4 - side * 0.02;
      if (i > 2 && this.blocked(at.x + 1.5 * Math.cos(h), at.y + 1.5 * Math.sin(h), branch.id)) return;
      at = this.add(branch, at, h, width * (1 - (0.6 * i) / length), 0.8 * order + (0.2 * i) / length, branch.id);
      if (length - i > 2 && rand() < 0.27) {
        this.thread(branch, at, rand() < 0.5 ? -1 : 1, 0.4 + 0.5 * rand(), (length - i) * 0.7, width * 0.7, Math.min(1, order + (0.25 * i) / length), rand);
      }
    }
  }
}
