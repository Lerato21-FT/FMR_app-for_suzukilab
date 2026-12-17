"""Pydantic models for the field calibration of the Hall probe.

The Lake Shore 425 has one Hall probe. During measurements it sits below the
sample; the calibration maps its reading there to the field at the sample:
``field at the sample = scale x probe reading below + offset``. To find
``scale`` and ``offset`` the probe is put at the sample position (centre) for
one pass and below it for another, over the same Aux Out voltages, and the
readings are paired by voltage. A centre pass rarely changes, so a saved one
can be reused. Calibrations are kept per magnet supply.
"""

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.models import MagnetSupply, StrictModel

#: Where the probe is during a pass.
ProbePosition = Literal["center", "below"]

#: Whether a calibration measures a new centre pass or loads a saved one.
CenterSource = Literal["measure", "load"]

#: What a calibration run is doing.
CalibrationState = Literal[
    "awaiting_probe", "measuring", "finished", "stopped", "failed"
]

#: A saved centre pass, e.g. ``center-single-2026-12-10_153000_123.json``.
CENTER_FILE_PATTERN = r"^center-(single|double)-[0-9_-]{1,40}\.json$"
#: A saved calibration, e.g. ``calibration-single-2026-12-10_153512_004.json``.
CALIBRATION_FILE_PATTERN = r"^calibration-(single|double)-[0-9_-]{1,40}\.json$"


class FieldCalibrationSettings(StrictModel):
    """How to run a calibration: supply, field points, waits, centre pass."""

    magnet_supply: MagnetSupply = Field(
        "single", description="Supply used for both passes (Oe/V from .env)."
    )
    aux_output_inverted: bool = Field(
        True, description="True when a negative Aux Out voltage gives a positive field."
    )
    field_start_oe: float = Field(-5000.0, ge=-50_000, le=50_000)
    field_stop_oe: float | None = Field(
        None,
        ge=-50_000,
        le=50_000,
        description="Last field (Oe); None means the supply's maximum field.",
    )
    field_step_oe: float = Field(250.0, gt=0, le=10_000)
    settle_wait_ms: int = Field(
        500, ge=0, le=600_000, description="Wait at each field before reading (ms)."
    )
    saturate_wait_ms: int = Field(
        2000, ge=0, le=600_000, description="Wait at the top field first (ms)."
    )
    ramp_step_v: float = Field(0.05, ge=0.001, le=1.0)
    ramp_wait_ms: int = Field(50, ge=0, le=60_000)
    center_source: CenterSource = Field(
        "load",
        description="'load': reuse a saved centre pass (center_file, or the "
        "latest for this supply); 'measure': measure a new one first.",
    )
    center_file: str = Field(
        "",
        pattern=rf"^$|{CENTER_FILE_PATTERN}",
        description="Saved centre pass to load; empty means the latest one.",
    )


class FieldPassPoint(StrictModel):
    """One reading of a pass."""

    aux_voltage_v: float
    nominal_field_oe: float = Field(description="Aux Out x Oe/V (Oe).")
    probe_field_oe: float = Field(description="Uncorrected Lake Shore reading (Oe).")


class FieldPass(StrictModel):
    """One pass of the probe over the field points, at one position."""

    position: ProbePosition
    magnet_supply: MagnetSupply
    aux_output_inverted: bool
    field_per_volt_oe: float
    measured_at: datetime
    points: list[FieldPassPoint]
    file_name: str = Field(description="Saved JSON, relative to the data folder.")


class LivePoint(FieldPassPoint):
    """A reading as the run reports it, for the live plot."""

    index: int
    position: ProbePosition


class LineFit(StrictModel):
    """A least-squares straight line ``y = slope x + intercept``."""

    slope: float
    intercept: float
    r_squared: float
    points_used: int


class CalibrationPoint(StrictModel):
    """A centre reading paired with the below reading at the same voltage."""

    aux_voltage_v: float
    nominal_field_oe: float
    center_field_oe: float
    below_field_oe: float
    used_in_fit: bool = Field(description="True when |centre field| <= the limit.")
    residual_oe: float = Field(description="Centre field minus the fitted line.")


class FieldCalibration(StrictModel):
    """A finished calibration: the fit and the paired points it came from."""

    file_name: str
    magnet_supply: MagnetSupply
    created_at: datetime
    center_file: str
    below_file: str
    fit_limit_oe: float
    gaussmeter_scale: float = Field(description="Field at the sample per probe Oe.")
    gaussmeter_offset_oe: float
    r_squared: float
    points_used: int
    measured_field_per_volt_oe: float = Field(
        description="Centre field per Aux Out volt over the fitted points; a "
        "check of the .env Oe/V, never applied automatically."
    )
    fit_line_oe: list[tuple[float, float]] = Field(
        description="Two (probe below, sample) points spanning the fitted range."
    )
    points: list[CalibrationPoint]


class FieldCalibrationSummary(StrictModel):
    """A saved calibration as the pages list it."""

    file_name: str
    magnet_supply: MagnetSupply
    created_at: datetime
    gaussmeter_scale: float
    gaussmeter_offset_oe: float
    r_squared: float
    points_used: int


class FieldPassSummary(StrictModel):
    """A saved centre pass as the calibration page lists it."""

    file_name: str
    magnet_supply: MagnetSupply
    aux_output_inverted: bool
    measured_at: datetime
    points: int
    min_field_oe: float
    max_field_oe: float


class SavedCalibrations(StrictModel):
    """Saved calibrations and centre passes for one supply, newest first."""

    calibrations: list[FieldCalibrationSummary]
    centers: list[FieldPassSummary]
    unreadable: list[str] = Field(
        default_factory=list, description="Files that could not be read."
    )


class CalibrationPreview(StrictModel):
    """What a calibration with these settings would do."""

    aux_voltages_v: list[float]
    nominal_fields_oe: list[float]
    center_file: str | None = Field(
        description="Centre pass that would be loaded (load mode), if any."
    )
    fit_limit_oe: float
    estimated_pass_seconds: float
    limit_errors: list[str]


class CalibrationDefaults(StrictModel):
    """Default settings and the limits, for the calibration page."""

    settings: FieldCalibrationSettings
    built_in_settings: FieldCalibrationSettings = Field(
        default_factory=FieldCalibrationSettings,
        description="For the window's Reset button.",
    )
    settings_source: Literal["last_run", "defaults"] = Field(
        "defaults",
        description="'last_run': settings is the last run's; 'defaults': built in.",
    )
    settings_note: str = Field(
        "", description="Why the last run's settings were not used, if so."
    )
    fit_limit_oe: float
    instrument_mode: Literal["simulated", "hardware"]


class CalibrationStatus(StrictModel):
    """A calibration run's state, its readings since an index, and the result."""

    run_id: str
    state: CalibrationState
    stage: ProbePosition | None = Field(
        description="The pass being measured or waited for."
    )
    instruction: str | None = Field(description="What the user must do now.")
    started_at: datetime
    finished_at: datetime | None
    points: list[LivePoint]
    next_index: int
    center_file: str | None
    result: FieldCalibration | None
    error: str | None
    shutdown_errors: list[str]
    settings: FieldCalibrationSettings
