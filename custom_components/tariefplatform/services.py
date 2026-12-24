"""Actions with which other systems read prices and make plans."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .const import CONF_ELECTRICITY, CONTRACT_NONE, DOMAIN
from .coordinator import TariefplatformConfigEntry
from .pricing import Period, find_plan, resample

ATTR_CONFIG_ENTRY = "config_entry"
ATTR_START = "start"
ATTR_END = "end"
ATTR_RESOLUTION = "resolution"
ATTR_FORECAST = "include_forecast"
ATTR_UTC = "utc"
ATTR_DURATION = "duration"
ATTR_EARLIEST = "earliest"
ATTR_LATEST = "latest"
ATTR_PRICE = "price"
ATTR_PREFER = "prefer"
ATTR_CONSECUTIVE = "consecutive"

SERVICE_GET_PRICES = "get_prices"
SERVICE_FIND_PERIOD = "find_period"

GET_PRICES_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY): cv.string,
        vol.Optional(ATTR_START): cv.datetime,
        vol.Optional(ATTR_END): cv.datetime,
        vol.Optional(ATTR_RESOLUTION): vol.All(vol.Coerce(int), vol.In([15, 30, 60])),
        vol.Optional(ATTR_FORECAST, default=False): cv.boolean,
        vol.Optional(ATTR_UTC, default=False): cv.boolean,
    }
)
FIND_PERIOD_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY): cv.string,
        vol.Required(ATTR_DURATION): cv.positive_time_period,
        vol.Optional(ATTR_EARLIEST): cv.datetime,
        vol.Optional(ATTR_LATEST): cv.datetime,
        vol.Optional(ATTR_PRICE, default="consumption"): vol.In(["consumption", "feedin"]),
        vol.Optional(ATTR_PREFER): vol.In(["lowest", "highest"]),
        vol.Optional(ATTR_CONSECUTIVE, default=True): cv.boolean,
        vol.Optional(ATTR_FORECAST, default=False): cv.boolean,
    }
)


def _entry(hass: HomeAssistant, call: ServiceCall) -> TariefplatformConfigEntry:
    """The chosen contract, or the only one with electricity."""
    entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data[CONF_ELECTRICITY] != CONTRACT_NONE
        and call.data.get(ATTR_CONFIG_ENTRY) in (None, entry.entry_id)
    ]
    if not entries:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_entry")
    if len(entries) > 1:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="choose_entry")
    if entries[0].state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_loaded")
    return entries[0]


def _moment(value: datetime | None) -> datetime | None:
    """Read a time without a zone as local time."""
    return dt_util.as_utc(value) if value else None


def _window(call: ServiceCall, start_key: str, end_key: str) -> tuple[datetime, datetime | None]:
    # Whole minutes give readable times in the answer.
    now = dt_util.utcnow().replace(second=0, microsecond=0)
    start = _moment(call.data.get(start_key)) or now
    end = _moment(call.data.get(end_key))
    if end is not None and end <= start:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="end_before_start")
    return start, end


def _local(value: datetime) -> str:
    return dt_util.as_local(value).isoformat()


def _zulu(value: datetime) -> str:
    """The only form that some systems, such as evcc, accept."""
    return dt_util.as_utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(period: Period, text: Callable[[datetime], str]) -> dict[str, Any]:
    def number(value: float | None) -> float | None:
        return None if value is None else round(value, 5)

    row = {
        "start": text(period.start),
        "end": text(period.end),
        "price": number(period.price),
        "feedin": number(period.feedin),
        "market": number(period.market),
        "is_forecast": period.is_forecast,
    }
    if period.is_forecast:
        row |= {"low": number(period.low), "high": number(period.high)}
    return row


@callback
def _get_prices(call: ServiceCall) -> ServiceResponse:
    entry = _entry(call.hass, call)
    start, end = _window(call, ATTR_START, ATTR_END)
    periods = entry.runtime_data.data.periods(start, end, call.data[ATTR_FORECAST])
    if minutes := call.data.get(ATTR_RESOLUTION):
        periods = resample(periods, minutes)
    known = [p.end for p in periods if not p.is_forecast]
    text = _zulu if call.data[ATTR_UTC] else _local
    return {
        "currency": "EUR",
        "unit": "EUR/kWh",
        "known_until": text(max(known)) if known else None,
        "prices": [_row(p, text) for p in periods],
    }


@callback
def _find_period(call: ServiceCall) -> ServiceResponse:
    entry = _entry(call.hass, call)
    start, end = _window(call, ATTR_EARLIEST, ATTR_LATEST)
    duration: timedelta = call.data[ATTR_DURATION]
    if not duration:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_duration")
    feedin = call.data[ATTR_PRICE] == "feedin"
    prefer = call.data.get(ATTR_PREFER) or ("highest" if feedin else "lowest")
    plan = find_plan(
        entry.runtime_data.data.periods(start, end, call.data[ATTR_FORECAST]),
        duration,
        (lambda p: p.feedin) if feedin else (lambda p: p.price),
        highest=prefer == "highest",
        consecutive=call.data[ATTR_CONSECUTIVE],
    )
    if plan is None:
        return {"found": False, "active": False, "periods": []}
    now = dt_util.utcnow()
    return {
        "found": True,
        "active": any(a <= now < b for a, b in plan.blocks),
        "start": _local(plan.blocks[0][0]),
        "end": _local(plan.blocks[-1][1]),
        "average_price": round(plan.average, 5),
        "uses_forecast": plan.uses_forecast,
        "periods": [{"start": _local(a), "end": _local(b)} for a, b in plan.blocks],
    }


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""
    for name, handler, schema in (
        (SERVICE_GET_PRICES, _get_prices, GET_PRICES_SCHEMA),
        (SERVICE_FIND_PERIOD, _find_period, FIND_PERIOD_SCHEMA),
    ):
        hass.services.async_register(DOMAIN, name, handler, schema, supports_response=SupportsResponse.ONLY)
