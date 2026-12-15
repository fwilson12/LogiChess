import { Chessground } from "/vendor/chessground/dist/chessground.min.js";

const $ = (sel) => document.querySelector(sel);

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json();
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

const state = { view: "drill", rep: null, card: null, shownAt: 0, buildMoves: [] };

// ---------------------------------------------------------------- views

function showView(view) {
  state.view = view;
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $("#drill-panel").classList.toggle("hidden", view !== "drill");
  $("#build-panel").classList.toggle("hidden", view !== "build");
  $("#model-panel").classList.add("hidden");
  state.model = null;
  cg.setAutoShapes([]);
  if (view === "drill") loadCard();
  else loadPosition();
}

document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));

async function refreshState() {
  const s = await api("/api/state");
  $("#dbinfo").textContent = s.db ? `${s.games.toLocaleString()} games · ${s.db}` : "No position database in data/";
  state.reps = s.repertoires;
  const sel = $("#rep-select");
  sel.innerHTML = "";
  for (const r of s.repertoires) {
    const opt = document.createElement("option");
    opt.value = r.name;
    opt.textContent = `${r.name} (${r.color}, ${r.moves} moves)`;
    sel.append(opt);
  }
  if (!state.rep || !s.repertoires.some((r) => r.name === state.rep)) state.rep = s.repertoires[0]?.name ?? null;
  if (state.rep) sel.value = state.rep;
  return s;
}

$("#rep-select").addEventListener("change", (e) => {
  state.rep = e.target.value;
  loadCard();
  if ($("#gaps").open) loadGaps();
});

// ---------------------------------------------------------------- gaps

const GAP_KIND = { pruned: "pruned reply", depth: "line ends", "no move": "no move found" };

async function loadGaps() {
  const body = $("#gaps-table tbody");
  body.innerHTML = "";
  if (!state.rep) return;
  const { gaps } = await api(`/api/gaps/${encodeURIComponent(state.rep)}`);
  for (const g of gaps) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td class="num">1 in ${g.one_in.toLocaleString()}</td><td></td><td class="muted"></td>`;
    tr.children[1].textContent = g.line;
    tr.children[2].textContent = GAP_KIND[g.kind] ?? g.kind;
    tr.title = `${g.games.toLocaleString()} games in the database`;
    tr.addEventListener("click", () => {
      state.buildMoves = [...g.moves];
      const rep = state.reps?.find((r) => r.name === state.rep);
      if (rep) $("#build-color").value = rep.color;
      showView("build");
    });
    body.append(tr);
  }
  if (!gaps.length) body.innerHTML = `<tr><td class="muted">No gaps found.</td></tr>`;
}

$("#gaps").addEventListener("toggle", () => { if ($("#gaps").open) loadGaps(); });

// ---------------------------------------------------------------- drill

function setStatus(text, cls = "") {
  const el = $("#status");
  el.textContent = text;
  el.className = `status ${cls}`;
}

async function loadCard() {
  $("#continue").classList.add("hidden");
  $("#note").classList.add("hidden");
  $("#model-go").classList.add("hidden");
  cg.setAutoShapes([]);
  if (!state.rep) {
    $("#drill-empty").textContent = "No repertoires yet. Build one under New opening.";
    $("#drill-empty").classList.remove("hidden");
    setStatus("");
    return;
  }
  const res = await api(`/api/drill/${encodeURIComponent(state.rep)}/next`);
  const st = res.stats;
  $("#counts").textContent = `${st.due} due · ${st.new} new · ${st.total} total`;
  if (res.done) {
    if (state.card) sound("done");
    state.card = null;
    $("#drill-empty").textContent = "All done for now. New cards unlock tomorrow.";
    $("#drill-empty").classList.remove("hidden");
    $("#line").innerHTML = "";
    setStatus("");
    cg.set({ movable: { color: undefined, dests: new Map() } });
    return;
  }
  $("#drill-empty").classList.add("hidden");
  const card = res.card;
  state.card = card;
  renderLine($("#line"), card.line);
  if (card.leak) {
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
    // Show the opponent's last move being played, then hand over the board.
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
  const res = await api(`/api/drill/${encodeURIComponent(state.rep)}/answer`, {
    key: card.key,
    uci: withPromotion(card.fen, orig, dest),
    ms,
  });
  showStats(res.stats, res.expected.san);
  if (res.note) {
    // A note is worth reading, so a correct answer waits for Continue.
    $("#note").textContent = res.note;
    $("#note").classList.remove("hidden");
  }
  if (res.correct && res.line_end) {
    // End of the line: let the user follow it into a real game, or move on.
    setStatus(`Correct: ${res.expected.san}. That is the end of this line.`, "good");
    state.lastKey = card.key;
    $("#model-go").classList.remove("hidden");
    $("#continue").classList.remove("hidden");
    $("#model-go").focus();
  } else if (res.correct) {
    setStatus(`Correct: ${res.expected.san}`, "good");
    if (res.note) {
      $("#continue").classList.remove("hidden");
      $("#continue").focus();
    } else {
      setTimeout(loadCard, 700);
    }
  } else {
    sound("error");
    setStatus(`The repertoire plays ${res.expected.san}.`, "bad");
    cg.set({ fen: card.fen, lastMove: card.last_move ?? undefined });
    cg.setAutoShapes([{ orig: res.expected.orig, dest: res.expected.dest, brush: "green" }]);
    $("#continue").classList.remove("hidden");
    $("#continue").focus();
  }
}

$("#continue").addEventListener("click", loadCard);

// ---------------------------------------------------------------- model game

function showModelPanel(on) {
  $("#drill-panel").classList.toggle("hidden", on);
  $("#model-panel").classList.toggle("hidden", !on);
}

function setModelStatus(text, cls = "") {
  $("#model-status").textContent = text;
  $("#model-status").className = `status ${cls}`;
}

async function startModel(skip = 0) {
  $("#model-go").disabled = true;
  let res;
  try {
    res = await api(`/api/model/${encodeURIComponent(state.rep)}/start`, { key: state.lastKey, skip });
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
  state.model = { res, skip, i: 0, right: 0, asked: 0, sans: [...res.line] };
  renderLine($("#model-line"), state.model.sans);
  $("#model-score").textContent = "";
  showModelPanel(true);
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
$("#model-back").addEventListener("click", () => {
  state.model = null;
  showModelPanel(false);
  loadCard();
});

// Why the repertoire plays this move, in the explorer's terms.
// Left up while the next card loads, labelled with the move it is about.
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

// ---------------------------------------------------------------- build

async function loadPosition() {
  const pos = await api(`/api/position?moves=${state.buildMoves.join(",")}`);
  renderLine($("#build-line"), pos.san);
  const color = $("#build-color").value;
  const last = state.buildMoves.at(-1);
  cg.set({
    fen: pos.fen,
    orientation: color,
    turnColor: pos.turn,
    lastMove: last ? [last.slice(0, 2), last.slice(2, 4)] : undefined,
    movable: { color: pos.turn, dests: toDests(pos.dests), events: { after: onBuildMove } },
  });
  const body = $("#explorer tbody");
  body.innerHTML = "";
  for (const m of pos.moves) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${m.san}</td><td class="num">${m.games.toLocaleString()}</td>` +
      `<td class="bar"><span style="width:${Math.round(m.frequency * 100)}%"></span></td>` +
      `<td class="num">${Math.round(m.score * 100)}%</td>`;
    tr.title = `${Math.round(m.frequency * 100)}% of games; the side playing it scores ${Math.round(m.score * 100)}%`;
    tr.addEventListener("click", () => {
      state.buildMoves.push(m.uci);
      sound("move");
      loadPosition();
    });
    body.append(tr);
  }
  if (!pos.moves.length) body.innerHTML = `<tr><td colspan="4" class="muted">No games reach this position.</td></tr>`;
}

function onBuildMove(orig, dest, meta) {
  sound(meta.captured ? "capture" : "move");
  state.buildMoves.push(withPromotion(null, orig, dest));
  loadPosition();
}

$("#undo").addEventListener("click", () => { state.buildMoves.pop(); loadPosition(); });
$("#reset").addEventListener("click", () => { state.buildMoves = []; loadPosition(); });
$("#build-color").addEventListener("change", loadPosition);

$("#build-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const status = $("#build-status");
  const name = $("#build-name").value.trim();
  status.className = "status";
  status.textContent = "Building. This takes a few minutes the first time.";
  $("#build-go").disabled = true;
  try {
    const { job } = await api("/api/build", { name, color: $("#build-color").value, moves: state.buildMoves });
    for (;;) {
      await new Promise((r) => setTimeout(r, 1500));
      const j = await api(`/api/jobs/${job}`);
      if (j.status === "running") continue;
      if (j.status === "error") throw new Error(j.message);
      status.className = "status good";
      status.textContent = `Built ${j.name}: ${j.message}.`;
      await refreshState();
      state.rep = j.name;
      $("#rep-select").value = j.name;
      setTimeout(() => showView("drill"), 1200);
      break;
    }
  } catch (err) {
    status.className = "status bad";
    status.textContent = err.message;
  } finally {
    $("#build-go").disabled = false;
  }
});

await refreshState();
showView("drill");
