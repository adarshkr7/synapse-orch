// Draws an agent as a nerve cell. The shape comes from its code, so an agent always looks the same.
// The kind of cell shows the CLI: stellate, pyramidal, Purkinje or bipolar.

import { svg } from "./dom.js";

function seeded(words) {
  let h = 1779033703 ^ words.length;
  for (let i = 0; i < words.length; i++) { h = Math.imul(h ^ words.charCodeAt(i), 3432918353); h = (h << 13) | (h >>> 19); }
  return () => {
    h = Math.imul(h ^ (h >>> 16), 2246822507);
    h = Math.imul(h ^ (h >>> 13), 3266489909);
    return ((h ^= h >>> 16) >>> 0) / 4294967296;
  };
}

const n = (x) => x.toFixed(1);

class Drawing {
  constructor(random, bold) {
    this.random = random;
    this.bold = bold; // for small sizes: thicker, with fewer twigs
    this.arms = [];
    this.tips = [];
    this.lines = [];
  }

  // One arm: a line that wanders a little and gets thinner. Returns its points: [x, y, width, direction].
  arm(x, y, direction, length, from, to, { bend = 0, wander = 0.3, signal = false } = {}) {
    const steps = Math.max(4, Math.round(length / 7)), points = [[x, y, from, direction]];
    for (let i = 1; i <= steps; i++) {
      direction += bend / steps + (this.random() - 0.5) * wander;
      x += (Math.cos(direction) * length) / steps;
      y += (Math.sin(direction) * length) / steps;
      points.push([x, y, to + (from - to) * (1 - i / steps) ** 1.3, direction]);
    }
    this.arms.push(outline(points, this.bold ? 1.9 : 1));
    if (signal) this.lines.push(points);
    return points;
  }

  tip([x, y], size = 2.3) {
    this.tips.push([x, y, this.bold ? size * 1.6 : size]);
  }

  // Arms split again and again.
  fork(points, at, spread, length, width, depth) {
    const [x, y, , direction] = points[Math.min(points.length - 1, Math.round((points.length - 1) * at))];
    for (const side of [-1, 1]) {
      const child = this.arm(x, y, direction + side * spread * (0.75 + this.random() * 0.5), length * (0.8 + this.random() * 0.4), width, 1, { bend: -side * spread * 0.5 });
      if (depth > 1 && !this.bold) this.fork(child, 1, spread * 0.8, length * 0.6, width * 0.65, depth - 1);
      else this.tip(child.at(-1), 1.9);
    }
  }
}

function outline(points, thick) {
  const left = [], right = [];
  for (const [x, y, w, d] of points) {
    const dx = (Math.sin(d) * w * thick) / 2, dy = (-Math.cos(d) * w * thick) / 2;
    left.push([x + dx, y + dy]);
    right.unshift([x - dx, y - dy]);
  }
  return curve([...left, ...right], true);
}

function curve(points, closed) {
  let d = `M${n(points[0][0])} ${n(points[0][1])}`;
  for (let i = 1; i < points.length - 1; i++) {
    const [x, y] = points[i], [u, v] = points[i + 1];
    d += `Q${n(x)} ${n(y)} ${n((x + u) / 2)} ${n((y + v) / 2)}`;
  }
  const [x, y] = points.at(-1);
  return `${d}L${n(x)} ${n(y)}${closed ? "Z" : ""}`;
}

const UP = -Math.PI / 2;

const KINDS = {
  // Arms in every direction.
  claude(d) {
    const count = (d.bold ? 6 : 7) + Math.floor(d.random() * 2), turn = d.random() * Math.PI;
    for (let i = 0; i < count; i++) {
      const direction = turn + ((i + (d.random() - 0.5) * 0.45) / count) * Math.PI * 2, length = 50 + d.random() * 16;
      const arm = d.arm(Math.cos(direction) * 10, Math.sin(direction) * 10, direction, length, 11, 2, { signal: true });
      if (d.bold) d.tip(arm.at(-1));
      else {
        d.fork(arm, 1, 0.5, 17, 2.4, 1);
        if (i % 2) d.fork(arm, 0.55, 0.75, 15, 2.2, 1);
      }
    }
    return { at: [0, 0], body: "M0-17C10-17 17-9 17 0S9 17 0 17S-17 9-17 0S-10-17 0-17Z" };
  },
  // A triangle with one long arm upwards and short ones at its base.
  codex(d) {
    const top = d.arm(0, 14, UP, 74, 13, 4, { wander: 0.14, signal: true });
    d.fork(top, 1, 0.5, 26, 3.6, 2);
    d.fork(top, 0.62, 0.95, 24, 2.8, 1);
    if (!d.bold) d.fork(top, 0.38, 1.05, 19, 2.4, 1);
    for (const [side, slope] of [[-1, 0.12], [-1, 0.75], [1, 0.12], [1, 0.75]]) {
      const direction = Math.PI / 2 - side * (Math.PI / 2 - slope - (d.random() - 0.5) * 0.25);
      const arm = d.arm(side * 12, 40, direction, 38 + d.random() * 14, 9, 2, { signal: true });
      if (d.bold) d.tip(arm.at(-1));
      else d.fork(arm, 1, 0.5, 15, 2.2, 1);
    }
    d.tip(d.arm(0, 44, Math.PI / 2, 44, 3, 1.4).at(-1), 2.6);
    return { at: [0, 30], body: "M0 4C5 6 21 36 21 43C21 49 12 48 0 48S-21 49-21 43C-21 36-5 6 0 4Z" };
  },
  // A wide, flat fan that grows upwards.
  antigravity(d) {
    const grow = (x, y, direction, length, width, depth) => {
      const arm = d.arm(x, y, direction, length, width, width * 0.62, { wander: 0.2, signal: depth > (d.bold ? 1 : 2) });
      const [u, v, , end] = arm.at(-1);
      if (depth <= 1) return d.tip([u, v], 1.7);
      const spread = 0.3 + depth * 0.075;
      for (const side of [-1, 1]) grow(u, v, end + side * spread * (0.8 + d.random() * 0.45), length * (0.74 + d.random() * 0.14), width * 0.6, depth - 1);
    };
    for (const side of [-1, 1]) grow(side * 3, 44, UP + side * 0.52, 35, 9.5, d.bold ? 3 : 5);
    d.tip(d.arm(0, 62, Math.PI / 2, 30, 3, 1.4).at(-1), 2.6);
    return { at: [0, 54], body: "M0 34C8 38 15 46 15 55S8 70 0 70S-15 64-15 55S-8 38 0 34Z" };
  },
  // A slanting spindle with a tree at each of its two ends.
  opencode(d) {
    const lean = 0.42, reach = [Math.sin(lean), -Math.cos(lean)];
    for (const end of [1, -1]) {
      const direction = end > 0 ? UP + lean : UP + lean + Math.PI;
      const stem = d.arm(reach[0] * 18 * end, reach[1] * 18 * end, direction, 34, 10, 5, { wander: 0.12, signal: true });
      const [x, y, , on] = stem.at(-1);
      for (const side of [-1, 0, 1]) {
        const arm = d.arm(x, y, on + side * (0.62 + d.random() * 0.2), side ? 34 + d.random() * 8 : 28 + d.random() * 8, 4.6, 1.6, { bend: -side * 0.35, signal: true });
        if (d.bold) d.tip(arm.at(-1));
        else {
          d.fork(arm, 1, 0.5, 14, 2.2, 1);
          if (side) d.fork(arm, 0.5, 0.7, 13, 2, 1);
        }
      }
    }
    return { at: [0, 0], body: "M12.2-27.4C17-17 18.5-3 13.7 6.1S-4 22-12.2 27.4C-17 17-18.5 3-13.7-6.1S4-22 12.2-27.4Z" };
  },
};

export function cell(code, cli, { small = false } = {}) {
  const drawing = new Drawing(seeded(code), small);
  const { at: [x, y], body } = (KINDS[cli] ?? KINDS.claude)(drawing);
  const signals = drawing.lines.map((points, i) => {
    const path = svg("path", { d: curve([...points].reverse().map(([u, v]) => [u, v])), pathLength: 100 });
    path.style.setProperty("--at", (25 + ((i * 37) % 60)).toString());
    return path;
  });
  const at = { transform: `translate(${x} ${y})` };
  const picture = svg("svg", { viewBox: "-100 -100 200 200", class: `cell${small ? " small" : ""}`, "aria-hidden": "true" },
    svg("g", { class: "shape" },
      svg("path", { class: "arms", d: drawing.arms.join("") }),
      svg("g", { class: "tips" }, ...drawing.tips.map(([u, v, r]) => svg("circle", { cx: n(u), cy: n(v), r: n(r) }))),
      svg("path", { class: "body", d: body })),
    svg("g", { class: "signals" }, ...(small ? [] : signals)),
    svg("g", at, svg("circle", { class: "ring", r: 27, pathLength: 100 }), svg("circle", { class: "pulse", r: 12 }), svg("circle", { class: "hole", r: small ? 9 : 8 }),
      svg("circle", { class: "core", r: small ? 5.5 : 4.5 }), svg("rect", { class: "square", x: -4, y: -4, width: 8, height: 8 }), svg("path", { class: "bars", d: "M-2.8-4.4V4.4M2.8-4.4V4.4" })));
  picture.dataset.cli = cli in KINDS ? cli : "other";
  picture.centre = [(x + 100) / 200, (y + 100) / 200]; // where lines to other cells begin, as a share of its size
  return picture;
}

// ---- movement ----

// A wave runs through a cell when its agent does something, and now and then while it works. Every frame makes the system
// draw the whole window again, so there are few of them, and none when nobody looks.
const WAVE = 1500, PAUSE = 6500, FRAME = 45, MOST = 20, MOVING = new Set(["working", "checking", "needs"]);
const still = matchMedia("(prefers-reduced-motion: reduce)"), waves = new Map();
let ticking = 0, turn = 0;

export function fire(picture, after = 0) {
  if (waves.has(picture) || waves.size >= MOST || still.matches || document.hidden || document.body.classList.contains("lost") || !MOVING.has(picture.dataset.mood)) return;
  waves.set(picture, performance.now() + after);
  ticking ||= setInterval(tick, FRAME);
}

function tick() {
  for (const [picture, start] of waves) {
    const k = (performance.now() - start) / WAVE, over = k >= 1 || !picture.isConnected || !MOVING.has(picture.dataset.mood);
    if (k >= 0 || over) picture.style.setProperty("--k", over ? "0" : (k * k * (3 - 2 * k)).toFixed(3));
    if (over) waves.delete(picture);
  }
  if (!waves.size) ticking = clearInterval(ticking) ?? 0;
}

// With many agents they take turns, so a hundred cost no more than a few.
setInterval(() => {
  const all = [...document.querySelectorAll("svg.cell:not(.small), .sheath[data-mood]")].filter((picture) => MOVING.has(picture.dataset.mood)), from = all.length > MOST ? turn : 0;
  for (let i = 0; i < Math.min(all.length, MOST); i++) fire(all[(from + i) % all.length], (i % 8) * 40);
  turn = all.length ? (from + MOST) % all.length : 0;
}, PAUSE);
