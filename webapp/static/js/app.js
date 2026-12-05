// Shared on every page: card sheets (see sheet.js) and the service worker that makes the site installable.
import { initPixels } from "./pixel.js";
import { initSheets } from "./sheet.js";

initSheets();
initPixels();

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {
    // the site works the same without it
  });
}
