import { Chessground } from "/vendor/chessground/dist/chessground.min.js";

const $ = (sel) => document.querySelector(sel);

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  // Read text first: an error page that is not JSON should still say what went wrong.
  const text = await res.text();
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    throw new Error(res.ok ? "The server sent an unreadable answer." : `Server error ${res.status}: ${text.slice(0, 200)}`);
  }
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}

// Lichess's own sounds when `python -m web.fetch_sounds` has been run (they
// are not committed, see that script). Otherwise synthesize: a short filtered
// noise burst reads as a piece landing, a low tone as a miss.
// Each kind lists files in order of preference: the hyphenated names are a
// local set dropped into web/sounds/ by hand, the capitalized ones come from
// web.fetch_sounds. The first file that loads wins.
const SAMPLE_FILES = {
  move: ["move-self", "Move"],
  capture: ["capture", "Capture"],
  check: ["move-check"],
  error: ["illegal", "Error"],
  done: ["game-end"],
};
const audio = { ctx: null, samples: {}, loading: null };

async function loadSample(name) {
  try {
    const res = await fetch(`/sounds/${name}.mp3`);
    if (!res.ok) return null;
    return await audio.ctx.decodeAudioData(await res.arrayBuffer());
  } catch {
    return null;
  }
}

function loadSamples() {
  audio.loading ??= Promise.all(Object.entries(SAMPLE_FILES).map(async ([kind, names]) => {
    for (const name of names) {
      const buf = await loadSample(name);
      if (buf) {
        audio.samples[kind] = buf;
        return;
      }
    }
  }));
}

// Decoding works on a suspended context, so samples load at page start and
// the context is resumed on the first sound (which follows a user gesture).
audio.ctx = new AudioContext();
loadSamples();

function sound(kind) {
  const ctx = audio.ctx;
  if (ctx.state === "suspended") ctx.resume();
  const sample = audio.samples[kind];
  if (sample) {
    const src = ctx.createBufferSource();
    src.buffer = sample;
    src.connect(ctx.destination);
    src.start();
    return;
  }
  if (kind === "check") return sound("move");
  if (kind === "done") return;
  const t = ctx.currentTime;
  const gain = ctx.createGain();
  gain.connect(ctx.destination);
  if (kind === "error") {
    const osc = ctx.createOscillator();
    osc.frequency.value = 160;
    gain.gain.setValueAtTime(0.12, t);
    gain.gain.exponentialRampToValueAtTime(0.001, t + 0.25);
    osc.connect(gain);
    osc.start(t);
    osc.stop(t + 0.25);
    return;
  }
  const len = Math.floor(ctx.sampleRate * 0.05);
  const buf = ctx.createBuffer(1, len, ctx.sampleRate);
  const ch = buf.getChannelData(0);
  for (let i = 0; i < len; i++) ch[i] = (Math.random() * 2 - 1) * (1 - i / len) ** 3;
  const src = ctx.createBufferSource();
  src.buffer = buf;
  const filter = ctx.createBiquadFilter();
  filter.type = "bandpass";
  filter.frequency.value = kind === "capture" ? 900 : 1500;
  gain.gain.value = kind === "capture" ? 0.9 : 0.6;
  src.connect(filter).connect(gain);
  src.start(t);
}

function toDests(obj) {
  return new Map(Object.entries(obj));
}

// Auto-queen: promotions are rare enough in openings not to need a picker.
function withPromotion(fen, orig, dest) {
  const piece = cg.state.pieces.get(dest);
  if (piece?.role === "pawn" && (dest[1] === "8" || dest[1] === "1")) return orig + dest + "q";
  return orig + dest;
}

function renderLine(el, sans, startPly = 0) {
  el.innerHTML = "";
  sans.forEach((san, i) => {
    const ply = startPly + i;
    if (ply % 2 === 0 || i === 0) {
      const num = document.createElement("span");
      num.className = "num";
      num.textContent = `${Math.floor(ply / 2) + 1}.${ply % 2 ? ".." : ""}`;
      el.append(num);
    }
    const s = document.createElement("span");
    s.className = "san";
    s.textContent = san;
    el.append(s);
  });
}

const cg = Chessground($("#board"), {
  animation: { duration: 200 },
  highlight: { lastMove: true, check: true },
  movable: { free: false, showDests: true },
  draggable: { showGhost: true },
});


const state = {
  view: "home",
  tab: "drill",
  session: null, // detail of the open session
  deck: null, // its drill deck
  card: null,
  shownAt: 0,
  exMoves: [], // explorer line, UCI
  exOrientation: "white",
  vocab: null,
  parsed: null,
};

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const pct = (x) => `${Math.round(x * 100)}%`;
const evalText = (cp, mate) => (mate !== null && mate !== undefined ? `#${mate}` : `${cp >= 0 ? "+" : ""}${(cp / 100).toFixed(2)}`);

function setStatusEl(el, text, cls = "") {
  el.textContent = text;
  el.className = `status ${cls} ${el.classList.contains("small") ? "small" : ""}`;
}

function chips(el, tags) {
  el.innerHTML = "";
  for (const t of tags ?? []) {
    const c = document.createElement("span");
    c.className = "chip";
    c.textContent = t.label;
    c.title = t.why ?? "";
    el.append(c);
  }
}

// ---------------------------------------------------------------- views

function showView(view) {
  state.view = view;
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $("#home-panel").classList.toggle("hidden", view !== "home");
  $("#session-panel").classList.toggle("hidden", view !== "session");
  $("#explore-panel").classList.toggle("hidden", view !== "explore");
  $("#play-panel").classList.toggle("hidden", view !== "play");
  cg.setAutoShapes([]);
  $("#board-caption").textContent = "";
  if (view === "home") return loadHome();
  if (view === "explore") {
    $("#explore-slot").append($("#explorer-box"));
    $("#ex-session-actions").classList.add("hidden");
    return loadExplore();
  }
}

document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));

async function refreshState() {
  const s = await api("/api/state");
  $("#dbinfo").textContent = s.db ? `${s.games.toLocaleString()} games · ${s.db}` : "No position database in data/";
  return s;
}

// ---------------------------------------------------------------- home

function idleBoard() {
  cg.set({ fen: "start", orientation: "white", lastMove: undefined, movable: { color: undefined, dests: new Map() } });
}

async function loadHome() {
  idleBoard();
  const { sessions } = await api(`/api/sessions?archived=${$("#show-archived").checked}`);
  const body = $("#session-list tbody");
  body.innerHTML = "";
  for (const s of sessions) {
    const p = s.progress;
    const tr = document.createElement("tr");
    const learned = p.total ? p.learned / p.total : 0;
    tr.innerHTML = `<td><div class="strong">${esc(s.title)}</div><div class="muted small">${esc(s.summary)}</div></td>
      <td class="num small">${s.status === "ready" ? `${p.due} due<br><span class="muted">${p.learned}/${p.total}</span>` : esc(s.status)}</td>
      <td class="bar"><span style="width:${Math.round(learned * 100)}%"></span></td>`;
    tr.title = s.status === "ready" ? `${p.learned} of ${p.total} positions learned` : s.message;
    if (s.archived) tr.classList.add("muted");
    tr.addEventListener("click", () => openSession(s.id));
    body.append(tr);
  }
  if (!sessions.length) body.innerHTML = `<tr><td class="muted">No sessions yet. Ask for one above.</td></tr>`;
}

$("#show-archived").addEventListener("change", loadHome);
$("#ask-board").addEventListener("click", () => { state.exMoves = []; showView("explore"); });

async function loadVocab() {
  if (state.vocab) return state.vocab;
  state.vocab = await api("/api/vocab");
  const sel = $("#spec-opening");
  for (const o of state.vocab.openings) {
    const opt = document.createElement("option");
    opt.value = o.id;
    opt.textContent = `${o.name} (${o.moves.join(" ")})`;
    sel.append(opt);
  }
  const box = $("#spec-themes");
  for (const t of state.vocab.themes) {
    const label = document.createElement("label");
    label.title = t.rule;
    label.innerHTML = `<input type="checkbox" value="${esc(t.id)}"> ${esc(t.label)}`;
    box.append(label);
  }
  return state.vocab;
}

function specFromForm() {
  const spec = { ...(state.parsed?.spec ?? {}) };
  spec.kind = $("#spec-kind").value;
  spec.color = $("#spec-color").value;
  const op = $("#spec-opening").value || null;
  if (op !== spec.opening) spec.moves = []; // re-derived from the catalog
  spec.opening = op;
  spec.themes = [...$("#spec-themes").querySelectorAll("input:checked")].map((i) => i.value);
  spec.size = Number($("#spec-size").value) || 30;
  if (spec.kind === "theme" && !["middlegame", "endgame"].includes(spec.phase)) spec.phase = "middlegame";
  return spec;
}

function fillSpec(parsed) {
  const spec = parsed.spec;
  $("#spec-kind").value = spec.kind;
  $("#spec-color").value = spec.color;
  $("#spec-opening").value = spec.opening ?? "";
  $("#spec-size").value = spec.size;
  $("#spec-themes").querySelectorAll("input").forEach((i) => { i.checked = spec.themes.includes(i.value); });
  $("#spec-summary").textContent = parsed.summary;
  $("#spec-notes").textContent = [parsed.source === "model" ? "Read by the coach." : "Read by keywords.", ...parsed.notes].join(" ");
  toggleThemeFields();
}

function toggleThemeFields() {
  const theme = $("#spec-kind").value === "theme";
  document.querySelectorAll(".theme-only").forEach((el) => el.classList.toggle("hidden", !theme));
}

$("#spec-kind").addEventListener("change", toggleThemeFields);

$("#ask-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("#ask").value.trim();
  if (!text) return;
  await loadVocab();
  $("#ask-go").disabled = true;
  $("#ask-go").textContent = "Reading...";
  try {
    state.parsed = await api("/api/parse", { text, use_model: true });
    fillSpec(state.parsed);
    $("#spec-card").classList.remove("hidden");
    setStatusEl($("#spec-status"), "");
  } catch (err) {
    setStatusEl($("#spec-status"), err.message, "bad");
  } finally {
    $("#ask-go").disabled = false;
    $("#ask-go").textContent = "Read request";
  }
});

$("#spec-go").addEventListener("click", async () => {
  const spec = specFromForm();
  $("#spec-go").disabled = true;
  setStatusEl($("#spec-status"), spec.kind === "theme" ? "Searching games and checking positions with the engine..." : "Building the repertoire. This takes a few minutes the first time.");
  try {
    const res = await api("/api/sessions", { title: $("#spec-title").value, spec, prompt: $("#ask").value.trim() || null });
    await waitJob(res.job, (j) => setStatusEl($("#spec-status"), j.message || "Working..."));
    setStatusEl($("#spec-status"), "Ready.", "good");
    $("#spec-card").classList.add("hidden");
    $("#ask").value = "";
    openSession(res.session.id);
  } catch (err) {
    setStatusEl($("#spec-status"), err.message, "bad");
  } finally {
    $("#spec-go").disabled = false;
  }
});

async function waitJob(job, onTick) {
  for (;;) {
    await new Promise((r) => setTimeout(r, 1200));
    const j = await api(`/api/jobs/${job}`);
    if (j.status === "running") { onTick?.(j); continue; }
    if (j.status === "error") throw new Error(j.message);
    return j;
  }
}

// ---------------------------------------------------------------- session

async function openSession(id, tab = "drill") {
  state.session = await api(`/api/sessions/${encodeURIComponent(id)}`);
  state.deck = state.session.deck;
  state.exMoves = [...state.session.spec.moves];
  state.exOrientation = state.session.color;
  showView("session");
  renderSessionHeader();
  const first = tab === "drill" && state.session.kind === "opening" ? "learn" : tab;
  showTab(state.session.status === "ready" ? first : "notes");
}

function renderSessionHeader() {
  const s = state.session;
  $("#session-title").textContent = s.title;
  $("#session-summary").textContent = s.summary;
  const cls = s.status === "error" ? "bad" : s.status === "building" ? "" : "good";
  setStatusEl($("#session-status"), s.status === "ready" ? "" : `${s.status}: ${s.message}`, cls);
  const p = s.progress;
  $("#session-counts").textContent = `${p.due} due · ${p.new} new · ${p.learned}/${p.total} learned`;
  const opening = s.kind === "opening";
  // Openings are learned as lines (Learn); their Drill tab is the old
  // position-by-position review. Themes have no lines, so no Learn tab.
  document.querySelector('.tabs [data-tab="learn"]').classList.toggle("hidden", !opening);
  document.querySelector('.tabs [data-tab="drill"]').textContent = opening ? "Review" : "Drill";
  $("#rep-settings").classList.toggle("hidden", !opening);
  $("#theme-actions").classList.toggle("hidden", opening);
  $("#context").value = s.context;
  $("#archive").textContent = s.archived ? "Restore session" : "Archive session";
  if (s.status === "building") pollSession();
}

let polling = false;
async function pollSession() {
  if (polling) return;
  polling = true;
  try {
    while (state.view === "session" && state.session?.status === "building") {
      await new Promise((r) => setTimeout(r, 2000));
      state.session = await api(`/api/sessions/${encodeURIComponent(state.session.id)}`);
      renderSessionHeader();
      if (state.session.status === "ready") showTab(state.session.kind === "opening" ? "learn" : "drill");
    }
  } finally {
    polling = false;
  }
}

$("#back-home").addEventListener("click", () => showView("home"));

function showTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  for (const t of ["learn", "drill", "model", "explore", "progress", "notes"]) {
    $(`#tab-${t}`).classList.toggle("hidden", t !== tab);
  }
  cg.setAutoShapes([]);
  $("#board-caption").textContent = "";
  state.model = null;
  if (tab !== "learn") state.learn = null;
  if (tab === "learn") return loadCourse();
  if (tab === "drill") return loadCard();
  if (tab === "explore") {
    $("#session-explore-slot").append($("#explorer-box"));
    $("#ex-session-actions").classList.toggle("hidden", state.session.kind !== "opening");
    return loadExplore();
  }
  idleSessionBoard();
  if (tab === "progress") return loadProgress();
  if (tab === "notes" && state.session.kind === "opening") return loadLines();
}

document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

function idleSessionBoard() {
  const s = state.session;
  const b = { fen: "start", orientation: s.color, lastMove: undefined, movable: { color: undefined, dests: new Map() } };
  cg.set(b);
}

async function refreshSession() {
  state.session = await api(`/api/sessions/${encodeURIComponent(state.session.id)}`);
  renderSessionHeader();
}

// ---------------------------------------------------------------- lines tab

function numbered(sans, start = 0) {
  return sans.map((s, i) => {
    const ply = start + i;
    if (ply % 2 === 0) return `${ply / 2 + 1}.${s}`;
    return i === 0 ? `${Math.floor(ply / 2) + 1}...${s}` : s;
  }).join(" ");
}

async function loadLines() {
  const s = state.session;
  $("#lines-start").textContent = numbered(s.spec.start) || "(start position)";
  const ul = $("#preferred");
  ul.innerHTML = "";
  s.spec.preferred.forEach((line, i) => {
    const li = document.createElement("li");
    li.innerHTML = `<span class="linkish"></span> <button class="plain small">remove</button>`;
    li.firstChild.textContent = numbered(line);
    li.firstChild.addEventListener("click", () => {
      state.exMoves = [...s.spec.preferred_uci[i]];
      showTab("explore");
    });
    li.querySelector("button").addEventListener("click", async () => {
      state.session = await fetch(`/api/sessions/${encodeURIComponent(s.id)}/preferred/${i}`, { method: "DELETE" }).then((r) => r.json());
      renderSessionHeader();
      loadLines();
    });
    ul.append(li);
  });
  if (!s.spec.preferred.length) ul.innerHTML = `<li class="muted small">None yet.</li>`;
  if ($("#gaps").open) loadGaps();
}

$("#rebuild").addEventListener("click", async () => {
  const { job } = await api(`/api/sessions/${encodeURIComponent(state.session.id)}/rebuild`, {});
  state.session.status = "building";
  state.session.message = "queued";
  renderSessionHeader();
  try {
    await waitJob(job);
  } catch (err) {
    setStatusEl($("#session-status"), err.message, "bad");
  }
  await refreshSession();
});

const GAP_KIND = { pruned: "pruned reply", depth: "line ends", "no move": "no move found" };

async function loadGaps() {
  const body = $("#gaps-table tbody");
  body.innerHTML = "";
  if (!state.deck) return;
  const { gaps } = await api(`/api/gaps/${encodeURIComponent(state.deck)}`);
  for (const g of gaps) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td class="num">1 in ${g.one_in.toLocaleString()}</td><td></td><td class="muted"></td>`;
    tr.children[1].textContent = g.line;
    tr.children[2].textContent = GAP_KIND[g.kind] ?? g.kind;
    tr.title = `${g.games.toLocaleString()} games in the database`;
    tr.addEventListener("click", () => {
      state.exMoves = [...g.moves];
      showTab("explore");
    });
    body.append(tr);
  }
  if (!gaps.length) body.innerHTML = `<tr><td class="muted">No gaps found.</td></tr>`;
}

$("#gaps").addEventListener("toggle", () => { if ($("#gaps").open) loadGaps(); });

$("#refill").addEventListener("click", async () => {
  const { job } = await api(`/api/sessions/${encodeURIComponent(state.session.id)}/rebuild`, {});
  state.session.status = "building";
  renderSessionHeader();
  try { await waitJob(job); } catch (err) { setStatusEl($("#session-status"), err.message, "bad"); }
  await refreshSession();
  loadProgress();
});

$("#notes-go").addEventListener("click", async () => {
  const el = $("#notes-status");
  $("#notes-go").disabled = true;
  try {
    const { job } = await api(`/api/sessions/${encodeURIComponent(state.session.id)}/notes`, {});
    const j = await waitJob(job, (j) => setStatusEl(el, j.message || "Writing notes..."));
    setStatusEl(el, j.message, "good");
  } catch (err) {
    setStatusEl(el, err.message, "bad");
  } finally {
    $("#notes-go").disabled = false;
  }
});

// ---------------------------------------------------------------- progress tab

async function loadProgress() {
  await refreshSession();
  const p = state.session.progress;
  const cells = [
    ["Positions", p.total],
    ["Learned", p.learned],
    ["Due now", p.due],
    ["New", p.new],
    [`Reviews (${p.days} days)`, p.reviews],
    ["First-try accuracy", p.accuracy === null ? "n/a" : pct(p.accuracy)],
  ];
  $("#progress-grid").innerHTML = cells.map(([k, v]) => `<div><div class="big">${esc(v)}</div><div class="muted small">${esc(k)}</div></div>`).join("");
  const body = $("#weakest tbody");
  body.innerHTML = "";
  for (const w of p.weakest) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td></td><td class="num small">${w.wrong} of ${w.seen} wrong</td>`;
    tr.children[0].textContent = `${numbered(w.line.slice(-4), Math.max(0, w.line.length - 4))} → ${w.san}`;
    body.append(tr);
  }
  if (!p.weakest.length) body.innerHTML = `<tr><td class="muted small">No misses yet.</td></tr>`;
  const tags = p.tags ?? [];
  $("#tag-progress").innerHTML = tags.length
    ? `<p class="strong">By theme</p><table>${tags.map((t) => `<tr><td>${esc(state.vocab?.themes.find((x) => x.id === t.tag)?.label ?? t.tag)}</td><td class="num small">${t.wrong} of ${t.seen} wrong</td></tr>`).join("")}</table>`
    : "";
  loadPlayouts();
  const ul = $("#events");
  ul.innerHTML = state.session.events.map((e) => `<li>${esc(e.at.slice(0, 16).replace("T", " "))} · ${esc(e.kind)}${e.data?.positions ? `: ${e.data.positions} positions` : e.data?.moves ? `: ${e.data.moves} moves` : ""}</li>`).join("");
}

// ---------------------------------------------------------------- notes tab

$("#context-save").addEventListener("click", async () => {
  state.session = await api2("PATCH", `/api/sessions/${encodeURIComponent(state.session.id)}`, { context: $("#context").value });
  setStatusEl($("#context-status"), "Saved.", "good");
});

$("#archive").addEventListener("click", async () => {
  state.session = await api2("PATCH", `/api/sessions/${encodeURIComponent(state.session.id)}`, { archived: !state.session.archived });
  renderSessionHeader();
});

async function api2(method, path, body) {
  const res = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}

// ---------------------------------------------------------------- drill

function setStatus(text, cls = "") {
  setStatusEl($("#status"), text, cls);
}

async function loadCard() {
  $("#continue").classList.add("hidden");
  $("#note").classList.add("hidden");
  $("#model-go").classList.add("hidden");
  $("#play-go").classList.add("hidden");
  $("#card-tags").innerHTML = "";
  cg.setAutoShapes([]);
  const res = await api(`/api/drill/${encodeURIComponent(state.deck)}/next`);
  const st = res.stats;
  $("#session-counts").textContent = `${st.due} due · ${st.new} new · ${st.total} total`;
  if (res.done) {
    if (state.card) sound("done");
    state.card = null;
    $("#drill-empty").textContent = st.total ? "All done for now. New cards unlock tomorrow." : "No positions in this session yet.";
    $("#drill-empty").classList.remove("hidden");
    $("#line").innerHTML = "";
    setStatus("");
    cg.set({ movable: { color: undefined, dests: new Map() } });
    return;
  }
  $("#drill-empty").classList.add("hidden");
  const card = res.card;
  state.card = card;
  const pos = card.position;
  // Theme positions come from deep in a game: show only the last few moves.
  const shown = pos ? card.line.slice(-6) : card.line;
  renderLine($("#line"), shown, card.line.length - shown.length);
  if (pos) {
    chips($("#card-tags"), pos.tags);
    const src = { mine: "From one of your games.", playout: "From one of your play-outs." }[pos.source] ?? "From a database game.";
    setStatus(`${src} Find the best move.`);
  } else if (card.leak) {
    const { wrong, reached } = card.leak;
    setStatus(`You went wrong here in ${wrong} of ${reached} of your games.`, "leak");
  } else {
    setStatus(card.is_new ? "New position. Find the repertoire move." : "Your move.");
  }

  const playable = {
    fen: card.fen,
    orientation: card.orientation,
    turnColor: card.orientation,
    lastMove: card.last_move ?? undefined,
    movable: { color: card.orientation, dests: toDests(card.dests), events: { after: onDrillMove } },
  };
  if (card.prev_fen && card.last_move) {
    cg.set({ fen: card.prev_fen, orientation: card.orientation, lastMove: undefined, movable: { color: undefined } });
    setTimeout(() => {
      cg.move(card.last_move[0], card.last_move[1]);
      sound(card.line.at(-1)?.includes("+") ? "check" : "move");
      cg.set(playable);
      state.shownAt = performance.now();
    }, 250);
  } else {
    cg.set(playable);
    state.shownAt = performance.now();
  }
}

async function onDrillMove(orig, dest, meta) {
  const card = state.card;
  sound(meta.captured ? "capture" : "move");
  cg.set({ movable: { color: undefined } });
  const ms = Math.round(performance.now() - state.shownAt);
  const res = await api(`/api/drill/${encodeURIComponent(state.deck)}/answer`, {
    key: card.key,
    uci: withPromotion(card.fen, orig, dest),
    ms,
  });
  showStats(res.stats, res.expected.san);
  if (res.note) {
    $("#note").textContent = res.note;
    $("#note").classList.remove("hidden");
  }
  const also = res.accepted?.length ? ` (${res.accepted.join(", ")} also counts)` : "";
  const word = card.position ? "The engine's move is" : "The repertoire plays";
  if (res.correct && res.line_end) {
    setStatus(`Correct: ${res.expected.san}. That is the end of this line.`, "good");
    state.lastKey = card.key;
    $("#model-go").classList.remove("hidden");
    $("#continue").classList.remove("hidden");
    $("#model-go").focus();
  } else if (res.correct) {
    setStatus(`Correct: ${res.expected.san}${also}`, "good");
    if (res.note || card.position) {
      $("#continue").classList.remove("hidden");
      $("#continue").focus();
    } else {
      setTimeout(loadCard, 700);
    }
  } else {
    sound("error");
    setStatus(`${word} ${res.expected.san}${also}.`, "bad");
    cg.set({ fen: card.fen, lastMove: card.last_move ?? undefined });
    cg.setAutoShapes([{ orig: res.expected.orig, dest: res.expected.dest, brush: "green" }]);
    $("#continue").classList.remove("hidden");
    $("#continue").focus();
  }
  // Any answered card can be played on from: the drill shows the right move,
  // the play-out shows whether the plan behind it holds up.
  $("#play-go").classList.toggle("hidden", $("#continue").classList.contains("hidden"));
  if (card.position?.url) {
    $("#board-caption").innerHTML = `<a href="${esc(card.position.url)}" target="_blank" rel="noopener">Open the source game</a>`;
  }
}

$("#continue").addEventListener("click", () => { $("#board-caption").textContent = ""; loadCard(); });

function showStats(st, san) {
  const el = $("#move-stats");
  if (!st) {
    el.classList.add("hidden");
    return;
  }
  const parts = [];
  if (st.games) parts.push(`scores ${Math.round(st.score * 100)}% in ${st.games.toLocaleString()} games`);
  if (st.eval_cp !== null) parts.push(`eval ${st.eval_cp >= 0 ? "+" : ""}${(st.eval_cp / 100).toFixed(2)}`);
  if (st.trap_cp !== null) parts.push(`trap ${Math.round(st.trap_cp)} cp`);
  el.textContent = `${san}: ${parts.join(" · ")}`;
  el.title = "trap: centipawns the usual replies at this rating give away, on average";
  el.classList.toggle("hidden", !parts.length);
}

// ---------------------------------------------------------------- learn (opening courses)

const LINE_STATUS = { new: "new", started: "started", learned: "learned", due: "due for review" };

async function loadCourse(lineId) {
  const sid = state.session.id;
  let course;
  try {
    course = await api(`/api/sessions/${encodeURIComponent(sid)}/course`);
  } catch (err) {
    setStatusEl($("#learn-status"), err.message, "bad");
    return;
  }
  state.course = course;
  renderCourseList();
  const id = lineId ?? state.learn?.line?.id ?? course.next ?? course.lines[0]?.id;
  if (!id) {
    setStatusEl($("#learn-status"), "This repertoire has no lines yet. Rebuild it from Notes.");
    return;
  }
  const entry = course.lines.find((l) => l.id === id);
  await openLine(id, entry?.status === "due" || entry?.status === "learned" ? "practice" : "watch");
}

function renderCourseList() {
  const c = state.course;
  $("#learn-all-label").textContent = `All lines: ${c.learned} of ${c.lines.length} learned${c.due ? `, ${c.due} due` : ""}`;
  const body = $("#learn-lines tbody");
  body.innerHTML = "";
  for (const l of c.lines) {
    const tr = document.createElement("tr");
    tr.classList.toggle("active", l.id === state.learn?.line?.id);
    const tail = numbered(l.sans.slice(l.branch, l.branch + 6), l.branch);
    tr.innerHTML = `<td><span class="dot ${l.status}"></span></td><td><div class="strong"></div><div class="muted small"></div></td><td class="num small muted"></td>`;
    tr.children[1].children[0].textContent = l.index === 0 ? "Main line" : `${l.name}`;
    tr.children[1].children[1].textContent = l.index === 0 ? numbered(l.sans.slice(0, 8)) : `${tail}${l.sans.length > l.branch + 6 ? " ..." : ""}`;
    tr.children[2].textContent = `${l.our_moves} moves`;
    tr.title = LINE_STATUS[l.status];
    tr.addEventListener("click", () => openLine(l.id, l.status === "due" ? "practice" : "watch"));
    body.append(tr);
  }
}

async function openLine(id, mode) {
  const sid = state.session.id;
  const line = await api(`/api/sessions/${encodeURIComponent(sid)}/course/${id}`);
  state.learn = { line, i: 0, mode, mistakes: 0, asked: new Set(), token: (state.learn?.token ?? 0) + 1 };
  renderCourseList();
  const entry = state.course.lines.find((l) => l.id === id);
  $("#learn-name").textContent = line.index === 0 ? "Main line" : `Line ${line.index + 1}: ${line.name}`;
  $("#learn-meta").textContent = `${line.our_moves} of your moves to learn`;
  if (line.coach === "none" && line.coach_available) startLineNotes();
  else if (line.coach === "writing") watchLineNotes();
  else setLineCoachStatus();
  if (mode === "practice") startPractice(entry?.status === "due" ? "This line is due for review. Play your moves from move 1." : null);
  else startWatch();
}

function setLineCoachStatus(text) {
  const l = state.learn?.line;
  $("#learn-coach-status").textContent = text ?? (l && !l.coach_available ? "The coach is not set up, so moves show the database and engine facts only." : "");
}

async function startLineNotes() {
  const sid = state.session.id;
  const id = state.learn.line.id;
  try {
    const { job } = await api(`/api/sessions/${encodeURIComponent(sid)}/course/${id}/notes`, {});
    await watchLineNotes(job);
  } catch (err) {
    setLineCoachStatus(`Coach: ${err.message}`);
  }
}

async function watchLineNotes(job) {
  const id = state.learn.line.id;
  setLineCoachStatus("The coach is writing notes for this line (about half a minute). The facts below are from the database and engine.");
  if (job) {
    try {
      await waitJob(job);
    } catch (err) {
      if (state.learn?.line.id === id) setLineCoachStatus(`Coach: ${err.message}`);
      return;
    }
  }
  if (state.learn?.line.id !== id) return;
  // Fill the notes in without moving the board.
  const fresh = await api(`/api/sessions/${encodeURIComponent(state.session.id)}/course/${id}`);
  if (state.learn?.line.id !== id) return;
  state.learn.line.moves = fresh.moves;
  state.learn.line.intro = fresh.intro;
  state.learn.line.coach = fresh.coach;
  setLineCoachStatus(fresh.coach === "ready" ? "" : undefined);
  if (state.learn.mode === "watch") renderWatch();
}

function renderStepper() {
  const L = state.learn;
  const el = $("#learn-line");
  el.innerHTML = "";
  L.line.moves.forEach((m, i) => {
    if (m.ply % 2 === 0 || i === 0) {
      const n = document.createElement("span");
      n.className = "num";
      n.textContent = m.ply % 2 === 0 ? `${m.ply / 2 + 1}.` : `${Math.floor(m.ply / 2) + 1}...`;
      el.append(n);
    }
    const s = document.createElement("span");
    s.className = "san";
    s.textContent = m.san;
    const hideFuture = L.mode === "practice";
    s.classList.toggle("ours", m.ours);
    s.classList.toggle("current", i === L.i - 1);
    s.classList.toggle("future", i >= L.i);
    if (hideFuture && i >= L.i) s.textContent = "?";
    if (L.mode === "watch") s.addEventListener("click", () => { L.i = i + 1; renderWatch(true); });
    el.append(s);
  });
}

function boardAt(i) {
  const L = state.learn;
  const moves = L.line.moves;
  if (i === 0) return { fen: moves[0].fen, lastMove: undefined, check: false };
  const m = moves[i - 1];
  return { fen: m.after, lastMove: [m.uci.slice(0, 2), m.uci.slice(2, 4)], check: m.check };
}

// Watch: step through the line; every move comes with the coach's note.
function startWatch() {
  const L = state.learn;
  L.mode = "watch";
  L.i = 0;
  $("#learn-practice").classList.remove("hidden");
  $("#learn-watch").classList.add("hidden");
  $("#learn-on").classList.add("hidden");
  renderWatch();
}

function renderWatch(withSound = false) {
  const L = state.learn;
  const moves = L.line.moves;
  const at = boardAt(L.i);
  cg.set({ ...at, orientation: L.line.orientation, turnColor: at.fen.includes(" w ") ? "white" : "black", movable: { color: undefined, dests: new Map() } });
  const next = moves[L.i];
  // Show where the next move goes, green for yours, so the board reads like a book.
  cg.setAutoShapes(next ? [{ orig: next.uci.slice(0, 2), dest: next.uci.slice(2, 4), brush: next.ours ? "green" : "paleGrey" }] : []);
  if (withSound && L.i > 0) sound(moves[L.i - 1].check ? "check" : moves[L.i - 1].san.includes("x") ? "capture" : "move");
  renderStepper();
  const cur = moves[L.i - 1];
  if (!cur) {
    setStatusEl($("#learn-status"), L.line.start ? `Start: ${numbered(L.line.sans.slice(0, L.line.start))}` : "Start position");
    $("#learn-note").textContent = L.line.intro ?? "Step through the line with Next or the right arrow key. Each move comes with why it is played.";
    $("#learn-fact").textContent = "";
  } else {
    const who = cur.ours ? "Your move" : "Their move";
    setStatusEl($("#learn-status"), `${who}: ${numbered([cur.san], cur.ply)}`, cur.ours ? "good" : "");
    $("#learn-note").textContent = cur.note ?? cur.fact ?? "";
    $("#learn-fact").textContent = cur.note ? cur.fact : "";
  }
  $("#learn-prev").disabled = L.i === 0;
  const end = L.i >= moves.length;
  $("#learn-next").classList.toggle("hidden", end);
  if (end) {
    setStatusEl($("#learn-status"), `End of the line${L.line.transposes ? " (it goes on in another line)" : ""}. Now play it from memory.`, "good");
    $("#learn-practice").focus();
    if (!L.watchedSent) {
      L.watchedSent = true;
      api(`/api/sessions/${encodeURIComponent(state.session.id)}/course/${L.line.id}/watched`, {}).then((c) => { state.course = c; renderCourseList(); });
    }
  }
}

$("#learn-next").addEventListener("click", () => { state.learn.i += 1; renderWatch(true); });
$("#learn-prev").addEventListener("click", () => { state.learn.i -= 1; renderWatch(); });
document.addEventListener("keydown", (e) => {
  const L = state.learn;
  if (!L || L.mode !== "watch" || state.tab !== "learn" || state.view !== "session") return;
  if (e.target.matches?.("input, textarea, select")) return;
  if (e.key === "ArrowRight" && L.i < L.line.moves.length) { L.i += 1; renderWatch(true); e.preventDefault(); }
  if (e.key === "ArrowLeft" && L.i > 0) { L.i -= 1; renderWatch(); e.preventDefault(); }
});

// Practice: play the line from move 1. The opponent's moves play themselves;
// each of yours is checked, and the first try goes to the drill deck (FSRS).
function startPractice(message) {
  const L = state.learn;
  L.mode = "practice";
  L.i = 0;
  L.mistakes = 0;
  L.asked = new Set();
  L.token += 1;
  $("#learn-practice").classList.add("hidden");
  $("#learn-watch").classList.remove("hidden");
  $("#learn-on").classList.add("hidden");
  $("#learn-next").classList.add("hidden");
  $("#learn-prev").classList.add("hidden");
  $("#learn-note").textContent = message ?? "Play your moves from memory. The opponent's replies come by themselves.";
  $("#learn-fact").textContent = "";
  cg.setAutoShapes([]);
  practiceStep();
}

function practiceStep() {
  const L = state.learn;
  const moves = L.line.moves;
  const token = L.token;
  const at = boardAt(L.i);
  renderStepper();
  if (L.i >= moves.length) return practiceDone();
  const m = moves[L.i];
  if (!m.ours) {
    cg.set({ ...boardAt(L.i), orientation: L.line.orientation, movable: { color: undefined } });
    setTimeout(() => {
      if (state.learn?.token !== token) return;
      L.i += 1;
      cg.move(m.uci.slice(0, 2), m.uci.slice(2, 4));
      sound(m.check ? "check" : m.san.includes("x") ? "capture" : "move");
      practiceStep();
    }, L.i === 0 ? 300 : 450);
    return;
  }
  const turn = at.fen.includes(" w ") ? "white" : "black";
  cg.set({
    ...at,
    orientation: L.line.orientation,
    turnColor: turn,
    movable: { color: turn, dests: toDests(m.dests ?? {}), events: { after: onLearnMove } },
  });
  setStatusEl($("#learn-status"), `Your move (${numbered(["?"], m.ply).replace("?", "")})`);
}

async function onLearnMove(orig, dest, meta) {
  const L = state.learn;
  const m = L.line.moves[L.i];
  const uci = withPromotion(m.fen, orig, dest);
  sound(meta.captured ? "capture" : "move");
  cg.set({ movable: { color: undefined } });
  const right = uci === m.uci || (uci.slice(0, 4) === m.uci.slice(0, 4) && m.uci.length === 4);
  const first = !L.asked.has(L.i);
  L.asked.add(L.i);
  if (first && m.reason !== "start") {
    // The deck's card for this position: FSRS schedules the review.
    api(`/api/drill/${encodeURIComponent(L.line.deck)}/answer`, { key: m.key, uci, ms: null }).catch(() => {});
  }
  if (right) {
    if (!first || L.wrongHere) {
      L.wrongHere = false;
    }
    setStatusEl($("#learn-status"), `${numbered([m.san], m.ply)} is right.`, "good");
    $("#learn-note").textContent = m.note ?? m.fact ?? "";
    $("#learn-fact").textContent = m.note ? m.fact : "";
    L.i += 1;
    setTimeout(practiceStep, 250);
    return;
  }
  L.mistakes += first ? 1 : 0;
  sound("error");
  setStatusEl($("#learn-status"), `Not this one. The line plays ${numbered([m.san], m.ply)}. Play it to go on.`, "bad");
  $("#learn-note").textContent = m.note ?? m.fact ?? "";
  $("#learn-fact").textContent = m.note ? m.fact : "";
  const turn = m.fen.includes(" w ") ? "white" : "black";
  cg.set({ ...boardAt(L.i), turnColor: turn, movable: { color: turn, dests: toDests(m.dests ?? {}), events: { after: onLearnMove } } });
  cg.setAutoShapes([{ orig: m.uci.slice(0, 2), dest: m.uci.slice(2, 4), brush: "green" }]);
}

async function practiceDone() {
  const L = state.learn;
  cg.setAutoShapes([]);
  sound("done");
  const clean = L.mistakes === 0;
  setStatusEl($("#learn-status"), clean ? "Played it all from memory. Line learned." : `Done, with ${L.mistakes} slip${L.mistakes > 1 ? "s" : ""}. Play it again until it is clean.`, clean ? "good" : "");
  $("#learn-note").textContent = L.line.intro ?? "";
  $("#learn-fact").textContent = "";
  state.course = await api(`/api/sessions/${encodeURIComponent(state.session.id)}/course/${L.line.id}/played`, { mistakes: L.mistakes });
  renderCourseList();
  $("#learn-practice").textContent = clean ? "Play it again" : "Try again";
  $("#learn-practice").classList.remove("hidden");
  const next = state.course.next && state.course.next !== L.line.id;
  $("#learn-on").classList.toggle("hidden", !next);
  if (next) {
    const n = state.course.lines.find((l) => l.id === state.course.next);
    $("#learn-on").textContent = n.status === "due" ? "Next: review a due line" : `Next line: ${n.name}`;
    if (clean) $("#learn-on").focus();
  }
}

$("#learn-practice").addEventListener("click", () => { $("#learn-practice").textContent = "Play it from memory"; startPractice(); });
$("#learn-watch").addEventListener("click", () => startWatch());
$("#learn-on").addEventListener("click", () => {
  const n = state.course.lines.find((l) => l.id === state.course.next);
  openLine(n.id, n.status === "due" ? "practice" : "watch");
});

// ---------------------------------------------------------------- model game

function setModelStatus(text, cls = "") {
  setStatusEl($("#model-status"), text, cls);
}

async function startModel(skip = 0) {
  $("#model-go").disabled = true;
  let res;
  try {
    res = await api(`/api/model/${encodeURIComponent(state.deck)}/start`, { key: state.lastKey, skip });
  } finally {
    $("#model-go").disabled = false;
  }
  if (!res.found) {
    setStatus("No model game found for this position yet.", "");
    $("#model-go").classList.add("hidden");
    return;
  }
  const g = res.game;
  const elo = (e) => (e ? ` (${e})` : "");
  $("#model-players").textContent = `${g.white}${elo(g.white_elo)} vs ${g.black}${elo(g.black_elo)} · ${g.result}`;
  $("#model-link").textContent = g.url ? "view game" : g.source;
  if (g.url) $("#model-link").href = g.url;
  else $("#model-link").removeAttribute("href");
  $("#model-next").classList.add("hidden");
  $("#tab-drill").classList.add("hidden");
  $("#tab-model").classList.remove("hidden");
  state.model = { res, skip, i: 0, right: 0, asked: 0, sans: [...res.line] };
  renderLine($("#model-line"), state.model.sans);
  $("#model-score").textContent = "";
  cg.setAutoShapes([]);
  cg.set({ fen: res.start_fen, orientation: res.orientation, lastMove: undefined, movable: { color: undefined } });
  setModelStatus("The game continues...");
  setTimeout(modelAdvance, 500);
}

function playStep(step) {
  cg.set({ fen: step.after, lastMove: [step.orig, step.dest], movable: { color: undefined } });
  sound(step.check ? "check" : step.capture ? "capture" : "move");
  state.model.sans.push(step.san);
  renderLine($("#model-line"), state.model.sans);
  state.model.i += 1;
}

function modelAdvance() {
  const m = state.model;
  if (!m) return;
  const step = m.res.steps[m.i];
  if (!step) return modelFinish();
  if (!step.ours) {
    playStep(step);
    setTimeout(modelAdvance, 500);
    return;
  }
  cg.set({
    fen: step.fen,
    turnColor: m.res.orientation,
    movable: { color: m.res.orientation, dests: toDests(step.dests), events: { after: onGuess } },
  });
  setModelStatus("Your guess: what was played here?");
}

async function onGuess(orig, dest, meta) {
  const m = state.model;
  const step = m.res.steps[m.i];
  sound(meta.captured ? "capture" : "move");
  cg.set({ movable: { color: undefined } });
  setModelStatus("Checking...");
  const res = await api("/api/model/guess", { fen: step.fen, guess: withPromotion(null, orig, dest), game: step.uci });
  m.asked += 1;
  let wait = 700;
  if (res.verdict === "game") {
    m.right += 1;
    setModelStatus(`Yes: ${step.san} was played.`, "good");
  } else if (res.verdict === "engine") {
    m.right += 1;
    setModelStatus(`Good too. The game went ${step.san}.`, "good");
    wait = 1400;
  } else {
    sound("error");
    setModelStatus(`The game went ${step.san}.`, "bad");
    cg.setAutoShapes([{ orig: step.orig, dest: step.dest, brush: "green" }]);
    wait = 1600;
  }
  $("#model-score").textContent = `${m.right} of ${m.asked} found`;
  setTimeout(() => {
    cg.setAutoShapes([]);
    playStep(step);
    setTimeout(modelAdvance, 400);
  }, wait);
}

function modelFinish() {
  const m = state.model;
  sound("done");
  setModelStatus(`Done: ${m.right} of ${m.asked} moves found.`, m.right * 2 >= m.asked ? "good" : "");
  $("#model-next").classList.toggle("hidden", m.res.count < 2);
}

$("#model-go").addEventListener("click", () => startModel(0));
$("#model-next").addEventListener("click", () => startModel(state.model.skip + 1));
$("#model-back").addEventListener("click", () => showTab("drill"));

// ---------------------------------------------------------------- explorer

let exToken = 0; // drops answers for positions the user has already left

async function loadExplore() {
  const token = ++exToken;
  const sid = state.view === "session" ? state.session.id : "";
  const moves = state.exMoves.join(",");
  const pos = await api(`/api/explore?moves=${moves}${sid ? `&session=${encodeURIComponent(sid)}` : ""}`);
  if (token !== exToken) return;
  renderLine($("#ex-line"), pos.san);
  $("#ex-opening").textContent = pos.opening ?? (pos.san.length ? "" : "Start position");
  $("#ex-games").textContent = pos.games ? `${pos.games.toLocaleString()} games` : "";
  const last = state.exMoves.at(-1);
  cg.set({
    fen: pos.fen,
    orientation: state.exOrientation,
    turnColor: pos.turn,
    lastMove: last ? [last.slice(0, 2), last.slice(2, 4)] : undefined,
    movable: { color: pos.turn, dests: toDests(pos.dests), events: { after: onExploreMove } },
  });
  cg.setAutoShapes([]);
  chips($("#ex-tags"), pos.tags);

  const mine = new Map((pos.mine?.moves ?? []).map((m) => [m.uci, m]));
  const body = $("#explorer tbody");
  body.innerHTML = "";
  for (const m of pos.moves) {
    const you = mine.get(m.uci);
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${esc(m.san)}</td><td class="num">${m.games.toLocaleString()}</td>` +
      `<td class="bar"><span style="width:${Math.round(m.frequency * 100)}%"></span></td>` +
      `<td class="num">${pct(m.score)}</td><td class="num muted">${you ? you.games : ""}</td>`;
    tr.title = `${pct(m.frequency)} of games; the side playing it scores ${pct(m.score)}` + (you ? `; you: ${you.games} games, ${pct(you.score)}` : "");
    tr.addEventListener("click", () => { state.exMoves.push(m.uci); sound("move"); loadExplore(); });
    body.append(tr);
  }
  if (!pos.moves.length) body.innerHTML = `<tr><td colspan="5" class="muted">No database games reach this position.</td></tr>`;

  const mineEl = $("#ex-mine");
  if (!pos.mine) mineEl.textContent = "No games imported. Run python -m games fetch.";
  else if (!pos.mine.games) mineEl.textContent = "None of your games reach this position.";
  else {
    const moves = pos.mine.moves.map((m) => `${esc(m.san)} ${m.games}× (${pct(m.score)})`).join(", ");
    mineEl.innerHTML = `${pos.mine.games} games, you scored ${pct(pos.mine.score)}.` + (moves ? ` Next: ${moves}.` : "") +
      (pos.mine.urls?.[0] ? ` <a href="${esc(pos.mine.urls[0])}" target="_blank" rel="noopener">latest</a>` : "");
  }

  $("#ex-explain-status").textContent = "";
  if (pos.explanation) {
    $("#ex-explain-text").textContent = pos.explanation;
    $("#ex-explain-text").classList.remove("hidden");
    $("#ex-explain").classList.add("hidden");
  } else {
    $("#ex-explain-text").classList.add("hidden");
    $("#ex-explain").classList.remove("hidden");
  }

  if (sid && state.session.kind === "opening") {
    $("#ex-rep").textContent = pos.in_repertoire ? `Your repertoire plays ${pos.in_repertoire} here.` : "";
    $("#ex-prefer").textContent = pos.preferred ? "Kept as a preferred line" : "Prefer this line";
    $("#ex-prefer").disabled = !!pos.preferred || !state.exMoves.length;
  }

  $("#ex-engine").textContent = "Engine thinking...";
  try {
    const eng = await api(`/api/engine?moves=${moves}`);
    if (token !== exToken) return;
    const el = $("#ex-engine");
    el.innerHTML = "";
    for (const l of eng.lines) {
      const div = document.createElement("div");
      div.className = "engine-line";
      div.innerHTML = `<span class="eval">${evalText(l.cp, l.mate)}</span> <span></span>`;
      div.children[1].textContent = l.pv;
      div.addEventListener("click", () => { state.exMoves.push(l.uci); loadExplore(); });
      el.append(div);
    }
    cg.setAutoShapes(engineArrows(eng.lines, pos.turn));
    if (!eng.lines.length) el.textContent = "Game over.";
  } catch (err) {
    if (token === exToken) $("#ex-engine").textContent = err.message;
  }
}

// Lichess-style engine arrows: one per line, the best one thickest. Width
// falls with the eval gap to the best move, measured in winning chances so
// that 50 cp matters more at equality than when one side is already winning.
function winChance(cp, mate) {
  if (mate !== null && mate !== undefined) return mate > 0 ? 1 : -1;
  return 2 / (1 + Math.exp(-0.00368208 * cp)) - 1;
}

function engineArrows(lines, turn) {
  if (!lines?.length) return [];
  // Lines come with evals from White's side; compare them for the side to move.
  const sign = turn === "white" ? 1 : -1;
  const best = sign * winChance(lines[0].cp, lines[0].mate);
  return lines.map((l, i) => {
    const gap = Math.max(0, best - sign * winChance(l.cp, l.mate));
    const width = Math.max(2, Math.round(15 * (1 - gap * 2.5)));
    return {
      orig: l.uci.slice(0, 2),
      dest: l.uci.slice(2, 4),
      brush: i === 0 ? "paleBlue" : "paleGrey",
      modifiers: { lineWidth: width },
    };
  }).reverse(); // draw the best arrow last, on top
}

function onExploreMove(orig, dest, meta) {
  sound(meta.captured ? "capture" : "move");
  state.exMoves.push(withPromotion(null, orig, dest));
  loadExplore();
}

$("#ex-undo").addEventListener("click", () => { state.exMoves.pop(); loadExplore(); });
$("#ex-reset").addEventListener("click", () => {
  state.exMoves = state.view === "session" ? [...state.session.spec.moves] : [];
  loadExplore();
});
$("#ex-flip").addEventListener("click", () => {
  state.exOrientation = state.exOrientation === "white" ? "black" : "white";
  cg.set({ orientation: state.exOrientation });
});

$("#ex-explain").addEventListener("click", async () => {
  const token = exToken;
  $("#ex-explain").disabled = true;
  $("#ex-explain-status").textContent = "Asking the coach. This can take half a minute.";
  try {
    const res = await api("/api/explain", { moves: state.exMoves, session: state.view === "session" ? state.session.id : null });
    if (token !== exToken) return;
    if (res.text) {
      $("#ex-explain-text").textContent = res.text;
      $("#ex-explain-text").classList.remove("hidden");
      $("#ex-explain").classList.add("hidden");
      $("#ex-explain-status").textContent = "";
    } else {
      $("#ex-explain-status").textContent = res.error ?? "No explanation.";
    }
  } catch (err) {
    $("#ex-explain-status").textContent = err.message;
  } finally {
    $("#ex-explain").disabled = false;
  }
});

$("#ex-prefer").addEventListener("click", async () => {
  state.session = await api(`/api/sessions/${encodeURIComponent(state.session.id)}/preferred`, { moves: state.exMoves });
  $("#ex-prefer").textContent = "Kept. Rebuild from the Lines tab to apply it.";
  $("#ex-prefer").disabled = true;
});

// ---------------------------------------------------------------- start a session from the explorer

$("#build-color").addEventListener("change", () => {
  state.exOrientation = $("#build-color").value;
  cg.set({ orientation: state.exOrientation });
});

$("#build-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const status = $("#build-status");
  setStatusEl(status, "Building. This takes a few minutes the first time.");
  $("#build-go").disabled = true;
  try {
    const spec = { kind: "opening", color: $("#build-color").value, moves: state.exMoves };
    const res = await api("/api/sessions", { title: $("#build-name").value.trim(), spec });
    await waitJob(res.job, (j) => setStatusEl(status, j.message || "Working..."));
    setStatusEl(status, "Built.", "good");
    openSession(res.session.id);
  } catch (err) {
    setStatusEl(status, err.message, "bad");
  } finally {
    $("#build-go").disabled = false;
  }
});

// ---------------------------------------------------------------- play-outs

const MARK_CLASS = { "??": "mark-blunder", "?": "mark-mistake", "?!": "mark-inaccuracy" };

async function startPlay(body) {
  if (state.view !== "play") state.playReturn = { view: state.view, tab: state.tab };
  setStatusEl($("#play-status"), "Setting up the game...");
  showView("play");
  $("#play-review").classList.add("hidden");
  try {
    const g = await api("/api/play", body);
    state.playStart = body;
    renderPlay(g);
  } catch (err) {
    setStatusEl($("#play-status"), err.message, "bad");
  }
}

async function openPlay(id) {
  state.playReturn = { view: state.view, tab: state.tab };
  showView("play");
  const g = await api(`/api/play/${id}`);
  state.playStart = { fen: g.start_fen, line: g.start_line, color: g.orientation, session: g.session };
  renderPlay(g);
}

function renderPlay(g, animate = 0) {
  state.play = g;
  $("#play-opponent").textContent = `You play ${g.orientation} against ${g.opponent}`;
  renderLine($("#play-line"), g.sans, g.start_ply);
  const yours = g.status === "playing" && g.turn === g.orientation;
  const show = () => {
    cg.set({
      fen: g.fen,
      orientation: g.orientation,
      turnColor: g.turn,
      check: g.check,
      lastMove: g.last_move ?? undefined,
      movable: yours ? { color: g.orientation, dests: toDests(g.dests), events: { after: onPlayMove } } : { color: undefined, dests: new Map() },
    });
    cg.setAutoShapes([]);
    if (animate) sound(g.check ? "check" : g.sans.at(-1)?.includes("x") ? "capture" : "move");
  };
  animate ? setTimeout(show, animate) : show();
  const over = g.status !== "playing";
  $("#play-finish").classList.toggle("hidden", g.status === "reviewed");
  $("#play-finish").disabled = !g.moves.length;
  $("#play-again").classList.toggle("hidden", !over);
  if (g.status === "reviewed") renderReview(g);
  else if (over) setStatusEl($("#play-status"), g.result === "*" ? "That is enough moves for one play-out. Review it." : `Game over: ${g.result}.`);
  else setStatusEl($("#play-status"), yours ? "Your move." : "Opponent to move...");
}

async function onPlayMove(orig, dest, meta) {
  const g = state.play;
  sound(meta.captured ? "capture" : "move");
  cg.set({ movable: { color: undefined } });
  setStatusEl($("#play-status"), "Opponent thinking...");
  try {
    const next = await api(`/api/play/${g.id}/move`, { uci: withPromotion(g.fen, orig, dest) });
    renderPlay(next, next.moves.length > g.moves.length + 1 ? 350 : 0);
  } catch (err) {
    setStatusEl($("#play-status"), err.message, "bad");
    renderPlay(g);
  }
}

$("#play-finish").addEventListener("click", async () => {
  const g = state.play;
  $("#play-finish").disabled = true;
  cg.set({ movable: { color: undefined } });
  try {
    const { job } = await api(`/api/play/${g.id}/finish`, {});
    setStatusEl($("#play-status"), "Reviewing...");
    await waitJob(job, (j) => setStatusEl($("#play-status"), j.message || "Reviewing..."));
    renderPlay(await api(`/api/play/${g.id}`));
    sound("done");
  } catch (err) {
    setStatusEl($("#play-status"), err.message, "bad");
    $("#play-finish").disabled = false;
  }
});

function renderReview(g) {
  const s = g.summary ?? {};
  const count = (n, word) => (n ? `${n} ${word}${n > 1 ? "s" : ""}` : "");
  const marks = [count(s.blunders, "blunder"), count(s.mistakes, "mistake"), count(s.inaccuracies, "inaccuracy").replace("inaccuracys", "inaccuracies")].filter(Boolean);
  setStatusEl($("#play-status"), g.result === "*" ? "Reviewed." : `Game over: ${g.result}. Reviewed.`, "good");
  $("#play-summary").textContent = `${marks.length ? marks.join(", ") : "No real mistakes"} in ${s.moves} moves · average loss ${s.average_loss} cp`;
  const body = $("#play-marks tbody");
  body.innerHTML = "";
  for (const m of g.review ?? []) {
    if (!m.ours || !m.mark) continue;
    const ply = chessPly(m.fen);
    const tr = document.createElement("tr");
    tr.innerHTML = `<td><span></span><span class="${MARK_CLASS[m.mark]}"></span></td><td class="small"></td><td class="num small">${evalText(m.eval_before)} → ${evalText(m.eval_after)}</td>`;
    tr.children[0].children[0].textContent = numbered([m.san], ply);
    tr.children[0].children[1].textContent = m.mark;
    tr.children[1].textContent = m.best_san ? `best ${numbered(m.best_pv?.length ? m.best_pv.slice(0, 3) : [m.best_san], ply)}` : "";
    tr.addEventListener("click", () => {
      body.querySelectorAll("tr").forEach((r) => r.classList.toggle("active", r === tr));
      const shapes = [{ orig: m.uci.slice(0, 2), dest: m.uci.slice(2, 4), brush: "red" }];
      if (m.best_uci) shapes.push({ orig: m.best_uci.slice(0, 2), dest: m.best_uci.slice(2, 4), brush: "green" });
      cg.set({ fen: m.fen, lastMove: undefined, check: false, movable: { color: undefined } });
      cg.setAutoShapes(shapes);
    });
    body.append(tr);
  }
  if (!body.children.length) body.innerHTML = `<tr><td class="muted small">Nothing the engine marked. Well played.</td></tr>`;
  $("#play-coach").textContent = g.coach ?? "No coach review (the coach is off or could not answer with checked moves).";
  $("#play-drilled").textContent = g.drilled
    ? `${g.drilled} position${g.drilled > 1 ? "s" : ""} added to this session's drills.`
    : g.session ? "" : "Start a play-out from a session to turn mistakes into drills.";
  $("#play-review").classList.remove("hidden");
}

function chessPly(fen) {
  const [, turn, , , , full] = fen.split(" ");
  return (Number(full) - 1) * 2 + (turn === "b" ? 1 : 0);
}

$("#play-again").addEventListener("click", () => startPlay(state.playStart));
$("#play-back").addEventListener("click", () => {
  const r = state.playReturn ?? { view: "home" };
  state.play = null;
  showView(r.view);
  if (r.view === "session") showTab(r.tab === "model" ? "drill" : r.tab);
});

$("#play-go").addEventListener("click", () => {
  const card = state.card;
  if (!card) return;
  startPlay({ fen: card.fen, line: card.line, color: card.orientation, session: state.session?.id ?? null });
});

$("#ex-play").addEventListener("click", () => {
  startPlay({ moves: state.exMoves, color: state.exOrientation, session: state.view === "session" ? state.session.id : null });
});

async function loadPlayouts() {
  const el = $("#playouts");
  const res = await api(`/api/sessions/${encodeURIComponent(state.session.id)}/playouts`);
  if (!res.playouts.length) {
    el.innerHTML = "";
    return;
  }
  el.innerHTML = `<p class="strong">Play-outs</p><table><tbody></tbody></table>`;
  const body = el.querySelector("tbody");
  for (const p of res.playouts) {
    const s = p.summary;
    const tr = document.createElement("tr");
    const verdict = s ? `${s.blunders}??, ${s.mistakes}?, ${s.inaccuracies}?!` : p.status;
    tr.innerHTML = `<td class="small">${esc(p.created_at.slice(0, 10))} · ${esc(p.opponent)}</td><td class="num small">${p.moves} plies</td><td class="num small">${esc(verdict)}</td>`;
    tr.addEventListener("click", () => openPlay(p.id));
    body.append(tr);
  }
}

await refreshState();
loadVocab();
showView("home");
