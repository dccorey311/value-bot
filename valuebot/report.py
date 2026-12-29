"""Local HTML reports. Plain-English summary first, detailed math below."""
from __future__ import annotations

from collections.abc import Iterable
from html import escape

from .analyze import NO_VALUE, Analysis
from .backtest import Result
from .config import Config
from .multiples import Multiples
from .valuation import YEARS, sensitivity

CSS = """
:root{color-scheme:dark;--line:#1d212b;--soft:#1a1f29;--accent:#4fd1c5}
body{font:15px/1.55 "Segoe UI","Helvetica Neue",Helvetica,Roboto,sans-serif;max-width:920px;margin:1.5rem auto;padding:0 10px;background:#040506;color:#ebebeb}
h1{margin:0;line-height:1.2;font-size:24px;font-weight:400}h2{margin:2rem 0 .5rem;font-size:20px;font-weight:400;color:#b3bbcc}
.sub{color:#999;margin:.2rem 0 1.2rem}
.top{background:#101318;border:1px solid var(--line);border-top-color:var(--accent);border-radius:4px;padding:1rem 1.25rem}
.verdict{font-size:1.5rem;font-weight:600}.wide{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;background:#101318}
th,td{text-align:right;padding:.4rem .6rem;border-bottom:1px solid var(--line);white-space:nowrap}
th:first-child,td:first-child,.text td,.text th{text-align:left}.text td{white-space:normal}
th{font-size:12px;font-weight:400;color:#999;background:#14181f}.now{background:var(--soft);font-weight:700}.note{font-size:13px;color:#999}
.warn{border:1px solid #c77d1a;border-radius:4px;padding:.75rem 1rem;margin:1rem 0}a,summary{color:#8592ad}
"""
DISCLAIMER = ("Research output from fixed rules, not advice, and not Warren Buffett's opinion. "
              "Fair value is an estimate that can be wrong.")


def page(title: str, body: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f"<title>{escape(title)}</title><style>{CSS}</style></head><body>{body}"
            f'<p class="note">{DISCLAIMER}</p></body></html>')


def table(head: Iterable[str], rows: Iterable[Iterable[object]], text: bool = False, mark: int | None = None) -> str:
    """Cells are escaped unless they are already `Raw`."""
    cell = lambda x: x if isinstance(x, Raw) else escape(str(x))
    out = "".join(f"<th>{cell(h)}</th>" for h in head)
    body = "".join(f'<tr{" class=now" if i == mark else ""}>' + "".join(f"<td>{cell(c)}</td>" for c in r) + "</tr>"
                   for i, r in enumerate(rows))
    return f'<div class="wide"><table{" class=text" if text else ""}><thead><tr>{out}</tr></thead><tbody>{body}</tbody></table></div>'


class Raw(str):
    """HTML that is already safe."""


def usd(x: float | None) -> str:
    return "-" if x is None else f"${x:,.2f}"


def mil(x: float | None) -> str:
    return "-" if x is None else f"{x / 1e6:,.0f}"


def pct(x: float | None, digits: int = 1) -> str:
    return "-" if x is None else f"{x:.{digits}%}"


def times(x: float | None) -> str:
    return "-" if x is None else f"{x:.1f}x"


def company_report(a: Analysis, now: Multiples | None, past: list[Multiples], summary: dict | None, cfg: Config) -> str:
    v, q = a.value, a.quality
    top = [f'<div class="top"><div class="verdict">{escape(a.verdict)}</div><p>{escape(a.reason)}</p>']
    if v and a.verdict != NO_VALUE:
        c = cfg["verdict"]
        rows = [("Low estimate", usd(v.low.value)), ("Middle estimate", usd(v.mid.value)), ("High estimate", usd(v.high.value)),
                (f"\"Underpriced\" at or below ({c['underpriced']:.0%} under the middle)", usd(v.mid.value * (1 - c["underpriced"])))]
        if a.price:
            rows.insert(0, (f"Price on {a.price_date} ({a.price_source})", usd(a.price)))
        top.append(table(("Per share", ""), rows, mark=0 if a.price else None))
        why = f": {', '.join(a.confidence_reasons)}" if a.confidence_reasons else ""
        top.append(f"<p><b>Confidence:</b> {a.confidence}{escape(why)}. This covers data quality and the width of the range, "
                   "not whether the estimate will prove right.</p>")
    if a.counterpoint:
        top.append(f"<p><b>Strongest argument against this verdict:</b> {escape(a.counterpoint)}</p>")
    parts = [f"<h1>{escape(a.name)} ({escape(a.ticker)})</h1><p class=sub>{escape(a.sector)} · uses filings made before {a.asof}</p>",
             *top, "</div>"]
    if a.flags:
        parts.append("<h2>Things to know</h2><ul>" + "".join(f"<li>{escape(f)}</li>" for f in dict.fromkeys(a.flags)) + "</ul>")
    if q:
        parts.append("<h2>Is it a good business?</h2><p>Six tests, up to 2 points each, scored without looking at the price. "
                     f"Result: <b>{q.share:.0%}, {'pass' if q.passed else 'fail'}</b> ({cfg['quality']['pass_share']:.0%} needed, "
                     "plus a point for return on invested capital, the yearly profit earned on money put into the business).</p>")
        parts.append(table(("Test", "Points", "Why"),
                           [(t.name, "no data" if t.points is None else f"{t.points} of 2", t.detail) for t in q.tests], text=True))
    if v and a.verdict != NO_VALUE:
        parts += _value_sections(a, now, past)
    if summary:
        parts.append(_summary(summary))
    if a.fin and a.fin.years:
        parts.append(_sources(a))
    return page(f"{a.ticker} valuation", "".join(parts))


def _value_sections(a: Analysis, now: Multiples | None, past: list[Multiples]) -> list[str]:
    v = a.value
    out = ["<h2>How the value was estimated</h2><p><b>Owner earnings</b> are the cash a business produces for its owners: "
           "profit plus depreciation and other non-cash charges, minus the capital spending needed to maintain the business and any "
           "extra working capital sales growth requires. Stock pay is treated as a real cost. Each case projects "
           f"{YEARS} years, then slower growth forever, and converts it to today's money with a <b>discount rate</b>, the yearly "
           "return demanded for waiting and taking risk.</p>"]
    rows = [(c.name, mil(c.base), pct(c.growth), pct(c.terminal_growth), pct(c.discount_rate), usd(c.value)) for c in (v.low, v.mid, v.high)]
    out.append(table(("Case", "Starting owner earnings ($M)", "Growth, years 1-5", "Growth, long term", "Discount rate", "Value per share"), rows, mark=1))
    t = a.treasury
    out.append(f"<ul><li>The middle discount rate is {pct(v.discount_rate, 2)}, based on the 10-year Treasury yield of {pct(t[1], 2)} "
               f"on {t[0]}.</li><li>Growth is not free: new investment is assumed to earn {pct(v.return_on_new_money, 0)} a year, so part of "
               "earnings is held back to pay for it. The low case uses the more cautious of two methods, one of which subtracts all capital spending."
               "</li><li>Debt is not subtracted, because these cash flows are measured after interest. Cash is not added, because its interest is "
               f"already in profit.</li><li>Shares used: {v.shares / 1e6:,.1f} million, including stock options.</li></ul>")
    out.append("<h2>What is today's price assuming?</h2>")
    seen = ", ".join(f"{k.lower()} {pct(g)}" for k, g in v.growth_history.items())
    if a.price:
        g = a.implied_growth
        if g is None:
            text = "No growth rate up to 40% a year justifies the price under the middle case."
        elif g <= -0.199:
            text = "The price would be justified even if owner earnings shrank 20% a year."
        else:
            text = f"The price is justified if owner earnings grow about <b>{pct(g)} a year</b> for five years, then slow, after paying for that growth."
            if v.best_past_growth is not None:
                text += (f" The best five-year stretch for sales or operating income was {pct(v.best_past_growth)} a year, so this has "
                         f"{'been achieved before' if v.best_past_growth >= g else '<b>not</b> been achieved in this data'}.")
        out.append(f"<p>{text}</p>")
    out.append(f"<p>Past yearly growth, first three years to last three: {seen}.</p>")
    rates, growths, grid = sensitivity(v)
    out.append("<h2>If the assumptions are wrong</h2><p>Middle-case value per share at other growth and discount rates.</p>")
    out.append(table(["Growth", *(f"{r:.1%} rate" for r in rates)], [[pct(g), *map(usd, r)] for g, r in zip(growths, grid)], mark=2))
    if now:
        out.append("<h2>Price compared with profits</h2><p><b>P/E</b> is price divided by yearly profit. <b>EV/operating income</b> adds debt and "
                   "subtracts cash first. <b>Free cash flow yield</b> is cash left after capital spending and stock pay, as a share of the price.</p>")
        rows = [("Now", times(now.pe), times(now.ev_ebit), pct(now.fcf_yield)),
                *((m.day, times(m.pe), times(m.ev_ebit), pct(m.fcf_yield)) for m in reversed(past))]
        out.append(table(("Date", "P/E", "EV/operating income", "Free cash flow yield"), rows, mark=0))
        if not past:
            out.append('<p class="note">The company\'s own past ratios need price history from Tiingo or a CSV file.</p>')
    out.append("<h2>Owner earnings by year</h2>")
    out.append(table(("Year ended ($M)", "Revenue", "Profit used", "+ Depreciation", "+ Write-downs", "- Upkeep spending", "- Working capital",
                      "= Owner earnings", "If all capital spending is subtracted", "Stock pay (not added back)"),
                     [(f"{o.end}{' *' if o.capped else ''}", mil(o.revenue), mil(o.earnings), mil(o.depreciation), mil(o.impairment),
                       mil(o.maintenance_capex), mil(o.working_capital), mil(o.normal), mil(o.strict), mil(o.stock_comp)) for o in reversed(v.history)]))
    out.append('<p class="note">Companies rarely disclose upkeep spending. This estimate removes only the spending explained by sales growth. '
               "* Profit capped at 1.2 times after-tax operating profit, because the rest looked like one-time or investment gains.</p>")
    return out


def _summary(s: dict) -> str:
    rows = [(p["topic"].capitalize(), p["point"], f"\"{p['quote']}\" ({p['section']}, {p['report']} report)") for p in s["points"]]
    dropped = f" {s['dropped']} points were dropped because their quotes could not be found." if s["dropped"] else ""
    return (f"<h2>From the annual report</h2><p>Written by Claude ({escape(s['model'])}) from the report filed {escape(s['filed'])}. "
            f"Not used in the valuation. Every quote was found in the filing, but the points are Claude's reading of it.{dropped}</p>"
            + table(("Topic", "Point", "Quote"), rows, text=True))


def _sources(a: Analysis) -> str:
    out = ["<h2>Where every number came from</h2><p>Each figure links to the SEC filing it was read from.</p>"]
    blocks = [(f"Latest balance sheet, {a.fin.balance.end}", a.fin.balance)]
    if a.fin.ttm:
        blocks.append((f"12 months to {a.fin.ttm.end}", a.fin.ttm))
    blocks += [(f"Year ended {p.end}", p) for p in reversed(a.fin.years)]
    if a.fin.shares:
        s = a.fin.shares
        out.append(f"<p>Current diluted shares: {s.value / 1e6:,.1f} million, period ended {s.end} ({_links(a, s.sources)}).</p>")
    for title, period in blocks:
        rows = [(k.replace("_", " ").capitalize(), f"{f.value / 1e6:,.1f}", f.label + (f" ({f.note})" if f.note else ""),
                 ", ".join(str(d) for d in sorted({s.filed for s in f.sources})), Raw(_links(a, f.sources))) for k, f in period.facts.items()]
        out.append(f"<details><summary>{escape(title)}</summary>"
                   + table(("Item", "Millions", "SEC label", "Filed", "Filing"), rows, text=True) + "</details>")
    return "".join(out)


def _links(a: Analysis, sources) -> str:
    seen = dict.fromkeys((s.accession, s.form) for s in sources)
    return ", ".join(f'<a href="https://www.sec.gov/Archives/edgar/data/{a.cik}/{acc.replace("-", "")}/{acc}-index.htm">{escape(form)}</a>'
                     for acc, form in seen)


HEAD = ("Company", "Verdict", "Price", "Low", "Middle", "High", "Price / middle", "Quality", "Confidence")


def summary_row(a: Analysis) -> tuple[str, ...]:
    ok = a.value and a.verdict != NO_VALUE
    v = a.value
    return (a.ticker, a.verdict, usd(a.price), *((usd(v.low.value), usd(v.mid.value), usd(v.high.value)) if ok else ("-",) * 3),
            pct(a.upside_ratio, 0) if ok else "-", f"{a.quality.share:.0%}" if a.quality else "-", a.confidence or "-")


def list_report(title: str, items: list[Analysis]) -> str:
    notes = "".join(f"<li><b>{escape(a.ticker)}</b>: {escape(a.reason)}</li>" for a in items)
    return page(title, f"<h1>{escape(title)}</h1>{table(HEAD, map(summary_row, items))}<h2>Why</h2><ul>{notes}</ul>")


def compare_report(items: list[Analysis]) -> str:
    names = [a.ticker for a in items]
    head = list(HEAD[1:])
    cols = [summary_row(a)[1:] for a in items]
    rows = [(h, *(c[i] for c in cols)) for i, h in enumerate(head)]
    tests = {t.name for a in items if a.quality for t in a.quality.tests}
    order = [t.name for a in items if a.quality for t in a.quality.tests][:len(tests)]
    detail = [(n, *(next((t.detail for t in a.quality.tests if t.name == n), "-") if a.quality else "-" for a in items)) for n in order]
    against = [("Strongest counter-argument", *(a.counterpoint or "-" for a in items))]
    title = " vs ".join(names)
    return page(title, f"<h1>{escape(title)}</h1>{table(('', *names), rows, text=True)}<h2>Business quality</h2>"
                f"{table(('', *names), detail + against, text=True)}")


def backtest_report(r: Result, repeats: int) -> str:
    warn = "".join(f'<p class="warn">{escape(w)}</p>' for w in r.warnings)
    if repeats:
        warn += (f'<p class="warn">You have tested {repeats} other group{"s" if repeats > 1 else ""} of settings on overlapping dates. '
                 "Picking the best one afterwards makes results look better than they are.</p>")
    stats = [(s.name, pct(s.total), pct(s.yearly), pct(-s.drawdown), pct(s.below_market, 0)) for s in r.stats]
    verdicts = [(v, n, pct(mean), pct(mid), pct(win, 0)) for v, n, mean, mid, win in r.verdicts]
    log = [(d.day, d.ticker, d.action, d.reason) for d in r.decisions]
    return page("Backtest", f"<h1>Backtest</h1><p class=sub>{r.days[0]} to {r.days[-1]}</p>{warn}"
                + table(("After trading costs", "Total return", "Per year", "Worst drop", "Days behind the market"), stats)
                + "<h2>Did the verdicts work?</h2><p>Return over the following year, minus the market's. One-year periods overlap, so these are "
                "fewer independent results than the counts suggest.</p>"
                + table(("Verdict", "Count", "Average", "Median", "Beat the market"), verdicts)
                + "<h2>Decisions</h2>" + table(("Date", "Company", "Action", "Reason"), log, text=True))
