// Today's weather strip. Pages render it in place when the server already has today's forecast; otherwise they render
// a same-size placeholder (data-loading) and this fills it in, so nothing below moves. Later it keeps the strip up to
// date (fresh.js).
import { keepFresh } from "./fresh.js";
import { initPixels } from "./pixel.js";

const LATE = " · 업데이트가 늦어지고 있어요"; // the words partials/today.html uses for an old forecast
const TIMEOUT_MS = 20 * 1000; // the server itself waits up to 12 s for the forecast service

// The map sheet's regions (partials/regions.html), when the server had none cached for the page.
const loadRegions = (root) => {
  for (const box of root.querySelectorAll("[data-regions][data-pending]")) {
    const complex = box.closest("[data-today]")?.dataset.complex ?? "";
    fetch(`/today/regions?${new URLSearchParams({ complex })}`)
      .then((response) => (response.ok ? response.text() : ""))
      .then((html) => {
        if (!html) return;
        box.querySelector(".regions__body")?.remove();
        box.insertAdjacentHTML("beforeend", html);
        delete box.dataset.pending;
      })
      .catch(() => {
        // keep "불러오는 중": the rest of the page works without it
      });
  }
};
loadRegions(document);

const page = new URLSearchParams(location.search);

// The sky behind the page follows the hour too, with the phone's status bar in its top colour (base.html).
const paintSky = (phase) => {
  if (!phase || page.has("sky")) return; // ?sky= previews one sky
  const root = document.documentElement;
  root.dataset.sky = phase;
  const bar = document.querySelector('meta[name="theme-color"]');
  if (bar) bar.content = getComputedStyle(root).getPropertyValue("--sky-top").trim();
};

for (const slot of document.querySelectorAll("[data-today]")) {
  const params = new URLSearchParams();
  for (const key of ["complex", "era", "run"])
    if (slot.dataset[key]) params.set(key, slot.dataset[key]);
  for (const key of ["pm", "wx"]) if (page.get(key)) params.set(key, page.get(key)); // design previews
  const foot = document.querySelector("[data-forecast]"); // the forecast time sits at the page's end

  const load = async () => {
    let html = "";
    try {
      const response = await fetch(`/today/strip?${params}`, {
        signal: AbortSignal.timeout(TIMEOUT_MS),
      });
      if (response.ok) html = await response.text();
    } catch {
      // no connection: keep what is there, the page works without it
    }
    if (!html) {
      if (foot?.textContent && !foot.textContent.endsWith(LATE)) foot.textContent += LATE;
      return false;
    }
    const focused = slot.contains(document.activeElement)
      ? document.activeElement.getAttribute("href")
      : null;
    slot.innerHTML = html;
    if (focused)
      slot.querySelector(`a[href="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
    delete slot.dataset.loading;
    const strip = slot.querySelector("[data-phase]");
    if (foot) foot.textContent = strip?.dataset.forecastTime ?? "";
    paintSky(strip?.dataset.phase);
    initPixels(slot);
    loadRegions(slot);
    return Boolean(strip?.dataset.forecastTime); // the server had no forecast either: ask again in a minute
  };

  const drawnAt = "loading" in slot.dataset ? 0 : Number(slot.dataset.drawn);
  keepFresh(drawnAt, load, () => !slot.querySelector(".sheet:target")); // an open sheet is not pulled away
}
