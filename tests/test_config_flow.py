"""Setup screens."""

import pytest
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tariefplatform.api import normalize_url
from custom_components.tariefplatform.const import DOMAIN

from .conftest import DYNAMIC, FIXED, URL


@pytest.fixture
def step(hass):
    async def _step(result, **data):
        return await hass.config_entries.flow.async_configure(result["flow_id"], data)

    return _step


@pytest.fixture
async def start(hass):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})


async def test_dynamic(hass, server, start, step):
    r = await step(start, name="Thuis", electricity="dynamic", feedin=True, gas="dynamic")
    assert r["step_id"] == "server"
    assert r["data_schema"]({})["url"] == "https://cloud.ecowe.nl"
    r = await step(r, url="prices.test/v1/")
    assert r["step_id"] == "electricity_dynamic"
    options = [k for k in r["data_schema"].schema if k == "supplier"]
    assert options
    r = await step(r, supplier="tibber", resolution="auto", feedin_vat=True)
    assert r["step_id"] == "gas_dynamic"
    suggested = next(k for k in r["data_schema"].schema if k == "gas_supplier")
    assert suggested.description["suggested_value"] == "tibber"
    r = await step(r, gas_supplier="tibber")
    await hass.async_block_till_done()
    assert r["type"] is FlowResultType.CREATE_ENTRY
    assert r["title"] == "Thuis" and r["data"] == DYNAMIC


async def test_fixed(hass, server, start, step, freezer):
    freezer.move_to("2026-12-24T12:00:00+00:00")
    r = await step(start, name="Thuis", electricity="fixed", feedin=True, gas="variable")
    assert r["step_id"] == "electricity_own"
    keys = ("price_normal", "price_low", "low_start", "low_end", "low_weekend", "feedin_price", "feedin_cost")
    r = await step(r, **{k: FIXED[k] for k in keys})
    r = await step(r, price_gas=1.40)
    assert r["data"] == FIXED
    assert server.mock.call_count == 0


async def test_errors_and_recovery(hass, server, start, step):
    r = await step(start, name="x", electricity="none", feedin=False, gas="none")
    assert r["errors"] == {"base": "no_contract"}
    r = await step(r, name="x", electricity="dynamic", feedin=True, gas="none")
    assert (await step(r, url="ftp://x"))["errors"] == {"url": "invalid_url"}
    server.down()
    assert (await step(r, url=URL))["errors"] == {"base": "cannot_connect"}
    server.snapshot["schema"] = 2
    server.up()
    assert (await step(r, url=URL))["errors"] == {"base": "unsupported_server"}
    server.snapshot["schema"] = 1
    server.up()
    r = await step(r, url=URL)
    r = await step(r, supplier="own", resolution="60", feedin_vat=True)
    assert r["errors"] == {"markup": "markup_needed", "feedin_adjustment": "adjustment_needed"}
    # "raadsel" uses a feed-in rule nobody knows.
    r = await step(r, supplier="raadsel", resolution="60", feedin_vat=True)
    assert r["errors"] == {"feedin_adjustment": "adjustment_needed"}
    r = await step(r, supplier="own", markup=0.02, feedin_adjustment=0, resolution="60", feedin_vat=True)
    assert r["type"] is FlowResultType.CREATE_ENTRY
    assert "supplier" not in r["data"]


async def test_reconfigure_from_dynamic_to_fixed(hass, server, setup, step):
    entry = await setup(DYNAMIC)
    r = await entry.start_reconfigure_flow(hass)
    r = await step(r, electricity="fixed", feedin=False, gas="none")
    r = await step(r, price_normal=0.28, low_start="23:00:00", low_end="07:00:00", low_weekend=True)
    await hass.async_block_till_done()
    assert r["reason"] == "reconfigure_successful"
    assert "url" not in entry.data and entry.title == "Energie"
    assert float(hass.states.get("sensor.energie_electricity_price").state) == 0.28


async def test_unchanged_price_keeps_its_tax_year(hass, server, setup, step):
    entry = await setup(FIXED, "2027-02-01T12:00:00+00:00")
    r = await entry.start_reconfigure_flow(hass)
    r = await step(r, electricity="fixed", feedin=False, gas="fixed")
    r = await step(
        r, price_normal=0.30, price_low=0.26, low_start="21:00:00", low_end="07:00:00", low_weekend=True
    )
    r = await step(r, price_gas=1.35)
    await hass.async_block_till_done()
    assert (entry.data["year_electricity"], entry.data["year_gas"]) == (2026, 2027)


@pytest.mark.parametrize(
    ("given", "result"),
    [
        ("prices.test", "https://prices.test"),
        ("http://192.168.1.5:8080/", "http://192.168.1.5:8080"),
        ("https://x.nl/tarieven/v1/", "https://x.nl/tarieven"),
    ],
)
def test_address(given, result):
    assert normalize_url(given) == result
