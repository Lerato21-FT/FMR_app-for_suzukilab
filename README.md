# FMR acquisition

A local web app that runs field-swept ferromagnetic resonance (FMR)
measurements on the Suzuki Lab co-planar waveguide setup. It replaces the
LabVIEW program `Labview_fmr/Suzuki_FMR_v06M.vi`.

At each fixed microwave frequency, the app steps the magnet field and records
the lock-in signal:

- **Agilent 83640B** (GPIB): CW microwave excitation.
- **SR830 lock-in** (GPIB):
  - Aux Out 1 programs the **Kepco** supply that drives the electromagnet;
  - the sine output drives the modulation coil through an amplifier;
  - X and θ at that reference frequency are the FMR signal.
- **Lake Shore 425** gaussmeter (serial): reads back the field.

It also has a second mode, **VNA FMR** (`vna.html`, see
[VNA measurements](#vna-measurements)). At each fixed field, a Rohde & Schwarz
VNA sweeps the frequency and measures any of S21, S11, S12 and S22. The two modes share the magnet,
so only one run of either kind can be active at a time. Switch between them
with the **Lock-in FMR / VNA FMR** buttons at the top of the page.

The app runs on the lab's Windows computer and is served only on
`127.0.0.1`. The backend does every calculation; the page displays the
results and the live data.

## Requirements

These are installed on the lab computer and are not installed by this
project:

- Windows 11, 64-bit.
- Python 3.14, 64-bit, through the `py` launcher.
- NI-VISA with NI-488.2 (GPIB drivers).
- Git, which includes Git Bash.
- GNU Make 4.4 or later.

Run `make` in the repository folder from any terminal: PowerShell, the VS
Code terminal, cmd or Git Bash. The Makefile finds Git for Windows' `sh`
itself. If `make` is "not recognized", the terminal was opened before Make
was installed: close it and open a new one. For VS Code, quit and restart
VS Code entirely. Python packages
go only into the repository's `.venv/`, at the exact versions in
`requirements.lock`, and tool caches stay in `.cache/`. Nothing is written
outside the repository.

## Run it

```sh
cp .env.example .env    # optional: port, instrument mode, addresses, limits
make run                # creates .venv, installs the lock, fetches Plotly, starts
```

Open <http://127.0.0.1:8766>. Ctrl+C stops the app. `make run-sim` starts
it with simulated instruments even when `.env` selects hardware. The API contract is at
<http://127.0.0.1:8766/docs>.

By default the app uses **simulated instruments**. They produce a synthetic
FMR line, so you can try everything without hardware. To use the real setup,
set `FMR_INSTRUMENTS=hardware` in `.env` and check the VISA addresses:

| Instrument | Variable | Default |
|---|---|---|
| SR830 lock-in | `FMR_SR830_ADDRESS` | `GPIB0::8::INSTR` |
| Agilent 83640B | `FMR_RF_SOURCE_ADDRESS` | `GPIB0::19::INSTR` |
| Lake Shore 425 | `FMR_LAKESHORE_ADDRESS` | `ASRL3::INSTR` (COM3) |

`make hardware-check` opens each instrument and prints its identification,
without changing any output. Use it before your first real run.
`make vna-check` does the same for VNA mode: it opens the SR830 (which drives
the magnet) and the VNA (`FMR_VNA_ADDRESS`) one at a time, so a failure on one
does not hide the other, and prints the full VISA error for each. For the VNA
it first sends a VISA device clear (aborting a stuck sweep) and then prints
read-only state: the error queue, trigger source, sweep settings and RF output.
`make vna-hardware-run` starts a deliberately small real VNA run (100 and
200 Oe, −10 dBm, 801 points) through an app already started with `make run`,
and prints each state change and any error.

### Remembered settings

Each page starts from the settings of its **last run that started**: the
lock-in page, the VNA page and the field calibration window each have their
own. So a restart keeps g, Meff, the gaussmeter scale and offset, the
frequencies, the save folder and the rest. A line under the header says
whether the page started from the last run or from the built-in defaults,
and **Reset to defaults** refills the form with the built-in values (they are
remembered only once a run starts with them).

- Settings are saved only when a run starts; a refused run saves nothing.
- The magnet supply's Oe/V always comes from `.env`, and the "Continue above
  5000 Oe" answer is asked again on every run.
- The scale/offset picker starts on the latest field calibration for the
  chosen supply. Until there is one, it uses the last run's values, and it
  always offers **Last run** as a choice.
- The files are in `.state/simulated/` and `.state/hardware/` (gitignored),
  so simulated runs never replace real ones. `make run` and `make run-sim`
  set `FMR_STATE_DIR=.state`; tests and `make verify` keep nothing. Delete the
  folder to forget everything. A file that no longer fits the settings (after
  an update) is ignored with a note, and the built-in defaults are used.

## Taking a measurement

The page is laid out like the LabVIEW front panel, in four quadrants:

| | |
|---|---|
| **Data**: signal and phase against H | **Instrument setup**: tabs *H field setup*, *A83640B*, *SR830*, *Stepper Motor* |
| **Measurement list**: frequencies (list or start/stop/step), orientation, angle, field window (range or start/stop) and step, save folder | **Run**: Measure / Skip / Stop All, status and the preview |

On a narrow window the quadrants stack.

1. In **Measurement list**, enter the frequencies, the orientation, the
   angle (used only in the file name until the stepper motor is ported), the
   field window and **field step** (Oe), and the **save folder**. In the
   instrument tabs, set the RF power (*A83640B*), the **modulation field** in
   Oe rms (*SR830*), and the g-factor, Meff, calibration and waits (*H field
   setup*).
   - **Frequencies**, *Enter as*: **List** (GHz, separated by commas, spaces
     or new lines, measured in that order), or **Start, stop, step**. A range
     includes both ends and may run downward. If the step doesn't divide the
     span, the last step is shorter and lands on stop: 2 to 6 GHz in 1.5 GHz
     steps gives 2, 3.5, 5 and 6 GHz. At most 200 frequencies.
   - **Field sweep**, *Window*: **Range around Hfmr guess** gives each
     frequency its own sweep, centred on its Kittel resonance estimate
     `Hres` and run from `Hres + range/2` down to `Hres − range/2`. For
     example, a 1000 Oe range around `Hres = 1500 Oe` sweeps from 2000 Oe to
     1000 Oe. **Start and stop fields** sweeps the same window at every
     frequency, from start to stop as entered (up or down). The supply is
     bipolar, so a sweep may cross zero.
   - A sweep that asks for more than the magnet's maximum field (or the Aux
     Out limit) is **cut** there, and the preview warns ("sweep cut to …").
     A sweep lying wholly beyond the limit is refused. If the resonance guess
     is beyond the limit, the sweep still runs, with a warning, because the
     guess may be wrong. VNA runs are refused instead (see below).
2. Check the preview in the **Run** quadrant:
   - a table row per frequency with `Hres`, the start and end field, the
     point count and the file it will be saved to;
   - the field step after rounding to 1 mV of Aux Out;
   - the modulation field you set (Oe rms), as the sine amplitude the
     backend will send and the field that amplitude actually gives;
   - the estimated duration.

   Settings that break a safety limit are listed in red, and the run will
   refuse to start.

   On the *SR830* tab the time constant and sensitivity are dropdowns showing
   what each SR830 index means (for example `8 = 100 ms`, `17 = 1 mV`). The
   **wait per step** must be at least **3 time constants**, so the lock-in has
   settled before each reading. With 100 ms that is 300 ms, which is the
   default. The page shows the minimum next to both settings, and a run with a
   shorter wait is refused.

   The *SR830* tab also sets the **reserve**, **input** (A or A−B),
   **coupling**, **shield ground**, **line notch filters** and **auto-phase**.
   The defaults are what the LabVIEW VI used: Auto Reserve, input A, AC,
   float, no line filters and auto-phase on (the sync filter is always off
   and the slope 12 dB/oct). Every run sends all of them to the SR830. Auto
   Reserve and auto-phase run once, at the start of the first sweep, with the
   modulation and RF on and the field at 0 V, after 10 time constants to
   settle. Choose a fixed reserve (Low Noise, Normal or High Reserve) or
   untick auto-phase to skip them.
3. Press **Measure**. For each frequency, the app:
   - sets the RF frequency and power, turns the RF on and sets the modulation;
   - ramps the field to the start and waits for the sample to saturate;
   - steps Aux Out, reading the corrected field and X/θ at every step;
   - turns the modulation and RF off, ramps the field to zero and saves the
     sweep.
4. **Skip** ends the current frequency and moves to the next.
   **Stop All** ends the run.
5. Whenever a run ends, however it ends, the app turns RF and modulation off
   and ramps the field down. This includes an instrument error. Any problem
   during that shutdown is shown on the page.

Plots of signal and phase against the measured field update every half
second.

**Open data analysis ↗**, at the bottom of the Run quadrant, opens the
separate FMR analysis app in a new tab. Start that app first with `make up`
in `Desktop/FMR_webapp/EE292-part-1`, then upload the CSVs from your save
folder. Its address is `FMR_ANALYSIS_URL` in `.env` (default
`http://127.0.0.1:8765`, local addresses only).

If the page shows a red banner saying it can't reach the app, the `make run`
terminal was closed or stopped. Start it again and reload the page. Use **Sweep** above the plots to look at earlier frequencies of the
run.

## Saved data

Each sweep is saved in `<FMR_DATA_DIR>/<save folder>/`. Lock-in and VNA runs
share the base folder `FMR_DATA_DIR`, set in `.env`. In the lab it is
`C:/Users/suzukilab/Desktop/data`. An absolute base folder may be outside
the repository but must already exist. Left empty, it is `data/` in the
repository (gitignored). Everyone types their own save folder, a relative
name such as `lerato/2026-12-02_LFO48` (up to four levels), created as
needed. Leave it empty to save in the base folder. Names with `..`, a
drive letter, a leading `/` or a `\` are refused, so nothing is written
outside the base folder.

- **Name:** the LabVIEW pattern, for example
  `fmr-10000MHz-In-plane-000.0deg-+0dBm2.1OeRMS-.csv`.
- **Content:** comma-separated rows of field (Oe, the calibrated field at
  the sample), X (V), phase (deg) and remanence (Oe), in `%.6e` format,
  with no header, like the LabVIEW VI's own files. (Files saved before
  2026-12-03 used tabs and had no remanence column.) The remanence is the
  field at the sample with Aux Out at 0 V, read with RF off just before
  that frequency's sweep (gaussmeter calibration applied), the same on
  every row. It is a real field left in the magnet, so nothing is
  subtracted; the page shows it, and the reading after the final
  ramp-down. A failed reading fails the run before RF goes on.
- **Compatibility:** the FMR analysis app (EE292-part-1) splits rows on
  commas and reads the first two columns and the frequency in the name;
  the extra columns are ignored.

Existing files are never overwritten. If a name is already taken, the run is
refused before anything is measured, so change the prefix. A sweep that was
skipped, stopped or interrupted by an error keeps the points it measured.

## Calibration

The defaults below come from the LabVIEW front panel. You can edit them on
the page, and every conversion is done by the backend.

| Setting | Default | Meaning |
|---|---|---|
| Magnet supply | single | choose single or double Kepco supply on the page; it sets the Oe/V and the maximum field |
| Field per Aux volt | 996.3 Oe/V single, 1984.4 Oe/V double | from `.env` for the chosen supply; shown on the page, not editable there |
| Aux Out inverted | yes | a negative voltage gives a positive field; untick to uninvert |
| Gaussmeter scale / offset | latest field calibration for the chosen supply; otherwise 1.544 / −11.956 Oe (08/20/2026) | `H at the sample = scale × probe reading below + offset`; see *Field calibration* |
| Modulation | 5.219 Oe/V rms | at 700 Hz; you set `Hmod` (default 2.0 Oe rms) and the sine amplitude is `Hmod ÷ this` |

Resonance estimate (CGS), used to centre each sweep, with `γ = g μB / h`
(default `g = 2`, Meff 140 emu/cc):

- in plane: `f = γ √(H (H + 4πMeff))` (Appl. Phys. Lett. 127, 032406,
  Eq. 2, with the in-plane fourfold anisotropy set to zero);
- saturated out of plane: `f = γ (H − 4πMeff)`.

Details are in `docs/fmr-model.md`.

## Field calibration

The Lake Shore's Hall probe sits below the sample during measurements. The
field calibration finds the scale and offset that map its reading there to
the field at the sample. Click **Field calibration…** on either page (next
to *H read scale/offset from*) to open the calibration window.

1. Choose the **supply** (single or double) and whether the Aux Out is
   inverted. Calibrations are kept per supply.
2. **Centre data**: load a saved centre pass (the latest, or pick one), or
   measure a new one. The centre field doesn't change, so you rarely need to
   measure it again. If none is saved for that supply, the window measures
   one.
3. **Start calibration.** The window tells you where to put the probe: at
   the sample position for a centre pass, then at its measurement position
   below the sample. Press **Continue** once it is there. The magnet is at
   0 V whenever it waits for you.
4. Each pass saturates at the largest field, steps through the fields
   (default −5000 Oe to the supply's maximum in 250 Oe steps; a loaded centre
   pass sets them) and reads the probe after each settle wait, then ramps to
   0 V. Both passes use the same voltages in the same order, so the readings
   pair by voltage. The left plot shows both passes live against Aux Out.
5. The backend fits `centre = scale × below + offset` to the points with
   |centre field| ≤ `FMR_LINEAR_FIELD_LIMIT_OE` (5000 Oe). The right plot shows
   the fitted points, the rest and the line. The result shows the scale, the
   offset, R², the points used and the measured Oe/V. The Oe/V is a check
   only; `.env` is never changed.

Everything is saved in `<FMR_DATA_DIR>/calibrations/` and never
overwritten:
- `center-<supply>-<date_time>.json` and `.csv`: a centre pass.
- `below-<supply>-<date_time>.json` and `.csv`: a below pass.
- `calibration-<supply>-<date_time>.json`: a calibration, with the fit and
  every paired point.

The CSV columns are `Aux_Out_V,Field_Nominal_Oe,Field_Probe_Oe`.

On the lock-in and VNA pages, **H read scale/offset from** defaults to the
*latest calibration for the supply selected on that page*. You can pick any
saved calibration, or *Values typed below* to enter your own. The page
looks again when you come back from the calibration window.

A calibration holds the run lock, so no lock-in or VNA run can start until
it finishes or you press **Stop**. Stopping ramps the magnet to 0 V. It
never opens the RF source or the VNA, and the modulation stays off.

## Safety limits

Every run (lock-in and VNA) is checked against these before any command is
sent. Set them in `.env`:

| Variable | Default |
|---|---|
| `FMR_MAX_AUX_VOLTAGE_V` | 10 V (the SR830 allows 10.5 V) |
| `FMR_SINGLE_SUPPLY_OE_PER_V` | 996.3 Oe/V |
| `FMR_SINGLE_SUPPLY_MAX_FIELD_OE` | 9741 Oe |
| `FMR_DOUBLE_SUPPLY_OE_PER_V` | 1984.4 Oe/V |
| `FMR_DOUBLE_SUPPLY_MAX_FIELD_OE` | 15905 Oe |
| `FMR_LINEAR_FIELD_LIMIT_OE` | 5000 Oe (warning, not a limit) |
| `FMR_MAX_RF_POWER_DBM` | 20 dBm |
| `FMR_MAX_RAMP_STEP_V` | 0.1 V per step (also limits the sweep step) |
| `FMR_MAX_POINTS_PER_SWEEP` | 20000 |

The supply values and maximum fields are the LabVIEW panel's ("H max"). The
field limit applies to the nominal field (Aux Out × Oe/V), for the supply
chosen on the page. Lock-in sweeps are cut at it (or at the Aux Out limit,
whichever is stricter), rounded down to a whole mV. VNA runs with any field
beyond it are refused. The magnet saturates at high
current, so the real field there is below the nominal one.

**Linear-field warning.** Above `FMR_LINEAR_FIELD_LIMIT_OE` the gaussmeter
calibration (probe reading → field at the sample) is no longer linear. The
preview shows a warning, and **Measure** opens a dialog: OK continues, Cancel
doesn't start the run. The backend enforces this too: a start request
without `confirm_nonlinear: true` gets HTTP 409 with
`detail.code = "confirm_nonlinear"`.

`FMR_MAX_FIELD_OE` and `FMR_VNA_MAX_AUX_VOLTAGE_V` were removed on
2026-12-10. If they are still in `.env`, the app refuses to start and says
what to use instead.

## VNA measurements

Open `http://127.0.0.1:8766/vna.html`, or click **VNA FMR** at the top of
the page. This mode replaces `Sequences/Lerato/FMR_VNA old magnet/main.py`.

**Instruments.** The SR830's Aux Out programs the Kepco supply, as in lock-in
mode. A Rohde & Schwarz VNA (ZNB/ZNA family) is reached over HiSLIP. Set its
address in `.env`:

```text
FMR_VNA_ADDRESS=TCPIP::<vna-ip>::hislip0::INSTR
```

Use `hislip0`, not VXI-11 (`inst0`). Over VXI-11 the lab's ZNB43 answers
short queries such as `*IDN?`, but reading a trace fails at once with
`VI_ERROR_TMO`, and the session then breaks (`VI_ERROR_INV_PROT`). The app
sets the VNA's trigger to free run itself, so a VNA left on manual trigger
still works.

**A run:**
1. The run's settings, the instruments' identities and the app version are
   saved to `<prefix>-settings.json`.
2. The VNA is configured: start and stop frequency, points, IF bandwidth,
   power, averages, one trace per ticked S-parameter, free-run trigger,
   single-sweep mode. Then its output is turned on.
3. For each field from start to stop:
   - **Background "before every field"** (the default): the magnet ramps to
     the background field (default 0 Oe), the app waits, and a fresh
     background is captured and saved. This cancels slow drift.
   - Ramp to the field, wait (default 4 s), capture, then in the backend
     divide by the background and by the previous field's normalized trace
     (the field difference), and save.

   With **background "once, at the start"**, one background is taken before
   the first field instead, as the original script did.
4. However the run ends (finished, stopped or failed), any pending VNA
   operation is aborted, the VNA output is turned off and read back,
   continuous sweeping is turned off (`INIT1:CONT OFF`, so the VNA is idle
   between runs), and the field ramps to zero. The original
   script left the magnet at its last voltage.

   The VNA screen then holds the last trace; press Continuous (or Single)
   on the front panel to sweep by hand. Each run sets the trigger source to
   free run and switches continuous sweeping off itself, so a VNA left on
   Manual trigger or in continuous mode does not affect the next run.

**S-parameters.** Tick any of S21, S11, S12 and S22; each one is saved in its
own file. All of a field's files come from the same trigger, at the same
field and gaussmeter reading. S21 and S11 come from one forward sweep (port 1
drives), so the pair costs no extra time. S12 or S22 needs the reverse sweep
(port 2 drives), which about doubles the time per field; the preview shows
it. Each S-parameter is divided by its own background and compared with its
own previous field. The app uses the VNA traces `Trc1`-`Trc4` for the ticked
S-parameters and deletes its unused ones, so a leftover S12 or S22 trace
cannot slow the sweep; traces with other names are left alone (an S12/S22
trace you add yourself still makes the VNA run the reverse sweep). The plot
header picks which S-parameter to show.

**Seeing a weak signal.** Noise falls as √(IF bandwidth) and as 1/√(averages);
both make a trace take longer (about points ÷ IF bandwidth × averages). More
power helps too, up to `FMR_VNA_MAX_POWER_DBM`. A narrower span with fewer
points keeps each sweep short. **Averages** (1 = off) makes the VNA sweep N
times per trace and average them; the average is cleared before every
field. The **field difference** plot, 20 log10 |N_i / N_(i−1)|, cancels
anything that doesn't change with field (drift, cable ripple): a resonance
that moves with field shows as a dip at this field's resonance next to a
peak at the previous field's.

**Fields.** Each field is converted to an Aux Out voltage with the VNA
calibration of the chosen magnet supply, as in lock-in mode (by default
single supply, **996.3 Oe/V, inverted**; untick *Invert Aux Out* to
uninvert), and rounded to 1 mV. Until 2026-12-10 VNA mode used the old
script's 984 Oe/V, not inverted. That gives the **nominal** field. Before every
VNA sweep (each field and each background), after the settle wait, the app
reads the Lake Shore 425 once. Its Hall probe sits below the sample, so that
is the **probe** field; the gaussmeter calibration
`H = scale × reading + offset` (default 1.544 and −11.956 Oe, editable on the
page, as in lock-in mode) maps it to the field **at the sample**. The run
table shows the nominal field and the field at the sample. If the gaussmeter can't be read, the run fails before sweeping
and shuts down safely.

**Saved data** goes to `<FMR_DATA_DIR>/<save folder>/`, the same base folder
as lock-in runs, and files are never overwritten. Trace and background
names end with `sample<field at the sample>Oe-<calibration>-<sweep>`: the
field at the sample, the conversions (`-996.3OeV-1.544x-11.956Oe`, i.e. Oe per Aux Out volt,
negative when inverted, then gaussmeter scale and offset) and the sweep
settings (`<power>dBm-<IFBW>Hz-<N>avg-<points>pts`). The sample field is
known only when the file is saved, so the preview shows `sample?Oe`. A run is
refused if its `<prefix>-settings.json` already exists:

- `<prefix>-settings.json`: every run setting (power, IF bandwidth,
  averages, background mode, calibration, ...), the VNA and SR830 `*IDN?`
  strings (VNA, SR830, Lake Shore), the start time and the app's git branch
  and commit.
- Backgrounds: `<prefix>-<index>-background-<S>-<tags>.csv`, one per field
  and S-parameter (e.g.
  `vna-003-background-S21-sample+0000.4Oe-984OeV-1.544x-11.956Oe-+5.0dBm-1000Hz-16avg-8001pts.csv`),
  or `<prefix>-background-<S>-<tags>.csv` once per run.
  Columns: `Frequency_Hz, Field_Nominal_Oe, Raw_Real, Raw_Imag, Aux_Out_V,
  Field_Probe_Oe, Field_Sample_Oe, Remanence_Sample_Oe`.
- `<prefix>-<index>-<nominal field>Oe-<S>-<tags>.csv`, one per field and
  S-parameter (e.g.
  `vna-003-+0738.0Oe-S21-sample+0741.2Oe-984OeV-1.544x-11.956Oe-+5.0dBm-1000Hz-16avg-8001pts.csv`
  and `vna-003-+0738.0Oe-S11-...` next to it):
  `Frequency_Hz, Field_Nominal_Oe, Norm_Amp_dB, Imag_Part, Real_Part,
  Raw_Real, Raw_Imag, Diff_Amp_dB, Aux_Out_V, Field_Probe_Oe,
  Field_Sample_Oe, Remanence_Sample_Oe`. `Field_Nominal_Oe` is Aux Out ×
  Oe/V (the old script's `Field_Oe`); `Field_Probe_Oe` is the uncorrected
  Lake Shore reading below the sample and `Field_Sample_Oe` the calibrated
  field at the sample. `Remanence_Sample_Oe` is the field at the sample
  with Aux Out at 0 V, read once at the start of the run with RF off (also
  in `<prefix>-settings.json` and on the page, with the reading after the
  final ramp-down); it is recorded, never subtracted.
  `Norm_Amp_dB` and `Imag_Part` are named as in the old script; `Norm_* = S / S_background` (that field's own background in
  the default mode), `Norm_Amp_dB = 20 log10 |S / S_background|`, and
  `Diff_Amp_dB = 20 log10 |N_i / N_(i−1)|`, the normalized trace divided by
  the previous measured field's (`nan` for the first field).
- Files saved on 2026-12-02/03 used `meas…Oe` and the columns `Field_Oe`,
  `Field_Raw`, `Field_Meas_Oe`. `make rename-vna-fields DIR=<folder>` lists
  the new names; add `APPLY=1` to rename them. Only the file name and the
  header row change, and nothing is overwritten.

**Plots.** The page shows, for the selected field, either the normalized
amplitude or the field difference (dB; the **Show** menu), then the
imaginary part and the real part of S/S_bg, each on its own axis (the
imaginary part moves by about 10⁻³ while the real part stays near 1). The
raw amplitude is not a column; it is 20 log10 √(Raw_Real² + Raw_Imag²). For plotting, the backend thins each
trace to at most 2000 points. The files keep every point.

**Safety limits** (in `.env`). The Aux Out, magnet supply and ramp-step
limits and the linear-field warning from the table above also apply.

| Variable | Default |
|---|---|
| `FMR_VNA_MAX_POWER_DBM` | 5 dBm |
| `FMR_VNA_MAX_POINTS` | 80000 |
| `FMR_VNA_MAX_AVERAGES` | 1000 |

A trace takes at least points ÷ IF bandwidth × averages: 8 s for 80 000
points at 10 kHz with no averaging, 64 s for 2001 points at 500 Hz with 16
averages. A background per field doubles the sweeps. The preview shows the
estimated run time. The VISA timeout for a capture grows with it.

## Developing

`make help` lists every target. The main ones:

- `make verify`: the gate. It runs Ruff, the pytest suite, and smoke checks
  that start the app and run a short simulated lock-in sweep and a short
  simulated VNA run over HTTP. It uses simulated instruments and never opens
  a VISA session.
- `make test TEST_PATHS=tests/2026-11-04/test_measurement.py`: run selected
  tests.
- `make fmt`: format the code. `make lint`: check without changing anything.
- `make lock`: after editing `pyproject.toml`, regenerate
  `requirements.lock`, and commit both files together.
- `make clean`: remove `.venv/`, caches and the vendored Plotly. `data/` and
  `.env` are kept.

How the code is organized is described in `ARCHITECTURE.md`; the working
rules are in `AGENTS.md`; daily records are in `notes/`.
