// Match secretariat: big buttons, works on a phone, survives bad reception.
// Every action goes into a local queue (localStorage) and is sent in order. Events carry
// an id created here, so sending twice never creates two goals.
(function () {
  "use strict";
  const root = document.getElementById("sec");
  if (!root) return;
  const STATE_URL = root.dataset.stateUrl;
  const ACTION_URL = root.dataset.actionUrl;
  const GAME_URL = root.dataset.gameUrl;
  const PENALTY_TYPES = JSON.parse(document.getElementById("penalty-types").textContent);
  const PENALTY_REASONS = JSON.parse(document.getElementById("penalty-reasons").textContent);
  const QUEUE_KEY = "sec-queue-" + STATE_URL;

  let state = null;
  let receivedAt = Date.now();
  const speed = parseFloat(document.body.dataset.speed || "1") || 1;  // test clock may run faster
  let queue = JSON.parse(localStorage.getItem(QUEUE_KEY) || "[]");
  let sending = false;
  let offline = false;

  // ---------- helpers ----------
  function h(tag, attrs, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (v === true) el.setAttribute(k, "");
      else if (v !== false && v != null) el.setAttribute(k, v);
    }
    for (const c of children.flat()) {
      if (c == null || c === false) continue;
      el.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    }
    return el;
  }
  const pad = (n) => String(n).padStart(2, "0");
  const fmt = (s) => (s == null ? "" : pad(Math.floor(s / 60)) + ":" + pad(s % 60));
  function parseTime(text) {
    const m = String(text || "").trim().match(/^(\d{1,3})(?::(\d{1,2}))?$/);
    return m ? parseInt(m[1], 10) * 60 + parseInt(m[2] || "0", 10) : null;
  }
  function csrf() {
    const m = document.cookie.match(/csrftoken=([^;]+)/);
    return m ? m[1] : "";
  }
  function uuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "e" + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
  }
  function side(teamId) { return state.home && state.home.id === teamId ? state.home : state.away; }

  function elapsed() {
    let s = state.clock.elapsed;
    if (state.clock.running) s += Math.floor((Date.now() - receivedAt) * speed / 1000);
    if (state.clock.max) s = Math.min(s, state.clock.max);
    return s;
  }
  function gameSeconds() {
    const r = state.rules, e = elapsed();
    if (state.phase === "so") return null;
    if (state.phase === "ot") return r.periods * r.period_seconds + Math.min(e, r.ot_seconds);
    return (state.period - 1) * r.period_seconds + Math.min(e, r.period_seconds);
  }

  // ---------- server communication ----------
  async function load() {
    try {
      const res = await fetch(STATE_URL, { credentials: "same-origin", cache: "no-store" });
      if (res.ok) { setState(await res.json()); offline = false; }
    } catch (e) { offline = true; }
    render();
  }
  function setState(s) {
    state = s;
    receivedAt = Date.now();
    // re-apply actions still waiting in the queue (optimistic view)
    queue.forEach(applyLocally);
  }
  function enqueue(action) {
    queue.push(action);
    localStorage.setItem(QUEUE_KEY, JSON.stringify(queue));
    applyLocally(action);
    render();
    flush();
  }
  async function flush() {
    if (sending || !queue.length) return;
    sending = true;
    while (queue.length) {
      const action = queue[0];
      let res;
      try {
        res = await fetch(ACTION_URL, {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
          body: JSON.stringify(action),
        });
      } catch (e) {
        offline = true; render(); sending = false;
        setTimeout(flush, 3000);
        return;
      }
      offline = false;
      queue.shift();
      localStorage.setItem(QUEUE_KEY, JSON.stringify(queue));
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        alert(data.error || "Something went wrong");
        await load();
      } else if (data.state) {
        setState(data.state);
      }
      render();
    }
    sending = false;
  }

  // Optimistic local changes so the screen reacts instantly, even offline.
  function applyLocally(a) {
    if (!state) return;
    if (a.action === "goal" || a.action === "penalty") {
      if (state.events.some((e) => e.uuid === a.uuid)) return;
      const t = side(a.team);
      const name = (id) => { const p = t.players.find((x) => x.id === id); return p ? p.name : null; };
      state.events.push({ uuid: a.uuid, kind: a.action, team: a.team, clock: a.seconds != null ? fmt(a.seconds) : (state.phase === "so" ? "SO" : ""),
        phase: state.phase, player: name(a.player), assist: name(a.assist), penalty_type: a.penalty_type || "",
        penalty_reason: a.reason || "", strength: "", pending: true });
      if (a.action === "goal") state.score[a.team === state.home.id ? 0 : 1] += 1;
    } else if (a.action === "delete_event") {
      const ev = state.events.find((e) => e.uuid === a.uuid);
      if (ev) {
        state.events = state.events.filter((e) => e !== ev);
        if (ev.kind === "goal") state.score[ev.team === state.home.id ? 0 : 1] -= 1;
      }
    } else if (a.action === "pause" && state.clock.running) {
      state.clock = { ...state.clock, elapsed: elapsed(), running: false }; receivedAt = Date.now();
    } else if (a.action === "resume" && !state.clock.running) {
      state.clock = { ...state.clock, elapsed: elapsed(), running: true }; receivedAt = Date.now();
    }
  }

  // ---------- pickers (bottom sheets) ----------
  function sheet(title, content) {
    close();
    const overlay = h("div", { class: "picker", id: "picker", onclick: (e) => { if (e.target.id === "picker") close(); } },
      h("div", { class: "sheet" },
        h("div", { class: "d-flex justify-content-between align-items-center mb-3" },
          h("h3", { class: "m-0" }, title),
          h("button", { class: "btn btn-ghost btn-sm", onclick: close }, "Cancel")),
        content));
    document.body.appendChild(overlay);
  }
  function close() { const p = document.getElementById("picker"); if (p) p.remove(); }

  function playerButtons(team, onPick, extra, exclude) {
    const buttons = team.players.filter((p) => p.id !== exclude).map((p) =>
      h("button", { class: "pick", onclick: () => onPick(p.id) }, h("span", { class: "n" }, p.num == null ? "–" : p.num), p.name));
    return h("div", { class: "pick-grid" }, buttons, (extra || []).map(([label, value]) =>
      h("button", { class: "pick special", onclick: () => onPick(value) }, label)));
  }

  // With effective playing time the clock stops on every goal and penalty.
  function stopForEvent() {
    if (state.rules.effective_time && state.clock.running && state.phase !== "so") enqueue({ action: "pause" });
  }

  function goalFlow(teamId) {
    const team = side(teamId);
    let seconds = gameSeconds();
    stopForEvent();
    const timeInput = h("input", { class: "form-control form-control-sm", style: "width:90px", value: fmt(seconds), inputmode: "numeric" });
    const timeRow = state.phase === "so" ? h("p", { class: "muted small" }, "Shootout: log only the deciding goal.")
      : h("div", { class: "d-flex gap-2 align-items-center mb-3" }, h("span", { class: "muted small" }, "Game time"), timeInput);
    const readTime = () => (state.phase === "so" ? null : parseTime(timeInput.value));
    sheet("Goal " + team.short, h("div", {}, timeRow, h("div", { class: "small-caps mb-2" }, "Scorer"),
      playerButtons(team, (scorer) => {
        seconds = readTime();
        if (state.phase === "so") {
          enqueue({ action: "goal", uuid: uuid(), team: teamId, player: scorer || null, assist_state: "none" });
          close();
          return;
        }
        sheet("Assist", playerButtons(team, (assist) => {
          const a = { action: "goal", uuid: uuid(), team: teamId, player: scorer || null, seconds };
          if (assist === "none" || assist === "unknown") a.assist_state = assist; else a.assist = assist;
          enqueue(a);
          close();
        }, [["Unassisted", "none"], ["Unknown", "unknown"]], scorer));
      }, [["Unknown scorer", 0]])));
  }

  function penaltyFlow(teamId) {
    const team = side(teamId);
    const seconds = gameSeconds();
    stopForEvent();
    const timeInput = h("input", { class: "form-control form-control-sm", style: "width:90px", value: fmt(seconds), inputmode: "numeric" });
    sheet("Penalty " + team.short, h("div", {},
      h("div", { class: "d-flex gap-2 align-items-center mb-3" }, h("span", { class: "muted small" }, "Game time"), timeInput),
      h("div", { class: "small-caps mb-2" }, "Player"),
      playerButtons(team, (player) => {
        const secs = parseTime(timeInput.value);
        sheet("Penalty type", h("div", { class: "pick-grid" }, PENALTY_TYPES.map(([key, label]) =>
          h("button", { class: "pick", onclick: () => {
            sheet("Reason", h("div", { class: "pick-grid" }, PENALTY_REASONS.map(([rkey, rlabel]) =>
              h("button", { class: "pick" + (rkey === "unknown" ? " special" : ""), onclick: () => {
                enqueue({ action: "penalty", uuid: uuid(), team: teamId, player: player || null, seconds: secs,
                  penalty_type: key, reason: rkey });
                close();
              } }, rlabel))));
          } }, label))));
      }, [["Unknown player / bench", 0]])));
  }

  function setClock() {
    const value = prompt("Time in this period (mm:ss)", fmt(elapsed()));
    const s = parseTime(value);
    if (s != null) enqueue({ action: "set_clock", seconds: s });
  }

  function confirmAction(text, action) { if (confirm(text)) enqueue(action); }

  // ---------- rendering ----------
  function phaseLabel() {
    if (state.phase === "so") return "Shootout";
    if (state.phase === "ot") return "Overtime";
    return state.rules.periods > 1 ? "Period " + state.period + " of " + state.rules.periods : "Regulation";
  }

  function scoreboard() {
    return h("div", { class: "sec-score" },
      h("div", {}, h("div", { class: "fw-bold" }, state.home ? state.home.short : "?")),
      h("div", { class: "big" }, state.score[0] + " : " + state.score[1]),
      h("div", {}, h("div", { class: "fw-bold" }, state.away ? state.away.short : "?")));
  }

  function eventsList() {
    const evs = state.events.slice().reverse();
    if (!evs.length) return h("p", { class: "muted small text-center" }, "No events yet.");
    return h("ul", { class: "list sec-events card-app" }, evs.map((e) =>
      h("li", {},
        h("span", { class: "num" }, e.clock || "–"),
        h("span", { class: "grow" },
          h("strong", {}, (e.kind === "goal" ? "Goal " : "Penalty ") + side(e.team).short), " ",
          e.kind === "goal" ? (e.player || "unknown") + (e.assist ? " (" + e.assist + ")" : "") + (e.strength ? " " + e.strength.toUpperCase() : "")
            : (e.player || "bench") + " · " + labelOf(PENALTY_TYPES, e.penalty_type) + " · " + labelOf(PENALTY_REASONS, e.penalty_reason),
          e.pending ? h("span", { class: "muted small" }, " · sending") : null),
        state.status === "live" ? h("button", { class: "btn btn-sm btn-danger-soft", onclick: () =>
          confirmAction("Delete this event?", { action: "delete_event", uuid: e.uuid }) }, h("i", { class: "bi bi-arrow-counterclockwise" })) : null)));
  }
  function labelOf(list, key) { const x = list.find((p) => p[0] === key); return x ? x[1] : key; }

  function render() {
    if (!state) return;
    root.innerHTML = "";
    const status = h("div", { class: "sec-status" + (offline ? " offline" : "") },
      offline ? "Offline · " + queue.length + " waiting" : queue.length ? "Sending…" : "Saved");
    root.appendChild(status);
    root.appendChild(h("div", { class: "text-center muted small mt-2" }, state.label, " · ", h("a", { href: GAME_URL }, "game page")));
    root.appendChild(scoreboard());

    if (state.status === "scheduled") {
      const ready = state.home && state.away;
      root.appendChild(h("div", { class: "sec-grid" },
        h("button", { class: "sec-btn wide", disabled: !ready, onclick: () => confirmAction("Start the game now?", { action: "start" }) },
          "Start game", h("small", {}, ready ? "starts the clock and logs the real start time" : "teams not known yet"))));
      return;
    }
    if (state.status === "finished" || state.status === "cancelled") {
      root.appendChild(h("p", { class: "text-center" }, "Final" + (state.phase !== "reg" ? " (" + state.phase.toUpperCase() + ")" : "")));
      if (state.can_reopen) {
        root.appendChild(h("div", { class: "sec-grid" }, h("button", { class: "sec-btn danger wide", onclick: () =>
          confirmAction("Reopen this game?", { action: "reopen" }) }, "Reopen game",
          state.reopen_until && !state.is_admin ? h("small", { "data-countdown": state.reopen_until }, "") : null)));
      }
      root.appendChild(eventsList());
      return;
    }

    // live
    const clock = h("div", { class: "sec-clock" + (state.clock.running ? " running" : ""), id: "sec-clock", onclick: setClock },
      state.phase === "so" ? "SO" : fmt(elapsed()));
    root.appendChild(clock);
    root.appendChild(h("div", { class: "sec-phase" }, phaseLabel(), state.phase !== "so" ? " · tap time to correct" : ""));
    const so = state.phase === "so";
    const grid = h("div", { class: "sec-grid" },
      h("button", { class: "sec-btn", onclick: () => goalFlow(state.home.id) }, so ? "SO winner" : "Goal", h("small", {}, state.home.short)),
      h("button", { class: "sec-btn", onclick: () => goalFlow(state.away.id) }, so ? "SO winner" : "Goal", h("small", {}, state.away.short)),
      so ? null : h("button", { class: "sec-btn pen", onclick: () => penaltyFlow(state.home.id) }, "Penalty", h("small", {}, state.home.short)),
      so ? null : h("button", { class: "sec-btn pen", onclick: () => penaltyFlow(state.away.id) }, "Penalty", h("small", {}, state.away.short)));
    root.appendChild(grid);

    const controls = h("div", { class: "sec-grid" });
    if (!so) {
      controls.appendChild(state.clock.running
        ? h("button", { class: "sec-btn secondary", onclick: () => enqueue({ action: "pause" }) }, h("i", { class: "bi bi-pause-fill" }), " Stop clock")
        : h("button", { class: "sec-btn secondary", onclick: () => enqueue({ action: "resume" }) }, h("i", { class: "bi bi-play-fill" }), " Start clock"));
    }
    const tied = state.score[0] === state.score[1];
    const lastPeriod = state.phase !== "reg" || state.period >= state.rules.periods;
    if (state.phase === "reg" && !lastPeriod) {
      controls.appendChild(h("button", { class: "sec-btn secondary", onclick: () =>
        confirmAction("End period " + state.period + "?", { action: "next_period" }) }, "End period"));
    }
    if (lastPeriod && tied && state.phase === "reg" && state.rules.overtime) {
      controls.appendChild(h("button", { class: "sec-btn secondary", onclick: () =>
        confirmAction("Tied: start overtime?", { action: "start_overtime" }) }, "Overtime"));
    }
    if (lastPeriod && tied && state.phase !== "so" && state.rules.shootout && (state.phase === "ot" || !state.rules.overtime)) {
      controls.appendChild(h("button", { class: "sec-btn secondary", onclick: () =>
        confirmAction("Still tied: go to shootout?", { action: "start_shootout" }) }, "Shootout"));
    }
    if (lastPeriod || so) {
      controls.appendChild(h("button", { class: "sec-btn danger wide", onclick: () => {
        if (tied && state.is_playoff && !so) { alert("A playoff game can't end in a tie."); return; }
        confirmAction("End the game " + state.score[0] + ":" + state.score[1] + " and confirm the result?", { action: "end_game" });
      } }, "End game", h("small", {}, "confirms the result")));
    }
    root.appendChild(controls);
    root.appendChild(eventsList());
  }

  function tick() {
    if (!state || state.status !== "live") return;
    if (state.clock.running && state.clock.max && elapsed() >= state.clock.max) {
      // end of the period: the clock stops by itself, the game goes on until "End game"
      state.clock = { elapsed: state.clock.max, running: false, max: state.clock.max };
      receivedAt = Date.now();
      render();
      if (!queue.length) load();
      return;
    }
    const el = document.getElementById("sec-clock");
    if (el && state.phase !== "so") el.textContent = fmt(elapsed());
    document.querySelectorAll("[data-countdown]").forEach(() => {});
  }

  load().then(flush);
  setInterval(tick, 1000);
  setInterval(() => { if (!queue.length && !document.getElementById("picker")) load(); }, 10000);
  window.addEventListener("online", flush);
})();
