"""HTTP routes for the field calibration (``calibration.html``).

Every result comes from :mod:`app.calibration_run` and :mod:`app.field_fit`;
this module only routes and maps errors to status codes.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from fastapi import Path as PathParam

from app.calibration_models import (
    CALIBRATION_FILE_PATTERN,
    CalibrationDefaults,
    CalibrationPreview,
    CalibrationStatus,
    FieldCalibration,
    FieldCalibrationSettings,
    SavedCalibrations,
)
from app.calibration_run import (
    CalibrationConflictError,
    CalibrationRunner,
    CalibrationSettingsError,
)
from app.last_settings import LastSettingsStore
from app.models import MagnetSupply
from app.run_guard import RunConflictError


def calibration_router(
    runner: CalibrationRunner,
    instrument_mode: Literal["simulated", "hardware"],
    last_settings: LastSettingsStore | None = None,
) -> APIRouter:
    """Return the ``/api/calibration`` routes for ``runner``.

    ``last_settings`` remembers each started calibration's settings and
    serves them as the window's starting values.
    """
    remembered = last_settings or LastSettingsStore(None, runner.limits.magnet)
    router = APIRouter(prefix="/api/calibration")

    @router.get("/defaults")
    def get_defaults() -> CalibrationDefaults:
        """Starting settings (the last calibration's, if any) and the fit limit."""
        loaded = remembered.load("calibration", FieldCalibrationSettings)
        return CalibrationDefaults(
            settings=loaded.settings,
            settings_source=loaded.source,
            settings_note=loaded.note,
            fit_limit_oe=runner.limits.magnet.linear_field_limit_oe,
            instrument_mode=instrument_mode,
        )

    @router.post("/preview")
    def post_preview(settings: FieldCalibrationSettings) -> CalibrationPreview:
        """Planned voltages and fields, time per pass and limit problems."""
        return runner.preview(settings)

    @router.get("/saved")
    def get_saved(supply: MagnetSupply = "single") -> SavedCalibrations:
        """This supply's saved calibrations and centre passes, newest first."""
        return runner.store.saved(supply)

    @router.get("/saved/{file_name}")
    def get_saved_calibration(
        file_name: Annotated[str, PathParam(pattern=CALIBRATION_FILE_PATTERN)],
    ) -> FieldCalibration:
        """One saved calibration with its paired points (404 if missing)."""
        try:
            return runner.store.load_calibration(file_name)
        except FileNotFoundError as exc:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "no such calibration"
            ) from exc

    @router.get("/latest")
    def get_latest(supply: MagnetSupply = "single") -> FieldCalibration:
        """The newest calibration for ``supply`` (404 if there is none)."""
        calibrations = runner.store.saved(supply).calibrations
        if not calibrations:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, f"no calibration for the {supply} supply yet"
            )
        name = calibrations[0].file_name.split("/")[-1]
        return runner.store.load_calibration(name)

    @router.post("/runs", status_code=status.HTTP_201_CREATED)
    def post_run(settings: FieldCalibrationSettings) -> CalibrationStatus:
        """Start a calibration.

        422 if unsafe or no centre pass can be loaded; 409 if a run is active.
        """
        try:
            started = runner.start(settings)
        except CalibrationSettingsError as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, exc.errors
            ) from exc
        except RunConflictError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        remembered.save("calibration", settings)
        return started

    @router.get("/runs/latest")
    def get_latest_run() -> CalibrationStatus:
        """The most recent calibration run (404 if none has started)."""
        run_id = runner.latest_run_id()
        if run_id is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no calibration has started")
        return runner.status(run_id)

    @router.get("/runs/{run_id}")
    def get_run(
        run_id: str, since: Annotated[int, Query(ge=0, le=1_000_000)] = 0
    ) -> CalibrationStatus:
        """Run state, the readings after index ``since``, and the result."""
        try:
            return runner.status(run_id, since)
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown run") from exc

    @router.post("/runs/{run_id}/continue", status_code=status.HTTP_202_ACCEPTED)
    def post_continue(run_id: str) -> CalibrationStatus:
        """The probe is in place: measure the next pass (409 if not waiting)."""
        try:
            runner.proceed(run_id)
            return runner.status(run_id)
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown run") from exc
        except CalibrationConflictError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    @router.post("/runs/{run_id}/stop", status_code=status.HTTP_202_ACCEPTED)
    def post_stop(run_id: str) -> CalibrationStatus:
        """Stop after the magnet is ramped to 0 V."""
        try:
            runner.stop(run_id)
            return runner.status(run_id)
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown run") from exc

    return router
