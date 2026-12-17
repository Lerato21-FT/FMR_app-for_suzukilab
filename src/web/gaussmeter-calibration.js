// Shared by the lock-in and VNA pages: choose where the gaussmeter scale and
// offset come from, and open the field calibration window. Calibrations are
// computed and saved by the backend, one list per magnet supply; this script
// only copies the chosen one's values into the form.
"use strict";

/**
 * Set up the "H read scale/offset from" picker.
 *
 * It starts on the latest calibration for the chosen supply; when there is
 * none, on the last run's values (if the page started from the last run);
 * otherwise on the values typed in the form.
 * @param {HTMLFormElement} form  the page's settings form
 * @param {() => void} onChange   called after the scale or offset changes
 * @param {{supply: string, scale: number, offset: number} | null} lastRun
 *   the last run's supply, scale and offset, or null
 */
function initCalibrationPicker(form, onChange, lastRun = null) {
  const select = document.getElementById("cal-source");
  const info = document.getElementById("cal-info");
  const scale = form.elements["calibration.gaussmeter_scale"];
  const offset = form.elements["calibration.gaussmeter_offset_oe"];
  const supply = form.elements["calibration.magnet_supply"];
  let saved = [];  // this supply's calibrations, newest first (backend order)
  let first = true;  // the first refresh picks the starting choice

  const describe = (c) =>
    `${new Date(c.created_at).toLocaleString()}: ×${c.gaussmeter_scale.toFixed(4)}, ` +
    `${c.gaussmeter_offset_oe >= 0 ? "+" : ""}${c.gaussmeter_offset_oe.toFixed(2)} Oe, ` +
    `R² ${c.r_squared.toFixed(5)}`;

  function option(value, text) {
    const o = document.createElement("option");
    o.value = value;
    o.textContent = text;
    return o;
  }

  function apply() {
    const choice = select.value;
    if (choice === "last" && lastRun) {
      scale.readOnly = true;
      offset.readOnly = true;
      scale.value = lastRun.scale;
      offset.value = lastRun.offset;
      info.textContent = "The values the last run used.";
      onChange();
      return;
    }
    const chosen = choice === "latest" ? saved[0] : saved.find((c) => c.file_name === choice);
    const manual = choice === "entered" || !chosen;
    scale.readOnly = !manual;
    offset.readOnly = !manual;
    if (choice === "entered") {
      info.textContent = "Using the values typed below.";
    } else if (!chosen) {
      info.textContent = `No calibration for the ${supply.value} supply yet; using the values below.`;
    } else {
      scale.value = chosen.gaussmeter_scale;
      offset.value = chosen.gaussmeter_offset_oe;
      info.textContent = `${choice === "latest" ? "Latest, " : ""}${describe(chosen)}`;
    }
    onChange();
  }

  async function refresh() {
    try {
      const response = await fetch(`/api/calibration/saved?supply=${encodeURIComponent(supply.value)}`);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      saved = (await response.json()).calibrations;
    } catch (err) {
      saved = [];
      info.textContent = `Could not load saved calibrations (${err.message}).`;
    }
    const hasLast = Boolean(lastRun) && lastRun.supply === supply.value;
    let previous = select.value || "latest";
    if (first) previous = saved.length ? "latest" : hasLast ? "last" : "entered";
    first = false;
    const lastText = hasLast
      ? `Last run: ×${Number(lastRun.scale).toFixed(4)}, ` +
        `${lastRun.offset >= 0 ? "+" : ""}${Number(lastRun.offset).toFixed(2)} Oe`
      : "";
    select.replaceChildren(
      option("latest", `Latest ${supply.value}-supply calibration`),
      ...(hasLast ? [option("last", lastText)] : []),
      option("entered", "Values typed below"),
      ...saved.map((c) => option(c.file_name, describe(c))),
    );
    select.value = [...select.options].some((o) => o.value === previous) ? previous : "latest";
    apply();
  }

  select.addEventListener("change", apply);
  supply.addEventListener("input", refresh);
  // A calibration may have finished in the pop-up window: look again.
  window.addEventListener("focus", refresh);
  window.addEventListener("message", (event) => {
    if (event.origin === location.origin && event.data?.type === "fmr-calibration-saved") refresh();
  });
  document.getElementById("open-calibration").addEventListener("click", () => {
    window.open("calibration.html", "fmr-calibration", "width=1100,height=800");
  });
  return refresh();
}

/**
 * Say where a page's starting settings came from, and wire its Reset button.
 * @param {object} defaults  the page's defaults response
 * @param {(settings: object) => void} reset  refills the form from settings
 */
function initSettingsSource(defaults, reset) {
  const text = document.getElementById("settings-source");
  text.textContent = defaults.settings_note ||
    (defaults.settings_source === "last_run"
      ? "Starting from the settings of the last run."
      : "Starting from the built-in default settings.");
  document.getElementById("reset-settings").addEventListener("click", () => {
    reset(defaults.built_in_settings);
    text.textContent = "Built-in default settings (remembered once a run starts).";
  });
}
