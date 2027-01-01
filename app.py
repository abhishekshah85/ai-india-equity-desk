import streamlit as st
import pandas as pd
import numpy as np
import yfinance as yf
from streamlit_autorefresh import st_autorefresh
from datetime import date
import re
import requests
from research_engine import trading_score, backtest_daily_bars, investment_score
from supabase import create_client

BUILD_ID = "2027-01-01-paper-position-buy-sell-partials-v14"

st.set_page_config(page_title="AI India Equity Desk", page_icon="📈", layout="wide")

st.title("📈 AI India Equity Desk — Version 2.2")

# Supabase-backed paper account authentication. Credentials belong in Streamlit Secrets,
# never in source code or GitHub.
def connect_paper_database():
    cfg = st.secrets.get("supabase", {})
    url = cfg.get("url")
    key = cfg.get("anon_key")
    if not url or not key:
        st.warning("Permanent paper-trade storage is not connected yet. The dashboard remains available; paper trades temporarily stay in this browser session.")
        st.markdown("""
        **Enable permanent storage when ready (free Supabase project):**
        1. Create a project at [Supabase](https://supabase.com/dashboard).
        2. Run `supabase_schema.sql` from this repository in Supabase SQL Editor.
        3. In Project Settings → API, copy the Project URL and anon/public key.
        4. In Streamlit Community Cloud → app → Settings → Secrets, add:
        ```toml
        [supabase]
        url = "https://YOUR-PROJECT.supabase.co"
        anon_key = "YOUR-SUPABASE-ANON-KEY"
        ```
        5. Save secrets and reload. Create your private paper-trading login.
        
        Never paste keys or passwords into chat or commit them to GitHub.
        """)
        return None
    return create_client(url, key)


supabase = connect_paper_database()
current_user = None
paper_user_id = None
paper_account = None
paper_ledger = None
if supabase is not None:
    if st.session_state.get("sb_access_token") and st.session_state.get("sb_refresh_token"):
        try:
            supabase.auth.set_session(st.session_state["sb_access_token"], st.session_state["sb_refresh_token"])
            current_user = supabase.auth.get_user().user
        except Exception:
            current_user = None

    if current_user is None:
        st.subheader("Private paper-trading account")
        st.caption("Sign in to access your saved virtual cash, positions and trade history. Your account is isolated by Supabase row-level security.")
        app_redirect_url = "https://ai-india-equity-desk-ugwkwumgyq8lvryqrhwjid.streamlit.app/"
        with st.form("paper_auth_form"):
            auth_email = st.text_input("Email address")
            auth_password = st.text_input("Password", type="password")
            auth_mode = st.radio("Account action", ["Sign in", "Create account"], horizontal=True)
            auth_submit = st.form_submit_button("Continue", type="primary")
        if auth_submit:
            try:
                auth_result = (supabase.auth.sign_in_with_password({"email": auth_email, "password": auth_password})
                               if auth_mode == "Sign in"
                               else supabase.auth.sign_up({
                                   "email": auth_email,
                                   "password": auth_password,
                                   "options": {"email_redirect_to": app_redirect_url},
                               }))
                session = getattr(auth_result, "session", None)
                if session:
                    st.session_state["sb_access_token"] = session.access_token
                    st.session_state["sb_refresh_token"] = session.refresh_token
                    st.session_state["sb_user_id"] = auth_result.user.id
                    st.success("Account authenticated.")
                    st.rerun()
                elif auth_mode == "Create account":
                    st.success("Account created. Check your email to confirm it, then sign in.")
                else:
                    st.error("Sign-in did not return a session. Check your credentials and email confirmation.")
            except Exception as auth_error:
                st.error(f"Authentication failed: {auth_error}")

        st.markdown("**Didn't receive a working confirmation link?**")
        with st.form("paper_resend_confirmation_form"):
            resend_email = st.text_input("Email address for confirmation", key="paper_resend_email")
            resend_submit = st.form_submit_button("Resend confirmation email")
        if resend_submit:
            if not resend_email or "@" not in resend_email:
                st.error("Enter the same email address you used to create your account.")
            else:
                try:
                    supabase.auth.resend({
                        "type": "signup",
                        "email": resend_email.strip(),
                        "options": {"email_redirect_to": app_redirect_url},
                    })
                    st.success("A fresh confirmation email has been requested. Check your inbox and spam folder.")
                except Exception as resend_error:
                    st.error(f"Could not resend yet: {resend_error}. If you just requested an email, wait 60 seconds and try once more.")
        st.stop()

    paper_user_id = current_user.id
    st.sidebar.caption("Paper account: " + (current_user.email or "Signed in"))
    if st.sidebar.button("Sign out of paper account"):
        supabase.auth.sign_out()
        for k in ("sb_access_token", "sb_refresh_token", "sb_user_id"):
            st.session_state.pop(k, None)
        st.rerun()

    # Ensure the account row exists, then load its durable ledger from Supabase.
    supabase.table("paper_accounts").upsert({
        "user_id": paper_user_id, "initial_capital": 1000000, "cash": 1000000, "realised_pnl": 0
    }, on_conflict="user_id", ignore_duplicates=True).execute()
    paper_account = supabase.table("paper_accounts").select("*").eq("user_id", paper_user_id).single().execute().data
    paper_ledger = supabase.table("paper_trades").select("*").eq("user_id", paper_user_id).order("id").execute().data or []


st.caption("Nifty 100 + Midcap 101–250 + Nifty 251–500 | Three independent Top 10 lists | Automatic scan every 15 minutes")

# Show the time when the page last rendered; avoid a separate one-minute rerun.
clock_col1, clock_col2 = st.columns(2)
clock_col1.caption("Dashboard rendered (IST): " + pd.Timestamp.now(tz="Asia/Kolkata").strftime("%d %b %Y · %I:%M:%S %p"))
clock_col2.caption("Build: " + BUILD_ID)

# Re-run the dashboard every 15 minutes so the cached price feed and scan are refreshed.
auto_refresh_count = st_autorefresh(interval=15 * 60 * 1000, limit=None, key="equity_desk_auto_refresh")

st.warning(
    "Research tool only. Yahoo Finance/yfinance data may be delayed, incomplete or revised. "
    "Do not place orders from this screen without checking the live quote and chart in Zerodha. "
    "No trade is guaranteed; stop-loss execution can slip or gap."
)

with st.sidebar:
    st.header("Scan controls")
    st.caption("Choose your scan universe and risk settings here.")
    capital = st.number_input("Trading capital (₹)", min_value=50000, max_value=10000000, value=750000, step=25000)
    risk_pct = st.slider("Planned risk per trade (%)", 0.10, 1.00, 0.50, 0.05)
    min_score = st.slider("Minimum trading score", 40, 95, 70, 5)
    max_symbols = st.slider("Maximum symbols per scan", 20, 500, 500, 10)
    period = st.selectbox("History", ["1y", "2y", "5y"], index=1)
    refresh = st.button("🔄 Run / refresh scan", use_container_width=True)
    st.divider()
    st.caption("Index snapshot uses Yahoo Finance intraday quotes when available; timestamps and fallback status are displayed.")

st.subheader("Stock universe")
st.markdown(
    "The app automatically downloads the official **Nifty 100** and **Nifty Midcap 150** constituent lists. "
    "No universe CSV upload is needed. Constituents are cached for 24 hours; use the refresh button to fetch them again."
)

@st.cache_data(ttl=300, show_spinner=False)
def get_latest_github_build_id():
    """Read the public main-branch build marker to detect stale Streamlit deployments."""
    try:
        url = "https://raw.githubusercontent.com/abhishekshah85/ai-india-equity-desk/main/app.py"
        response = requests.get(url, timeout=10, headers={"Cache-Control": "no-cache"})
        response.raise_for_status()
        match = re.search(r'^BUILD_ID\s*=\s*["\']([^"\']+)["\']', response.text, re.MULTILINE)
        return match.group(1) if match else None
    except Exception:
        return None

@st.cache_data(ttl=86400, show_spinner=False)
def load_official_universe():
    sources = {
        "Nifty 100": "https://www.niftyindices.com/IndexConstituent/ind_nifty100list.csv",
        "Nifty Midcap 150": "https://www.niftyindices.com/IndexConstituent/ind_niftymidcap150list.csv",
        "Nifty 500": "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Accept": "text/csv,text/plain,*/*",
        "Referer": "https://www.niftyindices.com/",
    }
    raw_lists = {}
    counts = {}
    for index_name, url in sources.items():
        response = requests.get(url, headers=headers, timeout=30)
        response.raise_for_status()
        if "html" in response.headers.get("Content-Type", "").lower() or response.text.lstrip().lower().startswith("<!doctype html"):
            raise ValueError(f"{index_name} source returned a web page instead of a CSV.")
        from io import StringIO
        data = pd.read_csv(StringIO(response.text))
        symbol_col = next((col for col in data.columns if col.strip().lower() == "symbol"), None)
        if symbol_col is None:
            raise ValueError(f"{index_name} CSV has no Symbol column.")
        values = data[symbol_col].dropna().astype(str).str.strip().str.upper()
        values = [v for v in values if v and v.replace(".", "").replace("-", "").isalnum()]
        minimum, maximum = (80, 180) if index_name == "Nifty 100" else ((120, 180) if index_name == "Nifty Midcap 150" else (450, 550))
        if not minimum <= len(values) <= maximum:
            raise ValueError(f"{index_name} returned an unexpected number of symbols ({len(values)}); refusing to load an incomplete list.")
        raw_lists[index_name] = list(dict.fromkeys(values))
        counts[index_name] = len(raw_lists[index_name])
    large = set(raw_lists["Nifty 100"])
    mid = set(raw_lists["Nifty Midcap 150"])
    nifty500 = set(raw_lists["Nifty 500"])
    # The residual Nifty 500 constituents form the 251–500 bucket.
    residual = nifty500 - large - mid
    buckets = {
        "Nifty 100": [s + ".NS" for s in raw_lists["Nifty 100"] if s in nifty500],
        "Nifty Midcap 101–250": [s + ".NS" for s in raw_lists["Nifty Midcap 150"] if s in nifty500 and s not in large],
        "Nifty 251–500": [s + ".NS" for s in raw_lists["Nifty 500"] if s in residual],
    }
    if not buckets["Nifty 100"] or not buckets["Nifty Midcap 101–250"] or len(buckets["Nifty 251–500"]) < 150:
        raise ValueError("Index constituents did not produce three credible, non-empty ranking buckets.")
    combined = list(dict.fromkeys(sum(buckets.values(), [])))
    counts["Nifty 251–500"] = len(buckets["Nifty 251–500"])
    return combined, counts, buckets

if refresh:
    load_official_universe.clear()

try:
    official_symbols, index_counts, official_buckets = load_official_universe()
    st.success(
        f"Loaded {index_counts['Nifty 100']} Nifty 100 + "
        f"{index_counts['Nifty Midcap 150']} Nifty Midcap 150 constituents + "
        f"{index_counts['Nifty 251–500']} residual Nifty 500 constituents "
        f"({len(official_symbols)} unique stocks)."
    )
    st.caption("Source: official NSE Indices constituent CSV files. The 251–500 bucket is the Nifty 500 residual after excluding Nifty 100 and Midcap 150. Lists cached for 24 hours.")
except Exception as e:
    official_symbols = []
    official_buckets = {}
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
if use_custom:
    ticker_to_bucket = {ticker: "Custom list" for ticker in symbols}
else:
    ticker_to_bucket = {ticker: bucket for bucket, members in official_buckets.items() for ticker in members}


@st.cache_data(ttl=900, show_spinner=False)
def get_prices(tickers, hist_period):
    return yf.download(
        tickers=tickers, period=hist_period, interval="1d",
        auto_adjust=True, group_by="ticker", progress=False,
        threads=True
    )

@st.cache_data(ttl=60, show_spinner=False)
def get_live_index_snapshot():
    """Best-effort near-live index snapshot; Yahoo intraday availability/delay is not guaranteed."""
    indices = {
        "Nifty 50": "^NSEI",
        "Bank Nifty": "^NSEBANK",
        "Nifty IT": "^CNXIT",
        "Nifty 500": "^CRSLDX",
    }
    symbols = list(indices.values())
    intraday = yf.download(symbols, period="1d", interval="1m", auto_adjust=True,
                           group_by="ticker", progress=False, threads=True)
    daily = yf.download(symbols, period="5d", interval="1d", auto_adjust=True,
                        group_by="ticker", progress=False, threads=True)
    rows = []
    for label, ticker in indices.items():
        try:
            if isinstance(intraday.columns, pd.MultiIndex):
                intraday_frame = intraday[ticker] if ticker in intraday.columns.get_level_values(0) else intraday.xs(ticker, axis=1, level=-1)
            else:
                intraday_frame = intraday
            if isinstance(daily.columns, pd.MultiIndex):
                daily_frame = daily[ticker] if ticker in daily.columns.get_level_values(0) else daily.xs(ticker, axis=1, level=-1)
            else:
                daily_frame = daily
            intraday_close = intraday_frame["Close"].dropna() if "Close" in intraday_frame else pd.Series(dtype=float)
            daily_close = daily_frame["Close"].dropna() if "Close" in daily_frame else pd.Series(dtype=float)
            if intraday_close.empty and daily_close.empty:
                raise ValueError("No quote")
            if not intraday_close.empty:
                price = float(intraday_close.iloc[-1])
                stamp = intraday_close.index[-1]
                source_status = "Intraday"
            else:
                price = float(daily_close.iloc[-1])
                stamp = daily_close.index[-1]
                source_status = "Daily fallback"
            previous_close = float(daily_close.iloc[-2]) if len(daily_close) >= 2 else np.nan
            change = price - previous_close if pd.notna(previous_close) else np.nan
            change_pct = change / previous_close * 100 if pd.notna(previous_close) and previous_close else np.nan
            rows.append({"Index": label, "Price": price, "Change": change, "Change %": change_pct,
                         "Timestamp": pd.Timestamp(stamp).strftime("%d %b %Y, %I:%M %p"),
                         "Quote type": source_status})
        except Exception:
            rows.append({"Index": label, "Price": np.nan, "Change": np.nan, "Change %": np.nan,
                         "Timestamp": "Unavailable", "Quote type": "Unavailable"})
    return pd.DataFrame(rows)


@st.cache_data(ttl=86400, show_spinner=False)
def get_fundamental_snapshot(ticker):
    """Fetch a daily-cached snapshot. Yahoo Finance fields can be missing or revised."""
    try:
        info = yf.Ticker(ticker).get_info()
        def num(key):
            value = info.get(key)
            try:
                return float(value) if value is not None else np.nan
            except (TypeError, ValueError):
                return np.nan
        return {
            "ROE %": num("returnOnEquity") * 100,
            "Revenue growth %": num("revenueGrowth") * 100,
            "Earnings growth %": num("earningsGrowth") * 100,
            "Debt / equity": num("debtToEquity") / 100,
            "Trailing P/E": num("trailingPE"),
            "Forward P/E": num("forwardPE"),
            "Price / book": num("priceToBook"),
            "Operating margin %": num("operatingMargins") * 100,
            "Market cap": num("marketCap"),
            "Sector": info.get("sector", "—"),
        }
    except Exception:
        return {
            "ROE %": np.nan, "Revenue growth %": np.nan, "Earnings growth %": np.nan,
            "Debt / equity": np.nan, "Trailing P/E": np.nan, "Forward P/E": np.nan,
            "Price / book": np.nan, "Operating margin %": np.nan,
            "Market cap": np.nan, "Sector": "Unavailable"
        }

def score_fundamentals(row):
    """Transparent relative screen; missing fields are excluded and coverage is shown."""
    points, possible = 0.0, 0.0
    def add(value, thresholds, scores, max_points):
        nonlocal points, possible
        if pd.isna(value):
            return
        possible += max_points
        for threshold, score in zip(thresholds, scores):
            if value >= threshold:
                points += score
                return
        points += scores[-1]
    add(row.get("ROE %", np.nan), [20, 15, 10, 0], [20, 16, 11, 4], 20)
    add(row.get("Revenue growth %", np.nan), [20, 10, 0, -100], [20, 15, 10, 2], 20)
    add(row.get("Earnings growth %", np.nan), [25, 10, 0, -100], [20, 15, 10, 2], 20)
    debt = row.get("Debt / equity", np.nan)
    if pd.notna(debt):
        possible += 15
        points += 15 if debt <= 0.5 else 11 if debt <= 1 else 6 if debt <= 2 else 0
    margin = row.get("Operating margin %", np.nan)
    add(margin, [20, 12, 5, 0], [15, 12, 7, 2], 15)
    pe = row.get("Forward P/E", np.nan)
    if pd.isna(pe):
        pe = row.get("Trailing P/E", np.nan)
    if pd.notna(pe) and pe > 0:
        possible += 10
        points += 10 if pe <= 20 else 7 if pe <= 30 else 4 if pe <= 45 else 0
    if possible == 0:
        return np.nan, 0
    return round(points / possible * 100, 1), round(possible)

def enrich_opportunities(scan):
    scan = scan.copy()
    fields = ["ROE %", "Revenue growth %", "Earnings growth %", "Debt / equity",
              "Trailing P/E", "Forward P/E", "Price / book", "Operating margin %",
              "Market cap", "Sector"]
    numeric_fields = [field for field in fields if field != "Sector"]
    for field in numeric_fields:
        # Use object dtype while enriching: vendor feeds occasionally encode
        # ratios as text (for example "1:2") rather than numeric values.
        scan[field] = pd.Series([np.nan] * len(scan), index=scan.index, dtype="object")
    scan["Sector"] = "Not fetched"

    def clean_fundamental(field, value):
        if field == "Sector" or value is None:
            return value if value is not None else "Not fetched"
        if isinstance(value, str):
            value = value.strip().replace(",", "")
            if ":" in value:
                parts = value.split(":")
                if len(parts) == 2:
                    try:
                        denominator = float(parts[1])
                        return float(parts[0]) / denominator if denominator else np.nan
                    except (TypeError, ValueError):
                        return np.nan
        try:
            return float(value)
        except (TypeError, ValueError):
            return np.nan
    # Fundamentals are fetched for the strongest 40 technical candidates only,
    # then cached for 24 hours to limit requests and keep refreshes practical.
    if "Universe segment" in scan.columns:
        candidate_parts = [part.nlargest(min(40, len(part)), "Score") for _, part in scan.groupby("Universe segment")]
        candidates = pd.concat(candidate_parts).drop_duplicates(subset=["Ticker"]) if candidate_parts else scan.head(0)
    else:
        candidates = scan.nlargest(min(40, len(scan)), "Score")
    if not candidates.empty:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with st.spinner("Checking fundamental quality and valuation for the leading candidates..."):
            with ThreadPoolExecutor(max_workers=6) as pool:
                jobs = {pool.submit(get_fundamental_snapshot, ticker): ticker for ticker in candidates["Ticker"]}
                snapshots = {}
                for job in as_completed(jobs):
                    ticker = jobs[job]
                    try:
                        snapshots[ticker] = job.result()
                    except Exception:
                        snapshots[ticker] = {}
        for idx, row in scan.iterrows():
            snapshot = snapshots.get(row["Ticker"])
            if snapshot:
                for field in fields:
                    scan.at[idx, field] = clean_fundamental(field, snapshot.get(field, np.nan))
    fundamentals, coverage = [], []
    for _, row in scan.iterrows():
        score, covered = score_fundamentals(row)
        fundamentals.append(score)
        coverage.append(covered)
    scan["Fundamental score"] = fundamentals
    scan["Fundamental coverage"] = coverage

    # Indicative long-term quality/growth score using the Yahoo fields already
    # fetched above. No Screener CSV dependency; unavailable fields reduce coverage.
    investing_scores, investing_coverage = [], []
    for _, row in scan.iterrows():
        invest_row = {
            "roce": np.nan,
            "roe": row.get("ROE %", np.nan),
            "sales_growth": row.get("Revenue growth %", np.nan),
            "profit_growth": row.get("Earnings growth %", np.nan),
            "opm": row.get("Operating margin %", np.nan),
            "debt_equity": row.get("Debt / equity", np.nan),
            "pe": row.get("Forward P/E", np.nan) if pd.notna(row.get("Forward P/E", np.nan)) else row.get("Trailing P/E", np.nan),
            "interest_coverage": np.nan,
            "ocf": np.nan,
            "fcf": np.nan,
            "promoter_pledge": np.nan,
        }
        inv_score, inv_cov = investment_score(invest_row)
        investing_scores.append(inv_score)
        investing_coverage.append(inv_cov)
    scan["Investing score"] = investing_scores
    scan["Investing coverage %"] = investing_coverage

    scan["Opportunity score"] = [
        round(0.65 * tech + 0.35 * fund, 1) if pd.notna(fund) and cov >= 60
        else round(0.75 * tech, 1)
        for tech, fund, cov in zip(scan["Score"], scan["Fundamental score"], scan["Fundamental coverage"])
    ]
    signals = []
    for _, row in scan.iterrows():
        fund = row["Fundamental score"]
        coverage_ok = row["Fundamental coverage"] >= 60
        if (row["Score"] >= 80 and row["Above 50 DMA"] and row["Above 200 DMA"]
                and 50 <= row["RSI"] <= 70 and pd.notna(fund) and coverage_ok and fund >= 65):
            signals.append("BUY CANDIDATE")
        elif row["Score"] < 60 or not row["Above 200 DMA"]:
            signals.append("AVOID")
        else:
            signals.append("WATCH")
    scan["Signal"] = signals
    scan = add_trade_levels(scan)
    return scan.sort_values("Opportunity score", ascending=False).reset_index(drop=True)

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

def add_trade_levels(scan):
    """Create rule-based daily swing levels; these are plans, not live executable orders."""
    scan = scan.copy()
    defaults = {
        "Strategy": "No valid setup", "Buy zone low (₹)": np.nan, "Buy zone high (₹)": np.nan,
        "Stop-loss (₹)": np.nan, "Sell / Target 1 (₹)": np.nan, "Target 2 (₹)": np.nan,
        "Risk-reward to T1": "—", "Trade instruction": "Wait"
    }
    for col, default in defaults.items():
        scan[col] = default
    for idx, row in scan.iterrows():
        price, atr = row.get("Price (₹)"), row.get("ATR")
        if pd.isna(price) or pd.isna(atr) or price <= 0 or atr <= 0:
            continue
        above50, above200 = bool(row.get("Above 50 DMA", False)), bool(row.get("Above 200 DMA", False))
        rsi, volratio = row.get("RSI", np.nan), row.get("Volume / 20D avg", np.nan)
        if not (above50 and above200) or pd.isna(rsi) or rsi >= 75:
            continue
        if bool(row.get("20D breakout", False)) and pd.notna(volratio) and volratio >= 1.2:
            strategy = "20-day high breakout"
            buy_low, buy_high = float(price), float(price + 0.25 * atr)
            instruction = "Buy only on breakout confirmation"
        else:
            sma20 = row.get("SMA20", np.nan)
            if pd.isna(sma20):
                continue
            strategy = "20-DMA trend pullback"
            buy_low = max(0.01, float(sma20 - 0.25 * atr))
            buy_high = float(sma20 + 0.25 * atr)
            if price > buy_high + atr:
                instruction = "Wait for pullback; do not chase"
            else:
                instruction = "Buy only if price holds the zone"
        swing_low = row.get("10D low", np.nan)
        technical_stop = float(buy_low - 1.5 * atr)
        if pd.notna(swing_low) and swing_low > 0:
            technical_stop = min(technical_stop, float(swing_low - 0.1 * atr))
        if technical_stop <= 0 or technical_stop >= buy_low:
            continue
        entry = (buy_low + buy_high) / 2
        risk = entry - technical_stop
        scan.at[idx, "Strategy"] = strategy
        scan.at[idx, "Buy zone low (₹)"] = round(buy_low, 2)
        scan.at[idx, "Buy zone high (₹)"] = round(buy_high, 2)
        scan.at[idx, "Stop-loss (₹)"] = round(technical_stop, 2)
        scan.at[idx, "Sell / Target 1 (₹)"] = round(entry + 2 * risk, 2)
        scan.at[idx, "Target 2 (₹)"] = round(entry + 3 * risk, 2)
        scan.at[idx, "Risk-reward to T1"] = "1:2"
        scan.at[idx, "Trade instruction"] = instruction
    return scan


def render_stock_cards(frame, limit=None):
    """Compact recommendation cards that remain readable on narrow phone screens."""
    rows = frame.head(limit) if limit is not None else frame
    if rows.empty:
        st.info("No stocks to display.")
        return
    for _, stock in rows.iterrows():
        ticker = stock.get("Ticker", "—")
        signal = stock.get("Signal", "—")
        with st.container(border=True):
            title_col, score_col = st.columns([2, 1])
            title_col.markdown(f"**{ticker}** · {signal}")
            score_col.metric("Opportunity", f"{stock.get('Opportunity score', np.nan):.0f}/100" if pd.notna(stock.get("Opportunity score", np.nan)) else "—")
            price_cols = st.columns(3)
            for col, label, key in [
                (price_cols[0], "Price", "Price (₹)"),
                (price_cols[1], "Daily high / low", None),
                (price_cols[2], "52-week high / low", None),
            ]:
                if key:
                    value = stock.get(key, np.nan)
                    col.metric(label, f"₹{value:,.2f}" if pd.notna(value) else "—")
            price_cols[1].caption(f"Day: ₹{stock.get('Day low (₹)', np.nan):,.2f} – ₹{stock.get('Day high (₹)', np.nan):,.2f}" if pd.notna(stock.get("Day low (₹)", np.nan)) and pd.notna(stock.get("Day high (₹)", np.nan)) else "Day range unavailable")
            price_cols[2].caption(f"52W: ₹{stock.get('52W low (₹)', np.nan):,.2f} – ₹{stock.get('52W high (₹)', np.nan):,.2f}" if pd.notna(stock.get("52W low (₹)", np.nan)) and pd.notna(stock.get("52W high (₹)", np.nan)) else "52-week range unavailable")
            plan_cols = st.columns(4)
            for col, label, key in [
                (plan_cols[0], "Buy low", "Buy zone low (₹)"),
                (plan_cols[1], "Buy high", "Buy zone high (₹)"),
                (plan_cols[2], "Stop-loss", "Stop-loss (₹)"),
                (plan_cols[3], "Target 1", "Sell / Target 1 (₹)"),
            ]:
                value = stock.get(key, np.nan)
                col.metric(label, f"₹{value:,.2f}" if pd.notna(value) else "—")
            st.caption(f"Strategy: {stock.get('Strategy', '—')} · {stock.get('Trade instruction', '—')} · Technical {stock.get('Score', '—')}/100 · Investing {stock.get('Investing score', np.nan):.0f}/100" if pd.notna(stock.get("Investing score", np.nan)) else f"Strategy: {stock.get('Strategy', '—')} · {stock.get('Trade instruction', '—')} · Technical {stock.get('Score', '—')}/100 · Investing score unavailable")
            st.caption(f"52-week range uses up to 252 daily sessions. Fundamental coverage: {stock.get('Investing coverage %', 0):.0f}% (Yahoo snapshot; indicative only).")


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

    low10 = float(low.rolling(10).min().iloc[-1])
    # Latest completed daily candle and trailing 252-session (approximately 52-week) range.
    day_high = float(high.iloc[-1]) if pd.notna(high.iloc[-1]) else np.nan
    day_low = float(low.iloc[-1]) if pd.notna(low.iloc[-1]) else np.nan
    high_52w = float(high.tail(252).max()) if high.tail(252).notna().any() else np.nan
    low_52w = float(low.tail(252).min()) if low.tail(252).notna().any() else np.nan
    # Transparent 100-point heuristic. These are screening scores, not probabilities.
    momentum_pts = 20 if ret63 >= 0.20 else 15 if ret63 >= 0.10 else 10 if ret63 > 0 else 4 if ret63 > -0.10 else 0
    rs_pts = 20 if rs >= 0.15 else 15 if rs >= 0.07 else 10 if rs > 0 else 3 if rs > -0.07 else 0
    trend_pts = 20 if px > sma20 > sma50 > sma200 else 15 if px > sma50 > sma200 else 9 if px > sma50 else 0
    volume_pts = 15 if volratio >= 2 else 11 if volratio >= 1.5 else 7 if volratio >= 1.1 else 2
    rsi_pts = 10 if 55 <= rsi <= 70 else 7 if 50 <= rsi < 55 or 70 < rsi <= 75 else 3 if 45 <= rsi < 50 else 0
    breakout_pts = 15 if breakout else 8 if px > sma20 and px > sma50 else 0
    score = momentum_pts + rs_pts + trend_pts + volume_pts + rsi_pts + breakout_pts

    return {
        "Ticker": ticker, "Price (₹)": round(px, 2),
        "Day high (₹)": round(day_high, 2) if pd.notna(day_high) else np.nan,
        "Day low (₹)": round(day_low, 2) if pd.notna(day_low) else np.nan,
        "52W high (₹)": round(high_52w, 2) if pd.notna(high_52w) else np.nan,
        "52W low (₹)": round(low_52w, 2) if pd.notna(low_52w) else np.nan,
        "Score": int(score),
        "3M return %": round(ret63*100, 1), "6M return %": round(ret126*100, 1),
        "RS vs benchmark %": round(rs*100, 1) if pd.notna(rs) else np.nan,
        "RSI": round(rsi, 1), "Volume / 20D avg": round(volratio, 2),
        "Above 50 DMA": px > sma50, "Above 200 DMA": px > sma200,
        "20D breakout": bool(breakout), "MACD bullish": macd_bull,
        "ATR %": round(atr_pct*100, 2), "ATR": atr,
        "SMA20": sma20, "SMA50": sma50, "SMA200": sma200, "10D low": low10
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
            # Download the benchmark separately, then scan smaller batches.
            # A single 500+ ticker Yahoo request is prone to throttling/timeouts.
            bench = None
            try:
                bench_raw = get_prices(("^CRSLDX", "^NSEI"), period)
                bench = get_frame(bench_raw, "^CRSLDX", 65)
                if bench is None:
                    bench = get_frame(bench_raw, "^NSEI", 65)
                    st.info("Nifty 500 benchmark data unavailable; relative strength is temporarily compared with Nifty 50.")
            except Exception as bench_error:
                st.warning(f"Benchmark download unavailable; technical scores will omit relative-strength comparison. Details: {bench_error}")
            bclose = bench["Close"].dropna() if bench is not None else pd.Series(dtype=float)
            bret = float(bclose.iloc[-1] / bclose.iloc[-64] - 1) if len(bclose) >= 64 else np.nan
            rows = []
            frames = {}
            failed_batches = []
            batch_size = 40
            for offset in range(0, len(symbols), batch_size):
                batch = symbols[offset:offset + batch_size]
                try:
                    raw = get_prices(tuple(batch), period)
                    for t in batch:
                        f = get_frame(raw, t, 210)
                        if f is not None:
                            r = score_one(t, f, bret)
                            if r:
                                rows.append(r)
                                frames[t] = f
                except Exception as batch_error:
                    failed_batches.append(f"{batch[0]}–{batch[-1]}: {batch_error}")
                    # Retry individually so one problematic batch does not cancel the scan.
                    for t in batch:
                        try:
                            single_raw = get_prices((t,), period)
                            f = get_frame(single_raw, t, 210)
                            if f is not None:
                                r = score_one(t, f, bret)
                                if r:
                                    rows.append(r)
                                    frames[t] = f
                        except Exception as ticker_error:
                            failed_batches.append(f"{t}: {ticker_error}")
            res = pd.DataFrame(rows)
            if not res.empty:
                res["Universe segment"] = res["Ticker"].map(ticker_to_bucket).fillna("Unclassified")
                res = res.sort_values("Score", ascending=False).reset_index(drop=True)
                try:
                    res = enrich_opportunities(res)
                except Exception as fundamentals_error:
                    st.warning(f"Technical scan completed, but some fundamental enrichment failed: {fundamentals_error}")
                    res = add_trade_levels(res)
                    res["Fundamental score"] = np.nan
                    res["Fundamental coverage"] = 0
                    res["Opportunity score"] = (res["Score"] * 0.75).round(1)
                    res["Signal"] = np.where(res["Score"] >= 70, "WATCH", "AVOID")
                res["Trading score"] = res.apply(trading_score, axis=1)
                res["Investing score"] = np.nan
                res["Investing coverage %"] = 0
                res["Screener coverage %"] = 0
            else:
                raise RuntimeError("No symbols returned usable daily price history. Yahoo Finance may be throttling requests, the market data may be unavailable, or the symbol lists may not have loaded.")
            if failed_batches:
                st.warning(f"Some downloads failed; {len(frames)} of {len(symbols)} stocks were analysed. First issue: {failed_batches[0]}")
            st.session_state.scan_results = res
            st.session_state.frames = frames
            st.session_state.scan_time = pd.Timestamp.now(tz="Asia/Kolkata").strftime("%d %b %Y, %I:%M %p IST")
            if bench is not None and len(bclose) >= 64:
                benchmark_1m = float(bclose.iloc[-1] / bclose.iloc[-22] - 1) * 100 if len(bclose) >= 22 else np.nan
                benchmark_3m = float(bclose.iloc[-1] / bclose.iloc[-64] - 1) * 100
                st.session_state.benchmark_1m = benchmark_1m
                st.session_state.benchmark_3m = benchmark_3m
                st.session_state.market_regime = "Bullish" if benchmark_3m > 3 else "Bearish" if benchmark_3m < -3 else "Sideways"
            else:
                st.session_state.benchmark_1m = np.nan
                st.session_state.benchmark_3m = np.nan
                st.session_state.market_regime = "Unavailable"
            st.session_state.last_auto_refresh_count = auto_refresh_count
        except Exception as e:
            st.error(f"Scan failed: {e}. Try fewer symbols or retry later.")
else:
    if not symbols:
        st.warning("No stock symbols are available. Check the official index download or enter a custom list.")

res = st.session_state.scan_results
if res is not None and not res.empty and "Trading score" not in res.columns:
    res = res.copy()
    res["Trading score"] = res.apply(trading_score, axis=1)
if res is not None and not res.empty and "Investing score" not in res.columns:
    res = res.copy()
    res["Investing score"] = np.nan
st.subheader("System status")
health_cols = st.columns(3)
health_cols[0].metric("Running build", BUILD_ID)
latest_build_id = get_latest_github_build_id()
if latest_build_id == BUILD_ID:
    health_cols[1].metric("GitHub deployment check", "In sync")
    health_cols[1].caption("Running build marker matches GitHub main.")
elif latest_build_id:
    health_cols[1].metric("GitHub deployment check", "Update pending")
    health_cols[1].caption(f"GitHub main: {latest_build_id}")
else:
    health_cols[1].metric("GitHub deployment check", "Unavailable")
    health_cols[1].caption("Could not check GitHub; deployment status is unconfirmed.")

if res is not None and not res.empty:
    scan_time_text = st.session_state.get("scan_time", "Unavailable")
    health_cols[2].metric("Last successful scan", scan_time_text)
    frame_map = st.session_state.get("frames", {})
    latest_dates = [pd.Timestamp(frame.index.max()) for frame in frame_map.values() if frame is not None and not frame.empty]
    if latest_dates:
        latest_candle = max(latest_dates)
        st.caption(f"Latest price candle in scan: {latest_candle.strftime('%d %b %Y')} | Source: Yahoo Finance daily candles (not live exchange data).")
    else:
        st.caption("Price-candle date unavailable.")
elif res is None:
    health_cols[2].metric("Last successful scan", "Not run yet")
else:
    health_cols[2].metric("Last successful scan", "No usable data")

# Market indices remain visible even before the stock universe scan completes.
st.subheader("Nifty & market indices")
index_snapshot = get_live_index_snapshot()
index_cols = st.columns(4)
for index_col, (_, index_row) in zip(index_cols, index_snapshot.iterrows()):
    if pd.notna(index_row["Price"]):
        delta_text = f"{index_row['Change']:+,.2f} ({index_row['Change %']:+.2f}%)" if pd.notna(index_row["Change %"]) else None
        index_col.metric(index_row["Index"], f"{index_row['Price']:,.2f}", delta=delta_text)
        index_col.caption(f"{index_row['Quote type']} · {index_row['Timestamp']}")
    else:
        index_col.metric(index_row["Index"], "Unavailable")
        index_col.caption("Quote could not be retrieved")
st.caption("Source: Yahoo Finance. Intraday quotes may be delayed or unavailable; this is not an exchange-guaranteed live feed. Use your broker's live quote before trading.")

# Main navigation keeps the phone interface focused and reduces long-page scrolling.
main_tabs = st.tabs(["Overview", "Stock picks", "Trade setup", "Paper trading", "Fundamentals", "AI research", "Backtesting", "Analyse any stock"])

if res is not None:
    if res.empty:
        with main_tabs[0]:
            st.warning("No usable price history returned. Check tickers or retry later.")
    else:
        with main_tabs[0]:
            st.caption(f"Last scan: {st.session_state.get('scan_time','')} | Price feed: Yahoo Finance daily candles; not live exchange data.")
            st.subheader("Market pulse")
            pulse_cols = st.columns(4)
            pulse_cols[0].metric("Market trend", st.session_state.get("market_regime", "Unavailable"))
            pulse_cols[1].metric("Benchmark 1M", f"{st.session_state.get('benchmark_1m', np.nan):+.1f}%" if pd.notna(st.session_state.get("benchmark_1m", np.nan)) else "—")
            pulse_cols[2].metric("Benchmark 3M", f"{st.session_state.get('benchmark_3m', np.nan):+.1f}%" if pd.notna(st.session_state.get("benchmark_3m", np.nan)) else "—")
            pulse_cols[3].metric("Stocks above 200 DMA", f"{(res['Above 200 DMA'].mean()*100):.0f}%")

            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Stocks analysed", len(res))
            c2.metric("Trading setups ≥ threshold", int(((res["Score"] >= min_score) & res["Above 50 DMA"] & res["Above 200 DMA"]).sum()))
            c3.metric("BUY CANDIDATE signals", int((res["Signal"] == "BUY CANDIDATE").sum()))
            c4.metric("Median technical score", f"{res['Score'].median():.0f}/100")

            left, right = st.columns([1.15, 0.85])
            with left:
                st.markdown("#### Best 5 trading candidates")
                trade_candidates = res[(res["Above 50 DMA"]) & (res["Above 200 DMA"])].sort_values(["Trading score", "Opportunity score"], ascending=False).head(5)
                if trade_candidates.empty:
                    st.info("No stocks currently meet the trend filter.")
                else:
                    st.dataframe(trade_candidates[["Ticker", "Signal", "Trading score", "Score", "3M return %", "RSI", "Price (₹)", "Day high (₹)", "Day low (₹)", "52W high (₹)", "52W low (₹)"]], use_container_width=True, hide_index=True)
                st.caption("Ranked by technical setup strength; research and verify live prices before acting.")
            with right:
                st.markdown("#### Best 5 long-term research ideas")
                if res["Investing score"].notna().any():
                    long_candidates = res[res["Investing score"].notna() & (res["Screener coverage %"] >= 40)].sort_values(["Investing score", "Screener coverage %"], ascending=False).head(5)
                else:
                    long_candidates = res[(res["Fundamental coverage"] >= 60) & res["Fundamental score"].notna()].sort_values(["Fundamental score", "Fundamental coverage", "Opportunity score"], ascending=False).head(5)
                if long_candidates.empty:
                    st.info("Insufficient fundamental data for long-term ranking. This is not a substitute for filing-based research.")
                else:
                    st.dataframe(long_candidates[[c for c in ["Ticker", "Investing score", "Screener coverage %", "Fundamental score", "Fundamental coverage", "ROE %", "Revenue growth %", "Forward P/E"] if c in long_candidates.columns]], use_container_width=True, hide_index=True)
                st.caption("Fundamentals are indicative Yahoo Finance snapshots; verify reporting periods, consolidated figures and ratios against company filings.")

            st.markdown("#### Sector strength")
            sector_data = res[res["Sector"].notna() & ~res["Sector"].isin(["—", "Unavailable", "Not fetched"])].groupby("Sector").agg(
                Stocks=("Ticker", "count"), Median_3M_Return=("3M return %", "median"), Median_Score=("Score", "median")
            ).sort_values("Median_3M_Return", ascending=False).head(8)
            if sector_data.empty:
                st.info("Sector coverage is not available for this scan.")
            else:
                sector_data = sector_data.rename(columns={"Median_3M_Return": "Median 3M return %", "Median_Score": "Median technical score"})
                st.dataframe(sector_data.reset_index(), use_container_width=True, hide_index=True)

            st.markdown("#### Paper portfolio risk snapshot")
            paper_positions_overview = {}
            for paper_trade in st.session_state.get("paper_trades", []):
                ticker = paper_trade["Ticker"]
                pos = paper_positions_overview.setdefault(ticker, {"qty": 0, "cost": 0.0})
                if paper_trade["Side"] == "BUY":
                    pos["qty"] += paper_trade["Quantity"]
                    pos["cost"] += paper_trade["Quantity"] * paper_trade["Price"] + paper_trade.get("Fees", 0.0)
                else:
                    sold_qty = paper_trade["Quantity"]
                    avg_cost = paper_trade.get("Average cost", 0.0)
                    pos["qty"] -= sold_qty
                    pos["cost"] -= sold_qty * avg_cost
            paper_positions_overview = {k: v for k, v in paper_positions_overview.items() if v["qty"] > 0}
            paper_value = sum(v["qty"] * float(res.loc[res["Ticker"] == k, "Price (₹)"].iloc[0]) for k, v in paper_positions_overview.items() if (res["Ticker"] == k).any())
            paper_cost = sum(v["cost"] for v in paper_positions_overview.values())
            paper_risk_cols = st.columns(3)
            paper_risk_cols[0].metric("Open paper positions", len(paper_positions_overview))
            paper_risk_cols[1].metric("Paper exposure", f"₹{paper_value:,.0f}")
            paper_risk_cols[2].metric("Unrealised P&L", f"₹{paper_value-paper_cost:,.0f}" if paper_positions_overview else "₹0")
            st.caption("Risk snapshot covers this browser session's virtual paper portfolio only; it is not connected to your Zerodha holdings.")

            st.subheader("Median score by universe")
            st.caption("Median of the current Score column (technical score), calculated separately for each segment. This is not the combined Opportunity score.")
            median_segments = ["Nifty 100", "Nifty Midcap 101–250", "Nifty 251–500"]
            if use_custom:
                median_segments = ["Custom list"]
            median_cols = st.columns(len(median_segments))
            for median_col, segment in zip(median_cols, median_segments):
                segment_scores = res.loc[res["Universe segment"] == segment, "Score"].dropna()
                if segment_scores.empty:
                    median_col.metric(f"{segment} median", "—")
                    median_col.caption("No usable scores")
                else:
                    median_col.metric(f"{segment} median", f"{segment_scores.median():.0f}/100")
                    median_col.caption(f"{len(segment_scores)} stocks analysed")


        with main_tabs[1]:
            st.subheader("Selected trading idea — Buy / Sell / Stop-loss")
            st.caption("Select any stock from the current scan to see its trade plan in one place and prefill it in Paper trading.")
            idea_options = res["Ticker"].dropna().astype(str).tolist()
            default_idea = st.session_state.get("selected_trading_idea", idea_options[0] if idea_options else None)
            idea_index = idea_options.index(default_idea) if default_idea in idea_options else 0
            selected_idea = st.selectbox("Select stock for trade plan", idea_options, index=idea_index, key="selected_trading_idea")
            idea_row = res.loc[res["Ticker"] == selected_idea].iloc[0]
            buy_low = idea_row.get("Buy zone low (₹)", np.nan)
            buy_high = idea_row.get("Buy zone high (₹)", np.nan)
            stop_price = idea_row.get("Stop-loss (₹)", np.nan)
            target_one = idea_row.get("Sell / Target 1 (₹)", np.nan)
            target_two = idea_row.get("Target 2 (₹)", np.nan)
            plan_buy, plan_sell, plan_stop = st.tabs(["BUY / Entry", "SELL / Targets", "STOP-LOSS & Paper trade"])
            with plan_buy:
                buy_cols = st.columns(3)
                buy_cols[0].metric("Buy zone — Low", f"₹{buy_low:,.2f}" if pd.notna(buy_low) else "Wait")
                buy_cols[1].metric("Buy zone — High", f"₹{buy_high:,.2f}" if pd.notna(buy_high) else "—")
                buy_cols[2].metric("Latest scan price", f"₹{idea_row['Price (₹)']:,.2f}" if pd.notna(idea_row.get("Price (₹)", np.nan)) else "—")
                st.write(f"**Setup:** {idea_row.get('Strategy', 'No valid setup')} · **Instruction:** {idea_row.get('Trade instruction', 'Wait')}")
            with plan_sell:
                sell_cols = st.columns(2)
                sell_cols[0].metric("Sell target 1", f"₹{target_one:,.2f}" if pd.notna(target_one) else "—")
                sell_cols[1].metric("Sell target 2", f"₹{target_two:,.2f}" if pd.notna(target_two) else "—")
                st.caption("Targets are indicative strategy levels, not guaranteed exit prices. Consider partial profit booking and reassess the setup.")
            with plan_stop:
                stop_cols = st.columns(3)
                stop_cols[0].metric("Stop-loss", f"₹{stop_price:,.2f}" if pd.notna(stop_price) else "Unavailable")
                planned_entry = (buy_low + buy_high) / 2 if pd.notna(buy_low) and pd.notna(buy_high) else np.nan
                stop_cols[1].metric("Planned entry", f"₹{planned_entry:,.2f}" if pd.notna(planned_entry) else "Wait")
                risk_per_share = planned_entry - stop_price if pd.notna(planned_entry) and pd.notna(stop_price) else np.nan
                stop_cols[2].metric("Risk / share", f"₹{risk_per_share:,.2f}" if pd.notna(risk_per_share) and risk_per_share > 0 else "—")
                if st.button("Prepare this stock in Paper trading", key="prepare_idea_paper_trade", type="primary", use_container_width=True):
                    st.session_state["paper_ticker"] = selected_idea
                    st.session_state["paper_side"] = "BUY"
                    st.success(f"{selected_idea} selected for a BUY order. Open the Paper trading tab to enter quantity and place the virtual order.")
                st.caption("Preparing a paper order does not execute it. Confirm quantity and submit it in the Paper trading tab.")
            st.caption("All levels are based on daily-chart data from Yahoo Finance and may be delayed. Verify the live quote before any real trade.")

            st.markdown("---")
            st.subheader("Top 20 opportunities")
            st.caption("Ranked using 65% technical score and 35% fundamental score when fundamental coverage is at least 60%; otherwise technical score is discounted. Fundamentals are indicative Yahoo Finance fields, not audited filings.")
            top20_cols = ["Ticker", "Signal", "Strategy", "Trade instruction", "Buy zone low (₹)", "Buy zone high (₹)",
                          "Stop-loss (₹)", "Sell / Target 1 (₹)", "Target 2 (₹)", "Opportunity score", "Score",
                          "Price (₹)", "Day high (₹)", "Day low (₹)", "52W high (₹)", "52W low (₹)", "3M return %", "RSI", "Above 200 DMA"]
            render_stock_cards(res, limit=20)

            st.subheader("Top 10 by market-cap segment")
            st.caption("Each segment is ranked separately by opportunity score. These are screening candidates, not guaranteed buy calls. Custom lists are shown separately.")
            recommendation_cols = ["Ticker", "Signal", "Strategy", "Trade instruction", "Buy zone low (₹)", "Buy zone high (₹)",
                                   "Stop-loss (₹)", "Sell / Target 1 (₹)", "Target 2 (₹)", "Trading score",
                                   "Opportunity score", "Price (₹)", "Day high (₹)", "Day low (₹)", "52W high (₹)", "52W low (₹)", "3M return %", "RSI", "Above 200 DMA"]
            segments = ["Nifty 100", "Nifty Midcap 101–250", "Nifty 251–500"]
            if use_custom:
                segments = ["Custom list"]
            for segment in segments:
                segment_rows = res[res["Universe segment"] == segment].sort_values("Opportunity score", ascending=False).head(10)
                st.markdown(f"**{segment} — Top {len(segment_rows)}**")
                if segment_rows.empty:
                    st.info(f"No usable scanned candidates in {segment}. Check the universe download and price history.")
                else:
                    render_stock_cards(segment_rows, limit=10)
            st.subheader("Trading watchlist")
            view = res[res["Score"] >= min_score].copy()
            st.dataframe(view.drop(columns=["ATR", "SMA20", "SMA50", "SMA200", "10D low"], errors="ignore"), use_container_width=True, hide_index=True)
            st.download_button("Download scan CSV", res.to_csv(index=False), "ai_india_scan.csv", "text/csv")


        with main_tabs[2]:
            st.subheader("Trade planner")
            choices = res["Ticker"].tolist()
            selected = st.selectbox("Choose a stock", choices)
            row = res[res["Ticker"] == selected].iloc[0]
            strategy = row.get("Strategy", "No valid setup")
            buy_low, buy_high = row.get("Buy zone low (₹)", np.nan), row.get("Buy zone high (₹)", np.nan)
            stop = row.get("Stop-loss (₹)", np.nan)
            target1, target2 = row.get("Sell / Target 1 (₹)", np.nan), row.get("Target 2 (₹)", np.nan)
            st.markdown(f"**Strategy:** {strategy}  ·  **Instruction:** {row.get('Trade instruction', 'Wait')}")
            a,b,c,d = st.columns(4)
            a.metric("Buy zone", f"₹{buy_low:,.2f}–₹{buy_high:,.2f}" if pd.notna(buy_low) else "Wait")
            b.metric("Stop-loss", f"₹{stop:,.2f}" if pd.notna(stop) else "—")
            c.metric("Sell / Target 1", f"₹{target1:,.2f}" if pd.notna(target1) else "—")
            d.metric("Target 2", f"₹{target2:,.2f}" if pd.notna(target2) else "—")
            exposure = 0.0
            if pd.notna(buy_low) and pd.notna(buy_high) and pd.notna(stop):
                planned_entry = (buy_low + buy_high) / 2
                risk_per_share = planned_entry - stop
                risk_rupees = capital * risk_pct / 100
                qty = max(0, int(risk_rupees // risk_per_share)) if risk_per_share > 0 else 0
                exposure = qty * planned_entry
                st.write(f"**Position size:** {qty:,} shares | **Estimated exposure:** ₹{exposure:,.0f} | **Planned risk:** ₹{qty*risk_per_share:,.0f}")
                if exposure > capital:
                    st.warning("Position exceeds the entered capital. Reduce quantity; this calculator does not assume leverage.")
            else:
                st.info("No valid entry plan under the trend/RSI rules. Keep this stock on watch rather than forcing a trade.")
            if row["Score"] < min_score or not row["Above 50 DMA"]:
                st.warning("This is a calculation example, not a qualifying setup under your current score/trend filters.")
            st.info("Levels are daily-chart strategy estimates using ATR and recent swing lows—not guaranteed fills or personalised advice. Recheck the live quote, support/resistance, liquidity, results/news and gap risk. A stop can execute below its level.")

            st.subheader("Price and moving averages")
            f = st.session_state.frames.get(selected)
            if f is not None:
                chart = f[["Close"]].copy()
                chart["20 DMA"] = chart["Close"].rolling(20).mean()
                chart["50 DMA"] = chart["Close"].rolling(50).mean()
                chart["200 DMA"] = chart["Close"].rolling(200).mean()
                st.line_chart(chart.tail(180), use_container_width=True)


else:
    with main_tabs[0]:
        st.info("Run a scan to populate your overview, stock picks and trade setup.")

with main_tabs[3]:
    st.divider()
    st.subheader("Paper trading")
    st.caption("Virtual trading only. With Supabase configured, your account and ledger persist across restarts; otherwise this is temporary session-only storage.")

    if paper_account is not None:
        st.session_state.paper_initial_capital = float(paper_account["initial_capital"])
        st.session_state.paper_cash = float(paper_account["cash"])
        st.session_state.paper_realised_pnl = float(paper_account["realised_pnl"])
        st.session_state.paper_trades = [{
            "Time": trade["executed_at"], "Ticker": trade["ticker"], "Side": trade["side"],
            "Quantity": int(trade["quantity"]), "Price": float(trade["price"]),
            "Fees": float(trade["fees"]), "Average cost": float(trade["average_cost"]),
            "Stop loss (₹)": float(trade["stop_loss"]) if trade.get("stop_loss") is not None else np.nan
        } for trade in paper_ledger]
    else:
        if "paper_initial_capital" not in st.session_state:
            st.session_state.paper_initial_capital = 1000000.0
        if "paper_cash" not in st.session_state:
            st.session_state.paper_cash = float(st.session_state.paper_initial_capital)
        if "paper_trades" not in st.session_state:
            st.session_state.paper_trades = []
        if "paper_realised_pnl" not in st.session_state:
            st.session_state.paper_realised_pnl = 0.0

    with st.expander("Paper account settings", expanded=False):
        new_capital = st.number_input("Starting virtual capital (₹)", min_value=10000, max_value=100000000,
                                      value=int(st.session_state.paper_initial_capital), step=50000, key="paper_capital_input")
        if st.button("Apply new capital / reset paper account"):
            if supabase is not None:
                supabase.table("paper_trades").delete().eq("user_id", paper_user_id).execute()
                supabase.table("paper_accounts").update({
                    "initial_capital": float(new_capital), "cash": float(new_capital), "realised_pnl": 0.0
                }).eq("user_id", paper_user_id).execute()
            else:
                st.session_state.paper_trades = []
                st.session_state.paper_cash = float(new_capital)
                st.session_state.paper_realised_pnl = 0.0
            st.success("Saved paper account reset with the selected virtual capital.")
            st.rerun()

    paper_prices = {}
    if res is not None and not res.empty:
        paper_prices = dict(zip(res["Ticker"], res["Price (₹)"]))

    paper_positions = {}
    for trade in st.session_state.paper_trades:
        ticker = trade["Ticker"]
        pos = paper_positions.setdefault(ticker, {"qty": 0, "cost": 0.0})
        if trade["Side"] == "BUY":
            pos["qty"] += trade["Quantity"]
            pos["cost"] += trade["Quantity"] * trade["Price"] + trade["Fees"]
        else:
            pos["qty"] -= trade["Quantity"]
            pos["cost"] -= trade["Quantity"] * trade["Average cost"]
    paper_positions = {k: v for k, v in paper_positions.items() if v["qty"] > 0}

    # Simulate stop-loss exits when a refreshed scan observes the market price at/below the saved trigger.
    stop_events = []
    for ticker, pos in list(paper_positions.items()):
        ticker_buys = [t for t in st.session_state.paper_trades
                       if t.get("Ticker") == ticker and t.get("Side") == "BUY"
                       and pd.notna(t.get("Stop loss (₹)", np.nan))]
        if not ticker_buys:
            continue
        trigger_price = float(ticker_buys[-1]["Stop loss (₹)"])
        observed_price = float(paper_prices.get(ticker, np.nan))
        if pd.notna(observed_price) and observed_price > 0 and observed_price <= trigger_price:
            qty_to_sell = int(pos["qty"])
            avg_cost = pos["cost"] / pos["qty"]
            fees = qty_to_sell * observed_price * 0.0005
            proceeds = qty_to_sell * observed_price - fees
            realised = proceeds - avg_cost * qty_to_sell
            if supabase is not None:
                supabase.table("paper_trades").insert({
                    "user_id": paper_user_id, "ticker": ticker, "side": "SELL",
                    "quantity": qty_to_sell, "price": observed_price, "fees": fees,
                    "average_cost": avg_cost
                }).execute()
                supabase.table("paper_accounts").update({
                    "cash": st.session_state.paper_cash + proceeds,
                    "realised_pnl": st.session_state.paper_realised_pnl + realised
                }).eq("user_id", paper_user_id).execute()
                st.session_state.paper_cash += proceeds
                st.session_state.paper_realised_pnl += realised
            else:
                st.session_state.paper_cash += proceeds
                st.session_state.paper_realised_pnl += realised
                st.session_state.paper_trades.append({
                    "Time": pd.Timestamp.now(tz="Asia/Kolkata").strftime("%Y-%m-%d %H:%M:%S %Z"),
                    "Ticker": ticker, "Side": "SELL", "Quantity": qty_to_sell,
                    "Price": observed_price, "Fees": fees, "Average cost": avg_cost
                })
            stop_events.append(f"{ticker}: stop-loss ₹{trigger_price:,.2f} triggered; virtual SELL {qty_to_sell} at observed ₹{observed_price:,.2f}.")
    for event in stop_events:
        st.warning("Automatic paper stop-loss: " + event)
    if stop_events and supabase is not None:
        refreshed_ledger = supabase.table("paper_trades").select("*").eq("user_id", paper_user_id).order("id").execute().data
        st.session_state.paper_trades = [{
            "Time": trade["executed_at"], "Ticker": trade["ticker"], "Side": trade["side"],
            "Quantity": int(trade["quantity"]), "Price": float(trade["price"]),
            "Fees": float(trade["fees"]), "Average cost": float(trade["average_cost"]),
            "Stop loss (₹)": float(trade["stop_loss"]) if trade.get("stop_loss") is not None else np.nan
        } for trade in refreshed_ledger]
    if stop_events:
        st.rerun()

    paper_open_rows = []
    market_value = 0.0
    for ticker, pos in paper_positions.items():
        qty = pos["qty"]
        avg_cost = pos["cost"] / qty if qty else 0.0
        ltp = float(paper_prices.get(ticker, avg_cost))
        value = qty * ltp
        pnl = value - pos["cost"]
        market_value += value
        paper_open_rows.append({"Ticker": ticker, "Quantity": qty, "Average cost (₹)": round(avg_cost, 2),
                                "Latest scan price (₹)": round(ltp, 2), "Market value (₹)": round(value, 2),
                                "Unrealised P&L (₹)": round(pnl, 2)})
    unrealised_pnl = sum(x["Unrealised P&L (₹)"] for x in paper_open_rows)
    equity = float(st.session_state.paper_cash) + market_value
    total_pnl = equity - float(st.session_state.paper_initial_capital)
    p1,p2,p3,p4 = st.columns(4)
    p1.metric("Virtual account value", f"₹{equity:,.2f}")
    p2.metric("Available cash", f"₹{st.session_state.paper_cash:,.2f}")
    p3.metric("Realised P&L", f"₹{st.session_state.paper_realised_pnl:,.2f}")
    p4.metric("Unrealised P&L", f"₹{unrealised_pnl:,.2f}")
    st.metric("Total paper P&L", f"₹{total_pnl:,.2f}", delta=f"{total_pnl / st.session_state.paper_initial_capital * 100:.2f}%")
    st.caption("Indicative simulated costs: 0.05% of trade value on each buy/sell. Taxes, actual brokerage, spread, slippage, circuit limits and execution queues are not fully modelled.")

    if res is not None and not res.empty:
        st.markdown("**Place a virtual order**")
        order_col1, order_col2 = st.columns(2)
        paper_ticker = order_col1.selectbox("Stock", res["Ticker"].tolist(), key="paper_ticker")
        paper_side = order_col2.selectbox("Side", ["BUY", "SELL"], key="paper_side")
        reference_price = float(paper_prices.get(paper_ticker, 0) or 0)
        order_type = st.radio("Order type", ["Market", "Limit"], horizontal=True, key="paper_order_type",
                              help="Market fills at the latest observed scan price. Limit fills only when that price meets your limit.")
        paper_qty = st.number_input("Quantity", min_value=1, max_value=1000000, value=1, step=1, key="paper_qty")
        limit_price = None
        if order_type == "Limit":
            limit_price = st.number_input("Limit price (₹)", min_value=0.01,
                                           value=max(reference_price, 0.01), step=0.05, format="%.2f",
                                           key="paper_limit_price",
                                           help="BUY fills only at or below this price; SELL fills only at or above it.")
        st.metric("Latest observed price", f"₹{reference_price:,.2f}" if reference_price > 0 else "Unavailable")
        stop_loss_price = None
        if paper_side == "BUY":
            stop_default = float(res.loc[res["Ticker"] == paper_ticker, "Stop-loss (₹)"].iloc[0]) if "Stop-loss (₹)" in res.columns and pd.notna(res.loc[res["Ticker"] == paper_ticker, "Stop-loss (₹)"].iloc[0]) else 0.01
            stop_loss_price = st.number_input("Stop-loss trigger price (₹)", min_value=0.01,
                                              value=max(stop_default, 0.01), step=0.05, format="%.2f",
                                              key="paper_stop_loss_price",
                                              help="For a BUY holding, the paper position will be sold when the latest observed scan price is at or below this level.")
            st.caption("Stop-loss is checked when the app refreshes/scans; it is not a continuous or broker-connected trigger.")
        submitted = st.button("Place virtual order", type="primary", use_container_width=True, key="submit_paper_order")
        if submitted:
            if reference_price <= 0:
                st.error("No valid observed market price is available. Refresh the scan before placing an order.")
                st.stop()
            if order_type == "Market":
                execution_price = reference_price
            elif paper_side == "BUY" and reference_price <= float(limit_price):
                execution_price = reference_price
            elif paper_side == "SELL" and reference_price >= float(limit_price):
                execution_price = reference_price
            else:
                st.info(f"Limit order not filled. Latest observed price ₹{reference_price:,.2f} does not meet your {paper_side} limit of ₹{float(limit_price):,.2f}. No trade or cash movement was recorded.")
                st.stop()
            trade_value = int(paper_qty) * float(execution_price)
            fees = trade_value * 0.0005
            if paper_side == "BUY" and (stop_loss_price is None or stop_loss_price >= execution_price):
                st.error("For a BUY order, stop-loss must be below the actual simulated execution price.")
            elif paper_side == "BUY":
                total_cost = trade_value + fees
                if total_cost > st.session_state.paper_cash:
                    st.error("Insufficient virtual cash for this order.")
                else:
                    if supabase is not None:
                        try:
                            supabase.table("paper_trades").insert({
                                "user_id": paper_user_id, "ticker": paper_ticker, "side": "BUY",
                                "quantity": int(paper_qty), "price": float(execution_price), "fees": fees,
                                "average_cost": 0.0, "stop_loss": float(stop_loss_price)
                            }).execute()
                        except Exception as order_error:
                            error_text = str(order_error)
                            if "stop_loss" in error_text.lower() and ("column" in error_text.lower() or "schema cache" in error_text.lower()):
                                st.error("Supabase database is missing the paper-trading stop_loss column. No order was saved and no cash was deducted. The database migration must be applied before BUY orders with stop-loss can be saved.")
                                st.code("ALTER TABLE public.paper_trades ADD COLUMN IF NOT EXISTS stop_loss numeric(14,2);")
                            else:
                                st.error("Supabase rejected the paper BUY. No cash was deducted. Database response:")
                                st.code(error_text[:1200])
                            st.stop()
                        supabase.table("paper_accounts").update({"cash": st.session_state.paper_cash - total_cost}).eq("user_id", paper_user_id).execute()
                    else:
                        st.session_state.paper_cash -= total_cost
                        st.session_state.paper_trades.append({"Time": pd.Timestamp.now(tz="Asia/Kolkata").strftime("%Y-%m-%d %H:%M:%S %Z"),
                            "Ticker": paper_ticker, "Side": "BUY", "Quantity": int(paper_qty), "Price": float(execution_price),
                            "Fees": fees, "Average cost": 0.0, "Stop loss (₹)": float(stop_loss_price)})
                    st.success(f"Paper BUY saved: {paper_qty} {paper_ticker} at ₹{execution_price:,.2f}; stop-loss ₹{stop_loss_price:,.2f}.")
                    st.rerun()
            else:
                held = paper_positions.get(paper_ticker, {}).get("qty", 0)
                if int(paper_qty) > held:
                    st.error(f"Cannot sell {paper_qty}; current paper holding is {held} shares.")
                else:
                    avg_cost = paper_positions[paper_ticker]["cost"] / held
                    proceeds = trade_value - fees
                    realised = proceeds - avg_cost * int(paper_qty)
                    if supabase is not None:
                        supabase.table("paper_trades").insert({
                            "user_id": paper_user_id, "ticker": paper_ticker, "side": "SELL",
                            "quantity": int(paper_qty), "price": float(execution_price), "fees": fees, "average_cost": avg_cost
                        }).execute()
                        supabase.table("paper_accounts").update({
                            "cash": st.session_state.paper_cash + proceeds,
                            "realised_pnl": st.session_state.paper_realised_pnl + realised
                        }).eq("user_id", paper_user_id).execute()
                    else:
                        st.session_state.paper_cash += proceeds
                        st.session_state.paper_realised_pnl += realised
                        st.session_state.paper_trades.append({"Time": pd.Timestamp.now(tz="Asia/Kolkata").strftime("%Y-%m-%d %H:%M:%S %Z"),
                            "Ticker": paper_ticker, "Side": "SELL", "Quantity": int(paper_qty), "Price": float(execution_price),
                            "Fees": fees, "Average cost": avg_cost})
                    st.success(f"Paper SELL saved: {paper_qty} {paper_ticker} at ₹{execution_price:,.2f}. Realised P&L: ₹{realised:,.2f}.")
                    st.rerun()
    else:
        st.info("Run a stock scan first to load reference prices for paper orders.")

    st.markdown("**Open paper positions**")
    if paper_open_rows:
        st.caption("Expand a stock to see its BUY, SELL, stop-loss and position details. Use Clear position to close the full virtual holding at the latest observed scan price.")
        for position in paper_open_rows:
            ticker = position["Ticker"]
            pos_cols = st.columns([3, 2, 2])
            pos_cols[0].markdown(f"**{ticker}**")
            pos_cols[0].caption(f"{position['Quantity']} shares · Avg ₹{position['Average cost (₹)']:,.2f}")
            pos_cols[1].metric("Unrealised P&L", f"₹{position['Unrealised P&L (₹)']:,.2f}")
            if pos_cols[2].button("Clear position", key=f"clear_paper_{ticker}", type="secondary", use_container_width=True):
                held_qty = int(position["Quantity"])
                exit_price = float(paper_prices.get(ticker, position["Average cost (₹)"]))
                avg_cost = float(position["Average cost (₹)"])
                fees = held_qty * exit_price * 0.0005
                proceeds = held_qty * exit_price - fees
                realised = proceeds - avg_cost * held_qty
                if supabase is not None:
                    supabase.table("paper_trades").insert({
                        "user_id": paper_user_id, "ticker": ticker, "side": "SELL",
                        "quantity": held_qty, "price": exit_price, "fees": fees,
                        "average_cost": avg_cost
                    }).execute()
                    supabase.table("paper_accounts").update({
                        "cash": st.session_state.paper_cash + proceeds,
                        "realised_pnl": st.session_state.paper_realised_pnl + realised
                    }).eq("user_id", paper_user_id).execute()
                else:
                    st.session_state.paper_cash += proceeds
                    st.session_state.paper_realised_pnl += realised
                    st.session_state.paper_trades.append({
                        "Time": pd.Timestamp.now(tz="Asia/Kolkata").strftime("%Y-%m-%d %H:%M:%S %Z"),
                        "Ticker": ticker, "Side": "SELL", "Quantity": held_qty,
                        "Price": exit_price, "Fees": fees, "Average cost": avg_cost
                    })
                st.success(f"Closed {ticker}: virtual SELL {held_qty} at ₹{exit_price:,.2f}. Realised P&L ₹{realised:,.2f}.")
                st.rerun()
            with st.expander(f"Open {ticker} — trading controls", expanded=False):
                position_tabs = st.tabs(["POSITION", "BUY", "SELL", "STOP-LOSS"])
                with position_tabs[0]:
                    detail_cols = st.columns(3)
                    detail_cols[0].metric("Quantity", f"{position['Quantity']}")
                    detail_cols[1].metric("Average cost", f"₹{position['Average cost (₹)']:,.2f}")
                    detail_cols[2].metric("Latest observed price", f"₹{position['Latest scan price (₹)']:,.2f}")
                    st.metric("Market value", f"₹{position['Market value (₹)']:,.2f}",
                              delta=f"₹{position['Unrealised P&L (₹)']:,.2f} unrealised")
                with position_tabs[1]:
                    st.caption(f"Add to your {ticker} holding. You can buy any quantity; the existing position remains open.")
                    st.metric("Latest observed price", f"₹{position['Latest scan price (₹)']:,.2f}")
                    with st.form(f"position_buy_form_{ticker}"):
                        buy_qty = st.number_input("Buy quantity", min_value=1, max_value=1000000, value=1, step=1, key=f"position_buy_qty_{ticker}")
                        buy_type = st.radio("Buy order type", ["Market", "Limit"], horizontal=True, key=f"position_buy_type_{ticker}")
                        buy_limit = None
                        if buy_type == "Limit":
                            buy_limit = st.number_input("Buy limit price (₹)", min_value=0.01, value=max(float(position["Latest scan price (₹)"]), 0.01), step=0.05, key=f"position_buy_limit_{ticker}")
                        buy_stop = st.number_input("Stop-loss trigger (₹)", min_value=0.01,
                                                   value=max(float(position["Average cost (₹)"]) * 0.95, 0.01), step=0.05,
                                                   key=f"position_buy_stop_{ticker}")
                        buy_submit = st.form_submit_button(f"Buy {ticker}", type="primary", use_container_width=True)
                    if buy_submit:
                        observed = float(paper_prices.get(ticker, 0) or 0)
                        fill = observed if buy_type == "Market" else (observed if observed > 0 and observed <= float(buy_limit) else None)
                        if fill is None or fill <= 0:
                            st.warning(f"Limit BUY not filled. Latest observed price ₹{observed:,.2f} is above your limit ₹{float(buy_limit):,.2f}. No trade or cash movement.")
                        elif float(buy_stop) >= fill:
                            st.error("Stop-loss must be below the simulated BUY execution price.")
                        else:
                            value = int(buy_qty) * fill
                            fees = value * 0.0005
                            total = value + fees
                            if total > float(st.session_state.paper_cash):
                                st.error("Insufficient virtual cash for this partial BUY.")
                            else:
                                try:
                                    if supabase is not None:
                                        supabase.table("paper_trades").insert({
                                            "user_id": paper_user_id, "ticker": ticker, "side": "BUY",
                                            "quantity": int(buy_qty), "price": fill, "fees": fees,
                                            "average_cost": 0.0, "stop_loss": float(buy_stop)
                                        }).execute()
                                        supabase.table("paper_accounts").update({
                                            "cash": float(st.session_state.paper_cash) - total
                                        }).eq("user_id", paper_user_id).execute()
                                    else:
                                        st.session_state.paper_trades.append({
                                            "Time": pd.Timestamp.now(tz="Asia/Kolkata").strftime("%Y-%m-%d %H:%M:%S %Z"),
                                            "Ticker": ticker, "Side": "BUY", "Quantity": int(buy_qty),
                                            "Price": fill, "Fees": fees, "Average cost": 0.0,
                                            "Stop loss (₹)": float(buy_stop)
                                        })
                                    st.success(f"Bought {int(buy_qty)} {ticker} at ₹{fill:,.2f}.")
                                    st.rerun()
                                except Exception as buy_error:
                                    st.error(f"Partial BUY was not completed: {str(buy_error)[:800]}")
                with position_tabs[2]:
                    st.caption("Sell part or all of this holding. The quantity cannot exceed your open shares.")
                    st.metric("Available quantity", f"{position['Quantity']} shares")
                    st.metric("Latest observed price", f"₹{position['Latest scan price (₹)']:,.2f}")
                    with st.form(f"position_sell_form_{ticker}"):
                        sell_qty = st.number_input("Sell quantity", min_value=1, max_value=int(position["Quantity"]),
                                                    value=1, step=1, key=f"position_sell_qty_{ticker}")
                        sell_type = st.radio("Sell order type", ["Market", "Limit"], horizontal=True, key=f"position_sell_type_{ticker}")
                        sell_limit = None
                        if sell_type == "Limit":
                            sell_limit = st.number_input("Sell limit price (₹)", min_value=0.01,
                                                         value=max(float(position["Latest scan price (₹)"]), 0.01),
                                                         step=0.05, key=f"position_sell_limit_{ticker}")
                        sell_submit = st.form_submit_button(f"Sell {ticker}", type="primary", use_container_width=True)
                    if sell_submit:
                        observed = float(paper_prices.get(ticker, 0) or 0)
                        fill = observed if sell_type == "Market" else (observed if observed > 0 and observed >= float(sell_limit) else None)
                        if fill is None or fill <= 0:
                            st.warning(f"Limit SELL not filled. Latest observed price ₹{observed:,.2f} is below your limit ₹{float(sell_limit):,.2f}. No trade or cash movement.")
                        else:
                            held_qty = int(position["Quantity"])
                            qty_to_sell = int(sell_qty)
                            avg_cost = float(position["Average cost (₹)"])
                            value = qty_to_sell * fill
                            fees = value * 0.0005
                            proceeds = value - fees
                            realised = proceeds - avg_cost * qty_to_sell
                            try:
                                if supabase is not None:
                                    supabase.table("paper_trades").insert({
                                        "user_id": paper_user_id, "ticker": ticker, "side": "SELL",
                                        "quantity": qty_to_sell, "price": fill, "fees": fees,
                                        "average_cost": avg_cost
                                    }).execute()
                                    supabase.table("paper_accounts").update({
                                        "cash": float(st.session_state.paper_cash) + proceeds,
                                        "realised_pnl": float(st.session_state.paper_realised_pnl) + realised
                                    }).eq("user_id", paper_user_id).execute()
                                else:
                                    st.session_state.paper_trades.append({
                                        "Time": pd.Timestamp.now(tz="Asia/Kolkata").strftime("%Y-%m-%d %H:%M:%S %Z"),
                                        "Ticker": ticker, "Side": "SELL", "Quantity": qty_to_sell,
                                        "Price": fill, "Fees": fees, "Average cost": avg_cost
                                    })
                                    st.session_state.paper_cash += proceeds
                                    st.session_state.paper_realised_pnl += realised
                                st.success(f"Sold {qty_to_sell} of {ticker} at ₹{fill:,.2f}. Realised P&L: ₹{realised:,.2f}.")
                                st.rerun()
                            except Exception as sell_error:
                                st.error(f"Partial SELL was not completed: {str(sell_error)[:800]}")
                with position_tabs[3]:
                    stop_values = [float(t.get("Stop loss (₹)")) for t in st.session_state.paper_trades
                                   if t.get("Ticker") == ticker and t.get("Side") == "BUY"
                                   and t.get("Stop loss (₹)") is not None and pd.notna(t.get("Stop loss (₹)"))]
                    if stop_values:
                        st.metric("Saved stop-loss trigger", f"₹{stop_values[-1]:,.2f}")
                    else:
                        st.info("No stop-loss is saved for this holding. The next BUY order can include one.")
                    st.caption("Stop-loss is simulated on refreshed scans; it is not a continuous broker/exchange trigger.")
    else:
        st.info("No open paper positions.")
    with st.expander("📜 View paper trading history", expanded=False):
        if st.session_state.paper_trades:
            history_df = pd.DataFrame(st.session_state.paper_trades)
            history_df["Time"] = pd.to_datetime(history_df["Time"], errors="coerce")
            history_df = history_df.sort_values("Time", ascending=False)

            filter_cols = st.columns(3)
            history_tickers = ["All stocks"] + sorted(history_df["Ticker"].dropna().unique().tolist())
            selected_history_ticker = filter_cols[0].selectbox("Filter by stock", history_tickers, key="paper_history_ticker")
            history_sides = ["All transactions", "BUY", "SELL"]
            selected_history_side = filter_cols[1].selectbox("Transaction type", history_sides, key="paper_history_side")
            history_dates = history_df["Time"].dropna()
            if not history_dates.empty:
                min_history_date = history_dates.min().date()
                max_history_date = history_dates.max().date()
                selected_history_dates = filter_cols[2].date_input(
                    "Date range", value=(min_history_date, max_history_date),
                    min_value=min_history_date, max_value=max_history_date,
                    key="paper_history_dates"
                )
            else:
                selected_history_dates = ()

            filtered_history = history_df.copy()
            if selected_history_ticker != "All stocks":
                filtered_history = filtered_history[filtered_history["Ticker"] == selected_history_ticker]
            if selected_history_side != "All transactions":
                filtered_history = filtered_history[filtered_history["Side"] == selected_history_side]
            if isinstance(selected_history_dates, (tuple, list)) and len(selected_history_dates) == 2:
                start_date, end_date = selected_history_dates
                filtered_history = filtered_history[
                    filtered_history["Time"].dt.date.between(start_date, end_date)
                ]

            display_history = filtered_history.copy()
            if not display_history.empty:
                display_history["Time"] = display_history["Time"].dt.strftime("%d %b %Y, %I:%M:%S %p")
                st.caption(f"Showing {len(display_history)} of {len(history_df)} transactions. Times are India Standard Time (IST).")
                st.dataframe(display_history, use_container_width=True, hide_index=True)
            else:
                st.info("No transactions match the selected filters.")
            st.download_button(
                "Download filtered history CSV",
                filtered_history.to_csv(index=False),
                "paper_trade_history.csv",
                "text/csv"
            )
        else:
            st.info("No paper trades placed yet. Your BUY and SELL transactions will appear here.")



with main_tabs[4]:
    st.subheader("Fundamentals workspace")
    st.markdown("Fundamental data is sourced from Yahoo Finance snapshots; verify key figures against official company filings.")
    st.divider()
    st.subheader("Manual fundamentals CSV")
    st.caption("Legacy template-based scoring is retained for compatibility.")
    fund_file = st.file_uploader("Upload template fundamentals CSV", type=["csv"], key="fund")
    if fund_file is not None:
        try:
            fund = pd.read_csv(fund_file)
            required = ["Ticker","SalesGrowthPct","ProfitGrowthPct","ROCEPct","ROEPct","DebtEquity","OCFPositive","ValuationAttractive"]
            missing = [x for x in required if x not in fund.columns]
            if missing:
                st.error("Missing columns: " + ", ".join(missing))
            else:
                st.dataframe(fund, use_container_width=True, hide_index=True)
        except Exception as exc:
            st.error(f"Could not read fundamentals CSV: {exc}")


with main_tabs[5]:
    st.subheader("AI research prompt")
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

    st.caption("Version 2.3 limitations: no broker login or real order placement; market data is Yahoo Finance via yfinance and may be delayed. Paper Market orders use the latest observed scan price; Limit orders fill only when that observed price meets the limit. Paper trading is virtual. Use official NSE/BSE filings and live Zerodha quotes before trading.")


with main_tabs[6]:
    st.subheader("Historical strategy backtest")
    st.caption("Daily-bar research simulation: signal at close, enter next session, fixed holding period, round-trip brokerage/fees and slippage assumptions. Results are not live performance.")
    hold_days = st.slider("Holding period (sessions)", 5, 60, 20, 5)
    fee_bps = st.number_input("Fees / taxes assumption per side (basis points)", min_value=0, max_value=100, value=10, step=1)
    slip_bps = st.number_input("Slippage assumption per side (basis points)", min_value=0, max_value=100, value=10, step=1)
    if st.button("Run backtest on current price history", key="run_backtest"):
        frames_for_test = st.session_state.get("frames", {})
        with st.spinner("Running historical simulation on available daily candles..."):
            bt_trades, bt_summary = backtest_daily_bars(frames_for_test, holding_days=hold_days, fee_bps=fee_bps, slippage_bps=slip_bps)
        if bt_trades.empty:
            st.warning("Not enough historical price data or no qualifying setups were found.")
        else:
            st.json(bt_summary)
            st.dataframe(bt_trades, use_container_width=True, hide_index=True)
            st.download_button("Download backtest trades", bt_trades.to_csv(index=False), "equity_desk_backtest.csv", "text/csv")
    st.info("This first backtest is a baseline only: long-only trend/momentum, fixed holding period, no point-in-time fundamentals, no portfolio-level capital allocation, and no survivorship-bias correction. Do not treat its results as a validated strategy.");


with main_tabs[7]:
    st.subheader("Analyse any NSE / BSE stock")
    st.caption("Enter a symbol even if it is outside the recommended universes. Analysis uses daily Yahoo Finance history and a cached Yahoo fundamentals snapshot; verify figures with exchange filings and live broker quotes.")
    # Searchable dropdown for the loaded NSE/BSE universe, with a manual-entry fallback.
    dropdown_symbols = sorted({str(t).upper() for t in symbols if isinstance(t, str) and t.strip()})
    dropdown_labels = ["Type a symbol not shown below"] + dropdown_symbols
    with st.form("single_stock_analysis_form"):
        selected_symbol = st.selectbox(
            "Choose a stock (search by typing)",
            dropdown_labels,
            help="The dropdown contains symbols loaded for the current scan. Choose the manual option for any other NSE/BSE-listed stock."
        )
        manual_entry = selected_symbol == "Type a symbol not shown below"
        input_col1, input_col2 = st.columns([2, 1])
        if manual_entry:
            manual_symbol = input_col1.text_input("Enter stock symbol", placeholder="e.g. RELIANCE, TCS, ZOMATO").strip().upper()
            exchange = input_col2.selectbox("Exchange", ["NSE", "BSE"])
        else:
            manual_symbol = selected_symbol.rsplit(".", 1)[0] if selected_symbol.endswith((".NS", ".BO")) else selected_symbol
            exchange = "BSE" if selected_symbol.endswith(".BO") else "NSE"
            input_col1.info(f"Selected: {manual_symbol} · {exchange}")
            input_col2.caption("Exchange detected from the selected symbol.")
        analyse_clicked = st.form_submit_button("Analyse stock", type="primary", use_container_width=True)
    if analyse_clicked:
        if not manual_symbol or not re.fullmatch(r"[A-Z0-9&.-]{1,30}", manual_symbol):
            st.error("Select a stock or enter a valid symbol without spaces.")
        else:
            manual_ticker = manual_symbol if manual_symbol.endswith((".NS", ".BO")) else manual_symbol + (".NS" if exchange == "NSE" else ".BO")
            with st.spinner(f"Fetching daily history and fundamentals for {manual_ticker}..."):
                try:
                    manual_raw = get_prices((manual_ticker, "^CRSLDX"), "2y")
                    manual_frame = get_frame(manual_raw, manual_ticker, 210)
                    manual_bench = get_frame(manual_raw, "^CRSLDX", 65)
                    if manual_bench is None:
                        manual_bench = get_frame(manual_raw, "^NSEI", 65)
                    if manual_frame is None:
                        st.error("Insufficient daily price history (at least 210 trading sessions required), or Yahoo Finance could not resolve this symbol. Check the symbol and exchange.")
                    else:
                        bench_close = manual_bench["Close"].dropna() if manual_bench is not None else pd.Series(dtype=float)
                        benchmark_return = float(bench_close.iloc[-1] / bench_close.iloc[-64] - 1) if len(bench_close) >= 64 else np.nan
                        manual_row = score_one(manual_ticker, manual_frame, benchmark_return)
                        if manual_row is None:
                            st.error("Could not calculate technical indicators for this symbol.")
                        else:
                            manual_snapshot = get_fundamental_snapshot(manual_ticker)
                            for key, value in manual_snapshot.items():
                                manual_row[key] = value
                            manual_df = pd.DataFrame([manual_row])
                            manual_df["Fundamental score"], manual_df["Fundamental coverage"] = zip(*manual_df.apply(score_fundamentals, axis=1))
                            manual_df = add_trade_levels(manual_df)
                            manual_df["Trading score"] = manual_df.apply(trading_score, axis=1)
                            technical = float(manual_df.iloc[0]["Score"])
                            fund_score = manual_df.iloc[0]["Fundamental score"]
                            fund_coverage = float(manual_df.iloc[0]["Fundamental coverage"])
                            signal = "BUY CANDIDATE" if technical >= 80 and bool(manual_row["Above 50 DMA"]) and bool(manual_row["Above 200 DMA"]) and 50 <= manual_row["RSI"] <= 70 and pd.notna(fund_score) and fund_coverage >= 60 and fund_score >= 65 else ("AVOID" if technical < 50 or not bool(manual_row["Above 200 DMA"]) else "WATCH")
                            manual_df["Signal"] = signal
                            st.session_state["manual_stock_analysis"] = {"ticker": manual_ticker, "data": manual_df, "snapshot": manual_snapshot, "date": pd.Timestamp.now(tz="Asia/Kolkata").strftime("%d %b %Y, %I:%M %p IST")}
                except Exception as exc:
                    st.error(f"Analysis failed: {exc}")
    saved_analysis = st.session_state.get("manual_stock_analysis")
    if saved_analysis:
        row = saved_analysis["data"].iloc[0]
        st.markdown(f"### {saved_analysis['ticker']} · {row['Signal']}")
        st.caption(f"Analysis refreshed: {saved_analysis['date']} | Daily candles; Yahoo Finance fundamentals snapshot.")
        metric_cols = st.columns(4)
        metric_cols[0].metric("Latest daily close", f"₹{row['Price (₹)']:,.2f}")
        metric_cols[1].metric("Technical score", f"{row['Score']:.0f}/100")
        metric_cols[2].metric("Fundamental score", f"{row['Fundamental score']:.0f}/100" if pd.notna(row['Fundamental score']) else "Unavailable")
        metric_cols[3].metric("Fundamental coverage", f"{row['Fundamental coverage']:.0f}%")
        st.markdown("#### Technical picture")
        tech_fields = ["Day high (₹)", "Day low (₹)", "52W high (₹)", "52W low (₹)", "3M return %", "6M return %", "RS vs benchmark %", "RSI", "Volume / 20D avg", "Above 50 DMA", "Above 200 DMA", "20D breakout", "MACD bullish", "ATR %"]
        st.dataframe(pd.DataFrame([{"Indicator": k, "Reading": row.get(k)} for k in tech_fields]), use_container_width=True, hide_index=True)
        st.markdown("#### Fundamentals & valuation")
        fund_fields = ["Sector", "ROE %", "Revenue growth %", "Earnings growth %", "Operating margin %", "Debt / equity", "Trailing P/E", "Forward P/E", "Price / book", "Market cap"]
        st.dataframe(pd.DataFrame([{"Metric": k, "Reading": row.get(k)} for k in fund_fields]), use_container_width=True, hide_index=True)
        st.markdown("#### Trading plan")
        st.write(f"**Strategy:** {row.get('Strategy')} · **Instruction:** {row.get('Trade instruction')}")
        plan_cols = st.columns(5)
        plan_cols[0].metric("Buy zone low", f"₹{row['Buy zone low (₹)']:,.2f}" if pd.notna(row["Buy zone low (₹)"]) else "Wait")
        plan_cols[1].metric("Buy zone high", f"₹{row['Buy zone high (₹)']:,.2f}" if pd.notna(row["Buy zone high (₹)"]) else "—")
        plan_cols[2].metric("Stop-loss", f"₹{row['Stop-loss (₹)']:,.2f}" if pd.notna(row["Stop-loss (₹)"]) else "—")
        plan_cols[3].metric("Target 1", f"₹{row['Sell / Target 1 (₹)']:,.2f}" if pd.notna(row["Sell / Target 1 (₹)"]) else "—")
        plan_cols[4].metric("Target 2", f"₹{row['Target 2 (₹)']:,.2f}" if pd.notna(row["Target 2 (₹)"]) else "—")
        risk_amount = capital * risk_pct / 100
        stop_price = row["Stop-loss (₹)"]
        buy_price = (row["Buy zone low (₹)"] + row["Buy zone high (₹)"]) / 2 if pd.notna(row["Buy zone low (₹)"]) and pd.notna(row["Buy zone high (₹)"]) else np.nan
        qty = int(risk_amount / (buy_price - stop_price)) if pd.notna(buy_price) and pd.notna(stop_price) and buy_price > stop_price else 0
        st.caption(f"Indicative position size: {qty} shares using the sidebar capital/risk setting (₹{risk_amount:,.0f} planned risk), before liquidity and gap-risk adjustments.")
        st.caption("Fundamental limitations: Yahoo fields may be missing, stale, revised or based on mixed reporting periods. A low coverage score means insufficient evidence, not poor business quality. No buy signal is generated from incomplete data.")
        st.dataframe(saved_analysis["data"][["Ticker", "Signal", "Strategy", "Trade instruction", "Trading score", "Opportunity score"] if "Opportunity score" in saved_analysis["data"].columns else ["Ticker", "Signal", "Strategy", "Trade instruction", "Trading score"]], use_container_width=True, hide_index=True)
    else:
        st.info("Enter a symbol above and select Analyse stock. The analysis is independent of the recommended stock lists.")
