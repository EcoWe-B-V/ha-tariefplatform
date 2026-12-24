"""Setup screens."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_NAME, CONF_URL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)
from homeassistant.util import dt as dt_util

from .api import ApiError, TariefplatformClient, UnsupportedServer, normalize_url
from .const import (
    CONF_ELECTRICITY,
    CONF_FEEDIN,
    CONF_FEEDIN_ADJUSTMENT,
    CONF_FEEDIN_COST,
    CONF_FEEDIN_PRICE,
    CONF_FEEDIN_VAT,
    CONF_GAS,
    CONF_GAS_MARKUP,
    CONF_GAS_SUPPLIER,
    CONF_LOW_END,
    CONF_LOW_START,
    CONF_LOW_WEEKEND,
    CONF_MARKUP,
    CONF_PRICE_GAS,
    CONF_PRICE_LOW,
    CONF_PRICE_NORMAL,
    CONF_RESOLUTION,
    CONF_SUPPLIER,
    CONF_TARIFF_SENSOR,
    CONF_YEAR_ELECTRICITY,
    CONF_YEAR_GAS,
    CONTRACT_DYNAMIC,
    CONTRACT_NONE,
    CONTRACTS,
    DEFAULT_URL,
    DOMAIN,
    OWN_PRICE,
    RESOLUTION_AUTO,
    SUPPLIER_OWN,
)
from .pricing import NL


def _money(low: float, high: float, unit: str) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=low,
            max=high,
            step="any",
            mode=NumberSelectorMode.BOX,
            unit_of_measurement=unit,
        )
    )


def _choice(options: list[str], key: str) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(options=options, translation_key=key, mode=SelectSelectorMode.DROPDOWN)
    )


class TariefplatformConfigFlow(ConfigFlow, domain=DOMAIN):
    """One flow for both setting up and changing a contract."""

    VERSION = 1

    def __init__(self) -> None:
        """Start empty."""
        self._data: dict[str, Any] = {}
        self._old: dict[str, Any] = {}
        self._suppliers: dict[str, Any] = {}

    # --- start -----------------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask which contracts there are."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_ELECTRICITY] == user_input[CONF_GAS] == CONTRACT_NONE:
                errors["base"] = "no_contract"
            else:
                self._data = dict(user_input)
                if user_input[CONF_ELECTRICITY] == CONTRACT_NONE:
                    self._data[CONF_FEEDIN] = False
                if CONTRACT_DYNAMIC in (
                    user_input[CONF_ELECTRICITY],
                    user_input[CONF_GAS],
                ):
                    return await self.async_step_server()
                return await self._electricity()
        schema: dict[Any, Any] = {}
        if self.source != SOURCE_RECONFIGURE:
            schema[vol.Required(CONF_NAME, default="Energie")] = TextSelector()
        schema |= {
            vol.Required(CONF_ELECTRICITY): _choice(CONTRACTS, "contract"),
            vol.Required(CONF_FEEDIN, default=False): BooleanSelector(),
            vol.Required(CONF_GAS): _choice(CONTRACTS, "contract"),
        }
        return self._form("user", schema, user_input, errors)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change an existing contract, with the current values filled in."""
        self._old = dict(self._get_reconfigure_entry().data)
        return await self.async_step_user()

    def _form(
        self,
        step: str,
        schema: dict[Any, Any],
        user_input: dict[str, Any] | None,
        errors: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(vol.Schema(schema), user_input or self._old),
            errors=errors or {},
            description_placeholders={"example": DEFAULT_URL},
        )

    # --- server ------------------------------------------------------------------

    async def async_step_server(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the server; dynamic prices come from there."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                url = normalize_url(user_input[CONF_URL])
                client = TariefplatformClient(async_get_clientsession(self.hass), url)
                await client.snapshot()
                self._suppliers = await client.suppliers()
            except ValueError:
                errors[CONF_URL] = "invalid_url"
            except UnsupportedServer:
                errors["base"] = "unsupported_server"
            except ApiError:
                errors["base"] = "cannot_connect"
            else:
                self._data[CONF_URL] = url
                return await self._electricity()
        return self._form(
            "server",
            {
                vol.Required(CONF_URL, default=DEFAULT_URL): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.URL)
                )
            },
            user_input,
            errors,
        )

    # --- electricity ---------------------------------------------------------------

    async def _electricity(self) -> ConfigFlowResult:
        contract = self._data[CONF_ELECTRICITY]
        if contract in OWN_PRICE:
            return await self.async_step_electricity_own()
        if contract == CONTRACT_DYNAMIC:
            return await self.async_step_electricity_dynamic()
        return await self._gas()

    async def async_step_electricity_own(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask the prices of a fixed or variable contract."""
        if user_input is not None:
            self._data |= user_input
            self._data[CONF_YEAR_ELECTRICITY] = self._price_year(
                user_input, CONF_YEAR_ELECTRICITY, (CONF_PRICE_NORMAL, CONF_PRICE_LOW)
            )
            return await self._gas()
        schema: dict[Any, Any] = {
            vol.Required(CONF_PRICE_NORMAL): _money(0, 5, "€/kWh"),
            vol.Optional(CONF_PRICE_LOW): _money(0, 5, "€/kWh"),
            vol.Required(CONF_LOW_START, default="23:00:00"): TimeSelector(),
            vol.Required(CONF_LOW_END, default="07:00:00"): TimeSelector(),
            vol.Required(CONF_LOW_WEEKEND, default=True): BooleanSelector(),
            vol.Optional(CONF_TARIFF_SENSOR): EntitySelector(EntitySelectorConfig(domain="sensor")),
        }
        if self._data[CONF_FEEDIN]:
            schema |= {
                vol.Required(CONF_FEEDIN_PRICE): _money(0, 5, "€/kWh"),
                vol.Required(CONF_FEEDIN_COST, default=0): _money(0, 5, "€/kWh"),
            }
        return self._form("electricity_own", schema, user_input)

    async def async_step_electricity_dynamic(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask the supplier, or the user's own markup."""
        errors: dict[str, str] = {}
        if user_input is not None:
            supplier = user_input[CONF_SUPPLIER]
            if user_input.get(CONF_MARKUP) is None and not self._has(supplier, "electricity_markup"):
                errors[CONF_MARKUP] = "markup_needed"
            if (
                self._data[CONF_FEEDIN]
                and user_input.get(CONF_FEEDIN_ADJUSTMENT) is None
                and not self._has(supplier, "feedin")
            ):
                errors[CONF_FEEDIN_ADJUSTMENT] = "adjustment_needed"
            if not errors:
                self._data |= user_input
                if supplier == SUPPLIER_OWN:
                    del self._data[CONF_SUPPLIER]
                return await self._gas()
        schema: dict[Any, Any] = {
            vol.Required(CONF_SUPPLIER): self._supplier_selector("electricity_markup"),
            vol.Optional(CONF_MARKUP): _money(-1, 1, "€/kWh"),
            vol.Required(CONF_RESOLUTION, default=RESOLUTION_AUTO): _choice(
                [RESOLUTION_AUTO, "15", "60"], "resolution"
            ),
        }
        if self._data[CONF_FEEDIN]:
            schema |= {
                vol.Optional(CONF_FEEDIN_ADJUSTMENT): _money(-1, 1, "€/kWh"),
                vol.Required(CONF_FEEDIN_VAT, default=True): BooleanSelector(),
            }
        return self._form("electricity_dynamic", schema, user_input or self._old_own(CONF_SUPPLIER), errors)

    # --- gas -----------------------------------------------------------------------

    async def _gas(self) -> ConfigFlowResult:
        contract = self._data[CONF_GAS]
        if contract in OWN_PRICE:
            return await self.async_step_gas_own()
        if contract == CONTRACT_DYNAMIC:
            return await self.async_step_gas_dynamic()
        return self._finish()

    async def async_step_gas_own(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask the price of a fixed or variable contract."""
        if user_input is not None:
            self._data |= user_input
            self._data[CONF_YEAR_GAS] = self._price_year(user_input, CONF_YEAR_GAS, (CONF_PRICE_GAS,))
            return self._finish()
        return self._form("gas_own", {vol.Required(CONF_PRICE_GAS): _money(0, 10, "€/m³")}, None)

    async def async_step_gas_dynamic(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask the supplier, or the user's own markup."""
        errors: dict[str, str] = {}
        if user_input is not None:
            supplier = user_input[CONF_GAS_SUPPLIER]
            if user_input.get(CONF_GAS_MARKUP) is None and not self._has(supplier, "gas_markup"):
                errors[CONF_GAS_MARKUP] = "markup_needed"
            else:
                self._data |= user_input
                if supplier == SUPPLIER_OWN:
                    del self._data[CONF_GAS_SUPPLIER]
                return self._finish()
        suggested = user_input or self._old_own(CONF_GAS_SUPPLIER)
        if CONF_GAS_SUPPLIER not in suggested and self._has(self._data.get(CONF_SUPPLIER), "gas_markup"):
            suggested = {**suggested, CONF_GAS_SUPPLIER: self._data[CONF_SUPPLIER]}
        return self._form(
            "gas_dynamic",
            {
                vol.Required(CONF_GAS_SUPPLIER): self._supplier_selector("gas_markup"),
                vol.Optional(CONF_GAS_MARKUP): _money(-1, 3, "€/m³"),
            },
            suggested,
            errors,
        )

    # --- helpers -------------------------------------------------------------------

    def _has(self, supplier: str | None, tariff: str) -> bool:
        return bool(self._suppliers.get(supplier, {}).get("tariffs", {}).get(tariff))

    def _old_own(self, key: str) -> dict[str, Any]:
        """Saved values, where no supplier was saved for an own markup."""
        contract = CONF_ELECTRICITY if key == CONF_SUPPLIER else CONF_GAS
        if self._old.get(contract) == CONTRACT_DYNAMIC and key not in self._old:
            return {**self._old, key: SUPPLIER_OWN}
        return self._old

    def _supplier_selector(self, tariff: str) -> SelectSelector:
        options = [
            SelectOptionDict(value=key, label=item["name"])
            for key, item in self._suppliers.items()
            if self._has(key, tariff)
        ]
        options.append(SelectOptionDict(value=SUPPLIER_OWN, label="Anders / other"))
        return SelectSelector(SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN))

    def _price_year(self, user_input: dict[str, Any], year_key: str, prices: tuple[str, ...]) -> int:
        """Remember the tax year of the prices, so later years can be corrected.

        Prices that were not touched keep their original year.
        """
        if year_key in self._old and all(user_input.get(key) == self._old.get(key) for key in prices):
            return self._old[year_key]
        return dt_util.utcnow().astimezone(NL).year

    def _finish(self) -> ConfigFlowResult:
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_reload_and_abort(self._get_reconfigure_entry(), data=self._data)
        name = self._data.pop(CONF_NAME)
        return self.async_create_entry(title=name, data=self._data)
