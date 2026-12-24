"""Price sensors."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import CURRENCY_EURO, EntityCategory, UnitOfEnergy, UnitOfVolume
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ELECTRICITY,
    CONF_FEEDIN,
    CONF_GAS,
    CONF_PRICE_LOW,
    CONF_TARIFF_SENSOR,
    CONTRACT_DYNAMIC,
    CONTRACT_NONE,
    DOMAIN,
)
from .coordinator import TariefplatformConfigEntry, TariefplatformCoordinator
from .pricing import NL, Period, average

PARALLEL_UPDATES = 0

EUR_KWH = f"{CURRENCY_EURO}/{UnitOfEnergy.KILO_WATT_HOUR}"
EUR_M3 = f"{CURRENCY_EURO}/{UnitOfVolume.CUBIC_METERS}"

# What the DSMR and HomeWizard integrations report. In the Netherlands 1 is low.
LOW_STATES = {"low", "1"}
NORMAL_STATES = {"normal", "2"}


@dataclass(frozen=True, kw_only=True)
class TariffSensorDescription(SensorEntityDescription):
    """A sensor and how to calculate it."""

    value: Callable[[TariffSensor, datetime], float | datetime | str | None]
    attributes: Callable[[TariffSensor, datetime], dict[str, Any]] | None = None
    exists: Callable[[Mapping[str, Any]], bool]


def _day(sensor: TariffSensor, now: datetime, ahead: int = 0) -> list[Period]:
    """Prices of a Dutch calendar day, for every type of contract."""
    day = now.astimezone(NL).date() + timedelta(days=ahead)
    start = datetime.combine(day, time(), NL).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(), NL).astimezone(UTC)
    return sensor.calculator.periods(start, end)


def _rows(periods: list[Period], value: Callable[[Period], float | None]) -> list[dict[str, Any]]:
    return [
        {
            "start": dt_util.as_local(p.start).isoformat(),
            "end": dt_util.as_local(p.end).isoformat(),
            "value": round(found, 5),
        }
        for p in periods
        if (found := value(p)) is not None
    ]


def _price_lists(value: Callable[[Period], float | None]):
    """Price lists in the form of the Nord Pool integration.

    Many charging and battery integrations, cards and templates read this form.
    """

    def attributes(sensor: TariffSensor, now: datetime) -> dict[str, Any]:
        tomorrow = _rows(_day(sensor, now, 1), value)
        return {
            "raw_today": _rows(_day(sensor, now), value),
            "raw_tomorrow": tomorrow,
            "tomorrow_valid": bool(tomorrow),
        }

    return attributes


def _forecast(sensor: TariffSensor, now: datetime) -> dict[str, Any]:
    hours = [h for h in sensor.calculator.forecast if h.start > now]
    snapshot = sensor.coordinator.snapshot or {}
    return {
        "is_forecast": True,
        "day": hours[0].start.astimezone(NL).date().isoformat() if hours else None,
        "days": snapshot.get("forecast", {}).get("days", {}),
        "raw_forecast": [
            {
                "start": dt_util.as_local(h.start).isoformat(),
                "end": dt_util.as_local(h.end).isoformat(),
                "value": round(h.price, 5),
                "low": round(h.low, 5),
                "high": round(h.high, 5),
            }
            for h in hours
        ],
    }


def _status(sensor: TariffSensor, now: datetime) -> str:
    if sensor.coordinator.server_error is not None:
        return "offline"
    snapshot, data = sensor.coordinator.snapshot or {}, sensor.config
    states = []
    if data[CONF_ELECTRICITY] == CONTRACT_DYNAMIC:
        states.append(snapshot["electricity"]["today"]["status"])
    if data[CONF_GAS] == CONTRACT_DYNAMIC:
        states.append(snapshot["gas"]["status"])
    for state in ("unavailable", "stale", "fallback"):
        if state in states:
            return state
    return "ok"


def _dynamic(config: Mapping[str, Any]) -> bool:
    return config[CONF_ELECTRICITY] == CONTRACT_DYNAMIC


def _cheapest(sensor: TariffSensor, now: datetime) -> datetime | None:
    return sensor.calculator.cheapest_start(now)


SENSORS = (
    TariffSensorDescription(
        key="electricity_price",
        translation_key="electricity_price",
        native_unit_of_measurement=EUR_KWH,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=4,
        value=lambda s, now: s.calculator.electricity(now, s.meter_low),
        attributes=_price_lists(lambda slot: slot.price),
        exists=lambda c: c[CONF_ELECTRICITY] != CONTRACT_NONE,
    ),
    TariffSensorDescription(
        key="feedin_price",
        translation_key="feedin_price",
        native_unit_of_measurement=EUR_KWH,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=4,
        value=lambda s, now: s.calculator.feedin(now),
        attributes=_price_lists(lambda p: p.feedin),
        exists=lambda c: c[CONF_ELECTRICITY] != CONTRACT_NONE and c[CONF_FEEDIN],
    ),
    TariffSensorDescription(
        key="gas_price",
        translation_key="gas_price",
        native_unit_of_measurement=EUR_M3,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=4,
        value=lambda s, now: s.calculator.gas(now),
        attributes=lambda s, now: (
            {"from_earlier_day": s.calculator.gas_is_old(now)}
            if s.config[CONF_GAS] == CONTRACT_DYNAMIC
            else {}
        ),
        exists=lambda c: c[CONF_GAS] != CONTRACT_NONE,
    ),
    TariffSensorDescription(
        key="market_price",
        translation_key="market_price",
        native_unit_of_measurement=EUR_KWH,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=4,
        entity_registry_enabled_default=False,
        value=lambda s, now: slot.market if (slot := s.calculator.slot(now)) else None,
        exists=_dynamic,
    ),
    TariffSensorDescription(
        key="average_today",
        translation_key="average_today",
        native_unit_of_measurement=EUR_KWH,
        suggested_display_precision=4,
        value=lambda s, now: average(_day(s, now), lambda slot: slot.price),
        exists=_dynamic,
    ),
    TariffSensorDescription(
        key="lowest_today",
        translation_key="lowest_today",
        native_unit_of_measurement=EUR_KWH,
        suggested_display_precision=4,
        value=lambda s, now: min((x.price for x in _day(s, now)), default=None),
        exists=_dynamic,
    ),
    TariffSensorDescription(
        key="highest_today",
        translation_key="highest_today",
        native_unit_of_measurement=EUR_KWH,
        suggested_display_precision=4,
        value=lambda s, now: max((x.price for x in _day(s, now)), default=None),
        exists=_dynamic,
    ),
    TariffSensorDescription(
        key="cheapest_block",
        translation_key="cheapest_block",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=_cheapest,
        exists=_dynamic,
    ),
    TariffSensorDescription(
        key="forecast",
        translation_key="forecast",
        native_unit_of_measurement=EUR_KWH,
        suggested_display_precision=3,
        value=lambda s, now: average(s.calculator.next_forecast_day(now), lambda hour: hour.price),
        attributes=_forecast,
        exists=_dynamic,
    ),
    TariffSensorDescription(
        key="status",
        translation_key="status",
        device_class=SensorDeviceClass.ENUM,
        options=["ok", "fallback", "stale", "unavailable", "offline"],
        entity_category=EntityCategory.DIAGNOSTIC,
        value=_status,
        exists=lambda c: CONTRACT_DYNAMIC in (c[CONF_ELECTRICITY], c[CONF_GAS]),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TariefplatformConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors that fit the contract."""
    async_add_entities(
        TariffSensor(entry.runtime_data, description)
        for description in SENSORS
        if description.exists(entry.data)
    )


class TariffSensor(CoordinatorEntity[TariefplatformCoordinator], SensorEntity):
    """One price."""

    entity_description: TariffSensorDescription
    _attr_has_entity_name = True
    # Long lists are for charts and automations, not for the database.
    _unrecorded_attributes = frozenset({"raw_today", "raw_tomorrow", "raw_forecast", "days"})

    def __init__(
        self,
        coordinator: TariefplatformCoordinator,
        description: TariffSensorDescription,
    ) -> None:
        """Tie the sensor to its contract."""
        super().__init__(coordinator)
        self.entity_description = description
        entry = coordinator.config_entry
        self.config = entry.data
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            entry_type=DeviceEntryType.SERVICE,
        )
        self._calculate()

    @property
    def calculator(self):
        """The current calculation."""
        return self.coordinator.data

    @property
    def meter_low(self) -> bool | None:
        """What the smart meter says about the tariff, if that is known."""
        entity_id = self.config.get(CONF_TARIFF_SENSOR)
        if not entity_id or (state := self.hass.states.get(entity_id)) is None:
            return None
        if state.state in LOW_STATES:
            return True
        return False if state.state in NORMAL_STATES else None

    async def async_added_to_hass(self) -> None:
        """Follow the tariff of the smart meter."""
        await super().async_added_to_hass()
        self._calculate()
        meter = self.config.get(CONF_TARIFF_SENSOR)
        if (
            meter
            and self.entity_description.key == "electricity_price"
            and self.config.get(CONF_PRICE_LOW) is not None
        ):

            @callback
            def _changed(_event: Event[EventStateChangedData]) -> None:
                self._handle_coordinator_update()

            self.async_on_remove(async_track_state_change_event(self.hass, meter, _changed))

    @callback
    def _handle_coordinator_update(self) -> None:
        self._calculate()
        super()._handle_coordinator_update()

    def _calculate(self) -> None:
        now = dt_util.utcnow()
        if self.hass is None:  # not added yet
            self._attr_native_value = None
            return
        value = self.entity_description.value(self, now)
        self._attr_native_value = round(value, 5) if isinstance(value, float) else value
        extra = self.entity_description.attributes
        self._attr_extra_state_attributes = extra(self, now) if extra else {}

    @property
    def available(self) -> bool:
        """Saved prices stay valid when the server is down."""
        return self._attr_native_value is not None

    @property
    def attribution(self) -> str | None:
        """The credits the price sources ask for."""
        if not self.coordinator.uses_server:
            return None
        credits = (self.coordinator.snapshot or {}).get("attribution", {})
        texts = [f"{source['text']} ({source['license']})" for source in credits.get("sources", [])]
        return " | ".join(texts) or None
