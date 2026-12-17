// Field calibration window. Draws and handles interaction only: the field
// points, the readings, the fit, its line and residuals all come from the API.
"use strict";

const form = document.getElementById("cal-settings");
const els = {
  mode: document.getElementById("mode"),
  fitLimit: document.getElementById("fit-limit"),
  connection: document.getElementById("connection"),
  centerNote: document.getElementById("center-note"),
  previewSummary: document.getElementById("preview-summary"),
  previewErrors: document.getElementById("preview-errors"),
  start: document.getElementById("start"),
  proceed: document.getElementById("continue"),
  stop: document.getElementById("stop"),
  instruction: document.getElementById("instruction"),
  runStatus: document.getElementById("run-status"),
  runErrors: document.getElementById("run-errors"),
  savedSelect: document.getElementById("saved-select"),
  result: document.getElementById("result"),
  done: document.getElementById("done"),
};

let run = null;       // latest CalibrationStatus (without points)
let points = [];      // every reading received for the current run
let pollTimer = null;
let savedCenters = [];

// ---------- helpers --------------------------------------------------------

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  } catch {
    els.connection.hidden = false;
    const error = new Error("Can't reach the app.");
    error.detail = error.message;
    throw error;
  }
  els.connection.hidden = true;
  const text = await response.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { /* not JSON */ }
  if (!response.ok) {
    const error = new Error(`HTTP ${response.status}`);
    error.status = response.status;
    error.detail = body?.detail ?? `HTTP ${response.status}: ${text.slice(0, 200)}`;
    throw error;
  }
  return body;
}

function describeError(err) {
  const detail = err?.detail;
  if (!detail) return [`Page error: ${err?.message ?? err}`];
  if (typeof detail === "string") return [detail];
  return detail.map((d) => (typeof d === "string" ? d : `${(d.loc || []).slice(1).join(".")}: ${d.msg}`));
}

function showList(list, items) {
  list.replaceChildren(...items.map((text) => {
    const li = document.createElement("li");
    li.textContent = text;
    return li;
  }));
}

function option(value, text) {
  const o = document.createElement("option");
  o.value = value;
  o.textContent = text;
  return o;
}

// ---------- form -----------------------------------------------------------

function applyModes() {
  for (const el of form.querySelectorAll("[data-show-when]")) {
    const [name, value] = el.dataset.showWhen.split("=");
    el.hidden = form.elements[name].value !== value;
  }
}

function fillForm(settings) {
  for (const [name, value] of Object.entries(settings)) {
    const input = form.elements[name];
    if (!input || name === "center_file") continue;
    if (input.type === "checkbox") input.checked = Boolean(value);
    else input.value = value ?? "";
  }
}

function readForm() {
  const settings = {};
  for (const input of form.elements) {
    if (!input.name) continue;
    if (input.closest("[data-show-when]")?.hidden) continue;  // the other mode's inputs
    if (input.type === "checkbox") settings[input.name] = input.checked;
    else if (input.type === "number") {
      settings[input.name] = input.value === "" ? null : Number(input.value);
    } else settings[input.name] = input.value;
  }
  return settings;
}

// Saved centre passes for the chosen supply; with none, measure a new one.
async function refreshSaved() {
  const supply = form.elements.magnet_supply.value;
  const saved = await api(`/api/calibration/saved?supply=${encodeURIComponent(supply)}`);
  savedCenters = saved.centers;
  const centerSelect = form.elements.center_file;
  const previous = centerSelect.value;
  centerSelect.replaceChildren(
    option("", savedCenters.length ? "Latest" : "(none saved)"),
    ...savedCenters.map((c) => option(
      c.file_name.split("/").pop(),
      `${new Date(c.measured_at).toLocaleString()}: ${c.points} points, ` +
        `${c.min_field_oe.toFixed(0)} to ${c.max_field_oe.toFixed(0)} Oe` +
        `${c.aux_output_inverted ? "" : ", not inverted"}`,
    )),
  );
  if ([...centerSelect.options].some((o) => o.value === previous)) centerSelect.value = previous;
  if (!savedCenters.length && form.elements.center_source.value === "load") {
    form.elements.center_source.value = "measure";
    els.centerNote.textContent = `No saved centre pass for the ${supply} supply yet, so one will be measured.`;
  } else {
    els.centerNote.textContent = "";
  }
  els.savedSelect.replaceChildren(
    option("", saved.calibrations.length ? "Choose…" : "(none saved)"),
    ...saved.calibrations.map((c) => option(
      c.file_name.split("/").pop(),
      `${new Date(c.created_at).toLocaleString()}: ×${c.gaussmeter_scale.toFixed(4)}, ` +
        `${c.gaussmeter_offset_oe.toFixed(2)} Oe`,
    )),
  );
  if (saved.unreadable.length) {
    showList(els.runErrors, [`Could not read: ${saved.unreadable.join(", ")}`]);
  }
  applyModes();
}

let previewTimer = null;
function schedulePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(updatePreview, 300);
}

async function updatePreview() {
  if (run && (run.state === "measuring" || run.state === "awaiting_probe")) return;
  try {
    const p = await api("/api/calibration/preview", { method: "POST", body: JSON.stringify(readForm()) });
    const fields = p.nominal_fields_oe;
    els.previewSummary.textContent = fields.length
      ? `${fields.length} fields, ${fields[0].toFixed(0)} to ${fields.at(-1).toFixed(0)} Oe` +
        `${p.center_file ? ` (from ${p.center_file.split("/").pop()})` : ""}; ` +
        `about ${(p.estimated_pass_seconds / 60).toFixed(1)} min per pass.`
      : "";
    showList(els.previewErrors, p.limit_errors);
  } catch (err) {
    els.previewSummary.textContent = "";
    showList(els.previewErrors, describeError(err));
  }
}

// ---------- plots ----------------------------------------------------------

function plotLayout(title, xTitle, yTitle) {
  const style = getComputedStyle(document.documentElement);
  return {
    title: { text: title, font: { size: 13 } },
    margin: { l: 65, r: 15, t: 30, b: 40 },
    paper_bgcolor: "rgba(0,0,0,0)",
    plot_bgcolor: "rgba(0,0,0,0)",
    font: { color: style.getPropertyValue("--text").trim() },
    legend: { orientation: "h", y: -0.2 },
    xaxis: { title: { text: xTitle }, gridcolor: "rgba(128,128,128,0.2)", zeroline: false },
    yaxis: { title: { text: yTitle }, gridcolor: "rgba(128,128,128,0.2)", zeroline: false },
  };
}

function colours() {
  const style = getComputedStyle(document.documentElement);
  return { centre: style.getPropertyValue("--accent").trim(), below: style.getPropertyValue("--warn").trim() };
}

// Probe readings against Aux Out, live during a run or from a result.
function drawFields(centre, below) {
  if (!window.Plotly) return;
  const c = colours();
  const trace = (pts, name, colour) => ({
    x: pts.map((p) => p.aux_voltage_v), y: pts.map((p) => p.field),
    name, mode: "lines+markers", marker: { size: 4, color: colour }, line: { color: colour, width: 1 },
  });
  Plotly.react("field-plot", [
    trace(centre, "Probe at the centre", c.centre),
    trace(below, "Probe below the sample", c.below),
  ], plotLayout("Probe field against Aux Out", "Aux Out (V)", "Probe field (Oe)"), { responsive: true, displaylogo: false });
}

// Centre against below, the fitted points, the others and the backend's line.
function drawFit(result) {
  if (!window.Plotly) return;
  const c = colours();
  const used = result ? result.points.filter((p) => p.used_in_fit) : [];
  const unused = result ? result.points.filter((p) => !p.used_in_fit) : [];
  const scatter = (pts, name, colour, symbol) => ({
    x: pts.map((p) => p.below_field_oe), y: pts.map((p) => p.center_field_oe),
    name, mode: "markers", marker: { size: 6, color: colour, symbol },
  });
  const traces = [
    scatter(used, `Fitted (|H| ≤ ${result?.fit_limit_oe ?? ""} Oe)`, c.centre, "circle"),
    scatter(unused, "Not fitted", c.below, "x"),
  ];
  if (result) {
    traces.push({
      x: result.fit_line_oe.map((p) => p[0]), y: result.fit_line_oe.map((p) => p[1]),
      name: "Fit", mode: "lines", line: { color: c.centre, width: 2 },
    });
  }
  Plotly.react("fit-plot", traces, plotLayout("Field at the sample against probe below", "Probe below (Oe)", "Probe at the centre (Oe)"), { responsive: true, displaylogo: false });
}

function drawLive() {
  const byPosition = (position) => points
    .filter((p) => p.position === position)
    .map((p) => ({ aux_voltage_v: p.aux_voltage_v, field: p.probe_field_oe }));
  drawFields(byPosition("center"), byPosition("below"));
}

function showResult(result) {
  if (!result) { els.result.replaceChildren(); drawFit(null); return; }
  const rows = [
    ["Supply", result.magnet_supply],
    ["Scale", result.gaussmeter_scale.toFixed(5)],
    ["Offset", `${result.gaussmeter_offset_oe.toFixed(3)} Oe`],
    ["R²", result.r_squared.toFixed(6)],
    ["Points fitted", `${result.points_used} of ${result.points.length} (|H| ≤ ${result.fit_limit_oe} Oe)`],
    ["Measured Oe/V", `${Math.abs(result.measured_field_per_volt_oe).toFixed(1)} (check only; .env is not changed)`],
    ["Saved as", result.file_name],
  ];
  els.result.replaceChildren(...rows.flatMap(([k, v]) => {
    const dt = document.createElement("dt");
    dt.textContent = k;
    const dd = document.createElement("dd");
    dd.textContent = v;
    return [dt, dd];
  }));
  drawFit(result);
}

// ---------- runs -----------------------------------------------------------

function applyStatus(status) {
  points.push(...status.points);
  run = { ...status, points: [] };
  const active = status.state === "measuring" || status.state === "awaiting_probe";
  els.start.disabled = active;
  els.proceed.disabled = status.state !== "awaiting_probe";
  els.stop.disabled = !active;
  els.instruction.hidden = !status.instruction;
  els.instruction.textContent = status.instruction ?? "";
  const stage = status.stage === "center" ? "centre pass" : "below pass";
  els.runStatus.textContent = {
    measuring: `Measuring the ${stage}: ${points.filter((p) => p.position === status.stage).length} fields so far.`,
    awaiting_probe: `Waiting for the probe (${stage}).`,
    finished: "Calibration finished and saved.",
    stopped: "Calibration stopped; the magnet is at 0 V.",
    failed: "Calibration failed; the magnet was ramped to 0 V.",
  }[status.state];
  showList(els.runErrors, [status.error, ...status.shutdown_errors].filter(Boolean));
  drawLive();
  if (status.state === "finished") {
    showResult(status.result);
    window.opener?.postMessage({ type: "fmr-calibration-saved" }, location.origin);
    refreshSaved().catch((err) => showList(els.runErrors, describeError(err)));
  }
}

async function poll() {
  clearTimeout(pollTimer);
  if (!run) return;
  try {
    applyStatus(await api(`/api/calibration/runs/${run.run_id}?since=${points.length}`));
  } catch (err) {
    showList(els.runErrors, describeError(err));
  }
  if (run && (run.state === "measuring" || run.state === "awaiting_probe")) pollTimer = setTimeout(poll, 500);
}

async function startRun() {
  showList(els.runErrors, []);
  try {
    const status = await api("/api/calibration/runs", { method: "POST", body: JSON.stringify(readForm()) });
    points = [];
    showResult(null);
    applyStatus(status);
    poll();
  } catch (err) {
    showList(els.runErrors, describeError(err));
  }
}

async function control(action) {
  if (!run) return;
  try {
    applyStatus(await api(`/api/calibration/runs/${run.run_id}/${action}`, { method: "POST" }));
    poll();
  } catch (err) {
    showList(els.runErrors, describeError(err));
  }
}

async function showSaved() {
  const name = els.savedSelect.value;
  if (!name) return;
  try {
    const result = await api(`/api/calibration/saved/${encodeURIComponent(name)}`);
    points = [];
    drawFields(
      result.points.map((p) => ({ aux_voltage_v: p.aux_voltage_v, field: p.center_field_oe })),
      result.points.map((p) => ({ aux_voltage_v: p.aux_voltage_v, field: p.below_field_oe })),
    );
    showResult(result);
  } catch (err) {
    showList(els.runErrors, describeError(err));
  }
}

// ---------- start-up -------------------------------------------------------

async function init() {
  const defaults = await api("/api/calibration/defaults");
  els.mode.textContent = `${defaults.instrument_mode} instruments`;
  els.fitLimit.textContent = String(defaults.fit_limit_oe);
  fillForm(defaults.settings);
  await refreshSaved();
  initSettingsSource(defaults, (settings) => {
    fillForm(settings);
    applyModes();
    refreshSaved().then(schedulePreview);
  });
  form.addEventListener("input", schedulePreview);
  form.elements.magnet_supply.addEventListener("input", () => refreshSaved().then(schedulePreview));
  form.elements.center_source.addEventListener("input", applyModes);
  form.addEventListener("submit", (event) => event.preventDefault());
  els.start.addEventListener("click", startRun);
  els.proceed.addEventListener("click", () => control("continue"));
  els.stop.addEventListener("click", () => control("stop"));
  els.savedSelect.addEventListener("change", showSaved);
  els.done.addEventListener("click", () => {
    window.opener?.postMessage({ type: "fmr-calibration-saved" }, location.origin);
    window.close();
  });
  drawLive();
  drawFit(null);
  updatePreview();
  try {
    const latest = await api("/api/calibration/runs/latest");
    applyStatus(latest);
    if (latest.state === "measuring" || latest.state === "awaiting_probe") poll();
  } catch {
    // No calibration has started since the app started.
  }
}

init().catch((err) => showList(els.runErrors, describeError(err)));
