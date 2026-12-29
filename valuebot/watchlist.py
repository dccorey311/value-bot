"""The web app's watchlist: which companies are on it, and the latest result for each.

Pages only read saved results. One background thread does the slow work of downloading and
valuing, so adding a company never blocks the page and free data limits are respected.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import date, timedelta

from . import report
from .analyze import NO_VALUE, Analysis
from .cli import App
from .multiples import current, history
from .store import Store
from .web import DataError, LimitReached

log = logging.getLogger(__name__)

SCHEMA = """CREATE TABLE IF NOT EXISTS watchlist(ticker TEXT PRIMARY KEY, added TEXT, tried REAL, checked REAL,
  result TEXT, report TEXT, error TEXT)"""
TICKER = re.compile(r"[A-Z][A-Z0-9]{0,5}(-[A-Z]{1,2})?")
REFRESH_SECONDS = 6 * 3600
RETRY_SECONDS = 3600
HISTORY = timedelta(days=365 * 11)  # covers every annual report used, in a single price request


class Watchlist:
    def __init__(self, store: Store, defaults: list[str] = ()):
        self.store = store
        store.db.execute(SCHEMA)
        if defaults and store.get_state("watchlist_started") is None:
            with store.db as db:
                db.executemany("INSERT OR IGNORE INTO watchlist(ticker, added) VALUES(?,?)",
                               [(t, date.today().isoformat()) for t in defaults])
            store.set_state("watchlist_started", {"on": date.today().isoformat()})

    def add(self, ticker: str) -> bool:
        """False when it is already there."""
        with self.store.db as db:
            return db.execute("INSERT OR IGNORE INTO watchlist(ticker, added) VALUES(?,?)",
                              (ticker, date.today().isoformat())).rowcount == 1

    def remove(self, ticker: str) -> bool:
        with self.store.db as db:
            return db.execute("DELETE FROM watchlist WHERE ticker=?", (ticker,)).rowcount == 1

    def items(self) -> list[dict]:
        rows = self.store.db.execute("SELECT ticker, tried, checked, result, error FROM watchlist").fetchall()
        items = [{"ticker": t, "checking": tried is None, "checked": checked, "error": error,
                  "result": json.loads(result) if result else None} for t, tried, checked, result, error in rows]
        return sorted(items, key=_closest_first)

    def report(self, ticker: str) -> str | None:
        row = self.store.db.execute("SELECT report FROM watchlist WHERE ticker=?", (ticker,)).fetchone()
        return row[0] if row else None

    def recheck_all(self) -> None:
        with self.store.db as db:
            db.execute("UPDATE watchlist SET tried=NULL")

    def next_due(self, now: float) -> str | None:
        row = self.store.db.execute(
            "SELECT ticker FROM watchlist WHERE tried IS NULL OR tried < ? - CASE WHEN error IS NULL THEN ? ELSE ? END "
            "ORDER BY tried IS NOT NULL, result IS NOT NULL, tried, rowid LIMIT 1",
            (now, REFRESH_SECONDS, RETRY_SECONDS)).fetchone()
        return row[0] if row else None

    def check(self, app: App, ticker: str) -> None:
        """Value one company and save the outcome. A failure keeps the previous result."""
        note = None
        try:
            try:
                app.prices.bars(ticker, app.today - HISTORY, app.today)
            except LimitReached:
                app.prices.downloads = False  # for the rest of this round; the next one tries again
            if not app.prices.downloads:
                # Stored prices will do if they are recent and reach back far enough to show any split since the last filing.
                d = app.cfg["data"]
                if not app.prices.covers(ticker, app.today - timedelta(days=d["max_statement_age_days"]),
                                         app.today - timedelta(days=d["max_price_age_days"])):
                    raise LimitReached("Waiting for prices: Tiingo's free request limit has been reached.")
                note = "Using the last saved price, because Tiingo's free request limit has been reached."
            a = app.analyze(ticker)
            bars = app.prices.bars(ticker, a.fin.years[0].end, app.today) if a.fin and a.fin.years else []
            page = report.company_report(a, current(a), history(a, bars), app.store.get_state(f"summary:{ticker}"), app.cfg)
        except DataError as e:
            self._failed(ticker, str(e))
        except Exception:  # one odd filing must not stop the others
            log.exception("Checking %s failed", ticker)
            self._failed(ticker, "Something unexpected went wrong. Details are in the container log.")
        else:
            now = time.time()
            with self.store.db as db:
                db.execute("UPDATE watchlist SET tried=?, checked=?, result=?, report=?, error=? WHERE ticker=?",
                           (now, now, json.dumps(summarize(a, app.cfg)), page, note, ticker))

    def _failed(self, ticker: str, message: str) -> None:
        with self.store.db as db:
            db.execute("UPDATE watchlist SET tried=?, error=? WHERE ticker=?", (time.time(), message, ticker))


def clean_ticker(text: object) -> str:
    t = str(text or "").strip().upper().replace(".", "-")
    if not TICKER.fullmatch(t):
        raise DataError("Enter a stock ticker, such as KO or BRK.B.")
    return t


def summarize(a: Analysis, cfg) -> dict:
    ok = a.value is not None and a.verdict != NO_VALUE
    passed = a.quality.passed if a.quality else None
    return {"name": a.name, "verdict": a.verdict, "reason": a.reason, "price": a.price,
            "price_date": a.price_date.isoformat() if a.price_date else None,
            "low": a.value.low.value if ok else None, "mid": a.value.mid.value if ok else None,
            "high": a.value.high.value if ok else None,
            # A business that fails quality is never "Underpriced", at any price.
            "buy_below": a.value.mid.value * (1 - cfg["verdict"]["underpriced"]) if ok and passed else None,
            "quality": a.quality.share if a.quality else None, "quality_passed": passed, "confidence": a.confidence}


def _closest_first(item: dict) -> tuple:
    """Companies nearest their "Underpriced" price first, then the ones that have no such price."""
    r = item["result"] or {}
    gap = r["price"] / r["buy_below"] if r.get("price") and r.get("buy_below") else None
    return (gap is None, not r.get("mid"), gap or 0, item["ticker"])


class Checker(threading.Thread):
    """Checks new companies at once and the rest every few hours."""

    def __init__(self, make_app: Callable[[], App]):
        super().__init__(daemon=True, name="checker")
        self.make_app, self.wake = make_app, threading.Event()

    def run(self) -> None:
        while True:
            self.wake.clear()
            try:
                self.work()
            except Exception:
                log.exception("The background checker hit a problem and will try again")
            self.wake.wait(60)

    def work(self) -> None:
        app = self.make_app()  # SQLite connections belong to one thread; a new App also picks up today's date
        try:
            watch = Watchlist(app.store)
            while ticker := watch.next_due(time.time()):
                watch.check(app, ticker)
        finally:
            app.store.db.close()
