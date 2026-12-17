"""Pydantic models shared by the API, the run engine and the page."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

#: Smallest SR830 sine output amplitude (V rms); used as "modulation off".
SR830_MIN_SINE_V = 0.004
#: Largest SR830 sine output amplitude (V rms).
SR830_MAX_SINE_V = 5.0
#: SR830 sine output resolution (V).
SR830_SINE_RESOLUTION_V = 0.002
#: SR830 Aux Out range (V).
SR830_AUX_RANGE_V = 10.5
#: SR830 Aux Out resolution (V).
SR830_AUX_RESOLUTION_V = 0.001

FrequencyGHz = Annotated[float, Field(gt=0, le=40, allow_inf_nan=False)]

#: Most frequencies one run may measure.
MAX_FREQUENCIES = 200
#: Frequencies from a range are rounded to 1 kHz, so 8.0 + 3 x 0.1 is 8.3.
_FREQUENCY_DECIMALS = 6
_EPS = 1e-9

#: How the lock-in frequencies are entered: a list, or start, stop and step.
FrequencyMode = Literal["list", "range"]
#: How the lock-in field window is entered: a range centred on the Kittel
#: guess, or start and stop fields.
FieldMode = Literal["centered", "start_stop"]
#: SR830 dynamic reserve: Auto Reserve, or a fixed RMOD mode.
LockInReserve = Literal["auto", "high_reserve", "normal", "low_noise"]
#: SR830 voltage input (ISRC 0 or 1).
LockInInputSource = Literal["A", "A-B"]
#: SR830 input coupling (ICPL 0 or 1).
LockInCoupling = Literal["AC", "DC"]
#: SR830 input shield grounding (IGND 0 or 1).
LockInGround = Literal["float", "ground"]
#: SR830 line notch filters (ILIN 0-3).
LockInLineFilter = Literal["none", "line", "line_2x", "both"]


def expand_frequency_range(start: float, stop: float, step: float) -> list[float]:
    """Return frequencies from ``start`` to ``stop`` inclusive, ``step`` apart.

    The range may run downward. When the span is not a whole number of
    steps, the last step is shorter and lands on ``stop``.

    Raises:
        ValueError: if ``step`` is not positive or ``start`` equals ``stop``.
    """
    if step <= 0:
        raise ValueError("frequency_step_ghz must be positive")
    span = stop - start
    if abs(span) < _EPS:
        raise ValueError("frequency_start_ghz and frequency_stop_ghz must differ")
    sign = 1.0 if span > 0 else -1.0
    count = int(abs(span) / step + _EPS)
    values = [
        round(start + sign * i * step, _FREQUENCY_DECIMALS) for i in range(count + 1)
    ]
    if abs(values[-1] - stop) > _EPS:
        values.append(round(stop, _FREQUENCY_DECIMALS))
    return values


#: One folder name: starts with a letter or digit, never ends with a dot.
_FOLDER_SEGMENT = r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,62}[A-Za-z0-9_-])?"
#: Up to four "/"-separated folder names, or empty for the data directory.
SAVE_FOLDER_PATTERN = rf"^(?:{_FOLDER_SEGMENT}(?:/{_FOLDER_SEGMENT}){{0,3}})?$"
#: Device names Windows reserves in every folder, with or without an extension.
_WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


def reject_reserved_folder_names(value: str) -> str:
    """Return ``value`` unless a folder name in it is reserved on Windows.

    Raises:
        ValueError: if a segment is CON, NUL, COM1 and the like.
    """
    for segment in filter(None, value.split("/")):
        if segment.split(".")[0].lower() in _WINDOWS_RESERVED:
            raise ValueError(f"'{segment}' is a reserved name on Windows")
    return value


class StrictModel(BaseModel):
    """Base model that rejects unknown fields and non-finite numbers."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Orientation(StrEnum):
    """Direction of the static field relative to the film."""

    IN_PLANE = "in_plane"
    OUT_OF_PLANE = "out_of_plane"

    @property
    def file_label(self) -> str:
        """Label used in saved file names, matching the LabVIEW VI."""
        return "In-plane" if self is Orientation.IN_PLANE else "Out-of-plane"


#: How the electromagnet is powered: one Kepco supply or two.
MagnetSupply = Literal["single", "double"]


class SupplyConfig(StrictModel):
    """Field conversion and largest allowed field for one supply setup."""

    field_per_volt_oe: float = Field(
        gt=0, le=1e5, description="Magnet field per SR830 Aux Out volt (Oe/V)."
    )
    max_field_oe: float = Field(
        gt=0, le=1e5, description="Largest field a run may ask for (Oe)."
    )


class MagnetConfig(StrictModel):
    """The two supply setups and the linear range of the field calibration.

    Set in ``.env``; the defaults are the LabVIEW panel's values: one supply
    about 996.3 Oe/V and at most 9741 Oe, two supplies about 1984.4 Oe/V and
    at most 15905 Oe.
    """

    single: SupplyConfig = Field(
        default_factory=lambda: SupplyConfig(field_per_volt_oe=996.3, max_field_oe=9741)
    )
    double: SupplyConfig = Field(
        default_factory=lambda: SupplyConfig(
            field_per_volt_oe=1984.4, max_field_oe=15905
        )
    )
    linear_field_limit_oe: float = Field(
        5000,
        gt=0,
        le=1e5,
        description="Above this field (Oe) the gaussmeter-to-sample calibration "
        "is no longer linear; a run that goes higher must be confirmed.",
    )

    def supply(self, name: MagnetSupply) -> SupplyConfig:
        """Return the configuration of the ``single`` or ``double`` setup."""
        return self.double if name == "double" else self.single


class CalibrationSettings(StrictModel):
    """Conversion constants between instrument values and fields.

    Defaults are the values recorded on the LabVIEW front panel; they are
    editable starting points, not constants of nature, except the Aux Out
    conversion, which comes from ``.env`` for the chosen magnet supply.
    """

    magnet_supply: MagnetSupply = Field(
        "single", description="One Kepco supply or two (sets Oe/V and max field)."
    )
    field_per_volt_oe: float = Field(
        996.3,
        gt=0,
        le=1e5,
        description="Magnet field per SR830 Aux Out volt (Oe/V). Set by the "
        "backend from .env for magnet_supply; a different value is refused.",
    )
    aux_output_inverted: bool = Field(
        True,
        description="True when a negative Aux Out voltage gives a positive field.",
    )
    gaussmeter_scale: float = Field(
        1.544, gt=0, le=100, description="Gaussmeter reading scale factor."
    )
    gaussmeter_offset_oe: float = Field(
        -11.956, ge=-1e4, le=1e4, description="Gaussmeter reading offset (Oe)."
    )
    modulation_oe_per_volt: float = Field(
        5.219,
        gt=0,
        le=1e4,
        description="Modulation coil field per SR830 sine volt rms (Oe/V).",
    )


class LockInOption(StrictModel):
    """What one SR830 index means, e.g. time constant 8 = 0.1 s, '100 ms'."""

    index: int
    value: float = Field(description="Seconds (time constant) or volts (sensitivity).")
    label: str


class LockInSettings(StrictModel):
    """SR830 settings applied at the start of a run."""

    reference_frequency_hz: float = Field(
        700.0, ge=0.001, le=102000, description="Modulation and detection (Hz)."
    )
    time_constant_index: int = Field(
        8, ge=0, le=19, description="SR830 OFLT index (8 = 100 ms)."
    )
    sensitivity_index: int = Field(
        17, ge=0, le=26, description="SR830 SENS index (17 = 1 mV)."
    )
    # The defaults below are what the LabVIEW VI left the SR830 in: the NI
    # driver's Auto Reserve and auto-phase, and the input after its reset.
    reserve: LockInReserve = Field(
        "auto",
        description="'auto': Auto Reserve (ARSV) once per run with the "
        "modulation on; otherwise a fixed RMOD mode.",
    )
    input_source: LockInInputSource = Field("A", description="ISRC: A or A-B.")
    input_coupling: LockInCoupling = Field("AC", description="ICPL: AC or DC.")
    input_ground: LockInGround = Field("float", description="IGND: float or ground.")
    line_filter: LockInLineFilter = Field(
        "none", description="ILIN: none, line, line_2x or both notch filters."
    )
    auto_phase: bool = Field(
        True, description="Auto-phase (APHS) once per run with modulation and RF on."
    )


class ResonanceModel(StrictModel):
    """Kittel parameters that place each sweep around its expected resonance."""

    g_factor: float = Field(2.0, gt=0, le=10, description="Spectroscopic g-factor.")
    meff_emu_cc: float = Field(
        140.0, ge=-5000, le=5000, description="Effective magnetization (emu/cc)."
    )


class RunSettings(StrictModel):
    """Everything needed to run a set of field sweeps at fixed frequencies."""

    frequency_mode: FrequencyMode = Field(
        "list",
        description="'list': frequencies_ghz as given; 'range': the backend "
        "fills frequencies_ghz from frequency_start/stop/step_ghz.",
    )
    frequencies_ghz: list[FrequencyGHz] = Field(
        default_factory=lambda: [10.0], min_length=1, max_length=MAX_FREQUENCIES
    )
    frequency_start_ghz: FrequencyGHz = Field(8.0, description="Range mode only.")
    frequency_stop_ghz: FrequencyGHz = Field(12.0, description="Range mode only.")
    frequency_step_ghz: float = Field(
        1.0, gt=0, le=40, description="Range mode only (GHz, positive)."
    )
    rf_power_dbm: float = Field(0.0, ge=-20, le=25)
    orientation: Orientation = Orientation.IN_PLANE
    angle_deg: float = Field(0.0, ge=-360, le=360)
    field_range_oe: float = Field(
        600.0,
        gt=0,
        le=50_000,
        description="Width of each sweep (Oe). Each sweep runs from "
        "Hres + range/2 down to Hres - range/2, where Hres is the Kittel "
        "estimate at that frequency.",
    )
    field_mode: FieldMode = Field(
        "centered",
        description="'centered': field_range_oe around the Kittel estimate; "
        "'start_stop': from field_start_oe to field_stop_oe at every frequency.",
    )
    field_start_oe: float = Field(
        3000.0, ge=-50_000, le=50_000, description="Start/stop mode only (Oe)."
    )
    field_stop_oe: float = Field(
        0.0, ge=-50_000, le=50_000, description="Start/stop mode only (Oe)."
    )
    field_step_oe: float = Field(
        2.0,
        gt=0,
        le=10_000,
        description="Field step (Oe); rounded to whole 1 mV Aux Out steps.",
    )
    resonance: ResonanceModel = Field(default_factory=ResonanceModel)
    step_wait_ms: int = Field(
        300,
        ge=0,
        le=60_000,
        description="Wait after each field step before reading (ms). Must be at "
        "least 3 lock-in time constants.",
    )
    ramp_step_v: float = Field(0.05, ge=0.001, le=1.0)
    ramp_wait_ms: int = Field(50, ge=0, le=60_000)
    saturate_wait_ms: int = Field(2000, ge=0, le=600_000)
    zero_wait_ms: int = Field(1000, ge=0, le=600_000)
    modulation_field_oe_rms: float = Field(
        2.0,
        gt=0,
        le=1000,
        description="Modulation field (Oe rms). The backend sets the SR830 sine "
        "amplitude to this divided by the coil constant.",
    )
    lockin: LockInSettings = Field(default_factory=LockInSettings)
    calibration: CalibrationSettings = Field(default_factory=CalibrationSettings)
    confirm_nonlinear: bool = Field(
        False,
        description="The user confirmed a run that goes above the linear "
        "field limit (see Preview.warnings).",
    )
    file_prefix: str = Field("fmr", pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    save_folder: str = Field(
        "",
        pattern=SAVE_FOLDER_PATTERN,
        description="Folder inside the data directory for this run's files, "
        "e.g. '2026-11-11_CoFeB' or 'CoFeB/run_2'; empty saves in the data "
        "directory itself. Absolute paths, drive letters, '..' and '\\' are "
        "rejected, so files can never be written outside the repository.",
    )

    @field_validator("save_folder")
    @classmethod
    def _check_save_folder(cls, value: str) -> str:
        """Reject Windows reserved device names (CON, NUL, COM1, ...)."""
        return reject_reserved_folder_names(value)

    @model_validator(mode="after")
    def _check_sweep(self) -> Self:
        """Check the modulation, the field step and the frequencies.

        The modulation must be reachable by the SR830 sine output, the step
        at least one Aux Out mV and within the field window, and frequencies
        distinct. In range mode the frequency list is filled in here.
        """
        m = self.calibration.modulation_oe_per_volt
        low, high = SR830_MIN_SINE_V * m, SR830_MAX_SINE_V * m
        if not low <= self.modulation_field_oe_rms <= high:
            raise ValueError(
                f"modulation_field_oe_rms {self.modulation_field_oe_rms} Oe rms is "
                f"outside {low:.3g}-{high:.3g} Oe rms, the SR830 sine range "
                f"({SR830_MIN_SINE_V}-{SR830_MAX_SINE_V} V) at {m} Oe/V"
            )
        resolution_oe = SR830_AUX_RESOLUTION_V * self.calibration.field_per_volt_oe
        if self.field_step_oe < resolution_oe / 2:
            raise ValueError(
                f"field_step_oe {self.field_step_oe} Oe is finer than the Aux Out "
                f"resolution of 1 mV = {resolution_oe:.3g} Oe"
            )
        if self.field_mode == "centered":
            if self.field_step_oe > self.field_range_oe:
                raise ValueError("field_step_oe must not exceed field_range_oe")
        else:
            span = abs(self.field_stop_oe - self.field_start_oe)
            if span < _EPS:
                raise ValueError("field_start_oe and field_stop_oe must differ")
            if self.field_step_oe > span:
                raise ValueError(
                    "field_step_oe must not exceed the start-to-stop field span"
                )
        if self.frequency_mode == "range":
            expanded = expand_frequency_range(
                self.frequency_start_ghz,
                self.frequency_stop_ghz,
                self.frequency_step_ghz,
            )
            if len(expanded) > MAX_FREQUENCIES:
                raise ValueError(
                    f"the frequency range gives {len(expanded)} frequencies; "
                    f"at most {MAX_FREQUENCIES} are allowed"
                )
            self.frequencies_ghz = expanded
        if len(set(self.frequencies_ghz)) != len(self.frequencies_ghz):
            raise ValueError("frequencies_ghz must not repeat")
        return self


class Limits(StrictModel):
    """Safety limits that every run is checked against before it starts."""

    max_aux_voltage_v: float = Field(10.0, gt=0, le=SR830_AUX_RANGE_V)
    magnet: MagnetConfig = Field(default_factory=MagnetConfig)
    max_rf_power_dbm: float = Field(20, le=25)
    max_ramp_step_v: float = Field(0.1, gt=0, le=1.0)
    max_points_per_sweep: int = Field(20_000, gt=0)


class SweepPlan(StrictModel):
    """Where one frequency's sweep runs, after cutting it at the limits."""

    frequency_ghz: float
    resonance_field_oe: float | None = Field(
        description="Kittel estimate (Oe); None when the model has no resonance "
        "(start/stop mode still sweeps)."
    )
    requested_begin_field_oe: float = Field(
        description="Where the sweep was asked to start, before cutting (Oe)."
    )
    requested_end_field_oe: float = Field(
        description="Where the sweep was asked to end, before cutting (Oe)."
    )
    cut: bool = Field(
        description="True when an end was cut at the maximum field or Aux Out limit."
    )
    begin_field_oe: float = Field(description="Nominal field at begin_v (Oe).")
    end_field_oe: float = Field(description="Nominal field at end_v (Oe).")
    begin_v: float
    end_v: float
    step_v: float
    points: int
    file_name: str


class Preview(StrictModel):
    """Derived values the page shows before a run starts."""

    sweeps: list[SweepPlan]
    field_step_oe: float = Field(description="Actual step after 1 mV rounding.")
    sine_amplitude_v: float = Field(
        description="SR830 sine drive the run will use (V rms, 2 mV steps)."
    )
    modulation_rms_oe: float = Field(
        description="Modulation field that drive gives (Oe rms)."
    )
    estimated_run_seconds: float
    min_step_wait_ms: int = Field(
        description="Shortest wait per step the lock-in time constant allows (ms)."
    )
    limit_errors: list[str]
    warnings: list[str] = Field(
        default_factory=list,
        description="Sweeps cut at the limit, resonance guesses out of reach, "
        "and fields above the linear limit (only these need confirm_nonlinear).",
    )


class Defaults(StrictModel):
    """Default settings and the active limits, for populating the page."""

    settings: RunSettings
    built_in_settings: RunSettings = Field(
        default_factory=RunSettings, description="For the page's Reset button."
    )
    settings_source: Literal["last_run", "defaults"] = Field(
        "defaults",
        description="'last_run': settings is the last run's; 'defaults': built in.",
    )
    settings_note: str = Field(
        "", description="Why the last run's settings were not used, if so."
    )
    limits: Limits
    instrument_mode: Literal["simulated", "hardware"]
    time_constants: list[LockInOption] = Field(
        description="SR830 time constants by OFLT index."
    )
    sensitivities: list[LockInOption] = Field(
        description="SR830 sensitivities (full scale) by SENS index."
    )
    analysis_url: str = Field(
        description="Local address of the FMR analysis app (FMR_ANALYSIS_URL)."
    )
    data_dir: str = Field(
        description="Where save_folder is created: relative to the repository "
        "when inside it (e.g. 'data'), otherwise absolute (e.g. Desktop/data)."
    )


class RunState(StrEnum):
    """Lifecycle of a run."""

    RUNNING = "running"
    FINISHED = "finished"
    STOPPED = "stopped"
    FAILED = "failed"


class SweepState(StrEnum):
    """Outcome of one frequency sweep."""

    PENDING = "pending"
    MEASURING = "measuring"
    COMPLETE = "complete"
    SKIPPED = "skipped"
    STOPPED = "stopped"
    FAILED = "failed"


class DataPoint(StrictModel):
    """One measured point of a sweep."""

    index: int
    sweep_index: int
    aux_voltage_v: float
    expected_field_oe: float = Field(
        description="Field the Aux Out voltage should give: V x Oe/V (Oe)."
    )
    field_oe: float = Field(
        description="Gaussmeter reading after calibration (scale x raw + offset)."
    )
    signal_x_v: float
    phase_deg: float


class SweepSummary(StrictModel):
    """State of one frequency sweep within a run."""

    sweep_index: int
    frequency_ghz: float
    state: SweepState
    point_count: int
    file_name: str
    saved: bool
    remanence_oe: float | None = Field(
        default=None,
        description="Field at the sample with Aux Out at 0 V before this sweep "
        "(gaussmeter calibration applied; Oe). Recorded, never subtracted.",
    )
    remanence_probe_oe: float | None = Field(
        default=None, description="The uncorrected Lake Shore reading behind it."
    )


class RunStatus(StrictModel):
    """Run state plus the points measured after a given index."""

    run_id: str
    state: RunState
    started_at: datetime
    finished_at: datetime | None
    current_sweep_index: int | None
    sweeps: list[SweepSummary]
    points: list[DataPoint]
    next_index: int
    error: str | None
    shutdown_errors: list[str]
    settings: RunSettings
    final_remanence_oe: float | None = Field(
        default=None,
        description="Field at the sample at 0 V after the final ramp-down (Oe).",
    )


class InstrumentInfo(StrictModel):
    """Identification of one instrument."""

    role: str
    address: str
    identity: str | None
    error: str | None


class InstrumentsStatus(StrictModel):
    """Instrument mode and identification strings."""

    mode: Literal["simulated", "hardware"]
    instruments: list[InstrumentInfo]
