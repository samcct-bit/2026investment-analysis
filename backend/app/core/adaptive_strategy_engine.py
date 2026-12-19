"""
adaptive_strategy_engine.py — V8.0 市場體制自適應買賣邏輯引擎
核心原則：
1. 嚴格 Point-in-Time (零前視偏誤 Zero Look-Ahead)：在交易日 t，所有指標、百分位與體制分類僅讀取 records[0..t]。
2. 四種市場體制分類：
   - BULL_TREND: Close > MA_ref 且 Slope(ref, 5) > +0.10% 且 ADX(14) >= 20
   - RANGE_CONSOLIDATION: ADX(14) < 20 且非極端波動 (ATR% < P85)
   - BEAR_TREND: Close < MA_ref 且 Slope(ref, 5) < -0.10%
   - HIGH_VOL_CRISIS: ATR% >= P90 或 近 20 日滾動回撤 <= -12%
   - 歷史交易日不足 200 日時，明確降級以 MA60 替代並標註 regime_ma_fallback: "MA60"。
3. 多因子共振進場：
   - BULL_TREND: 拉回 MA20/MA60 支撐 + RSI14 ∈ [35, 58] + 收紅 + 量比 <= 2.5
   - RANGE_CONSOLIDATION: 觸及 BB(20, 2) 下軌或 RSI14 <= 32 + 收紅止跌
   - BEAR_TREND / HIGH_VOL_CRISIS: 禁止標準買訊；僅於 RSI14 <= 22 且 BIAS60 <= P5 時標註 COUNTER_TREND_WATCH
4. 三段式動態出場與移動停利：
   - 初始硬性停損: max(Entry - 2.0 * ATR14, SwingLow_20) (若 SwingLow_20 >= Entry 僅採 ATR 停損)
   - Chandelier 移動停利: 最高浮盈達 +1.5 * ATR14 後啟動，追蹤 PeakHigh - 2.5 * ATR14
   - 體制轉弱出場: BEAR_TREND 且連續 3 日收破 MA60；市值型 ETF (0050/006208/009816) 強制維持 never_full_liquidation_on_single_tech_signal: true
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from .granville_engine import (
    compute_atr14_series,
    compute_ma_and_bias_series,
    compute_rolling_bias_percentile,
)
from .indicators import round_twd, validate_and_sort_records

CORE_MARKET_CAP_ETFS = frozenset({"0050", "006208", "009816"})

REGIME_LABELS_ZH = {
    "BULL_TREND": "多頭趨勢 (BULL_TREND)",
    "RANGE_CONSOLIDATION": "區間盤整 (RANGE_CONSOLIDATION)",
    "BEAR_TREND": "空頭趨勢 (BEAR_TREND)",
    "HIGH_VOL_CRISIS": "高波動恐慌 (HIGH_VOL_CRISIS)",
    "INSUFFICIENT_DATA": "資料不足 (INSUFFICIENT_DATA)",
}

SIGNAL_LABELS_ZH = {
    "BUY": "符合多因子共振買進條件",
    "COUNTER_TREND_WATCH": "逆勢極端超跌觀察（高風險・非標準買訊）",
    "HOLD": "觀望／未觸發進場條件",
    "NO_ENTRY_REGIME_FILTER": "體制濾網攔截（空頭或恐慌期間禁止標準買進）",
}


def compute_adx14_series(
    records: List[Dict[str, Any]], period: int = 14
) -> List[Optional[float]]:
    """
    計算 Wilder ADX(14) 時間序列（Point-in-Time 無前視偏誤）：
    - index 0..period-1: None
    - index period..2*period-2: 暖機 DX 中，ADX 為 None
    - index 2*period-1: 前 period 筆有效 DX 之簡單平均作為種子 ADX
    - 後續: Wilder 平滑 ADX_t = (ADX_{t-1} * (period - 1) + DX_t) / period
    """
    n = len(records)
    adx_series: List[Optional[float]] = [None] * n
    if n < period * 2:
        return adx_series

    tr_list: List[float] = [0.0] * n
    plus_dm_list: List[float] = [0.0] * n
    minus_dm_list: List[float] = [0.0] * n

    for i in range(1, n):
        h = float(records[i].get("High") or records[i]["Close"])
        l_val = float(records[i].get("Low") or records[i]["Close"])
        prev_h = float(records[i - 1].get("High") or records[i - 1]["Close"])
        prev_l = float(records[i - 1].get("Low") or records[i - 1]["Close"])
        prev_c = float(records[i - 1]["Close"])

        tr_list[i] = max(h - l_val, abs(h - prev_c), abs(l_val - prev_c))
        up_move = h - prev_h
        down_move = prev_l - l_val

        plus_dm_list[i] = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        minus_dm_list[i] = down_move if (down_move > up_move and down_move > 0.0) else 0.0

    # Seed sums over bars 1..period
    smoothed_tr = sum(tr_list[1 : period + 1])
    smoothed_plus_dm = sum(plus_dm_list[1 : period + 1])
    smoothed_minus_dm = sum(minus_dm_list[1 : period + 1])

    dx_values: List[float] = []

    def _calc_dx(s_tr: float, s_pdm: float, s_mdm: float) -> float:
        if s_tr <= 0.0:
            return 0.0
        pdi = 100.0 * s_pdm / s_tr
        mdi = 100.0 * s_mdm / s_tr
        denom = pdi + mdi
        if denom <= 0.0:
            return 0.0
        return 100.0 * abs(pdi - mdi) / denom

    dx_values.append(_calc_dx(smoothed_tr, smoothed_plus_dm, smoothed_minus_dm))

    for i in range(period + 1, n):
        smoothed_tr = smoothed_tr - (smoothed_tr / period) + tr_list[i]
        smoothed_plus_dm = smoothed_plus_dm - (smoothed_plus_dm / period) + plus_dm_list[i]
        smoothed_minus_dm = smoothed_minus_dm - (smoothed_minus_dm / period) + minus_dm_list[i]
        dx = _calc_dx(smoothed_tr, smoothed_plus_dm, smoothed_minus_dm)
        dx_values.append(dx)

        if len(dx_values) == period:
            adx_val = sum(dx_values) / float(period)
            adx_series[i] = adx_val
        elif len(dx_values) > period:
            prev_adx = adx_series[i - 1]
            assert prev_adx is not None
            adx_series[i] = (prev_adx * (period - 1) + dx) / float(period)

    return adx_series


def compute_rsi14_float_series(
    closes: List[float], period: int = 14
) -> List[Optional[float]]:
    """計算原始雙精度 Wilder RSI(14) 時間序列（Point-in-Time）。"""
    n = len(closes)
    rsi_series: List[Optional[float]] = [None] * n
    if n < period + 1:
        return rsi_series

    deltas = [closes[i] - closes[i - 1] for i in range(1, n)]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]

    avg_gain = sum(gains[:period]) / float(period)
    avg_loss = sum(losses[:period]) / float(period)

    def _rsi(ag: float, al: float) -> float:
        if ag == 0.0 and al == 0.0:
            return 50.0
        if al == 0.0:
            return 100.0
        if ag == 0.0:
            return 0.0
        rs = ag / al
        return 100.0 - (100.0 / (1.0 + rs))

    rsi_series[period] = _rsi(avg_gain, avg_loss)
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / float(period)
        avg_loss = (avg_loss * (period - 1) + losses[i]) / float(period)
        rsi_series[i + 1] = _rsi(avg_gain, avg_loss)

    return rsi_series


def compute_bollinger_series(
    closes: List[float], window: int = 20, num_std: float = 2.0, ddof: int = 1
) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """計算滾動布林通道 (upper, middle, lower) 序列（Point-in-Time）。"""
    n = len(closes)
    upper: List[Optional[float]] = [None] * n
    middle: List[Optional[float]] = [None] * n
    lower: List[Optional[float]] = [None] * n
    if n < window:
        return upper, middle, lower

    denom = float(window - ddof) if (window - ddof) > 0 else float(window)
    for i in range(window - 1, n):
        sub = closes[i - window + 1 : i + 1]
        m = sum(sub) / float(window)
        var = sum((x - m) ** 2 for x in sub) / denom
        std = math.sqrt(var)
        middle[i] = m
        upper[i] = m + num_std * std
        lower[i] = m - num_std * std

    return upper, middle, lower


def _quantile_sorted(sorted_vals: List[float], q: float) -> float:
    m = len(sorted_vals)
    pos = q * (m - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def compute_rolling_atr_pct_stats(
    atr_pct_series: List[Optional[float]],
    idx: int,
    lookback_days: int = 252,
    min_required_days: int = 20,
) -> Dict[str, Any]:
    """
    計算截至第 idx 日 (含) 過去 252 個交易日之 ATR% 滾動百分位數 (P85 / P90)。
    嚴格無前視偏誤：僅讀取 atr_pct_series[max(0, idx - lookback_days + 1) : idx + 1]。
    """
    if idx < 0 or idx >= len(atr_pct_series) or atr_pct_series[idx] is None:
        return {
            "status": "INSUFFICIENT_SAMPLE",
            "sample_size": 0,
            "current_atr_pct": None,
            "percentile_rank": None,
            "p85_threshold": None,
            "p90_threshold": None,
        }

    start_idx = max(0, idx - lookback_days + 1)
    valid = [
        float(v)
        for v in atr_pct_series[start_idx : idx + 1]
        if v is not None and math.isfinite(v)
    ]
    sample_n = len(valid)
    curr = float(atr_pct_series[idx])
    if sample_n < min_required_days:
        return {
            "status": "INSUFFICIENT_SAMPLE",
            "sample_size": sample_n,
            "current_atr_pct": round_twd(curr, 3),
            "percentile_rank": None,
            "p85_threshold": None,
            "p90_threshold": None,
        }

    s_vals = sorted(valid)
    p85 = _quantile_sorted(s_vals, 0.85)
    p90 = _quantile_sorted(s_vals, 0.90)
    rank = (sum(1 for v in s_vals if v <= curr) / float(sample_n)) * 100.0
    return {
        "status": "OK" if sample_n >= lookback_days else "PARTIAL_WARMUP_OK",
        "sample_size": sample_n,
        "current_atr_pct": round_twd(curr, 3),
        "current_atr_pct_raw": curr,
        "percentile_rank": round_twd(rank, 1),
        "p85_threshold": round_twd(p85, 3),
        "p90_threshold": round_twd(p90, 3),
        "p85_raw": p85,
        "p90_raw": p90,
    }


def compute_initial_hard_stop(
    entry_price: float,
    atr14: Optional[float],
    swing_low_20: Optional[float],
    atr_stop_mult: float = 2.0,
) -> Dict[str, Any]:
    """
    計算第一段初始硬性停損：
    max(Entry - atr_stop_mult * ATR14, SwingLow_20)；
    若結構低點 >= 進場價，則僅採 ATR 停損。
    """
    if entry_price <= 0:
        return {
            "initial_stop_price": None,
            "atr_stop_price": None,
            "swing_low_20_used": False,
            "rule_zh": "無效進場價格",
        }

    if atr14 is not None and atr14 > 0:
        atr_stop = max(0.01, entry_price - atr_stop_mult * float(atr14))
    else:
        atr_stop = max(0.01, entry_price * 0.93)

    if swing_low_20 is not None and 0 < float(swing_low_20) < entry_price:
        initial_stop = max(atr_stop, float(swing_low_20))
        used_swing = float(swing_low_20) >= atr_stop
        rule_zh = (
            f"取較緊保護：max(ATR停損 {atr_stop:.2f}, 20日結構低點 {float(swing_low_20):.2f}) = {initial_stop:.2f}"
        )
    else:
        initial_stop = atr_stop
        used_swing = False
        rule_zh = f"結構低點高於進場價或缺失，僅採 ATR 停損 = {initial_stop:.2f}"

    return {
        "initial_stop_price": round_twd(initial_stop, 2),
        "initial_stop_raw": initial_stop,
        "atr_stop_price": round_twd(atr_stop, 2),
        "swing_low_20": round_twd(float(swing_low_20), 2) if swing_low_20 is not None else None,
        "swing_low_20_used": used_swing,
        "rule_zh": rule_zh,
    }


def evaluate_position_exit_step(
    *,
    entry_price: float,
    current_high: float,
    current_close: float,
    atr14: Optional[float],
    peak_high: float,
    active_stop: float,
    chandelier_active: bool,
    regime: str,
    consecutive_days_below_ma60: int,
    is_core_etf: bool = False,
    chandelier_activation_mult: float = 1.5,
    chandelier_trail_mult: float = 2.5,
) -> Dict[str, Any]:
    """
    三段式動態出場與 Chandelier 移動停利單步更新函式（供實盤評估與 Walk-Forward 回測共用）：
    1. 初始硬性停損（由外部初始化 active_stop）
    2. Chandelier 移動停利：當 (PeakHigh - Entry) >= 1.5 * ATR14 時自動啟動，追蹤 PeakHigh - 2.5 * ATR14
    3. 體制轉弱出場：BEAR_TREND 且連續 3 日收盤跌破 MA60；
       核心市值型 ETF (0050 / 006208 / 009816) 強制標記 never_full_liquidation_on_single_tech_signal: true。
    """
    new_peak = max(peak_high, current_high)
    new_chandelier_active = chandelier_active
    new_stop = active_stop
    chandelier_stop_val: Optional[float] = None

    if atr14 is not None and atr14 > 0:
        if (not new_chandelier_active) and (
            (new_peak - entry_price) >= chandelier_activation_mult * atr14
        ):
            new_chandelier_active = True
        if new_chandelier_active:
            chandelier_stop_val = max(0.01, new_peak - chandelier_trail_mult * atr14)
            if chandelier_stop_val > new_stop:
                new_stop = chandelier_stop_val

    should_exit = False
    exit_reason_code: Optional[str] = None
    exit_reason_zh: Optional[str] = None
    recommended_action = "HOLD"

    if current_close <= new_stop:
        if new_chandelier_active and chandelier_stop_val is not None and new_stop <= chandelier_stop_val + 1e-9 and current_close > entry_price:
            exit_reason_code = "CHANDELIER_TRAILING_STOP"
            exit_reason_zh = (
                f"觸及 Chandelier 移動停利線 ({new_stop:.2f}，自高點 {new_peak:.2f} 回落 {chandelier_trail_mult}x ATR14)"
            )
        elif new_chandelier_active and new_stop > entry_price:
            exit_reason_code = "CHANDELIER_TRAILING_STOP"
            exit_reason_zh = f"觸及 Chandelier 移動停利線 ({new_stop:.2f})"
        else:
            exit_reason_code = "INITIAL_HARD_STOP"
            exit_reason_zh = f"跌破初始硬性停損價 ({new_stop:.2f})"
        if is_core_etf:
            # 市值型 ETF 長期保護：不因單一技術停損訊號建議全部出清
            should_exit = False
            recommended_action = "CORE_ETF_HOLD_PAUSE_ADD"
        else:
            should_exit = True
            recommended_action = "EXIT_POSITION"
    elif regime == "BEAR_TREND" and consecutive_days_below_ma60 >= 3:
        exit_reason_code = "REGIME_DETERIORATION_BEAR_MA60"
        exit_reason_zh = (
            f"市場體制轉為空頭趨勢 (BEAR_TREND) 且收盤連續 {consecutive_days_below_ma60} 日跌破 MA60"
        )
        if is_core_etf:
            should_exit = False
            recommended_action = "TRIM_SWING_ONLY_CORE_PROTECTED"
        else:
            should_exit = True
            recommended_action = "EXIT_POSITION"

    return {
        "peak_high": new_peak,
        "chandelier_active": new_chandelier_active,
        "chandelier_stop_price": round_twd(chandelier_stop_val, 2) if chandelier_stop_val is not None else None,
        "active_stop_price": new_stop,
        "should_exit": should_exit,
        "exit_reason_code": exit_reason_code,
        "exit_reason_zh": exit_reason_zh,
        "recommended_action": recommended_action,
        "never_full_liquidation_on_single_tech_signal": bool(is_core_etf),
    }


def _classify_regime_at_bar(
    *,
    close_t: float,
    ma200_t: Optional[float],
    slope200_t: Optional[float],
    ma60_t: Optional[float],
    slope60_t: Optional[float],
    adx_t: Optional[float],
    atr_pct_stats: Dict[str, Any],
    dd_20d_pct: float,
) -> Dict[str, Any]:
    """依 Point-in-Time 指標分類四種市場體制（無前視偏誤）。"""
    if ma200_t is not None and slope200_t is not None:
        ref_ma = ma200_t
        ref_slope = slope200_t
        ref_win = 200
        fallback: Optional[str] = None
    elif ma60_t is not None and slope60_t is not None:
        ref_ma = ma60_t
        ref_slope = slope60_t
        ref_win = 60
        fallback = "MA60"
    else:
        return {
            "regime": "INSUFFICIENT_DATA",
            "label_zh": REGIME_LABELS_ZH["INSUFFICIENT_DATA"],
            "regime_ma_fallback": "INSUFFICIENT_DATA",
            "reference_ma_window": None,
            "reference_ma_value": None,
            "slope_pct": None,
            "is_transition_zone": False,
            "rationale_zh": "有效歷史交易日不足 60 日，無法建立均線斜率與市場體制判定。",
        }

    atr_pct_curr = atr_pct_stats.get("current_atr_pct")
    atr_pct_raw = atr_pct_stats.get("current_atr_pct_raw")
    p85_raw = atr_pct_stats.get("p85_raw")
    p90_raw = atr_pct_stats.get("p90_raw")
    has_atr_pctile = atr_pct_stats.get("status") in ("OK", "PARTIAL_WARMUP_OK")

    is_extreme_vol_p90 = bool(
        has_atr_pctile and atr_pct_raw is not None and p90_raw is not None and atr_pct_raw >= p90_raw
    )
    is_elevated_vol_p85 = bool(
        has_atr_pctile and atr_pct_raw is not None and p85_raw is not None and atr_pct_raw >= p85_raw
    )
    is_crash_dd = dd_20d_pct <= -12.0

    is_transition = False
    if is_extreme_vol_p90 or is_crash_dd:
        regime = "HIGH_VOL_CRISIS"
        reasons = []
        if is_extreme_vol_p90:
            reasons.append(f"ATR% ({atr_pct_curr:.2f}%) >= 滾動252日P90 ({p90_raw:.2f}%)")
        if is_crash_dd:
            reasons.append(f"近20日回撤 ({dd_20d_pct:.2f}%) <= -12%")
        rationale = f"觸發高波動恐慌濾網：{' 且 '.join(reasons)}。"
    elif close_t > ref_ma and ref_slope > 0.10 and (adx_t is not None and adx_t >= 20.0):
        regime = "BULL_TREND"
        rationale = (
            f"Close ({close_t:.2f}) > MA{ref_win} ({ref_ma:.2f})、"
            f"Slope({ref_win},5) = {ref_slope:+.2f}% (> +0.10%)、"
            f"ADX14 = {adx_t:.1f} (>= 20)。"
        )
    elif close_t < ref_ma and ref_slope < -0.10:
        regime = "BEAR_TREND"
        rationale = (
            f"Close ({close_t:.2f}) < MA{ref_win} ({ref_ma:.2f}) 且 "
            f"Slope({ref_win},5) = {ref_slope:+.2f}% (< -0.10%)。"
        )
    elif (adx_t is not None and adx_t < 20.0) and (not is_elevated_vol_p85):
        regime = "RANGE_CONSOLIDATION"
        rationale = (
            f"ADX14 = {adx_t:.1f} (< 20) 且非極端波動（ATR% 未達 P85），判定為區間盤整。"
        )
    else:
        regime = "RANGE_CONSOLIDATION"
        is_transition = True
        adx_str = f"{adx_t:.1f}" if adx_t is not None else "N/A"
        rationale = (
            f"指標處於過渡帶（MA{ref_win} 斜率 {ref_slope:+.2f}%，ADX14={adx_str}），保守歸類為盤整觀望。"
        )

    if fallback == "MA60":
        rationale += "（注意：歷史不足200日，已降級改用 MA60 判定體制）"

    return {
        "regime": regime,
        "label_zh": REGIME_LABELS_ZH[regime],
        "regime_ma_fallback": fallback,
        "reference_ma_window": ref_win,
        "reference_ma_value": round_twd(ref_ma, 2),
        "slope_pct": round_twd(ref_slope, 3),
        "is_transition_zone": is_transition,
        "rationale_zh": rationale,
    }


def evaluate_adaptive_strategy_timeline(
    *,
    records: List[Dict[str, Any]],
    ticker_code: str = "2330.TW",
    asset_type: Optional[str] = None,
    atr_stop_mult: float = 2.0,
    chandelier_activation_mult: float = 1.5,
    chandelier_trail_mult: float = 2.5,
    as_of_idx: Optional[int] = None,
) -> Dict[str, Any]:
    """
    在時間序列 records[:as_of_idx+1] 上逐日 Point-in-Time 執行 V8.0 市場體制自適應策略引擎。
    保證絕不存取 t 之後的任何價格資訊。
    """
    clean_code = ticker_code.replace(".TW", "").replace(".TWO", "").strip()
    is_etf = (asset_type == "etf") or (clean_code in CORE_MARKET_CAP_ETFS) or clean_code.startswith("00")
    is_core_etf = (clean_code in CORE_MARKET_CAP_ETFS) or is_etf
    resolved_asset_type = "etf" if is_etf else "stock"

    cleaned, q_meta = validate_and_sort_records(records, duplicate_policy="dedup_keep_last")
    if not cleaned:
        raise ValueError("K線紀錄不可為空")

    limit_idx = (len(cleaned) - 1) if as_of_idx is None else min(as_of_idx, len(cleaned) - 1)
    active_records = cleaned[: limit_idx + 1]
    n = len(active_records)

    closes = [float(r["Close"]) for r in active_records]
    highs = [float(r.get("High") or r["Close"]) for r in active_records]
    lows = [float(r.get("Low") or r["Close"]) for r in active_records]
    volumes = [int(r.get("Volume") or 0) for r in active_records]

    ma20_s, _, _ = compute_ma_and_bias_series(closes, 20, slope_lookback_k=5)
    ma60_s, bias60_s, slope60_s = compute_ma_and_bias_series(closes, 60, slope_lookback_k=5)
    ma200_s, _, slope200_s = compute_ma_and_bias_series(closes, 200, slope_lookback_k=5)

    atr14_s = compute_atr14_series(active_records, 14)
    atr_pct_s: List[Optional[float]] = [
        ((atr14_s[i] / closes[i]) * 100.0) if (atr14_s[i] is not None and closes[i] > 0) else None
        for i in range(n)
    ]
    adx14_s = compute_adx14_series(active_records, 14)
    rsi14_s = compute_rsi14_float_series(closes, 14)
    bb_upper_s, bb_mid_s, bb_lower_s = compute_bollinger_series(closes, window=20, num_std=2.0, ddof=1)

    daily_signals: List[Dict[str, Any]] = []
    consec_below_ma60 = 0

    for t in range(n):
        c_t = closes[t]
        c_prev = closes[t - 1] if t > 0 else c_t
        h_t = highs[t]
        l_t = lows[t]
        l_prev = lows[t - 1] if t > 0 else l_t
        ma20_t = ma20_s[t]
        ma60_t = ma60_s[t]
        ma200_t = ma200_s[t]
        slope60_t = slope60_s[t]
        slope200_t = slope200_s[t]
        atr_t = atr14_s[t]
        atr_pct_t = atr_pct_s[t]
        adx_t = adx14_s[t]
        rsi_t = rsi14_s[t]
        bb_low_t = bb_lower_s[t]
        bb_low_prev = bb_lower_s[t - 1] if t > 0 else None

        if ma60_t is not None and c_t < ma60_t:
            consec_below_ma60 += 1
        else:
            consec_below_ma60 = 0

        # 近 20 日滾動回撤
        start_20 = max(0, t - 19)
        peak_20 = max(highs[start_20 : t + 1])
        dd_20d_pct = ((c_t - peak_20) / peak_20 * 100.0) if peak_20 > 0 else 0.0

        # 近 20 日結構低點（供初始停損使用）
        swing_low_20 = min(lows[start_20 : t + 1])

        # 量比（相對於前 20 日平均成交量）
        if t >= 1:
            vol_start = max(0, t - 20)
            prior_vols = volumes[vol_start:t]
            avg_vol_20 = (sum(prior_vols) / float(len(prior_vols))) if prior_vols else 0.0
            vol_ratio = (volumes[t] / avg_vol_20) if avg_vol_20 > 0 else 1.0
        else:
            vol_ratio = 1.0

        # ATR% 滾動 252 日百分位
        atr_pct_stats = compute_rolling_atr_pct_stats(
            atr_pct_s, t, lookback_days=252, min_required_days=20
        )

        # BIAS60 滾動 252 日 P5（供逆勢極端超跌觀察）
        bias60_pct_stats = compute_rolling_bias_percentile(
            bias60_s, t, lookback_days=252, min_required_days=60
        )

        # 市場體制分類
        reg_info = _classify_regime_at_bar(
            close_t=c_t,
            ma200_t=ma200_t,
            slope200_t=slope200_t,
            ma60_t=ma60_t,
            slope60_t=slope60_t,
            adx_t=adx_t,
            atr_pct_stats=atr_pct_stats,
            dd_20d_pct=dd_20d_pct,
        )
        regime = reg_info["regime"]

        # 多因子共振進場訊號
        is_up_day = c_t > c_prev
        signal = "HOLD"
        entry_type: Optional[str] = None
        is_counter_trend = False
        factors: Dict[str, bool] = {}
        entry_rationale = "目前未滿足任何進場共振條件。"

        if regime == "BULL_TREND":
            near_ma20 = (
                ma20_t is not None
                and atr_t is not None
                and (-1.5 * atr_t <= (c_t - ma20_t) <= 0.5 * atr_t)
            )
            touched_ma60 = (
                ma60_t is not None
                and atr_t is not None
                and (
                    (l_t <= ma60_t <= h_t)
                    or (abs(c_t - ma60_t) <= 0.5 * atr_t)
                )
            )
            rsi_ok = rsi_t is not None and (35.0 <= rsi_t <= 58.0)
            vol_ok = vol_ratio <= 2.5
            factors = {
                "near_ma20_support": bool(near_ma20),
                "touched_ma60_support": bool(touched_ma60),
                "rsi14_in_35_58": bool(rsi_ok),
                "close_up_today": bool(is_up_day),
                "vol_ratio_le_2_5": bool(vol_ok),
            }
            if (near_ma20 or touched_ma60) and rsi_ok and is_up_day and vol_ok:
                signal = "BUY"
                entry_type = "BULL_PULLBACK"
                sup_label = "MA20" if near_ma20 else "MA60"
                entry_rationale = (
                    f"多頭體制拉回 {sup_label} 支撐且共振確認："
                    f"RSI14={rsi_t:.1f} (35~58)、當日收紅、量比={vol_ratio:.2f} (<=2.5)。"
                )
        elif regime == "RANGE_CONSOLIDATION":
            touched_bb_low_prev = (
                bb_low_prev is not None and (l_prev <= bb_low_prev or c_prev <= bb_low_prev)
            )
            touched_bb_low_curr = bb_low_t is not None and (l_t <= bb_low_t or c_t <= bb_low_t)
            rsi_oversold = rsi_t is not None and rsi_t <= 32.0
            factors = {
                "touched_bb_lower": bool(touched_bb_low_prev or touched_bb_low_curr),
                "rsi14_le_32": bool(rsi_oversold),
                "close_up_today": bool(is_up_day),
            }
            if (touched_bb_low_prev or touched_bb_low_curr or rsi_oversold) and is_up_day:
                signal = "BUY"
                entry_type = "RANGE_MEAN_REVERSION"
                trig_src = "布林下軌 BB(20,2)" if (touched_bb_low_prev or touched_bb_low_curr) else f"RSI14={rsi_t:.1f}<=32"
                entry_rationale = f"盤整均值回歸確認：觸及 {trig_src} 後當日收紅止跌。"
        elif regime in ("BEAR_TREND", "HIGH_VOL_CRISIS"):
            rsi_extreme = rsi_t is not None and rsi_t <= 22.0
            bias60_p5_extreme = bool(
                bias60_pct_stats.get("status") in ("OK", "PARTIAL_WARMUP_OK")
                and bias60_pct_stats.get("is_extreme_negative_p5")
            )
            factors = {
                "regime_blocks_standard_buy": True,
                "rsi14_le_22": bool(rsi_extreme),
                "bias60_le_p5": bool(bias60_p5_extreme),
            }
            if rsi_extreme and bias60_p5_extreme:
                signal = "COUNTER_TREND_WATCH"
                entry_type = "COUNTER_TREND_EXTREME_OVERSOLD"
                is_counter_trend = True
                entry_rationale = (
                    f"⚠️ 逆勢高風險觀察（嚴禁自動判定翻多）：{regime} 體制禁止標準買訊，"
                    f"惟 RSI14={rsi_t:.1f}<=22 且 BIAS60={bias60_pct_stats.get('current_bias_pct')}%<=P5。"
                )
            else:
                signal = "NO_ENTRY_REGIME_FILTER"
                entry_rationale = f"體制濾網攔截：{regime} 期間禁止發出標準買進訊號，避免空頭接刀。"

        daily_signals.append({
            "date": active_records[t]["Date"],
            "close": round_twd(c_t, 2),
            "high": round_twd(h_t, 2),
            "low": round_twd(l_t, 2),
            "regime": regime,
            "regime_ma_fallback": reg_info["regime_ma_fallback"],
            "reference_ma_window": reg_info["reference_ma_window"],
            "reference_ma_value": reg_info["reference_ma_value"],
            "slope_pct": reg_info["slope_pct"],
            "is_transition_zone": reg_info["is_transition_zone"],
            "regime_rationale_zh": reg_info["rationale_zh"],
            "signal": signal,
            "entry_type": entry_type,
            "is_counter_trend_high_risk": is_counter_trend,
            "factors": factors,
            "entry_rationale_zh": entry_rationale,
            "atr14": round_twd(atr_t, 4) if atr_t is not None else None,
            "atr14_raw": atr_t,
            "atr_pct": round_twd(atr_pct_t, 3) if atr_pct_t is not None else None,
            "atr_pct_percentile_rank": atr_pct_stats.get("percentile_rank"),
            "atr_pct_p85": atr_pct_stats.get("p85_threshold"),
            "atr_pct_p90": atr_pct_stats.get("p90_threshold"),
            "atr_pct_status": atr_pct_stats.get("status"),
            "adx14": round_twd(adx_t, 2) if adx_t is not None else None,
            "rsi14": round_twd(rsi_t, 2) if rsi_t is not None else None,
            "ma20": round_twd(ma20_t, 2) if ma20_t is not None else None,
            "ma60": round_twd(ma60_t, 2) if ma60_t is not None else None,
            "ma60_raw": ma60_t,
            "ma200": round_twd(ma200_t, 2) if ma200_t is not None else None,
            "bb_upper": round_twd(bb_upper_s[t], 2) if bb_upper_s[t] is not None else None,
            "bb_middle": round_twd(bb_mid_s[t], 2) if bb_mid_s[t] is not None else None,
            "bb_lower": round_twd(bb_low_t, 2) if bb_low_t is not None else None,
            "bias60": round_twd(bias60_s[t], 2) if bias60_s[t] is not None else None,
            "bias60_p5": bias60_pct_stats.get("p5_threshold_pct"),
            "vol_ratio": round_twd(vol_ratio, 2),
            "rolling_20d_drawdown_pct": round_twd(dd_20d_pct, 2),
            "swing_low_20": round_twd(swing_low_20, 2),
            "consecutive_days_below_ma60": consec_below_ma60,
        })

    latest = daily_signals[-1]
    latest_close = float(closes[-1])
    latest_atr_raw = latest["atr14_raw"]

    init_stop = compute_initial_hard_stop(
        entry_price=latest_close,
        atr14=latest_atr_raw,
        swing_low_20=latest["swing_low_20"],
        atr_stop_mult=atr_stop_mult,
    )
    chandelier_trigger_profit = (
        round_twd(chandelier_activation_mult * latest_atr_raw, 2)
        if latest_atr_raw is not None
        else None
    )
    chandelier_trigger_price = (
        round_twd(latest_close + chandelier_activation_mult * latest_atr_raw, 2)
        if latest_atr_raw is not None
        else None
    )

    etf_protection_note = (
        f"長期市值型 ETF 保護原則（{clean_code}）：絕不因單一技術訊號或體制轉弱而建議全部出清核心部位，"
        "僅暫停單筆加碼或調節超額波段部位。"
        if is_core_etf
        else "個股部位嚴格執行初始硬性停損、Chandelier 移動停利與空頭連續 3 日破 MA60 出場紀律。"
    )

    return {
        "status": "OK",
        "engine_version": "8.0.0",
        "ticker": f"{clean_code}.TW",
        "code": clean_code,
        "asset_type": resolved_asset_type,
        "is_core_etf": is_core_etf,
        "never_full_liquidation_on_single_tech_signal": bool(is_core_etf),
        "as_of_date": latest["date"],
        "valid_trading_days": n,
        "data_quality": q_meta,
        "latest_price": latest["close"],
        "regime": {
            "current": latest["regime"],
            "label_zh": REGIME_LABELS_ZH[latest["regime"]],
            "regime_ma_fallback": latest["regime_ma_fallback"],
            "reference_ma_window": latest["reference_ma_window"],
            "reference_ma_value": latest["reference_ma_value"],
            "slope_pct": latest["slope_pct"],
            "adx14": latest["adx14"],
            "atr14": round_twd(latest_atr_raw, 2) if latest_atr_raw is not None else None,
            "atr_pct": latest["atr_pct"],
            "atr_pct_percentile_rank": latest["atr_pct_percentile_rank"],
            "atr_pct_p85": latest["atr_pct_p85"],
            "atr_pct_p90": latest["atr_pct_p90"],
            "atr_pct_status": latest["atr_pct_status"],
            "rolling_20d_drawdown_pct": latest["rolling_20d_drawdown_pct"],
            "is_transition_zone": latest["is_transition_zone"],
            "rationale_zh": latest["regime_rationale_zh"],
        },
        "entry_signal": {
            "signal": latest["signal"],
            "entry_type": latest["entry_type"],
            "label_zh": SIGNAL_LABELS_ZH[latest["signal"]],
            "is_counter_trend_high_risk": latest["is_counter_trend_high_risk"],
            "factors": latest["factors"],
            "rationale_zh": latest["entry_rationale_zh"],
        },
        "exit_framework": {
            "atr_stop_mult": atr_stop_mult,
            "initial_hard_stop": init_stop["initial_stop_price"],
            "atr_stop_candidate": init_stop["atr_stop_price"],
            "swing_low_20": init_stop["swing_low_20"],
            "initial_stop_rule_zh": init_stop["rule_zh"],
            "chandelier_activation_mult": chandelier_activation_mult,
            "chandelier_trail_mult": chandelier_trail_mult,
            "chandelier_activation_profit_twd": chandelier_trigger_profit,
            "chandelier_activation_price": chandelier_trigger_price,
            "regime_exit_rule_zh": "體制轉為 BEAR_TREND 且收盤連續 3 日跌破 MA60 時觸發體制出場。",
            "never_full_liquidation_on_single_tech_signal": bool(is_core_etf),
            "etf_protection_note_zh": etf_protection_note,
        },
        "indicators": {
            "ma20": latest["ma20"],
            "ma60": latest["ma60"],
            "ma200": latest["ma200"],
            "rsi14": latest["rsi14"],
            "bb_upper": latest["bb_upper"],
            "bb_middle": latest["bb_middle"],
            "bb_lower": latest["bb_lower"],
            "bias60": latest["bias60"],
            "bias60_p5": latest["bias60_p5"],
            "vol_ratio": latest["vol_ratio"],
            "adx14": latest["adx14"],
            "atr14": round_twd(latest_atr_raw, 2) if latest_atr_raw is not None else None,
            "atr_pct": latest["atr_pct"],
            "consecutive_days_below_ma60": latest["consecutive_days_below_ma60"],
        },
        "daily_signals": daily_signals,
    }
