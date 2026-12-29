// Live updates for every page: poll a tiny version endpoint and refresh the page content
// when something changed. Also ticks countdowns and running game clocks.
(function () {
  "use strict";
  const body = document.body;
  const liveUrl = body.dataset.liveUrl;
  let version = body.dataset.version;
  const serverNow = Date.parse(body.dataset.now || "");
  // server time (supports the test clock, which may run faster than real time)
  const speed = parseFloat(body.dataset.speed || "1") || 1;
  const loadedAt = Date.now();
  const now = () => (isNaN(serverNow) ? Date.now() : serverNow + (Date.now() - loadedAt) * speed);

  function pad(n) { return String(n).padStart(2, "0"); }

  function formatCountdown(ms) {
    if (ms <= 0) return window.gettext ? gettext("now") : "now";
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
    document.querySelectorAll("[data-hide-at]").forEach((el) => {
      el.hidden = now() >= Date.parse(el.dataset.hideAt);
    });
    document.querySelectorAll("[data-clock]").forEach((el) => {
      let s = parseInt(el.dataset.clock, 10);
      if (el.dataset.running === "1") s += Math.max(0, Math.floor((now() - Date.parse(el.dataset.clockAt)) / 1000));
      if (el.dataset.clockMax) s = Math.min(s, parseInt(el.dataset.clockMax, 10));  // clock stops at the end of the period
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

// Bracket connectors: an elbow line from each game to the game its winner moves on to.
(function () {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  function draw() {
    document.querySelectorAll(".bracket").forEach((bracket) => {
      bracket.querySelectorAll(".bracket-lines").forEach((el) => el.remove());
      const box = bracket.getBoundingClientRect();
      // place each game halfway between the games that feed it
      const GAP = 12;
      bracket.querySelectorAll(".round").forEach((round, i) => {
        const matches = Array.from(round.querySelectorAll(".match"));
        matches.forEach((m) => { m.style.marginTop = ""; });
        if (i === 0) return;
        matches.forEach((m) => {
          const prev = m.previousElementSibling;
          const cursor = prev ? prev.getBoundingClientRect().bottom + GAP : m.getBoundingClientRect().top;
          const mids = m.dataset.from.trim().split(/\s+/).filter(Boolean)
            .map((id) => bracket.querySelector('.match[data-m="' + id + '"]'))
            .filter(Boolean).map((f) => { const r = f.getBoundingClientRect(); return r.top + r.height / 2; });
          const height = m.getBoundingClientRect().height;
          const want = mids.length ? mids.reduce((a, b) => a + b, 0) / mids.length - height / 2 : cursor;
          const top = Math.max(want, cursor);
          m.style.marginTop = (top - cursor) + "px";
        });
      });
      const svg = document.createElementNS(NS, "svg");
      svg.setAttribute("class", "bracket-lines");
      svg.setAttribute("width", bracket.scrollWidth);
      svg.setAttribute("height", bracket.scrollHeight);
      const pos = (el) => {
        const r = el.getBoundingClientRect();
        return { left: r.left - box.left + bracket.scrollLeft, right: r.right - box.left + bracket.scrollLeft,
                 mid: r.top - box.top + bracket.scrollTop + r.height / 2 };
      };
      bracket.querySelectorAll(".match[data-from]").forEach((to) => {
        to.dataset.from.trim().split(/\s+/).filter(Boolean).forEach((id) => {
          const from = bracket.querySelector('.match[data-m="' + id + '"]');
          if (!from) return;
          const a = pos(from), b = pos(to);
          if (b.left <= a.right) return;
          const x = a.right + (b.left - a.right) / 2;
          const path = document.createElementNS(NS, "path");
          path.setAttribute("d", `M${a.right} ${a.mid} H${x} V${b.mid} H${b.left}`);
          svg.appendChild(path);
        });
      });
      bracket.prepend(svg);
    });
  }
  window.addEventListener("load", draw);
  window.addEventListener("resize", draw);
  new MutationObserver((changes) => {
    if (changes.some((c) => Array.from(c.addedNodes).some((n) => n.nodeType === 1 && (n.id === "live-region" || n.querySelector?.(".bracket"))))) draw();
  }).observe(document.body, { childList: true, subtree: true });
})();

// Sortable tables: click a column header of a <table data-sortable> to sort by it, click again to flip.
// Numbers sort high to low first, text A to Z. The choice survives live refreshes of the page content.
(function () {
  "use strict";
  const chosen = {};  // table key -> {col, dir}
  const fold = (s) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().trim();
  function value(td) {
    const raw = (td.dataset.sort ?? td.textContent).trim();
    const m = raw.replace(",", ".").match(/^[+−-]?\d+(\.\d+)?/);
    return m ? { n: parseFloat(m[0].replace("−", "-")) } : { s: fold(raw) };
  }
  function key(table) {
    return table.dataset.sortable || Array.from(document.querySelectorAll("table[data-sortable]")).indexOf(table);
  }
  function sort(table, col, dir) {
    const body = table.tBodies[0];
    if (!body) return;
    const rows = Array.from(body.rows).filter((r) => r.cells.length > col);
    const keyed = rows.map((r, i) => ({ r, i, v: value(r.cells[col]) }));
    keyed.sort((a, b) => {
      let c;
      if (a.v.n !== undefined && b.v.n !== undefined) c = a.v.n - b.v.n;
      else if (a.v.n !== undefined) c = -1;
      else if (b.v.n !== undefined) c = 1;
      else c = a.v.s.localeCompare(b.v.s, undefined, { numeric: true });
      return c * dir || a.i - b.i;
    });
    keyed.forEach((k) => body.appendChild(k.r));
    table.querySelectorAll("thead th").forEach((th, i) => {
      if (i === col) th.setAttribute("aria-sort", dir > 0 ? "ascending" : "descending");
      else th.removeAttribute("aria-sort");
    });
  }
  function prepare(root) {
    root.querySelectorAll("table[data-sortable]").forEach((table) => {
      const head = table.tHead && table.tHead.rows[0];
      if (!head) return;
      Array.from(head.cells).forEach((th, col) => {
        if (th.hasAttribute("data-nosort") || !th.textContent.trim()) return;
        th.classList.add("sortable");
        th.tabIndex = 0;
      });
      const c = chosen[key(table)];
      if (c) sort(table, c.col, c.dir);
    });
  }
  function onHead(e) {
    const th = e.target.closest("table[data-sortable] thead th.sortable");
    if (!th) return;
    if (e.type === "keydown" && e.key !== "Enter" && e.key !== " ") return;
    e.preventDefault();
    const table = th.closest("table");
    const col = th.cellIndex;
    const k = key(table);
    const was = chosen[k];
    let dir;
    if (was && was.col === col) dir = -was.dir;
    else {
      const first = table.tBodies[0] && table.tBodies[0].rows[0];
      dir = first && first.cells[col] && value(first.cells[col]).n !== undefined ? -1 : 1;
    }
    chosen[k] = { col, dir };
    sort(table, col, dir);
  }
  document.addEventListener("click", onHead);
  document.addEventListener("keydown", onHead);
  prepare(document);
  new MutationObserver((changes) => {
    changes.forEach((c) => c.addedNodes.forEach((n) => { if (n.nodeType === 1) prepare(n); }));
  }).observe(document.body, { childList: true, subtree: true });
})();

// Filter a list while typing: <input data-filter="#list-id">; items carry data-name (or use their text).
(function () {
  "use strict";
  const fold = (s) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  document.addEventListener("input", (e) => {
    const input = e.target.closest("[data-filter]");
    if (!input) return;
    const list = document.querySelector(input.dataset.filter);
    if (!list) return;
    const words = fold(input.value).split(/\s+/).filter(Boolean);
    let shown = 0;
    list.querySelectorAll("[data-name]").forEach((el) => {
      const name = fold(el.dataset.name);
      const hit = words.every((w) => name.includes(w));
      const keep = hit || (el.querySelector("input:checked") !== null);
      el.hidden = !keep;
      if (keep) shown++;
    });
    const none = list.querySelector("[data-filter-empty]");
    if (none) none.hidden = shown > 0;
  });
  // Enter only searches: it must not send the form around the list
  document.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.closest("[data-filter]")) e.preventDefault();
  });
})();
