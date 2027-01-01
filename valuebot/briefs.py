"""Briefs for the web app: Claude's summary of a watched company's annual reports, written in the background.

This app has no login, so a request can only name a company on the watchlist, a finished brief is kept until
the company files a new annual report, and the monthly cap in config.toml covers everything else.
"""
from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable

from .cli import App
from .filing_ai import annual_reports, newest_report, spent, summarize
from .web import DataError

log = logging.getLogger(__name__)


def ready() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


class Writer:
    """Writes one brief at a time, so two can't pass the spending check together."""

    def __init__(self, make_app: Callable[[], App], client=None):
        self.make_app, self.client = make_app, client
        self.one, self.guard = threading.Lock(), threading.Lock()
        self.writing: set[str] = set()
        self.errors: dict[str, str] = {}

    def start(self, ticker: str) -> None:
        if not ready():
            raise DataError("Claude isn't set up yet. Add ANTHROPIC_API_KEY to the value bot's settings.")
        with self.guard:
            if ticker in self.writing:
                return
            self.writing.add(ticker)
            self.errors.pop(ticker, None)
        threading.Thread(target=self.work, args=(ticker,), daemon=True, name=f"brief-{ticker}").start()

    def work(self, ticker: str) -> None:
        problem = None
        try:
            with self.one:
                app = self.make_app()
                try:
                    self._write(app, ticker)
                finally:
                    app.store.db.close()
        except DataError as e:
            problem = str(e)
        except Exception as e:
            log.exception("The brief for %s failed", ticker)
            problem = explain(e)
        with self.guard:
            self.writing.discard(ticker)
            if problem:
                self.errors[ticker] = problem

    def _write(self, app: App, ticker: str) -> None:
        company = app.web.company(app.web.cik(ticker))
        saved = app.store.get_state(f"summary:{ticker}")
        if saved and saved["filed"] == newest_report(company):
            return  # nothing new to read, so nothing to pay for
        summarize(ticker, annual_reports(app.web, company), app.store, app.cfg, self.client)

    def status(self, app: App, ticker: str, month: str) -> dict:
        with self.guard:
            writing, error = ticker in self.writing, self.errors.get(ticker)
        return {"ticker": ticker, "brief": app.store.get_state(f"summary:{ticker}"), "writing": writing, "error": error,
                "ready": ready(), "spent": spent(app.store, month), "cap": app.cfg["ai"]["monthly_cap_usd"]}


def explain(e: Exception) -> str:
    """What went wrong with Claude, in words that say what to do."""
    try:
        import anthropic
    except ImportError:
        return "Something unexpected went wrong. Details are in the container log."
    if isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return "Claude didn't accept the API key. Check ANTHROPIC_API_KEY in the value bot's settings."
    if isinstance(e, anthropic.RateLimitError):
        return "Claude is busy or this key's limit is used up. Try again later."
    if isinstance(e, anthropic.APIStatusError):
        if "credit balance" in str(e).lower():
            return "The Claude account behind this key is out of credit."
        return f"Claude answered with error {e.status_code}. Details are in the container log."
    if isinstance(e, anthropic.APIConnectionError):
        return "Can't reach Claude right now. Try again later."
    return "Something unexpected went wrong. Details are in the container log."
