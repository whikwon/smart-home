// Pixel-art motion: small white dot scenes that loop next to an action ("후드 켜기", "창문 열기"…).
// Each scene is drawn on a small integer grid, one frame per tick, and cycled with step-end keyframes so it
// moves like a sprite. Templates leave an empty <svg class="pixel" data-pixel="hood"> of the final size;
// this fills it in, so nothing moves when it does. Without JS the space stays empty.
// Inks are classes (components.css): "#" white, "+" soft white, "y" sun yellow. "." is empty, "_" erases.

const INK = { "#": "px", "+": "px px--soft", y: "px px--sun" };

const grid = (w, h) => {
  const a = Array.from({ length: h }, () => Array(w).fill("."));
  const g = {
    w,
    h,
    a,
    p(x, y, c = "#") {
      if (x >= 0 && y >= 0 && x < w && y < h) a[y][x] = c === "_" ? "." : c;
      return g;
    },
    r(x, y, ww, hh, c = "#") {
      for (let j = 0; j < hh; j++) for (let i = 0; i < ww; i++) g.p(x + i, y + j, c);
      return g;
    },
    box(x, y, ww, hh, c = "#") {
      return g
        .r(x, y, ww, 1, c)
        .r(x, y + hh - 1, ww, 1, c)
        .r(x, y, 1, hh, c)
        .r(x + ww - 1, y, 1, hh, c);
    },
    // stamp a sprite: "." skips, "_" erases, any other char is an ink; `as` recolours every ink
    s(x, y, rows, as) {
      rows.forEach((row, j) =>
        [...row].forEach((ch, i) => {
          if (ch !== ".") g.p(x + i, y + j, ch === "_" ? "_" : as || ch);
        }),
      );
      return g;
    },
    pts(list, c = "#") {
      list.forEach(([x, y]) => g.p(x, y, c));
      return g;
    },
  };
  return g;
};

// One <path> per ink, horizontal runs merged.
const toSVG = (g) => {
  const d = {};
  g.a.forEach((row, y) => {
    for (let x = 0; x < g.w;) {
      const c = row[x];
      let n = 1;
      while (x + n < g.w && row[x + n] === c) n++;
      if (c !== ".") d[c] = (d[c] || "") + `M${x} ${y}h${n}v1h-${n}z`;
      x += n;
    }
  });
  return Object.keys(INK)
    .filter((c) => d[c])
    .map((c) => `<path class="${INK[c]}" d="${d[c]}"/>`)
    .join("");
};

// ---- shared sprites ----
const FONT = {
  2: ["###", "..#", "###", "#..", "###"],
  3: ["###", "..#", "###", "..#", "###"],
  deg: ["##", "##"],
  z: ["####", "..#.", ".#..", "####"],
};
const zz = (g, x, y, c = "#") => g.s(x, y, FONT.z, c);

// a person standing, facing left; the arm is drawn per frame
const PERSON = [
  ".###.",
  ".###.",
  ".###.",
  "..#..",
  ".###.",
  ".####",
  ".###.",
  ".###.",
  ".#.#.",
  ".#.#.",
  ".#.#.",
  ".#.#.",
];

// a bed with a sleeper, head on the left
const BED = [
  "#................",
  "#.##.............",
  "#.##...######....",
  "#+++++#########..",
  "#################",
  "#...............#",
  "#...............#",
];

const S = {};

// ---- hood: the arm presses the button, the light comes on, smoke is pulled up ----
S.hood = {
  w: 28,
  h: 20,
  T: 16,
  dur: 4,
  rest: 8,
  draw(g, t) {
    const on = t >= 5 && t <= 14;
    g.r(8, 0, 4, 3);
    g.r(6, 3, 8, 1).r(5, 4, 10, 1).r(4, 5, 12, 1).r(3, 6, 14, 1);
    g.r(17, 5, 1, 2, on || t === 4 ? "#" : "+");
    if (on) g.r(6, 7, 8, 1, "y");
    g.r(5, 14, 9, 1).r(6, 15, 7, 1).r(14, 14, 4, 1);
    g.r(2, 16, 17, 1).r(2, 17, 1, 3, "+").r(18, 17, 1, 3, "+");
    g.r(0, 19, 28, 1, "+");
    g.s(21, 8, PERSON);
    const arm = t === 3 || t === 6 ? "mid" : t === 4 || t === 5 ? "up" : "down";
    if (arm === "down") g.r(21, 12, 1, 4);
    if (arm === "mid")
      g.pts([
        [21, 12],
        [20, 11],
        [19, 11],
        [18, 10],
      ]);
    if (arm === "up")
      g.pts([
        [21, 12],
        [20, 11],
        [20, 10],
        [19, 9],
        [19, 8],
        [18, 7],
        [18, 6],
      ]);
    [6, 9, 12].forEach((c, i) => {
      for (let y = on ? 8 : 9; y <= 13; y++) {
        const wig = [0, 1, 1, 0, 0, -1, -1, 0][(y + t + i * 3) % 8];
        const lean = on
          ? Math.round(((9.5 - c) * (13 - y)) / 9)
          : y < 11
            ? Math.sign(c - 9) * (11 - y)
            : 0;
        g.p(c + wig + lean, y, "+");
      }
    });
  },
};

// ---- door: the sleeper sleeps, the door opens, CO2 bubbles drift out ----
const DOOR_LEAF = [
  (g) => g.r(19, 5, 6, 14, "+").r(20, 11, 1, 2),
  (g) => g.r(21, 5, 4, 14, "+").r(22, 11, 1, 2),
  (g) => g.r(23, 5, 2, 14, "+"),
];
S.door = {
  w: 28,
  h: 20,
  T: 20,
  dur: 5,
  rest: 10,
  draw(g, t) {
    g.s(0, 12, BED);
    g.r(0, 19, 28, 1, "+");
    g.r(18, 4, 8, 1).r(18, 4, 1, 15).r(25, 4, 1, 15);
    DOOR_LEAF[t < 2 || t >= 18 ? 0 : t === 2 || t === 17 ? 1 : 2](g);
    const zp = t % 4;
    zz(g, 4 + zp, 8 - zp, zp === 3 ? "+" : "#");
    const q = (t + 2) % 4;
    zz(g, 9 + q, 5 - q, "+");
    if (t >= 3 && t <= 16) {
      [0, 2, 4].forEach((o) => {
        const k = t - 3 - o;
        if (k < 0) return;
        const step = k % 7;
        const x = 9 + step * 2;
        const y = 11 - (step % 3 === 1 ? 1 : 0) - (o === 2 ? 2 : 0);
        if (x <= 25) g.s(x, y - 1, [".+.", "+.+", ".+."]);
      });
    }
  },
};

// ---- vent: the wall fan spins, fresh air flows down over the bed ----
const BLADES = [
  [
    [0, -2],
    [0, -1],
    [0, 1],
    [0, 2],
  ],
  [
    [2, -2],
    [1, -1],
    [-1, 1],
    [-2, 2],
  ],
  [
    [-2, 0],
    [-1, 0],
    [1, 0],
    [2, 0],
  ],
  [
    [-2, -2],
    [-1, -1],
    [1, 1],
    [2, 2],
  ],
];
const AIR = [
  [16, 10, 8],
  [19, 10, 10],
  [22, 10, 11],
].map(([x0, y0, n]) => Array.from({ length: n }, (_, s) => [x0 - s, y0 + Math.floor(s / 2)]));
S.vent = {
  w: 28,
  h: 20,
  T: 8,
  dur: 2,
  rest: 0,
  draw(g, t) {
    g.box(13, 0, 15, 9);
    g.s(15, 1, ["..+++..", ".+...+.", "+.....+", "+.....+", "+.....+", ".+...+.", "..+++.."]);
    g.r(23, 2, 3, 1, "+").r(23, 4, 3, 1, "+").r(23, 6, 3, 1, "+");
    g.pts(BLADES[t % 4].map(([x, y]) => [18 + x, 4 + y]));
    g.p(18, 4);
    AIR.forEach((path, i) =>
      path.forEach(([x, y], j) => {
        if ((((j - t + i * 2) % 4) + 4) % 4 < 2) g.p(x, y, "+");
      }),
    );
    g.s(0, 12, BED);
    g.r(0, 19, 28, 1, "+");
    const q = Math.floor(t / 2) % 4;
    zz(g, 5 + q, 8 - q, q === 3 ? "+" : "#");
  },
};

// ---- thermo: press minus, 23° becomes 22°, the floor's heat calms down ----
// a 1-dot circle r=7 around (8,8), open at the bottom, ordered clockwise from bottom-left
const RING = (() => {
  const set = new Map();
  for (let x = 0, y = 7, d = 1 - 7; x <= y; x++) {
    [
      [x, y],
      [y, x],
      [-x, y],
      [-y, x],
      [x, -y],
      [y, -x],
      [-x, -y],
      [-y, -x],
    ].forEach(([dx, dy]) => set.set(`${dx},${dy}`, [dx, dy]));
    if (d < 0) d += 2 * x + 3;
    else {
      d += 2 * (x - y) + 5;
      y--;
    }
  }
  const ang = ([dx, dy]) => (Math.atan2(dx, dy) * 180) / Math.PI;
  const cw = (p) => (360 - ang(p) + 360) % 360;
  return [...set.values()]
    .filter((p) => Math.abs(ang(p)) > 38)
    .sort((p, q) => cw(p) - cw(q))
    .map(([dx, dy]) => [8 + dx, 8 + dy]);
})();
const heatWave = (g, x, y, ph, big) => {
  if (big)
    g.pts([
      [x, y + ph],
      [x + 1, y + 1 - ph],
      [x + 2, y + ph],
      [x + 3, y + 1 - ph],
      [x + 4, y + ph],
    ]);
  else g.r(x, y + 1, 5, 1, "+");
};
S.thermo = {
  w: 28,
  h: 20,
  T: 16,
  dur: 4,
  rest: 8,
  draw(g, t) {
    const after = t >= 5 && t <= 14;
    const lit = Math.round(RING.length * (after ? 0.55 : 0.8));
    RING.forEach(([x, y], i) => g.p(x, y, i < lit ? (after ? "y" : "#") : "+"));
    const c = after ? "y" : "#";
    g.s(4, 6, FONT[2], c)
      .s(8, 6, after ? FONT[2] : FONT[3], c)
      .s(12, 6, FONT.deg, c);
    if (t === 4) g.r(19, 6, 7, 7).r(21, 9, 3, 1, "_");
    else g.box(19, 5, 7, 7).r(21, 8, 3, 1);
    [1, 8, 15].forEach((x) => heatWave(g, x, 16, t % 2, !after));
    g.r(0, 19, 18, 1, "+");
  },
};

// ---- win: the sash slides open, a breeze comes in, the sun is out ----
const SASH = [0, 0, 3, 6, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 6, 3, 0, 0];
S.win = {
  w: 32,
  h: 23,
  T: 20,
  dur: 5,
  rest: 10,
  draw(g, t) {
    const off = SASH[t];
    if (off === 10)
      [
        [7, 0],
        [11, 5],
        [15, 2],
      ].forEach(([y, o]) => {
        for (let x = 0; x < 24; x++) {
          const k = (((x - (t - 4) * 2 - o) % 10) + 10) % 10;
          if (k < 5) g.p(x, y - (k >= 1 && k <= 3 ? 1 : 0), "+");
        }
      });
    g.box(1, 2, 21, 20);
    g.r(11, 3, 1, 18);
    g.pts(
      [
        [17, 6],
        [16, 7],
        [15, 8],
        [18, 6],
      ],
      "+",
    );
    g.r(2 + off, 3, 9, 18, "_");
    g.box(1 + off, 2, 11, 20);
    g.pts(
      [
        [8 + off, 6],
        [7 + off, 7],
        [6 + off, 8],
        [9 + off, 6],
      ],
      "+",
    );
    g.r(3 + off, 11, 1, 3);
    g.r(26, 2, 3, 5, "y").r(25, 3, 5, 3, "y");
    g.pts(
      t % 2 === 0
        ? [
            [27, 0],
            [27, 8],
            [23, 4],
            [31, 4],
          ]
        : [
            [24, 1],
            [30, 1],
            [24, 7],
            [30, 7],
          ],
      "y",
    );
  },
};

// ---- humid: mist puffs rise from the humidifier ----
const PUFF = [".++.", "++++", ".++."];
const RINGPUFF = [".++.", "+..+", "+..+", ".++."];
S.humid = {
  w: 18,
  h: 18,
  T: 8,
  dur: 2.4,
  rest: 2,
  draw(g, t) {
    g.r(7, 8, 4, 1).r(6, 9, 6, 1);
    g.r(4, 10, 10, 8).p(4, 10, "_").p(13, 10, "_").p(4, 17, "_").p(13, 17, "_");
    g.r(6, 13, 6, 3, "_").r(6, 14, 6, 2, "+");
    g.p(9, 11, "_");
    [0, 3, 6].forEach((o, i) => {
      const k = (t + o) % 8;
      const sway = i % 2 ? 1 : -1;
      if (k < 2) g.r(8, 7 - k * 2, 2, 1);
      else if (k < 5) g.s(7 + (k === 4 ? sway : 0), 8 - k * 2, PUFF, "+");
      else if (k < 7) g.s(7 + sway, Math.max(0, 8 - k * 2), RINGPUFF, "+");
    });
  },
};

// ---- dust: fine dust drifting over the apartment blocks; how many specks depends on today's air ----
// Specks move one dot right per tick and wrap, so 18 ticks make a seamless loop.
const SPECKS = [
  [2, 2],
  [11, 1],
  [7, 5],
  [15, 4],
  [4, 8],
  [13, 9],
  [9, 3],
  [1, 6],
  [16, 7],
  [6, 10],
  [12, 6],
  [3, 11],
];
const BOB = [0, 1, 1, 0, -1, -1];
const dust = (count, bright) => ({
  w: 18,
  h: 18,
  T: 18,
  dur: 4.5,
  rest: 0,
  draw(g, t) {
    // blocks on the ground, a lit window or two
    g.r(0, 13, 4, 5).r(5, 10, 4, 8).r(10, 12, 3, 6).r(14, 9, 4, 9);
    g.r(6, 12, 1, 1, "_").r(15, 11, 1, 1, "_").r(15, 14, 1, 1, "_").r(1, 15, 1, 1, "_");
    SPECKS.slice(0, count).forEach(([x, y], i) => {
      const px = (x + t) % 18;
      const py = y + BOB[(t + i) % 6];
      g.p(px, py, bright && i % 2 === 0 ? "#" : "+");
      if (bright && i % 3 === 0) g.p((px + 1) % 18, py, "+");
    });
  },
});
S["dust-good"] = dust(3, false);
S["dust-ok"] = dust(6, false);
S["dust-bad"] = dust(12, true);

// ---- build: unique frames become <g class="fr fN">, each shown by its own step-end keyframes ----
const built = new Map();
const build = (key) => {
  if (built.has(key)) return built.get(key);
  const def = S[key];
  const frames = [];
  const index = new Map();
  const seq = [];
  for (let t = 0; t < def.T; t++) {
    const g = grid(def.w, def.h);
    def.draw(g, t);
    const svg = toSVG(g);
    if (!index.has(svg)) {
      index.set(svg, frames.length);
      frames.push(svg);
    }
    seq.push(index.get(svg));
  }
  const rest = seq[def.rest];
  const svg = frames
    .map((f, j) => `<g class="fr f${j}${j === rest ? " rest" : ""}">${f}</g>`)
    .join("");
  let css = "";
  frames.forEach((_, j) => {
    let kf = "";
    let prev = null;
    seq.forEach((v, i) => {
      const o = v === j ? 1 : 0;
      if (o !== prev) kf += `${+((i * 100) / def.T).toFixed(3)}%{opacity:${o}}`;
      prev = o;
    });
    kf += `100%{opacity:${prev}}`;
    css += `@keyframes px-${key}-${j}{${kf}}.pixel--${key} .f${j}{animation:px-${key}-${j} ${def.dur}s step-end infinite}\n`;
  });
  const out = { svg, css, viewBox: `0 0 ${def.w} ${def.h}` };
  built.set(key, out);
  return out;
};

// With "reduce motion" on, the frames are drawn but never cycled: each scene rests on its "on" frame.
const still = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

export const initPixels = (root = document) => {
  const slots = [...root.querySelectorAll("svg[data-pixel]")].filter((el) => S[el.dataset.pixel]);
  if (!slots.length) return;
  let style = document.getElementById("pixel-frames");
  if (!style) {
    style = document.createElement("style");
    style.id = "pixel-frames";
    document.head.append(style);
  }
  for (const el of slots) {
    const key = el.dataset.pixel;
    const scene = build(key);
    if (!still() && !style.dataset[key.replace("-", "_")]) {
      style.append(scene.css);
      style.dataset[key.replace("-", "_")] = "1";
    }
    el.setAttribute("viewBox", scene.viewBox);
    el.classList.add(`pixel--${key}`);
    el.innerHTML = scene.svg;
  }
};
