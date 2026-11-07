"""
granville_engine.py — 葛蘭碧八大法則 (Granville's Eight Rules) 計算引擎、均線趨勢與動態乖離率模組
涵蓋：
1. 均線系統：MA20 (短期)、MA60 (中期)、MA120 (中長期)、MA200 (長期，初始預設，明確揭露不宣稱200日適合所有市場)。
2. 均線斜率：Slope(N, k) = (MA_N(t) / MA_N(t-k) - 1) * 100%，預設 k = 5 個交易日，附轉平容許門檻與趨勢確認天數。
3. 動態乖離率 (Dynamic BIAS)：
   - 同時提供 BIAS20, BIAS60, BIAS120, BIAS200。
   - 方法 A：Rolling 252 交易日歷史百分位數 (P95 / P5)，嚴格僅用截至當日 t 的過去 252 筆，不足時顯示 INSUFFICIENT_SAMPLE。
   - 方法 B：ATR14 標準化乖離 Normalized Distance = (Close - MA_N) / ATR14。
4. 葛蘭碧八大法則 (B1~B4 買進法則、S1~S4 賣出法則)：
   - 嚴格具備 6 種狀態：UNTRIGGERED (未觸發)、CANDIDATE (候選訊號)、PENDING_CONFIRMATION (待確認)、
     CONFIRMED (已確認)、INVALIDATED (失效)、HISTORICAL (歷史訊號)。
   - 絕對禁止使用未來價格資訊回填成當天已經知道的訊號（例如 B2 跌破當天僅為待確認，必須等後續收盤重新站回均線當天才能確認）。
   - B4 強制標記為「逆勢、高風險，不得自動判定趨勢翻多」。
   - S4 強制標記為「短期過熱、可評估部分獲利了結，不能直接判斷長期趨勢已反轉」。
"""

from __future__ import annotations
import math
from typing import Any, Dict, List, Optional, Tuple
from .indicators import compute_ma, round_twd, validate_and_sort_records
from .breakout_validator import evaluate_breakouts_point_in_time

SUPPORTED_MA_WINDOWS = (20, 60, 120, 200)

SIGNAL_STATUS_LABELS_ZH = {
    "UNTRIGGERED": "未觸發",
    "CANDIDATE": "候選訊號",
    "PENDING_CONFIRMATION": "待確認",
    "CONFIRMED": "已確認",
    "INVALIDATED": "失效",
    "HISTORICAL": "歷史訊號",
}

RULE_DEFINITIONS: Dict[str, Dict[str, str]] = {
    "B1": {
        "rule_id": "B1",
        "type": "BUY",
        "name_zh": "B1：趨勢反轉突破",
        "summary_zh": "均線原先下降，逐漸走平或開始上升，股價由下往上突破均線並完成收盤站穩確認。",
        "risk_note_zh": "需確認均線斜率改善與突破後持續站穩，提防假突破拉回。",
    },
    "B2": {
        "rule_id": "B2",
        "type": "BUY",
        "name_zh": "B2：上升趨勢中的假跌破",
        "summary_zh": "均線持續上升，股價短暫跌破均線後重新站回均線上方（必須於重新站回當日才可確認）。",
        "risk_note_zh": "跌破當日僅屬待確認觀察，若跌破時間過長或均線轉空則失效並轉為 S1 風險。",
    },
    "B3": {
        "rule_id": "B3",
        "type": "BUY",
        "name_zh": "B3：上升均線回測支撐",
        "summary_zh": "均線上升，股價回測均線附近動態容許區間但未有效跌破，隨後由價格重新轉強確認。",
        "risk_note_zh": "不可只因股價靠近均線就直接發出買訊，必須等待價格止跌轉強確認。",
    },
    "B4": {
        "rule_id": "B4",
        "type": "BUY",
        "name_zh": "B4：下降趨勢中的極端負乖離",
        "summary_zh": "均線仍然下降，股價遠低於均線（達歷史低百分位與 ATR 極端偏離），短線具技術反彈機會。",
        "risk_note_zh": "【逆勢、高風險】主趨勢仍向下，不得自動判定趨勢翻多，嚴格設好結構或前低停損。",
    },
    "S1": {
        "rule_id": "S1",
        "type": "SELL",
        "name_zh": "S1：趨勢轉弱跌破",
        "summary_zh": "均線由上升轉平或下降，股價向下跌破均線並確認維持於均線下方。",
        "risk_note_zh": "中期或長期趨勢轉弱訊號；對個股可評估減碼或停損，對長期市值型 ETF 則區分核心部位與波段調節。",
    },
    "S2": {
        "rule_id": "S2",
        "type": "SELL",
        "name_zh": "S2：下降趨勢中的假突破",
        "summary_zh": "均線下降，股價短暫站上均線後重新跌回均線下方（於重新跌回當日確認）。",
        "risk_note_zh": "下降趨勢未改，短暫突破站不穩屬反彈逃命或減碼訊號。",
    },
    "S3": {
        "rule_id": "S3",
        "type": "SELL",
        "name_zh": "S3：下降均線反彈遇壓",
        "summary_zh": "均線下降，股價由下方反彈至均線附近動態壓力帶，未能有效突破而再度轉弱。",
        "risk_note_zh": "均線下彎形成助跌壓力，反彈轉弱時留意波段續跌風險。",
    },
    "S4": {
        "rule_id": "S4",
        "type": "SELL",
        "name_zh": "S4：上升趨勢中的極端正乖離",
        "summary_zh": "均線仍然上升，但股價遠高於均線（達歷史高百分位與 ATR 極端正偏離），存在短期過熱或回檔風險。",
        "risk_note_zh": "【過熱、可評估部分獲利了結】僅反映短期正乖離過大，不能直接判斷長期趨勢已反轉。",
    },
}


def compute_atr14_series(records: List[Dict[str, Any]], period: int = 14) -> List[Optional[float]]:
    """
    計算 Wilder ATR-14 時間序列：
    TR_t = max(High_t - Low_t, |High_t - Close_{t-1}|, |Low_t - Close_{t-1}|)
    前 period 筆採簡單平均作為種子，後續採 Wilder 平滑：ATR_t = (ATR_{t-1} * 13 + TR_t) / 14
    """
    n = len(records)
    if n == 0:
        return []
    tr_list: List[float] = []
    for i, r in enumerate(records):
        h = float(r.get("High") or r["Close"])
        l_val = float(r.get("Low") or r["Close"])
        if i == 0:
            tr = max(0.0, h - l_val)
        else:
            prev_c = float(records[i - 1]["Close"])
            tr = max(h - l_val, abs(h - prev_c), abs(l_val - prev_c))
        tr_list.append(tr)

    atr_series: List[Optional[float]] = [None] * n
    if n < period:
        return atr_series

    seed_atr = sum(tr_list[:period]) / float(period)
    atr_series[period - 1] = seed_atr
    curr_atr = seed_atr
    for i in range(period, n):
        curr_atr = (curr_atr * (period - 1) + tr_list[i]) / float(period)
        atr_series[i] = curr_atr
    return atr_series


def compute_ma_and_bias_series(
    closes: List[float],
    window: int,
    slope_lookback_k: int = 5,
) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """
    計算指定均線週期 window 之逐日：
    - ma_series: MA_N(t)
    - bias_series: BIAS_N(t) = (Close_t - MA_N(t)) / MA_N(t) * 100%
    - slope_series: Slope(N, k)_t = (MA_N(t) / MA_N(t-k) - 1) * 100%
    """
    n = len(closes)
    ma_series: List[Optional[float]] = [None] * n
    bias_series: List[Optional[float]] = [None] * n
    slope_series: List[Optional[float]] = [None] * n

    if window <= 0 or n < window:
        return ma_series, bias_series, slope_series

    running_sum = sum(closes[:window])
    ma_series[window - 1] = running_sum / float(window)
    if ma_series[window - 1] and ma_series[window - 1] > 0:
        bias_series[window - 1] = (closes[window - 1] - ma_series[window - 1]) / ma_series[window - 1] * 100.0

    for i in range(window, n):
        running_sum += closes[i] - closes[i - window]
        m_val = running_sum / float(window)
        ma_series[i] = m_val
        if m_val > 0:
            bias_series[i] = (closes[i] - m_val) / m_val * 100.0
        if i - slope_lookback_k >= window - 1:
            prev_m = ma_series[i - slope_lookback_k]
            if prev_m and prev_m > 0:
                slope_series[i] = (m_val / prev_m - 1.0) * 100.0

    return ma_series, bias_series, slope_series


def compute_rolling_bias_percentile(
    bias_series: List[Optional[float]],
    idx: int,
    lookback_days: int = 252,
    min_required_days: int = 120,
) -> Dict[str, Any]:
    """
    計算截至 idx (含) 過去 lookback_days (預設 252 個交易日) 的動態乖離率分布百分位數。
    嚴格杜絕未來資料洩漏：僅讀取 bias_series[max(0, idx - lookback_days + 1) : idx + 1]！
    若有效樣本少於 min_required_days，回傳 status = "INSUFFICIENT_SAMPLE"，不硬給極端訊號。
    同時檢測前後半段平均值差異，揭露結構變化 (structural_shift_detected)。
    """
    if idx < 0 or idx >= len(bias_series) or bias_series[idx] is None:
        return {
            "status": "INSUFFICIENT_SAMPLE",
            "sample_size": 0,
            "required_days": lookback_days,
            "current_bias_pct": None,
            "percentile_rank": None,
            "p5_threshold_pct": None,
            "p95_threshold_pct": None,
            "median_bias_pct": None,
            "is_extreme_positive_p95": False,
            "is_extreme_negative_p5": False,
            "structural_shift_detected": False,
            "structural_shift_note_zh": "樣本不足，無法評估乖離率分布結構。",
        }

    start_idx = max(0, idx - lookback_days + 1)
    valid_vals = [float(x) for x in bias_series[start_idx : idx + 1] if x is not None and math.isfinite(x)]
    sample_n = len(valid_vals)
    curr_val = float(bias_series[idx])

    if sample_n < min_required_days:
        return {
            "status": "INSUFFICIENT_SAMPLE",
            "sample_size": sample_n,
            "required_days": lookback_days,
            "min_required_days": min_required_days,
            "current_bias_pct": round_twd(curr_val, 2),
            "percentile_rank": None,
            "p5_threshold_pct": None,
            "p95_threshold_pct": None,
            "median_bias_pct": None,
            "is_extreme_positive_p95": False,
            "is_extreme_negative_p5": False,
            "structural_shift_detected": False,
            "structural_shift_note_zh": f"有效乖離率歷史樣本僅 {sample_n} 筆（少於最低門檻 {min_required_days} 筆），顯示「樣本不足」，不產生極端乖離訊號。",
        }

    sorted_vals = sorted(valid_vals)

    def _get_quantile(q: float) -> float:
        pos = q * (sample_n - 1)
        lo = int(math.floor(pos))
        hi = int(math.ceil(pos))
        if lo == hi:
            return sorted_vals[lo]
        frac = pos - lo
        return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac

    p5 = _get_quantile(0.05)
    p50 = _get_quantile(0.50)
    p95 = _get_quantile(0.95)
    less_or_eq = sum(1 for v in sorted_vals if v <= curr_val)
    pct_rank = (less_or_eq / float(sample_n)) * 100.0

    # 檢查歷史分布結構變化 (比較視窗前半段與後半段之均值與標準差)
    half = sample_n // 2
    first_half = valid_vals[:half]
    second_half = valid_vals[half:]
    mean_1 = sum(first_half) / len(first_half)
    mean_2 = sum(second_half) / len(second_half)
    overall_mean = sum(valid_vals) / sample_n
    overall_std = math.sqrt(sum((v - overall_mean) ** 2 for v in valid_vals) / max(1, sample_n - 1))
    shift_detected = (overall_std > 0) and (abs(mean_2 - mean_1) > 1.2 * overall_std)
    shift_note = (
        f"注意：過去 {sample_n} 日乖離率分布存在明顯結構偏移（前半均值 {mean_1:+.2f}% vs 後半均值 {mean_2:+.2f}%），解讀歷史百分位時請搭配 ATR 標準化乖離。"
        if shift_detected
        else f"過去 {sample_n} 日乖離率分布結構穩定（中位數 {p50:+.2f}%，P5={p5:+.2f}%，P95={p95:+.2f}%）。"
    )

    is_full_252 = sample_n >= lookback_days
    return {
        "status": "OK" if is_full_252 else "PARTIAL_WARMUP_OK",
        "sample_size": sample_n,
        "required_days": lookback_days,
        "current_bias_pct": round_twd(curr_val, 2),
        "percentile_rank": round_twd(pct_rank, 1),
        "p5_threshold_pct": round_twd(p5, 2),
        "p95_threshold_pct": round_twd(p95, 2),
        "median_bias_pct": round_twd(p50, 2),
        "is_extreme_positive_p95": curr_val >= p95,
        "is_extreme_negative_p5": curr_val <= p5,
        "structural_shift_detected": shift_detected,
        "structural_shift_note_zh": shift_note,
    }


def classify_ma_slope_state(
    slope_series: List[Optional[float]],
    idx: int,
    flat_threshold_pct: float = 0.15,
    confirm_days: int = 3,
) -> Dict[str, Any]:
    """
    根據 Slope(N, k) 序列與轉平容許門檻 flat_threshold_pct、趨勢確認天數 confirm_days 判定均線趨勢方向：
    - RISING: 連續 confirm_days 日 slope > +flat_threshold_pct
    - FALLING: 連續 confirm_days 日 slope < -flat_threshold_pct
    - FLATTENING_OR_TRANSITION: 處於 [-flat_threshold_pct, +flat_threshold_pct] 容許區間，或方向改變尚未滿 confirm_days 日（避免把小幅隨機波動一律辨識成趨勢反轉）
    """
    if idx < 0 or idx >= len(slope_series) or slope_series[idx] is None:
        return {
            "direction": "INSUFFICIENT_DATA",
            "direction_zh": "資料不足",
            "slope_pct": None,
            "prev_slope_pct": None,
            "is_improving": False,
            "is_weakening": False,
        }

    curr_s = float(slope_series[idx])
    prev_s = float(slope_series[idx - 5]) if (idx >= 5 and slope_series[idx - 5] is not None) else (
        float(slope_series[idx - 1]) if (idx >= 1 and slope_series[idx - 1] is not None) else curr_s
    )

    start_c = max(0, idx - confirm_days + 1)
    recent_slopes = [float(s) for s in slope_series[start_c : idx + 1] if s is not None]

    if len(recent_slopes) >= confirm_days and all(s > flat_threshold_pct for s in recent_slopes):
        direction = "RISING"
        direction_zh = "上升趨勢 (已確認)"
    elif len(recent_slopes) >= confirm_days and all(s < -flat_threshold_pct for s in recent_slopes):
        direction = "FALLING"
        direction_zh = "下降趨勢 (已確認)"
    elif abs(curr_s) <= flat_threshold_pct:
        direction = "FLATTENING"
        direction_zh = "走平整理 (斜率容許區間內)"
    else:
        direction = "TRANSITION"
        direction_zh = "斜率轉折觀察中 (未滿確認天數)"

    return {
        "direction": direction,
        "direction_zh": direction_zh,
        "slope_pct": round_twd(curr_s, 3),
        "prev_slope_pct": round_twd(prev_s, 3),
        "is_improving": curr_s > prev_s,
        "is_weakening": curr_s < prev_s,
        "flat_threshold_pct": flat_threshold_pct,
        "confirm_days": confirm_days,
    }


def evaluate_granville_signals_timeline(
    *,
    records: List[Dict[str, Any]],
    ma_window: int = 200,
    slope_lookback_k: int = 5,
    slope_flat_threshold_pct: float = 0.15,
    trend_confirm_days: int = 3,
    breakout_confirm_days: int = 3,
    min_breakout_pct: float = 0.30,
    support_band_pct: float = 1.50,
    support_band_atr: float = 0.80,
    extreme_atr_mult: float = 2.20,
    false_break_max_days: int = 10,
    percentile_lookback: int = 252,
    as_of_idx: Optional[int] = None,
) -> Dict[str, Any]:
    """
    在時間序列 `records[:as_of_idx+1]` 上逐日無前視偏誤地運行葛蘭碧八大法則狀態機。
    保證：
    - 在任何交易日 t，所有訊號狀態僅取決於 0..t 的資料。
    - B2 跌破均線當日僅為 PENDING_CONFIRMATION，必須等重新站回均線當日才轉為 CONFIRMED。
    - S2 突破均線當日僅為 PENDING_CONFIRMATION，必須等重新跌回均線下方當日才轉為 CONFIRMED。
    - B3 / S3 靠近均線當日僅為 CANDIDATE，必須由後續轉強／轉弱 K 線確認才轉為 CONFIRMED。
    - B4 / S4 結合過去 252 日動態百分位數 (P5 / P95) 與 ATR14 標準化乖離，並附強制風險標記。
    """
    n_total = len(records)
    if n_total == 0:
        raise ValueError("K線紀錄不可為空")

    limit_idx = (n_total - 1) if as_of_idx is None else min(as_of_idx, n_total - 1)
    active_records = records[: limit_idx + 1]
    n = len(active_records)
    closes = [float(r["Close"]) for r in active_records]

    atr_series = compute_atr14_series(active_records, 14)

    # 計算四條標準均線與 BIAS20, BIAS60, BIAS120, BIAS200
    all_ma_map: Dict[int, List[Optional[float]]] = {}
    all_bias_map: Dict[int, List[Optional[float]]] = {}
    all_slope_map: Dict[int, List[Optional[float]]] = {}
    for w in SUPPORTED_MA_WINDOWS:
        m_s, b_s, sl_s = compute_ma_and_bias_series(closes, w, slope_lookback_k)
        all_ma_map[w] = m_s
        all_bias_map[w] = b_s
        all_slope_map[w] = sl_s

    if ma_window not in all_ma_map:
        m_s, b_s, sl_s = compute_ma_and_bias_series(closes, ma_window, slope_lookback_k)
        all_ma_map[ma_window] = m_s
        all_bias_map[ma_window] = b_s
        all_slope_map[ma_window] = sl_s

    ma_s = all_ma_map[ma_window]
    bias_s = all_bias_map[ma_window]
    slope_s = all_slope_map[ma_window]

    # 若資料長度不足以計算指定均線
    if n < ma_window or ma_s[-1] is None:
        rules_untriggered = {
            rid: {
                **RULE_DEFINITIONS[rid],
                "status": "UNTRIGGERED",
                "status_zh": "未觸發（歷史交易日不足以計算該期均線）",
                "trigger_date": None,
                "confirm_date": None,
                "invalidated_date": None,
                "rationale_zh": f"有效交易日僅 {n} 日，未滿 MA{ma_window} 所需之 {ma_window} 個交易日。",
                "metrics": {},
            }
            for rid in RULE_DEFINITIONS
        }
        return {
            "status": "INSUFFICIENT_HISTORY_FOR_MA",
            "as_of_date": active_records[-1]["Date"],
            "valid_trading_days": n,
            "primary_ma_window": ma_window,
            "message_zh": f"有效歷史交易日 ({n} 日) 少於 MA{ma_window} 所需天數 ({ma_window} 日)，顯示樣本不足，不強行產生八大法則訊號。",
            "rules_state": rules_untriggered,
            "historical_signals": [],
            "breakout_validation": {
                "latest_breakout": None,
                "events": [],
                "summary": {"total_crosses": 0, "confirmed_breakouts": 0, "candidate_breakouts": 0, "false_breakouts_post_hoc": 0},
            },
        }

    # 建立八大法則狀態追蹤器與歷史事件清單
    rules_state: Dict[str, Dict[str, Any]] = {
        rid: {
            **RULE_DEFINITIONS[rid],
            "status": "UNTRIGGERED",
            "status_zh": SIGNAL_STATUS_LABELS_ZH["UNTRIGGERED"],
            "trigger_date": None,
            "confirm_date": None,
            "invalidated_date": None,
            "rationale_zh": "目前未觸發此法則條件。",
            "metrics": {},
        }
        for rid in RULE_DEFINITIONS
    }

    historical_signals: List[Dict[str, Any]] = []

    # 內部狀態機變數 (逐日推進 t = ma_window .. n-1)
    b1_track: Optional[Dict[str, Any]] = None
    b2_track: Optional[Dict[str, Any]] = None
    b3_track: Optional[Dict[str, Any]] = None
    b4_track: Optional[Dict[str, Any]] = None

    s1_track: Optional[Dict[str, Any]] = None
    s2_track: Optional[Dict[str, Any]] = None
    s3_track: Optional[Dict[str, Any]] = None
    s4_track: Optional[Dict[str, Any]] = None

    start_bar = max(1, ma_window - 1)

    for t in range(start_bar, n):
        dt = active_records[t]["Date"]
        c_t = closes[t]
        c_prev = closes[t - 1]
        ma_t = ma_s[t]
        ma_prev = ma_s[t - 1]
        if ma_t is None or ma_prev is None or ma_t <= 0 or ma_prev <= 0:
            continue

        bias_t = float(bias_s[t] or 0.0)
        slope_t = slope_s[t]
        slope_prev_k = slope_s[t - slope_lookback_k] if (t - slope_lookback_k >= 0) else None
        atr_t = atr_series[t]
        norm_dist_t = ((c_t - ma_t) / atr_t) if (atr_t and atr_t > 0) else None

        cross_up = (c_prev <= ma_prev) and (c_t > ma_t)
        cross_down = (c_prev >= ma_prev) and (c_t < ma_t)

        # 判斷前期均線是否曾下降 / 上升 (供 B1 / S1 反轉突破檢查)
        prior_window_slopes = [
            float(slope_s[j])
            for j in range(max(0, t - 20), max(0, t - 1))
            if slope_s[j] is not None
        ]
        had_prior_decline = any(s < -slope_flat_threshold_pct for s in prior_window_slopes)
        had_prior_rise = any(s > slope_flat_threshold_pct for s in prior_window_slopes)
        slope_improving = (slope_t is not None) and (
            (slope_prev_k is not None and slope_t >= slope_prev_k - 0.05) or (slope_t >= -slope_flat_threshold_pct)
        )
        slope_weakening = (slope_t is not None) and (
            (slope_prev_k is not None and slope_t <= slope_prev_k + 0.05) or (slope_t <= slope_flat_threshold_pct)
        )
        is_ma_rising = (slope_t is not None) and (slope_t > slope_flat_threshold_pct)
        is_ma_falling = (slope_t is not None) and (slope_t < -slope_flat_threshold_pct)

        # ─────────────────────────── B1: 趨勢反轉突破 ───────────────────────────
        if cross_up and (had_prior_decline or (slope_t is not None and abs(slope_t) <= slope_flat_threshold_pct * 2.5)) and slope_improving:
            b1_track = {
                "rule_id": "B1",
                "trigger_idx": t,
                "trigger_date": dt,
                "trigger_price": round_twd(c_t, 2),
                "trigger_ma": round_twd(ma_t, 2),
                "prior_min_slope_pct": round_twd(min(prior_window_slopes), 3) if prior_window_slopes else None,
                "trigger_slope_pct": round_twd(slope_t, 3) if slope_t is not None else None,
                "confirm_date": None,
                "invalidated_date": None,
                "status": "PENDING_CONFIRMATION" if breakout_confirm_days > 0 else "CONFIRMED",
                "days_above": 1,
            }
            if breakout_confirm_days == 0:
                b1_track["confirm_date"] = dt
                historical_signals.append({
                    **RULE_DEFINITIONS["B1"],
                    "signal_id": f"B1-{dt}",
                    "status": "CONFIRMED",
                    "status_zh": "已確認",
                    "trigger_date": dt,
                    "confirm_date": dt,
                    "invalidated_date": None,
                    "price_at_trigger": round_twd(c_t, 2),
                    "price_at_confirm": round_twd(c_t, 2),
                    "ma_at_confirm": round_twd(ma_t, 2),
                    "bias_at_confirm_pct": round_twd(bias_t, 2),
                    "slope_at_confirm_pct": round_twd(slope_t, 3) if slope_t is not None else None,
                    "rationale_zh": f"前期均線下降後斜率改善 ({round_twd(slope_t, 3)}%)，收盤價 (${round_twd(c_t, 2)}) 由下向上突破 MA{ma_window} (${round_twd(ma_t, 2)})。",
                })
        elif b1_track is not None:
            if b1_track["status"] == "PENDING_CONFIRMATION":
                if c_t > ma_t:
                    b1_track["days_above"] += 1
                    if b1_track["days_above"] > breakout_confirm_days and bias_t >= min_breakout_pct * 0.5:
                        b1_track["status"] = "CONFIRMED"
                        b1_track["confirm_date"] = dt
                        b1_track["confirm_price"] = round_twd(c_t, 2)
                        historical_signals.append({
                            **RULE_DEFINITIONS["B1"],
                            "signal_id": f"B1-{b1_track['trigger_date']}",
                            "status": "CONFIRMED",
                            "status_zh": "已確認",
                            "trigger_date": b1_track["trigger_date"],
                            "confirm_date": dt,
                            "invalidated_date": None,
                            "price_at_trigger": b1_track["trigger_price"],
                            "price_at_confirm": round_twd(c_t, 2),
                            "ma_at_confirm": round_twd(ma_t, 2),
                            "bias_at_confirm_pct": round_twd(bias_t, 2),
                            "slope_at_confirm_pct": round_twd(slope_t, 3) if slope_t is not None else None,
                            "rationale_zh": (
                                f"於 {b1_track['trigger_date']} 由下向上突破走平/轉升之 MA{ma_window}，"
                                f"並於 {dt} 完成連續 {breakout_confirm_days} 日收盤站穩確認（收盤 ${round_twd(c_t, 2)} > 均線 ${round_twd(ma_t, 2)}，斜率 {round_twd(slope_t, 3)}%）。"
                            ),
                        })
                else:
                    b1_track["status"] = "INVALIDATED"
                    b1_track["invalidated_date"] = dt
                    b1_track["invalidation_reason_zh"] = f"突破後未滿 {breakout_confirm_days} 日即於 {dt} 收盤跌回均線下方 (${round_twd(c_t, 2)} < ${round_twd(ma_t, 2)})，突破失效。"
            elif b1_track["status"] == "CONFIRMED":
                if c_t < ma_t:
                    b1_track["status"] = "INVALIDATED"
                    b1_track["invalidated_date"] = dt
                    b1_track["invalidation_reason_zh"] = f"於 {dt} 收盤重新跌破 MA{ma_window}，原 B1 多方突破訊號結束。"
                elif t - b1_track["trigger_idx"] > 15:
                    b1_track["status"] = "HISTORICAL"

        # ─────────────────────────── B2: 上升趨勢中的假跌破 ───────────────────────────
        # 鐵律：第一次跌破當天只能標示 PENDING_CONFIRMATION，必須等後續重新站回均線當天才能確認為 B2！
        if cross_down and is_ma_rising:
            b2_track = {
                "rule_id": "B2",
                "break_below_idx": t,
                "trigger_date": dt,
                "break_below_date": dt,
                "break_below_price": round_twd(c_t, 2),
                "max_dip_pct": round_twd(bias_t, 2),
                "min_close_during_dip": round_twd(c_t, 2),
                "recovery_date": None,
                "confirm_date": None,
                "invalidated_date": None,
                "days_below_ma": 1,
                "status": "PENDING_CONFIRMATION",
            }
        elif b2_track is not None:
            if b2_track["status"] == "PENDING_CONFIRMATION":
                if c_t < ma_t:
                    b2_track["days_below_ma"] += 1
                    if bias_t < b2_track["max_dip_pct"]:
                        b2_track["max_dip_pct"] = round_twd(bias_t, 2)
                    if c_t < b2_track["min_close_during_dip"]:
                        b2_track["min_close_during_dip"] = round_twd(c_t, 2)
                    if b2_track["days_below_ma"] > false_break_max_days or is_ma_falling:
                        b2_track["status"] = "INVALIDATED"
                        b2_track["invalidated_date"] = dt
                        b2_track["invalidation_reason_zh"] = (
                            f"跌破均線已達 {b2_track['days_below_ma']} 日（超過假跌破容許天數 {false_break_max_days} 日）或均線已轉為下彎，不構成 B2 假跌破。"
                        )
                elif c_t > ma_t and (slope_t is not None and slope_t >= 0.0):
                    # 重新站回均線！在此日 (dt) 才正式確認 B2！
                    b2_track["status"] = "CONFIRMED"
                    b2_track["recovery_date"] = dt
                    b2_track["confirm_date"] = dt
                    b2_track["confirm_price"] = round_twd(c_t, 2)
                    historical_signals.append({
                        **RULE_DEFINITIONS["B2"],
                        "signal_id": f"B2-{b2_track['break_below_date']}-rec-{dt}",
                        "status": "CONFIRMED",
                        "status_zh": "已確認",
                        "trigger_date": b2_track["break_below_date"],
                        "confirm_date": dt,
                        "invalidated_date": None,
                        "price_at_trigger": b2_track["break_below_price"],
                        "price_at_confirm": round_twd(c_t, 2),
                        "ma_at_confirm": round_twd(ma_t, 2),
                        "bias_at_confirm_pct": round_twd(bias_t, 2),
                        "slope_at_confirm_pct": round_twd(slope_t, 3) if slope_t is not None else None,
                        "dip_metrics": {
                            "break_below_date": b2_track["break_below_date"],
                            "max_dip_pct": b2_track["max_dip_pct"],
                            "recovery_date": dt,
                            "trading_days_below": b2_track["days_below_ma"],
                        },
                        "rationale_zh": (
                            f"MA{ma_window} 維持上升（斜率 {round_twd(slope_t, 3)}%），股價於 {b2_track['break_below_date']} 短暫跌破均線"
                            f"（最大負乖離 {b2_track['max_dip_pct']}%，共 {b2_track['days_below_ma']} 個交易日），"
                            f"並於 {dt} 收盤 (${round_twd(c_t, 2)}) 重新站回均線 (${round_twd(ma_t, 2)}) 之上確認 B2 假跌破買訊。"
                        ),
                    })
                else:
                    b2_track["status"] = "INVALIDATED"
                    b2_track["invalidated_date"] = dt
            elif b2_track["status"] == "CONFIRMED":
                if c_t < ma_t:
                    b2_track["status"] = "INVALIDATED"
                    b2_track["invalidated_date"] = dt
                elif t - b2_track["break_below_idx"] > 15:
                    b2_track["status"] = "HISTORICAL"

        # ─────────────────────────── B3: 上升均線回測支撐 ───────────────────────────
        # 鐵律：靠近均線時僅列為 CANDIDATE，必須由隨後價格重新轉強確認，避免只因靠近均線就發買訊！
        in_support_zone = (
            is_ma_rising
            and (c_t >= ma_t)
            and (
                (0.0 <= bias_t <= support_band_pct)
                or (norm_dist_t is not None and 0.0 <= norm_dist_t <= support_band_atr)
            )
        )
        prev_bias = float(bias_s[t - 1] or 0.0)
        if in_support_zone and (prev_bias > bias_t or (b3_track is None or b3_track["status"] in ("INVALIDATED", "HISTORICAL"))):
            if b3_track is None or b3_track["status"] in ("INVALIDATED", "HISTORICAL", "CONFIRMED"):
                b3_track = {
                    "rule_id": "B3",
                    "test_idx": t,
                    "trigger_date": dt,
                    "test_low_close": round_twd(c_t, 2),
                    "min_bias_pct": round_twd(bias_t, 2),
                    "confirm_date": None,
                    "invalidated_date": None,
                    "status": "CANDIDATE",
                }
            else:
                b3_track["min_bias_pct"] = min(b3_track["min_bias_pct"], round_twd(bias_t, 2))
                b3_track["test_low_close"] = min(b3_track["test_low_close"], round_twd(c_t, 2))
        elif b3_track is not None:
            if b3_track["status"] in ("CANDIDATE", "PENDING_CONFIRMATION"):
                if c_t < ma_t or not is_ma_rising:
                    b3_track["status"] = "INVALIDATED"
                    b3_track["invalidated_date"] = dt
                    b3_track["invalidation_reason_zh"] = f"於 {dt} 收盤跌破上升均線或均線失去上升斜率，回測支撐失敗。"
                elif c_t > c_prev and bias_t > b3_track["min_bias_pct"] + 0.25 and c_t > float(active_records[t - 1].get("High") or c_prev):
                    b3_track["status"] = "CONFIRMED"
                    b3_track["confirm_date"] = dt
                    b3_track["confirm_price"] = round_twd(c_t, 2)
                    historical_signals.append({
                        **RULE_DEFINITIONS["B3"],
                        "signal_id": f"B3-{b3_track['trigger_date']}-conf-{dt}",
                        "status": "CONFIRMED",
                        "status_zh": "已確認",
                        "trigger_date": b3_track["trigger_date"],
                        "confirm_date": dt,
                        "invalidated_date": None,
                        "price_at_trigger": b3_track["test_low_close"],
                        "price_at_confirm": round_twd(c_t, 2),
                        "ma_at_confirm": round_twd(ma_t, 2),
                        "bias_at_confirm_pct": round_twd(bias_t, 2),
                        "slope_at_confirm_pct": round_twd(slope_t, 3) if slope_t is not None else None,
                        "rationale_zh": (
                            f"MA{ma_window} 上升（斜率 {round_twd(slope_t, 3)}%），股價於 {b3_track['trigger_date']} 回測均線支撐帶"
                            f"（最低正乖離 {b3_track['min_bias_pct']}%，未跌破均線），並於 {dt} 收盤轉強突破前日高點 (${round_twd(c_t, 2)}) 確認 B3 支撐買訊。"
                        ),
                    })
                elif t - b3_track["test_idx"] > 10:
                    b3_track["status"] = "INVALIDATED"
                    b3_track["invalidated_date"] = dt
            elif b3_track["status"] == "CONFIRMED":
                if c_t < ma_t:
                    b3_track["status"] = "INVALIDATED"
                    b3_track["invalidated_date"] = dt
                elif t - b3_track["test_idx"] > 12:
                    b3_track["status"] = "HISTORICAL"

        # ─────────────────────────── B4 / S4: 動態極端乖離判定 ───────────────────────────
        pct_info_t = compute_rolling_bias_percentile(bias_s, t, lookback_days=percentile_lookback, min_required_days=60)
        has_pct_sample = pct_info_t["status"] in ("OK", "PARTIAL_WARMUP_OK")

        is_extreme_neg = has_pct_sample and (
            pct_info_t["is_extreme_negative_p5"]
            or (norm_dist_t is not None and norm_dist_t <= -extreme_atr_mult)
        )
        is_extreme_pos = has_pct_sample and (
            pct_info_t["is_extreme_positive_p95"]
            or (norm_dist_t is not None and norm_dist_t >= extreme_atr_mult)
        )

        # B4: 下降趨勢中的極端負乖離 (強制標記：逆勢、高風險，不得自動判定趨勢翻多)
        if is_ma_falling and c_t < ma_t and is_extreme_neg and (c_t <= c_prev or b4_track is None or b4_track["status"] in ("INVALIDATED", "HISTORICAL", "CONFIRMED")):
            if b4_track is None or b4_track["status"] in ("INVALIDATED", "HISTORICAL", "CONFIRMED"):
                b4_track = {
                    "rule_id": "B4",
                    "trigger_idx": t,
                    "trigger_date": dt,
                    "extreme_low_close": round_twd(c_t, 2),
                    "extreme_bias_pct": round_twd(bias_t, 2),
                    "extreme_norm_atr": round_twd(norm_dist_t, 2) if norm_dist_t is not None else None,
                    "p5_at_trigger": pct_info_t["p5_threshold_pct"],
                    "confirm_date": None,
                    "invalidated_date": None,
                    "status": "CANDIDATE",
                }
            else:
                if bias_t < b4_track["extreme_bias_pct"]:
                    b4_track["extreme_bias_pct"] = round_twd(bias_t, 2)
                if c_t < b4_track["extreme_low_close"]:
                    b4_track["extreme_low_close"] = round_twd(c_t, 2)
        elif b4_track is not None and b4_track["status"] in ("CANDIDATE", "PENDING_CONFIRMATION"):
            if c_t > c_prev and c_t > b4_track["extreme_low_close"] and c_t < ma_t:
                b4_track["status"] = "CONFIRMED"
                b4_track["confirm_date"] = dt
                b4_track["confirm_price"] = round_twd(c_t, 2)
                historical_signals.append({
                    **RULE_DEFINITIONS["B4"],
                    "signal_id": f"B4-{b4_track['trigger_date']}-conf-{dt}",
                    "status": "CONFIRMED",
                    "status_zh": "已確認（逆勢・高風險）",
                    "is_counter_trend_high_risk": True,
                    "mandatory_warning_zh": "⚠️ 逆勢、高風險：目前長期均線仍然下降，此訊號僅代表極端負乖離後之短線反彈機會，不得自動判定趨勢翻多！",
                    "trigger_date": b4_track["trigger_date"],
                    "confirm_date": dt,
                    "invalidated_date": None,
                    "price_at_trigger": b4_track["extreme_low_close"],
                    "price_at_confirm": round_twd(c_t, 2),
                    "ma_at_confirm": round_twd(ma_t, 2),
                    "bias_at_confirm_pct": round_twd(bias_t, 2),
                    "slope_at_confirm_pct": round_twd(slope_t, 3) if slope_t is not None else None,
                    "rationale_zh": (
                        f"【逆勢・高風險】MA{ma_window} 仍處於下降趨勢（斜率 {round_twd(slope_t, 3)}%），"
                        f"股價於 {b4_track['trigger_date']} 出現極端負乖離 ({b4_track['extreme_bias_pct']}%，低於歷史P5門檻 {b4_track['p5_at_trigger']}% / ATR距離 {b4_track['extreme_norm_atr']})，"
                        f"並於 {dt} 出現止跌反彈收盤確認 (${round_twd(c_t, 2)})。注意：主趨勢尚未翻多。"
                    ),
                })
            elif c_t < b4_track["extreme_low_close"]:
                b4_track["extreme_low_close"] = round_twd(c_t, 2)
                b4_track["extreme_bias_pct"] = min(b4_track["extreme_bias_pct"], round_twd(bias_t, 2))
        elif b4_track is not None and b4_track["status"] == "CONFIRMED":
            if c_t < b4_track["extreme_low_close"]:
                b4_track["status"] = "INVALIDATED"
                b4_track["invalidated_date"] = dt
            elif c_t >= ma_t or (t - b4_track["trigger_idx"] > 12):
                b4_track["status"] = "HISTORICAL"

        # ─────────────────────────── S1: 趨勢轉弱跌破 ───────────────────────────
        if cross_down and (had_prior_rise or (slope_t is not None and abs(slope_t) <= slope_flat_threshold_pct * 2.5)) and slope_weakening:
            s1_track = {
                "rule_id": "S1",
                "trigger_idx": t,
                "trigger_date": dt,
                "trigger_price": round_twd(c_t, 2),
                "trigger_ma": round_twd(ma_t, 2),
                "trigger_slope_pct": round_twd(slope_t, 3) if slope_t is not None else None,
                "confirm_date": None,
                "invalidated_date": None,
                "status": "PENDING_CONFIRMATION" if breakout_confirm_days > 0 else "CONFIRMED",
                "days_below": 1,
            }
        elif s1_track is not None:
            if s1_track["status"] == "PENDING_CONFIRMATION":
                if c_t < ma_t:
                    s1_track["days_below"] += 1
                    if s1_track["days_below"] > breakout_confirm_days and abs(bias_t) >= min_breakout_pct * 0.5:
                        s1_track["status"] = "CONFIRMED"
                        s1_track["confirm_date"] = dt
                        s1_track["confirm_price"] = round_twd(c_t, 2)
                        historical_signals.append({
                            **RULE_DEFINITIONS["S1"],
                            "signal_id": f"S1-{s1_track['trigger_date']}",
                            "status": "CONFIRMED",
                            "status_zh": "已確認",
                            "trigger_date": s1_track["trigger_date"],
                            "confirm_date": dt,
                            "invalidated_date": None,
                            "price_at_trigger": s1_track["trigger_price"],
                            "price_at_confirm": round_twd(c_t, 2),
                            "ma_at_confirm": round_twd(ma_t, 2),
                            "bias_at_confirm_pct": round_twd(bias_t, 2),
                            "slope_at_confirm_pct": round_twd(slope_t, 3) if slope_t is not None else None,
                            "rationale_zh": (
                                f"MA{ma_window} 由上升轉平或下彎（斜率 {round_twd(slope_t, 3)}%），股價於 {s1_track['trigger_date']} 向下跌破均線，"
                                f"並於 {dt} 完成連續 {breakout_confirm_days} 日收盤維持均線下方確認。"
                            ),
                        })
                else:
                    s1_track["status"] = "INVALIDATED"
                    s1_track["invalidated_date"] = dt
            elif s1_track["status"] == "CONFIRMED":
                if c_t > ma_t:
                    s1_track["status"] = "INVALIDATED"
                    s1_track["invalidated_date"] = dt
                elif t - s1_track["trigger_idx"] > 15:
                    s1_track["status"] = "HISTORICAL"

        # ─────────────────────────── S2: 下降趨勢中的假突破 ───────────────────────────
        if cross_up and is_ma_falling:
            s2_track = {
                "rule_id": "S2",
                "break_above_idx": t,
                "trigger_date": dt,
                "break_above_date": dt,
                "break_above_price": round_twd(c_t, 2),
                "max_pop_pct": round_twd(bias_t, 2),
                "confirm_date": None,
                "invalidated_date": None,
                "days_above_ma": 1,
                "status": "PENDING_CONFIRMATION",
            }
        elif s2_track is not None:
            if s2_track["status"] == "PENDING_CONFIRMATION":
                if c_t > ma_t:
                    s2_track["days_above_ma"] += 1
                    if bias_t > s2_track["max_pop_pct"]:
                        s2_track["max_pop_pct"] = round_twd(bias_t, 2)
                    if s2_track["days_above_ma"] > false_break_max_days or is_ma_rising:
                        s2_track["status"] = "INVALIDATED"
                        s2_track["invalidated_date"] = dt
                elif c_t < ma_t and (slope_t is not None and slope_t <= 0.0):
                    s2_track["status"] = "CONFIRMED"
                    s2_track["confirm_date"] = dt
                    s2_track["confirm_price"] = round_twd(c_t, 2)
                    historical_signals.append({
                        **RULE_DEFINITIONS["S2"],
                        "signal_id": f"S2-{s2_track['break_above_date']}-drop-{dt}",
                        "status": "CONFIRMED",
                        "status_zh": "已確認",
                        "trigger_date": s2_track["break_above_date"],
                        "confirm_date": dt,
                        "invalidated_date": None,
                        "price_at_trigger": s2_track["break_above_price"],
                        "price_at_confirm": round_twd(c_t, 2),
                        "ma_at_confirm": round_twd(ma_t, 2),
                        "bias_at_confirm_pct": round_twd(bias_t, 2),
                        "slope_at_confirm_pct": round_twd(slope_t, 3) if slope_t is not None else None,
                        "rationale_zh": (
                            f"MA{ma_window} 維持下降（斜率 {round_twd(slope_t, 3)}%），股價於 {s2_track['break_above_date']} 短暫站上均線"
                            f"（最大正乖離 +{s2_track['max_pop_pct']}%，共 {s2_track['days_above_ma']} 日），"
                            f"於 {dt} 重新跌回均線下方 (${round_twd(c_t, 2)} < ${round_twd(ma_t, 2)}) 確認 S2 假突破賣訊。"
                        ),
                    })
            elif s2_track["status"] == "CONFIRMED":
                if c_t > ma_t:
                    s2_track["status"] = "INVALIDATED"
                    s2_track["invalidated_date"] = dt
                elif t - s2_track["break_above_idx"] > 15:
                    s2_track["status"] = "HISTORICAL"

        # ─────────────────────────── S3: 下降均線反彈遇壓 ───────────────────────────
        in_resistance_zone = (
            is_ma_falling
            and (c_t <= ma_t)
            and (
                (-support_band_pct <= bias_t <= 0.0)
                or (norm_dist_t is not None and -support_band_atr <= norm_dist_t <= 0.0)
            )
        )
        if in_resistance_zone and (prev_bias < bias_t or (s3_track is None or s3_track["status"] in ("INVALIDATED", "HISTORICAL"))):
            if s3_track is None or s3_track["status"] in ("INVALIDATED", "HISTORICAL", "CONFIRMED"):
                s3_track = {
                    "rule_id": "S3",
                    "test_idx": t,
                    "trigger_date": dt,
                    "test_high_close": round_twd(c_t, 2),
                    "max_bias_pct": round_twd(bias_t, 2),
                    "confirm_date": None,
                    "invalidated_date": None,
                    "status": "CANDIDATE",
                }
            else:
                s3_track["max_bias_pct"] = max(s3_track["max_bias_pct"], round_twd(bias_t, 2))
                s3_track["test_high_close"] = max(s3_track["test_high_close"], round_twd(c_t, 2))
        elif s3_track is not None:
            if s3_track["status"] in ("CANDIDATE", "PENDING_CONFIRMATION"):
                if c_t > ma_t or not is_ma_falling:
                    s3_track["status"] = "INVALIDATED"
                    s3_track["invalidated_date"] = dt
                elif c_t < c_prev and bias_t < s3_track["max_bias_pct"] - 0.25 and c_t < float(active_records[t - 1].get("Low") or c_prev):
                    s3_track["status"] = "CONFIRMED"
                    s3_track["confirm_date"] = dt
                    s3_track["confirm_price"] = round_twd(c_t, 2)
                    historical_signals.append({
                        **RULE_DEFINITIONS["S3"],
                        "signal_id": f"S3-{s3_track['trigger_date']}-conf-{dt}",
                        "status": "CONFIRMED",
                        "status_zh": "已確認",
                        "trigger_date": s3_track["trigger_date"],
                        "confirm_date": dt,
                        "invalidated_date": None,
                        "price_at_trigger": s3_track["test_high_close"],
                        "price_at_confirm": round_twd(c_t, 2),
                        "ma_at_confirm": round_twd(ma_t, 2),
                        "bias_at_confirm_pct": round_twd(bias_t, 2),
                        "slope_at_confirm_pct": round_twd(slope_t, 3) if slope_t is not None else None,
                        "rationale_zh": (
                            f"MA{ma_window} 下降（斜率 {round_twd(slope_t, 3)}%），股價於 {s3_track['trigger_date']} 反彈接近均線下緣壓力帶"
                            f"（最高乖離 {s3_track['max_bias_pct']}%，未突破均線），並於 {dt} 收盤轉弱跌破前日低點 (${round_twd(c_t, 2)}) 確認 S3 遇壓訊號。"
                        ),
                    })
                elif t - s3_track["test_idx"] > 10:
                    s3_track["status"] = "INVALIDATED"
                    s3_track["invalidated_date"] = dt
            elif s3_track["status"] == "CONFIRMED":
                if c_t > ma_t:
                    s3_track["status"] = "INVALIDATED"
                    s3_track["invalidated_date"] = dt
                elif t - s3_track["test_idx"] > 12:
                    s3_track["status"] = "HISTORICAL"

        # ─────────────────────────── S4: 上升趨勢中的極端正乖離 ───────────────────────────
        # 鐵律：只能標示「過熱、可評估部分獲利了結」，不能直接判斷長期趨勢已反轉！
        if is_ma_rising and c_t > ma_t and is_extreme_pos:
            if s4_track is None or s4_track["status"] in ("INVALIDATED", "HISTORICAL"):
                s4_track = {
                    "rule_id": "S4",
                    "trigger_idx": t,
                    "trigger_date": dt,
                    "extreme_high_close": round_twd(c_t, 2),
                    "extreme_bias_pct": round_twd(bias_t, 2),
                    "extreme_norm_atr": round_twd(norm_dist_t, 2) if norm_dist_t is not None else None,
                    "p95_at_trigger": pct_info_t["p95_threshold_pct"],
                    "confirm_date": dt,
                    "invalidated_date": None,
                    "status": "CONFIRMED",
                }
                historical_signals.append({
                    **RULE_DEFINITIONS["S4"],
                    "signal_id": f"S4-{dt}",
                    "status": "CONFIRMED",
                    "status_zh": "已確認（過熱・可評估部分獲利了結）",
                    "is_overheated_not_reversal": True,
                    "mandatory_warning_zh": "🌡️ 過熱、可評估部分獲利了結：目前長期均線仍然上升，此訊號僅提示短期正乖離過大風險，不能直接判斷長期趨勢已反轉！",
                    "trigger_date": dt,
                    "confirm_date": dt,
                    "invalidated_date": None,
                    "price_at_trigger": round_twd(c_t, 2),
                    "price_at_confirm": round_twd(c_t, 2),
                    "ma_at_confirm": round_twd(ma_t, 2),
                    "bias_at_confirm_pct": round_twd(bias_t, 2),
                    "slope_at_confirm_pct": round_twd(slope_t, 3) if slope_t is not None else None,
                    "rationale_zh": (
                        f"【過熱・非長期趨勢反轉】MA{ma_window} 維持上升（斜率 {round_twd(slope_t, 3)}%），"
                        f"但股價於 {dt} 正乖離達 +{round_twd(bias_t, 2)}%（高於歷史P95門檻 +{pct_info_t['p95_threshold_pct']}% / ATR距離 +{round_twd(norm_dist_t, 2) if norm_dist_t is not None else '--'}），"
                        "存在短期過熱回檔風險，可評估部分獲利了結或暫停追高，惟長期上升趨勢尚未反轉。"
                    ),
                })
            else:
                if bias_t > s4_track["extreme_bias_pct"]:
                    s4_track["extreme_bias_pct"] = round_twd(bias_t, 2)
                    s4_track["extreme_high_close"] = round_twd(c_t, 2)
        elif s4_track is not None and s4_track["status"] == "CONFIRMED":
            if not is_extreme_pos and (t - s4_track["trigger_idx"] > 5):
                s4_track["status"] = "HISTORICAL"

    # 將最新追蹤器狀態寫入 rules_state
    track_map = {
        "B1": b1_track,
        "B2": b2_track,
        "B3": b3_track,
        "B4": b4_track,
        "S1": s1_track,
        "S2": s2_track,
        "S3": s3_track,
        "S4": s4_track,
    }

    for rid, tr in track_map.items():
        if tr is None:
            continue
        st = tr["status"]
        rules_state[rid]["status"] = st
        rules_state[rid]["status_zh"] = SIGNAL_STATUS_LABELS_ZH.get(st, st)
        rules_state[rid]["trigger_date"] = tr.get("trigger_date")
        rules_state[rid]["confirm_date"] = tr.get("confirm_date")
        rules_state[rid]["invalidated_date"] = tr.get("invalidated_date")
        rules_state[rid]["metrics"] = {k: v for k, v in tr.items() if k not in ("rule_id", "status")}

        # 組裝當下狀態說明
        if st == "PENDING_CONFIRMATION":
            if rid == "B2":
                rules_state[rid]["rationale_zh"] = (
                    f"於 {tr['break_below_date']} 收盤跌破上升中之 MA{ma_window}（目前累計跌破 {tr['days_below_ma']} 日，最大跌破幅度 {tr['max_dip_pct']}%）；"
                    "依零前視偏誤原則，必須等待後續收盤重新站回均線之上才能確認為 B2 假跌破。"
                )
            elif rid == "S2":
                rules_state[rid]["rationale_zh"] = (
                    f"於 {tr['break_above_date']} 收盤突破下降中之 MA{ma_window}（目前累計站上 {tr['days_above_ma']} 日，最大幅度 +{tr['max_pop_pct']}%）；"
                    "必須等待後續收盤重新跌回均線下方才能確認為 S2 假突破。"
                )
            elif rid in ("B1", "S1"):
                d_cnt = tr.get("days_above") or tr.get("days_below") or 1
                rules_state[rid]["rationale_zh"] = (
                    f"於 {tr['trigger_date']} 穿越 MA{ma_window}，目前已維持 {d_cnt}/{breakout_confirm_days} 個交易日，待完成收盤確認。"
                )
        elif st == "CANDIDATE":
            if rid == "B3":
                rules_state[rid]["rationale_zh"] = (
                    f"於 {tr['trigger_date']} 回測上升 MA{ma_window} 附近容許區間（最低乖離 {tr['min_bias_pct']}%），"
                    "目前為候選觀察狀態，須等待價格重新轉強突破前日高點才可確認 B3 買訊。"
                )
            elif rid == "S3":
                rules_state[rid]["rationale_zh"] = (
                    f"於 {tr['trigger_date']} 反彈接近下降 MA{ma_window} 附近壓力區間（最高乖離 {tr['max_bias_pct']}%），"
                    "目前為候選觀察狀態，須等待價格再度轉弱跌破前日低點才可確認 S3 賣訊。"
                )
            elif rid == "B4":
                rules_state[rid]["rationale_zh"] = (
                    f"【逆勢・高風險候選】於 {tr['trigger_date']} 進入極端負乖離區間 ({tr['extreme_bias_pct']}%)，尚未出現止跌轉強收盤確認，切勿盲目摸底。"
                )
        elif st == "INVALIDATED":
            rules_state[rid]["rationale_zh"] = tr.get("invalidation_reason_zh") or f"原於 {tr.get('trigger_date')} 觸發之候選訊號已於 {tr.get('invalidated_date')} 失效。"
        elif st in ("CONFIRMED", "HISTORICAL"):
            # 取最後一筆同法則歷史訊號之說明
            matched_hist = [h for h in historical_signals if h["rule_id"] == rid]
            if matched_hist:
                rules_state[rid]["rationale_zh"] = matched_hist[-1]["rationale_zh"]

    # 彙整最新交易日之四大均線、BIAS 與動態百分位數快照
    latest_close = closes[-1]
    latest_atr = atr_series[-1]
    ma_systems_snapshot: Dict[str, Any] = {}
    for w in SUPPORTED_MA_WINDOWS:
        m_val = all_ma_map[w][-1]
        b_val = all_bias_map[w][-1]
        sl_info = classify_ma_slope_state(all_slope_map[w], n - 1, slope_flat_threshold_pct, trend_confirm_days)
        pct_info = compute_rolling_bias_percentile(all_bias_map[w], n - 1, lookback_days=percentile_lookback, min_required_days=60)
        norm_d = ((latest_close - m_val) / latest_atr) if (m_val and latest_atr and latest_atr > 0) else None
        ma_systems_snapshot[f"MA{w}"] = {
            "window": w,
            "label_zh": {20: "MA20 短期(月線)", 60: "MA60 中期(季線)", 120: "MA120 中長期(半年線)", 200: "MA200 長期(年線)"}.get(w, f"MA{w}"),
            "ma_value": round_twd(m_val, 2) if m_val is not None else None,
            "bias_pct": round_twd(b_val, 2) if b_val is not None else None,
            "slope_lookback_k": slope_lookback_k,
            "slope_info": sl_info,
            "normalized_atr_distance": round_twd(norm_d, 2) if norm_d is not None else None,
            "percentile_252d": pct_info,
        }

    # 執行獨立真假突破分析模組
    breakout_res = evaluate_breakouts_point_in_time(
        records=active_records,
        ma_series=ma_s,
        slope_series=slope_s,
        atr_series=atr_series,
        as_of_idx=n - 1,
        min_breakout_pct=min_breakout_pct,
        slope_flat_threshold_pct=slope_flat_threshold_pct,
        confirm_days=breakout_confirm_days,
        false_breakout_window=false_break_max_days,
    )

    # 建立前端 K 線與四條均線疊加圖所需之時間序列 (取最近 260 個交易日供繪圖與互動點選)
    chart_bars = min(n, 260)
    chart_start = n - chart_bars
    chart_series: List[Dict[str, Any]] = []
    for idx in range(chart_start, n):
        r = active_records[idx]
        chart_series.append({
            "date": r["Date"],
            "open": round_twd(r.get("Open", r["Close"]), 2),
            "high": round_twd(r.get("High", r["Close"]), 2),
            "low": round_twd(r.get("Low", r["Close"]), 2),
            "close": round_twd(r["Close"], 2),
            "volume": int(r.get("Volume") or 0),
            "ma20": round_twd(all_ma_map[20][idx], 2) if all_ma_map[20][idx] is not None else None,
            "ma60": round_twd(all_ma_map[60][idx], 2) if all_ma_map[60][idx] is not None else None,
            "ma120": round_twd(all_ma_map[120][idx], 2) if all_ma_map[120][idx] is not None else None,
            "ma200": round_twd(all_ma_map[200][idx], 2) if all_ma_map[200][idx] is not None else None,
            "bias_primary": round_twd(bias_s[idx], 2) if bias_s[idx] is not None else None,
            "slope_primary": round_twd(slope_s[idx], 3) if slope_s[idx] is not None else None,
            "atr14": round_twd(atr_series[idx], 2) if atr_series[idx] is not None else None,
        })

    active_confirmed = [v for v in rules_state.values() if v["status"] == "CONFIRMED"]
    active_pending = [v for v in rules_state.values() if v["status"] in ("PENDING_CONFIRMATION", "CANDIDATE")]

    return {
        "status": "OK",
        "as_of_date": active_records[-1]["Date"],
        "valid_trading_days": n,
        "primary_ma_window": ma_window,
        "ma200_suitability_disclaimer_zh": (
            "葛蘭碧法則預設以 MA200 (200日長期均線) 為主要判斷基準，但 200 日均線並不保證適合所有市場或所有波動特性之標的；"
            "使用者可自由切換 MA20 / MA60 / MA120 / MA200 並參考下方歷史回測之樣本外表現與限制。"
        ),
        "strategy_parameters": {
            "primary_ma_window": ma_window,
            "slope_lookback_k": slope_lookback_k,
            "slope_formula": "Slope(N,k) = (MA_N(t) / MA_N(t-k) - 1) * 100%",
            "slope_flat_threshold_pct": slope_flat_threshold_pct,
            "trend_confirm_days": trend_confirm_days,
            "breakout_confirm_days": breakout_confirm_days,
            "min_breakout_pct": min_breakout_pct,
            "support_band_pct": support_band_pct,
            "support_band_atr": support_band_atr,
            "extreme_atr_mult": extreme_atr_mult,
            "false_break_max_days": false_break_max_days,
            "percentile_lookback_days": percentile_lookback,
            "parameter_note_zh": "上述斜率容許區間、確認天數與乖離門檻均為策略參數（非自然常數），可於介面調整並透過回測檢驗敏感度。",
        },
        "latest_price": round_twd(latest_close, 2),
        "latest_atr14": round_twd(latest_atr, 2) if latest_atr is not None else None,
        "ma_systems": ma_systems_snapshot,
        "rules_state": rules_state,
        "active_confirmed_signals": active_confirmed,
        "active_pending_or_candidate_signals": active_pending,
        "historical_signals": historical_signals[-40:],
        "breakout_validation": breakout_res,
        "chart_series": chart_series,
    }
