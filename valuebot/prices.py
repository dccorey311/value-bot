"""Daily prices: Tiingo (free key), your own CSV files, or a price typed by hand."""
from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .store import Store
from .web import DataError, Web


@dataclass(frozen=True)
class Bar:
    day: date
    close: float  # actual closing price, not adjusted
    dividend: float = 0.0
    split: float = 1.0  # 4.0 on the day a 4-for-1 split takes effect


def total_returns(bars: list[Bar]) -> dict[date, float]:
    """Growth of $1 with dividends reinvested, by day."""
    level, out = 1.0, {}
    for prev, b in zip([None, *bars], bars):
        if prev:
            level *= (b.close * b.split + b.dividend) / prev.close
        out[b.day] = level
    return out


WEEK = timedelta(days=7)  # longer than any normal run of weekends and holidays


def _trading_possible(start: date, end: date) -> bool:
    """Whether the days from start to end include a weekday."""
    return any((start + timedelta(days=i)).weekday() < 5 for i in range((end - start).days + 1))


SPLIT_SUSPECT = 0.15  # a quote this far from the last close may be a split, so the daily history decides


class Prices:
    def __init__(self, store: Store, web: Web):
        self.store, self.web = store, web
        self.downloads = True  # turn off to use only what is stored

    def bars(self, ticker: str, start: date, end: date) -> list[Bar]:
        """Stored prices, topped up from Tiingo when a key is set."""
        t = ticker.upper()
        if self.downloads and os.environ.get("TIINGO_API_KEY") and start <= end:
            self._top_up(t, start, end)
        rows = self.store.db.execute(
            "SELECT date, close, dividend, split FROM prices WHERE ticker=? AND date BETWEEN ? AND ? ORDER BY date",
            (t, start.isoformat(), end.isoformat()))
        return [Bar(date.fromisoformat(d), c, v, s) for d, c, v, s in rows]

    def latest(self, ticker: str, asof: date, max_age_days: int) -> Bar:
        oldest = asof - timedelta(days=max_age_days)
        bars = self.bars(ticker, oldest, asof)
        quote = self.quote(ticker)
        if bars and quote and bars[-1].day < quote.day <= asof and self.plausible(quote, bars[-1]):
            return quote
        if not bars:
            hint = "" if os.environ.get("TIINGO_API_KEY") else " Set TIINGO_API_KEY in .env, import a CSV, or pass --price."
            raise DataError(f"No price for {ticker} in the last {max_age_days} days.{hint}")
        return bars[-1]

    @staticmethod
    def plausible(quote: Bar, close: Bar) -> bool:
        return abs(quote.close / close.close - 1) <= SPLIT_SUSPECT

    def quote(self, ticker: str) -> Bar | None:
        row = self.store.db.execute("SELECT day, price FROM quotes WHERE ticker=?", (ticker.upper(),)).fetchone()
        return Bar(date.fromisoformat(row[0]), row[1]) if row else None

    def last_close(self, ticker: str) -> Bar | None:
        row = self.store.db.execute("SELECT date, close FROM prices WHERE ticker=? ORDER BY date DESC LIMIT 1",
                                    (ticker.upper(),)).fetchone()
        return Bar(date.fromisoformat(row[0]), row[1]) if row else None

    def refresh_quotes(self, tickers: list[str]) -> None:
        """Latest price of many companies in a single request."""
        if not tickers or not self.downloads or not os.environ.get("TIINGO_API_KEY"):
            return
        names = ",".join(sorted({t.upper().replace(".", "-") for t in tickers}))
        body = self.web.get(f"https://api.tiingo.com/iex/?tickers={names}", 0.25,
                            {"Authorization": f"Token {os.environ['TIINGO_API_KEY']}"})
        rows = [(x["ticker"].upper(), x["timestamp"][:10], float(x["tngoLast"])) for x in json.loads(body)
                if x.get("tngoLast") and x.get("timestamp")]
        with self.store.db as db:
            db.executemany("REPLACE INTO quotes VALUES(?,?,?)", rows)

    def split_since(self, ticker: str, after: date, asof: date) -> float:
        factor = 1.0
        for b in self.bars(ticker, after + timedelta(days=1), asof):
            factor *= b.split
        return factor

    def _range(self, ticker: str) -> tuple[date, date] | None:
        """First and last day of the unbroken stretch already stored."""
        row = self.store.db.execute("SELECT start, end FROM price_ranges WHERE ticker=?", (ticker,)).fetchone()
        return (date.fromisoformat(row[0]), date.fromisoformat(row[1])) if row else None

    def covers(self, ticker: str, start: date, end: date) -> bool:
        have = self._range(ticker)
        return have is not None and have[0] <= start and have[1] >= end

    def _top_up(self, ticker: str, start: date, end: date) -> None:
        """Download only the days before and after what is stored, so the stretch stays unbroken."""
        have, day = self._range(ticker), timedelta(days=1)
        if not have:
            self._download(ticker, start, end)
            return
        if start < have[0] and _trading_possible(start, have[0] - day):
            self._download(ticker, start, have[0] - day, before_stored=True)
        if end > have[1] and _trading_possible(have[1] + day, end):
            self._download(ticker, have[1] + day, end)

    def _download(self, ticker: str, start: date, end: date, before_stored: bool = False) -> None:
        # The key goes in a header so it never appears in a URL, the cache or an error.
        url = (f"https://api.tiingo.com/tiingo/daily/{ticker.replace('.', '-')}/prices"
               f"?startDate={start}&endDate={end}&format=json")
        body = self.web.get(url, 1, {"Authorization": f"Token {os.environ['TIINGO_API_KEY']}"})
        bars = [Bar(date.fromisoformat(x["date"][:10]), float(x["close"]), float(x["divCash"]), float(x["splitFactor"]))
                for x in json.loads(body)]
        if not bars:
            return  # nothing came back, so these days must be asked for again
        # Holidays explain a short gap at either end. The newest days may just not be published
        # yet, so a gap there only counts as covered when later prices are already stored.
        first, last = bars[0].day, bars[-1].day
        self.save(ticker, bars, start if first - start <= WEEK else first,
                  end if before_stored and end - last <= WEEK else last, "tiingo")

    def save(self, ticker: str, bars: list[Bar], start: date, end: date, source: str) -> None:
        """Store prices and record that every day from start to end is covered."""
        if have := self._range(ticker):
            day = timedelta(days=1)
            if _trading_possible(end + day, have[0] - day) or _trading_possible(have[1] + day, start - day):
                start, end = have  # trading days are missing in between, so don't claim them
            else:
                start, end = min(start, have[0]), max(end, have[1])
        with self.store.db as db:
            db.executemany("REPLACE INTO prices VALUES(?,?,?,?,?,?)",
                           [(ticker, b.day.isoformat(), b.close, b.dividend, b.split, source) for b in bars])
            db.execute("REPLACE INTO price_ranges VALUES(?,?,?)", (ticker, start.isoformat(), end.isoformat()))

    def import_csv(self, ticker: str, path: Path) -> int:
        """Columns: date, close, and optionally dividend and split. Prices must be unadjusted."""
        with open(path, newline="", encoding="utf-8-sig") as f:
            rows = [{k.strip().lower(): (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(f)]
        try:
            bars = sorted((Bar(date.fromisoformat(r["date"]), float(r["close"]), float(r.get("dividend") or 0),
                               float(r.get("split") or 1)) for r in rows), key=lambda b: b.day)
        except (KeyError, ValueError) as e:
            raise DataError(f"Could not read {path}: needs date (YYYY-MM-DD) and close columns ({e}).") from None
        if not bars or any(b.close <= 0 or b.split <= 0 for b in bars):
            raise DataError(f"{path} has no usable prices.")
        self.save(ticker.upper(), bars, bars[0].day, bars[-1].day, "csv")
        return len(bars)
