import copy
from datetime import date

import pytest
from helpers import ASOF, CFG, COMPANY, TREASURY, Filings, weekdays

from valuebot import backtest as bt
from valuebot.analyze import NO_VALUE, OVER, UNDER, analyze
from valuebot.portfolio import Portfolio, Position
from valuebot.prices import Bar, total_returns

DAY = date(2025, 4, 1)


@pytest.fixture(scope="module")
def cheap():
    return analyze("TEST", COMPANY, Filings().raw(), TREASURY, ASOF, CFG, 5.0, ASOF, "test")


def clones(a, n, sector=None, **changes):
    out = {}
    for i in range(n):
        b = copy.copy(a)
        b.ticker, b.sector = f"T{i}", sector or f"S{i}"
        for k, v in changes.items():
            setattr(b, k, v)
        out[b.ticker] = b
    return out


def test_position_and_holding_limits(cheap):
    items = clones(cheap, 30)
    assert cheap.verdict == UNDER
    p = Portfolio(10_000)
    p.review(DAY, items, dict.fromkeys(items, 5.0), CFG)
    assert len(p.positions) <= 20 and p.cash >= -1e-6
    assert all(x.shares * 5 <= 10_000 * 0.10 + 1e-6 for x in p.positions.values())


def test_sector_limit_leaves_cash(cheap):
    items = clones(cheap, 10, sector="Same")
    p = Portfolio(10_000)
    log = p.review(DAY, items, dict.fromkeys(items, 5.0), CFG)
    assert sum(x.shares * 5 for x in p.positions.values()) <= 3000 + 1e-6
    assert log[-1].action == "HOLD CASH"


def test_falling_price_alone_triggers_review_not_sale(cheap):
    p = Portfolio(0, {"T0": Position(10, 20.0, "2025-01-01", "S0")})
    log = p.review(DAY, clones(cheap, 1), {"T0": 5.0}, CFG)
    assert "T0" in p.positions and log[0].action == "REVIEW" and "below cost" in log[0].reason


def test_sells_on_failed_quality_and_on_high_price(cheap):
    bad = copy.copy(cheap.quality)
    object.__setattr__(bad, "passed", False)
    for items, price in ((clones(cheap, 1, quality=bad), 5.0), (clones(cheap, 1, verdict=OVER), 1000.0)):
        p = Portfolio(0, {"T0": Position(10, 5.0, "2025-01-01", "S0")})
        log = p.review(DAY, items, {"T0": price}, CFG)
        assert not p.positions and log[0].action == "SELL" and p.cash == pytest.approx(10 * price * 0.999)


def test_unvaluable_holding_is_kept_and_flagged(cheap):
    p = Portfolio(0, {"T0": Position(10, 5.0, "2025-01-01", "S0")})
    log = p.review(DAY, clones(cheap, 1, verdict=NO_VALUE, reason="missing data"), {"T0": 5.0}, CFG)
    assert p.positions and log[0].action == "REVIEW"


def test_split_and_dividend_and_saving():
    p = Portfolio(0, {"A": Position(10, 100.0, "2025-01-01", "S")})
    p.corporate_action("A", Bar(DAY, 25.5, 0.5, 4.0))
    assert (p.positions["A"].shares, p.positions["A"].cost, p.cash) == (40, 25.0, 20.0)
    assert Portfolio.from_dict(p.to_dict()) == p


def test_total_return_counts_splits_and_dividends():
    d = weekdays(date(2024, 1, 1), 3)
    r = total_returns([Bar(d[0], 100), Bar(d[1], 25, 0, 4), Bar(d[2], 25, 0.25)])
    assert r[d[2]] == pytest.approx(1.01)


def make_bars(days, step):
    return [Bar(d, 100 * (1 + step) ** i) for i, d in enumerate(days)]


def test_backtest_trades_next_day_and_never_passes_future_dates(cheap):
    days = weekdays(date(2020, 1, 1), 600)
    bars = {"TEST": make_bars(days, 0.0005), "SPY": make_bars(days, 0.0002), "VTV": make_bars(days, 0.0001)}
    seen = []

    def at(t, day, price):
        seen.append((day, price))
        a = copy.copy(cheap)
        a.price = price
        return a

    r = bt.run(bars, "SPY", "VTV", at, CFG)
    index = {b.day: i for i, b in enumerate(bars["TEST"])}
    assert all(price == bars["TEST"][index[d]].close for d, price in seen)
    buy = next(d for d in r.decisions if d.action == "BUY")
    i = index[buy.day]
    # Worth exactly the starting cash until the day after the decision, when the cost is paid.
    assert r.curves["This strategy"][i] == 10_000 and r.curves["This strategy"][i + 1] == pytest.approx(9_999)
    assert "Survivorship" in r.warnings[0]
    verdict, count, mean, *_ = r.verdicts[0]
    assert verdict == UNDER and mean == pytest.approx(1.0005 ** 252 - 1.0002 ** 252)
    assert {s.name for s in r.stats} == {"This strategy", "SPY (whole market)", "VTV (value index)", "Equal-weight eligible companies"}


def test_backtest_analysis_cannot_see_a_later_filing():
    raw = Filings(2010, 2024).raw()
    for day in (date(2023, 2, 20), date(2023, 3, 1), date(2024, 1, 5)):
        a = analyze("TEST", COMPANY, raw, TREASURY, day, CFG, 5.0, day, "t", historical=True)
        used = [s.filed for p in [*a.fin.years, a.fin.balance] for f in p.facts.values() for s in f.sources]
        assert max(used) < day


def test_drawdown_and_time_below_market():
    d = weekdays(date(2024, 1, 1), 4)
    s = bt.measure("x", [100, 120, 60, 90], d, [100, 110, 110, 110])
    assert s.drawdown == pytest.approx(0.5) and s.below_market == 0.5 and s.total == pytest.approx(-0.1)
