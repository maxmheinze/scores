// Drag & drop for the tournament builder (desktop). Every action also has a
// non-drag fallback (select boxes / edit pages) for phones.
(function () {
  "use strict";
  function csrf() { const m = document.cookie.match(/csrftoken=([^;]+)/); return m ? m[1] : ""; }

  // ---- Schedule grid: move or swap games ----
  const sched = document.getElementById("sched");
  if (sched) {
    const moveUrl = sched.dataset.moveUrl;
    let dragged = null;
    document.querySelectorAll(".gcard[draggable=true]").forEach((card) => {
      card.addEventListener("dragstart", (e) => { dragged = card.dataset.game; e.dataTransfer.setData("text/plain", dragged); });
    });
    sched.querySelectorAll("td.cell").forEach((cell) => {
      cell.addEventListener("dragover", (e) => { e.preventDefault(); cell.classList.add("over"); });
      cell.addEventListener("dragleave", () => cell.classList.remove("over"));
      cell.addEventListener("drop", async (e) => {
        e.preventDefault();
        cell.classList.remove("over");
        const game = e.dataTransfer.getData("text/plain") || dragged;
        if (!game) return;
        const body = new URLSearchParams({ game, start: cell.dataset.start, rink: cell.dataset.rink });
        const res = await fetch(moveUrl, { method: "POST", body, credentials: "same-origin", headers: { "X-CSRFToken": csrf() } });
        if (!res.ok) { const d = await res.json().catch(() => ({})); alert(d.error || (window.gettext ? gettext("Could not move the game") : "Could not move the game")); }
        location.reload();
      });
    });
  }

  // ---- Teams step: fill in seeds from Elo or the all-time table ----
  document.querySelectorAll("[data-seed-from]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const by = btn.dataset.seedFrom;
      const items = Array.from(document.querySelectorAll("li[data-elo]")).filter((li) => li.querySelector("input[name^=seed_]"));
      const elo = (li) => -parseFloat(li.dataset.elo || "0");
      const rank = (li) => { const v = by === "elo" ? "" : li.dataset[by]; return v ? parseInt(v, 10) : 9999; };
      items.sort((a, b) => rank(a) - rank(b) || elo(a) - elo(b) || a.dataset.name.localeCompare(b.dataset.name));
      items.forEach((li, i) => {
        const input = li.querySelector("input[name^=seed_]");
        input.value = i + 1;
        input.dispatchEvent(new Event("input", { bubbles: true }));
      });
    });
  });

  // ---- Group board: drag teams between groups ----
  const board = document.getElementById("board");
  if (board) {
    const form = document.getElementById("board-form");
    let dragged = null;
    function cols() { return Array.from(board.querySelectorAll(".col")); }
    function sync() {
      cols().forEach((col) => {
        const input = col.querySelector("input[type=hidden]");
        if (input) input.value = Array.from(col.querySelectorAll(".item")).map((i) => i.dataset.team).join(",");
        col.querySelectorAll(".item select.move").forEach((s) => { s.value = col.dataset.group; });
      });
    }
    board.addEventListener("dragstart", (e) => { dragged = e.target.closest(".item"); });
    cols().forEach((col) => {
      col.addEventListener("dragover", (e) => {
        e.preventDefault();
        col.classList.add("over");
        const after = Array.from(col.querySelectorAll(".item")).find((i) => e.clientY < i.getBoundingClientRect().top + i.offsetHeight / 2);
        if (dragged) { if (after) col.insertBefore(dragged, after); else col.appendChild(dragged); }
      });
      col.addEventListener("dragleave", () => col.classList.remove("over"));
      col.addEventListener("drop", (e) => { e.preventDefault(); col.classList.remove("over"); sync(); });
    });
    board.addEventListener("change", (e) => {
      if (!e.target.matches("select.move")) return;
      const item = e.target.closest(".item");
      const target = board.querySelector('.col[data-group="' + e.target.value + '"]');
      if (target) target.appendChild(item);
      sync();
    });
    form.addEventListener("submit", sync);
    sync();
  }
})();

// Warn before leaving a builder page with changes that were not saved.
(function () {
  "use strict";
  const forms = Array.from(document.querySelectorAll("form[data-track-changes]"));
  if (!forms.length) return;
  const dirty = new Set();
  // only real changes count: compare with what the form contained when the page loaded
  const snapshot = (form) => JSON.stringify(Array.from(new FormData(form).entries()));
  const initial = new Map(forms.map((f) => [f, snapshot(f)]));
  const check = (form) => (snapshot(form) === initial.get(form) ? dirty.delete(form) : dirty.add(form));
  forms.forEach((form) => {
    form.addEventListener("input", () => check(form));
    form.addEventListener("change", () => check(form));
  });
  // any form being sent is a deliberate action: only ask if *other* forms hold unsaved changes
  document.addEventListener("submit", (e) => {
    dirty.delete(e.target);
    if (dirty.size && !window.confirm((window.gettext ? gettext("Another part of this page has changes that are not saved. Continue without saving them?") : "Another part of this page has changes that are not saved. Continue without saving them?"))) {
      e.preventDefault();
      dirty.add(e.target);
      return;
    }
    dirty.clear();
  }, true);
  // the drag & drop board marks its form as changed too
  const board = document.getElementById("board");
  if (board) board.addEventListener("drop", () => dirty.add(document.getElementById("board-form")));
  document.addEventListener("click", (e) => {
    const link = e.target.closest("a[href]");
    if (!link || !dirty.size || link.target === "_blank") return;
    if (!window.confirm((window.gettext ? gettext("You have changes that are not saved. Leave this page without saving?") : "You have changes that are not saved. Leave this page without saving?"))) e.preventDefault();
    else dirty.clear();
  });
  window.addEventListener("beforeunload", (e) => {
    if (dirty.size) { e.preventDefault(); e.returnValue = ""; }
  });
})();
