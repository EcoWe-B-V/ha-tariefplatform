"""Electricity and gas prices for every Dutch contract."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import (
    TariefplatformConfigEntry,
    TariefplatformCoordinator,
    storage,
)
from .services import async_setup_services

PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: TariefplatformConfigEntry) -> bool:
    """Set up one contract."""
    coordinator = TariefplatformCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    @callback
    def _new_period(_now) -> None:
        """Switch to the next price on time, without asking the server."""
        coordinator.async_update_listeners()

    entry.async_on_unload(async_track_time_change(hass, _new_period, minute=(0, 15, 30, 45), second=0))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TariefplatformConfigEntry) -> bool:
    """Unload one contract."""
    ir.async_delete_issue(hass, DOMAIN, f"review_{entry.entry_id}")
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: TariefplatformConfigEntry) -> None:
    """Delete the saved prices."""
    await storage(hass, entry.entry_id).async_remove()
