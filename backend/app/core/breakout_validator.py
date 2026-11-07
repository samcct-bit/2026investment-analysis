"""
breakout_validator.py — 獨立真假突破分析模組 (Breakout Validation Engine)
嚴格遵循「零前視偏誤 (Zero Look-Ahead Bias)」：
檢查項目：
1. 收盤是否突破／跌破均線 (CROSS_ABOVE / CROSS_BELOW)。
2. 突破幅度是否超過自訂容許區間 (預設 min_breakout_pct = 0.35% 或 ATR 標準化門檻)。
3. 均線斜率是否支持突破方向。
4. 交易量是否相對增加 (與 20 日均量比較；交易量僅作輔助，絕不作為確認突破的唯一條件)。
5. 後續 3、5、10 個交易日是否維持突破方向（若截至當前評估日 t 尚未滿 3/5/10 日，則標示 PENDING_DAYS，絕不偷看 t 之後的未來資料）。
6. 是否很快重新穿越均線，導致訊號失效（事後認定假突破 FALSE_BREAKOUT_POST_HOC）。

明確區分三種突破分類：
- CANDIDATE_BREAKOUT: 當日候選突破（剛突破或尚未完成確認期）
- CONFIRMED_BREAKOUT: 後續確認突破（已滿確認天數 confirm_days 且期間未跌回／漲回，且突破幅度與均線方向符合）
- FALSE_BREAKOUT_POST_HOC: 事後認定假突破（突破後在觀察視窗內重新穿越回均線另一側）
"""

from __future__ import annotations
from typing import Any, Dict, List, Optional
from .indicators import round_twd


def compute_volume_ma(volumes: List[int], idx: int, window: int = 20) -> Optional[float]:
    """計算截至 idx (含) 的過去 window 日平均成交量"""
    if idx < 0 or idx >= len(volumes):
        return None
    start = max(0, idx - window + 1)
    sub = [v for v in volumes[start : idx + 1] if v is not None and v >= 0]
    if not sub:
        return None
    return sum(sub) / float(len(sub))


def evaluate_breakouts_point_in_time(
    *,
    records: List[Dict[str, Any]],
    ma_series: List[Optional[float]],
    slope_series: List[Optional[float]],
    atr_series: List[Optional[float]],
    as_of_idx: Optional[int] = None,
    min_breakout_pct: float = 0.30,
    slope_flat_threshold_pct: float = 0.15,
    confirm_days: int = 3,
    false_breakout_window: int = 10,
) -> Dict[str, Any]:
    """
    對截至 `as_of_idx`（預設為序列最後一筆，代表當前已完成交易日）的所有均線穿越事件進行無前視偏誤評估。
    注意：任何在 `t_cross` 發生之突破，其第 3、5、10 日維持狀態僅能使用 `<= limit_idx` 的資料！
    """
    if not records or not ma_series:
        return {
            "latest_breakout": None,
            "events": [],
            "summary": {
                "total_crosses": 0,
                "confirmed_breakouts": 0,
                "candidate_breakouts": 0,
                "false_breakouts_post_hoc": 0,
            },
        }

    limit_idx = (len(records) - 1) if as_of_idx is None else min(as_of_idx, len(records) - 1)
    volumes = [int(r.get("Volume") or 0) for r in records[: limit_idx + 1]]

    events: List[Dict[str, Any]] = []

    for t in range(1, limit_idx + 1):
        ma_prev = ma_series[t - 1]
        ma_curr = ma_series[t]
        if ma_prev is None or ma_curr is None or ma_prev <= 0 or ma_curr <= 0:
            continue

        c_prev = float(records[t - 1]["Close"])
        c_curr = float(records[t]["Close"])

        cross_up = (c_prev <= ma_prev) and (c_curr > ma_curr)
        cross_down = (c_prev >= ma_prev) and (c_curr < ma_curr)
        if not (cross_up or cross_down):
            continue

        direction = "UPWARD_BREAKOUT" if cross_up else "DOWNWARD_BREAKDOWN"
        break_pct = (c_curr - ma_curr) / ma_curr * 100.0
        abs_break_pct = abs(break_pct)

        atr_val = atr_series[t] if (t < len(atr_series)) else None
        norm_dist = ((c_curr - ma_curr) / atr_val) if (atr_val and atr_val > 0) else None

        # 1. 幅度是否超過自訂容許區間 (突破當日或後續觀察視窗內最大同向推進幅度 >= min_breakout_pct 或 0.25 ATR)
        # 2. 均線斜率是否支持突破方向 (突破當日或確認期末均線斜率已走平/同向支持)
        slope_t = slope_series[t] if (t < len(slope_series)) else None
        confirm_end_idx = min(limit_idx, t + confirm_days)
        slope_at_confirm = slope_series[confirm_end_idx] if (confirm_end_idx < len(slope_series)) else slope_t

        def _slope_ok(s_val: Optional[float]) -> bool:
            if s_val is None:
                return False
            if cross_up:
                return s_val >= -slope_flat_threshold_pct * 2.0
            return s_val <= slope_flat_threshold_pct * 2.0

        slope_supports = _slope_ok(slope_t) or _slope_ok(slope_at_confirm)

        # 3. 交易量是否相對增加 (輔助條件，非唯一必要條件)
        vol_t = volumes[t]
        vol_ma20 = compute_volume_ma(volumes, t - 1, 20)
        vol_ratio = (vol_t / vol_ma20) if (vol_ma20 and vol_ma20 > 0) else None
        volume_expanded = (vol_ratio is not None and vol_ratio >= 1.15)

        # 4. 僅使用 <= limit_idx 的資料檢查後續 3、5、10 日維持狀態與是否重新穿越均線
        elapsed_bars = limit_idx - t

        def _check_horizon(h_days: int) -> Dict[str, Any]:
            if elapsed_bars < h_days:
                return {
                    "horizon_days": h_days,
                    "status": "PENDING_FUTURE_BARS",
                    "held_direction": None,
                    "elapsed_bars": elapsed_bars,
                    "note_zh": f"突破後僅經過 {elapsed_bars} 個交易日，尚未滿 {h_days} 日（不使用未來資料提前判定）",
                }
            # 檢查 t+1 .. t+h_days 是否全數維持在均線同側，或第 t+h_days 收盤維持且未有效跌回
            stayed_all_days = True
            end_idx = t + h_days
            for k in range(t + 1, end_idx + 1):
                mk = ma_series[k]
                ck = float(records[k]["Close"])
                if mk is None:
                    continue
                if cross_up and ck < mk:
                    stayed_all_days = False
                    break
                if cross_down and ck > mk:
                    stayed_all_days = False
                    break
            end_ma = ma_series[end_idx]
            end_close = float(records[end_idx]["Close"])
            held_at_end = (end_close > end_ma) if (cross_up and end_ma) else ((end_close < end_ma) if (cross_down and end_ma) else False)
            return {
                "horizon_days": h_days,
                "status": "HELD" if stayed_all_days else ("RECOVERED_AT_HORIZON" if held_at_end else "FAILED"),
                "held_direction": stayed_all_days,
                "held_at_horizon_end": held_at_end,
                "eval_date": records[end_idx]["Date"],
                "note_zh": (
                    f"後續 {h_days} 日持續站穩均線方向"
                    if stayed_all_days
                    else (f"期間曾穿越均線，第 {h_days} 日收盤仍位於突破側" if held_at_end else f"於 {h_days} 日內跌回／漲回均線另一側")
                ),
            }

        h3 = _check_horizon(3)
        h5 = _check_horizon(5)
        h10 = _check_horizon(10)

        # 5. 檢查在觀察視窗 (false_breakout_window) 內是否很快重新穿越均線導致失效
        re_crossed_idx: Optional[int] = None
        max_favorable_pct = abs_break_pct
        max_adverse_pct = 0.0
        scan_end = min(limit_idx, t + false_breakout_window)
        for k in range(t + 1, scan_end + 1):
            mk = ma_series[k]
            ck = float(records[k]["Close"])
            if mk is None or mk <= 0:
                continue
            dev_k = (ck - mk) / mk * 100.0
            if cross_up:
                if dev_k > max_favorable_pct:
                    max_favorable_pct = dev_k
                if dev_k < 0:
                    max_adverse_pct = min(max_adverse_pct, dev_k)
                    if re_crossed_idx is None:
                        re_crossed_idx = k
            else:
                if abs(dev_k) > max_favorable_pct and dev_k < 0:
                    max_favorable_pct = abs(dev_k)
                if dev_k > 0:
                    max_adverse_pct = max(max_adverse_pct, dev_k)
                    if re_crossed_idx is None:
                        re_crossed_idx = k

        exceeds_tolerance = (
            (abs_break_pct >= min_breakout_pct)
            or (max_favorable_pct >= min_breakout_pct)
            or (norm_dist is not None and abs(norm_dist) >= 0.25)
        )

        # 6. 嚴格區分：當日候選突破 / 後續確認突破 / 事後認定假突破
        if re_crossed_idx is not None and (re_crossed_idx - t) <= false_breakout_window:
            classification = "FALSE_BREAKOUT_POST_HOC"
            classification_zh = "事後認定假突破"
            confirmed_date = None
            invalidated_date = records[re_crossed_idx]["Date"]
            days_to_fail = re_crossed_idx - t
            status_reason_zh = (
                f"於 {records[t]['Date']} 穿越均線後，經 {days_to_fail} 個交易日於 {invalidated_date} 收盤重新穿回均線另一側，事後認定為假突破（訊號失效）。"
            )
        elif elapsed_bars < confirm_days:
            classification = "CANDIDATE_BREAKOUT"
            classification_zh = "當日候選突破" if elapsed_bars == 0 else f"待確認突破 (已觀察 {elapsed_bars}/{confirm_days} 日)"
            confirmed_date = None
            invalidated_date = None
            status_reason_zh = (
                f"於 {records[t]['Date']} 收盤穿越均線（幅度 {break_pct:+.2f}%），目前僅經過 {elapsed_bars} 個交易日，"
                f"需待滿 {confirm_days} 個交易日收盤未跌回才可確認，絕不預先宣稱真突破。"
            )
        else:
            # elapsed_bars >= confirm_days 且在前 confirm_days 內未發生 re_cross
            if exceeds_tolerance and slope_supports:
                classification = "CONFIRMED_BREAKOUT"
                classification_zh = "後續確認突破"
                confirmed_date = records[t + confirm_days]["Date"]
                invalidated_date = None
                vol_note = "量能同步放大輔助確認" if volume_expanded else "量能溫和（量能僅作輔助，已完成收盤天數與斜率確認）"
                status_reason_zh = (
                    f"於 {records[t]['Date']} 突破均線（幅度 {break_pct:+.2f}%），並於 {confirmed_date} 完成連續 {confirm_days} 個交易日站穩確認（{vol_note}）。"
                )
            else:
                classification = "CANDIDATE_BREAKOUT"
                classification_zh = "弱勢穿越／觀察中（幅度或均線斜率未充分支持）"
                confirmed_date = None
                invalidated_date = None
                reasons_weak = []
                if not exceeds_tolerance:
                    reasons_weak.append(f"穿越幅度 {abs_break_pct:.2f}% 未超過容許門檻 {min_breakout_pct:.2f}%")
                if not slope_supports:
                    reasons_weak.append(f"均線斜率 ({round_twd(slope_t, 2) if slope_t is not None else '--'}%) 尚未支持突破方向")
                status_reason_zh = f"雖維持於均線同側滿 {confirm_days} 日，但{'且'.join(reasons_weak)}，維持候選觀察狀態。"

        events.append({
            "event_index": t,
            "breakout_date": records[t]["Date"],
            "direction": direction,
            "direction_zh": "向上突破均線" if cross_up else "向下跌破均線",
            "close_price": round_twd(c_curr, 2),
            "ma_value": round_twd(ma_curr, 2),
            "breakout_pct": round_twd(break_pct, 2),
            "normalized_atr_distance": round_twd(norm_dist, 2) if norm_dist is not None else None,
            "exceeds_tolerance": exceeds_tolerance,
            "tolerance_threshold_pct": min_breakout_pct,
            "ma_slope_pct": round_twd(slope_t, 3) if slope_t is not None else None,
            "slope_supports_direction": slope_supports,
            "volume": vol_t,
            "volume_ma20": round_twd(vol_ma20, 0) if vol_ma20 is not None else None,
            "volume_ratio": round_twd(vol_ratio, 2) if vol_ratio is not None else None,
            "volume_expanded_auxiliary": volume_expanded,
            "volume_role_note_zh": "交易量僅作為輔助強度參考，非確認突破之唯一條件。",
            "elapsed_trading_days": elapsed_bars,
            "persistence_3d": h3,
            "persistence_5d": h5,
            "persistence_10d": h10,
            "classification": classification,
            "classification_zh": classification_zh,
            "confirmed_date": confirmed_date,
            "invalidated_date": invalidated_date,
            "re_cross_days": (re_crossed_idx - t) if re_crossed_idx is not None else None,
            "max_favorable_excursion_pct": round_twd(max_favorable_pct, 2),
            "max_adverse_excursion_pct": round_twd(max_adverse_pct, 2),
            "status_reason_zh": status_reason_zh,
        })

    confirmed_cnt = sum(1 for e in events if e["classification"] == "CONFIRMED_BREAKOUT")
    candidate_cnt = sum(1 for e in events if e["classification"] == "CANDIDATE_BREAKOUT")
    false_cnt = sum(1 for e in events if e["classification"] == "FALSE_BREAKOUT_POST_HOC")

    return {
        "as_of_date": records[limit_idx]["Date"],
        "parameters": {
            "min_breakout_pct": min_breakout_pct,
            "slope_flat_threshold_pct": slope_flat_threshold_pct,
            "confirm_days": confirm_days,
            "false_breakout_window": false_breakout_window,
        },
        "latest_breakout": events[-1] if events else None,
        "events": events,
        "summary": {
            "total_crosses": len(events),
            "confirmed_breakouts": confirmed_cnt,
            "candidate_breakouts": candidate_cnt,
            "false_breakouts_post_hoc": false_cnt,
        },
    }
