// Elo timeline: one line per club, evenly spaced moments per cup, chosen clubs in colour.
(function () {
  "use strict";
  const root = document.getElementById("elo");
  if (!root) return;
  const data = JSON.parse(document.getElementById("elo-data").textContent);
  const scroll = root.querySelector(".elo-scroll");
  const tip = root.querySelector(".elo-tip");
  const field = document.getElementById("elo-clubs");
  const NS = "http://www.w3.org/2000/svg";
  // Checked for colour blindness and contrast on the card background; the order matters
  const COLORS = ["#4a93ea", "#e0673a", "#22a578", "#c98500", "#d95f8c"];
  const H = 340, TOP = 26, BOTTOM = 26, LEFT = 40;
  const pts = data.points;
  const byId = new Map(data.clubs.map((c) => [c.id, c]));
  const slots = new Map();  // club id -> colour; a club keeps its colour while others come and go
  data.chosen.forEach((id, i) => slots.set(id, i));
  let at = null, view = null;

  function el(name, attrs, parent, text) {
    const e = document.createElementNS(NS, name);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (text !== undefined) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  }

  function scale() {
    const all = data.clubs.flatMap((c) => c.values.filter((v) => v !== null)).concat(1500);
    const min = Math.min(...all), max = Math.max(...all);
    const step = [10, 20, 50, 100, 200, 500, 1000, 2000].find((s) => (max - min) / s <= 6) || 5000;
    return { lo: Math.floor(min / step) * step, hi: Math.max(Math.ceil(max / step) * step, 1500 + step), step };
  }

  function draw() {
    const width = scroll.clientWidth;
    if (!width) return;
    const right = width < 600 ? 58 : 96;
    const cups = pts.filter((p, i) => !i || pts[i - 1].cup !== p.cup).length;
    const units = pts.length + (cups - 1) * 0.6;  // a little extra room between two cups
    const step = Math.max((width - LEFT - right) / units, 7);
    const W = Math.max(width, LEFT + right + step * units);
    const { lo, hi, step: tick } = scale();
    const y = (v) => TOP + (hi - v) / (hi - lo) * (H - TOP - BOTTOM);
    let pos = LEFT + step / 2;
    const xs = pts.map((p, i) => {
      if (i) pos += step * (pts[i - 1].cup === p.cup ? 1 : 1.6);
      return pos;
    });
    scroll.textContent = "";
    const svg = el("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}` }, scroll);

    // cups: a faint band each, name on top
    const small = pts.length && step < 26;
    for (let a = 0, n = 0; a < pts.length; n++) {
      let b = a;
      while (b + 1 < pts.length && pts[b + 1].cup === pts[a].cup) b++;
      const x0 = xs[a] - step * 0.6, x1 = xs[b] + step * 0.6;
      el("rect", { x: x0, y: TOP, width: x1 - x0, height: H - TOP - BOTTOM, rx: 4, class: "band" }, svg);
      const label = el("text", { x: (x0 + x1) / 2, y: 16, class: "cup", "text-anchor": "middle" }, svg, pts[a].name);
      if (label.getComputedTextLength() > x1 - x0) label.textContent = pts[a].name.replace(data.series, "").trim() || "";
      if (label.getComputedTextLength() > x1 - x0 + 8) label.textContent = "";
      a = b + 1;
    }
    for (let v = lo; v <= hi; v += tick) {
      el("line", { x1: LEFT, x2: W - right, y1: y(v), y2: y(v), class: v === 1500 ? "grid base" : "grid" }, svg);
      el("text", { x: LEFT - 6, y: y(v) + 4, class: "axis", "text-anchor": "end" }, svg, String(v));
    }
    pts.forEach((p, i) => {
      if (!small) el("text", { x: xs[i], y: H - 8, class: "axis", "text-anchor": "middle" }, svg, p.tick);
    });

    function line(club, color) {
      const g = el("g", { class: color ? "line on" : "line" }, svg);
      if (color) g.style.stroke = color;
      let solid = "", dashed = "", first = -1, last = -1;
      club.values.forEach((v, i) => {
        if (v === null) return;
        if (last >= 0) {
          const part = `M${xs[last]} ${y(club.values[last])}L${xs[i]} ${y(v)}`;
          if (club.in[i]) solid += part; else dashed += part;
        } else first = i;
        last = i;
      });
      if (solid) el("path", { d: solid }, g);
      if (dashed) el("path", { d: dashed, class: "out" }, g);
      if (color && first === last && first >= 0) el("circle", { cx: xs[first], cy: y(club.values[first]), r: 4, fill: color }, g);
      return last;
    }
    data.clubs.forEach((c) => { if (!slots.has(c.id)) line(c, null); });
    const ends = [];
    slots.forEach((slot, id) => {
      const c = byId.get(id), last = line(c, COLORS[slot]);
      if (last >= 0) ends.push({ c, color: COLORS[slot], y: y(c.values[last]), ty: y(c.values[last]) });
    });
    // names at the right end, pushed apart where they would overlap
    ends.sort((a, b) => a.y - b.y);
    ends.forEach((e, i) => { if (i) e.ty = Math.max(e.ty, ends[i - 1].ty + 14); });
    for (let i = ends.length - 1, max = H - BOTTOM; i >= 0; i--, max = ends[i + 1].ty - 14) ends[i].ty = Math.min(ends[i].ty, max);
    ends.forEach((e) => {
      const x = xs[xs.length - 1];
      el("circle", { cx: x, cy: e.y, r: 4, fill: e.color, class: "dot" }, svg);
      el("path", { d: `M${x + 6} ${e.y}L${W - right + 12} ${e.ty}`, class: "lead" }, svg).style.stroke = e.color;
      const t = el("text", { x: W - right + 15, y: e.ty + 4, class: "name" }, svg, e.c.short);
      for (let s = e.c.short; s.length > 2 && t.getComputedTextLength() > right - 17;) { s = s.slice(0, -1); t.textContent = s.trim() + "…"; }
    });
    const hair = el("line", { y1: TOP, y2: H - BOTTOM, class: "hair", visibility: "hidden" }, svg);
    view = { svg, xs, y, hair, dots: el("g", {}, svg) };
    if (at !== null) show(at);
  }

  function show(i) {
    at = i;
    const { xs, y, hair, dots } = view;
    hair.setAttribute("x1", xs[i]); hair.setAttribute("x2", xs[i]);
    hair.setAttribute("visibility", "visible");
    dots.textContent = "";
    tip.textContent = "";
    const head = document.createElement("div");
    head.className = "head";
    head.textContent = `${pts[i].name} · ${pts[i].label}`;
    tip.appendChild(head);
    Array.from(slots, ([id, slot]) => ({ c: byId.get(id), color: COLORS[slot] }))
      .sort((a, b) => (b.c.values[i] ?? -1e9) - (a.c.values[i] ?? -1e9))
      .forEach(({ c, color }) => {
        const v = c.values[i];
        if (v !== null) el("circle", { cx: xs[i], cy: y(v), r: 4, fill: color, class: "dot" }, dots);
        const row = document.createElement("div"), key = document.createElement("i");
        const value = document.createElement("strong"), name = document.createElement("span");
        key.style.background = color;
        value.textContent = v === null ? "–" : v;
        name.textContent = c.short;
        row.append(key, value, name);
        tip.appendChild(row);
      });
    tip.hidden = false;
    const x = xs[i] - scroll.scrollLeft, w = tip.offsetWidth, room = scroll.clientWidth;
    tip.style.left = Math.max(0, Math.min(x + 12 + w <= room ? x + 12 : x - 12 - w, room - w)) + "px";
  }
  function hide() {
    at = null;
    tip.hidden = true;
    if (view) { view.hair.setAttribute("visibility", "hidden"); view.dots.textContent = ""; }
  }
  function onPointer(e) {
    if (!view) return;
    const x = e.clientX - view.svg.getBoundingClientRect().left;
    let best = 0;
    view.xs.forEach((v, i) => { if (Math.abs(v - x) < Math.abs(view.xs[best] - x)) best = i; });
    show(best);
  }
  scroll.addEventListener("pointermove", onPointer);
  scroll.addEventListener("pointerdown", onPointer);
  scroll.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") hide(); });
  document.addEventListener("pointerdown", (e) => { if (!scroll.contains(e.target)) hide(); });
  scroll.addEventListener("blur", hide);
  scroll.addEventListener("keydown", (e) => {
    if (e.key === "Escape") return hide();
    const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!d || !view) return;
    e.preventDefault();
    show(at === null ? (d > 0 ? 0 : pts.length - 1) : Math.max(0, Math.min(pts.length - 1, at + d)));
  });

  const chips = Array.from(root.querySelectorAll("[data-club]"));
  function paint() {
    chips.forEach((b) => {
      const slot = slots.get(Number(b.dataset.club)), on = slot !== undefined;
      b.setAttribute("aria-pressed", on);
      b.style.setProperty("--c", on ? COLORS[slot] : "transparent");
      b.disabled = !on && slots.size >= data.max;
    });
    field.value = Array.from(slots.keys()).join(",");
  }
  chips.forEach((b) => b.addEventListener("click", () => {
    const id = Number(b.dataset.club);
    if (slots.has(id)) slots.delete(id);
    else {
      const used = new Set(slots.values());
      slots.set(id, COLORS.findIndex((_, i) => !used.has(i)));
    }
    paint();
    draw();
  }));
  paint();
  draw();
  scroll.scrollLeft = scroll.scrollWidth;  // newest cup first when it doesn't fit
  let width = scroll.clientWidth;
  new ResizeObserver(() => { if (scroll.clientWidth !== width) { width = scroll.clientWidth; draw(); } }).observe(scroll);
  if (document.fonts) document.fonts.ready.then(draw);
})();
