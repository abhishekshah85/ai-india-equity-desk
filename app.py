import streamlit as st
import pandas as pd
import numpy as np
import yfinance as yf
from streamlit_autorefresh import st_autorefresh
from datetime import date

st.set_page_config(page_title="AI India Equity Desk", page_icon="📈", layout="wide")

st.title("📈 AI India Equity Desk — Version 1.1")
st.caption("Nifty 100 + Nifty Midcap 150 | Automatic scan on opening and every 15 minutes | Manual Zerodha execution")

# Re-run the dashboard every 15 minutes so the cached price feed and scan are refreshed.
auto_refresh_count = st_autorefresh(interval=15 * 60 * 1000, limit=None, key="equity_desk_auto_refresh")

st.warning(
    "Research tool only. Yahoo Finance/yfinance data may be delayed, incomplete or revised. "
    "Do not place orders from this screen without checking the live quote and chart in Zerodha. "
    "No trade is guaranteed; stop-loss execution can slip or gap."
)

with st.sidebar:
    st.header("Scanner settings")
    capital = st.number_input("Trading capital (₹)", min_value=50000, max_value=10000000, value=750000, step=25000)
    risk_pct = st.slider("Planned risk per trade (%)", 0.10, 1.00, 0.50, 0.05)
    min_score = st.slider("Minimum trading score", 40, 95, 70, 5)
    max_symbols = st.slider("Maximum symbols per scan", 20, 250, 250, 10)
    period = st.selectbox("History", ["1y", "2y", "5y"], index=1)
    refresh = st.button("🔄 Run / refresh scan", use_container_width=True)

st.subheader("1. Automatic stock universe")
st.markdown(
    "The app automatically downloads the official **Nifty 100** and **Nifty Midcap 150** constituent lists. "
    "No universe CSV upload is needed. Constituents are cached for 24 hours; use the refresh button to fetch them again."
)

import requests

@st.cache_data(ttl=86400, show_spinner=False)
def load_official_universe():
    sources = {
        "Nifty 100": "https://www.niftyindices.com/IndexConstituent/ind_nifty100list.csv",
        "Nifty Midcap 150": "https://www.niftyindices.com/IndexConstituent/ind_niftymidcap150list.csv",
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Accept": "text/csv,text/plain,*/*",
        "Referer": "https://www.niftyindices.com/",
    }
    combined = []
    counts = {}
    for index_name, url in sources.items():
        response = requests.get(url, headers=headers, timeout=30)
        response.raise_for_status()
        if "html" in response.headers.get("Content-Type", "").lower() or response.text.lstrip().lower().startswith("<!doctype html"):
            raise ValueError(f"{index_name} source returned a web page instead of a CSV.")
        from io import StringIO
        data = pd.read_csv(StringIO(response.text))
        symbol_col = next((c for c in data.columns if c.strip().lower() == "symbol"), None)
        if symbol_col is None:
            raise ValueError(f"{index_name} CSV has no Symbol column.")
        values = data[symbol_col].dropna().astype(str).str.strip().str.upper()
        values = [v for v in values if v and v.replace(".", "").replace("-", "").isalnum()]
        minimum = 80 if index_name == "Nifty 100" else 120
        maximum = 180
        if not minimum <= len(values) <= maximum:
            raise ValueError(f"{index_name} returned an unexpected number of symbols ({len(values)}); refusing to load an incomplete list.")
        counts[index_name] = len(values)
        combined.extend(v + ".NS" for v in values)
    return list(dict.fromkeys(combined)), counts

if refresh:
    load_official_universe.clear()

try:
    official_symbols, index_counts = load_official_universe()
    st.success(
        f"Loaded {index_counts['Nifty 100']} Nifty 100 + "
        f"{index_counts['Nifty Midcap 150']} Nifty Midcap 150 constituents "
        f"({len(official_symbols)} unique stocks)."
    )
    st.caption("Source: NSE Indices constituent CSV files. Constituent list cache: 24 hours.")
except Exception as e:
    official_symbols = []
    st.error(f"Could not retrieve the official index lists: {e}")
    st.info("You can temporarily enter symbols manually below. The app will not silently substitute a demo list.")

with st.expander("Optional: use a custom list of NSE symbols"):
    use_custom = st.checkbox("Use my custom stock list instead of the official indices")
    custom_text = st.text_area("Comma-separated symbols (e.g. RELIANCE, TCS, INFY)", height=70)

if use_custom:
    symbols = [s.strip().upper() for s in custom_text.split(",") if s.strip()]
    symbols = [s if s.endswith(".NS") or s.startswith("^") else s + ".NS" for s in symbols]
else:
    symbols = official_symbols

symbols = list(dict.fromkeys(symbols))[:max_symbols]
st.caption(f"{len(symbols)} symbols selected for this scan (maximum set in the sidebar).")

@st.cache_data(ttl=900, show_spinner=False)
def get_prices(tickers, hist_period):
    return yf.download(
        tickers=tickers, period=hist_period, interval="1d",
        auto_adjust=True, group_by="ticker", progress=False,
        threads=True
    )

def get_frame(raw, ticker, n):
    if raw is None or raw.empty:
        return None
    try:
        if isinstance(raw.columns, pd.MultiIndex):
            if ticker in raw.columns.get_level_values(0):
                f = raw[ticker].copy()
            elif ticker in raw.columns.get_level_values(-1):
                f = raw.xs(ticker, axis=1, level=-1).copy()
            else:
                return None
        else:
            f = raw.copy()
        f = f.dropna(subset=["Close"])
        return f if len(f) >= n else None
    except Exception:
        return None

def score_one(ticker, f, bench_ret):
    close = f["Close"].dropna()
    high = f["High"].reindex(close.index)
    low = f["Low"].reindex(close.index)
    vol = f["Volume"].reindex(close.index).fillna(0)
    if len(close) < 210:
        return None

    px = float(close.iloc[-1])
    sma20 = float(close.rolling(20).mean().iloc[-1])
    sma50 = float(close.rolling(50).mean().iloc[-1])
    sma200 = float(close.rolling(200).mean().iloc[-1])
    ret63 = float(px / close.iloc[-64] - 1) if len(close) >= 64 else np.nan
    ret126 = float(px / close.iloc[-127] - 1) if len(close) >= 127 else np.nan
    rs = ret63 - bench_ret if pd.notna(bench_ret) and pd.notna(ret63) else np.nan
    avgvol = float(vol.rolling(20).mean().iloc[-1])
    volratio = float(vol.iloc[-1] / avgvol) if avgvol > 0 else np.nan

    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rsival = 100 - (100 / (1 + gain / loss.replace(0, np.nan)))
    rsi = float(rsival.iloc[-1]) if pd.notna(rsival.iloc[-1]) else 50.0

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()
    macd_bull = bool(macd.iloc[-1] > signal.iloc[-1])

    prev_high = float(high.shift(1).rolling(20).max().iloc[-1])
    breakout = px > prev_high if pd.notna(prev_high) else False

    tr = pd.concat([
        high - low,
        (high - close.shift()).abs(),
        (low - close.shift()).abs()
    ], axis=1).max(axis=1)
    atr = float(tr.rolling(14).mean().iloc[-1])
    atr_pct = atr / px if px else np.nan

    # Transparent 100-point heuristic. These are screening scores, not probabilities.
    momentum_pts = 20 if ret63 >= 0.20 else 15 if ret63 >= 0.10 else 10 if ret63 > 0 else 4 if ret63 > -0.10 else 0
    rs_pts = 20 if rs >= 0.15 else 15 if rs >= 0.07 else 10 if rs > 0 else 3 if rs > -0.07 else 0
    trend_pts = 20 if px > sma20 > sma50 > sma200 else 15 if px > sma50 > sma200 else 9 if px > sma50 else 0
    volume_pts = 15 if volratio >= 2 else 11 if volratio >= 1.5 else 7 if volratio >= 1.1 else 2
    rsi_pts = 10 if 55 <= rsi <= 70 else 7 if 50 <= rsi < 55 or 70 < rsi <= 75 else 3 if 45 <= rsi < 50 else 0
    breakout_pts = 15 if breakout else 8 if px > sma20 and px > sma50 else 0
    score = momentum_pts + rs_pts + trend_pts + volume_pts + rsi_pts + breakout_pts

    return {
        "Ticker": ticker, "Price (₹)": round(px, 2), "Score": int(score),
        "3M return %": round(ret63*100, 1), "6M return %": round(ret126*100, 1),
        "RS vs benchmark %": round(rs*100, 1) if pd.notna(rs) else np.nan,
        "RSI": round(rsi, 1), "Volume / 20D avg": round(volratio, 2),
        "Above 50 DMA": px > sma50, "Above 200 DMA": px > sma200,
        "20D breakout": bool(breakout), "MACD bullish": macd_bull,
        "ATR %": round(atr_pct*100, 2), "ATR": atr,
        "SMA20": sma20, "SMA50": sma50, "SMA200": sma200
    }

if "scan_results" not in st.session_state:
    st.session_state.scan_results = None

if refresh:
    st.session_state.scan_results = None

manual_scan = st.button("Run scan now", type="primary", use_container_width=True)
last_auto_count = st.session_state.get("last_auto_refresh_count", auto_refresh_count)
auto_interval_elapsed = auto_refresh_count > last_auto_count
should_run_scan = manual_scan or refresh or st.session_state.scan_results is None or auto_interval_elapsed

if should_run_scan and symbols:
    with st.spinner("Downloading daily history and calculating indicators. A 250-stock scan may take a few minutes..."):
        try:
            tickers = symbols + ["^CRSLDX"]
            raw = get_prices(tuple(tickers), period)
            bench = get_frame(raw, "^CRSLDX", 65)
            if bench is None:
                bench = get_frame(raw, "^NSEI", 65)
                st.info("Nifty 500 benchmark data unavailable; relative strength is temporarily compared with Nifty 50.")
            bclose = bench["Close"].dropna() if bench is not None else pd.Series(dtype=float)
            bret = float(bclose.iloc[-1] / bclose.iloc[-64] - 1) if len(bclose) >= 64 else np.nan
            rows = []
            frames = {}
            for t in symbols:
                f = get_frame(raw, t, 210)
                if f is not None:
                    r = score_one(t, f, bret)
                    if r:
                        rows.append(r)
                        frames[t] = f
            res = pd.DataFrame(rows)
            if not res.empty:
                res = res.sort_values("Score", ascending=False).reset_index(drop=True)
            st.session_state.scan_results = res
            st.session_state.frames = frames
            st.session_state.scan_time = pd.Timestamp.now(tz="Asia/Kolkata").strftime("%d %b %Y, %I:%M %p IST")
            st.session_state.last_auto_refresh_count = auto_refresh_count
        except Exception as e:
            st.error(f"Scan failed: {e}. Try fewer symbols or retry later.")
else:
    if not symbols:
        st.warning("No stock symbols are available. Check the official index download or enter a custom list.")

res = st.session_state.scan_results
if res is not None:
    if res.empty:
        st.error("No usable price history returned. Check tickers or retry later.")
    else:
        st.caption(f"Last scan: {st.session_state.get('scan_time','')} | Price feed: Yahoo Finance via yfinance; not exchange live data.")
        c1, c2, c3 = st.columns(3)
        c1.metric("Stocks analysed", len(res))
        c2.metric("Score ≥ threshold", int((res["Score"] >= min_score).sum()))
        c3.metric("Median score", f"{res['Score'].median():.0f}/100")
        st.subheader("2. Ranked trading watchlist")
        view = res[res["Score"] >= min_score].copy()
        st.dataframe(view.drop(columns=["ATR", "SMA20", "SMA50", "SMA200"]), use_container_width=True, hide_index=True)
        st.download_button("Download scan CSV", res.to_csv(index=False), "ai_india_scan.csv", "text/csv")

        st.subheader("3. Trade plan calculator")
        choices = res["Ticker"].tolist()
        selected = st.selectbox("Choose a stock", choices)
        row = res[res["Ticker"] == selected].iloc[0]
        entry = float(row["Price (₹)"])
        atr = float(row["ATR"])
        stop = entry - 2 * atr
        risk_per_share = max(entry - stop, 0.01)
        risk_rupees = capital * risk_pct / 100
        qty = int(risk_rupees // risk_per_share)
        qty = max(qty, 0)
        exposure = qty * entry
        target1 = entry + 2 * risk_per_share
        target2 = entry + 3 * risk_per_share
        a,b,c,d = st.columns(4)
        a.metric("Reference price", f"₹{entry:,.2f}")
        b.metric("Illustrative stop", f"₹{stop:,.2f}")
        c.metric("Target 1 (2R)", f"₹{target1:,.2f}")
        d.metric("Target 2 (3R)", f"₹{target2:,.2f}")
        st.write(f"**Position size:** {qty:,} shares | **Estimated exposure:** ₹{exposure:,.0f} | **Planned risk:** ₹{qty*risk_per_share:,.0f}")
        if exposure > capital:
            st.warning("Position exceeds the entered capital. Reduce quantity; this calculator does not assume leverage.")
        if row["Score"] < min_score or not row["Above 50 DMA"]:
            st.warning("This is a calculation example, not a qualifying setup under your current score/trend filters.")
        st.info("ATR stop/targets are mechanical reference levels only. Check chart structure, liquidity, corporate events, live price and gap risk before any decision.")

        st.subheader("4. Price chart")
        f = st.session_state.frames.get(selected)
        if f is not None:
            chart = f[["Close"]].copy()
            chart["20 DMA"] = chart["Close"].rolling(20).mean()
            chart["50 DMA"] = chart["Close"].rolling(50).mean()
            chart["200 DMA"] = chart["Close"].rolling(200).mean()
            st.line_chart(chart.tail(180), use_container_width=True)

st.divider()
st.subheader("5. Long-term fundamentals: upload verified data")
st.markdown(
    "Version 1 deliberately keeps the fundamental score separate from price momentum. "
    "Upload a spreadsheet/CSV with the fields below, populated from company filings or a trusted research source. "
    "Do not treat incomplete Yahoo Finance company profiles as audited fundamentals."
)
fund_file = st.file_uploader("Upload fundamentals CSV", type=["csv"], key="fund")
if fund_file is not None:
    try:
        fund = pd.read_csv(fund_file)
        required = ["Ticker","SalesGrowthPct","ProfitGrowthPct","ROCEPct","ROEPct","DebtEquity","OCFPositive","ValuationAttractive"]
        missing = [x for x in required if x not in fund.columns]
        if missing:
            st.error("Missing columns: " + ", ".join(missing))
        else:
            def band(x, cuts, pts):
                if pd.isna(x): return np.nan
                for cut, p in zip(cuts, pts):
                    if x >= cut: return p
                return pts[-1]
            scores=[]
            for _,r in fund.iterrows():
                parts = {
                    "Sales": band(r["SalesGrowthPct"], [25,15,8,0], [15,11,7,3]),
                    "Profit": band(r["ProfitGrowthPct"], [30,20,10,0], [20,15,10,4]),
                    "ROCE": band(r["ROCEPct"], [25,20,15,10], [20,16,12,6]),
                    "ROE": band(r["ROEPct"], [20,15,10,5], [10,8,5,2]),
                    "Debt": 10 if r["DebtEquity"] <= 0.2 else 7 if r["DebtEquity"] <= 0.5 else 4 if r["DebtEquity"] <= 1 else 0,
                    "OCF": 10 if str(r["OCFPositive"]).lower() in ["true","1","yes","y"] else 0,
                    "Valuation": 15 if str(r["ValuationAttractive"]).lower() in ["true","1","yes","y"] else 0
                }
                valid = {k:v for k,v in parts.items() if pd.notna(v)}
                total_possible = sum({"Sales":15,"Profit":20,"ROCE":20,"ROE":10,"Debt":10,"OCF":10,"Valuation":15}[k] for k in valid)
                normalized = round(sum(valid.values()) / total_possible * 100, 1) if total_possible else np.nan
                scores.append({"Ticker":r["Ticker"],"Fundamental score":normalized,"Data coverage %":round(total_possible,1)})
            fs = pd.DataFrame(scores).sort_values("Fundamental score", ascending=False)
            st.dataframe(fs, use_container_width=True, hide_index=True)
            st.download_button("Download fundamental scores", fs.to_csv(index=False), "fundamental_scores.csv", "text/csv")
    except Exception as e:
        st.error(f"Could not score fundamentals: {e}")

st.subheader("6. AI research hand-off")
st.markdown(
    "For the top candidates, copy the ticker, scan row, latest results and company filings into ChatGPT. "
    "Ask it to verify earnings quality, valuation, catalysts and thesis-break conditions. "
    "The numeric scanner itself is rules-based; it does not claim that an LLM has predicted returns."
)
st.code(
    "Analyse [TICKER] for a 1–6 month swing trade and separately for a 3–5 year investment. "
    "Verify the latest NSE/BSE filings. Distinguish facts from estimates. "
    "Review earnings growth, cash flow, debt, valuation, sector risks and corporate events. "
    "For trading, assess trend, support/resistance, volume, ATR and relative strength. "
    "Give entry zone, invalidation level, targets and position size. "
    "If reliable current data is unavailable, say so; do not invent prices.",
    language="text"
)

st.caption("Version 1 limitations: no broker login, no order placement, no real-time exchange feed, no automatic fundamental-data verification, and no guaranteed persistence of scan history. Use official NSE/BSE filings and live Zerodha quotes before trading.")
