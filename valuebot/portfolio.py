"""Simulated portfolio. Nothing here can reach a broker."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date

from .analyze import NO_VALUE, UNDER, Analysis
from .config import Config
from .prices import Bar

MIN_ORDER = 25.0


@dataclass
class Position:
    shares: float
    cost: float  # price paid per share, adjusted for splits
    bought: str
    sector: str


@dataclass(frozen=True)
class Decision:
    day: date
    ticker: str
    action: str  # BUY, SELL, REVIEW or HOLD CASH
    reason: str


@dataclass
class Portfolio:
    cash: float
    positions: dict[str, Position] = field(default_factory=dict)
    started: str = ""
    last_review: str = ""
    last_update: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Portfolio:
        return cls(**{**d, "positions": {k: Position(**p) for k, p in d["positions"].items()}})

    def value(self, prices: dict[str, float]) -> float:
        return self.cash + sum(p.shares * prices[t] for t, p in self.positions.items())

    def corporate_action(self, ticker: str, bar: Bar) -> None:
        if (p := self.positions.get(ticker)) is None:
            return
        if bar.split != 1:
            p.shares *= bar.split
            p.cost /= bar.split
        self.cash += p.shares * bar.dividend

    def sell(self, ticker: str, price: float, cost_rate: float) -> None:
        self.cash += self.positions.pop(ticker).shares * price * (1 - cost_rate)

    def review(self, day: date, analyses: dict[str, Analysis], prices: dict[str, float], cfg: Config,
               fill: dict[str, float] | None = None) -> list[Decision]:
        """Decide using `prices`; trade at `fill` prices (the next day's, in a backtest)."""
        c, fill, log = cfg["portfolio"], fill or prices, []
        rate = c["trading_cost"]
        for t in list(self.positions):
            a, p = analyses.get(t), self.positions[t]
            if a is None or t not in prices or t not in fill:
                log.append(Decision(day, t, "REVIEW", "No current analysis or price, so nothing was changed."))
                continue
            reason = None
            if a.quality and not a.quality.passed:
                reason = "The business no longer passes the quality checks."
            elif a.verdict == NO_VALUE and "persistent losses" in a.reason:
                reason = "The business has had persistent losses."
            elif a.value and a.verdict != NO_VALUE and prices[t] > a.value.high.value * (1 + c["sell_above_high"]):
                reason = f"Price ${prices[t]:,.2f} is well above the high estimate of ${a.value.high.value:,.2f}."
            if reason:
                self.sell(t, fill[t], rate)
                log.append(Decision(day, t, "SELL", reason))
            elif a.verdict == NO_VALUE:
                log.append(Decision(day, t, "REVIEW", f"Can no longer be valued: {a.reason}"))
            elif prices[t] <= p.cost * (1 - c["price_drop_review"]):
                log.append(Decision(day, t, "REVIEW", f"Price is {1 - prices[t] / p.cost:.0%} below cost. Quality still "
                                    f"passes and the verdict is \"{a.verdict}\", so it was kept."))

        wanted = sorted((a for t, a in analyses.items() if a.verdict == UNDER and t not in self.positions
                         and t in prices and t in fill), key=lambda a: a.upside_ratio)
        marks = {t: fill.get(t, p.cost) for t, p in self.positions.items()}
        total = self.value(marks)
        slots = min(max(len(self.positions) + len(wanted), c["min_holdings_target"]), c["max_holdings"])
        target = total * min(c["max_position"], 1 / slots)
        for a in wanted:
            if len(self.positions) >= c["max_holdings"]:
                break
            in_sector = sum(p.shares * marks[t] for t, p in self.positions.items() if p.sector == a.sector)
            amount = min(target, c["max_sector"] * total - in_sector, self.cash / (1 + rate))
            if amount < MIN_ORDER:
                continue
            price = fill[a.ticker]
            self.positions[a.ticker] = Position(amount / price, price, day.isoformat(), a.sector)
            marks[a.ticker] = price
            self.cash -= amount * (1 + rate)
            log.append(Decision(day, a.ticker, "BUY", a.reason))
        if self.cash > total * 0.2:
            log.append(Decision(day, "-", "HOLD CASH", f"{self.cash / total:.0%} stays in cash because too few companies qualify."))
        self.last_review = day.isoformat()
        return log
