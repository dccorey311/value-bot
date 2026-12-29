"""Historical test that only uses what was public on each date.

Decisions use filings made before the review date and that day's closing price. Trades
happen at the next trading day's close.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from .analyze import NO_PRICE, NO_VALUE, Analysis
from .config import Config
from .portfolio import Decision, Portfolio
from .prices import Bar, total_returns

WARNING = ("Survivorship warning: this test uses companies chosen today, so businesses that failed or were delisted "
           "are missing. Real results would very likely have been worse.")
REVIEW_MONTHS = (3, 6, 9, 12)


@dataclass(frozen=True)
class Stats:
    name: str
    total: float
    yearly: float
    drawdown: float
    below_market: float | None


@dataclass
class Result:
    days: list[date]
    curves: dict[str, list[float]]
    stats: list[Stats]
    verdicts: list[tuple[str, int, float, float, float]]  # verdict, count, mean, median excess, share that beat SPY
    decisions: list[Decision]
    warnings: list[str]


def review_days(days: list[date]) -> list[int]:
    """Index of the first trading day in each review month, leaving room to trade the next day."""
    return [i for i, d in enumerate(days[:-1]) if d.month in REVIEW_MONTHS and (i == 0 or days[i - 1].month != d.month)]


def measure(name: str, curve: list[float], days: list[date], market: list[float] | None) -> Stats:
    peak = worst = 0.0
    for v in curve:
        peak = max(peak, v)
        worst = max(worst, 1 - v / peak)
    total = curve[-1] / curve[0]
    span = max((days[-1] - days[0]).days / 365.25, 1e-9)
    below = None if market is None else sum(a / curve[0] < b / market[0] for a, b in zip(curve, market)) / len(curve)
    return Stats(name, total - 1, total ** (1 / span) - 1, worst, below)


def run(bars: dict[str, list[Bar]], market: str, value_index: str,
        analyze_at: Callable[[str, date, float], Analysis], cfg: Config) -> Result:
    """`analyze_at(ticker, day, price)` must only use filings made before `day`."""
    days = [b.day for b in bars[market]]
    if len(days) < 260:
        raise ValueError("At least one year of prices is needed.")
    warnings = [WARNING]
    if days[0].year < 2017:
        warnings.append("Electronic financial data starts around 2009, so few companies have 7 years of history before 2017.")
    stocks = [t for t in bars if t not in (market, value_index) and bars[t]]
    by_day = {t: {b.day: b for b in bars[t]} for t in stocks}
    # Total-return levels, holding the last value on days without a trade.
    levels: dict[str, list[float | None]] = {}
    for t in [*stocks, market, *([value_index] if bars.get(value_index) else [])]:
        raw, last, out = total_returns(bars[t]), None, []
        for d in days:
            last = raw.get(d, last)
            out.append(last)
        levels[t] = out

    start_cash, rate = cfg["portfolio"]["starting_cash"], cfg["portfolio"]["trading_cost"]
    book, last_price = Portfolio(start_cash, started=days[0].isoformat()), {}
    curve: list[float] = []
    equal_value, equal_from, equal_names = float(start_cash), 0, []
    equal: list[float] = []
    decisions: list[Decision] = []
    outcomes: dict[str, list[float]] = defaultdict(list)
    due = set(review_days(days))
    pending: tuple[date, dict[str, Analysis], dict[str, float]] | None = None

    for i, day in enumerate(days):
        for t in stocks:
            if b := by_day[t].get(day):
                book.corporate_action(t, b)
                last_price[t] = b.close
        if pending:
            decided, analyses, prices = pending
            fill = {t: by_day[t][day].close for t in stocks if day in by_day[t]}
            splits = {t: by_day[t][day].split for t in fill}
            # A split between decision and trade changes the price scale.
            scaled = {t: p / splits.get(t, 1) for t, p in prices.items()}
            decisions += book.review(decided, analyses, scaled, cfg, fill)
            grown = _grow(levels, equal_names, equal_from, i)
            names = [t for t, a in analyses.items() if not a.out_of_scope and a.fin and a.fin.years and levels[t][i]]
            equal_value *= grown
            turnover = _turnover(levels, equal_names, equal_from, i, names)
            equal_value *= 1 - turnover * rate
            equal_names, equal_from, pending = names, i, None
        if i in due:
            analyses, prices = {}, {}
            for t in stocks:
                if day in by_day[t]:
                    prices[t] = by_day[t][day].close
                    analyses[t] = a = analyze_at(t, day, prices[t])
                    if a.verdict not in (NO_VALUE, NO_PRICE) and i + 253 < len(days):
                        own = levels[t][i + 253] / levels[t][i + 1]
                        mkt = levels[market][i + 253] / levels[market][i + 1]
                        outcomes[a.verdict].append(own - mkt)
            pending = (day, analyses, prices)
        curve.append(book.value(last_price))
        equal.append(equal_value * _grow(levels, equal_names, equal_from, i))

    spy = [start_cash * x / levels[market][0] for x in levels[market]]
    curves = {"This strategy": curve, f"{market} (whole market)": spy, "Equal-weight eligible companies": equal}
    if value_index in levels:
        curves[f"{value_index} (value index)"] = [start_cash * x / levels[value_index][0] for x in levels[value_index]]
    stats = [measure(n, c, days, None if c is spy else spy) for n, c in curves.items()]
    verdicts = [(v, len(xs), statistics.mean(xs), statistics.median(xs), sum(x > 0 for x in xs) / len(xs))
                for v, xs in sorted(outcomes.items())]
    return Result(days, curves, stats, verdicts, decisions, warnings)


def _grow(levels: dict, names: list[str], start: int, i: int) -> float:
    return statistics.mean(levels[t][i] / levels[t][start] for t in names) if names else 1.0


def _turnover(levels: dict, old: list[str], start: int, i: int, new: list[str]) -> float:
    drift = {t: levels[t][i] / levels[t][start] for t in old}
    total = sum(drift.values()) or 1.0
    return sum(abs((1 / len(new) if t in new else 0) - drift.get(t, 0) / total) for t in {*old, *new}) if new or old else 0.0
