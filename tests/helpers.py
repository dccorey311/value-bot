"""Builds small fake SEC filings so tests never use the network."""
from __future__ import annotations

import copy
from datetime import date, timedelta

from valuebot.config import load_config

CFG = load_config()
TREASURY = (date(2025, 1, 2), 0.045)
COMPANY = {"cik": "1", "name": "Test & Co", "sic": "2080", "tickers": ["TEST"]}
BASE = {
    "Revenues": 1000.0, "NetIncomeLoss": 120.0, "OperatingIncomeLoss": 160.0, "NetCashProvidedByUsedInOperatingActivities": 170.0,
    "PaymentsToAcquirePropertyPlantAndEquipment": 50.0, "DepreciationDepletionAndAmortization": 40.0, "IncomeTaxExpenseBenefit": 40.0,
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": 160.0,
    "ShareBasedCompensation": 5.0,
}
INSTANT = {"StockholdersEquity": 500.0, "LongTermDebtNoncurrent": 100.0, "LongTermDebtCurrent": 10.0, "Assets": 900.0,
           "CashAndCashEquivalentsAtCarryingValue": 60.0, "PropertyPlantAndEquipmentNet": 300.0,
           "AssetsCurrent": 260.0, "LiabilitiesCurrent": 150.0}
M = 1e6


class Filings:
    """One 10-K a year. `growth` applies to every dollar figure."""

    def __init__(self, first: int = 2015, last: int = 2024, growth: float = 0.04):
        self.gaap: dict = {}
        self.dei: dict = {}
        for y in range(first, last + 1):
            g = (1 + growth) ** (y - first)
            for k, v in BASE.items():
                self.year(k, y, v * g * M)
            for k, v in INSTANT.items():
                self.instant(k, y, v * g * M)
            self.year("WeightedAverageNumberOfDilutedSharesOutstanding", y, 100 * M, unit="shares")

    def add(self, label, value, start, end, filed, form="10-K", unit="USD", accn=None, book=None):
        row = {"end": str(end), "val": value, "filed": str(filed), "form": form, "accn": accn or f"0000000001-{filed:%y}-{filed:%m%d}00"}
        if start:
            row["start"] = str(start)
        ((self.gaap if book is None else book).setdefault(label, {"units": {}})["units"].setdefault(unit, [])).append(row)

    def year(self, label, y, value, filed=None, **kw):
        self.add(label, value, date(y, 1, 1), date(y, 12, 31), filed or date(y + 1, 2, 20), **kw)

    def instant(self, label, y, value, filed=None, **kw):
        self.add(label, value, None, date(y, 12, 31), filed or date(y + 1, 2, 20), **kw)

    def replace(self, label, y, value):
        for rows in self.gaap[label]["units"].values():
            for r in rows:
                if r["end"] == f"{y}-12-31":
                    r["val"] = value

    def drop(self, label, y=None):
        if y is None:
            self.gaap.pop(label, None)
            return
        for unit, rows in self.gaap[label]["units"].items():
            self.gaap[label]["units"][unit] = [r for r in rows if r["end"] != f"{y}-12-31"]

    def rename(self, old, new, years):
        rows = self.gaap[old]["units"]["USD"]
        ends = {f"{y}-12-31" for y in years}
        moved = [r for r in rows if r["end"] in ends]
        self.gaap[old]["units"]["USD"] = [r for r in rows if r["end"] not in ends]
        self.gaap.setdefault(new, {"units": {"USD": []}})["units"]["USD"] += moved

    def raw(self):
        return copy.deepcopy({"facts": {"us-gaap": self.gaap, "dei": self.dei}})


ASOF = date(2025, 4, 1)


def weekdays(start: date, count: int) -> list[date]:
    out, d = [], start
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out
