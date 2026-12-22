// Redraws a forecast screen that has gone out of date: when the app is opened again, and while it stays open.
// "Out of date" is an earlier half hour on the clock: the server keeps a forecast for 30 minutes, and a recommended
// hour is over at :00.
const HALF_HOUR_MS = 30 * 60 * 1000;
const CHECK_MS = 60 * 1000;
const halfHour = (ms) => Math.floor(ms / HALF_HOUR_MS);

// drawnAt: when the server drew the screen (ms), 0 when it only sent a placeholder.
// load(): fetches and redraws; resolves to true once that worked, otherwise it is tried again at the next check.
// ready(): false while the screen must not be replaced.
export const keepFresh = (drawnAt, load, ready) => {
  let drawn = halfHour(drawnAt);
  let loading = false;
  const check = async () => {
    const now = halfHour(Date.now());
    const unseen = drawn > 0 && document.visibilityState !== "visible";
    if (loading || drawn === now || unseen || !ready()) return;
    loading = true;
    if (await load()) drawn = now;
    loading = false;
  };
  document.addEventListener("visibilitychange", check);
  window.addEventListener("pageshow", check); // also a page brought back by the back button
  window.addEventListener("hashchange", check); // a sheet was closed
  setInterval(check, CHECK_MS);
  check();
};
