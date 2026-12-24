"""Diagnostics, without the address of the server."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant

from .coordinator import TariefplatformConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TariefplatformConfigEntry
) -> dict[str, Any]:
    """Return what the calculation is based on."""
    coordinator = entry.runtime_data
    snapshot = coordinator.snapshot or {}
    calculator = coordinator.data
    return {
        "config": async_redact_data(dict(entry.data), {CONF_URL}),
        "server_failed": coordinator.server_error is not None,
        "generated_at": snapshot.get("generated_at"),
        "electricity": {
            day: {key: block.get(key) for key in ("date", "status", "source")}
            for day, block in snapshot.get("electricity", {}).items()
        },
        "gas": snapshot.get("gas"),
        "markup": calculator.markup,
        "gas_markup": calculator.gas_markup,
        "resolution": calculator.resolution,
        "feedin_rule": calculator.feedin_rule,
        "prices": len(calculator.slots),
        "forecast_hours": len(calculator.forecast),
    }
