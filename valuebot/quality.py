"""Business quality, scored separately from price. Six tests, two points each."""
from __future__ import annotations

import statistics
from dataclasses import dataclass

from .config import Config
from .facts import Financials, Period
from .valuation import owner_earnings, tax_rate


@dataclass(frozen=True)
class Test:
    name: str
    points: int | None  # None: not enough data
    detail: str


@dataclass(frozen=True)
class Quality:
    tests: list[Test]
    share: float
    passed: bool
    typical_roic: float | None
    tiny_capital: bool

    @property
    def missing(self) -> int:
        return sum(t.points is None for t in self.tests)


def roic(p: Period) -> float | None:
    """After-tax operating profit / (equity + debt - cash beyond 2% of sales).

    Infinity means the business runs on almost no invested capital."""
    op, equity, debt, revenue = (p.get(k) for k in ("operating_income", "equity", "debt", "revenue"))
    if None in (op, equity, debt, revenue) or revenue <= 0:
        return None
    spare = max(0.0, (p.get("cash") or 0) + (p.get("short_investments") or 0) - 0.02 * revenue)
    capital = equity + debt - spare
    if capital <= 0.05 * revenue:
        return float("inf") if op > 0 else None
    return op * (1 - tax_rate(p)) / capital


def score(fin: Financials, cfg: Config) -> Quality:
    q, years = cfg["quality"], fin.years
    tests: list[Test] = []

    def add(name: str, points: int | None, detail: str) -> None:
        tests.append(Test(name, points, detail))

    returns = [r for p in years if (r := roic(p)) is not None]
    typical = tiny = None
    if len(returns) >= 5:
        typical, steady = statistics.median(returns), sum(r >= q["roic_ok"] for r in returns) / len(returns)
        tiny = typical == float("inf")
        shown = "very high (it needs almost no capital)" if tiny else f"{typical:.0%} in a typical year"
        add("Return on invested capital", 2 if typical >= q["roic_good"] and steady >= 0.8 else 1 if typical >= q["roic_ok"] else 0,
            f"{shown}; at least {q['roic_ok']:.0%} in {steady:.0%} of years")
    else:
        add("Return on invested capital", None, "not enough data")

    margins = [p.get("operating_income") / p.get("revenue") for p in years
               if p.get("operating_income") is not None and p.get("revenue")]
    if len(margins) >= 6:
        old, new = statistics.mean(margins[:3]), statistics.mean(margins[-3:])
        ok = new > 0
        add("Profit margins", 2 if ok and new >= old * 0.95 else 1 if ok and new >= old * 0.75 else 0,
            f"operating margin averaged {old:.1%} early on and {new:.1%} recently")
    else:
        add("Profit margins", None, "not enough data")

    pairs = [(p.get("operating_cash_flow"), p.get("earnings")) for p in years]
    pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
    profit = sum(b for _, b in pairs)
    if len(pairs) >= 5 and profit > 0:
        ratio = sum(a for a, _ in pairs) / profit
        add("Cash generation", 2 if ratio >= 1 else 1 if ratio >= 0.8 else 0,
            f"${ratio:.2f} of operating cash for every $1 of profit")
    else:
        add("Cash generation", 0 if len(pairs) >= 5 else None,
            "no profit over the period" if len(pairs) >= 5 else "not enough data")

    debt = fin.balance.get("debt")
    recent = [o.normal for o in owner_earnings(years)[-3:]]
    if debt is None or not recent:
        add("Debt", None, "total debt could not be read from the filings")
    elif statistics.mean(recent) <= 0:
        add("Debt", 0 if debt > 0 else 2, "owner earnings are not positive" if debt > 0 else "no debt")
    else:
        need = debt / statistics.mean(recent)
        add("Debt", 2 if need <= q["debt_years_good"] else 1 if need <= q["debt_years_ok"] else 0,
            f"all debt could be repaid with {need:.1f} years of owner earnings")

    counts = [(p.end, p.get("shares")) for p in years if p.get("shares")]
    if len(counts) >= 5:
        span = (counts[-1][0] - counts[0][0]).days / 365.25
        change = (counts[-1][1] / counts[0][1]) ** (1 / span) - 1
        add("Share count", 2 if change <= 0.001 else 1 if change <= 0.01 else 0, f"changed {change:+.1%} a year")
    else:
        add("Share count", None, "not enough data")

    profits = [e for p in years if (e := p.get("earnings")) is not None]
    losses = sum(e <= 0 for e in profits)
    add("Consistency", 2 if losses == 0 else 1 if losses == 1 else 0, f"{losses} loss years out of {len(profits)}")

    known = [t.points for t in tests if t.points is not None]
    share = sum(known) / (2 * len(known))
    passed = share >= q["pass_share"] and tests[0].points not in (0, None)
    finite = None if typical is None else min(typical, 10.0)
    return Quality(tests, share, passed, finite, bool(tiny))
