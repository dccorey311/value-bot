"""Owner earnings and conservative fair-value ranges. All arithmetic, no guesses.

Cash flows are measured after interest and belong to shareholders, so they are
discounted straight to equity value and debt is NOT subtracted again. Excess cash is
not added either: its interest income is already inside earnings.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field, replace

from .config import Config
from .facts import Financials, Period

YEARS = 10
STEADY_YEARS = 5
NON_OPERATING_LIMIT = 1.2  # earnings above this multiple of after-tax operating profit are capped


class CannotValue(Exception):
    pass


@dataclass(frozen=True)
class OwnerEarnings:
    end: object
    revenue: float
    earnings: float  # after any cap
    capped: bool
    depreciation: float
    impairment: float
    capex: float
    maintenance_capex: float
    working_capital: float
    stock_comp: float | None
    normal: float
    strict: float


@dataclass(frozen=True)
class Case:
    name: str
    base: float  # starting yearly owner earnings
    growth: float
    terminal_growth: float
    discount_rate: float
    reinvest: bool
    value: float  # per share


@dataclass
class Valuation:
    low: Case
    mid: Case
    high: Case
    discount_rate: float
    return_on_new_money: float
    shares: float
    history: list[OwnerEarnings]
    revenue_used: float
    growth_history: dict[str, float]
    best_past_growth: float | None
    cyclical: bool
    flags: list[str] = field(default_factory=list)

    @property
    def width(self) -> float:
        return (self.high.value - self.low.value) / self.mid.value


def tax_rate(p: Period) -> float:
    tax, pretax = p.get("tax"), p.get("pretax")
    if tax is None or not pretax or pretax <= 0:
        return 0.21
    return min(max(tax / pretax, 0.10), 0.35)


def owner_earnings(years: list[Period]) -> list[OwnerEarnings]:
    out = []
    ppe_ratios = [p.get("ppe") / p.get("revenue") for p in years if p.get("ppe") and p.get("revenue")]
    ppe_ratio = statistics.mean(ppe_ratios) if ppe_ratios else None
    wc_ratios = [w / p.get("revenue") for p in years if (w := _working_capital(p)) is not None and p.get("revenue")]
    wc_ratio = max(0.0, statistics.mean(wc_ratios)) if wc_ratios else 0.0
    for prev, p in zip([None, *years], years):
        need = [p.get(k) for k in ("revenue", "earnings", "depreciation", "capex")]
        if any(v is None for v in need) or need[0] <= 0:
            continue
        revenue, earnings, dep, capex = need
        capped = False
        op = p.get("operating_income")
        if op is not None and op > 0:
            limit = NON_OPERATING_LIMIT * op * (1 - tax_rate(p))
            if earnings > limit:
                earnings, capped = limit, True
        sales_growth = max(0.0, revenue - prev.get("revenue")) if prev and prev.get("revenue") else 0.0
        # Spending beyond what sales growth needed is treated as upkeep, and never less
        # than depreciation (or all capital spending, when that is smaller).
        growth_capex = (ppe_ratio or 0.0) * sales_growth
        maintenance = max(min(capex, dep), capex - growth_capex)
        working = wc_ratio * sales_growth
        impairment = max(0.0, p.get("impairment") or 0.0)
        before_capex = earnings + dep + impairment - working
        out.append(OwnerEarnings(p.end, revenue, earnings, capped, dep, impairment, capex, maintenance, working,
                                 p.get("stock_comp"), before_capex - maintenance, before_capex - capex))
    return out


def _working_capital(p: Period) -> float | None:
    a, l = p.get("current_assets"), p.get("current_liabilities")
    if a is None or l is None:
        return None
    return a - (p.get("cash") or 0) - (p.get("short_investments") or 0) - l


def growth_rate(values: list[float]) -> float | None:
    """Yearly growth between the average of the first three and last three years."""
    if len(values) < 6:
        return None
    a, b = statistics.mean(values[:3]), statistics.mean(values[-3:])
    return (b / a) ** (1 / (len(values) - 3)) - 1 if a > 0 and b > 0 else None


def best_five_year_growth(values: list[float]) -> float | None:
    rates = [(b / a) ** 0.2 - 1 for a, b in zip(values, values[5:]) if a > 0 and b > 0]
    return max(rates, default=None)


def is_cyclical(years: list[Period], limit: float) -> bool:
    margins = [p.get("operating_income") / p.get("revenue") for p in years
               if p.get("operating_income") is not None and p.get("revenue")]
    if len(margins) < 5:
        return False
    mean = statistics.mean(margins)
    return mean <= 0 or statistics.pstdev(margins) / mean > limit


def equity_value(base: float, growth: float, rate: float, terminal: float, return_on_new: float | None) -> float:
    """Present value of cash paid to owners. Growth fades to `terminal` over years 6-10.

    Growth is not free: with `return_on_new` set, growing at g costs g / return of each
    year's earnings. Without it, `base` must already be net of all growth spending.
    """
    if rate <= terminal:
        raise ValueError("The discount rate must be above long-term growth.")

    def paid_out(earnings: float, g: float) -> float:
        kept = max(0.0, g) / return_on_new if return_on_new else 0.0
        return earnings * (1 - min(kept, 1.0))

    total, earnings = 0.0, base
    for year in range(1, YEARS + 1):
        fade = max(0, year - STEADY_YEARS) / (YEARS - STEADY_YEARS)
        g = growth + (terminal - growth) * fade
        earnings *= 1 + g
        total += paid_out(earnings, g) / (1 + rate) ** year
    end_value = paid_out(earnings * (1 + terminal), terminal) / (rate - terminal)
    return total + end_value / (1 + rate) ** YEARS


def discount_rate(treasury: float, cfg: Config) -> float:
    v = cfg["valuation"]
    return max(v["min_discount_rate"], treasury + v["risk_premium"])


def value_company(fin: Financials, shares: float, treasury: float, typical_roic: float | None, cfg: Config) -> Valuation:
    v = cfg["valuation"]
    history = owner_earnings(fin.years)
    if len(history) < 5 or history[-1].end != fin.years[-1].end:
        raise CannotValue("Too few complete years of revenue, profit, depreciation and capital spending.")
    flags = []
    cyclical = is_cyclical(fin.years, v["cyclical_margin_variation"])
    if cyclical:
        window, pick = history, statistics.mean
        worst, best = lambda xs: statistics.quantiles(xs, n=4)[0], lambda xs: statistics.quantiles(xs, n=4)[2]
        revenue = statistics.mean(o.revenue for o in history[-3:])
        flags.append("Profit margins swing a lot, so the estimate uses average margins over the whole period.")
    else:
        window, pick, worst, best = history[-3:], statistics.median, min, max
        revenue = (fin.ttm.get("revenue") if fin.ttm else None) or history[-1].revenue
    if any(o.capped for o in window):
        flags.append("Reported profit was well above after-tax operating profit in some years, "
                     "so likely one-time or investment gains were capped.")
    normal = [o.normal / o.revenue for o in window]
    base = revenue * pick(normal)
    low_base = min(base, revenue * worst(normal))
    high_base = max(base, revenue * best(normal))
    strict = min(low_base, revenue * worst([o.strict / o.revenue for o in window]))
    if base <= 0:
        raise CannotValue("Owner earnings are not positive, so there is nothing to project.")

    measures = {
        "Revenue": growth_rate([x for p in fin.years if (x := p.get("revenue")) is not None]),
        "Operating income": growth_rate([x for p in fin.years if (x := p.get("operating_income")) is not None]),
        "Owner earnings": growth_rate([o.normal for o in history]),
    }
    known = {k: g for k, g in measures.items() if g is not None}
    if "Revenue" not in known:
        raise CannotValue("Too little history to measure growth.")
    core = [known[k] for k in ("Revenue", "Operating income") if k in known]
    floor = v["growth_floor"]
    mid_g = min(max(min(core), floor), v["mid_growth_cap"])
    low_g = max(mid_g - max(0.02, abs(mid_g) / 2), floor)
    high_g = max(min(max(core), v["high_growth_cap"]), min(mid_g + 0.01, v["high_growth_cap"]))

    rate = discount_rate(treasury, cfg)
    roic = typical_roic if typical_roic is not None else v["reinvestment_return_cap"]
    new_money = min(max(roic, 0.05), v["reinvestment_return_cap"])

    def case(name: str, start: float, g: float, terminal: float, r: float, reinvest: bool = True) -> Case:
        total = equity_value(start, g, r, terminal, new_money if reinvest else None)
        return Case(name, start, g, terminal, r, reinvest, max(0.0, total / shares))

    # Two cautious methods, keep the lower. The first subtracts ALL capital spending, which
    # already pays for growth. The second subtracts upkeep, then charges for growth separately.
    low_rate, low_end = rate + v["rate_spread"], v["terminal_growth_low"]
    low = min(case("Low", strict, low_g, low_end, low_rate, False), case("Low", low_base, low_g, low_end, low_rate),
              key=lambda c: c.value)
    cases = [low, case("Middle", base, mid_g, v["terminal_growth_mid"], rate),
             case("High", high_base, high_g, v["terminal_growth_high"],
                  max(v["min_discount_rate"], rate - v["rate_spread"]))]
    if cases[1].value <= 0:
        raise CannotValue("The middle estimate is not positive.")
    # When growth earns poor returns, more growth can be worth less. Keep the range in order.
    values = sorted(c.value for c in cases)
    if values != [c.value for c in cases]:
        flags.append("Faster growth would not add much value here, because new investment earns low returns.")
        cases = [replace(c, value=x)
                 for c, x in zip(cases, (min(cases[0].value, cases[1].value), cases[1].value,
                                         max(cases[1].value, cases[2].value)))]
    # Operating income, not owner earnings: one odd tax year would distort the comparison.
    profits = [x for p in fin.years if (x := p.get("operating_income")) is not None]
    sales = [x for p in fin.years if (x := p.get("revenue")) is not None]
    past = [g for g in (best_five_year_growth(sales),
                        best_five_year_growth(profits)) if g is not None]
    return Valuation(*cases, rate, new_money, shares, history, revenue, known, max(past, default=None), cyclical, flags)


def mid_value_at(val: Valuation, growth: float, rate: float) -> float:
    return equity_value(val.mid.base, growth, rate, val.mid.terminal_growth, val.return_on_new_money) / val.shares


def implied_growth(val: Valuation, price: float) -> float | None:
    """Smallest growth rate (-20% to +40%) at which the middle estimate equals the price."""
    previous = mid_value_at(val, -0.20, val.discount_rate)
    if previous >= price:
        return -0.20
    for step in range(-199, 401):
        g = step / 1000
        now = mid_value_at(val, g, val.discount_rate)
        if now >= price:
            return g - 0.001 * (now - price) / (now - previous)
        previous = now
    return None


def sensitivity(val: Valuation) -> tuple[list[float], list[float], list[list[float]]]:
    rates = [val.discount_rate + d for d in (-0.01, 0, 0.01, 0.02)]
    growths = [val.mid.growth + d for d in (-0.04, -0.02, 0, 0.02, 0.04)]
    return rates, growths, [[mid_value_at(val, g, r) for r in rates] for g in growths]
