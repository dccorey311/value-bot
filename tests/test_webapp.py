"""The web app: editing the watchlist, background checks and what survives a failure."""
import json
import time

import pytest
from helpers import ASOF, CFG, COMPANY, TREASURY, Filings

pytest.importorskip("flask")
from valuebot import watchlist as wl  # noqa: E402
from valuebot.prices import Bar  # noqa: E402
from valuebot.store import Store  # noqa: E402
from valuebot.web import DataError, LimitReached  # noqa: E402
from valuebot.webapp import create_app  # noqa: E402


class FakeWeb:
    broken = False

    def __init__(self, store):
        pass

    def cik(self, t):
        if t not in ("TEST", "ABC", "BRK-B"):
            raise DataError(f"The SEC has no company with ticker {t}.")
        return 1

    def company(self, cik):
        return {**COMPANY, "name": "<b>Test</b>"}

    def facts(self, cik):
        if FakeWeb.broken:
            raise DataError("HTTP 503 from sec.gov")
        return Filings().raw()

    def treasury_10y(self, day):
        return TREASURY


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(FakeWeb, "broken", False)
    db = tmp_path / "db.sqlite3"
    cfg = {**CFG, "universe": {**CFG["universe"], "tickers": ["TEST"]}}
    app = create_app(db, cfg, FakeWeb, background=False)
    checker = app.extensions["checker"]
    make = checker.make_app

    def dated():
        engine = make()
        engine.today = ASOF
        return engine
    checker.make_app = dated
    store = Store(db)
    from valuebot.prices import Prices
    Prices(store, None).save("TEST", [Bar(ASOF, 5.0)], ASOF, ASOF, "csv")
    site = app.test_client()
    site.post("/api/watchlist", json={"ticker": "TEST"})
    site.check, site.db, site.path, site.cfg = checker.work, store.db, db, cfg
    yield site
    store.db.close()


def listing(site):
    return {i["ticker"]: i for i in site.get("/api/watchlist").json["items"]}


def test_add_check_open_and_remove(site):
    assert listing(site)["TEST"]["checking"]
    assert site.post("/api/watchlist", json={"ticker": " brk.b "}).json == {"ticker": "BRK-B"}
    site.check()
    items = listing(site)
    r = items["TEST"]["result"]
    assert r["verdict"] == "Underpriced" and r["price"] == 5 and r["buy_below"] == pytest.approx(r["mid"] * 0.7)
    assert items["BRK-B"]["result"]["verdict"] == "No price"
    assert list(items) == ["TEST", "BRK-B"]  # the one with a price to act on comes first
    page = site.get("/company/TEST").text
    assert "Strongest argument against" in page and 'href="/"' in page and "<b>Test</b>" not in page
    assert site.delete("/api/watchlist/TEST").status_code == 204
    assert "TEST" not in listing(site) and site.get("/company/TEST").status_code == 404
    assert site.delete("/api/watchlist/TEST").status_code == 404


def test_removed_companies_stay_removed_after_a_restart(site):
    site.delete("/api/watchlist/TEST")
    again = create_app(site.path, site.cfg, FakeWeb, background=False).test_client()
    assert again.get("/api/watchlist").json["items"] == []


def test_clearing_can_be_undone(site):
    site.post("/api/watchlist", json={"ticker": "ABC"})
    assert site.delete("/api/watchlist").json == {"removed": ["TEST", "ABC"]} and listing(site) == {}


@pytest.mark.parametrize("body", [{"ticker": "NOPE"}, {"ticker": "TEST"}, {"ticker": ""}, {"ticker": "../etc"}, {"ticker": 5}, []])
def test_bad_additions_are_refused_with_a_reason(site, body):
    r = site.post("/api/watchlist", json=body)
    assert r.status_code == 400 and r.json["error"]
    assert list(listing(site)) == ["TEST"]


def test_forms_from_other_sites_are_refused(site):
    assert site.post("/api/watchlist", data={"ticker": "ABC"}).status_code == 415
    assert site.post("/api/recheck").status_code == 415


def test_failed_check_keeps_the_last_result_and_is_retried(site):
    site.check()
    FakeWeb.broken = True
    assert site.post("/api/recheck", json={}).status_code == 202
    site.check()
    item = listing(site)["TEST"]
    assert item["result"]["verdict"] == "Underpriced" and "503" in item["error"] and not item["checking"]
    watch = wl.Watchlist(Store(site.path))
    assert watch.next_due(time.time()) is None
    assert watch.next_due(time.time() + wl.REFRESH_SECONDS + 60) == "TEST"
    watch.store.db.close()


def test_one_crash_does_not_stop_the_others(site, monkeypatch):
    site.post("/api/watchlist", json={"ticker": "ABC"})
    real = wl.report.company_report
    monkeypatch.setattr(wl.report, "company_report", lambda a, *x: 1 / 0 if a.ticker == "TEST" else real(a, *x))
    site.check()
    items = listing(site)
    assert "unexpected" in items["TEST"]["error"] and items["ABC"]["result"]


def test_failing_quality_has_no_underpriced_price():
    from types import SimpleNamespace as NS
    case = lambda v: NS(value=v)
    a = NS(name="X", verdict="Fairly priced", reason="", price=1.0, price_date=ASOF, confidence="Low",
           quality=NS(share=0.5, passed=False), implied_growth=None,
           value=NS(low=case(1), mid=case(2), high=case(3), growth_history={}))
    assert wl.summarize(a, CFG)["buy_below"] is None


def test_key_is_never_sent_to_the_page(site, monkeypatch):
    monkeypatch.setenv("TIINGO_API_KEY", "secret-key")
    monkeypatch.setenv("SEC_CONTACT", "Jane jane@example.com")
    r = site.get("/api/watchlist")
    assert r.json["prices"] is True
    assert "secret-key" not in r.text and "jane" not in r.text


def test_home_and_health(site):
    home = site.get("/")
    assert "Add a company" in home.text and "script-src 'self'" in home.headers["Content-Security-Policy"]
    assert site.get("/health").json == {"ok": True}
    assert json.loads(site.get("/api/watchlist").text)["prices"] is False


@pytest.fixture
def limited(site, monkeypatch):
    """Tiingo refuses every request; returns the list of requests made."""
    from valuebot.prices import Prices
    asked = []

    def refuse(self, ticker, *a, **k):
        asked.append(ticker)
        raise LimitReached("limit")
    monkeypatch.setenv("TIINGO_API_KEY", "k")
    monkeypatch.setattr(Prices, "_download", refuse)
    monkeypatch.setattr(Prices, "refresh_quotes", lambda self, tickers: None)
    return asked


def test_nothing_more_is_asked_once_the_bulk_price_request_is_refused(site, limited, monkeypatch):
    from valuebot.prices import Prices

    def refuse(self, tickers):
        raise LimitReached("limit")
    monkeypatch.setattr(Prices, "refresh_quotes", refuse)
    site.post("/api/watchlist", json={"ticker": "ABC"})
    site.check()
    assert limited == [] and all(i["result"]["mid"] for i in listing(site).values())


def test_price_limit_uses_recent_saved_prices_and_stops_asking(site, limited):
    from datetime import timedelta
    long_ago = ASOF - timedelta(days=900)
    site.db.execute("UPDATE price_ranges SET start=?", (long_ago.isoformat(),))
    site.db.commit()
    site.post("/api/watchlist", json={"ticker": "ABC"})
    site.check()
    items = listing(site)
    assert items["TEST"]["result"]["price"] == 5 and items["TEST"]["error"] is None
    assert items["ABC"]["result"]["verdict"] == "No price" and items["ABC"]["result"]["mid"] and items["ABC"]["error"] == wl.WAITING
    assert limited == ["ABC"]


def test_price_limit_warns_when_a_split_could_be_missed(site, limited):
    site.check()  # only one day of prices is stored
    item = listing(site)["TEST"]
    assert item["result"] and "split" in item["error"]
    create_app(site.path, site.cfg, FakeWeb, background=False)  # restarting tries again at once
    assert listing(site)["TEST"]["checking"]


def test_limit_reply_is_not_retried(monkeypatch):
    import urllib.error
    import urllib.request

    from valuebot.web import Web
    tries = []

    def refuse(req, timeout):
        tries.append(1)
        raise urllib.error.HTTPError(req.full_url, 429, "", {}, None)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(LimitReached):
        Web(Store(":memory:")).get("https://api.tiingo.com/tiingo/daily/KO/prices")
    assert len(tries) == 1
