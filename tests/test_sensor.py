"""Prices in Home Assistant."""

from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.tariefplatform.const import DOMAIN
from custom_components.tariefplatform.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import DYNAMIC, FIXED, URL

TAX = 0.09161 * 1.21
PRICE, FEEDIN, GAS = (f"sensor.energie_{n}" for n in ("electricity_price", "feed_in_price", "gas_price"))
STATUS = "sensor.energie_price_status"


def value(hass, entity_id: str) -> float:
    return float(hass.states.get(entity_id).state)


def market(server, start: str) -> float:
    prices = server.snapshot["electricity"]["today"]["prices"]
    return next(p["market"] for p in prices if p["start"] == start)


async def tick(hass, freezer, now: datetime) -> None:
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_dynamic(hass, server, setup):
    entry = await setup(DYNAMIC)
    now = market(server, "2026-12-24T15:00:00Z")
    assert value(hass, PRICE) == pytest.approx(now * 1.21 + 0.018 + TAX, abs=1e-4)
    assert value(hass, FEEDIN) == pytest.approx(now * 1.21 - 0.018, abs=1e-4)
    assert value(hass, GAS) == pytest.approx(0.62 * 1.21 + 0.08 + 0.60066 * 1.21, abs=1e-4)
    state = hass.states.get(PRICE)
    assert state.attributes["unit_of_measurement"] == "€/kWh"
    assert len(state.attributes["raw_today"]) == 96
    assert len(state.attributes["raw_tomorrow"]) == 96
    assert state.attributes["raw_today"][0]["start"] == "2026-12-24T00:00:00+01:00"
    assert "Kiesbeter" in state.attributes["attribution"]
    assert "stroomprijsvoorspeller" in state.attributes["attribution"]
    assert hass.states.get(STATUS).state == "ok"
    assert "prices.test" not in str(await async_get_config_entry_diagnostics(hass, entry))


async def test_price_changes_exactly_on_the_quarter(hass, server, setup, freezer):
    await setup(DYNAMIC)
    requests = server.mock.call_count
    before = value(hass, PRICE)
    await tick(hass, freezer, datetime(2026, 12, 24, 15, 15, 0, 600000, tzinfo=UTC))
    assert value(hass, PRICE) != before
    expected = market(server, "2026-12-24T15:15:00Z") * 1.21 + 0.018 + TAX
    assert value(hass, PRICE) == pytest.approx(expected, abs=1e-4)
    assert server.mock.call_count - requests <= 1  # at most the normal fetch


async def test_hourly_supplier(hass, server, setup):
    await setup({**DYNAMIC, "supplier": "anwb", "gas_supplier": "anwb"})
    attributes = hass.states.get(PRICE).attributes
    assert len(attributes["raw_today"]) == 24
    quarters = [market(server, f"2026-12-24T15:{m}:00Z") for m in ("00", "15", "30", "45")]
    assert value(hass, PRICE) == pytest.approx(sum(quarters) / 4 * 1.21 + 0.018 + TAX, abs=1e-4)


async def test_own_markup_and_no_vat(hass, server, setup):
    data = {**DYNAMIC, "markup": 0.03, "feedin_adjustment": -0.01, "feedin_vat": False, "gas_markup": 0.1}
    del data["supplier"], data["gas_supplier"]
    await setup(data)
    now = market(server, "2026-12-24T15:00:00Z")
    assert value(hass, PRICE) == pytest.approx(now * 1.21 + 0.03 + TAX, abs=1e-4)
    assert value(hass, FEEDIN) == pytest.approx((now * 1.21 - 0.01) / 1.21, abs=1e-4)


async def test_server_outage_and_restart(hass, server, setup, freezer):
    entry = await setup(DYNAMIC)
    await tick(hass, freezer, dt_util.utcnow() + timedelta(seconds=10))  # save
    server.down()
    await tick(hass, freezer, dt_util.utcnow() + timedelta(minutes=16))
    assert hass.states.get(STATUS).state == "offline"
    assert value(hass, PRICE) > 0
    # Also after a restart during the outage, and into the next day.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert value(hass, PRICE) > 0
    await tick(hass, freezer, datetime(2026, 12, 25, 11, 0, 1, tzinfo=UTC))
    assert value(hass, PRICE) > 0
    assert hass.states.get(GAS).attributes["from_earlier_day"] is True
    # Once the known prices run out there is no made-up price.
    await tick(hass, freezer, datetime(2026, 12, 26, 11, 0, 1, tzinfo=UTC))
    assert hass.states.get(PRICE).state == "unavailable"
    assert hass.states.get(GAS).state == "unavailable"
    server.up()
    await tick(hass, freezer, datetime(2026, 12, 26, 11, 16, 0, tzinfo=UTC))
    assert hass.states.get(STATUS).state == "ok"


async def test_server_down_at_first_start(hass, server, setup):
    server.down()
    entry = await setup(DYNAMIC)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_forecast_is_separate(hass, server, setup):
    await setup(DYNAMIC)
    state = hass.states.get("sensor.energie_expected_electricity_price")
    first = state.attributes["raw_forecast"][0]
    assert state.attributes["is_forecast"] is True
    assert state.attributes["day"] == "2026-12-26"
    assert first["start"] == "2026-12-26T00:00:00+01:00"
    assert first["low"] < first["value"] < first["high"]
    assert first["value"] == pytest.approx(0.1 * 1.21 + 0.018 + TAX, abs=1e-4)
    new_year = [h for h in state.attributes["raw_forecast"] if h["start"].startswith("2027")]
    assert all(h["value"] == pytest.approx(0.121 + 0.018 + 0.08802 * 1.21, abs=1e-4) for h in new_year)


async def test_cheapest_block(hass, server, setup):
    await setup(DYNAMIC)
    # The made-up prices rise during a UTC day, so midnight UTC starts the best block.
    assert (
        hass.states.get("sensor.energie_start_of_cheapest_three_hours").state == "2026-12-25T00:00:00+00:00"
    )


async def test_fixed_needs_no_server(hass, server, setup, freezer):
    await setup(FIXED)
    assert server.mock.call_count == 0
    assert value(hass, PRICE) == 0.30
    assert value(hass, FEEDIN) == pytest.approx(0.02)
    assert value(hass, GAS) == 1.40
    assert hass.states.get(STATUS) is None
    assert "attribution" not in hass.states.get(PRICE).attributes
    await tick(hass, freezer, datetime(2026, 12, 24, 22, 0, 1, tzinfo=UTC))
    assert value(hass, PRICE) == 0.26  # 23:00


async def test_fixed_price_follows_the_energy_tax(hass, server, setup, freezer):
    await setup(FIXED, "2026-12-31T12:00:00+00:00")
    assert value(hass, PRICE) == 0.30
    await tick(hass, freezer, datetime(2027, 1, 1, 12, 0, 1, tzinfo=UTC))
    assert value(hass, PRICE) == pytest.approx(0.30 - 0.110848 + 0.106504, abs=1e-5)
    assert value(hass, GAS) == pytest.approx(1.40 - 0.726799 + 0.745699, abs=1e-5)


async def test_meter_decides_the_tariff(hass, server, setup):
    hass.states.async_set("sensor.meter", "1")
    await setup({**FIXED, "tariff_sensor": "sensor.meter"})
    assert value(hass, PRICE) == 0.26  # low, although it is Thursday afternoon
    hass.states.async_set("sensor.meter", "normal")
    await hass.async_block_till_done()
    assert value(hass, PRICE) == 0.30
    hass.states.async_set("sensor.meter", "unavailable")
    await hass.async_block_till_done()
    assert value(hass, PRICE) == 0.30  # back to the clock


async def test_only_useful_sensors(hass, server, setup):
    await setup({"electricity": "none", "feedin": False, "gas": "fixed", "price_gas": 1.2, "year_gas": 2026})
    assert [s.entity_id for s in hass.states.async_all("sensor")] == [GAS]


async def test_review_message(hass, server, setup, freezer):
    issues = ir.async_get(hass)
    entry = await setup(DYNAMIC)
    issue = f"review_{entry.entry_id}"
    assert issues.async_get_issue(DOMAIN, issue) is None
    for tariff in server.supplier("tibber")["tariffs"].values():
        tariff["review"] = True
    server.up()
    await tick(hass, freezer, datetime(2027, 1, 1, 12, 0, 1, tzinfo=UTC))
    assert issues.async_get_issue(DOMAIN, issue).translation_placeholders["supplier"] == "Tibber"


async def test_remove_cleans_up(hass, server, setup, hass_storage, freezer):
    entry = await setup(DYNAMIC)
    await tick(hass, freezer, dt_util.utcnow() + timedelta(seconds=10))
    assert f"{DOMAIN}.{entry.entry_id}" in hass_storage
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage


async def test_unchanged_answer_is_not_sent_again(hass, server, setup, freezer):
    server.mock.clear_requests()
    server.mock.get(f"{URL}/v1/suppliers", json=server.suppliers)
    server.mock.get(f"{URL}/v1/snapshot", json=server.snapshot, headers={"ETag": 'W/"abc"'})
    await setup(DYNAMIC)
    server.mock.clear_requests()
    server.mock.get(f"{URL}/v1/snapshot", status=304)
    await tick(hass, freezer, dt_util.utcnow() + timedelta(minutes=16))
    _, _, _, headers = server.mock.mock_calls[-1]
    assert headers["If-None-Match"] == 'W/"abc"'
    assert hass.states.get(STATUS).state == "ok"
    assert value(hass, PRICE) > 0
