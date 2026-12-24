"""Collects data from the server and remembers it during outages."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import ApiError, TariefplatformClient
from .const import (
    CONF_ELECTRICITY,
    CONF_FEEDIN,
    CONF_FEEDIN_ADJUSTMENT,
    CONF_GAS,
    CONF_GAS_MARKUP,
    CONF_GAS_SUPPLIER,
    CONF_MARKUP,
    CONF_SUPPLIER,
    CONTRACT_DYNAMIC,
    DOMAIN,
    FETCH_INTERVAL,
    SUPPLIERS_INTERVAL,
)
from .pricing import Calculator

_LOGGER = logging.getLogger(__name__)

type TariefplatformConfigEntry = ConfigEntry[TariefplatformCoordinator]


def storage(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Where the last answers of the server are kept."""
    return Store(hass, 1, f"{DOMAIN}.{entry_id}")


class TariefplatformCoordinator(DataUpdateCoordinator[Calculator]):
    """Keeps the calculator up to date."""

    config_entry: TariefplatformConfigEntry

    def __init__(self, hass: HomeAssistant, entry: TariefplatformConfigEntry) -> None:
        """Only dynamic contracts need the server."""
        self.uses_server = CONTRACT_DYNAMIC in (
            entry.data[CONF_ELECTRICITY],
            entry.data[CONF_GAS],
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=FETCH_INTERVAL if self.uses_server else None,
        )
        self.server_error: str | None = None
        self.snapshot: dict[str, Any] | None = None
        self._suppliers: dict[str, Any] = {}
        self._suppliers_at: datetime | None = None
        self._taxes: dict[str, dict[str, float]] = {}
        self._store = storage(hass, entry.entry_id)
        if self.uses_server:
            self._client = TariefplatformClient(async_get_clientsession(hass), entry.data[CONF_URL])

    async def _async_setup(self) -> None:
        """Start with what we knew before the restart."""
        if self.uses_server and (saved := await self._store.async_load()):
            self.snapshot = saved["snapshot"]
            self._suppliers = saved["suppliers"]
            self._taxes = saved["taxes"]

    async def _async_update_data(self) -> Calculator:
        """Fetch, and fall back to the saved data if that fails."""
        if self.uses_server:
            try:
                await self._fetch()
            except ApiError as err:
                if self.snapshot is None or not self._suppliers_ready():
                    raise UpdateFailed(f"Server not available: {err}") from err
                if self.server_error is None:
                    _LOGGER.warning("Server not available, using saved prices: %s", err)
                self.server_error = str(err)
            else:
                if self.server_error is not None:
                    _LOGGER.info("Server is available again")
                self.server_error = None
                self._store.async_delay_save(self._saved, 5)
        calculator = Calculator(
            self.config_entry.data,
            self.snapshot,
            self._suppliers,
            self._taxes,
            (self.hass.config.latitude, self.hass.config.longitude),
        )
        self._check_tariffs(calculator)
        return calculator

    def _saved(self) -> dict[str, Any]:
        return {
            "snapshot": self.snapshot,
            "suppliers": self._suppliers,
            "taxes": self._taxes,
        }

    def _needed_suppliers(self) -> set[str]:
        data = self.config_entry.data
        return {data.get(CONF_SUPPLIER), data.get(CONF_GAS_SUPPLIER)} - {None}

    def _suppliers_ready(self) -> bool:
        return self._needed_suppliers() <= self._suppliers.keys()

    async def _fetch(self) -> None:
        snapshot = await self._client.snapshot()
        now = dt_util.utcnow()
        if needed := self._needed_suppliers():
            old = (
                self._suppliers_at is None
                or now - self._suppliers_at > SUPPLIERS_INTERVAL
                or self._suppliers_at.date() != now.date()
            )
            if old:
                found = await self._client.suppliers()
                # A supplier that disappears from the server keeps its last tariffs.
                self._suppliers.update({k: found[k] for k in needed & found.keys()})
                self._suppliers_at = now
                if not self._suppliers_ready():
                    raise ApiError("supplier is unknown to the server")
        self.snapshot = snapshot
        for year, tax in snapshot["taxes"].items():
            self._taxes[year] = {
                "electricity": tax["electricity_incl_vat"],
                "gas": tax["gas_incl_vat"],
            }

    def _check_tariffs(self, calculator: Calculator) -> None:
        """Ask the user to check tariffs that were last checked in an earlier year."""
        data = self.config_entry.data
        used = []
        if data[CONF_ELECTRICITY] == CONTRACT_DYNAMIC:
            supplier = data.get(CONF_SUPPLIER)
            if data.get(CONF_MARKUP) is None:
                used.append((supplier, "electricity_markup"))
            if data.get(CONF_FEEDIN) and data.get(CONF_FEEDIN_ADJUSTMENT) is None:
                used.append((supplier, "feedin"))
        if data[CONF_GAS] == CONTRACT_DYNAMIC and data.get(CONF_GAS_MARKUP) is None:
            used.append((data.get(CONF_GAS_SUPPLIER), "gas_markup"))
        issue_id = f"review_{self.config_entry.entry_id}"
        names = {
            self._suppliers[supplier]["name"]
            for supplier, tariff in used
            if (calculator.tariff(supplier, tariff) or {}).get("review")
        }
        if names:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="review_tariffs",
                translation_placeholders={
                    "supplier": ", ".join(sorted(names)),
                    "entry": self.config_entry.title,
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
