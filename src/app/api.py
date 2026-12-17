"""HTTP routes. Every result comes from the backend modules; this file only routes."""

import logging
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from fastapi import FastAPI, HTTPException, Query, status
from fastapi import Path as PathParam
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

from app.calibration_api import calibration_router
from app.calibration_run import CalibrationRunner
from app.calibration_storage import CalibrationStore
from app.config import PROJECT_ROOT, AppConfig
from app.instruments.base import FieldLab, Lab, VnaLab
from app.instruments.simulated import create_simulated_lab, simulated_field_lab
from app.instruments.simulated_vna import create_simulated_vna_lab
from app.last_settings import LastSettingsStore
from app.magnet import NonlinearConfirmationError, SupplyResolutionError
from app.measurement import MeasurementRunner, RunConflictError, RunSettingsError
from app.models import (
    Defaults,
    InstrumentInfo,
    InstrumentsStatus,
    Preview,
    RunSettings,
    RunStatus,
)
from app.preview import preview_run
from app.run_guard import RunGuard
from app.sr830_tables import SENSITIVITIES, TIME_CONSTANTS
from app.storage import SweepStore
from app.vna_measurement import VnaRunner, VnaRunSettingsError
from app.vna_models import (
    MAX_TRACE_PREVIEW_POINTS,
    SParameter,
    VnaDefaults,
    VnaPreview,
    VnaRunSettings,
    VnaRunStatus,
    VnaTrace,
)
from app.vna_processing import preview_vna_run
from app.vna_storage import VnaTraceStore

if TYPE_CHECKING:  # the VISA layer is imported only in hardware mode
    from app.instruments.hardware import HardwareSessions

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parents[1] / "web"


class RevalidatedStaticFiles(StaticFiles):
    """Static files the browser must revalidate on every load.

    Without ``Cache-Control: no-cache`` browsers cache files heuristically
    from ``Last-Modified`` and, after an update, keep running an old app.js
    or styles.css against a new index.html. Unchanged files still come back
    as cheap ``304 Not Modified`` responses via the ETag.
    """

    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        """Serve the file with ``Cache-Control: no-cache``."""
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = "no-cache"
        return response


def default_lab_factory(
    config: AppConfig, sessions: HardwareSessions | None = None
) -> Callable[[], Lab]:
    """Return a factory for the lab selected by ``config.instrument_mode``.

    In hardware mode every set opens its instruments through ``sessions``, the
    app's one connection per instrument.
    """
    if config.instrument_mode == "hardware":
        # Deferred import: simulated mode never loads the VISA layer.
        from app.instruments.hardware import open_hardware_lab

        return lambda: open_hardware_lab(config, sessions)
    return lambda: (
        create_simulated_lab(magnet_aux_channel=config.magnet_aux_channel).lab
    )


def default_vna_lab_factory(
    config: AppConfig, sessions: HardwareSessions | None = None
) -> Callable[[], VnaLab]:
    """Return a factory for the VNA lab selected by ``config.instrument_mode``."""
    if config.instrument_mode == "hardware":
        from app.instruments.hardware import open_hardware_vna_lab

        return lambda: open_hardware_vna_lab(config, sessions)
    return lambda: (
        create_simulated_vna_lab(magnet_aux_channel=config.magnet_aux_channel).lab
    )


def _confirmation_needed(exc: NonlinearConfirmationError) -> HTTPException:
    """409 that the page answers with a Continue / Cancel dialog."""
    return HTTPException(
        status.HTTP_409_CONFLICT,
        {"code": "confirm_nonlinear", "warnings": exc.warnings},
    )


def default_field_lab_factory(
    config: AppConfig, sessions: HardwareSessions | None = None
) -> Callable[[], FieldLab]:
    """Return a factory for the calibration's SR830 + gaussmeter set."""
    if config.instrument_mode == "hardware":
        from app.instruments.hardware import open_hardware_field_lab

        return lambda: open_hardware_field_lab(config, sessions)
    return lambda: simulated_field_lab(
        create_simulated_lab(magnet_aux_channel=config.magnet_aux_channel)
    )


def _relative_to_project(path: Path) -> str:
    """Show ``path`` relative to the repository when it is inside it."""
    path = path.resolve()
    if path.is_relative_to(PROJECT_ROOT):
        path = path.relative_to(PROJECT_ROOT)
    return path.as_posix()


def create_app(
    config: AppConfig | None = None,
    lab_factory: Callable[[], Lab] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    vna_lab_factory: Callable[[], VnaLab] | None = None,
    calibration_lab_factory: Callable[[], FieldLab] | None = None,
    hardware_sessions: HardwareSessions | None = None,
) -> FastAPI:
    """Build the FastAPI app (tests inject a config, labs and fast sleep).

    In hardware mode one :class:`HardwareSessions` pool (``hardware_sessions``
    or a new one) opens each instrument once for every instrument set, and
    is closed when the app shuts down.
    """
    config = config or AppConfig.from_env()
    sessions = hardware_sessions
    if sessions is None and config.instrument_mode == "hardware":
        from app.instruments.hardware import HardwareSessions

        sessions = HardwareSessions()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        if sessions is not None:
            sessions.close()

    guard = RunGuard()  # one run at a time: lock-in, VNA or field calibration
    runner = MeasurementRunner(
        lab_factory=lab_factory or default_lab_factory(config, sessions),
        store=SweepStore(config.data_dir),
        limits=config.limits,
        sleep=sleep,
        guard=guard,
    )
    vna_runner = VnaRunner(
        lab_factory=vna_lab_factory or default_vna_lab_factory(config, sessions),
        store=VnaTraceStore(config.data_dir),  # same base folder as lock-in
        limits=config.vna_limits,
        guard=guard,
        sleep=sleep,
    )
    app = FastAPI(
        title="FMR acquisition",
        description="Runs field-swept lock-in FMR and frequency-swept VNA FMR "
        "measurements.",
        version="0.2.0",
        lifespan=lifespan,
    )
    calibration_runner = CalibrationRunner(
        lab_factory=calibration_lab_factory
        or default_field_lab_factory(config, sessions),
        store=CalibrationStore(config.data_dir),  # <data>/calibrations/
        limits=config.limits,
        guard=guard,
        sleep=sleep,
    )
    app.state.runner = runner
    app.state.vna_runner = vna_runner
    app.state.calibration_runner = calibration_runner
    app.state.config = config
    last_settings = LastSettingsStore(
        config.state_dir / config.instrument_mode if config.state_dir else None,
        config.limits.magnet,
    )
    app.include_router(
        calibration_router(calibration_runner, config.instrument_mode, last_settings)
    )

    @app.get("/api/settings/defaults")
    def get_defaults() -> Defaults:
        """Starting settings (the last run's, if any) and the safety limits."""
        loaded = last_settings.load("lockin", RunSettings)
        return Defaults(
            settings=loaded.settings,
            settings_source=loaded.source,
            settings_note=loaded.note,
            limits=runner.limits,
            instrument_mode=config.instrument_mode,
            data_dir=_relative_to_project(config.data_dir),
            analysis_url=config.analysis_url,
            time_constants=list(TIME_CONSTANTS),
            sensitivities=list(SENSITIVITIES),
        )

    @app.post("/api/preview")
    def post_preview(settings: RunSettings) -> Preview:
        """Each frequency's centred sweep, duration, limit problems and warnings.

        422 if the settings' Oe/V disagrees with ``.env``.
        """
        try:
            return preview_run(settings, runner.limits)
        except SupplyResolutionError as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, exc.errors
            ) from exc

    @app.get("/api/instruments")
    def get_instruments() -> InstrumentsStatus:
        """Instrument mode, addresses and identification strings."""
        addresses = {
            "lockin": config.sr830_address,
            "field_meter": config.lakeshore_address,
            "rf_source": config.rf_source_address,
        }
        try:
            identities = runner.identify()
            error = None
        except RunConflictError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        except Exception as exc:
            logger.exception("instrument identification failed")
            identities = {}
            error = f"{type(exc).__name__}: {exc}"
        return InstrumentsStatus(
            mode=config.instrument_mode,
            instruments=[
                InstrumentInfo(
                    role=role,
                    address=address,
                    identity=identities.get(role),
                    error=error,
                )
                for role, address in addresses.items()
            ],
        )

    @app.post("/api/runs", status_code=status.HTTP_201_CREATED)
    def post_run(settings: RunSettings) -> RunStatus:
        """Start a run.

        422 if unsafe or a file exists; 409 if a run is active, or with
        ``detail.code == "confirm_nonlinear"`` if a field is above the linear
        limit and ``confirm_nonlinear`` is not set.
        """
        try:
            started = runner.start(settings)
        except RunSettingsError as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, exc.errors
            ) from exc
        except NonlinearConfirmationError as exc:
            raise _confirmation_needed(exc) from exc
        except RunConflictError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        last_settings.save("lockin", settings)
        return started

    @app.get("/api/runs/latest")
    def get_latest_run() -> RunStatus:
        """The most recent run (404 if none has started)."""
        run_id = runner.latest_run_id()
        if run_id is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no run has started")
        return runner.status(run_id)

    @app.get("/api/runs/{run_id}")
    def get_run(
        run_id: str,
        since: Annotated[int, Query(ge=0, le=10_000_000)] = 0,
    ) -> RunStatus:
        """Run state plus the points measured after index ``since``."""
        try:
            return runner.status(run_id, since)
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown run") from exc

    @app.post("/api/runs/{run_id}/skip", status_code=status.HTTP_202_ACCEPTED)
    def post_skip(run_id: str) -> RunStatus:
        """End the current sweep and continue with the next frequency."""
        try:
            runner.skip(run_id)
            return runner.status(run_id)
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown run") from exc

    @app.post("/api/runs/{run_id}/stop", status_code=status.HTTP_202_ACCEPTED)
    def post_stop(run_id: str) -> RunStatus:
        """Stop the run after RF and modulation are off and the field is ramped down."""
        try:
            runner.stop(run_id)
            return runner.status(run_id)
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown run") from exc

    # VNA mode -------------------------------------------------------------

    @app.get("/api/vna/defaults")
    def get_vna_defaults() -> VnaDefaults:
        """Starting VNA settings (the last run's, if any) and the VNA limits."""
        loaded = last_settings.load("vna", VnaRunSettings)
        return VnaDefaults(
            settings=loaded.settings,
            settings_source=loaded.source,
            settings_note=loaded.note,
            limits=vna_runner.limits,
            instrument_mode=config.instrument_mode,
            vna_address_configured=bool(config.vna_address),
            data_dir=_relative_to_project(config.data_dir),
        )

    @app.post("/api/vna/preview")
    def post_vna_preview(settings: VnaRunSettings) -> VnaPreview:
        """Planned fields and Aux Out voltages, duration, limit problems, warnings.

        422 if the settings' Oe/V disagrees with ``.env``.
        """
        try:
            return preview_vna_run(settings, vna_runner.limits)
        except SupplyResolutionError as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, exc.errors
            ) from exc

    @app.get("/api/vna/instruments")
    def get_vna_instruments() -> InstrumentsStatus:
        """Instrument mode, addresses and identification strings (VNA mode)."""
        addresses = {
            "lockin": config.sr830_address,
            "field_meter": config.lakeshore_address,
            "vna": config.vna_address or "(FMR_VNA_ADDRESS not set)",
        }
        try:
            identities = vna_runner.identify()
            error = None
        except RunConflictError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        except Exception as exc:
            logger.exception("VNA instrument identification failed")
            identities = {}
            error = f"{type(exc).__name__}: {exc}"
        return InstrumentsStatus(
            mode=config.instrument_mode,
            instruments=[
                InstrumentInfo(
                    role=role,
                    address=address,
                    identity=identities.get(role),
                    error=error,
                )
                for role, address in addresses.items()
            ],
        )

    @app.post("/api/vna/runs", status_code=status.HTTP_201_CREATED)
    def post_vna_run(settings: VnaRunSettings) -> VnaRunStatus:
        """Start a VNA run (422 if unsafe or a file exists; 409 as for /api/runs)."""
        try:
            started = vna_runner.start(settings)
        except VnaRunSettingsError as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, exc.errors
            ) from exc
        except NonlinearConfirmationError as exc:
            raise _confirmation_needed(exc) from exc
        except RunConflictError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        last_settings.save("vna", settings)
        return started

    @app.get("/api/vna/runs/latest")
    def get_latest_vna_run() -> VnaRunStatus:
        """The most recent VNA run (404 if none has started)."""
        run_id = vna_runner.latest_run_id()
        if run_id is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no VNA run has started")
        return vna_runner.status(run_id)

    @app.get("/api/vna/runs/{run_id}")
    def get_vna_run(run_id: str) -> VnaRunStatus:
        """VNA run state and per-field trace summaries."""
        try:
            return vna_runner.status(run_id)
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown run") from exc

    @app.post("/api/vna/runs/{run_id}/stop", status_code=status.HTTP_202_ACCEPTED)
    def post_vna_stop(run_id: str) -> VnaRunStatus:
        """Stop the run after the VNA output is off and the field is ramped down."""
        try:
            vna_runner.stop(run_id)
            return vna_runner.status(run_id)
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown run") from exc

    @app.get("/api/vna/runs/{run_id}/traces/{index}")
    def get_vna_trace(
        run_id: str,
        index: Annotated[int, PathParam(ge=0, le=100_000)],
        max_points: Annotated[int, Query(ge=1, le=MAX_TRACE_PREVIEW_POINTS)] = 2000,
        s_parameter: SParameter | None = None,
    ) -> VnaTrace:
        """One measured trace of one S-parameter, decimated for plotting.

        ``s_parameter`` defaults to the run's first S-parameter.
        """
        try:
            return vna_runner.trace(run_id, index, max_points, s_parameter)
        except KeyError as exc:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                "unknown run, trace not measured yet, or S-parameter not measured",
            ) from exc

    app.mount(
        "/vendor",
        RevalidatedStaticFiles(directory=WEB_DIR / "vendor", check_dir=False),
        name="vendor",
    )
    app.mount("/", RevalidatedStaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


app = create_app()
