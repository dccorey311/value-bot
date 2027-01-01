# Value bot

Studies US companies the way a long-term value investor would, and answers three questions:

1. Is this a good business?
2. What is a conservative range for what it's worth?
3. Is today's price below, within or above that range?

It writes research reports and runs a **simulated** portfolio. It cannot place real trades. Any real trade is yours to
make, for example at Fidelity. It is inspired by Warren Buffett's published ideas and does not represent his opinion or
financial advice.

The main way to use it is a **web app** with a watchlist you can edit. The command line below has a few extras, such as the
simulated portfolio and backtests.

## Web app

- **Watchlist:** type a ticker and press **Add**. Press **x** to remove a company, with a few seconds to undo. Click a name for
  its full report. Companies that meet the growth rules come first. Prices refresh every hour.
- **Find growth stocks:** searches every US company on Nasdaq and the NYSE once a day for small and mid-size ones with fast,
  profitable sales growth. The rules are under `[growth]` in `config.toml`.

**Growth score.** Seven tests worth two points each: sales growth last year, over three years and in the latest quarter, profit
margin, cash left over after investment and stock pay, few new shares, and price. A missing figure earns nothing. It is separate
from the fair value estimate, which can't value many young or uneven companies. **The growth rules have not been backtested**, and
the list is a starting point for research, not a set of recommendations.

### Run it in Portainer

GitHub builds the image on every push to `main`, because Portainer on TrueNAS can't build images itself.

1. In Portainer, go to **Stacks > Add stack**, name it `value-bot`, choose **Web editor** and paste `docker-compose.yml`.
2. Under **Environment variables**, add:

   | Name | Value |
   |---|---|
   | `SEC_CONTACT` | Recommended. Your name and email, sent only to sec.gov, which asks for it and may refuse requests without it |
   | `TIINGO_API_KEY` | Your free key from tiingo.com. Without it there are no prices |
   | `ANTHROPIC_API_KEY` | Optional. A Claude key, so the Money dashboard can ask for briefs on watched companies. Billed by usage |
   | `VALUEBOT_PORT` | Optional. The default is `8090` |

3. Press **Deploy the stack**, then open `http://<your server>:8090`.

If Portainer says access to the image is denied, the package is private: make it public on GitHub under **Packages > value-bot >
Package settings**, or add a registry login in Portainer.

To update, open the stack and choose **Pull and redeploy**. The watchlist is kept in the `valuebot-data` volume.

**There is no login.** Anyone who can open the page can edit the watchlist. Keep it on your home network, or put Cloudflare
Access in front of it before using it through a tunnel.

**Briefs** are Claude's summary of a watched company's last two annual reports. The Money dashboard asks for them through
`/api/brief/<ticker>`. Long reports make them cost roughly $0.50 to $2 each. One is kept until the company files a new annual
report, and `monthly_cap_usd` in `config.toml` stops new ones once the month's money is used. Because there is no login, anyone on
your network could ask for one, so the cap is the most that can cost you through this app.

Tiingo's free plan allows 50 requests an hour. One request refreshes every price, and each company needs one more when you add it
and about one a week after that. If the limit is reached, companies stay visible and prices fill in within the hour. Don't run a
second copy with the same key, because both count toward the limit.

### Run it on this PC

```powershell
.\.venv\Scripts\python -m pip install -r requirements-web.txt
```
```powershell
.\.venv\Scripts\python -m valuebot.webapp
```

Then open http://localhost:8090. It uses the keys in `.env`.

## Command line setup (Windows PowerShell)

Run these in this folder. The first two are already done if `.venv` exists.

```powershell
py -m venv .venv
```
```powershell
.\.venv\Scripts\python -m pip install pytest pytest-xdist -r requirements-web.txt
```
```powershell
Copy-Item .env.example .env
```

Then open `.env` in a text editor and fill in what you want to use:

| Setting | What it adds | Without it |
|---|---|---|
| `SEC_CONTACT` | `summarize`, and reliable access. Your name and email, sent only to sec.gov, which asks for it | Usually works, but the SEC may refuse |
| `TIINGO_API_KEY` | Automatic prices, past price ratios, the portfolio and backtests. Free key from tiingo.com | Use `--price`, or import CSV files |
| Claude access | `summarize` only. Billed by usage | Everything else works |

For Claude: `ant auth login` (or set `ANTHROPIC_API_KEY`;
`ant` CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart).

## Commands

Start each with `.\.venv\Scripts\python -m valuebot`.

| Command | What it does |
|---|---|
| `check` | Tests each data connection |
| `value KO` or `value KO --price 94.07` | Report on one company |
| `compare KO PEP` | Companies side by side |
| `screen` | Ranks the companies in `config.toml`, or any you list |
| `watchlist` | Price at which each company would count as underpriced |
| `portfolio`, `portfolio review` | Shows the simulated portfolio, or runs the quarterly review |
| `portfolio sell KO --reason "..."` | Removes a holding after finding a mistake in the analysis |
| `backtest --start 2017-01-01` | Historical test |
| `summarize KO` | Claude summarizes the last two annual reports; shown in the next `value` report |
| `facts KO` | The figures read from filings, for checking against an annual report |
| `prices import KO file.csv` | Loads prices: columns `date`, `close`, optional `dividend`, `split`. Use unadjusted prices |

Reports are saved in `reports/`.

## How it works

**Data.** Yearly and quarterly figures come from SEC filings. Every figure in a report shows its SEC label and links to its
filing. If something needed is missing, the answer is "Can't value".

**Quality.** Six tests worth two points each: return on invested capital, profit margins, cash generation, debt, share count
and consistency. Price plays no part.

**Value.** Owner earnings = profit + depreciation + write-downs - upkeep spending - extra working capital. Stock pay is not
added back. Ten years are projected, then slower growth forever.

- *Upkeep spending* is estimated, because companies rarely disclose it: all capital spending except the part explained by
  sales growth, and never less than depreciation (or all capital spending, if that is smaller).
- *Starting point:* median margin of the last three years. Companies with very uneven margins use the average of all years.
- *Growth costs money.* Each case holds back enough earnings to pay for its growth. The low case also tries subtracting all
  capital spending, and uses whichever result is lower.
- *Discount rate:* 10-year Treasury yield plus 4.5%, at least 9%. The low case adds a point; the high case subtracts one.
- *Debt and cash:* cash flows are after interest, so debt is not subtracted and cash is not added.
- *Unusual gains:* profit above 1.2 times after-tax operating profit is ignored, and discontinued businesses are removed.

**Verdict.** Underpriced: passes quality and at least 30% below the middle estimate. Possibly underpriced: 10-30% below.
Fairly priced: within 10%. Overpriced: more than 10% above. Cheap for a reason: 10% or more below, but fails quality.

**Portfolio.** Buys only "Underpriced" companies, at most 10% each and 30% per sector, up to 20 companies. Sells when quality
fails or the price is 10% above the high estimate. A falling price triggers a review note, not a sale. Reasons are logged
when the decision is made.

**Backtest.** Uses only filings made before each date, original figures before later restatements, and trades at the next day's
close.

## Settings

Everything is in `config.toml`, with comments. These are test settings, not recommendations.

| Section | Controls |
|---|---|
| `[data]` | Years of history, minimum history, how old statements and prices may be, download caching |
| `[valuation]` | Discount rate, growth limits, long-term growth, when a range is too wide, what counts as cyclical |
| `[quality]` | Points needed, and the levels for return on capital and debt |
| `[verdict]` | Discounts and premiums for each verdict |
| `[portfolio]` | Starting cash, position and sector limits, review timing, trading cost |
| `[ai]` | Claude model, its prices and the monthly spending cap. Update the prices if you change the model |
| `[universe]` | Default companies and benchmarks |

## Known limitations

- **It is strict.** With a discount rate above 9%, many large, popular companies will show as overpriced. That is the method
  working as designed, not a prediction that they will fall.
- **Fair value is an estimate.** Small changes in growth or the discount rate move it a lot. Check the sensitivity table.
- **Outside scope:** banks, insurers, real estate, companies with under 7 years of filings, and persistent loss-makers.
- **Some companies can't be read**, such as Visa, which does not report one company-wide diluted share count.
- **Companies with lending arms**, such as Caterpillar, look more indebted than their main business is.
- **Leases** count as debt only where the company combines them with debt.
- **Backtests flatter results.** The company list is chosen today, so failed companies are missing. Industry codes are also
  today's. There are no taxes, and idle cash earns nothing.
- **Own past price ratios** use the price about 75 days after each year end, with today's version of that year's figures.
- **Claude's points** are its reading of the filing. Code proves the quotes are real, not that the interpretation is right.

## Tests

```powershell
.\.venv\Scripts\python -m pytest -q -n 4
```

The tests use made-up filings and never touch the network.
