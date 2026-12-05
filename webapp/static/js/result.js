// Result page: poll the run until each part is done, then swap in the server-rendered fragment.
// Without JS a manual reload shows the same result; the tabs and cards still work as plain links.
import { initPixels } from "./pixel.js";

const root = document.querySelector("[data-run]");
const results = document.querySelector("[data-show]");
const tabs = document.querySelector("[data-tabs]");

// One list at a time: 난방 / 공기질 / 맞교환. The tabs are links (?tab=) that work without JS; here they switch
// in place, and the URL follows so back and reload come back to the same list. CSS hides the other panels,
// so fragments swapped in later need nothing.
const showTab = (name) => {
  results.dataset.show = name;
  for (const link of tabs.querySelectorAll("[data-tab]")) {
    if (link.dataset.tab === name) link.setAttribute("aria-current", "true");
    else link.removeAttribute("aria-current");
  }
  const url = new URL(location.href);
  url.searchParams.set("tab", name);
  history.replaceState(history.state, "", url);
};
const POLL_MS = 2000;

const swap = async (runId, part, state) => {
  const slot = document.querySelector(`[data-part-slot="${part}"]`);
  if (!slot) return;
  const response = await fetch(`/runs/${runId}/part/${part}`);
  if (!response.ok) return;
  slot.innerHTML = await response.text();
  slot.dataset.state = state;
  initPixels(slot);
};

const poll = async (runId) => {
  let status;
  try {
    const response = await fetch(`/api/runs/${runId}`, { cache: "no-store" });
    status = await response.json();
  } catch {
    setTimeout(() => poll(runId), POLL_MS * 2);
    return;
  }
  const heatSlot = document.querySelector('[data-part-slot="heat"]');
  if (
    status.heat !== "queued" &&
    status.heat !== "running" &&
    heatSlot?.dataset.state !== status.heat
  ) {
    // The summary panel depends on the heating result too: reload once, cheaply, while air is still running.
    location.reload();
    return;
  }
  const airSlot = document.querySelector('[data-part-slot="air"]');
  if (
    status.air !== "queued" &&
    status.air !== "running" &&
    airSlot?.dataset.state !== status.air
  ) {
    await swap(runId, "air", status.air);
    await swap(runId, "top", status.air);
  }
  if (!status.done) setTimeout(() => poll(runId), POLL_MS);
};

if (results && tabs) {
  tabs.addEventListener("click", (event) => {
    const link = event.target instanceof Element ? event.target.closest("[data-tab]") : null;
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    showTab(link.dataset.tab);
  });
}

if (root) {
  const pending = [...document.querySelectorAll("[data-part-slot]")].some(
    (slot) => slot.dataset.state === "queued" || slot.dataset.state === "running",
  );
  if (pending) poll(root.dataset.run);
}
