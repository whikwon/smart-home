// Today's weather strip. Pages render it in place when the server already has today's forecast;
// otherwise they render a same-size placeholder (data-loading) and this fills it in, so nothing below moves.
import { initPixels } from "./pixel.js";

for (const slot of document.querySelectorAll("[data-today][data-loading]")) {
  const params = new URLSearchParams();
  if (slot.dataset.complex) params.set("complex", slot.dataset.complex);
  if (slot.dataset.era) params.set("era", slot.dataset.era);
  if ("compact" in slot.dataset) params.set("compact", "1");
  fetch(`/today/strip?${params}`)
    .then((response) => (response.ok ? response.text() : ""))
    .then((html) => {
      if (!html) return;
      const open = slot.querySelector("details")?.open ?? false;
      slot.innerHTML = html;
      const details = slot.querySelector("details");
      if (details) details.open = open; // keep it as the reader left it
      delete slot.dataset.loading;
      initPixels(slot);
    })
    .catch(() => {
      // keep the placeholder: the page works without it
    });
}
