from __future__ import annotations

import math
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import yfinance as yf

from .market_data import _normalize_symbol

_HIST_CACHE_LOCK = threading.Lock()
# ticker -> (fetched_ts, full_2y_dataframe)
_HIST_CACHE: Dict[str, Tuple[float, pd.DataFrame]] = {}
_HIST_TTL = 15 * 60  # 15 minutes

PERIOD_BARS: Dict[str, int] = {
    "1mo": 22,
    "3mo": 65,
    "6mo": 128,
    "1y": 252,
    "2y": 504,
}


def _clean_num(val: Any, digits: int = 2) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return round(f, digits)
    except (TypeError, ValueError):
        return None


def _fetch_ohlcv_df(ticker: str) -> pd.DataFrame:
    sym = _normalize_symbol(ticker)
    now = time.time()
    with _HIST_CACHE_LOCK:
        cached = _HIST_CACHE.get(sym)
        if cached and (now - cached[0]) < _HIST_TTL and not cached[1].empty:
            return cached[1].copy()

    t = yf.Ticker(sym)
    # Fetch 3 years so MA200 is always populated even on a 2Y chart
    df = t.history(period="3y", interval="1d", auto_adjust=True)
    if df is None or df.empty:
        raise ValueError(f"找不到 {sym} 的歷史股價 K 線資料")

    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Open", "High", "Low", "Close"]).copy()
    if df.empty:
        raise ValueError(f"{sym} 無有效交易日 K 線資料")

    with _HIST_CACHE_LOCK:
        _HIST_CACHE[sym] = (now, df.copy())
    return df


def _wilder_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def _stochastic_kd(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 9) -> Tuple[pd.Series, pd.Series]:
    low_n = low.rolling(window=n, min_periods=1).min()
    high_n = high.rolling(window=n, min_periods=1).max()
    denom = (high_n - low_n).replace(0.0, np.nan)
    rsv = ((close - low_n) / denom * 100.0).fillna(50.0)

    k_vals: List[float] = []
    d_vals: List[float] = []
    k_prev = 50.0
    d_prev = 50.0
    for val in rsv.tolist():
        k_curr = (2.0 / 3.0) * k_prev + (1.0 / 3.0) * float(val)
        d_curr = (2.0 / 3.0) * d_prev + (1.0 / 3.0) * k_curr
        k_vals.append(k_curr)
        d_vals.append(d_curr)
        k_prev, d_prev = k_curr, d_curr

    return pd.Series(k_vals, index=close.index), pd.Series(d_vals, index=close.index)


def _compute_atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()


def _detect_support_resistance(df: pd.DataFrame, price: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Identify key swing-low supports and swing-high resistances from the recent ~130 trading days."""
    recent = df.tail(130)
    highs = recent["High"].values
    lows = recent["Low"].values
    n = len(recent)

    pivot_highs: List[float] = []
    pivot_lows: List[float] = []
    w = 4
    for i in range(w, n - w):
        if highs[i] == np.max(highs[i - w : i + w + 1]):
            pivot_highs.append(float(highs[i]))
        if lows[i] == np.min(lows[i - w : i + w + 1]):
            pivot_lows.append(float(lows[i]))

    # Always include period high/low as fallback anchors
    if len(highs) > 0:
        pivot_highs.append(float(np.max(highs)))
    if len(lows) > 0:
        pivot_lows.append(float(np.min(lows)))

    def cluster_levels(levels: List[float], tol: float = 0.022) -> List[float]:
        if not levels:
            return []
        sorted_l = sorted(levels)
        clusters: List[List[float]] = [[sorted_l[0]]]
        for lv in sorted_l[1:]:
            if abs(lv - clusters[-1][-1]) / max(clusters[-1][-1], 1e-6) <= tol:
                clusters[-1].append(lv)
            else:
                clusters.append([lv])
        # Represent each cluster by its median
        return [round(float(np.median(c)), 2) for c in clusters]

    res_candidates = [lv for lv in cluster_levels(pivot_highs) if lv > price * 1.005]
    sup_candidates = [lv for lv in cluster_levels(pivot_lows) if lv < price * 0.995]

    # Pick closest 2 resistances above price, closest 2 supports below price
    res_sorted = sorted(res_candidates)[:2]
    sup_sorted = sorted(sup_candidates, reverse=True)[:2]

    resistances = [
        {
            "label": f"壓力 R{idx + 1}",
            "price": lv,
            "distance_pct": round(((lv - price) / price) * 100.0, 2),
        }
        for idx, lv in enumerate(res_sorted)
    ]
    supports = [
        {
            "label": f"支撐 S{idx + 1}",
            "price": lv,
            "distance_pct": round(((lv - price) / price) * 100.0, 2),
        }
        for idx, lv in enumerate(sup_sorted)
    ]
    return supports, resistances


def compute_technical_analysis(ticker: str, period: str = "6mo") -> Dict[str, Any]:
    sym = _normalize_symbol(ticker)
    if period not in PERIOD_BARS:
        period = "6mo"

    df = _fetch_ohlcv_df(sym)
    close = df["Close"]
    high = df["High"]
    low = df["Low"]
    vol = df["Volume"]

    df["MA20"] = close.rolling(20).mean()
    df["MA50"] = close.rolling(50).mean()
    df["MA200"] = close.rolling(200).mean()

    std20 = close.rolling(20).std()
    df["BB_UPPER"] = df["MA20"] + 2.0 * std20
    df["BB_LOWER"] = df["MA20"] - 2.0 * std20

    df["RSI14"] = _wilder_rsi(close, 14)

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    df["MACD"] = ema12 - ema26
    df["MACD_SIGNAL"] = df["MACD"].ewm(span=9, adjust=False).mean()
    df["MACD_HIST"] = df["MACD"] - df["MACD_SIGNAL"]

    df["K"], df["D"] = _stochastic_kd(high, low, close, 9)
    df["ATR14"] = _compute_atr(high, low, close, 14)
    df["VOL_MA20"] = vol.rolling(20).mean()

    latest = df.iloc[-1]
    prev = df.iloc[-2] if len(df) >= 2 else latest
    price = float(latest["Close"])
    prev_close = float(prev["Close"])
    day_change_pct = round(((price - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

    ma20 = _clean_num(latest["MA20"])
    ma50 = _clean_num(latest["MA50"])
    ma200 = _clean_num(latest["MA200"])
    bb_up = _clean_num(latest["BB_UPPER"])
    bb_lo = _clean_num(latest["BB_LOWER"])
    rsi14 = _clean_num(latest["RSI14"])
    macd = _clean_num(latest["MACD"], 3)
    macd_sig = _clean_num(latest["MACD_SIGNAL"], 3)
    macd_hist = _clean_num(latest["MACD_HIST"], 3)
    prev_hist = _clean_num(prev["MACD_HIST"], 3)
    k_val = _clean_num(latest["K"])
    d_val = _clean_num(latest["D"])
    prev_k = _clean_num(prev["K"])
    prev_d = _clean_num(prev["D"])
    atr14 = _clean_num(latest["ATR14"])
    atr_pct = round((atr14 / price) * 100.0, 2) if (atr14 and price > 0) else None
    vol_ma20 = _clean_num(latest["VOL_MA20"], 0)
    vol_ratio = round(float(latest["Volume"]) / vol_ma20, 2) if (vol_ma20 and vol_ma20 > 0) else None

    # --- Signal Evaluation (7 classic technical rules) ---
    signals: List[Dict[str, Any]] = []
    score_pts: List[float] = []

    def add_sig(name: str, value_str: str, bias: str, detail: str, pts: float) -> None:
        signals.append({"name": name, "value": value_str, "signal": bias, "detail": detail})
        score_pts.append(pts)

    # 1. Long-term Trend (MA200)
    if ma200:
        diff200 = ((price - ma200) / ma200) * 100.0
        if price > ma200:
            add_sig("長期趨勢 (MA200)", f"${ma200:.2f} ({diff200:+.1f}%)", "偏多", "股價站穩 200 日牛熊分界線之上，長線多頭格局", 88.0)
        else:
            add_sig("長期趨勢 (MA200)", f"${ma200:.2f} ({diff200:+.1f}%)", "偏空", "股價位於 200 日均線之下，長線仍處空頭整理", 22.0)

    # 2. Medium-term Trend (MA50)
    if ma50:
        diff50 = ((price - ma50) / ma50) * 100.0
        if price > ma50 * 1.01:
            add_sig("中期趨勢 (MA50)", f"${ma50:.2f} ({diff50:+.1f}%)", "偏多", "站上季線（50 日均線），中期動能偏多", 82.0)
        elif price < ma50 * 0.99:
            add_sig("中期趨勢 (MA50)", f"${ma50:.2f} ({diff50:+.1f}%)", "偏空", "跌破 50 日均線，中期面臨均線反壓", 26.0)
        else:
            add_sig("中期趨勢 (MA50)", f"${ma50:.2f} ({diff50:+.1f}%)", "中性", "緊貼 50 日均線附近震盪，留意方向選擇", 52.0)

    # 3. Short/Medium Moving Average Alignment (MA20 vs MA50)
    if ma20 and ma50:
        prev_ma20 = _clean_num(prev["MA20"])
        prev_ma50 = _clean_num(prev["MA50"])
        if prev_ma20 and prev_ma50 and prev_ma20 <= prev_ma50 and ma20 > ma50:
            add_sig("均線排列 (MA20/50)", "黃金交叉", "偏多", "20 日線剛向上突破 50 日線，出現黃金交叉訊號", 95.0)
        elif prev_ma20 and prev_ma50 and prev_ma20 >= prev_ma50 and ma20 < ma50:
            add_sig("均線排列 (MA20/50)", "死亡交叉", "偏空", "20 日線剛向下跌破 50 日線，出現死亡交叉警訊", 12.0)
        elif ma20 > ma50:
            add_sig("均線排列 (MA20/50)", "多頭排列", "偏多", f"MA20 (${ma20:.2f}) 高於 MA50 (${ma50:.2f})，波段走勢偏強", 78.0)
        else:
            add_sig("均線排列 (MA20/50)", "空頭排列", "偏空", f"MA20 (${ma20:.2f}) 低於 MA50 (${ma50:.2f})，短中期偏弱整理", 28.0)

    # 4. RSI (14)
    if rsi14 is not None:
        if rsi14 >= 72:
            add_sig("RSI (14)", f"{rsi14:.1f}", "中性", "進入超買區（>72），短線漲多須留意獲利了結拉回", 48.0)
        elif rsi14 >= 55:
            add_sig("RSI (14)", f"{rsi14:.1f}", "偏多", "處於 55–72 健康多頭動能區，買盤力道占優", 80.0)
        elif rsi14 <= 30:
            add_sig("RSI (14)", f"{rsi14:.1f}", "偏多", "落入超賣區（≤30），短線乖離過大、具備技術反彈機會", 68.0)
        elif rsi14 <= 45:
            add_sig("RSI (14)", f"{rsi14:.1f}", "偏空", "低於 45 偏弱區間，賣壓仍相對主導", 30.0)
        else:
            add_sig("RSI (14)", f"{rsi14:.1f}", "中性", "位於 45–55 中性平衡區間，多空力道拉鋸", 50.0)

    # 5. MACD (12, 26, 9)
    if macd is not None and macd_sig is not None and macd_hist is not None:
        if prev_hist is not None and prev_hist <= 0 and macd_hist > 0:
            add_sig("MACD (12,26,9)", f"{macd:.2f} / {macd_sig:.2f}", "偏多", "MACD 柱狀剛由負翻正（黃金交叉），動能轉強", 92.0)
        elif prev_hist is not None and prev_hist >= 0 and macd_hist < 0:
            add_sig("MACD (12,26,9)", f"{macd:.2f} / {macd_sig:.2f}", "偏空", "MACD 柱狀剛由正翻負（死亡交叉），短線轉弱", 18.0)
        elif macd > macd_sig and macd > 0:
            add_sig("MACD (12,26,9)", f"{macd:.2f} / {macd_sig:.2f}", "偏多", "雙線位於零軸之上且 DIF > DEA，多頭動能延續", 84.0)
        elif macd > macd_sig:
            add_sig("MACD (12,26,9)", f"{macd:.2f} / {macd_sig:.2f}", "偏多", "DIF 高於訊號線，反彈動能逐步累積", 68.0)
        else:
            add_sig("MACD (12,26,9)", f"{macd:.2f} / {macd_sig:.2f}", "偏空", "DIF 位於訊號線下方，短期動能仍偏弱", 28.0)

    # 6. Stochastic KD (9, 3, 3)
    if k_val is not None and d_val is not None:
        if prev_k is not None and prev_d is not None and prev_k <= prev_d and k_val > d_val and k_val < 50:
            add_sig("KD 隨機指標 (9,3,3)", f"K {k_val:.1f} / D {d_val:.1f}", "偏多", "低檔出現 KD 黃金交叉，短線轉折訊號浮現", 86.0)
        elif k_val > 80 and d_val > 80:
            add_sig("KD 隨機指標 (9,3,3)", f"K {k_val:.1f} / D {d_val:.1f}", "中性", "高檔鈍化超買區（>80），追高風險上升", 45.0)
        elif k_val < 20 and d_val < 20:
            add_sig("KD 隨機指標 (9,3,3)", f"K {k_val:.1f} / D {d_val:.1f}", "偏多", "落入低檔超賣區（<20），留意止跌反彈買點", 66.0)
        elif k_val > d_val:
            add_sig("KD 隨機指標 (9,3,3)", f"K {k_val:.1f} / D {d_val:.1f}", "偏多", "K 線高於 D 線，短線多方動能佔優", 72.0)
        else:
            add_sig("KD 隨機指標 (9,3,3)", f"K {k_val:.1f} / D {d_val:.1f}", "偏空", "K 線低於 D 線，短線動能偏弱整理", 32.0)

    # 7. Bollinger Bands (20, 2σ) + Volume Confirmation
    if bb_up and bb_lo and bb_up > bb_lo:
        bb_pct = (price - bb_lo) / (bb_up - bb_lo) * 100.0
        vol_txt = f"量比 {vol_ratio:.2f}x" if vol_ratio else ""
        if price >= bb_up:
            add_sig("布林通道 (20, 2σ)", f"突破上軌 ({bb_pct:.0f}%)", "偏多", f"股價突破布林上軌強勢表態（{vol_txt}），留意短線乖離", 74.0)
        elif price <= bb_lo:
            add_sig("布林通道 (20, 2σ)", f"觸及下軌 ({bb_pct:.0f}%)", "中性", f"股價觸及布林下軌支撐（{vol_txt}），觀察是否止跌回穩", 55.0)
        elif bb_pct >= 50:
            add_sig("布林通道 (20, 2σ)", f"中上軌區 ({bb_pct:.0f}%)", "偏多", f"運行於布林中軌上方強勢區間（{vol_txt}）", 70.0)
        else:
            add_sig("布林通道 (20, 2σ)", f"中下軌區 ({bb_pct:.0f}%)", "偏空", f"運行於布林中軌下方偏弱區間（{vol_txt}）", 35.0)

    tech_score = round(sum(score_pts) / len(score_pts), 1) if score_pts else 50.0
    if tech_score >= 76:
        rating = "強力偏多"
    elif tech_score >= 60:
        rating = "偏多"
    elif tech_score >= 44:
        rating = "中性盤整"
    elif tech_score >= 30:
        rating = "偏空"
    else:
        rating = "弱勢"

    bullish_count = sum(1 for s in signals if s["signal"] == "偏多")
    neutral_count = sum(1 for s in signals if s["signal"] == "中性")
    bearish_count = sum(1 for s in signals if s["signal"] == "偏空")

    supports, resistances = _detect_support_resistance(df, price)

    # Slice requested window for chart rendering (downsample gently if > 260 points on 2Y to keep SVG ultra snappy)
    bars_count = PERIOD_BARS[period]
    sliced = df.tail(bars_count)
    if len(sliced) > 260:
        # Weekly-ish 2-day stride? No, keep daily candles clean up to ~180 bars or aggregate weekly for 2Y!
        # Actually 2Y weekly candles (~104 bars) look MUCH cleaner and more readable on candlestick charts than 500 tiny 1px bars!
        weekly = sliced.resample("W-FRI").agg(
            {
                "Open": "first",
                "High": "max",
                "Low": "min",
                "Close": "last",
                "Volume": "sum",
                "MA20": "last",
                "MA50": "last",
                "MA200": "last",
                "BB_UPPER": "last",
                "BB_LOWER": "last",
                "RSI14": "last",
                "MACD": "last",
                "MACD_SIGNAL": "last",
                "MACD_HIST": "last",
                "K": "last",
                "D": "last",
            }
        ).dropna(subset=["Open", "Close"])
        chart_df = weekly
        bar_interval = "週線"
    else:
        chart_df = sliced
        bar_interval = "日線"

    candles: List[Dict[str, Any]] = []
    for idx, row in chart_df.iterrows():
        dt_str = idx.strftime("%Y-%m-%d")
        candles.append(
            {
                "date": dt_str,
                "open": _clean_num(row["Open"]),
                "high": _clean_num(row["High"]),
                "low": _clean_num(row["Low"]),
                "close": _clean_num(row["Close"]),
                "volume": int(row["Volume"]) if not pd.isna(row["Volume"]) else 0,
                "ma20": _clean_num(row["MA20"]),
                "ma50": _clean_num(row["MA50"]),
                "ma200": _clean_num(row["MA200"]),
                "bb_upper": _clean_num(row["BB_UPPER"]),
                "bb_lower": _clean_num(row["BB_LOWER"]),
                "rsi": _clean_num(row["RSI14"]),
                "macd": _clean_num(row["MACD"], 3),
                "macd_signal": _clean_num(row["MACD_SIGNAL"], 3),
                "macd_hist": _clean_num(row["MACD_HIST"], 3),
                "k": _clean_num(row["K"]),
                "d": _clean_num(row["D"]),
            }
        )

    return {
        "ticker": sym,
        "period": period,
        "interval": bar_interval,
        "latest_date": df.index[-1].strftime("%Y-%m-%d"),
        "price": round(price, 2),
        "change_pct": day_change_pct,
        "summary": {
            "score": tech_score,
            "rating": rating,
            "bullish_count": bullish_count,
            "neutral_count": neutral_count,
            "bearish_count": bearish_count,
        },
        "indicators": {
            "ma20": ma20,
            "ma50": ma50,
            "ma200": ma200,
            "bb_upper": bb_up,
            "bb_lower": bb_lo,
            "rsi14": rsi14,
            "macd": macd,
            "macd_signal": macd_sig,
            "macd_hist": macd_hist,
            "k": k_val,
            "d": d_val,
            "atr14": atr14,
            "atr_pct": atr_pct,
            "volume_ratio": vol_ratio,
        },
        "supports": supports,
        "resistances": resistances,
        "signals": signals,
        "candles": candles,
    }
