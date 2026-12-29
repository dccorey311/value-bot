"""Command line. Researches companies and runs a simulated portfolio; it cannot place real trades."""
from __future__ import annotations

import argparse
import os
import sys
import webbrowser
from datetime import date, timedelta
from pathlib import Path

from . import backtest as bt
from . import report
from .analyze import NO_VALUE, Analysis, analyze
from .config import DATA, ROOT, config_hash, load_config, load_env
from .facts import FactBook
from .multiples import current, history
from .portfolio import Decision, Portfolio
from .prices import Prices
from .store import Store
from .web import DataError, Web


class App:
    def __init__(self, cfg=None, store: Store | None = None, web=None, today: date | None = None):
        self.cfg = cfg or load_config()
        self.store = store or Store(DATA / "valuebot.sqlite3")
        self.web = web or Web(self.store, self.cfg["data"]["cache_hours"])
        self.prices = Prices(self.store, self.web)
        self.today = today or date.today()

    def treasury(self, day: date) -> tuple[date, float]:
        fixed = self.cfg["valuation"].get("treasury_yield")
        return (day, fixed) if fixed else self.web.treasury_10y(day)

    def analyze(self, ticker: str, price: float | None = None) -> Analysis:
        t = ticker.upper()
        cik = self.web.cik(t)
        day, source = self.today, "typed in"
        if price is None:
            try:
                bar = self.prices.latest(t, self.today, self.cfg["data"]["max_price_age_days"])
                price, day, source = bar.close, bar.day, "closing price"
            except DataError:
                pass  # value it anyway; the verdict will say "No price"
        a = analyze(t, self.web.company(cik), self.web.facts(cik), self.treasury(self.today), self.today, self.cfg,
                    price, day if price else None, source, lambda d: self.prices.split_since(t, d, self.today))
        self._log_labels(a)
        return a

    def _log_labels(self, a: Analysis) -> None:
        if a.fin:
            with self.store.db as db:
                db.executemany("REPLACE INTO labels VALUES(?,?,?,?,?)",
                               [(a.ticker, p.end.isoformat(), k, f.label, f.sources[0].accession)
                                for p in a.fin.years for k, f in p.facts.items()])

    def many(self, tickers: list[str]) -> list[Analysis]:
        out = []
        for t in tickers:
            try:
                out.append(self.analyze(t))
            except DataError as e:
                print(f"{t}: {e}", file=sys.stderr)
        return out


def write(name: str, html: str, show: bool) -> None:
    path = ROOT / "reports" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(html, encoding="utf-8")
    print(f"Report: {path}")
    if show:
        webbrowser.open(path.as_uri())


def print_rows(head, rows) -> None:
    rows = [tuple(map(str, r)) for r in rows]
    widths = [max(map(len, col)) for col in zip(head, *rows)]
    for r in (head, *rows):
        print("  ".join(c.ljust(w) if i < 2 else c.rjust(w) for i, (c, w) in enumerate(zip(r, widths))))


def cmd_check(app: App, args) -> None:
    def attempt(name, fn):
        try:
            print(f"OK    {name}: {fn()}")
        except DataError as e:
            print(f"FAIL  {name}: {e}")

    attempt("SEC financial data", lambda: app.web.company(21344)["name"])
    attempt("Treasury yield", lambda: "{1:.2%} on {0}".format(*app.web.treasury_10y(app.today)))
    if os.environ.get("SEC_CONTACT"):
        attempt("SEC ticker lookup", lambda: f"IBM is number {app.web.cik('IBM')}")
    else:
        print("SKIP  SEC ticker lookup: SEC_CONTACT is not set, so only built-in tickers work")
    if os.environ.get("TIINGO_API_KEY"):
        attempt("Prices", lambda: "SPY closed at ${0.close:,.2f} on {0.day}".format(app.prices.latest("SPY", app.today, 7)))
    else:
        print("SKIP  Prices: TIINGO_API_KEY is not set. Use --price or `prices import`")


def cmd_value(app: App, args) -> None:
    a = app.analyze(args.ticker, args.price)
    bars = app.prices.bars(a.ticker, a.fin.years[0].end, app.today) if a.fin and a.fin.years else []
    print(f"{a.name}: {a.verdict}\n{a.reason}")
    if a.value and a.verdict != NO_VALUE:
        v = a.value
        print(f"Fair value per share: low ${v.low.value:,.2f}, middle ${v.mid.value:,.2f}, high ${v.high.value:,.2f}. Confidence: {a.confidence}")
    if a.counterpoint:
        print(f"Against this verdict: {a.counterpoint}")
    write(f"{a.ticker}.html", report.company_report(a, current(a), history(a, bars), app.store.get_state(f"summary:{a.ticker}"), app.cfg),
          not args.no_open)


def cmd_compare(app: App, args) -> None:
    items = app.many(args.tickers)
    if len(items) < 2:
        raise DataError("At least two companies are needed.")
    print_rows(report.HEAD, map(report.summary_row, items))
    write("compare.html", report.compare_report(items), not args.no_open)


def rank(a: Analysis) -> tuple:
    usable = a.value is not None and a.verdict != NO_VALUE
    return (not usable, a.price is None, not (a.quality and a.quality.passed), a.upside_ratio or 0,
            -(a.quality.share if a.quality else 0), a.ticker)


def cmd_screen(app: App, args) -> None:
    items = sorted(app.many(args.tickers or app.cfg["universe"]["tickers"]), key=rank)
    print_rows(report.HEAD, map(report.summary_row, items))
    write("screen.html", report.list_report("Company screen", items), not args.no_open)


def cmd_watchlist(app: App, args) -> None:
    cut, rows = 1 - app.cfg["verdict"]["underpriced"], []
    for a in app.many(args.tickers or app.cfg["universe"]["tickers"]):
        if a.value and a.verdict != NO_VALUE and a.quality.passed:
            buy = a.value.mid.value * cut
            rows.append((buy / a.price - 1 if a.price else None, a.ticker, buy, a.price))
    rows.sort(key=lambda r: (r[0] is None, -(r[0] or 0), r[1]))
    print("Price at which each company that passes the quality checks would count as underpriced:")
    print_rows(("Company", "Underpriced at", "Price now", "Move needed"),
               [(t, f"${b:,.2f}", report.usd(p), "-" if m is None else "already there" if m >= 0 else f"{m:.0%}") for m, t, b, p in rows])


def cmd_portfolio(app: App, args) -> None:
    c = app.cfg["portfolio"]
    saved = app.store.get_state("portfolio")
    book = Portfolio.from_dict(saved) if saved else Portfolio(c["starting_cash"], started=app.today.isoformat(), last_update=app.today.isoformat())
    since = date.fromisoformat(book.last_update)
    prices = {}
    for t in list(book.positions):
        for bar in app.prices.bars(t, since + timedelta(days=1), app.today):
            book.corporate_action(t, bar)
        prices[t] = app.prices.latest(t, app.today, app.cfg["data"]["max_price_age_days"]).close
    book.last_update = app.today.isoformat()

    log: list[Decision] = []
    if args.action == "review":
        if book.last_review and not args.force:
            wait = c["review_days"] - (app.today - date.fromisoformat(book.last_review)).days
            if wait > 0:
                raise DataError(f"The next quarterly review is in {wait} days. Use --force to review early.")
        items = {a.ticker: a for a in app.many(list(dict.fromkeys([*app.cfg["universe"]["tickers"], *book.positions])))}
        prices |= {t: a.price for t, a in items.items() if a.price}
        if not prices:
            raise DataError("No prices are available, so nothing was reviewed. Set TIINGO_API_KEY in .env or import CSV prices.")
        log = book.review(app.today, items, prices, app.cfg)
    elif args.action == "sell":
        t = (args.ticker or "").upper()
        if t not in book.positions or not args.reason:
            raise DataError("Give a company in the portfolio and --reason explaining the mistake.")
        book.sell(t, prices[t], c["trading_cost"])
        log = [Decision(app.today, t, "SELL", f"Mistake found: {args.reason}")]
    with app.store.db as db:
        db.executemany("INSERT INTO decisions(date, ticker, action, reason) VALUES(?,?,?,?)",
                       [(d.day.isoformat(), d.ticker, d.action, d.reason) for d in log])
    app.store.set_state("portfolio", book.to_dict())

    for d in log:
        print(f"{d.action:9} {d.ticker:6} {d.reason}")
    total = book.value(prices)
    print(f"\nSimulated portfolio since {book.started}: ${total:,.2f} ({total / c['starting_cash'] - 1:+.1%}), cash ${book.cash:,.2f}")
    if book.positions:
        print_rows(("Company", "Bought", "Shares", "Cost", "Price", "Value", "Change"),
                   [(t, p.bought, f"{p.shares:.3f}", f"${p.cost:,.2f}", f"${prices[t]:,.2f}", f"${p.shares * prices[t]:,.2f}",
                     f"{prices[t] / p.cost - 1:+.1%}") for t, p in book.positions.items()])


def cmd_backtest(app: App, args) -> None:
    u = app.cfg["universe"]
    market, value_index = u["market_benchmark"], u["value_benchmark"]
    end = args.end or app.today - timedelta(days=1)
    tickers = [t.upper() for t in args.tickers or u["tickers"]]
    bars = {t: b for t in [*tickers, market, value_index] if (b := app.prices.bars(t, args.start, end))}
    if market not in bars or not any(t in bars for t in tickers):
        raise DataError(f"The backtest needs price history for {market} and the companies. Set TIINGO_API_KEY in .env or import CSV files.")
    if gone := [t for t in tickers if t not in bars]:
        print(f"No price history, left out: {', '.join(gone)}", file=sys.stderr)
    yields: dict[date, tuple[date, float]] = {}
    data = {t: (app.web.company(c := app.web.cik(t)), app.web.facts(c)) for t in tickers if t in bars}

    def at(t: str, day: date, price: float) -> Analysis:
        splits = {b.day: b.split for b in bars[t] if b.split != 1}

        def since(filed: date) -> float:
            f = 1.0
            for d, s in splits.items():
                f *= s if filed < d <= day else 1
            return f
        if day not in yields:
            yields[day] = app.treasury(day)
        return analyze(t, *data[t], yields[day], day, app.cfg, price, day, "closing price", since, historical=True)

    result = bt.run(bars, market, value_index, at, app.cfg)
    key = config_hash(app.cfg)
    first, last = result.days[0].isoformat(), result.days[-1].isoformat()
    repeats = app.store.db.execute("SELECT COUNT(DISTINCT config_hash) FROM backtests WHERE config_hash<>? AND start<=? AND end>=?",
                                   (key, last, first)).fetchone()[0]
    with app.store.db as db:
        db.execute("INSERT INTO backtests(start, end, config_hash) VALUES(?,?,?)", (first, last, key))
    for w in result.warnings:
        print(f"WARNING: {w}")
    print_rows(("Portfolio", "Total", "Per year", "Worst drop", "Behind market"),
               [(s.name, report.pct(s.total), report.pct(s.yearly), report.pct(-s.drawdown), report.pct(s.below_market, 0)) for s in result.stats])
    write("backtest.html", report.backtest_report(result, repeats), not args.no_open)


def cmd_summarize(app: App, args) -> None:
    from .filing_ai import annual_reports, summarize
    t = args.ticker.upper()
    s = summarize(t, annual_reports(app.web, app.web.company(app.web.cik(t))), app.store, app.cfg)
    print(f"Saved {len(s['points'])} points ({s['dropped']} dropped). Cost about ${s['cost']:.2f}. Run `value {t}` to see them.")


def cmd_prices(app: App, args) -> None:
    print(f"Imported {app.prices.import_csv(args.ticker, args.file)} days for {args.ticker.upper()}.")


def cmd_facts(app: App, args) -> None:
    """Yearly figures and their labels, for checking against an annual report."""
    fin = FactBook(app.web.facts(app.web.cik(args.ticker)), app.today).financials(app.cfg["data"]["years"])
    for p in fin.years[-args.years:]:
        print(f"\nYear ended {p.end}")
        for k, f in p.facts.items():
            print(f"  {k:22}{f.value / 1e6:>14,.1f}M  {f.label}")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="valuebot", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, fn, text, reports=False):
        s = sub.add_parser(name, help=text)
        s.set_defaults(run=fn)
        if reports:
            s.add_argument("--no-open", action="store_true", help="do not open the report in a browser")
        return s

    add("check", cmd_check, "test data connections")
    s = add("value", cmd_value, "report on one company", True)
    s.add_argument("ticker")
    s.add_argument("--price", type=float, help="use this price instead of looking one up")
    add("compare", cmd_compare, "compare companies", True).add_argument("tickers", nargs="+")
    add("screen", cmd_screen, "rank companies", True).add_argument("tickers", nargs="*")
    add("watchlist", cmd_watchlist, "show the price at which each company becomes underpriced").add_argument("tickers", nargs="*")
    s = add("portfolio", cmd_portfolio, "show, review or correct the simulated portfolio")
    s.add_argument("action", nargs="?", choices=["show", "review", "sell"], default="show")
    s.add_argument("ticker", nargs="?")
    s.add_argument("--reason")
    s.add_argument("--force", action="store_true", help="review before a quarter has passed")
    s = add("backtest", cmd_backtest, "run the historical test", True)
    s.add_argument("tickers", nargs="*")
    s.add_argument("--start", type=date.fromisoformat, default=date(2017, 1, 1))
    s.add_argument("--end", type=date.fromisoformat)
    add("summarize", cmd_summarize, "have Claude summarize the annual report (costs money)").add_argument("ticker")
    s = add("facts", cmd_facts, "print the figures read from filings")
    s.add_argument("ticker")
    s.add_argument("--years", type=int, default=2)
    s = add("prices", cmd_prices, "import daily prices from a CSV file")
    s.add_argument("action", choices=["import"])
    s.add_argument("ticker")
    s.add_argument("file", type=Path)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if getattr(args, "price", None) is not None and args.price <= 0:
        print("The price must be above zero.", file=sys.stderr)
        return 2
    load_env()
    try:
        args.run(App(), args)
        return 0
    except (DataError, ValueError) as e:
        print(f"Stopped: {e}", file=sys.stderr)
        return 1
