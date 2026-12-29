"""Turns the SEC's raw company facts into consistent, traceable yearly figures.

Companies label the same item differently and change labels over time, so each concept
has a rule listing acceptable labels. Every figure keeps the label, filing and date it
came from. `asof` hides anything filed on or after that date, so past dates see only
what the public knew then, including original figures before later restatements.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

ANNUAL_FORMS = {"10-K", "10-K/A", "10-KT", "10-KT/A"}
ALL_FORMS = ANNUAL_FORMS | {"10-Q", "10-Q/A"}

SHARES = ["WeightedAverageNumberOfDilutedSharesOutstanding",
          "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"]
FIRST = {
    "net_income": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"],
    "discontinued": ["IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToReportingEntity",
                     "IncomeLossFromDiscontinuedOperationsNetOfTax"],
    "pretax": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
               "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"],
    "tax": ["IncomeTaxExpenseBenefit"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities",
                            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
              "PaymentsForCapitalImprovements", "PaymentsToAcquireOtherProductiveAssets"],
    "stock_comp": ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue",
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash"],
    "ppe": ["PropertyPlantAndEquipmentNet",
            "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization"],
    "current_assets": ["AssetsCurrent"],
    "current_liabilities": ["LiabilitiesCurrent"],
}
# These labels can be a part of the total, so the largest one reported is the total.
LARGEST = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                "SalesRevenueGoodsNet"],
    "interest": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt",
                 "InterestAndDebtExpense"],
    "impairment": ["GoodwillAndIntangibleAssetImpairment", "GoodwillImpairmentLoss", "AssetImpairmentCharges"],
    "short_investments": ["MarketableSecuritiesCurrent", "ShortTermInvestments",
                          "AvailableForSaleSecuritiesDebtSecuritiesCurrent", "AvailableForSaleSecuritiesCurrent",
                          "DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent"],
    "long_investments": ["MarketableSecuritiesNoncurrent", "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent",
                         "AvailableForSaleSecuritiesNoncurrent"],
}
DA_TOTAL = ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
            "DepreciationAndAmortization"]
DEBT_LONG = ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"]
DEBT_CURRENT_PART = ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"]
DEBT_SHORT = ["ShortTermBorrowings", "CommercialPaper", "ShortTermBankLoansAndNotesPayable"]
REQUIRED = ["revenue", "net_income", "operating_income", "operating_cash_flow", "capex", "depreciation", "equity"]
NUM_CONCEPTS = [*FIRST, *LARGEST, "depreciation", "operating_income", "equity", "debt"]


@dataclass(frozen=True)
class Source:
    label: str
    accession: str
    filed: date
    form: str


@dataclass(frozen=True)
class Fact:
    value: float
    end: date
    sources: tuple[Source, ...]
    note: str = ""

    @property
    def label(self) -> str:
        return " + ".join(dict.fromkeys(s.label for s in self.sources))


def combine(value: float, *parts: Fact, note: str = "") -> Fact:
    notes = "; ".join(dict.fromkeys(n for n in [*(p.note for p in parts), note] if n))
    return Fact(value, parts[0].end, tuple(dict.fromkeys(s for p in parts for s in p.sources)), notes)


@dataclass
class Period:
    end: date
    facts: dict[str, Fact] = field(default_factory=dict)

    def get(self, concept: str) -> float | None:
        f = self.facts.get(concept)
        return f.value if f else None


@dataclass
class Financials:
    years: list[Period]
    ttm: Period | None  # latest 12 months, when quarterly filings allow it
    balance: Period  # newest balance sheet
    shares: Fact | None
    flags: list[str]


@dataclass(frozen=True)
class _Row:
    start: date | None
    end: date
    value: float
    source: Source

    @property
    def days(self) -> int:
        return (self.end - self.start).days if self.start else 0


def _near(a: date, b: date, days: int) -> bool:
    return abs((a - b).days) <= days


class FactBook:
    def __init__(self, raw: dict, asof: date):
        self.asof = asof
        self.gaap = raw.get("facts", {}).get("us-gaap", {})
        self.dei = raw.get("facts", {}).get("dei", {})
        self._rows: dict[tuple[str, str], list[_Row]] = {}

    def rows(self, label: str, unit: str = "USD", book: dict | None = None) -> list[_Row]:
        key = (label, unit)
        if key not in self._rows:
            out = []
            for x in (book or self.gaap).get(label, {}).get("units", {}).get(unit, []):
                filed = date.fromisoformat(x["filed"])
                if x["form"] in ALL_FORMS and filed < self.asof:
                    out.append(_Row(date.fromisoformat(x["start"]) if x.get("start") else None,
                                    date.fromisoformat(x["end"]), float(x["val"]),
                                    Source(label, x["accn"], filed, x["form"])))
            out.sort(key=lambda r: (r.source.filed, r.source.accession))
            self._rows[key] = out
        return self._rows[key]

    # --- one label, one period --------------------------------------------
    def annual(self, label: str, end: date, unit: str = "USD") -> Fact | None:
        """Newest version of a full-year or year-end figure known at `asof`."""
        hits = [r for r in self.rows(label, unit) if r.end == end and r.source.form in ANNUAL_FORMS
                and (r.start is None or 340 <= r.days <= 380)]
        return Fact(hits[-1].value, end, (hits[-1].source,)) if hits else None

    def instant(self, label: str, end: date) -> Fact | None:
        hits = [r for r in self.rows(label) if r.end == end and r.start is None]
        return Fact(hits[-1].value, end, (hits[-1].source,)) if hits else None

    def trailing(self, label: str, year_end: date) -> Fact | None:
        """Last 12 months = full year + this year to date - same part of last year."""
        base = self.annual(label, year_end)
        if not base:
            return None
        rows = [r for r in self.rows(label) if r.start]
        cur = [r for r in rows if _near(r.start, year_end + timedelta(days=1), 7) and 80 <= r.days <= 290]
        if not cur:
            return None
        now = max(cur, key=lambda r: (r.end, r.source.filed))
        prior = [r for r in rows if _near(r.end, now.end - timedelta(days=364), 10) and abs(r.days - now.days) <= 10]
        if not prior:
            return None
        old = prior[-1]
        return Fact(base.value + now.value - old.value, now.end, (*base.sources, now.source, old.source),
                    "full year + year to date - prior year to date")

    # --- fiscal calendar ---------------------------------------------------
    def fiscal_year_ends(self) -> tuple[list[date], bool]:
        """Year ends in order, and whether an earlier gap or changed year end was cut off."""
        ends = sorted({r.end for lab in ("NetIncomeLoss", "ProfitLoss") for r in self.rows(lab)
                       if r.source.form in ANNUAL_FORMS and 340 <= r.days <= 380})
        clean: list[date] = []
        for e in ends:
            if clean and (e - clean[-1]).days < 20:
                clean[-1] = e
            else:
                clean.append(e)
        run = clean[-1:]
        for e in reversed(clean[:-1]):
            if not 340 <= (run[0] - e).days <= 385:
                return run, True
            run.insert(0, e)
        return run, False

    # --- shares ------------------------------------------------------------
    def share_rows(self) -> tuple[list[_Row], list[str]]:
        """Diluted share rows with unit errors fixed and splits applied to older filings."""
        notes: list[str] = []
        rows = [r for lab in SHARES for r in self.rows(lab, "shares") if r.start and r.value > 0]
        if not rows:
            return [], notes
        cover = {r.source.accession: r.value for r in
                 self.rows("EntityCommonStockSharesOutstanding", "shares", self.dei) if r.value > 0}
        eps = {(r.start, r.end, r.source.accession): r.value for r in self.rows("EarningsPerShareDiluted", "USD/shares")}
        income = {(r.start, r.end, r.source.accession): r.value for r in self.rows("NetIncomeLoss")}
        fixed = []
        for r in rows:
            k = (r.start, r.end, r.source.accession)
            expected = cover.get(r.source.accession)
            if expected is None and eps.get(k) and income.get(k):
                expected = income[k] / eps[k]
            scale = 1.0
            if expected and expected > 0:
                scale = next((s for s in (1e3, 1e6) if 0.5 <= expected / (r.value * s) <= 2), 1.0)
            if scale != 1:
                notes.append(f"Share count was filed in units of {scale:,.0f}; converted to single shares.")
            fixed.append(replace(r, value=r.value * scale))

        by_filing: dict[str, dict] = defaultdict(dict)
        order: dict[str, tuple[date, str]] = {}
        for r in fixed:
            by_filing[r.source.accession][(r.start, r.end)] = r.value
            order[r.source.accession] = (r.source.filed, r.source.accession)
        filings = sorted(order, key=order.__getitem__)
        factor = {filings[-1]: 1.0}
        for i in range(len(filings) - 2, -1, -1):
            a = filings[i]
            factor[a] = factor[filings[i + 1]]
            for b in filings[i + 1:]:
                shared = by_filing[a].keys() & by_filing[b].keys()
                if shared:
                    split = _split_ratio(statistics.median(by_filing[b][k] / by_filing[a][k] for k in shared))
                    factor[a] = factor[b] * split
                    if split != 1:
                        notes.append(f"Adjusted older share counts for a {split:g}-for-1 split.")
                    break
        return ([replace(r, value=r.value * factor[r.source.accession]) for r in fixed],
                list(dict.fromkeys(notes)))

    # --- rules -------------------------------------------------------------
    def resolve(self, get: Callable[[str], Fact | None]) -> dict[str, Fact]:
        """Apply the label rules using `get`, which looks up one label for one period."""
        out: dict[str, Fact] = {}

        def first(labels: list[str]) -> Fact | None:
            return next((f for f in map(get, labels) if f), None)

        def largest(labels: list[str]) -> Fact | None:
            return max((f for f in map(get, labels) if f), key=lambda f: f.value, default=None)

        for concept, labels in FIRST.items():
            if f := first(labels):
                out[concept] = f
        for concept, labels in LARGEST.items():
            if f := largest(labels):
                out[concept] = f

        if "pretax" not in out:
            home = get("IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic")
            abroad = get("IncomeLossFromContinuingOperationsBeforeIncomeTaxesForeign")
            if home and abroad:
                out["pretax"] = combine(home.value + abroad.value, home, abroad)

        da = largest(DA_TOTAL)
        dep, amort = get("Depreciation"), get("AmortizationOfIntangibleAssets")
        # Some companies use a "total" label for only a small slice, below depreciation alone.
        if not da or (dep and da.value < dep.value):
            if dep:
                parts = [p for p in (dep, amort) if p]
                da = combine(sum(p.value for p in parts), *parts,
                             note="" if amort else "depreciation only; no amortization reported")
        if da:
            out["depreciation"] = da

        if op := get("OperatingIncomeLoss"):
            out["operating_income"] = op
        elif "pretax" in out:
            parts = [out["pretax"], *([out["interest"]] if "interest" in out else [])]
            out["operating_income"] = combine(sum(p.value for p in parts), *parts,
                                              note="estimated as pre-tax income plus interest")

        if eq := get("StockholdersEquity"):
            out["equity"] = eq
        elif total := get("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"):
            minority = get("MinorityInterest")
            out["equity"] = combine(total.value - minority.value, total, minority) if minority else total

        if debt := self._debt(get, first, largest):
            out["debt"] = debt

        # Profit from businesses already sold or spun off will not recur.
        if "net_income" in out:
            gone = out.get("discontinued")
            if gone and gone.value:
                out["earnings"] = combine(out["net_income"].value - gone.value, out["net_income"], gone,
                                          note="excludes discontinued businesses")
            else:
                out["earnings"] = out["net_income"]
        return out

    @staticmethod
    def _debt(get, first, largest) -> Fact | None:
        long, total = first(DEBT_LONG), get("LongTermDebt")
        current_all, part, short = get("DebtCurrent"), first(DEBT_CURRENT_PART), largest(DEBT_SHORT)
        other = get("OtherShortTermBorrowings")
        if other and short and short.label == "CommercialPaper":
            short = combine(short.value + other.value, short, other)
        if long:
            # A company-wide current figure already covers both pieces when it is the larger.
            pieces = [p for p in (part, short) if p]
            if current_all and current_all.value >= sum(p.value for p in pieces) * 0.999:
                pieces = [current_all]
            elif current_all and part and short and short.value >= current_all.value * 0.95:
                pieces = [current_all]  # "short-term borrowings" already includes the current part
            return combine(long.value + sum(p.value for p in pieces), long, *pieces)
        if total:
            return combine(total.value + (short.value if short else 0), total, *([short] if short else []))
        return None  # short-term debt alone would badly understate the total

    # --- everything together ----------------------------------------------
    def financials(self, max_years: int) -> Financials:
        ends, cut = self.fiscal_year_ends()
        flags = ["Earlier years were left out because the fiscal calendar changed or has a gap."] if cut else []
        share_rows, notes = self.share_rows()
        flags += notes
        years = []
        for end in ends[-max_years:]:
            p = Period(end, self.resolve(lambda lab, e=end: self.annual(lab, e)))
            hits = [r for r in share_rows if r.end == end and 340 <= r.days <= 380 and r.source.form in ANNUAL_FORMS]
            if hits:
                p.facts["shares"] = Fact(hits[-1].value, end, (hits[-1].source,))
            years.append(p)
        if not years:
            return Financials([], None, Period(self.asof), None, flags)

        ttm = None
        trailing = self.resolve(lambda lab: self.trailing(lab, ends[-1]))
        needed = ("revenue", "earnings", "operating_income", "operating_cash_flow", "capex", "depreciation")
        if all(k in trailing for k in needed) and len({trailing[k].end for k in needed}) == 1:
            ttm = Period(trailing["revenue"].end, trailing)

        balance_dates = [r.end for r in self.rows("Assets") if r.start is None and r.end >= ends[-1]]
        newest = max(balance_dates, default=ends[-1])
        balance = Period(newest, self.resolve(lambda lab: self.instant(lab, newest)))
        if "debt" not in balance.facts and "debt" in years[-1].facts:
            balance.facts["debt"] = replace(years[-1].facts["debt"], note="from the last annual report")
        shares = None
        if share_rows:
            r = max(share_rows, key=lambda r: (r.end, -r.days, r.source.filed))
            if (newest - r.end).days <= 200:
                shares = Fact(r.value, r.end, (r.source,))
            else:
                flags.append(f"The newest share count is from {r.end}, which is too old to use.")
        return Financials(years, ttm, balance, shares, flags)


def _split_ratio(ratio: float) -> float:
    """Snap to a real split ratio, or 1 when the difference is only a restatement."""
    for n in [1.5, *range(2, 51)]:
        for candidate in (float(n), 1 / n):
            if abs(ratio / candidate - 1) < 0.01:
                return candidate
    return 1.0
