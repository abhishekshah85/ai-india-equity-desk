"""Balanced research scoring, Screener CSV ingestion and cost-aware daily-bar backtest."""
import re
import numpy as np
import pandas as pd


def _norm_col(value):
    return re.sub(r"[^a-z0-9]+", "", str(value).lower())


ALIASES = {
    "ticker": ["ticker", "symbol", "nsecode", "nsecode", "company"],
    "roce": ["roce", "rocepct", "returnoncapitalemployed"],
    "roe": ["roe", "roepct", "returnonequity"],
    "sales_growth": ["salesgrowth", "salesgrowthpct", "revenuegrowth", "revenuegrowthpct", "salesgrowthpercent"],
    "profit_growth": ["profitgrowth", "profitgrowthpct", "netprofitgrowth", "netprofitgrowthpct", "profitgrowthpercent"],
    "opm": ["opm", "operatingprofitmargin", "operatingmargin"],
    "debt_equity": ["debtequity", "debttoequity", "debttoequityratio"],
    "interest_coverage": ["interestcoverage", "interestcover"],
    "ocf": ["cashfromoperatingactivity", "operatingcashflow", "ocf"],
    "fcf": ["freecashflow", "fcf"],
    "promoter_pledge": ["promoterpledged", "pledgepromoter", "promoterpledging"],
    "pe": ["pe", "priceearnings", "stockpe"],
    "date": ["asofdate", "reportdate", "updatedate", "date"],
    "basis": ["basis", "financialbasis", "consolidatedstandalone"],
}


def load_screener_csv(upload):
    raw = pd.read_csv(upload)
    lookup = {_norm_col(c): c for c in raw.columns}
    mapped = {}
    for key, aliases in ALIASES.items():
        source = next((lookup[a] for a in aliases if a in lookup), None)
        if source:
            mapped[key] = raw[source]
    if "ticker" not in mapped:
        raise ValueError("Could not identify a ticker column. Include NSE Code, Symbol or Ticker.")
    out = pd.DataFrame(mapped)
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["ticker"] = out["ticker"].str.replace(r"\.NS$", "", regex=True)
    out = out[out["ticker"].ne("") & out["ticker"].ne("NAN")]
    for c in out.columns:
        if c not in ("ticker", "basis", "date"):
            out[c] = pd.to_numeric(out[c].astype(str).str.replace(",", "").str.replace("%", ""), errors="coerce")
    out = out.drop_duplicates("ticker", keep="last")
    out.attrs["source_columns"] = list(raw.columns)
    return out


def investment_score(row):
    # Balanced quality/growth/cash-flow/valuation score; only observed fields count.
    parts = []
    def add(key, points):
        value = row.get(key, np.nan)
        if pd.notna(value):
            parts.append((float(np.clip(points(value), 0, 1)), 1.0))
    add("roce", lambda x: 1 if x >= 25 else .8 if x >= 20 else .6 if x >= 15 else .3 if x >= 10 else 0)
    add("roe", lambda x: 1 if x >= 20 else .75 if x >= 15 else .5 if x >= 10 else .2 if x >= 5 else 0)
    add("sales_growth", lambda x: 1 if x >= 20 else .8 if x >= 12 else .6 if x >= 8 else .3 if x >= 0 else 0)
    add("profit_growth", lambda x: 1 if x >= 25 else .8 if x >= 15 else .6 if x >= 8 else .3 if x >= 0 else 0)
    add("opm", lambda x: 1 if x >= 20 else .75 if x >= 15 else .5 if x >= 10 else .2 if x > 0 else 0)
    add("debt_equity", lambda x: 1 if x <= .2 else .8 if x <= .5 else .55 if x <= 1 else .2 if x <= 2 else 0)
    add("interest_coverage", lambda x: 1 if x >= 8 else .8 if x >= 5 else .55 if x >= 3 else .2 if x >= 1.5 else 0)
    add("ocf", lambda x: 1 if x > 0 else 0)
    add("fcf", lambda x: 1 if x > 0 else 0)
    add("promoter_pledge", lambda x: 1 if x == 0 else .5 if x <= 5 else .2 if x <= 20 else 0)
    add("pe", lambda x: 1 if 0 < x <= 20 else .8 if x <= 30 else .5 if x <= 45 else .2 if x <= 60 else 0)
    if not parts:
        return np.nan, 0
    return round(sum(v for v, _ in parts) / len(parts) * 100, 1), round(len(parts) / len(ALIASES) * 100)


def trading_score(row):
    # Existing technical score remains the dominant component, with trend and risk confirmation.
    base = float(row.get("Score", 0))
    confirmations = 0
    confirmations += 10 if bool(row.get("MACD bullish", False)) else 0
    confirmations += 5 if bool(row.get("Above 50 DMA", False)) else 0
    confirmations += 5 if bool(row.get("Above 200 DMA", False)) else 0
    atr = row.get("ATR %", np.nan)
    risk = 10 if pd.notna(atr) and 2 <= atr <= 6 else 5 if pd.notna(atr) and atr <= 8 else 0
    return round(min(100, base * .8 + confirmations + risk), 1)


def backtest_daily_bars(price_frames, benchmark=None, holding_days=20, fee_bps=10, slippage_bps=10):
    """Long-only 50/200 trend + 63d momentum; signal at close, enter next close.
    Returns trade-level results. This is a research simulation, not an execution model.
    """
    trades = []
    cost = 2 * (fee_bps + slippage_bps) / 10000
    for ticker, frame in price_frames.items():
        if frame is None or len(frame) < 220 or "Close" not in frame:
            continue
        close = frame["Close"].dropna().astype(float)
        if len(close) < 220:
            continue
        sma50, sma200 = close.rolling(50).mean(), close.rolling(200).mean()
        momentum = close.pct_change(63)
        signal = (close > sma50) & (sma50 > sma200) & (momentum > 0)
        entries = np.flatnonzero(signal.fillna(False).to_numpy())
        last_exit = -1
        for idx in entries:
            entry_idx = idx + 1
            exit_idx = entry_idx + int(holding_days)
            if entry_idx <= last_exit or exit_idx >= len(close):
                continue
            entry = float(close.iloc[entry_idx])
            exit_price = float(close.iloc[exit_idx])
            gross = exit_price / entry - 1
            net = gross - cost
            trades.append({"Ticker": ticker, "Entry date": close.index[entry_idx], "Exit date": close.index[exit_idx],
                           "Entry": entry, "Exit": exit_price, "Gross return %": gross*100,
                           "Net return %": net*100, "Holding days": holding_days})
            last_exit = exit_idx
    result = pd.DataFrame(trades)
    if result.empty:
        return result, {"Trades": 0}
    wins = result["Net return %"] > 0
    summary = {"Trades": int(len(result)), "Win rate %": round(wins.mean()*100, 1),
               "Average net return %": round(result["Net return %"].mean(), 2),
               "Median net return %": round(result["Net return %"].median(), 2),
               "Best trade %": round(result["Net return %"].max(), 2),
               "Worst trade %": round(result["Net return %"].min(), 2),
               "Total costs assumed (round trip bps)": int(2*(fee_bps+slippage_bps))}
    return result, summary
