// Rysunek jednego pudelka: strzepki rosna z tego samego ziarna, wiec kazde
// pudelko wyglada zawsze tak samo. Swiatlo biegnie od srodka po strzepkach.

const LIVE_INK = "233, 225, 210";
const GLOW = "255, 184, 84";

export function random(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// Odcinki [x0, y0, x1, y1, droga od srodka 0..1, grubosc] w kole o promieniu 1.
function grow(rand) {
  const STEP = 0.026;
  const cell = 0.022;
  const taken = new Map();
  const at = (x, y) => `${Math.round(x / cell)},${Math.round(y / cell)}`;
  const rim = Array.from({ length: 9 }, () => 0.84 + 0.16 * rand());
  const edge = (angle) => {
    const p = ((angle / (2 * Math.PI) + 1) % 1) * rim.length;
    const i = Math.floor(p);
    const f = p - i;
    return rim[i] * (1 - f) + rim[(i + 1) % rim.length] * f;
  };
  let tips = [];
  const n = 15;
  for (let i = 0; i < n; i++) {
    tips.push({ x: 0, y: 0, h: (i / n) * 2 * Math.PI + 0.4 * rand(), d: 0, w: 1, id: i });
  }
  let ids = n;
  const out = [];
  while (tips.length && out.length < 3200) {
    const next = [];
    for (const t of tips) {
      t.h += (rand() - 0.5) * 0.5;
      const outward = Math.atan2(t.y, t.x);
      if (t.d > 0.1) t.h += 0.1 * Math.sin(outward - t.h);
      const x = t.x + STEP * Math.cos(t.h);
      const y = t.y + STEP * Math.sin(t.h);
      out.push([t.x, t.y, x, y, t.d, t.w]);
      const key = at(x, y);
      const owner = taken.get(key);
      const met = owner !== undefined && owner !== t.id && t.d > 0.12;
      if (met || Math.hypot(x, y) > edge(Math.atan2(y, x))) continue;
      taken.set(key, t.id);
      const tip = { x, y, h: t.h, d: t.d + STEP, w: Math.max(0.26, t.w * 0.985), id: t.id };
      next.push(tip);
      if (rand() < 0.17) {
        const side = rand() < 0.5 ? -1 : 1;
        next.push({ ...tip, h: t.h + side * (0.45 + 0.5 * rand()), w: tip.w * 0.62, id: ids++ });
      }
    }
    tips = next;
  }
  const far = Math.max(...out.map((s) => s[4]));
  for (const s of out) s[4] /= far;
  return out.sort((a, b) => a[4] - b[4]);
}

function fibres(rand) {
  const out = [];
  for (let i = 0; i < 230; i++) {
    const r = 0.92 * Math.sqrt(rand());
    const a = 2 * Math.PI * rand();
    const h = Math.PI * rand();
    const l = 0.05 + 0.1 * rand();
    const [x, y] = [r * Math.cos(a), r * Math.sin(a)];
    out.push([x, y, x + l * Math.cos(h), y + l * Math.sin(h), r, 0.6 + rand()]);
  }
  return out;
}

// Od tylu miliwoltow skok swieci pelnym swiatlem.
const FULL_PULSE_MV = 3;

export class Colony {
  constructor(name, group, seed) {
    this.name = name;
    this.group = group;
    const rand = random(seed * 7919 + 17);
    if (group === "substrate") this.lines = fibres(rand);
    else if (group === "resistor") this.lines = [];
    else this.lines = grow(rand);
    if (group === "killed") this.lines = this.lines.filter(() => rand() > 0.3);
    this.pulses = [];
    this.level = 0;
    this.target = 0;
    this.flash = 0;
    this.sprite = null;
  }

  // Jasnosc rosnie razem ze skokiem. Drobny skok w zabitej grzybni ledwo widac.
  pulse(mv) {
    this.pulses.push({ at: performance.now(), power: Math.min(1, Math.abs(mv) / FULL_PULSE_MV) });
    if (this.pulses.length > 4) this.pulses.shift();
  }

  hit() {
    this.flash = 1;
  }

  // Nieruchoma czesc rysunku, raz na kazdy rozmiar.
  prepare(radius, scale) {
    if (this.sprite && this.radius === radius && this.scale === scale) return;
    this.radius = radius;
    this.scale = scale;
    const make = (paint) => {
      const c = document.createElement("canvas");
      c.width = c.height = Math.ceil(2.4 * radius * scale);
      const g = c.getContext("2d");
      g.scale(scale, scale);
      g.translate(1.2 * radius, 1.2 * radius);
      g.lineCap = "round";
      paint(g);
      return c;
    };
    const strokes = (g, color, alpha, width) => {
      for (const [x0, y0, x1, y1, d, w] of this.lines) {
        g.strokeStyle = `rgba(${color}, ${alpha(d)})`;
        g.lineWidth = Math.max(0.5, width * w);
        g.beginPath();
        g.moveTo(x0 * radius, y0 * radius);
        g.lineTo(x1 * radius, y1 * radius);
        g.stroke();
      }
    };
    this.sprite = make((g) => {
      if (this.group === "live") strokes(g, LIVE_INK, (d) => 0.66 - 0.36 * d, 1.8);
      else if (this.group === "killed") strokes(g, "150, 145, 162", (d) => 0.34 - 0.16 * d, 1.4);
      else if (this.group === "substrate") strokes(g, "158, 146, 122", () => 0.34, 1.6);
      else this.paintResistor(g, radius);
    });
    this.glow =
      this.group === "resistor" || this.group === "substrate"
        ? null
        : make((g) => {
            const halo = g.createRadialGradient(0, 0, 0, 0, 0, 1.15 * radius);
            halo.addColorStop(0, `rgba(${GLOW}, .34)`);
            halo.addColorStop(1, `rgba(${GLOW}, 0)`);
            g.fillStyle = halo;
            g.fillRect(-1.2 * radius, -1.2 * radius, 2.4 * radius, 2.4 * radius);
            strokes(g, GLOW, (d) => 0.8 - 0.5 * d, 2.1);
          });
  }

  paintResistor(g, r) {
    g.strokeStyle = "rgba(150, 145, 162, .7)";
    g.lineWidth = 2;
    g.beginPath();
    g.moveTo(-0.85 * r, 0);
    g.lineTo(-0.42 * r, 0);
    g.moveTo(0.42 * r, 0);
    g.lineTo(0.85 * r, 0);
    g.stroke();
    g.fillStyle = "#3a3744";
    g.beginPath();
    g.roundRect(-0.42 * r, -0.16 * r, 0.84 * r, 0.32 * r, 0.1 * r);
    g.fill();
    // paski 100 kiloomow: brazowy, czarny, zolty, zloty
    ["#7a4a28", "#121116", "#c9a227", "#a98645"].forEach((color, i) => {
      g.fillStyle = color;
      g.fillRect((-0.28 + 0.16 * i) * r, -0.16 * r, 0.055 * r, 0.32 * r);
    });
  }

  draw(g, x, y, radius, scale, now, still) {
    this.prepare(radius, scale);
    this.level += (this.target - this.level) * 0.06;
    this.flash *= 0.9;
    const size = 2.4 * radius;
    g.drawImage(this.sprite, x - size / 2, y - size / 2, size, size);
    if (this.glow && this.level > 0.01) {
      g.globalAlpha = Math.min(1, this.level);
      g.globalCompositeOperation = "lighter";
      g.drawImage(this.glow, x - size / 2, y - size / 2, size, size);
      g.globalCompositeOperation = "source-over";
      g.globalAlpha = 1;
    }
    if (!still) this.drawPulses(g, x, y, radius, now);
    this.drawNeedles(g, x, y, radius);
  }

  drawPulses(g, x, y, radius, now) {
    const TRAVEL = 2400;
    const TAIL = 0.26;
    const SHADES = 5;
    this.pulses = this.pulses.filter((p) => now - p.at < TRAVEL * (1 + TAIL));
    if (!this.glow || !this.pulses.length) return;
    g.save();
    g.translate(x, y);
    g.globalCompositeOperation = "lighter";
    g.lineCap = "round";
    for (const p of this.pulses) {
      const front = (now - p.at) / TRAVEL;
      for (let shade = 0; shade < SHADES; shade++) {
        const near = front - (TAIL * shade) / SHADES;
        const far = near - TAIL / SHADES;
        g.beginPath();
        for (const [x0, y0, x1, y1, d] of this.lines) {
          if (d > near) break; // odcinki sa posortowane po drodze od srodka
          if (d <= far) continue;
          g.moveTo(x0 * radius, y0 * radius);
          g.lineTo(x1 * radius, y1 * radius);
        }
        const strength = p.power * (1 - shade / SHADES) ** 1.6;
        g.strokeStyle = `rgba(${GLOW}, ${strength})`;
        g.lineWidth = 3.4 - 0.4 * shade;
        g.stroke();
      }
    }
    g.restore();
  }

  // Dwie igly pomiarowe; w chwili impulsu rozblyskuja na niebiesko.
  drawNeedles(g, x, y, radius) {
    for (const side of [-1, 1]) {
      const nx = x + side * 0.3 * radius;
      if (this.flash > 0.03) {
        const ring = 4 + (1 - this.flash) * 0.45 * radius;
        g.strokeStyle = `rgba(91, 141, 239, ${this.flash})`;
        g.lineWidth = 2;
        g.beginPath();
        g.arc(nx, y, ring, 0, 2 * Math.PI);
        g.stroke();
      }
      g.fillStyle = this.flash > 0.03 ? "#a9c4ff" : "#c9c5d1";
      g.beginPath();
      g.arc(nx, y, 2.6, 0, 2 * Math.PI);
      g.fill();
    }
  }
}
