// Shared by the lock-in and VNA pages: choose where the gaussmeter scale and
// offset come from, and open the field calibration window. Calibrations are
// computed and saved by the backend, one list per magnet supply; this script
// only copies the chosen one's values into the form.
"use strict";

/**
 * Set up the "H read scale/offset from" picker.
 * @param {HTMLFormElement} form  the page's settings form
 * @param {() => void} onChange   called after the scale or offset changes
 */
function initCalibrationPicker(form, onChange) {
  const select = document.getElementById("cal-source");
  const info = document.getElementById("cal-info");
  const scale = form.elements["calibration.gaussmeter_scale"];
  const offset = form.elements["calibration.gaussmeter_offset_oe"];
  const supply = form.elements["calibration.magnet_supply"];
  let saved = [];  // this supply's calibrations, newest first (backend order)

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
    const previous = select.value || "latest";
    select.replaceChildren(
      option("latest", `Latest ${supply.value}-supply calibration`),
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
