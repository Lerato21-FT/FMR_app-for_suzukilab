# Architecture

How this project is put together, and why. For a new project this is the
specification to build from; afterwards it is kept true as the project
changes. The rules that apply to every task are in AGENTS.md.

## Stack

- Backend: Python 3.14 (base image `python:3.14.0-slim-bookworm`)
  and FastAPI, with typed request and response models; `/docs` is the
  contract.
- Frontend: static HTML and JavaScript, with no build step for our own code.
  Plotly is vendored into the image for the scientific plots; no browser CDN
  is used.
- The app runs in one development container, as the host user; browser
  validation uses a separate test container.

## Layout

```text

src/app/             the backend: api.py (routes only), pipeline.py, models.py
                     dataset_store.py manages validated, temporary uploads
src/web/             the page: index.html, app.js, styles.css
tests/               pytest
docs/                decisions worth remembering, one short file each
notes/               daily implementation records, named YYYY-MM-DD.md
artifacts/           gitignored browser screenshots and exported plots
.cache/buildx/       gitignored Docker builder metadata kept inside the repo
data/                for future datasets: raw/ is never modified,
                     processed/ is gitignored
Makefile  README.md  ARCHITECTURE.md  AGENTS.md  CLAUDE.md
.gitignore .dockerignore .env.example
```

## Backend

- One pipeline per API endpoint, each with one entry-point function in
  `pipeline.py`. The API calls it; tests may call any function.
- `api.py` holds routes only. It also serves our page from `src/web/` and the
  frontend libraries under `/vendor/`.
- `dataset_store.py` stages CSV uploads under the container's `/tmp`, validates
  every CSV and fit setting before activating it, and serializes reads against
  replacement. Geometry and fit initialization are activated atomically with
  the files and retained for later API calls and page reloads. Uploads are
  limited to 100 MB and 1000 files.
- Upload validation uses `validate_dataset`: frequency metadata must be positive
  and finite, with at least eight finite numeric field/signal rows per CSV.
  Resonance extraction and aggregate fit success do not gate activation.
- `pipeline.py` owns CSV parsing, resonance extraction, and both scientific
  fits. The frontend receives complete data and fit curves from the API.
- Analysis accepts request-scoped `excluded_measurement_ids`, validated for
  length, uniqueness and membership in the active dataset. Both aggregate
  fits use the same included subset; damping uses its refitted g factor.
  Responses retain every resonance point with an `excluded` flag and report
  `included_measurement_count`. Failed per-sweep extractions retain their IDs
  and `extraction_error`, with null extracted values. They must be explicitly
  excluded before fitting the remaining measurements.
- A valid analysis returns all measurements even when scientific fitting is
  unavailable: both aggregate fits are null and `fit_error` explains why.
  This includes fewer than four included sweeps, negative fitted resonances
  unsupported by the perpendicular model, and nonphysical linewidth fits.
  Invalid settings, CSVs, and exclusion IDs remain HTTP 422 errors.
- `analyze_trace` returns raw samples independently of resonance fit success;
  a failed fit has null parameters, an empty curve, and `extraction_error`.
  Signed field coordinates are preserved throughout; no absolute-field
  conversion or implicit branch selection is performed.
- Analysis selects the aligned-axis in-plane Kittel model or the saturated
  perpendicular model `f = (g μB/h)(Bres − Beff,⊥)`, using the convention
  `Beff,⊥ = μ0 Ms − μ0 H2⊥`. Perpendicular defaults are −0.4 T and 10 Oe
  peak-to-peak linewidth; these initialize fits, not fixed results.
  The perpendicular model returns no four-fold term (`null` in the API).

## Acquisition page

`src/web/` is one page that fills the window as four quadrants, modelled
on the LabVIEW front panel (`Labview_fmr/`). A single `<form>` spans all
four, so every named input is part of `RunSettings`.

| Quadrant | Contents |
|---|---|
| Top left: Data | Signal X and phase θ against H, with a sweep selector |
| Top right: instrument setup | Tabs named as in the VI: **H field setup** (ramp, waits, H conversion, H read scale/offset, invert Vaux, Kittel g and Meff), **A83640B** (RF power), **SR830** (reference, time constant, sensitivity, reserve, input, coupling, ground, line filters, auto-phase, modulation field and coil constant), **Stepper Motor** (placeholder until Q4 and task 6) |
| Bottom left: measurement list | Frequencies (`frequency_mode`: a comma, space or newline separated list, or start/stop/step), orientation, angle (file name only), field window (`field_mode`: range around the Kittel guess, or start/stop fields) and step, save folder and file prefix. Inputs of the mode not chosen are hidden and not sent |
| Bottom right: run | Measure / Skip / Stop All, run status and errors, the backend preview as a table (Hres, sweep, points and file path per frequency) |

Below 900 px the quadrants stack and the page scrolls. The save folder is a
relative name (`RunSettings.save_folder`, up to four `/`-separated parts).
The API rejects `..`, absolute paths, drive letters, backslashes and Windows
device names. `SweepStore` also refuses any path that resolves outside
the data directory, so measurement data stays inside the repository.
`GET /api/settings/defaults` reports that data directory for the page to show.
The Run quadrant ends with a link to the separate analysis app
(`FMR_ANALYSIS_URL`, default `http://127.0.0.1:8765`), opened in a new tab.
`config.resolve_analysis_url` accepts only `http`/`https` on `127.0.0.1` or
`localhost`, and the defaults endpoint sends the address to the page. The
acquisition app never contacts the analysis app itself.
`src/app/sr830_tables.py` holds the SR830 time-constant (OFLT) and
sensitivity (SENS) tables. The defaults endpoint sends them with labels, and
the page shows them as dropdowns. `check_limits` refuses a wait per step
shorter than 3 time constants, and the preview reports that minimum.

`LockInSettings` also carries the reserve, input source, coupling, ground,
line filters and auto-phase, each a `Literal` (so no free text reaches the
SR830), defaulting to what the LabVIEW VI used. The VI relied on the NI
driver's reset and defaults; the app never sends `*RST` (it zeroes Aux Out),
so `SR830.configure` sends every setting explicitly (`ISRC`, `ICPL`, `IGND`,
`ILIN`, `OFSL 1`, `SYNC 0`, and `RMOD` for a fixed reserve). Auto Reserve
(`ARSV`) and auto-phase (`APHS`) need the modulation on, so the runner calls
them once per run, in the first sweep after RF and the modulation turn on
and 10 time constants of settling; the driver polls serial-poll bit 1
(`*STB? 1`) until each has finished, with a timeout of 10 s plus 100 time
constants. Tests: `tests/2026-12-17/test_lockin_input_settings.py`.
The page and `/vendor/` files are served with `Cache-Control: no-cache`, so a
browser never runs an old `app.js` or `styles.css` against a new `index.html`.
`tests/2026-11-11/test_page_layout.py` checks the quadrants, the tab names, and
that every run setting and every element the script uses exists. The page has
not been checked in a real browser yet (task 5, `make browser`).

## Magnet supply and field limits

Both modes drive the same Kepco supply (one, or two together) from SR830 Aux
Out. `MagnetConfig` (`models.py`), built from `.env` by `config.py`, holds
each supply's Oe/V and maximum field (single 996.3 Oe/V, 9741 Oe; double
1984.4 Oe/V, 15905 Oe) and the linear field limit (5000 Oe). `Limits` and
`VnaLimits` both carry it, with one `max_aux_voltage_v` (10 V).

Each run's calibration names its `magnet_supply`. `magnet.resolve_supply`
copies that supply's Oe/V into the settings and re-validates them; a client
that sends a different `field_per_volt_oe` gets 422. Preview and
`start` both resolve first, so planning, limit checks and saved file names
all use the `.env` conversion. `check_vna_limits` refuses any VNA field
above the chosen supply's maximum. Lock-in sweeps are cut instead:
`sweep_plan.plan_sweeps(settings, limits)` rounds each end to 1 mV and clamps
it to `reachable_aux_v` (the stricter of the Aux Out limit and the supply's
maximum field, rounded down to a whole mV), records `requested_*_field_oe` and
`cut` on the `SweepPlan`, and returns warnings for cut sweeps and for
resonance guesses out of reach. A sweep wholly beyond the limit is an error.
`check_limits` keeps its field and voltage checks as a second line of
defence. The window comes from `field_mode` (`centered`: `Hres ± range/2`,
from the top down; `start_stop`: `field_start_oe` to `field_stop_oe`, as
entered). With `frequency_mode = "range"`, `RunSettings` fills
`frequencies_ghz` from start/stop/step when it is validated
(`models.expand_frequency_range`, rounded to 1 kHz, at most 200), so the
run, the file names and the preview all use one list. Fields above the
linear limit are allowed but produce `warnings` in the preview, and `start`
raises `NonlinearConfirmationError` (HTTP 409, `detail.code =
"confirm_nonlinear"`) unless `confirm_nonlinear` is true. Cut and
out-of-reach warnings appear in the same preview list but need no
confirmation. The pages answer
that 409 with a confirm dialog and resend. Tests: `tests/2026-12-10/`.

## Field calibration

`calibration.html` (opened as a pop-up by **Field calibration…** on both
pages) runs a two-pass Hall-probe calibration. One probe is moved between
the sample position and its measurement position below it.

| Module | Role |
|---|---|
| `calibration_models.py` | `FieldCalibrationSettings` (supply, inversion, field start/stop/step, waits, `center_source` = `load`/`measure`, `center_file`), `FieldPass`, `FieldCalibration` (scale, offset, R², points used, `measured_field_per_volt_oe`, `fit_line_oe`, paired points with residuals), status, preview and summaries |
| `field_fit.py` | `fit_line` (least squares written out, no dependency) and `fit_calibration`: pairs passes by Aux Out voltage, fits `centre = scale × below + offset` over \|centre\| ≤ `linear_field_limit_oe` |
| `calibration_run.py` | `plan_voltages` (limits checked, the default stop at the supply's maximum is rounded down to stay inside), `CalibrationRunner` (claims the shared `RunGuard` as "calibration" for the whole run, waits for Continue before each pass with the magnet at 0 V, saturates at the largest field, steps, reads, ramps to 0 V, saves, fits; modulation off; ramps to 0 V on every exit) |
| `calibration_storage.py` | `CalibrationStore` (a `SweepStore`, so the same no-overwrite and inside-the-folder rules) under `<FMR_DATA_DIR>/calibrations/`; lists per supply, newest first; unreadable files are logged and reported |
| `calibration_api.py` | `/api/calibration/...`: defaults, preview, saved (per supply), saved/{name}, latest?supply=, runs (start, status, continue, stop) |
| `instruments` | `FieldLab` (SR830 and Lake Shore only; `open_hardware_field_lab`), so a calibration works without the RF source or VNA. In simulation `simulated_field_lab` moves the probe (`probe_position`): at the centre it reads the true field, below it the 1.544 × raw − 11.956 Oe relation, bending above 5000 Oe |
| `web/gaussmeter-calibration.js` | Shared by `index.html` and `vna.html`: the *H read scale/offset from* picker (latest for the page's supply, any saved one, or typed values; read-only unless typed) and the pop-up button. It refreshes on focus and on the pop-up's `postMessage` |

Tests: `tests/2026-12-10/test_field_calibration.py`.

**One connection per instrument.** In hardware mode `create_app` builds one
`instruments.hardware.HardwareSessions` pool. `open_hardware_lab`,
`open_hardware_vna_lab` and `open_hardware_field_lab` all take their sessions
from it, so the SR830 and the Lake Shore (a serial port, which Windows may
refuse to open twice) are opened once and shared by the lock-in, VNA and
calibration sets. Each set's `close()` leaves them open. The pool closes
everything when the app shuts down (FastAPI lifespan). A failed open keeps
the sessions already made, and a session that fails to configure is closed
and not kept. Sharing is safe because the run guard allows one run at a
time, and the drivers keep no state that a run depends on (the SR830 only
remembers the last time constant, for its auto-function timeout). `make
hardware-check` runs in its own process with a private pool, which it closes.
Tests: `tests/2026-12-10/test_shared_connections.py`.

## Remembered settings

`last_settings.py` keeps the settings of the last started lock-in run, VNA
run and field calibration, one JSON file each (`last-lockin.json`,
`last-vna.json`, `last-calibration.json`) in
`FMR_STATE_DIR/<instrument mode>/`. `config.resolve_state_dir` accepts only a
folder inside the repository; empty (the default, so tests and `make verify`)
turns remembering off. `make run` and `make run-sim` set `.state`
(gitignored).

- The run-start endpoints save the validated settings after the runner has
  accepted them, so refused runs are never kept, and with
  `confirm_nonlinear` false. The write is atomic (temporary file, then
  `os.replace`); a failure is logged and does not affect the started run.
- The defaults endpoints (`/api/settings/defaults`, `/api/vna/defaults`,
  `/api/calibration/defaults`) return the remembered settings as `settings`
  with `settings_source` (`last_run` or `defaults`), a `settings_note` when a
  file could not be used, and `built_in_settings` for the Reset button.
  A file is validated with the same Pydantic model on every load; one that no
  longer fits falls back to the built-in defaults. The supply's Oe/V is
  replaced with the `.env` value on load.
- `gaussmeter-calibration.js` adds a **Last run** choice to the scale/offset
  picker and starts on it only when the supply has no calibration yet;
  `initSettingsSource` shows the source line and wires Reset on all three
  pages.

Tests: `tests/2026-12-17/test_last_settings.py`.

## VNA mode

A second acquisition mode for frequency-swept FMR with a Rohde & Schwarz VNA,
replacing `Sequences/Lerato/FMR_VNA old magnet/`. It lives in the same app
and `.venv`, so it shares the dependencies, the SR830 driver, `AuxOutMagnet`
ramping, the save-folder rules and `make verify`.

| Module | Role |
|---|---|
| `run_guard.py` | `RunGuard`: one owner ("lock-in" or "VNA") at a time. `create_app` builds one guard and gives it to both runners, because both modes drive the same Kepco supply through the SR830 Aux Out |
| `vna_models.py` | `VnaRunSettings` (sweep incl. `averages`, fields, `background_mode` = `each_field` (default) or `once`, waits, ramp, `VnaCalibration`, save folder), `VnaLimits` (incl. `max_averages`), preview, status and trace models (`VnaTrace.difference_db`). `sweep.s_parameters` is a list of `Literal`s (S21, S11, S12, S22; no repeats, stored forward first; `needs_reverse_sweep`, `sweep_passes`), so no free text reaches SCPI; field steps and trace summaries carry `file_names` / `background_file_names` per S-parameter, with `file_name` / `background_file_name` the first one's |
| `vna_processing.py` | Field ↔ Aux Out (1 mV rounding), the gaussmeter calibration (`gaussmeter_field_oe`), the field plan (each step names its background file), `check_vna_limits`, the frequency axis, `normalize` (S / S_background), `amplitude_db`, `field_difference_db` (20 log10 \|N_i / N_(i−1)\|), decimation and the preview (counts backgrounds and averages) |
| `vna_measurement.py` | `VnaRunner`: saves `<prefix>-settings.json`, then per field (default) a fresh background followed by the field's sweep, or one background first; reads the Lake Shore once before every sweep (a failed reading fails the run before sweeping); one capture per sweep returns every ticked S-parameter, and each is normalized by its own background, differenced against its own previous field and saved in its own file as it goes, named with the field at the sample; `_safe_shutdown` (device clear, VNA output off and read back, continuous sweeping off so the VNA is idle, ramp to 0) runs on every exit; then the guard is released |
| `vna_storage.py` | `VnaTraceStore` (a `SweepStore` subclass, so the same outside-the-directory refusal and no-overwrite rules) writes CSVs and the settings JSON under `FMR_DATA_DIR`, the base folder shared with lock-in runs; names carry the S-parameter right after the field (`-+0738.0Oe-S21-`, `-003-background-S21-`), the field at the sample (`sample+0741.2Oe`), `calibration_tag()` (Oe/V, gaussmeter scale and offset) and `sweep_tag()` (power, IF bandwidth, averages, points); planned names show `sample?Oe`, so `start` refuses a run only when its settings file exists, and the store's no-overwrite rule covers the rest. The field columns are `Field_Nominal_Oe` (Aux Out × Oe/V), `Field_Probe_Oe` (Lake Shore, probe below the sample) and `Field_Sample_Oe` (calibrated) |
| `version.py` | `app_version()`: the git branch and commit, read from `.git` without a subprocess, for the settings file |
| `instruments/vna.py` | `RohdeSchwarzVna`: the SCPI from the old script, plus free-run trigger and averaging (`SENS1:AVER`, `SENS1:SWE:COUN`); the app owns traces `Trc1`-`Trc4`, one per ticked S-parameter, and deletes its unused ones so a leftover S12/S22 trace cannot add a reverse sweep (other trace names are left alone); `configure` never turns RF on; `capture` triggers once, reads each trace by name (`CALC1:DATA:TRAC? '<name>', SDAT`), clears the average first and stretches the VISA timeout to cover all averaged sweeps (doubled with the reverse sweep); `abort` (device clear) and `output_enabled` serve the safe shutdown |
| `instruments/simulated_vna.py` | Simulated SR830, Lake Shore (with an optional remanence and a failing mode for tests) and VNA: cable-like background × (1 + factor · depth · Lorentzian) at the in-plane Kittel frequency, with a distinct scale and factor per S-parameter (reflections ~10× smaller; S12's dip 80 % of S21's) and a `reverse_sweeps` count; noise ∝ 1/√averages; optional gain drift, stuck sweeps and a stuck output for tests |
| `instruments/hardware.py` | `open_hardware_vna_lab`: SR830, Lake Shore 425 (`FMR_LAKESHORE_ADDRESS`) and VNA (`FMR_VNA_ADDRESS`, HiSLIP); `configure_lockin_session` / `configure_lakeshore_session` / `configure_vna_session`, shared with `make vna-check` and the lock-in lab |

Routes are under `/api/vna/`: `defaults`, `preview`, `instruments`, `runs`
(POST), `runs/latest`, `runs/{id}`, `runs/{id}/stop` and
`runs/{id}/traces/{index}?max_points=&s_parameter=` (at most 4000 points;
the S-parameter defaults to the run's first, and one not measured is a 404). A VNA run returns 409
while a lock-in run is active, and the reverse.

Runs keep only a decimated preview of each trace (at most 4000 points) in
memory. The full trace is on disk. The page `vna.html`/`vna.js` uses the
same four-quadrant layout and styles. It draws the normalized amplitude or the
field difference (both computed by the backend, chosen with **Show**), and the
real and imaginary parts, of the S-parameter chosen in the plot header, and
computes nothing. The S-parameters are a group of checkboxes. The **Lock-in FMR / VNA FMR**
links in both headers are the mode switch, the first step toward the
combined acquisition page. Tests are in `tests/2026-12-01/` and
`tests/2026-12-02/`, and `make smoke`
also runs `vna_smoke_check.py`.

VNA mode records the nominal field (Aux Out × Oe/V) and the Lake Shore
reading: the probe field (the Hall probe sits below the sample) and, after
the gaussmeter calibration, the field at the sample.
`app/rename_vna_fields.py` (`make rename-vna-fields`) renames files saved
with the earlier names (`meas…Oe`, `Field_Oe`, `Field_Raw`, `Field_Meas_Oe`). Since 2026-12-10 its Aux Out
conversion comes from the same magnet supply settings as lock-in mode (see
"Magnet supply and field limits"); before that it used the old script's
984 Oe/V, not inverted. In lock-in mode each `DataPoint` also carries
`expected_field_oe` (computed by the backend), and the page shows the last
point's expected and measured field.

Remanence: both modes ramp to 0 V and read the gaussmeter with RF off
before measuring (lock-in: before every frequency's sweep; VNA: once per
run) and again after the final ramp-down. The field at the sample is saved
as a last column on every row (lock-in: 4th column; VNA:
`Remanence_Sample_Oe`) and in the status (`SweepSummary.remanence_oe`,
`VnaRunStatus.remanence_oe`, `final_remanence_oe`). It is never subtracted.
A failed reading before RF fails the run; a failed final reading is a
shutdown error.

## Browser

The rest of this section describes the earlier analysis app and is rewritten
in task 7.

- Geometry controls select upload/analysis API settings. Switching to a
  different geometry requires a matching folder; old plots are hidden until
  measurements for that geometry are loaded.
- All scientific points, parameters and curves come from the API.
  JavaScript formats labels, displays equations and handles interaction.
- Clicking markers on either scientific chart or using an accessible dataset
  list selects sweep IDs. Exclude/restore controls request a new analysis;
  selected markers are cyan and excluded markers are gray crosses in both
  plots. A failed request leaves the previous results available. Exclusions
  survive refits within the page and reset on reload or a successful upload.
- Valid responses with unavailable fits clear previous property values and
  curves, display an explanatory status, and retain point selection and raw
  inspection. Failed extractions are labeled in the dataset and trace lists;
  their missing coordinates are not plotted. Raw traces still render with an
  unavailable-fit annotation. PNG exports also indicate unavailable fits.
- Plotly charts render after their results section becomes visible, resize
  with `ResizeObserver`, and become one column below 1100 px. Equations,
  legends and axes have reserved margins. PNGs include fitted values and
  an opaque background.

## The container

- The Dockerfile separates build dependencies, app runtime and browser checks:
  one stage with uv only (where `make lock` runs,
  so the first lock needs no lock), one with Node for the frontend libraries,
  and the final app image with both sets of locked dependencies. Compose
  explicitly selects the `app` target. Separate `browser-deps` and
  `browser-runtime`/`browser-checks` stages install the optional Playwright group and
  Chromium with system dependencies at build time. Browser tooling is
  excluded from the normal app image. The profiled `browser` service has no
  published ports, runs as the host user with read-only root and `/tmp`
  tmpfs, and writes artifacts only to the repository's `artifacts/` mount.
- The image contains `src/`, `tests/`, and `docker/pyproject.toml` under
  `/work`, with `PYTHONPATH=/work/src`. Supplied CSVs are copied into the image
  at `/data` as read-only data. Application code and data are read from the
  image because Python received `EDEADLK` reading the macOS bind mount in
  this environment. `.dockerignore` allows only the required build inputs.
  After local code changes, `make up` rebuilds the image and starts the app
  with the updated code.
- Frontend libraries are installed at build time from `package-lock.json` and
  copied into the image. Never installed on the host, never committed, never
  loaded from a CDN.
- The app service publishes on `127.0.0.1` and runs without host bind mounts;
  the Makefile loads `.env` when it exists. The container filesystem is
  read-only except for `/tmp`.
- The bundled dataset is the startup default. Uploaded datasets are held only
  in container `/tmp` (a tmpfs), replace the active dataset after successful
  validation, and are discarded when the container stops. Plot images are
  exported by Plotly in the browser and are not stored by the backend.

## Makefile

`make help` (the default) lists every target in three groups.

Everyday, the only ones a user needs:

- `build`: build everything the project needs, into the image.
- `up` and `down`: start and stop the app.
- `verify`: check that it all works (lint, test, smoke, browser). Must pass from a
  fresh clone with only Docker, Make and git installed.
- `clean`: return to the state of a fresh clone on a fresh computer. This
  project's containers, images and generated files are removed; `data/raw/`
  and `.env` are kept.

While developing:

- `test`: run the tests copied into the image; `TEST_PATHS` can select test
  files. `lint`: check the code copied into the image, changing nothing.
  Both rebuild first. `fmt`: rewrite the host source and tests into the
  standard format using explicit writable mounts for this command only.
- `smoke`: start the app, check a real API result (not just a status code),
  stop it again.
- `logs` and `shell`: follow the app's output; open a shell inside the
  container.
- `browser`: build the separate browser image and run real Chromium
  upload/refit/reload/export checks against an isolated API inside that
  container. Check page overflow, clipped labels and equation/legend
  overlap at desktop and mobile sizes. Save screenshots and PNGs to
  gitignored `artifacts/`.
- `review`: check Git diff whitespace and display status/statistics.
- `fresh-verify`: clone the committed feature branch into a new directory
  under repository `.cache/` and run `make verify` there. No `.env` or
  uncommitted files are copied. The checkout is kept for inspection.
- `fmt` accepts `FORMAT_PATHS` to limit formatting to selected files.

Only when dependencies change:

- `lock`: after adding, removing or upgrading a package in
  `docker/pyproject.toml` or `docker/package.json`, record the exact versions
  in `docker/uv.lock` and `docker/package-lock.json`, and commit each manifest
  with its lock. `build` uses only what the locks record, and says so, with
  this instruction, when a manifest and its lock disagree.

Container targets run through compose (`docker compose -f docker/compose.yaml`);
`lock` uses build-tool containers directly. Read-only Git review and creating
the artifact directory need no container. The Makefile sets `BUILDX_CONFIG`
to repository-local `.cache/buildx/`, keeping builder activity metadata out
of the host's Docker config folder.
