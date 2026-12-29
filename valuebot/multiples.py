"""Simple price ratios, now and at past annual reports."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .analyze import Analysis
from .facts import Period
from .prices import Bar


@dataclass(frozen=True)
class Multiples:
    day: date
    pe: float | None
    ev_ebit: float | None
    fcf_yield: float | None


def ratios(day: date, price: float, shares: float, flows: Period, balance: Period) -> Multiples:
    cap = price * shares
    e, op, ocf, capex, debt = (flows.get("earnings"), flows.get("operating_income"), flows.get("operating_cash_flow"),
                               flows.get("capex"), balance.get("debt"))
    cash = (balance.get("cash") or 0) + (balance.get("short_investments") or 0)
    return Multiples(day, cap / e if e and e > 0 else None,
                     (cap + debt - cash) / op if op and op > 0 and debt is not None else None,
                     (ocf - capex - (flows.get("stock_comp") or 0)) / cap if ocf is not None and capex is not None else None)


def current(a: Analysis) -> Multiples | None:
    if not (a.price and a.value and a.fin):
        return None
    return ratios(a.price_date or a.asof, a.price, a.value.shares, a.fin.ttm or a.fin.years[-1], a.fin.balance)


def history(a: Analysis, bars: list[Bar]) -> list[Multiples]:
    """Ratios on the first trading day after each annual report was filed."""
    out = []
    for p in a.fin.years if a.fin else []:
        shares = p.get("shares")
        if not shares:
            continue
        # Restated figures carry later filing dates, so 75 days after year end stands in for the original.
        day = p.end + timedelta(days=75)
        bar = next((b for b in bars if day <= b.day <= day + timedelta(days=10)), None)
        if bar:
            later = 1.0
            for b in bars:
                if b.day > bar.day:
                    later *= b.split
            out.append(ratios(bar.day, bar.close / later, shares, p, p))
    return out
