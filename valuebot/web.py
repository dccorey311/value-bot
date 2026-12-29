"""Downloads from official sources, with caching and rate limiting."""
from __future__ import annotations

import csv
import io
import json
import os
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from importlib import resources

from .store import Store

SEC_GAP_SECONDS = 0.15  # SEC allows at most 10 requests a second


class DataError(Exception):
    """A data problem worth showing to the user as is."""


class LimitReached(DataError):
    """The price service's hourly or daily allowance is used up."""


class Web:
    def __init__(self, store: Store, cache_hours: float = 24):
        self.store, self.cache_hours, self._last_sec = store, cache_hours, 0.0

    def get(self, url: str, max_age_hours: float | None = -1, headers: dict | None = None) -> bytes:
        age = self.cache_hours if max_age_hours == -1 else max_age_hours
        body = self.store.cached(url, age)
        if body is not None:
            return body
        body = self._download(url, headers or {})
        self.store.save(url, body)
        return body

    def _download(self, url: str, headers: dict) -> bytes:
        contact = os.environ.get("SEC_CONTACT", "").strip()
        is_sec = "sec.gov/" in url
        agent = f"valuebot/0.1 {contact}" if is_sec and contact else "valuebot/0.1"
        for attempt in range(3):
            if is_sec:
                time.sleep(max(0.0, self._last_sec + SEC_GAP_SECONDS - time.monotonic()))
                self._last_sec = time.monotonic()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": agent, **headers})
                with urllib.request.urlopen(req, timeout=60) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                if e.code == 403 and is_sec and not contact:
                    raise DataError("The SEC refused this request because it has no contact details. "
                                    "Set SEC_CONTACT in .env.") from None
                if e.code == 429 and "api.tiingo.com/" in url:  # resets hourly, so retrying now only wastes requests
                    raise LimitReached("Tiingo's free request limit has been reached.") from None
                if e.code in (429, 500, 502, 503) and attempt < 2:
                    time.sleep(2 ** (attempt + 1))
                    continue
                raise DataError(f"HTTP {e.code} from {url.split('?')[0]}") from None
            except OSError as e:
                if attempt == 2:
                    raise DataError(f"Could not reach {url.split('?')[0]}: {e}") from None
                time.sleep(2 ** attempt)
        raise DataError(f"Could not download {url.split('?')[0]}")

    # --- SEC ---------------------------------------------------------------
    def cik(self, ticker: str) -> int:
        t = ticker.upper().replace(".", "-")
        known = json.loads(resources.files("valuebot").joinpath("known_ciks.json").read_text())
        if t in known:
            return known[t]
        if not os.environ.get("SEC_CONTACT", "").strip():
            raise DataError(f"{t} is not in the built-in list. Set SEC_CONTACT to look up any ticker.")
        rows = json.loads(self.get("https://www.sec.gov/files/company_tickers.json", 24 * 7))
        for row in rows.values():
            if row["ticker"].upper() == t:
                return int(row["cik_str"])
        raise DataError(f"The SEC has no company with ticker {t}.")

    def company(self, cik: int) -> dict:
        return json.loads(self.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json"))

    def facts(self, cik: int) -> dict:
        return json.loads(self.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"))

    # --- US Treasury -------------------------------------------------------
    def treasury_10y(self, asof: date) -> tuple[date, float]:
        """Latest official 10-year yield on or before a date."""
        for year in (asof.year, asof.year - 1):
            url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                   f"daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve"
                   f"&field_tdr_date_value={year}&page&_format=csv")
            body = self.get(url, None if year < date.today().year else -1)
            found = parse_treasury(body.decode("utf-8-sig"), asof)
            if found:
                if (asof - found[0]) > timedelta(days=14):
                    raise DataError(f"Newest Treasury yield is from {found[0]}, which is too old.")
                return found
        raise DataError("No Treasury yield found.")


def parse_treasury(text: str, asof: date) -> tuple[date, float] | None:
    best = None
    for row in csv.DictReader(io.StringIO(text)):
        m, d, y = map(int, row["Date"].split("/"))
        day = date(y, m, d)
        if day <= asof and row.get("10 Yr") and (best is None or day > best[0]):
            best = (day, float(row["10 Yr"]) / 100)
    return best
