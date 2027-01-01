"""Web app: a watchlist you can edit, with a full report for each company. Places no trades."""
from __future__ import annotations

import logging
import os
from datetime import date
from pathlib import Path

from flask import Flask, abort, g, jsonify, request

from .briefs import Writer
from .cli import App
from .config import DATA, load_config, load_env
from .growth import Finder
from .store import Store
from .watchlist import Checker, Watchlist, clean_ticker
from .web import DataError


def create_app(db_path: Path, cfg=None, make_web=None, background: bool = True) -> Flask:
    cfg = cfg or load_config()
    flask = Flask(__name__, static_folder="static", static_url_path="/static")
    flask.config["MAX_CONTENT_LENGTH"] = 10_000

    def engine() -> App:
        store = Store(db_path)
        return App(cfg, store, make_web(store) if make_web else None)

    first = Store(db_path)
    Watchlist(first).retry_errors()  # an update may have fixed them
    first.db.close()
    checker = flask.extensions["checker"] = Checker(engine)
    finder = flask.extensions["finder"] = Finder(engine)
    writer = flask.extensions["writer"] = Writer(engine)
    if background:
        checker.start()
        finder.start()

    def app() -> App:
        if "engine" not in g:
            g.engine = engine()
        return g.engine

    def watch() -> Watchlist:
        return Watchlist(app().store)

    @flask.teardown_appcontext
    def close(_exc) -> None:
        if "engine" in g:
            g.engine.store.db.close()

    @flask.before_request
    def only_this_site() -> None:
        # Browsers cannot send JSON or DELETE from another website without permission this app never gives.
        if request.method == "POST" and not request.is_json:
            abort(415)

    @flask.after_request
    def headers(r):
        r.headers["Content-Security-Policy"] = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; "
                                                "frame-ancestors 'none'")
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers.setdefault("Cache-Control", "no-cache")
        return r

    @flask.errorhandler(DataError)
    def explain(e: DataError):
        return jsonify(error=str(e)), 400

    @flask.get("/")
    def home():
        return flask.send_static_file("index.html")

    @flask.get("/health")
    def health():
        app().store.db.execute("SELECT 1 FROM watchlist LIMIT 1")
        return jsonify(ok=checker.is_alive() or not background), 200 if checker.is_alive() or not background else 503

    @flask.get("/api/watchlist")
    def listing():
        return jsonify(items=watch().items(), prices=bool(os.environ.get("TIINGO_API_KEY")))

    @flask.post("/api/watchlist")
    def add():
        body = request.get_json(silent=True)
        ticker = clean_ticker(body.get("ticker") if isinstance(body, dict) else None)
        app().web.cik(ticker)  # refuses tickers the SEC does not know
        if not watch().add(ticker):
            raise DataError(f"{ticker} is already on your watchlist.")
        checker.wake.set()
        return jsonify(ticker=ticker), 201

    @flask.get("/api/growth")
    def growth():
        return jsonify({**(app().store.get_state("growth") or {}), "busy": finder.busy, "watching": watch().tickers()})

    @flask.delete("/api/watchlist")
    def clear():
        return jsonify(removed=watch().clear())

    @flask.delete("/api/watchlist/<ticker>")
    def remove(ticker: str):
        if not watch().remove(clean_ticker(ticker)):
            abort(404)
        return "", 204

    @flask.post("/api/recheck")
    def recheck():
        watch().recheck_all()
        checker.wake.set()
        return "", 202

    def watched(ticker: str) -> str:
        t = clean_ticker(ticker)
        if t not in watch().tickers():
            raise DataError(f"Add {t} to the watchlist first.")
        return t

    @flask.get("/api/brief/<ticker>")
    def brief(ticker: str):
        return jsonify(writer.status(app(), watched(ticker), date.today().strftime("%Y-%m")))

    @flask.post("/api/brief/<ticker>")
    def write_brief(ticker: str):
        writer.start(watched(ticker))
        return "", 202

    @flask.get("/company/<ticker>")
    def company(ticker: str):
        page = watch().report(clean_ticker(ticker))
        if page is None:
            abort(404)
        return page.replace("<body>", '<body><p><a href="/">&larr; Back to the app</a></p>', 1)

    return flask


def main() -> None:
    from waitress import serve
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_env()
    DATA.mkdir(parents=True, exist_ok=True)
    serve(create_app(DATA / "valuebot.sqlite3"), host=os.environ.get("HOST", "127.0.0.1"),
          port=int(os.environ.get("PORT", "8090")), threads=4)


if __name__ == "__main__":
    main()
