// VNA page: draws and handles interaction. Every derived value (field plan,
// Aux Out voltages, limits, normalized traces, dB amplitudes, decimation)
// comes from the API.
"use strict";

const form = document.getElementById("settings");
const els = {
  mode: document.getElementById("mode"),
  instruments: document.getElementById("instruments"),
  identify: document.getElementById("identify"),
  connection: document.getElementById("connection"),
  addressWarning: document.getElementById("address-warning"),
  dataDir: document.getElementById("data-dir"),
  traceSelect: document.getElementById("trace-select"),
  sParamSelect: document.getElementById("s-param-select"),
  plotSelect: document.getElementById("plot-select"),
  start: document.getElementById("start"),
  stop: document.getElementById("stop"),
  runStatus: document.getElementById("run-status"),
  remanenceReadout: document.getElementById("remanence-readout"),
  runErrors: document.getElementById("run-errors"),
  previewErrors: document.getElementById("preview-errors"),
  previewWarnings: document.getElementById("preview-warnings"),
  supplyLimit: document.getElementById("supply-limit"),
  previewSummary: document.getElementById("preview-summary"),
  previewRows: document.querySelector("#preview-table tbody"),
};

const PLOT_POINTS = 2000;
let run = null;            // latest VnaRunStatus
let pollTimer = null;
let followLatest = true;
let drawnKey = null;       // "runId:index:sParam:plot" of the trace on screen

// ---------- form <-> JSON --------------------------------------------------

/** "23.1 Oe at the sample (probe 15.7 Oe)", from backend values. */
function remanenceText(sampleOe, probeOe) {
  const probe = probeOe === null || probeOe === undefined ? "" : ` (probe ${probeOe.toFixed(1)} Oe)`;
  return `${sampleOe.toFixed(1)} Oe at the sample${probe}`;
}

function flatten(obj, prefix = "") {
  const out = {};
  for (const [key, value] of Object.entries(obj)) {
    const name = prefix ? `${prefix}.${key}` : key;
    if (value && typeof value === "object" && !Array.isArray(value)) {
      Object.assign(out, flatten(value, name));
    } else {
      out[name] = value;
    }
  }
  return out;
}

function fillForm(settings) {
  const values = flatten(settings);
  for (const input of form.elements) {
    if (!input.name || !(input.name in values)) continue;
    const value = values[input.name];
    // A group of checkboxes sharing a name (data-list) holds a list.
    if (input.type === "checkbox" && "list" in input.dataset) input.checked = value.includes(input.value);
    else if (input.type === "checkbox") input.checked = Boolean(value);
    else input.value = value;
  }
}

function readForm() {
  const settings = {};
  for (const input of form.elements) {
    if (!input.name) continue;
    let value;
    if (input.type === "checkbox") value = input.checked;
    else if (input.type === "number") value = input.value === "" ? null : Number(input.value);
    else value = input.value;
    const path = input.name.split(".");
    let node = settings;
    for (const key of path.slice(0, -1)) node = node[key] ??= {};
    if ("list" in input.dataset) {
      // Checkbox group: the ticked values, in page order (the backend sorts them).
      node[path.at(-1)] ??= [];
      if (input.checked) node[path.at(-1)].push(input.value);
      continue;
    }
    node[path.at(-1)] = value;
  }
  return settings;
}

// ---------- API helpers ----------------------------------------------------

const NOT_RUNNING =
  "Can't reach the app. Is `make run` (or `make run-sim`) still running? " +
  "Start it again in Git Bash, then reload this page.";

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  } catch {
    els.connection.hidden = false;
    const error = new Error(NOT_RUNNING);
    error.detail = NOT_RUNNING;
    throw error;
  }
  els.connection.hidden = true;
  const text = await response.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { /* not JSON */ }
  if (!response.ok) {
    const error = new Error(`HTTP ${response.status}`);
    error.status = response.status;
    error.detail = body?.detail ??
      `HTTP ${response.status} ${response.statusText}: ${text.slice(0, 200) || "no details"}`;
    throw error;
  }
  return body;
}

function describeError(err) {
  const detail = err?.detail;
  if (!detail) return [`Page error: ${err?.message ?? err}`];
  if (typeof detail === "string") return [detail];
  if (detail.code === "confirm_nonlinear") return ["Run not started.", ...detail.warnings];
  return detail.map((d) =>
    typeof d === "string" ? d : `${(d.loc || []).slice(1).join(".")}: ${d.msg}`
  );
}

function showList(list, items) {
  list.replaceChildren(...items.map((text) => {
    const li = document.createElement("li");
    li.textContent = text;
    return li;
  }));
}

function cell(text) {
  const td = document.createElement("td");
  td.textContent = text;
  return td;
}

/** One line per S-parameter's file. */
function filesCell(fileNames) {
  const td = cell(Object.values(fileNames).join("\n"));
  td.style.whiteSpace = "pre-line";
  return td;
}

// ---------- magnet supply and the linear-field warning ---------------------

let magnet = null;  // limits.magnet from the defaults: per-supply Oe/V and max field (.env)

// Show the chosen supply's Oe/V and maximum field, both set in .env.
function showSupply() {
  if (!magnet) return;
  const supply = magnet[form.elements["calibration.magnet_supply"].value];
  form.elements["calibration.field_per_volt_oe"].value = supply.field_per_volt_oe;
  els.supplyLimit.textContent =
    `Max ${supply.max_field_oe} Oe. Warning above ${magnet.linear_field_limit_oe} Oe.`;
}

// True when the backend refused a start only because fields go above the
// linear limit, and the user chose "Continue anyway" in the dialog.
function confirmNonlinear(err) {
  if (err?.status !== 409 || err.detail?.code !== "confirm_nonlinear") return false;
  return window.confirm(
    `${err.detail.warnings.join("\n")}\n\nOK = continue anyway, Cancel = don't start.`
  );
}

// POST a run; if the backend asks for confirmation, ask the user, then retry.
async function postRun(path, settings) {
  const post = (body) => api(path, { method: "POST", body: JSON.stringify(body) });
  try {
    return await post(settings);
  } catch (err) {
    if (!confirmNonlinear(err)) throw err;
    return await post({ ...settings, confirm_nonlinear: true });
  }
}

// ---------- preview --------------------------------------------------------

let previewTimer = null;
function schedulePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(updatePreview, 300);
}

function showSummary(pairs) {
  els.previewSummary.replaceChildren(...pairs.flatMap(([term, value]) => {
    const dt = document.createElement("dt");
    dt.textContent = term;
    const dd = document.createElement("dd");
    dd.textContent = value;
    return [dt, dd];
  }));
}

async function updatePreview() {
  if (run?.state === "running") return;
  try {
    const preview = await api("/api/vna/preview", { method: "POST", body: JSON.stringify(readForm()) });
    showList(els.previewErrors, preview.limit_errors);
    showList(els.previewWarnings, preview.warnings);
    const sParams = readForm().sweep.s_parameters;
    showSummary([
      ["Fields", String(preview.steps.length)],
      ["S-parameters", `${sParams.join(", ")}${preview.reverse_sweep ? " (forward + reverse sweep)" : " (forward sweep)"}`],
      ["Background", `${preview.background_field_oe.toFixed(1)} Oe (${preview.background_aux_voltage_v} V)`],
      ["Settings file", preview.settings_file_name],
      ["Frequency step", `${(preview.frequency_step_hz / 1e6).toFixed(4)} MHz`],
      ["Sweep time ≥", `${preview.estimated_sweep_seconds.toFixed(1)} s`],
      ["Run time ≈", `${(preview.estimated_run_seconds / 60).toFixed(1)} min`],
    ]);
    els.previewRows.replaceChildren(...preview.steps.map((s) => {
      const tr = document.createElement("tr");
      tr.append(cell(s.index), cell(s.field_oe.toFixed(1)), cell("—"), cell(s.aux_voltage_v.toFixed(3)), cell("planned"), filesCell(s.file_names));
      return tr;
    }));
  } catch (err) {
    showList(els.previewErrors, describeError(err));
    showList(els.previewWarnings, []);
    showSummary([]);
    els.previewRows.replaceChildren();
  }
}

// ---------- run control ----------------------------------------------------

async function startRun() {
  showList(els.runErrors, []);
  try {
    const status = await postRun("/api/vna/runs", readForm());
    followLatest = true;
    drawnKey = null;
    applyStatus(status);
    poll();
  } catch (err) {
    showList(els.runErrors, describeError(err));
  }
}

async function stopRun() {
  if (!run) return;
  try {
    applyStatus(await api(`/api/vna/runs/${run.run_id}/stop`, { method: "POST" }));
  } catch (err) {
    showList(els.runErrors, describeError(err));
  }
}

async function poll() {
  clearTimeout(pollTimer);
  if (!run) return;
  try {
    applyStatus(await api(`/api/vna/runs/${run.run_id}`));
  } catch (err) {
    showList(els.runErrors, describeError(err));
    if (err.status === 404) {
      els.runStatus.textContent = "The app restarted; this run's status is gone. Saved files are kept.";
      run = null;
      setRunning(false);
      return;
    }
  }
  if (run?.state === "running") pollTimer = setTimeout(poll, 1000);
}

function setRunning(running) {
  els.start.disabled = running;
  els.stop.disabled = !running;
  for (const input of form.elements) if (input.name) input.disabled = running;
}

function applyStatus(status) {
  run = status;
  const running = status.state === "running";
  setRunning(running);
  const done = status.traces.filter((t) => t.state === "complete").length;
  els.runStatus.textContent =
    `Run ${status.state}: ${done} of ${status.traces.length} fields measured.` +
    (status.background_saved
      ? ` Latest background: H at sample ${status.background_sample_field_oe.toFixed(1)} Oe.`
      : " Background not yet measured.");
  els.remanenceReadout.textContent = status.remanence_oe === null
    ? ""
    : `Remanence at 0 V before the run: ${remanenceText(status.remanence_oe, status.remanence_probe_oe)}.` +
      (status.final_remanence_oe === null ? "" : ` After the run: ${status.final_remanence_oe.toFixed(1)} Oe.`);
  const problems = [];
  if (status.error) problems.push(status.error);
  problems.push(...status.shutdown_errors.map((e) => `Shutdown: ${e}`));
  showList(els.runErrors, problems);

  els.previewRows.replaceChildren(...status.traces.map((t) => {
    const tr = document.createElement("tr");
    if (t.index === status.current_index) tr.className = "current";
    const sampleOe = t.sample_field_oe === null ? "—" : t.sample_field_oe.toFixed(1);
    tr.append(cell(t.index), cell(t.field_oe.toFixed(1)), cell(sampleOe), cell(t.aux_voltage_v.toFixed(3)), cell(t.state), filesCell(t.file_names));
    return tr;
  }));

  const sParams = status.settings.sweep.s_parameters;
  const previousSParam = els.sParamSelect.value;
  els.sParamSelect.replaceChildren(...sParams.map((name) => {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    return option;
  }));
  els.sParamSelect.value = sParams.includes(previousSParam) ? previousSParam : sParams[0];

  const measured = status.traces.filter((t) => t.state === "complete");
  const previous = els.traceSelect.value;
  els.traceSelect.replaceChildren(...measured.map((t) => {
    const option = document.createElement("option");
    option.value = String(t.index);
    option.textContent = `${t.field_oe.toFixed(1)} Oe nominal (sample ${t.sample_field_oe.toFixed(1)} Oe)`;
    return option;
  }));
  if (measured.length) {
    els.traceSelect.value = followLatest || !previous ? String(measured.at(-1).index) : previous;
    draw();
  }
}

// ---------- plots ----------------------------------------------------------

async function draw() {
  if (!run || els.traceSelect.value === "") return;
  if (!window.Plotly) {
    els.runStatus.textContent += " (Plotly missing: run make vendor)";
    return;
  }
  const index = Number(els.traceSelect.value);
  const plot = els.plotSelect.value;
  const sParam = els.sParamSelect.value;
  const key = `${run.run_id}:${index}:${sParam}:${plot}`;
  if (key === drawnKey) return;
  let trace;
  try {
    const query = new URLSearchParams({ max_points: String(PLOT_POINTS), s_parameter: sParam });
    trace = await api(`/api/vna/runs/${run.run_id}/traces/${index}?${query}`);
  } catch (err) {
    showList(els.runErrors, describeError(err));
    return;
  }
  drawnKey = key;
  const style = getComputedStyle(document.documentElement);
  const color = style.getPropertyValue("--text").trim();
  const accent = style.getPropertyValue("--accent").trim();
  const danger = style.getPropertyValue("--danger").trim();
  const layout = (title, yTitle) => ({
    title: { text: title, font: { size: 13 } },
    margin: { l: 65, r: 15, t: 30, b: 40 },
    paper_bgcolor: "rgba(0,0,0,0)",
    plot_bgcolor: "rgba(0,0,0,0)",
    font: { color },
    legend: { orientation: "h", y: 1.12, x: 1, xanchor: "right" },
    xaxis: { title: { text: "f (GHz)" }, gridcolor: "rgba(128,128,128,0.2)" },
    yaxis: { title: { text: yTitle }, gridcolor: "rgba(128,128,128,0.2)" },
  });
  const line = (y, name, lineColor) => ({
    x: trace.frequency_ghz, y, name, mode: "lines", line: { color: lineColor, width: 1 },
  });
  const config = { responsive: true, displaylogo: false };
  const s = trace.s_parameter;
  const ratio = `${s}/${s}_bg`;
  const title = `${s} · ${trace.field_oe.toFixed(1)} Oe · ${trace.frequency_ghz.length} of ${trace.total_points} points shown`;
  if (plot === "difference") {
    // Computed by the backend: this field's normalized trace / the previous field's.
    const y = trace.difference_db ?? [];
    const note = trace.difference_db ? "" : " · first field: no previous field to compare";
    Plotly.react("amplitude-plot", [line(y, "|N_i/N_(i-1)|", accent)], layout(`Field difference · ${title}${note}`, "Difference (dB)"), config);
  } else {
    Plotly.react("amplitude-plot", [line(trace.amplitude_db, `|${ratio}|`, accent)], layout(`Normalized amplitude · ${title}`, "Amplitude (dB)"), config);
  }
  // Separate plots: the imaginary part moves by ~1e-3 while the real part sits
  // near 1, so on a shared axis the imaginary part looks flat.
  Plotly.react("imag-plot", [line(trace.imag, `Im(${ratio})`, accent)], layout(`Imaginary part of ${ratio}`, `Im(${ratio})`), config);
  Plotly.react("real-plot", [line(trace.real, `Re(${ratio})`, danger)], layout(`Real part of ${ratio}`, `Re(${ratio})`), config);
}

// ---------- instruments ----------------------------------------------------

async function identify() {
  els.instruments.textContent = "Identifying…";
  try {
    const info = await api("/api/vna/instruments");
    els.instruments.textContent = info.instruments
      .map((i) => `${i.role} @ ${i.address}: ${i.identity ?? i.error ?? "unknown"}`)
      .join(" · ");
  } catch (err) {
    els.instruments.textContent = describeError(err).join(" ");
  }
}

// ---------- start-up -------------------------------------------------------

// The last run's scale and offset, offered by the calibration picker.
function lastRunCalibration(defaults) {
  if (defaults.settings_source !== "last_run") return null;
  const cal = defaults.settings.calibration;
  return { supply: cal.magnet_supply, scale: cal.gaussmeter_scale, offset: cal.gaussmeter_offset_oe };
}

// Back to "Latest calibration" (or the typed values when there is none).
function resetCalibrationPicker() {
  const select = document.getElementById("cal-source");
  select.value = "latest";
  select.dispatchEvent(new Event("change"));
}

async function init() {
  const defaults = await api("/api/vna/defaults");
  els.mode.textContent = `${defaults.instrument_mode} instruments`;
  els.dataDir.textContent = defaults.data_dir;
  els.addressWarning.hidden = !(defaults.instrument_mode === "hardware" && !defaults.vna_address_configured);
  magnet = defaults.limits.magnet;
  fillForm(defaults.settings);
  showSupply();
  await initCalibrationPicker(form, schedulePreview, lastRunCalibration(defaults));
  initSettingsSource(defaults, (settings) => {
    fillForm(settings);
    showSupply();
    resetCalibrationPicker();
  });
  form.elements["calibration.magnet_supply"].addEventListener("input", showSupply);
  form.addEventListener("input", schedulePreview);
  form.addEventListener("submit", (event) => event.preventDefault());
  els.start.addEventListener("click", startRun);
  els.stop.addEventListener("click", stopRun);
  els.identify.addEventListener("click", identify);
  els.traceSelect.addEventListener("change", () => { followLatest = false; draw(); });
  els.plotSelect.addEventListener("change", draw);
  els.sParamSelect.addEventListener("change", draw);
  updatePreview();
  try {
    const latest = await api("/api/vna/runs/latest");
    applyStatus(latest);
    if (latest.state === "running") poll();
  } catch {
    // No VNA run has started yet; nothing to restore.
  }
}

init().catch((err) => showList(els.runErrors, describeError(err)));
