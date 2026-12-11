// Today's weather strip. Pages render it in place when the server already has today's forecast;
// otherwise they render a same-size placeholder (data-loading) and this fills it in, so nothing below moves.
import { initPixels } from "./pixel.js";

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

for (const slot of document.querySelectorAll("[data-today][data-loading]")) {
  const params = new URLSearchParams();
  if (slot.dataset.complex) params.set("complex", slot.dataset.complex);
  if (slot.dataset.era) params.set("era", slot.dataset.era);
  if (slot.dataset.run) params.set("run", slot.dataset.run);
  if ("compact" in slot.dataset) params.set("compact", "1");
  const page = new URLSearchParams(location.search);
  for (const key of ["pm", "wx"]) if (page.get(key)) params.set(key, page.get(key)); // design previews
  fetch(`/today/strip?${params}`)
    .then((response) => (response.ok ? response.text() : ""))
    .then((html) => {
      if (!html) return;
      const open = slot.querySelector("details")?.open ?? false;
      slot.innerHTML = html;
      const details = slot.querySelector("details");
      if (details) details.open = open; // keep it as the reader left it
      delete slot.dataset.loading;
      const time = slot.querySelector("[data-forecast-time]")?.dataset.forecastTime;
      const foot = document.querySelector("[data-forecast]");
      if (time && foot) foot.textContent = time; // the forecast time sits at the page's end
      initPixels(slot);
      loadRegions(slot);
    })
    .catch(() => {
      // keep the placeholder: the page works without it
    });
}
