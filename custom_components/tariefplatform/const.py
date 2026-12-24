"""Constants."""

from datetime import timedelta

DOMAIN = "tariefplatform"
SCHEMA_VERSION = 1
# Anyone can run their own server; this one is filled in for convenience.
DEFAULT_URL = "https://cloud.ecowe.nl"

FETCH_INTERVAL = timedelta(minutes=15)
SUPPLIERS_INTERVAL = timedelta(hours=12)

VAT = 0.21
# Energy tax per kWh and m3 including VAT, first bracket. The server adds newer years.
BUILTIN_TAXES = {
    "2026": {"electricity": 0.110848, "gas": 0.726799},
    "2027": {"electricity": 0.106504, "gas": 0.745699},
}

CONF_ELECTRICITY = "electricity"
CONF_GAS = "gas"
CONF_FEEDIN = "feedin"

CONTRACT_NONE = "none"
CONTRACT_FIXED = "fixed"
CONTRACT_VARIABLE = "variable"
CONTRACT_DYNAMIC = "dynamic"
CONTRACTS = [CONTRACT_FIXED, CONTRACT_VARIABLE, CONTRACT_DYNAMIC, CONTRACT_NONE]
OWN_PRICE = (CONTRACT_FIXED, CONTRACT_VARIABLE)

# Fixed and variable contracts: all-in prices, as entered in PRICE_YEAR.
CONF_PRICE_NORMAL = "price_normal"
CONF_PRICE_LOW = "price_low"
CONF_LOW_START = "low_start"
CONF_LOW_END = "low_end"
CONF_LOW_WEEKEND = "low_weekend"
CONF_TARIFF_SENSOR = "tariff_sensor"
CONF_FEEDIN_PRICE = "feedin_price"
CONF_FEEDIN_COST = "feedin_cost"
CONF_PRICE_GAS = "price_gas"
CONF_YEAR_ELECTRICITY = "year_electricity"
CONF_YEAR_GAS = "year_gas"

# Dynamic contracts.
CONF_SUPPLIER = "supplier"
CONF_MARKUP = "markup"
CONF_RESOLUTION = "resolution"
CONF_FEEDIN_ADJUSTMENT = "feedin_adjustment"
CONF_FEEDIN_VAT = "feedin_vat"
CONF_GAS_SUPPLIER = "gas_supplier"
CONF_GAS_MARKUP = "gas_markup"
SUPPLIER_OWN = "own"
RESOLUTION_AUTO = "auto"
