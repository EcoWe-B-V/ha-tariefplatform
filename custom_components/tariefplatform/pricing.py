"""All price calculations. No Home Assistant code in here.

Amounts are in euro including VAT and energy tax, unless a name says "market".
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .const import (
    BUILTIN_TAXES,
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
    CONF_YEAR_ELECTRICITY,
    CONF_YEAR_GAS,
    CONTRACT_DYNAMIC,
    OWN_PRICE,
    RESOLUTION_AUTO,
    VAT,
)

# Suppliers bill in Dutch time, whatever time zone Home Assistant uses.
NL = ZoneInfo("Europe/Amsterdam")
# How long yesterday's gas price may be used while waiting for the new one.
GAS_GRACE = timedelta(hours=24)
QUARTER = timedelta(minutes=15)
# Own prices are known for as long as the contract runs; this limits the answer.
MAX_AHEAD = timedelta(days=8)


@dataclass(frozen=True, slots=True)
class Period:
    """One period with its prices. The same for every contract."""

    start: datetime
    end: datetime
    price: float
    feedin: float | None
    market: float | None = None
    # Only for a forecast: the range in which the price is expected.
    low: float | None = None
    high: float | None = None

    @property
    def is_forecast(self) -> bool:
        """Tell whether this is an expectation instead of a known price."""
        return self.low is not None

    def clip(self, start: datetime, end: datetime) -> Period:
        """The part of this period between two moments."""
        return replace(self, start=max(self.start, start), end=min(self.end, end))


def sun_is_up(at: datetime, latitude: float, longitude: float) -> bool:
    """Tell whether the sun is up, accurate to a few minutes."""
    at = at.astimezone(UTC)
    b = math.radians(360 / 365 * (at.timetuple().tm_yday - 81))
    equation = 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)
    declination = math.radians(23.45) * math.sin(b)
    solar_hour = at.hour + at.minute / 60 + longitude / 15 + equation / 60
    angle = math.radians(15 * (solar_hour - 12))
    phi = math.radians(latitude)
    height = math.sin(phi) * math.sin(declination) + math.cos(phi) * math.cos(declination) * math.cos(angle)
    return height > math.sin(math.radians(-0.83))


def feedin_price(
    market: float, start: datetime, rule: Mapping[str, Any], vat: bool, sun: bool
) -> float | None:
    """Compensation per kWh, without energy tax. None for an unknown rule."""
    kind = rule["type"]
    base = market * (1 + VAT)
    if kind == "fixed":
        return rule["rate"]
    if kind == "market":
        value = base + rule["adjustment"]
        if rule.get("floor_zero"):
            value = max(0.0, value)
    elif kind == "window_bonus":
        inside = rule["from_hour"] <= start.astimezone(NL).hour < rule["to_hour"]
        bonus = inside and market > 0
        value = base * (1 + rule["bonus"]) if bonus else max(0.0, base)
    elif kind == "sun_bonus":
        total = base + rule["adjustment"]
        value = total * (1 + rule["bonus"]) if total > 0 and sun else base
    else:
        return None
    return value if vat else value / (1 + VAT)


def is_low_tariff(now: datetime, start: time, end: time, weekend: bool) -> bool:
    """Tell whether the low tariff applies, by the clock."""
    local = now.astimezone(NL)
    if weekend and local.weekday() >= 5:
        return True
    clock = local.time().replace(tzinfo=None)
    if start <= end:
        return start <= clock < end
    return clock >= start or clock < end


class Calculator:
    """Turns server data and the user's contract into prices."""

    def __init__(
        self,
        config: Mapping[str, Any],
        snapshot: Mapping[str, Any] | None,
        suppliers: Mapping[str, Any],
        taxes: Mapping[str, Mapping[str, float]],
        location: tuple[float, float],
    ) -> None:
        """Prepare everything that does not depend on the current time."""
        self._config = config
        self._snapshot = snapshot or {}
        self._suppliers = suppliers
        self._taxes = {**BUILTIN_TAXES, **taxes}
        self._location = location
        self.slots = self._electricity_slots()
        self.forecast = self._forecast()

    # --- shared -------------------------------------------------------------

    def tax(self, year: int, kind: str) -> float | None:
        """Energy tax per unit in a year."""
        return self._taxes.get(str(year), {}).get(kind)

    def tariff(self, supplier: str | None, name: str) -> dict[str, Any] | None:
        """One tariff of a supplier, with its source and check date."""
        return self._suppliers.get(supplier, {}).get("tariffs", {}).get(name)

    def _own_or_supplier(self, own: str, supplier: str, name: str) -> float | None:
        if (value := self._config.get(own)) is not None:
            return value
        found = self.tariff(self._config.get(supplier), name)
        return found["value"] if found else None

    def _own_price(self, price: float, year_key: str, kind: str, now: datetime) -> float:
        """Correct an all-in price for the energy tax of a later year."""
        entered = self.tax(self._config[year_key], kind)
        current = self.tax(now.astimezone(NL).year, kind)
        if entered is None or current is None:
            return price
        return price - entered + current

    @property
    def markup(self) -> float | None:
        """Markup on electricity."""
        return self._own_or_supplier(CONF_MARKUP, CONF_SUPPLIER, "electricity_markup")

    @property
    def gas_markup(self) -> float | None:
        """Markup on gas."""
        return self._own_or_supplier(CONF_GAS_MARKUP, CONF_GAS_SUPPLIER, "gas_markup")

    @property
    def resolution(self) -> int:
        """Minutes per price: 15 or 60."""
        chosen = self._config.get(CONF_RESOLUTION, RESOLUTION_AUTO)
        if chosen != RESOLUTION_AUTO:
            return int(chosen)
        supplier = self._suppliers.get(self._config.get(CONF_SUPPLIER), {})
        return supplier.get("billing_resolution_minutes") or 15

    @property
    def feedin_rule(self) -> dict[str, Any] | None:
        """How the supplier calculates the feed-in compensation."""
        own = self._config.get(CONF_FEEDIN_ADJUSTMENT)
        if own is not None:
            return {"type": "market", "adjustment": own, "floor_zero": False}
        found = self.tariff(self._config.get(CONF_SUPPLIER), "feedin")
        return found["value"] if found else None

    # --- electricity ----------------------------------------------------------

    def _period(
        self,
        start: datetime,
        end: datetime,
        market: float,
        low: float | None = None,
        high: float | None = None,
    ) -> Period | None:
        """Turn a market price into what the user pays and receives."""
        tax = self.tax(start.astimezone(NL).year, "electricity")
        if tax is None or self.markup is None:
            return None

        def total(price: float | None) -> float | None:
            return None if price is None else price * (1 + VAT) + self.markup + tax

        feedin = None
        if self._config.get(CONF_FEEDIN) and (rule := self.feedin_rule):
            feedin = feedin_price(
                market,
                start,
                rule,
                self._config.get(CONF_FEEDIN_VAT, True),
                sun_is_up(start, *self._location),
            )
        return Period(start, end, total(market), feedin, market, total(low), total(high))

    def _electricity_slots(self) -> list[Period]:
        if self._config[CONF_ELECTRICITY] != CONTRACT_DYNAMIC or self.markup is None:
            return []
        slots = []
        for day in ("today", "tomorrow"):
            block = self._snapshot.get("electricity", {}).get(day, {})
            rows = [
                (_parse(row["start"]), _parse(row["end"]), row["market"]) for row in block.get("prices", [])
            ]
            if self.resolution == 60:
                rows = [
                    (group[0][0], group[-1][1], sum(r[2] for r in group) / len(group))
                    for group in (rows[i : i + 4] for i in range(0, len(rows), 4))
                ]
            for start, end, market in rows:
                if (period := self._period(start, end, market)) is not None:
                    slots.append(period)
        return slots

    def slot(self, now: datetime) -> Period | None:
        """The dynamic prices that apply now."""
        return next((s for s in self.slots if s.start <= now < s.end), None)

    def electricity(self, now: datetime, low: bool | None = None) -> float | None:
        """What a kWh costs now. Low tells what the meter says, if known."""
        contract = self._config[CONF_ELECTRICITY]
        if contract in OWN_PRICE:
            price = self._config[CONF_PRICE_NORMAL]
            if self._config.get(CONF_PRICE_LOW) is not None and self.low_tariff(now, low):
                price = self._config[CONF_PRICE_LOW]
            return self._own_price(price, CONF_YEAR_ELECTRICITY, "electricity", now)
        slot = self.slot(now)
        return slot.price if slot else None

    def low_tariff(self, now: datetime, low: bool | None) -> bool:
        """The meter decides; without a meter the clock does."""
        if low is not None:
            return low
        return is_low_tariff(
            now,
            time.fromisoformat(self._config.get(CONF_LOW_START, "23:00:00")),
            time.fromisoformat(self._config.get(CONF_LOW_END, "07:00:00")),
            self._config.get(CONF_LOW_WEEKEND, True),
        )

    def feedin(self, now: datetime) -> float | None:
        """What a kWh fed into the grid yields now, after costs."""
        if self._config[CONF_ELECTRICITY] in OWN_PRICE:
            price = self._config.get(CONF_FEEDIN_PRICE)
            if price is None:
                return None
            return price - self._config.get(CONF_FEEDIN_COST, 0)
        slot = self.slot(now)
        return slot.feedin if slot else None

    def cheapest_start(self, now: datetime, hours: int = 3) -> datetime | None:
        """Start of the cheapest coming block of known prices."""
        coming = [p for p in self.slots if p.start >= now]
        plan = find_plan(coming, timedelta(hours=hours), lambda p: p.price)
        return plan.blocks[0][0] if plan else None

    # --- gas --------------------------------------------------------------------

    def gas(self, now: datetime) -> float | None:
        """What a m3 of gas costs now."""
        contract = self._config[CONF_GAS]
        if contract in OWN_PRICE:
            return self._own_price(self._config[CONF_PRICE_GAS], CONF_YEAR_GAS, "gas", now)
        block = self._snapshot.get("gas", {})
        tax = self.tax(now.astimezone(NL).year, "gas")
        if block.get("market") is None or self.gas_markup is None or tax is None:
            return None
        if now >= _parse(block["end"]) + GAS_GRACE:
            return None
        return block["market"] * (1 + VAT) + self.gas_markup + tax

    def gas_is_old(self, now: datetime) -> bool:
        """Tell whether the gas price is from an earlier gas day."""
        block = self._snapshot.get("gas", {})
        return block.get("status") == "stale" or ("end" in block and now >= _parse(block["end"]))

    # --- forecast -----------------------------------------------------------------

    def _forecast(self) -> list[Period]:
        if self._config[CONF_ELECTRICITY] != CONTRACT_DYNAMIC:
            return []
        known_until = self.slots[-1].end if self.slots else None
        hours = []
        for row in self._snapshot.get("forecast", {}).get("hours", []):
            start = _parse(row["start"])
            if known_until and start < known_until:
                continue
            period = self._period(start, _parse(row["end"]), row["expected"], row["low"], row["high"])
            if period is not None:
                hours.append(period)
        return hours

    def next_forecast_day(self, now: datetime) -> list[Period]:
        """Hours of the first day that is not known yet."""
        coming = [h for h in self.forecast if h.start > now]
        if not coming:
            return []
        day = coming[0].start.astimezone(NL).date()
        return [h for h in coming if h.start.astimezone(NL).date() == day]

    # --- for other systems ---------------------------------------------------------

    def periods(self, start: datetime, end: datetime | None = None, forecast: bool = False) -> list[Period]:
        """All prices between two moments, whatever the contract is.

        Without an end this runs to the last known price. For a fixed or variable
        contract that is the end of tomorrow, like a dynamic contract.
        """
        if self._config[CONF_ELECTRICITY] in OWN_PRICE:
            tomorrow_end = datetime.combine(
                start.astimezone(NL).date() + timedelta(days=2), time(), NL
            ).astimezone(UTC)
            return self._own_periods(start, min(end or tomorrow_end, start + MAX_AHEAD))
        found = [*self.slots, *(self.forecast if forecast else [])]
        end = end or datetime.max.replace(tzinfo=UTC)
        return [p.clip(start, end) for p in found if p.end > start and p.start < end]

    def _own_periods(self, start: datetime, end: datetime) -> list[Period]:
        """Quarter hours of a fixed or variable contract, by the clock."""
        at = start.astimezone(UTC)
        at -= timedelta(minutes=at.minute % 15, seconds=at.second, microseconds=at.microsecond)
        periods = []
        while at < end:
            price = self.electricity(at)
            assert price is not None  # own prices are always known
            periods.append(Period(at, at + QUARTER, price, self.feedin(at)).clip(start, end))
            at += QUARTER
        return periods


def resample(periods: list[Period], minutes: int) -> list[Period]:
    """Give every period the same length, with the average weighted by time.

    Blocks that are not completely covered are left out.
    """
    step = timedelta(minutes=minutes)
    blocks: dict[datetime, list[Period]] = {}
    for period in periods:
        at = datetime.fromtimestamp(
            period.start.timestamp() // step.total_seconds() * step.total_seconds(), UTC
        )
        while at < period.end:
            blocks.setdefault(at, []).append(period.clip(at, at + step))
            at += step

    result = []
    for at, parts in sorted(blocks.items()):
        if sum((p.end - p.start for p in parts), timedelta()) != step:
            continue

        def mean(name: str, parts: list[Period] = parts) -> float | None:
            values = [getattr(p, name) for p in parts]
            if any(v is None for v in values):
                return None
            lengths = [(p.end - p.start) / step for p in parts]
            return sum(v * n for v, n in zip(values, lengths, strict=True))

        low, high = mean("low"), mean("high")
        if low is None and any(p.is_forecast for p in parts):
            low = high = mean("price")
        price = mean("price")
        assert price is not None
        result.append(Period(at, at + step, price, mean("feedin"), mean("market"), low, high))
    return result


@dataclass(frozen=True, slots=True)
class Plan:
    """The best moments for something that takes a while."""

    average: float
    blocks: list[tuple[datetime, datetime]]
    uses_forecast: bool


def find_plan(
    periods: list[Period],
    duration: timedelta,
    value: Callable[[Period], float | None],
    *,
    highest: bool = False,
    consecutive: bool = True,
) -> Plan | None:
    """Find the cheapest or most expensive moments. None if there is not enough time."""
    sign = -1 if highest else 1
    usable = [p for p in periods if value(p) is not None and p.end > p.start]
    choose = _one_block if consecutive else _loose_blocks
    parts = choose(usable, duration, lambda p: sign * value(p))
    if not parts:
        return None
    blocks: list[tuple[datetime, datetime]] = []
    for part in parts:
        if blocks and blocks[-1][1] == part.start:
            blocks[-1] = (blocks[-1][0], part.end)
        else:
            blocks.append((part.start, part.end))
    total = sum(value(p) * ((p.end - p.start) / duration) for p in parts)
    return Plan(total, blocks, any(p.is_forecast for p in parts))


def _one_block(periods: list[Period], duration: timedelta, cost: Callable[[Period], float]) -> list[Period]:
    """The best block begins or ends where the price changes."""
    starts = {p.start for p in periods} | {p.end - duration for p in periods}
    best: tuple[float, list[Period]] | None = None
    for start in sorted(starts):
        end = start + duration
        parts = [p.clip(start, end) for p in periods if p.end > start and p.start < end]
        if sum((p.end - p.start for p in parts), timedelta()) != duration:
            continue
        total = sum(cost(p) * (p.end - p.start).total_seconds() for p in parts)
        if best is None or total < best[0] - 1e-6:
            best = (total, parts)
    return best[1] if best else []


def _loose_blocks(
    periods: list[Period], duration: timedelta, cost: Callable[[Period], float]
) -> list[Period]:
    """Take the best periods until there is enough time."""
    left, parts = duration, []
    for period in sorted(periods, key=lambda p: (round(cost(p), 7), p.start)):
        if not left:
            break
        part = period.clip(period.start, period.start + left)
        left -= part.end - part.start
        parts.append(part)
    return [] if left else sorted(parts, key=lambda p: p.start)


def average[T](items: list[T], value: Callable[[T], float]) -> float | None:
    """Mean of a value, or None without items."""
    return sum(value(i) for i in items) / len(items) if items else None


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value)
