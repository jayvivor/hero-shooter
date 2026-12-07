// Shared by every page: talking to the manager, the message bar, and the pod's chip in the top bar.

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const reply = await fetch(path, options);
  let data = {};
  try { data = await reply.json(); } catch (problem) { /* not JSON: leave it empty */ }
  if (!reply.ok) throw new Error(data.error || `${path} answered ${reply.status}`);
  return data;
}

function say(text, bad) {
  const bar = document.getElementById("message");
  bar.textContent = text;
  bar.classList.toggle("bad", Boolean(bad));
  bar.hidden = !text;
}

function el(tag, attributes, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes || {})) {
    if (name === "class") node.className = value;
    else if (name === "text") node.textContent = value;
    else node.setAttribute(name, value);
  }
  for (const child of children) node.append(child);
  return node;
}

function fillSelect(select, values, chosen, label) {
  select.replaceChildren(...values.map((value) => {
    const option = el("option", { value, text: label ? label(value) : value });
    if (value === chosen) option.selected = true;
    return option;
  }));
}

async function refreshChip() {
  const chip = document.getElementById("pod-chip");
  try {
    const { status } = await api("/api/status");
    if (!status) { chip.textContent = "pod: no report"; chip.className = "chip"; return status; }
    chip.textContent = `${status.run || "nothing"}: ${status.state}`;
    chip.className = "chip " + (status.state || "");
    return status;
  } catch (problem) {
    chip.textContent = "pod: " + problem.message.slice(0, 40);
    chip.className = "chip failed";
    return null;
  }
}

// The runs in the bucket, into a page's run picker. Returns the one chosen.
async function loadRuns(select, remembered) {
  const { runs, current } = await api("/api/runs");
  const chosen = runs.includes(remembered) ? remembered : (runs.includes(current) ? current : runs[runs.length - 1]);
  fillSelect(select, runs, chosen);
  return chosen;
}

if (document.body.dataset.ownChip !== "yes") {
  refreshChip();
  setInterval(refreshChip, 15000);
}
