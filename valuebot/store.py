"""SQLite storage: download cache, prices, simulated portfolio and logs."""
from __future__ import annotations

import json
import sqlite3
import time
import zlib
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache(url TEXT PRIMARY KEY, fetched REAL, body BLOB);
CREATE TABLE IF NOT EXISTS prices(ticker TEXT, date TEXT, close REAL, dividend REAL, split REAL,
  source TEXT, PRIMARY KEY(ticker, date));
CREATE TABLE IF NOT EXISTS price_ranges(ticker TEXT PRIMARY KEY, start TEXT, end TEXT);
CREATE TABLE IF NOT EXISTS quotes(ticker TEXT PRIMARY KEY, day TEXT, price REAL);
CREATE TABLE IF NOT EXISTS labels(ticker TEXT, period TEXT, concept TEXT, label TEXT, accession TEXT,
  PRIMARY KEY(ticker, period, concept));
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY, logged TEXT DEFAULT CURRENT_TIMESTAMP,
  date TEXT, ticker TEXT, action TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS backtests(id INTEGER PRIMARY KEY, logged TEXT DEFAULT CURRENT_TIMESTAMP,
  start TEXT, end TEXT, config_hash TEXT);
CREATE TABLE IF NOT EXISTS ai_spend(id INTEGER PRIMARY KEY, month TEXT, ticker TEXT, usd REAL);
"""


class Store:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(path, timeout=20)
        self.db.executescript(SCHEMA)

    def cached(self, url: str, max_age_hours: float | None) -> bytes | None:
        row = self.db.execute("SELECT fetched, body FROM cache WHERE url=?", (url,)).fetchone()
        if row and (max_age_hours is None or time.time() - row[0] < max_age_hours * 3600):
            return zlib.decompress(row[1])
        return None

    def save(self, url: str, body: bytes) -> None:
        with self.db:
            self.db.execute("REPLACE INTO cache VALUES(?,?,?)", (url, time.time(), zlib.compress(body)))

    def get_state(self, key: str) -> dict | None:
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_state(self, key: str, value: dict) -> None:
        with self.db:
            self.db.execute("REPLACE INTO state VALUES(?,?)", (key, json.dumps(value)))
