// Room-by-room airflow on the home's drawing (partials/plan.html, /runs/{id}/airflow, airlab/roomflow.py).
// Pixel chevrons light up along the way the air takes; each room's warm tint is the share of old air still in it, played
// from the moment the windows open. Tapping a window opens or closes it; tapping a room opens or closes its door.
// The server solves each combination; this file only draws it. Reduced motion: the chevrons stay still, the
// time still scrubs.

const NS = "http://www.w3.org/2000/svg";
const PLAY_MS = 9000;
const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const el = (name, attrs, parent) => {
  const node = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  parent?.appendChild(node);
  return node;
};

export const initAirflow = (root) => {
  const box = root.querySelector("[data-airflow]");
  if (!box) return;
  const svg = box.querySelector("[data-af-svg]");
  const bar = box.querySelector("[data-af-bar]");
  const range = box.querySelector("[data-af-time]");
  const clock = box.querySelector("[data-af-clock]");
  const summary = box.querySelector("[data-af-summary]");
  const state = { open: null, shut: [] };
  let data = null;
  let overlays = [];
  let pct = [];
  let started = 0;
  let playing = false;

  const showTime = (i) => {
    range.value = String(i);
    clock.textContent = `연 지 ${Math.round(data.times[i])}분`;
    data.rooms.forEach((r, k) => {
      // how much of the room's air has changed, in five colour steps like the fine-dust grades, and the %
      const changed = 1 - r.old[i];
      const step = Math.min(4, Math.floor(changed * 5));
      overlays[k].setAttribute("class", `airflow__old airflow__old--s${step}`);
      pct[k].textContent = `${Math.round(changed * 10) * 10}%`;
    });
  };

  const frame = (now) => {
    if (!svg.isConnected) return; // the card was swapped for a newer one
    if (playing) {
      const f = Math.min(1, (now - started) / PLAY_MS);
      showTime(Math.round(f * stopAt()));
      if (f >= 1) playing = false; // rests on the recommended minutes, the state the card promises
    }
    requestAnimationFrame(frame);
  };

  const build = () => {
    svg.replaceChildren();
    svg.setAttribute("viewBox", data.view);
    overlays = [];
    pct = [];
    for (const r of data.rooms) {
      const g = el(
        "g",
        { class: `airflow__room${r.door ? " airflow__room--door" : ""}`, "data-room": r.id },
        svg,
      );
      el("rect", { x: r.x, y: r.y, width: r.w, height: r.h, class: "plan__room" }, g);
      overlays.push(
        el(
          "rect",
          { x: r.x, y: r.y, width: r.w, height: r.h, class: "airflow__old airflow__old--s0" },
          g,
        ),
      );
      el(
        "text",
        {
          x: r.x + r.w / 2,
          y: r.y + r.h / 2 - 0.6,
          "text-anchor": "middle",
          "font-size": 3,
          class: "plan__name",
        },
        g,
      ).textContent = r.name;
      pct.push(
        el(
          "text",
          {
            x: r.x + r.w / 2,
            y: r.y + r.h / 2 + 3.4,
            "text-anchor": "middle",
            "font-size": 2.8,
            class: "airflow__pct",
          },
          g,
        ),
      );
      if (r.shut) {
        el(
          "text",
          {
            x: r.x + r.w / 2,
            y: r.y + r.h / 2 + 6.6,
            "text-anchor": "middle",
            "font-size": 2.2,
            class: "airflow__pct",
          },
          g,
        ).textContent = "문 닫힘";
      }
    }
    for (const w of data.walls) {
      el(
        "line",
        {
          x1: w.x1,
          y1: w.y1,
          x2: w.x2,
          y2: w.y2,
          class: "plan__wall", // one wall colour here: core, neighbour and corridor don't matter for airing
          "stroke-width": w.kind === "out" ? 1 : 1.4,
          "stroke-linecap": "square",
        },
        svg,
      );
    }
    for (const w of data.windows) {
      const g = el(
        "g",
        {
          class: `airflow__win${w.open ? " airflow__win--open" : ""}`,
          "data-af-win": w.id, // not data-win: plan.js ticks the saved windows by that name
          role: "button",
          tabindex: "0",
          "aria-pressed": String(w.open),
          "aria-label": `${w.label} ${w.open ? "닫기" : "열기"}`,
        },
        svg,
      );
      el(
        "line",
        { x1: w.x1, y1: w.y1, x2: w.x2, y2: w.y2, class: "plan__hit", "stroke-width": 7 },
        g,
      );
      el(
        "line",
        {
          x1: w.x1,
          y1: w.y1,
          x2: w.x2,
          y2: w.y2,
          class: "airflow__glass",
          "stroke-width": 1.8,
          "stroke-linecap": "round",
        },
        g,
      );
    }
    // pixel chevrons along each way the air takes, lighting up one after another (webapp/chevrons.py)
    const layer = el("g", { class: "airflow__chevs", "aria-hidden": "true" }, svg);
    for (const c of data.chevrons) {
      const node = el(
        "path",
        {
          d: data.sprites[c.sprite],
          class: "plan__chev",
          transform: `translate(${c.x} ${c.y}) rotate(${c.rot})`,
        },
        layer,
      );
      node.style.animationDelay = `${(c.i * 0.12 - 3).toFixed(2)}s`; // in turn along each way
      node.style.animationDuration = `${c.dur}s`;
    }
    // room names and shares stay readable above the chevrons
    const labels = el("g", { class: "airflow__labels", "aria-hidden": "true" }, svg);
    for (const t of svg.querySelectorAll(".airflow__room text")) labels.append(t);
    range.max = String(data.times.length - 1);
    // the scale under the track: its end, and a mark at the minutes the card recommends
    const end = data.times[data.times.length - 1];
    box.querySelector("[data-af-end]").textContent = `${Math.round(end)}분`;
    const mark = box.querySelector("[data-af-mark]");
    const want = Number(box.dataset.openMin);
    if (want > 0 && want <= end) {
      mark.style.left = `${(want / end) * 100}%`;
      mark.textContent = `${want}분`;
      mark.hidden = false;
      if (end - want <= 4) box.querySelector("[data-af-end]").textContent = ""; // no collision at the end
    }
    // the same rule as the yellow (old air at or above half), at the minutes the card recommends (webapp/plan.py)
    const openMin = Number(box.dataset.openMin) || 0;
    const list = (names) =>
      names.length <= 3
        ? names.join(" · ")
        : `${names.slice(0, 3).join(" · ")} 등 ${names.length}곳`;
    if (openMin) {
      const slow = data.slow_at_open || [];
      if (!slow.length)
        summary.textContent = `약 ${openMin}분 열면 모든 방 공기가 절반 넘게 바뀌어요`;
      else {
        const topic =
          list(slow) +
          (/[가-힣]$/.test(slow[slow.length - 1]) &&
          (slow[slow.length - 1].charCodeAt(0) - 0xac00) % 28
            ? "은"
            : "는");
        let text = `약 ${openMin}분 뒤에도 ${topic} 절반이 안 바뀌어요`;
        if (data.slow_shut) text += " · 방문을 열어 두면 빨라져요";
        if (data.clear_min) text += ` · ${data.clear_min}분쯤 열면 이 방들도 바뀌어요`;
        summary.textContent = text;
      }
    } else summary.textContent = data.summary;
    showTime(0);
  };

  // the index of the minutes the card recommends (or the end without one)
  const stopAt = () => {
    const want = Number(box.dataset.openMin) || 0;
    const last = data.times.length - 1;
    if (!want) return last;
    const i = data.times.findIndex((m) => m >= want);
    return i < 0 ? last : i;
  };

  const play = () => {
    started = performance.now();
    playing = !still;
    if (still) showTime(stopAt());
  };

  const load = async () => {
    const qs = new URLSearchParams();
    if (state.open) qs.set("open", state.open.join(","));
    if (state.shut.length) qs.set("shut", state.shut.join(","));
    if (box.dataset.openMin) qs.set("at", box.dataset.openMin);
    let response;
    try {
      response = await fetch(`/runs/${box.dataset.run}/airflow?${qs}`);
    } catch {
      return;
    }
    if (!response.ok) return;
    data = await response.json();
    state.open = data.open;
    state.shut = data.shut;
    build();
    play();
  };

  const toggle = (target) => {
    if (!data) return;
    const win = target.closest("[data-af-win]");
    const room = target.closest("[data-room]");
    if (win) {
      const id = win.dataset.afWin;
      state.open = state.open.includes(id)
        ? state.open.filter((x) => x !== id)
        : [...state.open, id];
    } else if (room && room.classList.contains("airflow__room--door")) {
      const id = room.dataset.room;
      state.shut = state.shut.includes(id)
        ? state.shut.filter((x) => x !== id)
        : [...state.shut, id];
    } else {
      return;
    }
    load();
  };

  svg.addEventListener("click", (event) => {
    if (event.target instanceof Element) toggle(event.target);
  });
  svg.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && event.target instanceof Element) {
      event.preventDefault();
      toggle(event.target);
    }
  });
  range.addEventListener("input", () => {
    playing = false;
    showTime(Number(range.value));
  });
  box.querySelector("[data-af-play]").addEventListener("click", play);

  box.querySelector("[data-af-fallback]").hidden = true;
  svg.removeAttribute("hidden"); // an SVG element has no `hidden` property
  bar.hidden = false;
  box.querySelector("[data-af-hint]").hidden = false;
  requestAnimationFrame(frame);
  load();
};
