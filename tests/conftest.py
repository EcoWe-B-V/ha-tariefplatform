"""Shared fixtures. The answers come from the real server code with made-up prices."""

import json
from pathlib import Path

import pytest
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tariefplatform.const import DOMAIN

URL = "https://prices.test"
FIXTURES = Path(__file__).parent / "fixtures"
# Thursday 24 December 2026, 16:07 in the Netherlands.
NOW = "2026-12-24T15:07:00+00:00"


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Make Home Assistant load this integration."""


@pytest.fixture(autouse=True, scope="session")
def mock_bluetooth_adapters():
    """Replace a fixture of the test package that fails with newer Bluetooth libraries."""


class Server:
    """A server whose answers can be changed during a test."""

    def __init__(self, aioclient_mock) -> None:
        self.mock = aioclient_mock
        self.snapshot = json.loads((FIXTURES / "snapshot.json").read_text())
        self.suppliers = json.loads((FIXTURES / "suppliers.json").read_text())
        self.up()

    def up(self) -> None:
        self.mock.clear_requests()
        self.mock.get(f"{URL}/v1/snapshot", json=self.snapshot)
        self.mock.get(f"{URL}/v1/suppliers", json=self.suppliers)

    def down(self) -> None:
        self.mock.clear_requests()
        self.mock.get(f"{URL}/v1/snapshot", status=503)
        self.mock.get(f"{URL}/v1/suppliers", status=503)

    def supplier(self, supplier_id: str) -> dict:
        return next(s for s in self.suppliers["suppliers"] if s["id"] == supplier_id)


@pytest.fixture
def server(aioclient_mock) -> Server:
    return Server(aioclient_mock)


DYNAMIC = {
    "electricity": "dynamic",
    "feedin": True,
    "gas": "dynamic",
    "url": URL,
    "supplier": "tibber",
    "resolution": "auto",
    "feedin_vat": True,
    "gas_supplier": "tibber",
}
FIXED = {
    "electricity": "fixed",
    "feedin": True,
    "gas": "variable",
    "price_normal": 0.30,
    "price_low": 0.26,
    "low_start": "23:00:00",
    "low_end": "07:00:00",
    "low_weekend": True,
    "feedin_price": 0.09,
    "feedin_cost": 0.07,
    "year_electricity": 2026,
    "price_gas": 1.40,
    "year_gas": 2026,
}


@pytest.fixture
def setup(hass, freezer):
    """Set up a contract at a chosen moment."""

    async def _setup(data: dict, now: str = NOW) -> MockConfigEntry:
        await hass.config.async_set_time_zone("Europe/Amsterdam")
        hass.config.latitude, hass.config.longitude = 52.1, 5.2
        freezer.move_to(now)
        entry = MockConfigEntry(domain=DOMAIN, title="Energie", data=data)
        entry.add_to_hass(hass)
        assert await async_setup_component(hass, "homeassistant", {})
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return _setup
