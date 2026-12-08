// The Replays page: a saved match drawn from above. The manager plays the match
// again and sends where everything was, ten times a second (/api/replay/...).
//
// A frame is {t, h: [x, z, yaw, alive, health] for every seat in turn, o: deployables, p: health packs, s: scores, hill}.

const runPick = document.getElementById("run");
const replayPick = document.getElementById("replay");
const findBox = document.getElementById("find");
const canvas = document.getElementById("field");
const pen = canvas.getContext("2d");
const playButton = document.getElementById("play");
const slider = document.getElementById("time");
const clock = document.getElementById("clock");
const about = document.getElementById("about");
let names = [];            // every replay of the run
let track = null;
let frame = 0;             // a whole number or between two frames
let playing = false;
let last = 0;
let view = null;           // how the map is fitted to the canvas

function colour(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function minutes(seconds) {
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
}

function fit() {
  let [x0, x1, z0, z1] = [Infinity, -Infinity, Infinity, -Infinity];
  for (const [cx, cz, hx, hz] of track.solids) {
    const reach = Math.hypot(hx, hz);
    if (reach > 200) continue;                              // the ground slab, if the map has one
    x0 = Math.min(x0, cx - reach); x1 = Math.max(x1, cx + reach);
    z0 = Math.min(z0, cz - reach); z1 = Math.max(z1, cz + reach);
  }
  for (const one of track.frames) {
    for (let i = 0; i < one.h.length; i += 5) {
      x0 = Math.min(x0, one.h[i] - 2); x1 = Math.max(x1, one.h[i] + 2);
      z0 = Math.min(z0, one.h[i + 1] - 2); z1 = Math.max(z1, one.h[i + 1] + 2);
    }
  }
  const size = Math.max(x1 - x0, z1 - z0);
  const scale = canvas.width / size;
  view = { scale, x: (v) => (v - (x0 + x1) / 2) * scale + canvas.width / 2, z: (v) => (v - (z0 + z1) / 2) * scale + canvas.height / 2 };
}

function between(a, b, part) {
  return a + (b - a) * part;
}

function turnBetween(a, b, part) {
  const gap = ((b - a + Math.PI) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI) - Math.PI;
  return a + gap * part;
}

function draw() {
  if (!track) return;
  const at = Math.min(Math.floor(frame), track.frames.length - 1);
  const next = Math.min(at + 1, track.frames.length - 1);
  const part = frame - at;
  const now = track.frames[at];
  const then = track.frames[next];
  const teams = [colour("--team-0"), colour("--team-1")];
  const ink = colour("--text");
  pen.clearRect(0, 0, canvas.width, canvas.height);

  // the hill, under everything
  if (track.hill) {
    const [hx, hz, radius] = track.hill;
    const owner = now.hill ? now.hill[0] : -1;
    pen.beginPath();
    pen.arc(view.x(hx), view.z(hz), radius * view.scale, 0, 2 * Math.PI);
    pen.globalAlpha = 0.22;
    pen.fillStyle = owner >= 0 ? teams[owner] : colour("--text-2");
    pen.fill();
    pen.globalAlpha = 1;
    pen.lineWidth = 2;
    pen.setLineDash(now.hill && now.hill[1] >= 0 ? [6, 5] : []);
    pen.strokeStyle = now.hill && now.hill[1] >= 0 ? teams[now.hill[1]] : (owner >= 0 ? teams[owner] : colour("--text-2"));
    pen.stroke();
    pen.setLineDash([]);
  }

  // walls: low ones (steps, platforms) lighter than ones that block the way
  for (const [cx, cz, hx, hz, yaw, y0, y1] of track.solids) {
    if (Math.hypot(hx, hz) > 200 || y1 <= 0.05) continue;
    pen.save();
    pen.translate(view.x(cx), view.z(cz));
    pen.rotate(-yaw);
    pen.fillStyle = y1 - Math.max(y0, 0) < 1.2 && y0 <= 0.05 ? colour("--wall-low") : colour("--wall");
    pen.fillRect(-hx * view.scale, -hz * view.scale, 2 * hx * view.scale, 2 * hz * view.scale);
    pen.restore();
  }

  // health packs, over the floor and any block they sit on: a green cross, or the seconds until it is back
  (track.packs || []).forEach(([px, pz, radius], k) => {
    const wait = now.p ? now.p[k] : 0;
    const x = view.x(px), z = view.z(pz), arm = Math.max(4, radius * view.scale * 0.55);
    pen.globalAlpha = wait > 0 ? 0.35 : 1;
    pen.strokeStyle = colour("--good");
    pen.lineWidth = 1.5;
    pen.beginPath();
    pen.arc(x, z, radius * view.scale, 0, 2 * Math.PI);
    pen.stroke();
    if (wait > 0) {
      pen.fillStyle = colour("--good");
      pen.font = "11px system-ui, sans-serif";
      pen.textAlign = "center";
      pen.textBaseline = "middle";
      pen.fillText(String(wait), x, z);
    } else {
      pen.lineWidth = Math.max(2.5, arm * 0.45);
      pen.beginPath();
      pen.moveTo(x - arm, z); pen.lineTo(x + arm, z);
      pen.moveTo(x, z - arm); pen.lineTo(x, z + arm);
      pen.stroke();
    }
    pen.globalAlpha = 1;
    pen.textBaseline = "alphabetic";
  });

  // deployables: small squares in their team's colour
  for (const [, x, z, team] of now.o) {
    pen.strokeStyle = team >= 0 ? teams[team] : colour("--text-2");
    pen.lineWidth = 1.5;
    pen.strokeRect(view.x(x) - 4, view.z(z) - 4, 8, 8);
  }

  // heroes
  const showNames = document.getElementById("names").checked;
  const radius = Math.max(6, 0.55 * view.scale);
  pen.font = "12px system-ui, sans-serif";
  pen.textAlign = "center";
  track.seats.forEach((seat, k) => {
    const i = k * 5;
    const alive = now.h[i + 3] === 1;
    const moving = alive && then.h[i + 3] === 1;             // do not slide a hero across the map to its respawn
    const x = view.x(moving ? between(now.h[i], then.h[i], part) : now.h[i]);
    const z = view.z(moving ? between(now.h[i + 1], then.h[i + 1], part) : now.h[i + 1]);
    const yaw = moving ? turnBetween(now.h[i + 2], then.h[i + 2], part) : now.h[i + 2];
    const followed = seat.seat === track.follow;
    pen.globalAlpha = alive ? 1 : 0.3;
    pen.beginPath();
    pen.arc(x, z, radius, 0, 2 * Math.PI);
    pen.lineWidth = followed ? 3 : 2;
    if (alive) {
      pen.fillStyle = teams[seat.team];
      pen.fill();
      pen.strokeStyle = followed ? ink : colour("--surface");
      pen.stroke();
      pen.beginPath();                                       // which way it faces
      pen.moveTo(x, z);
      pen.lineTo(x + Math.sin(yaw) * radius * 2.1, z + Math.cos(yaw) * radius * 2.1);
      pen.strokeStyle = teams[seat.team];
      pen.lineWidth = 2;
      pen.stroke();
    } else {
      pen.strokeStyle = teams[seat.team];
      pen.stroke();
    }
    if (showNames) {
      pen.fillStyle = ink;
      pen.fillText(seat.hero, x, z - radius - 5);
    }
    pen.globalAlpha = 1;
  });

  // beside the map
  const scores = document.getElementById("scores");
  scores.replaceChildren(...track.teams.map((team, k) => {
    const fill = el("div", { class: "fill" });
    fill.style.width = `${Math.min(100, now.s[k])}%`;
    const holds = now.hill && now.hill[0] === k ? " · holds the hill" : "";
    return el("div", { class: `score team-${k}` },
      el("div", { class: "who" }, el("span", { text: team + holds }), el("span", { text: String(now.s[k]) })),
      el("div", { class: "bar" }, fill));
  }));
  document.querySelectorAll("#seats li").forEach((row, k) => {
    row.classList.toggle("dead", now.h[k * 5 + 3] !== 1);
    row.querySelector(".health span").style.width = `${Math.round(now.h[k * 5 + 4] * 100)}%`;
  });
  clock.textContent = `${minutes(now.t)} / ${minutes(track.seconds)}`;
  slider.value = String(Math.floor(frame));
}

function tick(time) {
  if (playing && track) {
    const perSecond = track.tick_rate / track.every;                    // frames in a second of the match
    frame += ((time - last) / 1000) * perSecond * Number(document.getElementById("speed").value);
    if (frame >= track.frames.length - 1) {
      frame = track.frames.length - 1;
      playing = false;
      playButton.textContent = "Play";
    }
    draw();
  }
  last = time;
  requestAnimationFrame(tick);
}

async function open(name) {
  if (!name) return;
  playing = false;
  playButton.textContent = "Play";
  playButton.disabled = slider.disabled = true;
  about.textContent = "Playing the match again…";
  try {
    track = await api(`/api/replay/${encodeURIComponent(runPick.value)}/${encodeURIComponent(name)}`);
  } catch (problem) {
    track = null;
    about.textContent = problem.message;
    return;
  }
  const result = track.winner ? `${track.winner} won` : "a draw";
  const scores = Object.entries(track.scores || {}).map(([team, score]) => `${team} ${score}`).join(", ");
  let text = `${track.note || name}. ${result} (${scores}), ${minutes(track.seconds)}.`;
  if (track.drifted !== null) text += ` Playback stopped matching the recording at tick ${track.drifted}, so what is drawn after that may be wrong.`;
  else if (!track.exact_build) text += " The build on this computer is not the exact one it was recorded with.";
  if (track.content_note) text += " " + track.content_note;
  about.textContent = text;
  document.getElementById("seats").replaceChildren(...track.seats.map((seat) => el("li",
    { class: `team-${seat.team}` + (seat.seat === track.follow ? " followed" : "") },
    el("span", { class: "swatch" }), el("span", { class: "hero", text: seat.hero }), el("span", { class: "health" }, el("span", {})))));
  slider.max = String(track.frames.length - 1);
  frame = 0;
  fit();
  playButton.disabled = slider.disabled = false;
  draw();
}

function listReplays() {
  const wanted = findBox.value.trim().toLowerCase();
  const matching = names.filter((name) => name.toLowerCase().includes(wanted)).slice(0, 400);
  fillSelect(replayPick, ["", ...matching], "", (name) => (name ? name.replace(/\.rep$/, "").replace(/_/g, " ") : "choose…"));
  document.getElementById("count").textContent = `${names.length} saved` + (matching.length < names.length ? `, showing ${matching.length}` : "");
}

async function loadReplays() {
  try {
    names = (await api(`/api/replays/${encodeURIComponent(runPick.value)}`)).replays;
    listReplays();
  } catch (problem) { say(problem.message, true); }
}

playButton.addEventListener("click", () => {
  if (!track) return;
  if (!playing && frame >= track.frames.length - 1) frame = 0;
  playing = !playing;
  playButton.textContent = playing ? "Pause" : "Play";
});
slider.addEventListener("input", () => { frame = Number(slider.value); draw(); });
document.getElementById("names").addEventListener("change", draw);
replayPick.addEventListener("change", () => open(replayPick.value));
findBox.addEventListener("input", listReplays);
runPick.addEventListener("change", () => { localStorage.setItem("run", runPick.value); loadReplays(); });
window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", draw);

(async () => {
  try {
    await loadRuns(runPick, localStorage.getItem("run"));
    await loadReplays();
  } catch (problem) { say(problem.message, true); }
  requestAnimationFrame(tick);
})();
