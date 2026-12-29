"""The growth search: which companies pass, and what happens when figures are missing."""
import time
from datetime import date

import pytest
from helpers import CFG

from valuebot import growth
from valuebot.cli import App
from valuebot.store import Store
from valuebot.watchlist import Watchlist
from valuebot.web import DataError, LimitReached

TODAY = date(2026, 12, 29)
M = 1e6
GOOD = {"rev": {2025: 200, 2024: 150, 2022: 90}, "q": (60, 45), "op": 40, "cash": 50, "plant": 5, "stock": 5,
        "shares": (100, 99.5), "float": 2000, "price": 20.0}


class Market:
    """Serves the SEC's market-wide figures for made-up companies."""

    def __init__(self, **companies):
        self.companies = {i: (t, {**GOOD, **c}) for i, (t, c) in enumerate(companies.items(), 1)}
        self.down = False

    def listed(self):
        return {i: (t, c.get("exchange", "NYSE")) for i, (t, c) in self.companies.items()}

    def company(self, cik):
        return {"name": f"Company {cik}", "sic": self.companies[cik][1].get("sic", "3570")}

    def frame(self, label, period, unit="USD", book="us-gaap"):
        if self.down:
            raise DataError("HTTP 503 from data.sec.gov")
        pick = {("Revenues", "CY2026Q3"): lambda c: c["q"][0], ("Revenues", "CY2025Q3"): lambda c: c["q"][1],
                ("OperatingIncomeLoss", "CY2025"): lambda c: c["op"],
                ("NetCashProvidedByUsedInOperatingActivities", "CY2025"): lambda c: c["cash"],
                (growth.PLANT, "CY2025"): lambda c: c["plant"], (growth.LEASED_OUT, "CY2025"): lambda c: c.get("leased"),
                ("ShareBasedCompensation", "CY2025"): lambda c: c["stock"],
                (growth.SHARES, "CY2025"): lambda c: c["shares"][0], (growth.SHARES, "CY2024"): lambda c: c["shares"][1],
                ("EntityPublicFloat", "CY2025Q2I"): lambda c: c["float"]}.get((label, period))
        if label == "Revenues" and len(period) == 6:
            pick = lambda c: c["rev"].get(int(period[2:]))
        if not pick:
            return {}
        return {i: v * M for i, (_, c) in self.companies.items() if (v := pick(c)) is not None}


def search(market, limited=False, watched=()):
    app = App(CFG, Store(":memory:"), market, TODAY)
    Watchlist(app.store)

    def quotes(tickers):
        app.asked = tickers
        if limited:
            raise LimitReached("limit")
        with app.store.db as db:
            db.executemany("REPLACE INTO quotes VALUES(?,?,?)", [(t, "2026-12-28", c["price"]) for t, c in market.companies.values() if t in tickers])
    app.prices.refresh_quotes = quotes
    return app, growth.find(app, list(watched))


def saved(app):
    import json
    return {t: json.loads(d) for t, d in app.store.db.execute("SELECT ticker, data FROM growth")}


def test_figures_and_score_match_a_hand_worked_example():
    _, r = search(Market(GOOD={}))
    g, = r["items"]
    assert g["growth_1y"] == pytest.approx(1 / 3) and g["growth_3y"] == pytest.approx((200 / 90) ** (1 / 3) - 1)
    assert g["growth_quarter"] == pytest.approx(1 / 3) and g["quarter"] == "Q3 2026" and g["margin"] == pytest.approx(0.2)
    assert g["market_value"] == 2000 * M and g["market_value_from"] == "price"
    assert g["cash_yield"] == pytest.approx(40 / 2000)  # 50 cash - 5 equipment - 5 stock pay
    assert [p for _, p, _ in g["tests"]] == [2, 2, 2, 2, 2, 2, 1] and g["points"] == 13 and g["misses"] == []


@pytest.mark.parametrize("change, reason", [
    ({"price": 200.0, "float": 18000}, "too large ($20.0B)"), ({"price": 2.0, "float": 200}, "too small ($200M)"),
    ({"rev": {2025: 200, 2024: 190, 2022: 90}}, "sales grew only 5.3% last year"), ({"q": (46, 45)}, "slow latest quarter"),
    ({"op": -5}, "loses money"), ({"shares": (100, 80)}, "issuing many new shares"),
    ({"rev": {2025: 200, 2024: 150}}, "no three-year record"), ({"op": None}, "operating profit unknown")])
def test_each_rule_keeps_a_company_out_and_says_why(change, reason):
    app, r = search(Market(BAD=change, GOOD={}), watched=["BAD"])
    assert [g["ticker"] for g in r["items"]] == ["GOOD"]
    assert reason in saved(app)["BAD"]["misses"]


@pytest.mark.parametrize("change", [{"sic": "6021"}, {"exchange": "OTC"}])
def test_banks_and_over_the_counter_shares_are_left_out(change):
    assert search(Market(X=change))[1]["items"] == []


@pytest.mark.parametrize("gap", ["plant", "stock", "cash"])
def test_missing_spending_is_unknown_not_zero(gap):
    g, = search(Market(X={gap: None}))[1]["items"]
    assert g["cash_margin"] is None and g["cash_yield"] is None and g["points"] == 10


def test_equipment_bought_to_rent_out_counts_as_spending():
    g, = search(Market(X={"leased": 100}))[1]["items"]
    assert g["cash_margin"] == pytest.approx(-0.3)


def test_price_that_contradicts_the_filing_is_not_trusted():
    app, r = search(Market(X={"price": 0.02}), watched=["X"])  # e.g. a share count filed in the wrong unit
    assert r["items"] == [] and saved(app)["X"]["market_value"] is None


def test_without_prices_the_list_still_appears():
    _, r = search(Market(GOOD={}), limited=True)
    g, = r["items"]
    assert g["market_value_from"] == "filing" and g["cash_yield"] is None and g["points"] == 12 and r["note"]


def test_finder_runs_daily_and_keeps_the_last_list_when_the_sec_is_down(tmp_path):
    market, path = Market(GOOD={}), tmp_path / "db"
    Watchlist(Store(path))
    finder = growth.Finder(lambda: App(CFG, Store(path), market, TODAY))
    finder.work()
    store = Store(path)
    first = store.get_state("growth")
    assert first["passed"] == 1 and first["error"] is None
    market.down = True
    finder.work()
    assert store.get_state("growth") == first  # not due yet
    store.set_state("growth", {**first, "tried": time.time() - 25 * 3600})
    finder.work()
    again = store.get_state("growth")
    assert again["items"] == first["items"] and "503" in again["error"] and not finder.busy


def test_quarters_go_back_across_years():
    assert growth.quarters(date(2027, 2, 1), 3) == [(2026, 4), (2026, 3), (2026, 2)]
