"""Pydantic models for VNA-detected FMR: settings, limits, status and traces.

A VNA run holds the field fixed, sweeps the microwave frequency on the VNA,
and divides each sweep by a background sweep taken at (nominally) zero field,
as the original ``Sequences/Lerato/FMR_VNA old magnet`` script did.
"""

from datetime import datetime
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator

from app.models import (
    SAVE_FOLDER_PATTERN,
    SR830_AUX_RANGE_V,
    SR830_AUX_RESOLUTION_V,
    MagnetConfig,
    MagnetSupply,
    RunState,
    StrictModel,
    SweepState,
    reject_reserved_folder_names,
)

#: S-parameters the VNA may measure. A fixed set, so nothing user-typed ever
#: reaches a SCPI string.
SParameter = Literal["S21", "S12", "S11", "S22"]

#: The order S-parameters are measured, saved and listed in: the forward
#: sweep's (port 1 drives) first, then the reverse sweep's (port 2 drives).
S_PARAMETER_ORDER: tuple[SParameter, ...] = ("S21", "S11", "S12", "S22")

#: S-parameters that need the reverse sweep, in which port 2 is the source.
REVERSE_S_PARAMETERS: frozenset[SParameter] = frozenset({"S12", "S22"})

#: When the background sweep is taken: before every field, or once per run.
BackgroundMode = Literal["each_field", "once"]

#: Largest number of points per trace the page may ask for.
MAX_TRACE_PREVIEW_POINTS = 4000


class VnaCalibration(StrictModel):
    """Field conversions for the magnet and gaussmeter used with the VNA.

    The Aux Out conversion comes from ``.env`` for the chosen magnet supply,
    as in lock-in mode (one supply 996.3 Oe/V, two 1984.4 Oe/V by default),
    and the output is inverted by default; the user may uninvert it. The
    gaussmeter calibration ``H = scale * raw + offset`` defaults to the
    lock-in setup's values.
    """

    magnet_supply: MagnetSupply = Field(
        "single", description="One Kepco supply or two (sets Oe/V and max field)."
    )
    field_per_volt_oe: float = Field(
        996.3,
        gt=0,
        le=1e5,
        description="Magnet field per Aux Out volt (Oe/V). Set by the backend "
        "from .env for magnet_supply; a different value is refused.",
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


class VnaSweepSettings(StrictModel):
    """Frequency sweep, power and S-parameters applied to the VNA."""

    start_ghz: float = Field(5.5, gt=0, le=67)
    stop_ghz: float = Field(15.0, gt=0, le=67)
    points: int = Field(8001, ge=2, le=1_000_001)
    if_bandwidth_hz: float = Field(
        10_000,
        ge=1,
        le=10_000_000,
        description="IF bandwidth (Hz); a sweep takes about points / IF bandwidth.",
    )
    power_dbm: float = Field(-10.0, ge=-100, le=30)
    s_parameters: list[SParameter] = Field(
        default_factory=lambda: ["S21", "S11"],
        min_length=1,
        max_length=4,
        description=(
            "S-parameters measured at every field, each saved in its own file. "
            "S21 and S11 come from one forward sweep (port 1 drives); S12 or "
            "S22 adds a reverse sweep (port 2 drives), about doubling the "
            "sweep time. Stored forward first: S21, S11, S12, S22."
        ),
    )
    averages: int = Field(
        1,
        ge=1,
        le=100_000,
        description=(
            "Sweeps the VNA averages per trace (1 = off); noise falls as "
            "1/sqrt(averages) and each trace takes this many sweeps."
        ),
    )

    @field_validator("s_parameters")
    @classmethod
    def _order_s_parameters(cls, value: list[SParameter]) -> list[SParameter]:
        """Refuse repeats and put the S-parameters in :data:`S_PARAMETER_ORDER`."""
        if len(set(value)) != len(value):
            raise ValueError("each S-parameter may be listed only once")
        return [s for s in S_PARAMETER_ORDER if s in value]

    @model_validator(mode="after")
    def _check_range(self) -> Self:
        """Require the stop frequency to be above the start."""
        if self.stop_ghz <= self.start_ghz:
            raise ValueError("stop_ghz must be greater than start_ghz")
        return self

    @property
    def needs_reverse_sweep(self) -> bool:
        """True if S12 or S22 is measured, so port 2 must drive as well."""
        return any(s in REVERSE_S_PARAMETERS for s in self.s_parameters)

    @property
    def sweep_passes(self) -> int:
        """Sweeps per trigger and average: 2 with the reverse sweep, else 1."""
        return 2 if self.needs_reverse_sweep else 1


class VnaRunSettings(StrictModel):
    """Everything needed for one VNA run: a frequency sweep at each field."""

    sweep: VnaSweepSettings = Field(default_factory=VnaSweepSettings)
    field_start_oe: float = Field(700.0, ge=-50_000, le=50_000)
    field_stop_oe: float = Field(2400.0, ge=-50_000, le=50_000)
    field_step_oe: float = Field(
        50.0,
        gt=0,
        le=50_000,
        description="Field step (Oe); each field is rounded to a whole Aux Out mV.",
    )
    background_field_oe: float = Field(
        0.0,
        ge=-50_000,
        le=50_000,
        description="Field for the background sweep that every trace is divided by.",
    )
    background_mode: BackgroundMode = Field(
        "each_field",
        description=(
            "'each_field': a fresh background before every field, which "
            "cancels slow drift; 'once': one background at the start."
        ),
    )
    background_wait_ms: int = Field(3000, ge=0, le=600_000)
    settle_wait_ms: int = Field(
        4000, ge=0, le=600_000, description="Wait after reaching each field (ms)."
    )
    ramp_step_v: float = Field(0.05, ge=0.001, le=1.0)
    ramp_wait_ms: int = Field(50, ge=0, le=60_000)
    calibration: VnaCalibration = Field(default_factory=VnaCalibration)
    confirm_nonlinear: bool = Field(
        False,
        description="The user confirmed a run that goes above the linear "
        "field limit (see VnaPreview.warnings).",
    )
    file_prefix: str = Field("vna", pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    save_folder: str = Field(
        "",
        pattern=SAVE_FOLDER_PATTERN,
        description="Folder for this run's files, inside FMR_DATA_DIR.",
    )

    @field_validator("save_folder")
    @classmethod
    def _check_save_folder(cls, value: str) -> str:
        """Reject Windows reserved device names (CON, NUL, COM1, ...)."""
        return reject_reserved_folder_names(value)

    @model_validator(mode="after")
    def _check_fields(self) -> Self:
        """The field step must be at least one Aux Out mV."""
        resolution_oe = SR830_AUX_RESOLUTION_V * self.calibration.field_per_volt_oe
        if self.field_step_oe < resolution_oe / 2:
            raise ValueError(
                f"field_step_oe {self.field_step_oe} Oe is finer than the Aux Out "
                f"resolution of 1 mV = {resolution_oe:.3g} Oe"
            )
        return self


class VnaLimits(StrictModel):
    """Safety limits every VNA run is checked against before it starts."""

    max_aux_voltage_v: float = Field(10.0, gt=0, le=SR830_AUX_RANGE_V)
    magnet: MagnetConfig = Field(default_factory=MagnetConfig)
    max_ramp_step_v: float = Field(0.1, gt=0, le=1.0)
    max_power_dbm: float = Field(5.0, le=30)
    max_points: int = Field(80_000, gt=0)
    max_averages: int = Field(1000, gt=0)


class VnaFieldStep(StrictModel):
    """One planned field of a VNA run."""

    index: int
    field_oe: float = Field(description="Nominal field after 1 mV rounding (Oe).")
    aux_voltage_v: float
    file_name: str = Field(
        description="The first S-parameter's planned file (see file_names)."
    )
    background_file_name: str = Field(
        description="The first S-parameter's background file."
    )
    file_names: dict[SParameter, str] = Field(
        description=(
            "Planned file per S-parameter; 'sample?Oe' becomes the sample "
            "field when saved."
        )
    )
    background_file_names: dict[SParameter, str] = Field(
        description="Background file per S-parameter."
    )


class VnaPreview(StrictModel):
    """Derived values the page shows before a VNA run starts."""

    steps: list[VnaFieldStep]
    background_field_oe: float
    background_aux_voltage_v: float
    background_file_name: str = Field(description="The first background's file.")
    settings_file_name: str
    frequency_step_hz: float
    reverse_sweep: bool = Field(
        description="True when S12 or S22 is ticked, so port 2 also drives."
    )
    estimated_sweep_seconds: float = Field(
        description=(
            "points / IF bandwidth x averages, doubled for the reverse sweep; "
            "one trigger, which gives every ticked S-parameter. The VNA adds "
            "its own overhead."
        )
    )
    estimated_run_seconds: float
    limit_errors: list[str]
    warnings: list[str] = Field(
        default_factory=list,
        description="Allowed but needs confirm_nonlinear (fields above the "
        "linear limit).",
    )


class VnaDefaults(StrictModel):
    """Default VNA settings and limits, for populating the page."""

    settings: VnaRunSettings
    built_in_settings: VnaRunSettings = Field(
        default_factory=VnaRunSettings, description="For the page's Reset button."
    )
    settings_source: Literal["last_run", "defaults"] = Field(
        "defaults",
        description="'last_run': settings is the last run's; 'defaults': built in.",
    )
    settings_note: str = Field(
        "", description="Why the last run's settings were not used, if so."
    )
    limits: VnaLimits
    instrument_mode: Literal["simulated", "hardware"]
    vna_address_configured: bool
    data_dir: str


class VnaTraceSummary(StrictModel):
    """State of one field's trace within a run."""

    index: int
    field_oe: float = Field(description="Nominal field: Aux Out x Oe/V (Oe).")
    aux_voltage_v: float
    sample_field_oe: float | None = Field(
        default=None,
        description="Field at the sample: the probe reading before the sweep, "
        "calibrated (Oe).",
    )
    probe_field_oe: float | None = Field(
        default=None,
        description="Uncorrected Lake Shore reading; the probe is below the sample.",
    )
    state: SweepState
    file_name: str = Field(description="The first S-parameter's file.")
    background_file_name: str = Field(
        description="The first S-parameter's background file."
    )
    file_names: dict[SParameter, str] = Field(description="File per S-parameter.")
    background_file_names: dict[SParameter, str] = Field(
        description="Background file per S-parameter."
    )
    saved: bool


class VnaRunStatus(StrictModel):
    """State of a VNA run."""

    run_id: str
    state: RunState
    started_at: datetime
    finished_at: datetime | None
    current_index: int | None
    background_file_name: str = Field(
        description="The first background's file, first S-parameter."
    )
    background_file_names: dict[SParameter, str] = Field(
        description="The first background's file per S-parameter."
    )
    background_saved: bool = Field(description="True once a background is saved.")
    background_sample_field_oe: float | None = Field(
        default=None,
        description="Field at the sample at the latest background (Oe).",
    )
    settings_file_name: str
    traces: list[VnaTraceSummary]
    error: str | None
    shutdown_errors: list[str]
    settings: VnaRunSettings
    remanence_oe: float | None = Field(
        default=None,
        description="Field at the sample with Aux Out at 0 V before the run "
        "(gaussmeter calibration applied; Oe). Recorded, never subtracted.",
    )
    remanence_probe_oe: float | None = Field(
        default=None, description="The uncorrected Lake Shore reading behind it."
    )
    final_remanence_oe: float | None = Field(
        default=None,
        description="Field at the sample at 0 V after the final ramp-down (Oe).",
    )


class VnaTrace(StrictModel):
    """A measured trace, decimated by the backend for plotting."""

    index: int
    field_oe: float
    s_parameter: SParameter
    total_points: int = Field(description="Points in the saved file.")
    frequency_ghz: list[float]
    amplitude_db: list[float] = Field(
        description="20 log10 |S / S_background|, with this S-parameter's background."
    )
    real: list[float]
    imag: list[float]
    difference_db: list[float] | None = Field(
        default=None,
        description=(
            "20 log10 |N_i / N_(i-1)|: this field's normalized trace divided by "
            "the previous measured field's, same S-parameter. None for the "
            "first field."
        ),
    )
