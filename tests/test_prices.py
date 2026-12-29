"""Price downloads: ask only for missing days, and never claim days that did not arrive."""
import json
from datetime import date, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from valuebot.prices import Bar, Prices
from valuebot.store import Store
from valuebot.web import DataError, Web

MON, TUE, WED, FRI = date(2025, 3, 3), date(2025, 3, 4), date(2025, 3, 5), date(2025, 3, 7)
JAN = date(2025, 1, 1)  # a holiday


class Tiingo:
    """Serves weekday prices up to `published`, and records the range of each request."""

    def __init__(self, monkeypatch, published, listed=date(2000, 1, 3), closed=(JAN,)):
        monkeypatch.setenv("TIINGO_API_KEY", "k")
        self.store, self.published, self.listed, self.closed, self.asked = Store(":memory:"), published, listed, closed, []
        self.fail = False
        web = Web(self.store)
        monkeypatch.setattr(web, "_download", self.serve)
        self.prices = Prices(self.store, web)

    def serve(self, url, headers):
        if self.fail:
            raise DataError("HTTP 429")
        q = parse_qs(urlparse(url).query)
        start, end = (date.fromisoformat(q[k][0]) for k in ("startDate", "endDate"))
        self.asked.append((start, end))
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        return json.dumps([{"date": f"{d}T00:00:00.000Z", "close": 10, "divCash": 0, "splitFactor": 1} for d in days
                           if d.weekday() < 5 and self.listed <= d <= self.published and d not in self.closed]).encode()

    def next_hour(self):
        """Forget cached downloads, as happens after an hour."""
        self.asked.clear()
        self.store.db.execute("DELETE FROM cache")

    @property
    def range(self):
        return self.store.db.execute("SELECT start, end FROM price_ranges").fetchone()


def test_only_days_after_the_last_stored_one_are_fetched(monkeypatch):
    t = Tiingo(monkeypatch, published=MON)
    assert len(t.prices.bars("X", JAN, TUE)) == 43  # Tuesday is not published yet
    assert t.asked == [(JAN, TUE)] and t.range == ("2025-01-01", "2025-03-03")
    t.next_hour()
    t.published = WED
    assert t.prices.bars("X", JAN, WED)[-1].day == WED
    assert t.asked == [(TUE, WED)] and t.range == ("2025-01-01", "2025-03-05")
    t.next_hour()
    assert len(t.prices.bars("X", JAN, WED)) == 45 and t.asked == []


def test_unpublished_day_is_asked_for_again(monkeypatch):
    t = Tiingo(monkeypatch, published=MON)
    t.prices.bars("X", JAN, MON)
    t.prices.bars("X", JAN, TUE)
    assert t.range[1] == "2025-03-03"
    t.next_hour()
    t.published = TUE
    assert t.prices.bars("X", JAN, TUE)[-1].day == TUE and t.asked == [(TUE, TUE)]


def test_weekends_need_no_request(monkeypatch):
    t = Tiingo(monkeypatch, published=FRI)
    t.prices.bars("X", JAN, FRI)
    t.next_hour()
    assert t.prices.latest("X", FRI + timedelta(days=2), 7).day == FRI
    assert t.asked == []


@pytest.mark.parametrize("stored_from", [date(2025, 1, 2), date(2025, 1, 8)])  # just after a holiday, and mid-week
def test_older_history_is_added_without_repeating_newer_days(monkeypatch, stored_from):
    t = Tiingo(monkeypatch, published=MON)
    t.prices.bars("X", stored_from, MON)
    t.next_hour()
    old = date(2024, 1, 2)
    bars = t.prices.bars("X", old, MON)
    assert bars[0].day == old and t.asked == [(old, stored_from - timedelta(days=1))]
    assert t.range == ("2024-01-02", "2025-03-03")


def test_empty_reply_marks_nothing(monkeypatch):
    t = Tiingo(monkeypatch, published=date(2020, 1, 1))
    assert t.prices.bars("X", JAN, MON) == [] and t.range is None
    t.next_hour()
    t.prices.bars("X", JAN, MON)
    assert t.asked == [(JAN, MON)]


def test_history_that_starts_late_is_not_claimed(monkeypatch):
    t = Tiingo(monkeypatch, published=MON, listed=date(2025, 2, 3))
    assert t.prices.bars("X", JAN, MON)[0].day == date(2025, 2, 3)
    assert t.range == ("2025-02-03", "2025-03-03")


def test_failed_download_keeps_what_is_stored(monkeypatch):
    t = Tiingo(monkeypatch, published=MON)
    t.prices.bars("X", JAN, MON)
    t.fail = True
    with pytest.raises(DataError):
        t.prices.bars("X", JAN, TUE)
    assert t.range == ("2025-01-01", "2025-03-03") and len(t.prices.bars("X", JAN, MON)) == 43


def test_backwards_range_is_empty_and_free(monkeypatch):
    t = Tiingo(monkeypatch, published=MON)
    assert t.prices.split_since("X", MON, MON) == 1 and t.asked == []


def test_import_merges_with_stored_range_only_when_it_connects(monkeypatch):
    p = Prices(Store(":memory:"), None)
    have = lambda: p.store.db.execute("SELECT start, end FROM price_ranges").fetchone()
    p.save("X", [Bar(MON, 10), Bar(FRI, 10)], MON, FRI, "csv")
    p.save("X", [Bar(WED, 11)], WED, WED, "csv")
    assert have() == ("2025-03-03", "2025-03-07")  # a small import does not shrink it
    after = FRI + timedelta(days=3)
    p.save("X", [Bar(after, 10)], after, after, "csv")
    assert have() == ("2025-03-03", "2025-03-10")  # only a weekend in between
    later = date(2025, 4, 1)
    p.save("X", [Bar(later, 10)], later, later, "csv")
    assert have() == ("2025-03-03", "2025-03-10")  # three weeks are missing
    assert len(p.bars("X", MON, later)) == 5


# --- latest prices for many companies at once ---------------------------------
def quoting(monkeypatch, rows):
    monkeypatch.setenv("TIINGO_API_KEY", "k")
    store, asked = Store(":memory:"), []
    web = Web(store)
    monkeypatch.setattr(web, "_download", lambda url, headers: asked.append(url) or json.dumps(rows).encode())
    return Prices(store, web), asked


def test_one_request_refreshes_every_price(monkeypatch):
    p, asked = quoting(monkeypatch, [{"ticker": "KO", "timestamp": "2025-03-07T21:00:00Z", "tngoLast": 10.5},
                                     {"ticker": "BRK-B", "timestamp": "2025-03-07T21:00:00Z", "tngoLast": None}])
    p.refresh_quotes(["ko", "BRK.B"])
    assert len(asked) == 1 and asked[0].endswith("?tickers=BRK-B,KO")
    assert p.quote("KO") == Bar(FRI, 10.5) and p.quote("BRK-B") is None


def test_quote_is_used_only_when_it_cannot_be_a_split(monkeypatch):
    p, _ = quoting(monkeypatch, [])
    p.downloads = False
    p.save("X", [Bar(WED, 100)], WED, WED, "csv")
    put = lambda price, day: p.store.db.execute("REPLACE INTO quotes VALUES('X',?,?)", (day.isoformat(), price))
    put(104, FRI)
    assert p.latest("X", FRI, 7) == Bar(FRI, 104)
    put(50, FRI)  # could be a 2-for-1 split, so the last known close is used until the history arrives
    assert p.latest("X", FRI, 7).close == 100
    put(104, MON)  # older than the close
    assert p.latest("X", FRI, 7).day == WED
