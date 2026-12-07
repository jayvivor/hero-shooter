// The Runs page: what the pod is doing, and starting, editing and stopping runs.

const runPick = document.getElementById("run");
const newRun = document.getElementById("new-run");
const copyFrom = document.getElementById("copy-from");
const codeBox = document.getElementById("code");
const settingsBox = document.getElementById("settings");
const origin = document.getElementById("settings-origin");

function fact(name, value) {
  return el("div", {}, el("dt", { text: name }), el("dd", { text: value === null || value === undefined || value === "" ? "–" : String(value) }));
}

async function showStatus() {
  let data;
  try { data = await api("/api/status"); } catch (problem) { say(problem.message, true); return; }
  const { status, desired } = data;
  const facts = document.getElementById("status");
  const note = document.getElementById("status-note");
  const log = document.getElementById("status-log");
  const asked = desired ? `${desired.run} ${desired.state}, code ${desired.code || "image"}` : "nothing yet; the pod does what its environment says";
  if (!status) {
    facts.replaceChildren(fact("Asked for", asked), fact("Pod", "has not reported: it may be off, still starting, or on an older image"));
    note.hidden = log.hidden = true;
    return;
  }
  const behind = desired && status.stamp !== desired.stamp;
  facts.replaceChildren(
    fact("Asked for", asked),
    fact("Run", status.run),
    fact("State", status.state + (behind ? " (has not acted on the latest request yet)" : "")),
    fact("Since", status.since),
    fact("Code", (status.code || "") + (status.commit ? ` (${status.commit.slice(0, 12)})` : "")),
    fact("Workers", status.workers),
    fact("Last copied to the bucket", status.last_sync || "not yet"),
    fact("Reported", status.time),
  );
  note.textContent = status.note || "";
  note.hidden = !status.note;
  log.textContent = (status.log || []).join("\n");
  log.hidden = !(status.log || []).length;
  if (!log.matches(":hover")) log.scrollTop = log.scrollHeight;
}

async function loadSettings(run) {
  try {
    const got = await api(`/api/settings/${encodeURIComponent(run)}`);
    settingsBox.value = got.text;
    origin.textContent = `Settings of ${run}, from ${got.origin}. Build paths are relative to the project folder.`;
  } catch (problem) {
    settingsBox.value = "";
    origin.textContent = problem.message;
  }
}

async function loadCopySources(runs) {
  let local = [];
  try { local = (await api("/api/local-settings")).files; } catch (problem) { /* none to offer */ }
  const options = [el("option", { value: "", text: "choose…" })];
  if (local.length) {
    const group = el("optgroup", { label: "A file on this computer" });
    for (const file of local) group.append(el("option", { value: "file:" + file, text: file }));
    options.push(group);
  }
  if (runs.length) {
    const group = el("optgroup", { label: "Another run" });
    for (const run of runs) group.append(el("option", { value: "run:" + run, text: run }));
    options.push(group);
  }
  copyFrom.replaceChildren(...options);
}

async function act(path, question, done) {
  if (question && !window.confirm(question)) return;
  try {
    await api(path, {});
    say(done);
    setTimeout(showStatus, 1500);
  } catch (problem) { say(problem.message, true); }
}

runPick.addEventListener("change", () => { newRun.value = ""; loadSettings(runPick.value); });

copyFrom.addEventListener("change", async () => {
  const [kind, name] = [copyFrom.value.slice(0, copyFrom.value.indexOf(":")), copyFrom.value.slice(copyFrom.value.indexOf(":") + 1)];
  if (!name) return;
  try {
    const got = kind === "file"
      ? await api(`/api/local-settings/${name}?code=${encodeURIComponent(codeBox.value || "image")}`)
      : await api(`/api/settings/${encodeURIComponent(name)}`);
    settingsBox.value = got.text;
    origin.textContent = `Copied from ${name}. Nothing is saved until you start the run.`;
  } catch (problem) { say(problem.message, true); }
});

document.getElementById("start").addEventListener("click", async () => {
  const run = (newRun.value.trim() || runPick.value || "").trim();
  if (!run) { say("Choose a run or name a new one.", true); return; }
  if (!settingsBox.value.trim()) { say("The settings are empty.", true); return; }
  try {
    const got = await api("/api/start", { run, settings: settingsBox.value, code: codeBox.value.trim() || "image" });
    say(`Asked the pod to run ${run}.` + (got.note ? " Note: " + got.note : ""));
    newRun.value = "";
    await loadRuns(runPick, run);
    setTimeout(showStatus, 1500);
  } catch (problem) { say(problem.message, true); }
});

document.getElementById("sync").addEventListener("click", () => act("/api/sync", null, "Asked the pod to copy the run to the bucket now."));
document.getElementById("restart").addEventListener("click", () => act("/api/restart", "Save and restart the run?", "Asked the pod to restart the run."));
document.getElementById("stop").addEventListener("click", () => act("/api/stop", "Stop the run? The pod stays on (and billed).", "Asked the pod to stop the run."));
document.getElementById("off").addEventListener("click", () => act("/api/off", "Stop the run and turn the pod off?", "Asked the pod to save, copy the run and turn itself off."));
document.getElementById("pod-on").addEventListener("click", () => act("/api/pod/on", null, "Asked RunPod to turn the pod on. It resumes what was last asked once it is up."));
document.getElementById("pod-off").addEventListener("click", () => act("/api/pod/off", "Stop the pod at once? A run that is going will not get to save first.", "Asked RunPod to stop the pod."));

(async () => {
  showStatus();
  setInterval(showStatus, 5000);
  try {
    const chosen = await loadRuns(runPick);
    const desired = (await api("/api/status")).desired;
    if (desired && desired.code) codeBox.value = desired.code;
    await loadCopySources([...runPick.options].map((o) => o.value));
    if (chosen) await loadSettings(chosen);
  } catch (problem) { say(problem.message, true); }
})();
