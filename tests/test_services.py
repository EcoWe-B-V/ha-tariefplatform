"""What other systems get from this integration."""

from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.exceptions import ServiceValidationError

from custom_components.tariefplatform.const import DOMAIN
from custom_components.tariefplatform.pricing import Period, find_plan, resample

from .conftest import DYNAMIC, FIXED

START = datetime(2026, 12, 24, 12, tzinfo=UTC)


@pytest.fixture
def ask(hass):
    async def _ask(action, **data):
        return await hass.services.async_call(DOMAIN, action, data, blocking=True, return_response=True)

    return _ask


@pytest.mark.parametrize("contract", [DYNAMIC, FIXED])
async def test_same_form_for_every_contract(hass, server, setup, ask, contract):
    await setup(contract)
    answer = await ask("get_prices")
    first, last = answer["prices"][0], answer["prices"][-1]
    assert first["start"] == "2026-12-24T16:07:00+01:00"  # now
    assert first["end"] == "2026-12-24T16:15:00+01:00"
    assert last["end"] == answer["known_until"] == "2026-12-26T00:00:00+01:00"
    assert first["price"] == float(hass.states.get("sensor.energie_electricity_price").state)
    assert first["feedin"] == float(hass.states.get("sensor.energie_feed_in_price").state)
    assert not any(p["is_forecast"] for p in answer["prices"])
    raw = hass.states.get("sensor.energie_electricity_price").attributes
    assert len(raw["raw_today"]) == len(raw["raw_tomorrow"]) == 96
    assert raw["tomorrow_valid"] is True


async def test_fixed_contract_knows_the_low_tariff(hass, server, setup, ask):
    await setup(FIXED)
    answer = await ask("get_prices", start="2026-12-24 22:00", end="2026-12-25 08:00", resolution=60)
    assert [p["price"] for p in answer["prices"]] == [0.30] + [0.26] * 8 + [0.30]


async def test_forecast_follows_known_prices(hass, server, setup, ask):
    await setup(DYNAMIC)
    answer = await ask("get_prices", include_forecast=True, resolution=30, utc=True)
    prices = answer["prices"]
    assert prices[0]["start"] == "2026-12-24T15:30:00Z"  # first complete half hour
    assert all(a["end"] == b["start"] for a, b in zip(prices, prices[1:], strict=False))
    forecast = [p for p in prices if p["is_forecast"]]
    assert forecast[0]["start"] == answer["known_until"] == "2026-12-25T23:00:00Z"
    assert forecast[0]["low"] < forecast[0]["price"] < forecast[0]["high"]
    assert forecast[0]["feedin"] == pytest.approx(0.1 * 1.21 - 0.018, abs=1e-4)


async def test_charge_a_car_before_seven(hass, server, setup, ask):
    await setup(DYNAMIC)
    window = {"earliest": "2026-12-24 18:00", "latest": "2026-12-25 07:00"}
    plan = await ask("find_period", duration="03:10:00", **window)
    # Prices rise during a UTC day, so 01:00 local time is the cheapest start.
    assert (plan["start"], plan["end"]) == ("2026-12-25T01:00:00+01:00", "2026-12-25T04:10:00+01:00")
    assert plan["found"] and not plan["active"] and not plan["uses_forecast"]
    assert plan["average_price"] < float(hass.states.get("sensor.energie_electricity_price").state)
    too_long = await ask("find_period", duration={"hours": 14}, **window)
    assert too_long == {"found": False, "active": False, "periods": []}


async def test_discharge_a_battery_at_the_best_feedin_price(hass, server, setup, ask):
    await setup(DYNAMIC)
    plan = await ask(
        "find_period", duration="02:00:00", price="feedin", latest="2026-12-25 00:00", consecutive=False
    )
    assert plan["periods"] == [{"start": "2026-12-24T22:00:00+01:00", "end": "2026-12-25T00:00:00+01:00"}]


async def test_which_contract(hass, server, setup, ask):
    with pytest.raises(Exception, match="get_prices"):
        await ask("get_prices")
    first = await setup(DYNAMIC)
    second = await setup(FIXED)
    with pytest.raises(ServiceValidationError) as err:
        await ask("get_prices")
    assert err.value.translation_key == "choose_entry"
    for entry in (first, second):
        assert (await ask("get_prices", config_entry=entry.entry_id))["prices"]
    with pytest.raises(ServiceValidationError):
        await ask("get_prices", config_entry=first.entry_id, start="2026-12-25", end="2026-12-24")
    assert await hass.config_entries.async_unload(first.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await ask("get_prices", config_entry=first.entry_id)
    assert err.value.translation_key == "not_loaded"


def series(*prices, minutes=15):
    step = timedelta(minutes=minutes)
    return [Period(START + i * step, START + (i + 1) * step, p, -p, p) for i, p in enumerate(prices)]


def test_plan_can_start_halfway():
    # 20 minutes: 5 minutes of the 2 before the 1 costs less than 5 of the 3 after it.
    plan = find_plan(series(9, 2, 1, 3), timedelta(minutes=20), lambda p: p.price)
    assert plan.blocks == [(START + timedelta(minutes=25), START + timedelta(minutes=45))]
    assert plan.average == pytest.approx((5 * 2 + 15 * 1) / 20)


def test_plan_in_parts_and_highest():
    prices = series(5, 1, 5, 1, 5)
    q = timedelta(minutes=15)
    plan = find_plan(prices, 2 * q, lambda p: p.price, consecutive=False)
    assert plan.blocks == [(START + q, START + 2 * q), (START + 3 * q, START + 4 * q)]
    assert find_plan(prices, q, lambda p: p.price, highest=True).blocks[0][0] == START
    gap = [prices[0], prices[2]]
    assert find_plan(gap, 2 * q, lambda p: p.price) is None  # no plan across missing prices


def test_resample():
    hour = resample(series(1, 2, 3, 4), 60)
    assert [(p.start, p.price, p.feedin) for p in hour] == [(START, 2.5, -2.5)]
    assert [p.price for p in resample(series(1, 2, minutes=60), 30)] == [1, 1, 2, 2]
    assert resample(series(1, 2, 3), 60) == []  # incomplete hour


async def test_times_are_whole_minutes(hass, server, setup, ask):
    await setup(FIXED, "2026-12-24T15:07:41.123456+00:00")
    plan = await ask("find_period", duration="01:00:00")
    assert plan["start"] == "2026-12-24T23:00:00+01:00"
    assert (await ask("get_prices"))["prices"][0]["start"] == "2026-12-24T16:07:00+01:00"
