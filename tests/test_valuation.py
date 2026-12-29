from dataclasses import replace
from datetime import date

import pytest
from helpers import ASOF, CFG, COMPANY, M, TREASURY, Filings

from valuebot import analyze as an
from valuebot.analyze import analyze, classify
from valuebot.facts import FactBook
from valuebot.quality import score
from valuebot.valuation import discount_rate, equity_value, implied_growth, mid_value_at, owner_earnings


def run(f=None, price=None, company=COMPANY, asof=ASOF, **kw):
    return analyze("TEST", company, (f or Filings()).raw(), TREASURY, asof, CFG, price, asof if price else None, "test", **kw)


def test_hand_worked_values():
    # $100 a year forever at 10% is $1,000.
    assert equity_value(100, 0, 0.10, 0, None) == pytest.approx(1000)
    # Growing 5% forever: 105 / (0.10 - 0.05) = $2,100.
    assert equity_value(100, 0.05, 0.10, 0.05, None) == pytest.approx(2100)
    # If growth costs 5% / 20% = a quarter of earnings: 2,100 x 0.75 = $1,575.
    assert equity_value(100, 0.05, 0.10, 0.05, 0.20) == pytest.approx(1575)


def test_hand_worked_two_stage_value():
    # 4% for 5 years, fading 3.6, 3.2, 2.8, 2.4, 2.0% over years 6-10, then 2% forever, 10% rate.
    earnings, total = 100.0, 0.0
    for year, g in enumerate([.04] * 5 + [.036, .032, .028, .024, .02], 1):
        earnings *= 1 + g
        total += earnings / 1.1 ** year
    total += earnings * 1.02 / 0.08 / 1.1 ** 10
    assert equity_value(100, 0.04, 0.10, 0.02, None) == pytest.approx(total)


def test_growth_only_helps_when_returns_beat_the_discount_rate():
    slow, fast = (equity_value(100, g, 0.10, 0.02, 0.20) for g in (0.02, 0.08))
    assert fast > slow
    slow, fast = (equity_value(100, g, 0.10, 0.02, 0.06) for g in (0.02, 0.08))
    assert fast < slow


def test_long_term_growth_must_stay_below_the_discount_rate():
    with pytest.raises(ValueError):
        equity_value(100, 0.02, 0.02, 0.025, None)


def test_discount_rate_has_a_floor():
    assert discount_rate(0.01, CFG) == 0.09
    assert discount_rate(0.05, CFG) == pytest.approx(0.095)


def test_owner_earnings_by_hand():
    first, second = owner_earnings(FactBook(Filings(2015, 2024).raw(), ASOF).financials(10).years)[:2]
    # First year has no sales growth: 120 + 40 - max(min(50, 40), 50) = 110.
    assert first.normal == pytest.approx(110 * M)
    # Next: growth spending 30% of 40 more sales = 12, so upkeep = max(41.6, 52 - 12) = 41.6;
    # working capital (260 - 60 - 150) / 1000 = 5% of 40 = 2. 124.8 + 41.6 - 2 - 41.6 = 122.8.
    assert second.normal == pytest.approx(122.8 * M)
    assert second.strict == pytest.approx((124.8 + 41.6 - 2 - 52) * M)
    assert second.stock_comp == pytest.approx(5.2 * M)


def test_investment_gains_are_capped():
    f = Filings()
    f.replace("NetIncomeLoss", 2024, 900 * M)
    a = run(f)
    assert a.value.history[-1].capped and a.value.history[-1].earnings < 300 * M


def test_range_is_ordered_and_implied_growth_inverts_the_model():
    a = run(price=20.0)
    v = a.value
    assert 0 < v.low.value < v.mid.value < v.high.value
    g = implied_growth(v, v.mid.value)
    assert g == pytest.approx(v.mid.growth, abs=1e-4)
    assert mid_value_at(v, a.implied_growth, v.discount_rate) == pytest.approx(20.0, rel=1e-3)


def test_verdict_boundaries():
    c = lambda price, ok=True: classify(price, 100, ok, CFG)
    assert [c(p) for p in (70, 70.01, 89.9, 90.1, 110, 110.1)] == [an.UNDER, an.MAYBE, an.MAYBE, an.FAIR, an.FAIR, an.OVER]
    assert c(60, False) == an.TRAP and c(100, False) == an.FAIR and c(150, False) == an.OVER


@pytest.mark.parametrize("price", [1.0, 14.0, 17.0, 60.0])
def test_every_priced_verdict_argues_against_itself(price):
    a = run(price=price)
    assert a.verdict not in (an.NO_VALUE, an.NO_PRICE) and len(a.counterpoint) > 30


def test_same_data_gives_same_result():
    f = Filings()
    assert run(f, 20.0) == run(f, 20.0)


def test_missing_figure_is_never_invented():
    f = Filings()
    f.drop("PaymentsToAcquirePropertyPlantAndEquipment", 2024)
    a = run(f, 20.0)
    assert a.verdict == an.NO_VALUE and "capex" in a.reason and a.value is None


def test_missing_shares_and_stale_statements():
    f = Filings()
    f.drop("WeightedAverageNumberOfDilutedSharesOutstanding")
    assert "share count" in run(f).reason
    assert "too old" in run(asof=date(2027, 1, 1)).reason


@pytest.mark.parametrize("sic", ["6021", "6311", "6798"])
def test_financial_companies_are_out_of_scope(sic):
    a = run(company={**COMPANY, "sic": sic})
    assert a.out_of_scope and a.verdict == an.NO_VALUE


def test_short_history_and_losses_are_out_of_scope():
    assert run(Filings(2019, 2024)).out_of_scope
    f = Filings()
    for y in (2023, 2024):
        f.replace("NetIncomeLoss", y, -50 * M)
    a = run(f, 5.0)
    assert a.out_of_scope and "losses" in a.reason


def test_negative_owner_earnings_cannot_be_valued():
    f = Filings()
    for y in range(2015, 2025):
        f.replace("PaymentsToAcquirePropertyPlantAndEquipment", y, 900 * M)
    a = run(f, 5.0)
    assert a.verdict == an.NO_VALUE and not a.out_of_scope


def test_cyclical_company_uses_average_margins():
    f = Filings(growth=0.0)
    for y, x in zip(range(2015, 2025), [60, 300, 80, 50, 260, 90, 40, 70, 280, 320]):
        f.replace("OperatingIncomeLoss", y, x * M)
        f.replace("NetIncomeLoss", y, x * 0.75 * M)
    a = run(f)
    v = a.value
    assert v is None or v.cyclical
    from valuebot.valuation import value_company
    fin = FactBook(f.raw(), ASOF).financials(10)
    val = value_company(fin, 100 * M, 0.045, 0.2, CFG)
    assert val.cyclical and val.mid.base < val.history[-1].normal * 0.6


def test_split_after_the_last_filing_changes_per_share_value():
    a, b = run(), run(split_after=lambda filed: 2.0 if filed < date(2025, 3, 1) else 1.0)
    assert b.value.mid.value == pytest.approx(a.value.mid.value / 2)


def test_quality_reports_debt_as_missing_not_zero():
    f = Filings()
    for lab in ("LongTermDebtNoncurrent", "LongTermDebtCurrent"):
        f.drop(lab)
    q = score(FactBook(f.raw(), ASOF).financials(10), CFG)
    assert next(t for t in q.tests if t.name == "Debt").points is None


def test_superseded_filer_is_rejected_today_but_allowed_in_history():
    gone = {**COMPANY, "tickers": []}
    assert run(company=gone).verdict == an.NO_VALUE
    assert run(company=gone, historical=True).value


def test_confidence_drops_with_wide_ranges():
    a = run()
    a.value.high = replace(a.value.high, value=a.value.mid.value * 3)
    a.confidence_reasons = []
    an._confidence(a)
    assert a.confidence != "High"
