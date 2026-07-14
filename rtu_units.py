"""Explicit measurement-unit handling for RTU diagnostics.

The source dataset does not include field-confirmed units.  This module keeps
native readings usable for relative diagnostics without silently assigning SI
units, and exposes SI conversions only after the caller supplies an explicit,
confirmed configuration.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Iterable


@dataclass(frozen=True)
class UnitConfig:
    """Field-unit configuration for ``activePower`` and accumulated energy.

    ``UnitConfig()`` is intentionally unconfirmed.  Supplying unit names alone
    never enables conversion; callers must use :meth:`confirmed` (or the
    W/Wh convenience constructor) with positive scale factors.
    """

    units_confirmed: bool = False
    active_power_unit: str = "native"
    accumulated_energy_unit: str = "native"
    active_power_to_watts: float | None = None
    accumulated_energy_to_wh: float | None = None

    def __post_init__(self) -> None:
        scales = (self.active_power_to_watts, self.accumulated_energy_to_wh)
        if not self.units_confirmed:
            if any(scale is not None for scale in scales):
                raise ValueError("conversion scales require units_confirmed=True")
            return

        if not self.active_power_unit.strip() or not self.accumulated_energy_unit.strip():
            raise ValueError("confirmed unit names must be non-empty")
        if any(scale is None or not isfinite(scale) or scale <= 0 for scale in scales):
            raise ValueError("confirmed conversion scales must be finite and positive")

    @classmethod
    def confirmed(
        cls,
        *,
        active_power_unit: str,
        accumulated_energy_unit: str,
        active_power_to_watts: float,
        accumulated_energy_to_wh: float,
    ) -> "UnitConfig":
        """Build an explicitly confirmed field-unit configuration."""

        return cls(
            units_confirmed=True,
            active_power_unit=active_power_unit,
            accumulated_energy_unit=accumulated_energy_unit,
            active_power_to_watts=active_power_to_watts,
            accumulated_energy_to_wh=accumulated_energy_to_wh,
        )

    @classmethod
    def confirmed_w_wh(cls) -> "UnitConfig":
        """Reproduce the historical W/Wh interpretation after confirmation."""

        return cls.confirmed(
            active_power_unit="W",
            accumulated_energy_unit="Wh",
            active_power_to_watts=1.0,
            accumulated_energy_to_wh=1.0,
        )

    @property
    def meter_integral_comparison_enabled(self) -> bool:
        """Whether both measurements can be converted to comparable Wh."""

        return self.units_confirmed

    @property
    def mode(self) -> str:
        return "confirmed" if self.units_confirmed else "unconfirmed/native"

    @property
    def active_power_axis_label(self) -> str:
        if self.units_confirmed:
            return f"activePower ({self.active_power_unit})"
        return "activePower (native unit; field unit unconfirmed)"

    @property
    def power_time_label(self) -> str:
        if self.units_confirmed:
            return "energy (Wh, converted from confirmed field units)"
        return "activePower native-unit-hours (not validated energy)"


def meter_integral_record(
    *,
    counter_native_delta: float,
    integrated_power_native_hours: float,
    config: UnitConfig,
) -> dict[str, float | bool | None]:
    """Return native diagnostics and, only when confirmed, comparable Wh data."""

    record: dict[str, float | bool | None] = {
        "counter_energy_native_delta": float(counter_native_delta),
        "integrated_active_power_native_hours": float(integrated_power_native_hours),
        "meter_integral_comparison_enabled": config.meter_integral_comparison_enabled,
    }
    if not config.meter_integral_comparison_enabled:
        return record

    counter_wh = float(counter_native_delta) * float(config.accumulated_energy_to_wh)
    integrated_wh = (
        float(integrated_power_native_hours) * float(config.active_power_to_watts)
    )
    relative_error_pct = None
    if counter_wh != 0:
        relative_error_pct = (integrated_wh - counter_wh) / counter_wh * 100
    record.update(
        counter_energy_wh=counter_wh,
        integrated_energy_wh=integrated_wh,
        counter_energy_kwh=counter_wh / 1000,
        integrated_energy_kwh=integrated_wh / 1000,
        relative_error_pct=relative_error_pct,
    )
    return record


def assert_meter_integral_consistency(
    relative_errors_pct: Iterable[float],
    *,
    config: UnitConfig,
    max_abs_error_pct: float,
) -> bool:
    """Assert comparison tolerance only for explicitly confirmed units.

    Returns ``False`` when skipped and ``True`` when the confirmed-unit check
    ran successfully.  This makes the gating behavior directly testable.
    """

    if not config.meter_integral_comparison_enabled:
        return False
    errors = [float(value) for value in relative_errors_pct]
    if not errors:
        raise AssertionError("confirmed meter/integral comparison has no values")
    if any(not isfinite(value) or abs(value) >= max_abs_error_pct for value in errors):
        raise AssertionError(
            f"meter/integral relative error must be < {max_abs_error_pct}%"
        )
    return True
