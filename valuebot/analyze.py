"""Puts scope, quality, value and price together into one verdict."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .config import Config
from .facts import REQUIRED, FactBook, Financials
from .quality import Quality, score
from .valuation import CannotValue, Valuation, implied_growth, value_company

UNDER, MAYBE, FAIR, OVER, TRAP, NO_VALUE, NO_PRICE = (
    "Underpriced", "Possibly underpriced", "Fairly priced", "Overpriced", "Cheap for a reason",
    "Can't value", "No price")


@dataclass
class Analysis:
    ticker: str
    name: str
    cik: int
    sector: str
    asof: date
    verdict: str
    reason: str
    out_of_scope: bool = False
    price: float | None = None
    price_date: date | None = None
    price_source: str = ""
    fin: Financials | None = None
    quality: Quality | None = None
    value: Valuation | None = None
    confidence: str = ""
    confidence_reasons: list[str] = field(default_factory=list)
    implied_growth: float | None = None
    counterpoint: str = ""
    flags: list[str] = field(default_factory=list)
    treasury: tuple[date, float] | None = None

    @property
    def upside_ratio(self) -> float | None:
        return self.price / self.value.mid.value if self.price and self.value else None


def sector_of(sic: str) -> str:
    n = int(sic or 0)
    groups = [(100, 999, "Agriculture"), (1000, 1499, "Energy and mining"), (1500, 1799, "Construction"),
              (2000, 2199, "Food and drink"), (2830, 2836, "Health care"), (2840, 2844, "Household products"),
              (2800, 2899, "Chemicals"), (2900, 2999, "Energy and mining"), (3570, 3579, "Technology"),
              (3660, 3679, "Technology"), (3710, 3719, "Autos"), (3840, 3851, "Health care"),
              (2200, 3999, "Industrial and consumer goods"), (4800, 4899, "Communications"),
              (4900, 4999, "Utilities"), (4000, 4799, "Transportation"), (5000, 5999, "Retail and wholesale"),
              (6000, 6799, "Financial"), (7370, 7379, "Technology"), (8000, 8099, "Health care")]
    return next((name for a, b, name in groups if a <= n <= b), "Services and other")


def classify(price: float, mid: float, quality_ok: bool, cfg: Config) -> str:
    c, gap = cfg["verdict"], round(price / mid - 1, 9)
    if gap > c["overpriced"]:
        return OVER
    if gap > -c["possibly_underpriced"]:
        return FAIR
    if not quality_ok:
        return TRAP
    return UNDER if gap <= -c["underpriced"] else MAYBE


def analyze(ticker: str, company: dict, raw_facts: dict, treasury: tuple[date, float], asof: date, cfg: Config,
            price: float | None = None, price_date: date | None = None, price_source: str = "",
            split_after=None, historical: bool = False) -> Analysis:
    """`asof` hides filings from that date on. `split_after(day)` gives splits since a filing date.

    Splits are counted from the filing date, not the period end, because a filing made
    after a split already restates its share counts."""
    a = Analysis(ticker, company["name"], int(company["cik"]), sector_of(company.get("sic", "")), asof, NO_VALUE, "",
                 price=price, price_date=price_date, price_source=price_source, treasury=treasury)
    d = cfg["data"]

    def stop(reason: str, scope: bool = False) -> Analysis:
        a.reason, a.out_of_scope = reason, scope
        a.verdict = NO_VALUE
        a.counterpoint = "This is not a judgment on the company. A person reading the filings may still be able to value it."
        return a

    if not company.get("tickers") and not historical:
        return stop("The SEC lists no active ticker for this filer. It may have merged, reorganized or been delisted.")
    if 6000 <= int(company.get("sic") or 0) <= 6799:
        return stop("Outside scope: banks, insurers, real estate and other financial companies need different methods.", True)

    fin = a.fin = FactBook(raw_facts, asof).financials(d["years"])
    a.flags += fin.flags
    if len(fin.years) < d["min_years"]:
        return stop(f"Outside scope: only {len(fin.years)} consecutive years of annual reports; {d['min_years']} are needed.", True)
    last = fin.years[-1]
    if (asof - last.end).days > d["max_statement_age_days"]:
        return stop(f"The newest annual figures are from {last.end}, which is too old.")
    missing = [k for k in REQUIRED if last.get(k) is None]
    if missing:
        return stop("The latest annual report is missing: " + ", ".join(m.replace("_", " ") for m in missing) + ".")
    if fin.shares is None:
        return stop("No reliable company-wide diluted share count was found.")
    if last.get("revenue") <= 0:
        return stop("The company reports no revenue.")
    profits = [p.get("earnings") for p in fin.years[-7:] if p.get("earnings") is not None]
    if sum(e <= 0 for e in profits) >= 3 or all(e <= 0 for e in profits[-2:]):
        return stop("Outside scope: the company has had persistent losses.", True)

    a.quality = score(fin, cfg)
    if a.quality.missing > 1:
        return stop("Too many quality measures could not be calculated.")
    shares = fin.shares.value * (split_after(max(s.filed for s in fin.shares.sources)) if split_after else 1.0)
    try:
        val = value_company(fin, shares, treasury[1], a.quality.typical_roic, cfg)
    except CannotValue as e:
        return stop(str(e))
    a.value = val
    a.flags += val.flags
    a.flags += [f"{c.replace('_', ' ').capitalize()}: {last.facts[c].note}." for c in ("operating_income", "depreciation")
                if last.facts[c].note]
    if a.quality.tiny_capital:
        a.flags.append("Invested capital is very small or negative, often because of large buybacks, "
                       "so return on capital says little.")
    if val.width > cfg["valuation"]["max_range_ratio"]:
        return stop(f"The low (${val.low.value:,.0f}) and high (${val.high.value:,.0f}) estimates are too far apart to be useful.")
    _confidence(a)
    if price is None:
        a.verdict, a.reason = NO_PRICE, "Fair value was estimated, but no current price is available to compare it with."
        return a

    a.verdict = classify(price, val.mid.value, a.quality.passed, cfg)
    a.implied_growth = implied_growth(val, price)
    gap = price / val.mid.value - 1
    side = "above" if gap >= 0 else "below"
    a.reason = (f"The price is {abs(gap):.0%} {side} the middle estimate of ${val.mid.value:,.2f}, and the business "
                f"{'passes' if a.quality.passed else 'fails'} the quality checks.")
    a.counterpoint = _counterpoint(a)
    return a


def _confidence(a: Analysis) -> None:
    val, reasons = a.value, []
    if val.width > 0.8:
        reasons.append("the value range is wide")
    if val.cyclical:
        reasons.append("profits are cyclical")
    if a.quality.missing:
        reasons.append("one quality measure is missing")
    if any(o.capped for o in val.history[-3:]):
        reasons.append("recent profits include unusual gains")
    if any("estimated" in f for f in a.flags):
        reasons.append("some figures had to be estimated")
    a.confidence = ("High", "Medium", "Low")[min(len(reasons), 2)]
    a.confidence_reasons = reasons


def _counterpoint(a: Analysis) -> str:
    """The strongest argument against the verdict, chosen by rule."""
    val, q, price = a.value, a.quality, a.price
    weak = [t for t in q.tests if t.points == 0] or [t for t in q.tests if t.points == 1]
    if a.verdict == OVER:
        if val.high.value >= price:
            return (f"With its best recent profit margins and {val.high.growth:.0%} yearly growth, the shares would be worth "
                    f"${val.high.value:,.2f}, which is at or above today's price.")
        if a.implied_growth is not None and val.best_past_growth is not None and a.implied_growth <= val.best_past_growth:
            return (f"The price assumes about {a.implied_growth:.0%} yearly growth. The company has managed "
                    f"{val.best_past_growth:.0%} over a past five-year stretch, so it is not impossible.")
        if q.passed:
            return ("This is a good business, and cautious estimates like these often undervalue good businesses "
                    "that keep finding profitable places to invest.")
        return "Investors may expect a recovery that past figures cannot show."
    if a.verdict in (UNDER, MAYBE):
        if val.low.value < price:
            return (f"If all capital spending is needed just to stand still and growth slows to {val.low.growth:.0%}, "
                    f"the shares are worth only ${val.low.value:,.2f}, below today's price.")
        if weak:
            return f"The market may be right to worry. Weakest point: {weak[0].name.lower()} ({weak[0].detail})."
        return "The market may know about a threat that has not reached the financial statements yet."
    if a.verdict == TRAP:
        return (f"Even weak businesses can be too cheap: the low estimate is ${val.low.value:,.2f} against a price of "
                f"${price:,.2f}, so a small improvement could pay off.")
    return (f"The range is wide, from ${val.low.value:,.2f} to ${val.high.value:,.2f}, so \"fair\" could hide "
            "a large mispricing either way.")
