"""Finds small and mid-size US companies that are growing, profitable and not too costly.

The SEC publishes each figure for all companies at once, so the whole market can be screened
with a few dozen requests. Everything here is a filter or a sum: no forecasts and no advice.
Companies missing a needed figure are left out rather than guessed at.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date

from .analyze import sector_of
from .cli import App
from .web import DataError

log = logging.getLogger(__name__)

REVENUE = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax"]
PLANT, SOFTWARE = "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToDevelopSoftware"
LEASED_OUT, ALL_ASSETS = "PaymentsToAcquireEquipmentOnLease", "PaymentsToAcquireProductiveAssets"
SHARES = "WeightedAverageNumberOfDilutedSharesOutstanding"
EXCHANGES = {"Nasdaq", "NYSE"}
MAX_PRICES = 300


SCHEMA = "CREATE TABLE IF NOT EXISTS growth(ticker TEXT PRIMARY KEY, data TEXT)"


@dataclass
class Growth:
    """Growth figures for one company. None means the figure was not reported in a usable way."""
    ticker: str
    revenue: float
    year: int
    growth_1y: float
    growth_3y: float | None
    quarter: str | None
    growth_quarter: float | None
    margin: float | None
    cash_margin: float | None
    share_growth: float | None
    market_value: float | None = None
    market_value_from: str = ""  # "price", or "filing" when no current price is available
    price: float | None = None
    price_date: str | None = None
    name: str = ""
    sector: str = ""

    @property
    def cash_yield(self) -> float | None:
        if self.cash_margin is None or self.market_value_from != "price":
            return None
        return self.cash_margin * self.revenue / self.market_value

    def tests(self) -> list[tuple[str, int | None, str]]:
        """Seven tests worth two points each. A missing figure earns nothing."""
        none = "not reported in a usable way"
        text = lambda v, t: none if v is None else t(v)
        slowing = None if self.growth_quarter is None else (
            2 if self.growth_quarter >= max(self.growth_1y, 0.10) else grade(self.growth_quarter, 9, 0.10))
        return [
            ("Sales growth", grade(self.growth_1y, 0.25, 0.15), f"{self.growth_1y:.0%} in {self.year}"),
            ("Steady growth", grade(self.growth_3y, 0.20, 0.12), text(self.growth_3y, lambda v: f"{v:.0%} a year over three years")),
            ("Not slowing", slowing, text(self.growth_quarter, lambda v: f"{v:.0%} in {self.quarter}, against a year earlier")),
            ("Profit margin", grade(self.margin, 0.15, 0.05), text(self.margin, lambda v: f"{v:.0%} of sales, before interest and tax")),
            ("Cash left over", grade(self.cash_margin, 0.10, 0.001), text(self.cash_margin, lambda v: f"{v:.0%} of sales, after investment and stock pay")),
            ("Few new shares", grade(self.share_growth, 0.01, 0.03, lower=True), text(self.share_growth, lambda v: f"share count {v:+.1%} in a year")),
            ("Price", grade(self.cash_yield, 0.04, 0.02), text(self.cash_yield, lambda v: f"cash left over is {v:.1%} of what the company costs"))]

    def misses(self, c: dict, size: bool = True) -> list[str]:
        """Every rule in [growth] that this company does not meet."""
        out = []

        def need(value, ok, bad: str, missing: str) -> None:
            if value is None:
                out.append(missing)
            elif not ok(value):
                out.append(bad)
        if size:
            v = self.market_value
            need(v, lambda x: x <= c["max_market_value"], f"too large ({dollars(v or 0)})", "size unknown")
            if v is not None and v < c["min_market_value"]:
                out.append(f"too small ({dollars(v)})")
        need(self.revenue, lambda x: x >= c["min_revenue"], "sales too low", "")
        need(self.growth_1y, lambda x: x >= c["min_sales_growth"], f"sales grew only {self.growth_1y:.1%} last year"
             if self.growth_1y > 0 else "sales did not grow last year", "")
        need(self.growth_3y, lambda x: x >= c["min_sales_growth_3y"], "slow growth over three years", "no three-year record")
        need(self.growth_quarter, lambda x: x >= c["min_quarter_growth"], "slow latest quarter", "no recent quarter")
        need(self.margin, lambda x: x > 0, "loses money", "operating profit unknown")
        need(self.share_growth, lambda x: x <= c["max_share_growth"], "issuing many new shares", "share count unknown")
        return out

    def to_dict(self, c: dict) -> dict:
        tests = self.tests()
        return {**asdict(self), "cash_yield": self.cash_yield, "tests": tests, "points": sum(p or 0 for _, p, _ in tests),
                "possible": 2 * len(tests), "misses": self.misses(c),
                "caution": "Check whether this growth came from buying another company."
                if max(self.growth_1y, self.growth_quarter or 0) > 0.6 else ""}


def dollars(x: float) -> str:
    return f"${x / 1e12:,.1f}T" if x >= 1e12 else f"${x / 1e9:,.1f}B" if x >= 1e9 else f"${x / 1e6:,.0f}M"


def quarters(today: date, count: int) -> list[tuple[int, int]]:
    """The last finished quarters, newest first."""
    y, q, out = today.year, (today.month - 1) // 3 + 1, []
    for _ in range(count):
        y, q = (y - 1, 4) if q == 1 else (y, q - 1)
        out.append((y, q))
    return out


def largest(web, labels: list[str], period: str) -> dict[int, float]:
    """A company may use a narrower label for part of a figure, so its largest one is the total."""
    out: dict[int, float] = {}
    for label in labels:
        for cik, v in web.frame(label, period).items():
            out[cik] = max(v, out.get(cik, v))
    return out


def grade(value: float | None, good: float, ok: float, lower: bool = False) -> int | None:
    if value is None:
        return None
    if lower:
        value, good, ok = -value, -good, -ok
    return 2 if value >= good else 1 if value >= ok else 0


def _add(*parts: dict[int, float]) -> dict[int, float]:
    """Sum of figures; companies missing the first one are left out."""
    return {cik: v + sum(p.get(cik, 0.0) for p in parts[1:]) for cik, v in parts[0].items()}


def find(app: App, watched: list[str] = ()) -> dict:
    """Screen the market. Saves growth figures for every company, and returns those that meet all the rules."""
    web, c, today = app.web, app.cfg["growth"], app.today
    years = range(today.year - 1, today.year - 6, -1)
    revenue = {y: largest(web, REVENUE, f"CY{y}") for y in years}
    recent = quarters(today, 3)
    by_quarter = {(y - back, q): largest(web, REVENUE, f"CY{y - back}Q{q}") for y, q in recent for back in (0, 1)}
    operating, free, shares_year = {}, {}, {}
    for y in years[:2]:
        operating[y] = web.frame("OperatingIncomeLoss", f"CY{y}")
        spending = _add(web.frame(PLANT, f"CY{y}"), web.frame(SOFTWARE, f"CY{y}"), web.frame(LEASED_OUT, f"CY{y}"))
        for cik, v in web.frame(ALL_ASSETS, f"CY{y}").items():
            spending[cik] = max(v, spending.get(cik, v))
        cash, stock = web.frame("NetCashProvidedByUsedInOperatingActivities", f"CY{y}"), web.frame("ShareBasedCompensation", f"CY{y}")
        # Without all three figures, cash left over is unknown. Treating a gap as zero would flatter the company.
        free[y] = {k: cash[k] - spending[k] - stock[k] for k in cash.keys() & spending.keys() & stock.keys()}
    for y in years[:3]:
        shares_year[y] = web.frame(SHARES, f"CY{y}", "shares")
    shares_now: dict[int, float] = {}
    for y, q in reversed(recent):
        shares_now |= web.frame(SHARES, f"CY{y}Q{q}", "shares")
    # Measured once a year at the middle of the fiscal year, so it is old, but it needs no price.
    public_value: dict[int, float] = {}
    for y, q in reversed(quarters(today, 7)):
        public_value |= web.frame("EntityPublicFloat", f"CY{y}Q{q}I", "USD", "dei")

    found: dict[int, Growth] = {}
    for cik, (ticker, exchange) in web.listed().items():
        year = next((y for y in years[:2] if cik in revenue[y]), None)
        if exchange not in EXCHANGES or year is None:
            continue
        now, before, older = (revenue[y].get(cik) for y in (year, year - 1, year - 3))
        if now <= 0 or not before or before <= 0:
            continue
        quarter = next(((y, q) for y, q in recent if cik in by_quarter[y, q] and by_quarter[y - 1, q].get(cik, 0) > 0), None)
        held, held_before = shares_year[year].get(cik), shares_year[year - 1].get(cik)
        left = free[year].get(cik)
        found[cik] = Growth(
            ticker, now, year, now / before - 1, (now / older) ** (1 / 3) - 1 if older and older > 0 else None,
            f"Q{quarter[1]} {quarter[0]}" if quarter else None,
            by_quarter[quarter][cik] / by_quarter[quarter[0] - 1, quarter[1]][cik] - 1 if quarter else None,
            operating[year][cik] / now if cik in operating[year] else None, left / now if left is not None else None,
            held / held_before - 1 if held and held_before else None)

    # Only companies that could pass, or that are being watched, need a price.
    likely = [k for k, g in found.items() if not g.misses(c, size=False)
              and c["min_market_value"] / 4 <= public_value.get(k, 0) <= c["max_market_value"] * 2][:MAX_PRICES]
    wanted = {found[k].ticker for k in likely} | {t for t in watched}
    note = ""
    try:
        app.prices.refresh_quotes(sorted(wanted))
    except DataError as e:
        log.warning("Prices for the growth list: %s", e)
        note = "Current prices are not available yet, so sizes come from each company's last annual report and price is not scored."
    for cik, g in found.items():
        rough, shares = public_value.get(cik), shares_now.get(cik) or shares_year[g.year].get(cik)
        quote = app.prices.quote(g.ticker) if g.ticker in wanted else None
        if quote and shares and (today - quote.day).days <= app.cfg["data"]["max_price_age_days"]:
            value = quote.close * shares
            # Far from the filed value means a unit error, a missing share class or a split.
            if rough and 0.2 <= value / rough <= 12:
                g.market_value, g.market_value_from = value, "price"
                g.price, g.price_date = quote.close, quote.day.isoformat()
        elif rough:
            g.market_value, g.market_value_from = rough, "filing"

    items = []
    for cik in likely:
        g = found[cik]
        if g.misses(c):
            continue
        info = web.company(cik)
        if not info.get("sic") or 6000 <= int(info["sic"]) <= 6799:
            continue  # sales growth means something different for banks, insurers and property companies
        g.name, g.sector = info["name"], sector_of(info["sic"])
        items.append(g.to_dict(c))
    items.sort(key=lambda f: (-f["points"], -f["growth_3y"], f["ticker"]))
    app.store.db.execute(SCHEMA)
    with app.store.db as db:
        db.execute("DELETE FROM growth")
        db.executemany("INSERT INTO growth VALUES(?,?)", [(g.ticker, json.dumps(g.to_dict(c))) for g in found.values()])
    return {"checked": time.time(), "note": note, "screened": len(found), "passed": len(items), "items": items[: c["show"]],
            "rules": c}


class Finder(threading.Thread):
    """Screens the market once a day, and again within the hour if prices were missing."""

    def __init__(self, make_app: Callable[[], App]):
        super().__init__(daemon=True, name="finder")
        self.make_app, self.busy = make_app, False

    def run(self) -> None:
        while True:
            try:
                self.work()
            except Exception:
                log.exception("The growth screen hit a problem and will try again")
            time.sleep(300)

    def work(self) -> None:
        app = self.make_app()
        try:
            state = app.store.get_state("growth") or {}
            wait = 3600 if state.get("note") or state.get("error") else 24 * 3600
            if time.time() - state.get("tried", 0) < wait and state.get("rules", app.cfg["growth"]) == app.cfg["growth"]:
                return
            self.busy = True
            watched = [t for t, in app.store.db.execute("SELECT ticker FROM watchlist")]
            try:
                state = {**find(app, watched), "error": None}
            except DataError as e:
                state |= {"error": str(e)}  # keep the last good list
            app.store.set_state("growth", {**state, "tried": time.time()})
        finally:
            self.busy = False
            app.store.db.close()
