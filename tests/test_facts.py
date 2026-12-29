from datetime import date

import pytest
from helpers import ASOF, M, Filings

from valuebot.facts import FactBook


def fin(f: Filings, asof=ASOF, years=10):
    return FactBook(f.raw(), asof).financials(years)


def test_label_change_over_time_is_one_series():
    f = Filings()
    f.rename("Revenues", "SalesRevenueNet", range(2015, 2019))
    years = fin(f).years
    assert [p.facts["revenue"].label for p in years[3:5]] == ["SalesRevenueNet", "Revenues"]
    assert len(years) == 10 and all(p.get("revenue") for p in years)


def test_total_revenue_beats_partial_label():
    f = Filings()
    f.year("RevenueFromContractWithCustomerExcludingAssessedTax", 2024, 5 * M)
    assert fin(f).years[-1].facts["revenue"].label == "Revenues"


def test_partial_depreciation_label_is_not_used():
    f = Filings()
    f.replace("DepreciationDepletionAndAmortization", 2024, 2 * M)
    f.year("Depreciation", 2024, 50 * M)
    f.year("AmortizationOfIntangibleAssets", 2024, 7 * M)
    assert fin(f).years[-1].get("depreciation") == 57 * M


def test_operating_income_fallback_is_labeled_as_estimate():
    f = Filings()
    f.drop("OperatingIncomeLoss", 2024)
    f.year("InterestExpense", 2024, 9 * M)
    got = fin(f).years[-1].facts["operating_income"]
    assert "estimated" in got.note and got.value == pytest.approx(160 * 1.04 ** 9 * M + 9 * M)


def test_discontinued_business_is_removed_from_earnings():
    f = Filings()
    f.replace("NetIncomeLoss", 2024, 500 * M)
    f.year("IncomeLossFromDiscontinuedOperationsNetOfTax", 2024, 320 * M)
    p = fin(f).years[-1]
    assert p.get("net_income") == 500 * M and p.get("earnings") == 180 * M


def test_restatement_uses_newest_known_and_original_before_it():
    f = Filings()
    f.year("Revenues", 2023, 999 * M, filed=date(2025, 2, 20))
    assert next(p for p in fin(f).years if p.end.year == 2023).get("revenue") == 999 * M
    before = fin(f, asof=date(2024, 6, 1)).years[-1]
    assert before.end.year == 2023 and before.get("revenue") == pytest.approx(1000 * 1.04 ** 8 * M)


@pytest.mark.parametrize("asof,newest", [(date(2025, 2, 19), 2023), (date(2025, 2, 20), 2023), (date(2025, 2, 21), 2024)])
def test_filing_is_invisible_until_the_day_after_it_was_filed(asof, newest):
    assert fin(Filings(), asof=asof).years[-1].end.year == newest


def test_split_adjusts_older_share_counts():
    f = Filings()
    lab = "WeightedAverageNumberOfDilutedSharesOutstanding"
    f.replace(lab, 2024, 400 * M)
    for y in (2022, 2023):  # the new report restates two prior years
        f.year(lab, y, 400 * M, filed=date(2025, 2, 20), unit="shares")
    got = fin(f)
    assert {p.get("shares") for p in got.years} == {400 * M}
    assert any("4-for-1" in x for x in got.flags)


def test_share_count_filed_in_millions_is_converted():
    f = Filings()
    lab = "WeightedAverageNumberOfDilutedSharesOutstanding"
    for y in range(2015, 2025):
        f.replace(lab, y, 100.0)
        f.add("EntityCommonStockSharesOutstanding", 98 * M, None, date(y + 1, 1, 31), date(y + 1, 2, 20), unit="shares", book=f.dei)
    got = fin(f)
    assert got.shares.value == 100 * M and any("units" in x for x in got.flags)


def test_trailing_twelve_months_from_year_to_date():
    f = Filings()
    for lab in ("Revenues", "NetIncomeLoss", "OperatingIncomeLoss", "NetCashProvidedByUsedInOperatingActivities",
                "PaymentsToAcquirePropertyPlantAndEquipment", "DepreciationDepletionAndAmortization"):
        f.add(lab, 30 * M, date(2024, 1, 1), date(2024, 6, 30), date(2024, 8, 1), "10-Q")
        f.add(lab, 41 * M, date(2025, 1, 1), date(2025, 6, 30), date(2025, 8, 1), "10-Q")
        f.add(lab, 25 * M, date(2025, 4, 1), date(2025, 6, 30), date(2025, 8, 1), "10-Q")  # quarter only: must be ignored
    got = fin(f, asof=date(2025, 9, 1))
    assert got.ttm.end == date(2025, 6, 30)
    assert got.ttm.get("revenue") == pytest.approx(1000 * 1.04 ** 9 * M + 11 * M)


def test_53_week_years_and_changed_year_end():
    f = Filings(2015, 2016)
    assert len(fin(f).years) == 2
    g = Filings(2012, 2024)
    for lab in g.gaap:  # remove one year: only the unbroken recent run is kept
        g.drop(lab, 2016)
    got = fin(g, years=12)
    assert got.years[0].end.year == 2017 and any("fiscal calendar" in x for x in got.flags)


def test_short_term_debt_alone_is_not_total_debt():
    f = Filings()
    f.drop("LongTermDebtNoncurrent")
    assert fin(f).years[-1].get("debt") is None


def test_every_figure_has_a_filing():
    for p in fin(Filings()).years:
        for fact in p.facts.values():
            assert fact.sources and all(s.accession and s.filed and s.label for s in fact.sources)
