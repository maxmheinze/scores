// Scoreboard: full screen, keep the screen awake, count penalties down from the game clock.
(function () {
  "use strict";
  const btn = document.getElementById("board-fullscreen");
  let wakeLock = null;
  async function keepAwake() {
    try { if ("wakeLock" in navigator) wakeLock = await navigator.wakeLock.request("screen"); } catch (e) { /* not allowed */ }
  }
  btn.addEventListener("click", () => {
    const el = document.documentElement;
    if (document.fullscreenElement) document.exitFullscreen();
    else if (el.requestFullscreen) el.requestFullscreen();
    keepAwake();
  });
  document.addEventListener("visibilitychange", () => { if (wakeLock !== null && document.visibilityState === "visible") keepAwake(); });

  function pad(n) { return String(n).padStart(2, "0"); }
  function tick() {
    const clock = document.querySelector(".board-clock[data-clock]");
    if (!clock) return;
    const m = clock.textContent.trim().match(/^(\d+):(\d\d)$/);  // live.js keeps this text up to date
    if (!m) return;
    const now = parseInt(clock.dataset.offset || "0", 10) + parseInt(m[1], 10) * 60 + parseInt(m[2], 10);
    document.querySelectorAll("[data-pen-end]").forEach((el) => {
      const left = parseInt(el.dataset.penEnd, 10) - now;
      el.hidden = left <= 0;
      el.querySelector("b").textContent = pad(Math.floor(Math.max(left, 0) / 60)) + ":" + pad(Math.max(left, 0) % 60);
    });
  }
  setInterval(tick, 250);
  tick();
})();
