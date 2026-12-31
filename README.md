# AI India Equity Desk — Version 1

Mobile-first research dashboard for an Indian equity watchlist. It does not connect to Zerodha or place orders.

## Deploy from Android

1. Open GitHub in Chrome and create a repository named `ai-india-equity-desk`. Choose **Public** only if you are comfortable making the code visible. Do not put personal portfolio data, passwords, API keys or account details in the repository.
2. In the repository, choose **Add file → Create new file**.
3. Create `app.py`, paste the supplied `app.py` code, and commit.
4. Create `requirements.txt`, paste the supplied dependencies, and commit.
5. Open https://share.streamlit.io/ and sign in with GitHub.
6. Choose **Create app → Use existing app**. Select the repository, branch `main`, and file `app.py`. Deploy.
7. Open the generated `*.streamlit.app` URL in Android Chrome. Use Chrome's menu → **Add to Home screen**.
8. To update the app, edit `app.py` on GitHub and commit. Streamlit Community Cloud redeploys from the repository.

## Universe file

Upload a CSV with one column named `Symbol`, containing Yahoo Finance tickers, e.g. `RELIANCE.NS`. For NSE index members, append `.NS` if the downloaded constituent file does not already contain it. Refresh the universe from official Nifty Indices constituent downloads after index rebalances.

## Data and safety

- Price data is retrieved using yfinance/Yahoo Finance. It is not an exchange-authorised real-time feed and may be delayed, incomplete or unavailable.
- yfinance states that it is intended for research/educational use and Yahoo data is intended for personal use; review applicable Yahoo terms.
- Confirm every price and order level in Zerodha before trading.
- ATR stop and targets are mechanical reference calculations, not trade recommendations.
- Fundamental scores require a user-supplied verified CSV; missing fields are not treated as zero.
- Do not add Zerodha credentials or API tokens to this app. No broker integration or order placement exists in V1.

## Fundamental CSV columns

`Ticker,SalesGrowthPct,ProfitGrowthPct,ROCEPct,ROEPct,DebtEquity,OCFPositive,ValuationAttractive`

Use percentage numbers (e.g. 18 for 18%). `OCFPositive` and `ValuationAttractive` accept True/False. This simple score is a triage aid, not a substitute for sector-aware valuation or reading audited filings.

## Current limitations

- A 250-symbol scan can take several minutes and Yahoo may throttle requests.
- The default symbols are a small demo list, not the full Nifty 100/Midcap 150 universe.
- The benchmark falls back to Nifty 50 if Yahoo's Nifty 500 symbol is unavailable; the app displays a notice.
- No backtesting or trade journal is included in V1.
