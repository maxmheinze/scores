// Live updates for every page: poll a tiny version endpoint and refresh the page content
// when something changed. Also ticks countdowns and running game clocks.
(function () {
  "use strict";
  const body = document.body;
  const liveUrl = body.dataset.liveUrl;
  let version = body.dataset.version;
  const serverNow = Date.parse(body.dataset.now || "");
  const offset = isNaN(serverNow) ? 0 : serverNow - Date.now(); // fake clock support
  const now = () => Date.now() + offset;

  function pad(n) { return String(n).padStart(2, "0"); }

  function formatCountdown(ms) {
    if (ms <= 0) return "now";
    const s = Math.floor(ms / 1000);
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    if (h > 23) return Math.floor(h / 24) + "d " + (h % 24) + "h";
    if (h > 0) return h + ":" + pad(m) + ":" + pad(sec);
    return pad(m) + ":" + pad(sec);
  }

  function tick() {
    document.querySelectorAll("[data-countdown]").forEach((el) => {
      el.textContent = formatCountdown(Date.parse(el.dataset.countdown) - now());
    });
    document.querySelectorAll("[data-clock]").forEach((el) => {
      let s = parseInt(el.dataset.clock, 10);
      if (el.dataset.running === "1") s += Math.max(0, Math.floor((now() - Date.parse(el.dataset.clockAt)) / 1000));
      el.textContent = pad(Math.floor(s / 60)) + ":" + pad(s % 60);
    });
  }

  async function refreshContent() {
    const region = document.getElementById("live-region");
    if (!region) { return; }
    const res = await fetch(location.href, { headers: { "X-Live": "1" }, credentials: "same-origin" });
    if (!res.ok) return;
    const html = await res.text();
    const doc = new DOMParser().parseFromString(html, "text/html");
    const fresh = doc.getElementById("live-region");
    if (fresh) {
      const scroll = window.scrollY;
      region.replaceWith(fresh);
      window.scrollTo(0, scroll);
      const b = doc.body;
      if (b && b.dataset.now) {
        // keep clocks consistent with the new server snapshot
        document.body.dataset.now = b.dataset.now;
      }
    }
  }

  async function poll() {
    if (document.hidden || !liveUrl) return;
    try {
      const res = await fetch(liveUrl, { credentials: "same-origin", cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      if (String(data.v) !== String(version)) {
        version = data.v;
        await refreshContent();
      }
    } catch (e) { /* offline: try again later */ }
  }

  tick();
  setInterval(tick, 1000);
  if (liveUrl && document.getElementById("live-region")) {
    setInterval(poll, 5000);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
  }

  // Auto-submit selects marked with data-autosubmit (no inline scripts allowed by our CSP)
  document.addEventListener("change", (e) => {
    if (e.target.matches("[data-autosubmit]")) e.target.form.submit();
  });
  document.addEventListener("submit", (e) => {
    const msg = e.target.dataset.confirm;
    if (msg && !window.confirm(msg)) e.preventDefault();
  });
})();
