"""
test_granville_rules.py — 第二階段：葛蘭碧八大法則計算引擎、MA20/60/120/200、動態乖離率與真假突破單元及邊界測試
涵蓋驗收標準：
1. MA20 / MA60 / MA120 / MA200 及 BIAS20 / 60 / 120 / 200 計算測試。
2. 均線斜率 Slope(N, k) 與容許區間測試。
3. 動態乖離率：方法 A (Rolling 252 日百分位數 P5/P95) 與 方法 B (ATR14 標準化乖離) 及樣本不足邊界測試。
4. 葛蘭碧八大法則 (B1, B2, B3, B4, S1, S2, S3, S4) 每條規則至少一個「觸發案例」「未觸發案例」與「邊界測試（含零前視偏誤驗證）」。
5. 真突破與假突破 (Breakout Validation) 時間序列測試（當日候選突破、後續確認突破、事後認定假突破）。
6. 進場、三種停損、風險報酬比誠實揭露、ETF 長期持有保護與家庭 450,000 元緊急預備金底線攔截測試。
"""

from __future__ import annotations
import json
import math
import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.core.granville_engine import (
    compute_atr14_series,
    compute_ma_and_bias_series,
    compute_rolling_bias_percentile,
    evaluate_granville_signals_timeline,
)
from app.core.breakout_validator import evaluate_breakouts_point_in_time
from app.core.trade_plan_risk import build_signal_trade_and_risk_plan


def make_bars(closes: list[float], vol_base: int = 1_000_000, spread_pct: float = 0.01) -> list[dict]:
    bars = []
    for idx, c in enumerate(closes):
        year = 2025 + (idx // 252)
        rem = idx % 252
        month = 1 + (rem // 21)
        day = 1 + (rem % 21)
        c_val = float(c)
        bars.append({
            "Date": f"{year:04d}-{month:02d}-{day:02d}",
            "Open": round(c_val * (1.0 - spread_pct * 0.2), 2),
            "High": round(c_val * (1.0 + spread_pct), 2),
            "Low": round(c_val * (1.0 - spread_pct), 2),
            "Close": round(c_val, 2),
            "AdjClose": round(c_val, 2),
            "Volume": vol_base + (idx % 10) * 50_000,
        })
    return bars


def run_granville_unit_tests() -> dict:
    report = {}

    # ── 1. MA20 / MA60 / MA120 / MA200 及 BIAS20/60/120/200 與 Slope(N,5) 精確度測試 ──
    closes_250 = [float(i) for i in range(1, 251)]  # 1.0 .. 250.0
    m20, b20, sl20 = compute_ma_and_bias_series(closes_250, 20, slope_lookback_k=5)
    m60, b60, _ = compute_ma_and_bias_series(closes_250, 60, slope_lookback_k=5)
    m120, b120, _ = compute_ma_and_bias_series(closes_250, 120, slope_lookback_k=5)
    m200, b200, sl200 = compute_ma_and_bias_series(closes_250, 200, slope_lookback_k=5)

    assert m20[-1] == 240.5     # mean(231..250) = 240.5
    assert m60[-1] == 220.5     # mean(191..250) = 220.5
    assert m120[-1] == 190.5    # mean(131..250) = 190.5
    assert m200[-1] == 150.5    # mean(51..250)  = 150.5
    assert round(b200[-1], 4) == round((250.0 - 150.5) / 150.5 * 100.0, 4)
    # 檢查 Slope(200, 5) = (MA200(t) / MA200(t-5) - 1) * 100%
    expected_sl200 = (150.5 / 145.5 - 1.0) * 100.0
    assert abs(sl200[-1] - expected_sl200) < 1e-9

    report["T1_MA_BIAS_SLOPE"] = {
        "status": "PASS",
        "detail": f"MA20={m20[-1]}, MA60={m60[-1]}, MA120={m120[-1]}, MA200={m200[-1]}; BIAS200={b200[-1]:.2f}%; Slope(200,5)={sl200[-1]:.4f}%",
    }

    # ── 2. 動態乖離率 (Rolling 252d 百分位數 & ATR14 標準化) 與樣本不足邊界測試 ──
    short_bias = [None] * 19 + [1.0 * (i % 5) for i in range(30)]
    pct_insufficient = compute_rolling_bias_percentile(short_bias, len(short_bias) - 1, lookback_days=252, min_required_days=60)
    assert pct_insufficient["status"] == "INSUFFICIENT_SAMPLE"
    assert pct_insufficient["is_extreme_positive_p95"] is False
    assert pct_insufficient["is_extreme_negative_p5"] is False

    long_bias = [math.sin(i * 0.1) * 5.0 for i in range(300)]
    long_bias[-1] = 12.0  # 極端正乖離
    pct_extreme_pos = compute_rolling_bias_percentile(long_bias, len(long_bias) - 1, lookback_days=252, min_required_days=120)
    assert pct_extreme_pos["status"] == "OK" and pct_extreme_pos["sample_size"] == 252
    assert pct_extreme_pos["is_extreme_positive_p95"] is True

    bars_atr = make_bars([100.0 + (i % 3) for i in range(40)], spread_pct=0.02)
    atr_s = compute_atr14_series(bars_atr, 14)
    assert atr_s[12] is None and atr_s[13] is not None and atr_s[-1] > 0

    report["T2_DYNAMIC_BIAS_AND_ATR"] = {
        "status": "PASS",
        "detail": f"樣本不足(30筆<60筆)正確回傳 {pct_insufficient['status']}；滿252筆極端值 P95={pct_extreme_pos['p95_threshold_pct']}% 觸發={pct_extreme_pos['is_extreme_positive_p95']}；ATR14={atr_s[-1]:.2f}",
    }

    # ── 3. 八大法則逐條測試：觸發案例、未觸發案例、邊界與零前視偏誤測試 ──
    # 使用 MA20 構造清晰可控之合成價格路徑，驗證 B1~B4 與 S1~S4
    rule_test_summary = {}

    # (3.1) B1：趨勢反轉突破 (前期均線下降 -> 走平回升 -> 收盤向上突破並站穩 3 日)
    # 前 35 日從 130 緩跌至 95，接著在 95~97 打底 15 日使 MA20 走平，隨後突破至 100, 101, 102, 103
    seq_b1 = (
        [130.0 - i * 1.0 for i in range(35)]
        + [95.0, 95.5, 96.0, 96.0, 96.5, 96.5, 97.0, 97.0, 97.0, 96.8, 96.5, 96.5, 96.5, 96.5, 96.5]
        + [99.0, 100.5, 101.5, 102.5, 103.0]
    )
    bars_b1 = make_bars(seq_b1)
    # 邊界測試：剛突破第 1 天 (idx = len(seq_b1) - 5) 只能是 PENDING_CONFIRMATION，不可提前 CONFIRMED
    res_b1_day1 = evaluate_granville_signals_timeline(records=bars_b1, ma_window=20, as_of_idx=len(bars_b1) - 5)
    res_b1_confirmed = evaluate_granville_signals_timeline(records=bars_b1, ma_window=20)
    # 未觸發案例：持續下跌無突破
    res_b1_untriggered = evaluate_granville_signals_timeline(records=make_bars([130.0 - i * 0.8 for i in range(45)]), ma_window=20)

    assert res_b1_day1["rules_state"]["B1"]["status"] == "PENDING_CONFIRMATION"
    assert res_b1_confirmed["rules_state"]["B1"]["status"] == "CONFIRMED"
    assert res_b1_untriggered["rules_state"]["B1"]["status"] == "UNTRIGGERED"
    rule_test_summary["B1"] = {
        "triggered": res_b1_confirmed["rules_state"]["B1"]["status"],
        "untriggered": res_b1_untriggered["rules_state"]["B1"]["status"],
        "boundary_day1_pending": res_b1_day1["rules_state"]["B1"]["status"],
    }

    # (3.2) B2：上升趨勢中的假跌破 (零前視偏誤核心測試：跌破當日絕不可顯示 CONFIRMED，站回當日才 CONFIRMED)
    # 前 40 日從 100 穩步漲至 140 (MA20 約 130.5 且顯著上升)，第 41, 42 日短暫跌破至 128.0, 127.5，第 43 日重新站回 135.0
    seq_b2 = [100.0 + i * 1.0 for i in range(40)] + [128.0, 127.5, 136.0]
    bars_b2 = make_bars(seq_b2)
    # 邊界測試：在跌破當日 (idx=40) 與次日 (idx=41)，狀態必須是 PENDING_CONFIRMATION，絕不可提前預知會站回！
    res_b2_dip_day = evaluate_granville_signals_timeline(records=bars_b2, ma_window=20, as_of_idx=40)
    res_b2_dip_day2 = evaluate_granville_signals_timeline(records=bars_b2, ma_window=20, as_of_idx=41)
    # 觸發確認案例：第 42 日 (136.0) 重新站回均線上方，確認 B2！
    res_b2_rec_day = evaluate_granville_signals_timeline(records=bars_b2, ma_window=20, as_of_idx=42)
    # 邊界失效案例：跌破後超過 10 日仍未站回 -> INVALIDATED
    seq_b2_fail = [100.0 + i * 1.0 for i in range(40)] + [125.0] * 12
    res_b2_fail = evaluate_granville_signals_timeline(records=make_bars(seq_b2_fail), ma_window=20)

    assert res_b2_dip_day["rules_state"]["B2"]["status"] == "PENDING_CONFIRMATION"
    assert res_b2_dip_day2["rules_state"]["B2"]["status"] == "PENDING_CONFIRMATION"
    assert res_b2_rec_day["rules_state"]["B2"]["status"] == "CONFIRMED"
    assert res_b2_rec_day["rules_state"]["B2"]["metrics"]["days_below_ma"] == 2
    assert res_b2_fail["rules_state"]["B2"]["status"] == "INVALIDATED"
    rule_test_summary["B2"] = {
        "triggered_on_recovery": res_b2_rec_day["rules_state"]["B2"]["status"],
        "zero_lookahead_on_dip_day": res_b2_dip_day["rules_state"]["B2"]["status"],
        "boundary_prolonged_dip_invalidated": res_b2_fail["rules_state"]["B2"]["status"],
    }

    # (3.3) B3：上升均線回測支撐 (靠近均線僅為 CANDIDATE，轉強創高才 CONFIRMED)
    # 前 40 日 100 -> 139 (MA20 在第40日約 130.0)，第 41 日回測至 131.2 (正乖離約 +0.8%，未跌破均線)，第 42 日轉強收 135.5
    seq_b3 = [100.0 + i * 1.0 for i in range(40)] + [131.2, 135.5]
    bars_b3 = make_bars(seq_b3, spread_pct=0.005)
    res_b3_touch = evaluate_granville_signals_timeline(records=bars_b3, ma_window=20, as_of_idx=40)
    res_b3_turn_up = evaluate_granville_signals_timeline(records=bars_b3, ma_window=20, as_of_idx=41)
    assert res_b3_touch["rules_state"]["B3"]["status"] == "CANDIDATE"
    assert res_b3_turn_up["rules_state"]["B3"]["status"] == "CONFIRMED"
    rule_test_summary["B3"] = {
        "candidate_on_touch": res_b3_touch["rules_state"]["B3"]["status"],
        "confirmed_on_bounce": res_b3_turn_up["rules_state"]["B3"]["status"],
        "untriggered": res_b1_untriggered["rules_state"]["B3"]["status"],
    }

    # (3.4) B4：下降趨勢中的極端負乖離 (強制標記「逆勢、高風險」)
    # 構造 90 日溫和下降序列 (具正常波動)，第 91 日急殺造成極端負乖離 (CANDIDATE)，第 92 日止跌反彈收高 (CONFIRMED)
    seq_b4 = [200.0 - i * 0.4 + math.sin(i * 0.7) * 2.5 for i in range(90)] + [138.0, 143.0]
    bars_b4 = make_bars(seq_b4, spread_pct=0.008)
    res_b4_plunge = evaluate_granville_signals_timeline(records=bars_b4, ma_window=20, as_of_idx=90)
    res_b4_rebound = evaluate_granville_signals_timeline(records=bars_b4, ma_window=20, as_of_idx=91)
    assert res_b4_plunge["rules_state"]["B4"]["status"] == "CANDIDATE"
    assert res_b4_rebound["rules_state"]["B4"]["status"] == "CONFIRMED"
    b4_hist = [h for h in res_b4_rebound["historical_signals"] if h["rule_id"] == "B4"][-1]
    assert b4_hist["is_counter_trend_high_risk"] is True
    assert "逆勢" in b4_hist["mandatory_warning_zh"] and "高風險" in b4_hist["mandatory_warning_zh"]
    rule_test_summary["B4"] = {
        "candidate_on_plunge": res_b4_plunge["rules_state"]["B4"]["status"],
        "confirmed_on_rebound": res_b4_rebound["rules_state"]["B4"]["status"],
        "mandatory_warning_verified": b4_hist["mandatory_warning_zh"],
    }

    # (3.5) S1：趨勢轉弱跌破 (均線由升轉平或下彎，向下跌破均線並持續 3 日確認)
    seq_s1 = (
        [100.0 + i * 1.0 for i in range(35)]
        + [135.0, 134.5, 134.0, 134.0, 133.8, 133.5, 133.5, 133.5, 133.5, 133.5, 133.5, 133.5, 133.5, 133.5, 133.5]
        + [131.0, 129.5, 128.5, 127.5, 126.5]
    )
    bars_s1 = make_bars(seq_s1)
    res_s1_day1 = evaluate_granville_signals_timeline(records=bars_s1, ma_window=20, as_of_idx=len(bars_s1) - 5)
    res_s1_confirmed = evaluate_granville_signals_timeline(records=bars_s1, ma_window=20)
    assert res_s1_day1["rules_state"]["S1"]["status"] == "PENDING_CONFIRMATION"
    assert res_s1_confirmed["rules_state"]["S1"]["status"] == "CONFIRMED"
    rule_test_summary["S1"] = {
        "boundary_day1_pending": res_s1_day1["rules_state"]["S1"]["status"],
        "confirmed_after_hold_below": res_s1_confirmed["rules_state"]["S1"]["status"],
        "untriggered_in_uptrend": res_b3_turn_up["rules_state"]["S1"]["status"],
    }

    # (3.6) S2：下降趨勢中的假突破 (短暫站上下降均線當日為 PENDING_CONFIRMATION，跌回下方當日確認 S2)
    seq_s2 = [150.0 - i * 1.0 for i in range(40)] + [122.0, 122.5, 114.0]
    bars_s2 = make_bars(seq_s2)
    res_s2_pop = evaluate_granville_signals_timeline(records=bars_s2, ma_window=20, as_of_idx=40)
    res_s2_drop = evaluate_granville_signals_timeline(records=bars_s2, ma_window=20, as_of_idx=42)
    assert res_s2_pop["rules_state"]["S2"]["status"] == "PENDING_CONFIRMATION"
    assert res_s2_drop["rules_state"]["S2"]["status"] == "CONFIRMED"
    rule_test_summary["S2"] = {
        "zero_lookahead_on_pop_day": res_s2_pop["rules_state"]["S2"]["status"],
        "confirmed_on_drop_back": res_s2_drop["rules_state"]["S2"]["status"],
        "untriggered_in_uptrend": res_b3_turn_up["rules_state"]["S2"]["status"],
    }

    # (3.7) S3：下降均線反彈遇壓 (接近均線下緣為 CANDIDATE，轉弱跌破前日低點為 CONFIRMED)
    # 前 40 日 150 -> 111 (第40日 MA20 約 120.0)，第 41 日反彈至 119.0 (乖離約 -0.7%，未突破均線)，第 42 日轉弱跌至 114.5
    seq_s3 = [150.0 - i * 1.0 for i in range(40)] + [119.0, 114.5]
    bars_s3 = make_bars(seq_s3, spread_pct=0.005)
    res_s3_touch = evaluate_granville_signals_timeline(records=bars_s3, ma_window=20, as_of_idx=40)
    res_s3_turn_down = evaluate_granville_signals_timeline(records=bars_s3, ma_window=20, as_of_idx=41)
    assert res_s3_touch["rules_state"]["S3"]["status"] == "CANDIDATE"
    assert res_s3_turn_down["rules_state"]["S3"]["status"] == "CONFIRMED"
    rule_test_summary["S3"] = {
        "candidate_on_rally_near_ma": res_s3_touch["rules_state"]["S3"]["status"],
        "confirmed_on_rollover": res_s3_turn_down["rules_state"]["S3"]["status"],
        "untriggered_in_uptrend": res_b3_turn_up["rules_state"]["S3"]["status"],
    }

    # (3.8) S4：上升趨勢中的極端正乖離 (強制標記「過熱、可評估部分獲利了結，不能直接判斷長期趨勢已反轉」)
    seq_s4 = [100.0 + i * 0.8 for i in range(90)] + [198.0]
    bars_s4 = make_bars(seq_s4, spread_pct=0.008)
    res_s4 = evaluate_granville_signals_timeline(records=bars_s4, ma_window=20)
    assert res_s4["rules_state"]["S4"]["status"] == "CONFIRMED"
    s4_hist = [h for h in res_s4["historical_signals"] if h["rule_id"] == "S4"][-1]
    assert s4_hist["is_overheated_not_reversal"] is True
    assert "過熱" in s4_hist["mandatory_warning_zh"] and "部分獲利了結" in s4_hist["mandatory_warning_zh"]
    rule_test_summary["S4"] = {
        "confirmed_on_extreme_pos_bias": res_s4["rules_state"]["S4"]["status"],
        "mandatory_warning_verified": s4_hist["mandatory_warning_zh"],
        "untriggered_in_downtrend": res_b4_rebound["rules_state"]["S4"]["status"],
    }

    report["T3_EIGHT_RULES_CASES"] = {
        "status": "PASS",
        "rules_verified": rule_test_summary,
    }

    # ── 4. 真突破與假突破 (Breakout Validation) 時間序列測試 ──
    # 用 bars_b1 測試：突破第 1 天為 CANDIDATE_BREAKOUT (3/5/10日為 PENDING_FUTURE_BARS)；突破後 4 天為 CONFIRMED_BREAKOUT
    bv_day1 = res_b1_day1["breakout_validation"]["latest_breakout"]
    bv_day5 = res_b1_confirmed["breakout_validation"]["latest_breakout"]
    # 用 bars_b2 測試：短暫跌破後 2 天即站回均線，該次向下跌破事後認定為 FALSE_BREAKOUT_POST_HOC
    bv_false_dip = res_b2_rec_day["breakout_validation"]["events"][-2]  # 倒數第2筆為跌破事件，最後1筆為重新站回事件

    assert bv_day1["classification"] == "CANDIDATE_BREAKOUT"
    assert bv_day1["persistence_3d"]["status"] == "PENDING_FUTURE_BARS"
    assert bv_day5["classification"] == "CONFIRMED_BREAKOUT"
    assert bv_day5["persistence_3d"]["status"] == "HELD"
    assert bv_false_dip["classification"] == "FALSE_BREAKOUT_POST_HOC"
    assert bv_false_dip["re_cross_days"] == 2

    report["T4_BREAKOUT_VALIDATION"] = {
        "status": "PASS",
        "detail": (
            f"突破當日={bv_day1['classification']} (3日追蹤={bv_day1['persistence_3d']['status']})；"
            f"滿確認天數={bv_day5['classification']} (3日追蹤={bv_day5['persistence_3d']['status']})；"
            f"2日內穿回均線={bv_false_dip['classification']} (re_cross_days={bv_false_dip['re_cross_days']})"
        ),
    }

    # ── 5. 進場、停損、減碼、ETF長期持有保護與家庭 450,000 預備金攔截測試 ──
    # 案例 A：2330 觸發 B1 已確認買訊，但家庭現金僅 440,000 元 (< 450,000 底線) -> 強制攔截，可執行買進預算 = 0 元！
    plan_blocked = build_signal_trade_and_risk_plan(
        ticker_code="2330",
        ticker_name="台積電",
        asset_type="stock",
        records=bars_b1,
        granville_snapshot=res_b1_confirmed,
        planned_budget_twd=15000,
        confirmed_cash_twd=440000,
        emergency_fund_floor_twd=450000,
    )
    assert plan_blocked["action_eligibility"] == "BLOCKED_BY_PORTFOLIO_RISK_ENGINE"
    assert plan_blocked["portfolio_risk_engine"]["executable_buy_budget_twd"] == 0
    assert plan_blocked["portfolio_risk_engine"]["executable_shares"] == 0

    # 案例 B：2330 觸發 B1 已確認買訊，且家庭現金為 550,000 元 (>= 450,000 底線) -> 進入「可評估加碼」名單
    plan_approved = build_signal_trade_and_risk_plan(
        ticker_code="2330",
        ticker_name="台積電",
        asset_type="stock",
        records=bars_b1,
        granville_snapshot=res_b1_confirmed,
        planned_budget_twd=15000,
        confirmed_cash_twd=550000,
        emergency_fund_floor_twd=450000,
    )
    assert plan_approved["action_eligibility"] == "ELIGIBLE_FOR_EVALUATION"
    assert plan_approved["portfolio_risk_engine"]["executable_buy_budget_twd"] == 15000
    assert plan_approved["portfolio_risk_engine"]["executable_shares"] > 0
    assert len(plan_approved["stop_loss_methods"]) == 3  # 結構停損、ATR停損、均線失效停損齊備

    # 案例 C：長期持有之市值型 ETF (0050) 出現 S1 賣訊 -> 驗證絕不建議全部出清
    plan_etf_sell = build_signal_trade_and_risk_plan(
        ticker_code="0050",
        ticker_name="元大台灣50",
        asset_type="etf",
        records=bars_s1,
        granville_snapshot=res_s1_confirmed,
        planned_budget_twd=15000,
        confirmed_cash_twd=550000,
    )
    assert plan_etf_sell["position_trim_guidance"]["never_full_liquidation_on_single_tech_signal"] is True
    assert "不因單一技術指標賣訊" in plan_etf_sell["position_trim_guidance"]["policy_banner_zh"]

    report["T5_RISK_AND_PORTFOLIO_GATE"] = {
        "status": "PASS",
        "detail": (
            f"B1買訊但現金44萬(<45萬) -> {plan_blocked['action_eligibility']} (核准預算=${plan_blocked['portfolio_risk_engine']['executable_buy_budget_twd']}); "
            f"B1買訊且現金55萬 -> {plan_approved['action_eligibility']} (核准股數={plan_approved['portfolio_risk_engine']['executable_shares']}股); "
            f"0050出現S1賣訊 -> never_full_liquidation={plan_etf_sell['position_trim_guidance']['never_full_liquidation_on_single_tech_signal']}"
        ),
    }

    # ═══════════════════════════════════════════════════════════════════════════
    # 6. 歷史回測與樣本外驗證 (Backtest & Out-of-Sample Validation) 測試
    # ═══════════════════════════════════════════════════════════════════════════
    from app.core.granville_backtest import run_granville_full_backtest

    # 建構 320 個交易日的波段行情序列以同時覆蓋 MA20 / MA60 / MA120 / MA200 與樣本內70%/樣本外30%
    bt_closes = [
        100.0 + 18.0 * math.sin(i / 14.0) + 0.12 * i
        for i in range(320)
    ]
    bt_records = make_bars(bt_closes)
    bt_res = run_granville_full_backtest(
        ticker_code="2330",
        records=bt_records,
        primary_ma_window=20,
        holding_horizon_days=10,
    )
    assert bt_res["status"] == "OK"
    assert len(bt_res["rules_backtest_full"]) == 8
    assert len(bt_res["rules_backtest_in_sample"]) == 8
    assert len(bt_res["rules_backtest_out_of_sample"]) == 8
    assert len(bt_res["ma_windows_comparison"]) == 4
    assert [m["ma_window"] for m in bt_res["ma_windows_comparison"]] == [20, 60, 120, 200]

    # 資料不足標的 (例如僅 50 日卻要求回測 MA200) 應誠實標示 INSUFFICIENT_DATA，不強行回測
    short_bt = run_granville_full_backtest(
        ticker_code="009816",
        records=bt_records[:50],
        primary_ma_window=200,
    )
    assert short_bt["rules_backtest_full"][0]["status"] == "INSUFFICIENT_DATA"

    report["T6_BACKTEST_AND_OOS_VALIDATION"] = {
        "status": "PASS",
        "detail": (
            f"320日波段序列回測通過 (Full={bt_res['periods']['full_period']['days']}日, "
            f"IS={bt_res['periods']['in_sample_70pct']['days']}日, OOS={bt_res['periods']['out_of_sample_30pct']['days']}日)；"
            "MA20/60/120/200 比較與 50日短樣本防強行回測 (INSUFFICIENT_DATA) 驗證通過"
        ),
    }

    # ═══════════════════════════════════════════════════════════════════════════
    # 7. 台、美、韓、日跨市場監控與時區非同步檢核測試
    # ═══════════════════════════════════════════════════════════════════════════
    from app.core.global_market_monitor import build_cross_market_dashboard

    def _mock_yahoo_fn(sym: str, use_cache: bool = True, force_refresh: bool = False, range_str: str = "1mo"):
        is_us = sym in ("^GSPC", "^IXIC", "^SOX", "^VIX", "^TNX", "DX-Y.NYB")
        dt_str = "2026-11-05" if is_us else "2026-11-06"
        return {
            "records": [
                {"Date": "2026-11-04", "Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 100.0, "Volume": 1000},
                {"Date": dt_str, "Open": 100.5, "High": 103.0, "Low": 99.5, "Close": 102.0, "Volume": 1200},
            ],
            "market_ts": None,
            "fetched_at_ts": 1762416000.0,
            "cached_at_ts": 1762416000.0,
        }

    def _mock_twse_inst_fn():
        return {
            "as_of_date": "2026-11-06",
            "total_net_buy_billion_twd": 125.4,
            "breakdown": [
                {"category": "外資及陸資(不含外資自營商)", "net_diff_twd": 9850000000},
            ],
        }

    gm_dash = build_cross_market_dashboard(
        fetch_yahoo_fn=_mock_yahoo_fn,
        fetch_twse_inst_fn=_mock_twse_inst_fn,
        force_refresh=False,
    )
    assert set(gm_dash["markets"].keys()) == {"TW", "US", "KR", "JP"}
    assert gm_dash["synchronization_check"]["is_same_trading_date"] is False
    assert "跨市場資料時間不一致提醒" in gm_dash["synchronization_check"]["warning_zh"]
    # 確認外資買賣超、SOX、KOSPI、Nikkei225 皆有完整來源與時區欄位
    tw_ids = [x["id"] for x in gm_dash["markets"]["TW"]]
    us_ids = [x["id"] for x in gm_dash["markets"]["US"]]
    kr_ids = [x["id"] for x in gm_dash["markets"]["KR"]]
    jp_ids = [x["id"] for x in gm_dash["markets"]["JP"]]
    assert "tw_foreign_flow" in tw_ids and "tw_taiex" in tw_ids and "tw_tpex" in tw_ids and "tw_usdtwd" in tw_ids
    assert "us_sp500" in us_ids and "us_nasdaq" in us_ids and "us_sox" in us_ids and "us_vix" in us_ids and "us_tnx" in us_ids and "us_dxy" in us_ids
    assert "kr_kospi" in kr_ids and "kr_usdkrw" in kr_ids and "kr_samsung" in kr_ids and "kr_skhynix" in kr_ids
    assert "jp_nikkei225" in jp_ids and "jp_topix" in jp_ids and "jp_usdjpy" in jp_ids

    report["T7_GLOBAL_CROSS_MARKET_MONITOR"] = {
        "status": "PASS",
        "detail": (
            f"台({len(tw_ids)}項)、美({len(us_ids)}項)、韓({len(kr_ids)}項)、日({len(jp_ids)}項) 指標完整性與"
            f"跨時區交易日不一致警告 (is_same_trading_date={gm_dash['synchronization_check']['is_same_trading_date']}) 驗證通過"
        ),
    }

    return report


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    out = run_granville_unit_tests()
    print(json.dumps(out, ensure_ascii=False, indent=2))
