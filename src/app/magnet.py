"""Magnet supply resolution and the linear-field warning, shared by both modes.

The Aux Out conversion (Oe/V) and the largest allowed field belong to the
supply setup (one Kepco supply or two) and are set in ``.env``, not on the
page. Lock-in and VNA runs both pass their settings through
:func:`resolve_supply` before anything is planned or checked.
"""

from collections.abc import Iterable

from pydantic import ValidationError

from app.models import MagnetConfig, RunSettings
from app.vna_models import VnaRunSettings

_SAME_OE_PER_V = 1e-9


class SupplyResolutionError(ValueError):
    """The settings' conversion disagrees with ``.env``, or no longer validate."""

    def __init__(self, errors: list[str]) -> None:
        """Keep every problem so the API can report them together."""
        super().__init__("; ".join(errors))
        self.errors = errors


class NonlinearConfirmationError(Exception):
    """A run goes above the linear field limit without ``confirm_nonlinear``."""

    def __init__(self, warnings: list[str]) -> None:
        """Keep the warnings so the page can show them in its dialog."""
        super().__init__("; ".join(warnings))
        self.warnings = warnings


def resolve_supply[S: (RunSettings, VnaRunSettings)](
    settings: S, magnet: MagnetConfig
) -> S:
    """Return ``settings`` with the Oe/V of the chosen supply from ``.env``.

    A client that sends ``field_per_volt_oe`` must send the configured value;
    anything else is refused rather than silently replaced. The settings are
    validated again, since the field step check depends on the conversion.

    Raises:
        SupplyResolutionError: on a mismatching conversion, or if the settings
            are invalid with the configured conversion.
    """
    cal = settings.calibration
    expected = magnet.supply(cal.magnet_supply).field_per_volt_oe
    if (
        "field_per_volt_oe" in cal.model_fields_set
        and abs(cal.field_per_volt_oe - expected) > _SAME_OE_PER_V
    ):
        raise SupplyResolutionError(
            [
                f"calibration.field_per_volt_oe {cal.field_per_volt_oe} Oe/V does "
                f"not match the {cal.magnet_supply} supply's {expected} Oe/V; the "
                "conversion is set in .env"
            ]
        )
    data = settings.model_dump()
    data["calibration"]["field_per_volt_oe"] = expected
    try:
        return type(settings).model_validate(data)
    except ValidationError as exc:
        raise SupplyResolutionError(
            [str(e["msg"]) for e in exc.errors(include_url=False)]
        ) from exc


def nonlinear_field_warnings(
    fields_oe: Iterable[float], magnet: MagnetConfig
) -> list[str]:
    """Return one warning if any planned field is above the linear limit.

    Args:
        fields_oe: Nominal fields the run will set (signs ignored).
        magnet: Supplies the linear limit.

    Returns:
        An empty list, or one message naming how many fields and the highest.
    """
    limit = magnet.linear_field_limit_oe
    above = [abs(f) for f in fields_oe if abs(f) > limit]
    if not above:
        return []
    return [
        f"{len(above)} planned field(s) go above {limit:.0f} Oe (up to "
        f"{max(above):.0f} Oe). The gaussmeter-to-sample field calibration is "
        "not linear there, so the field at the sample may be off."
    ]
