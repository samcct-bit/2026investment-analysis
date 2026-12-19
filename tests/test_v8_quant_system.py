"""
test_v8_quant_system.py — V8.0 市場體制自適應買賣邏輯、滾動步進回測與三層風險檢核自動化測試套件
遵循隱私規範：全部使用合成市場序列與虛構測試持股，絕不包含任何真實私人資產數據。
"""

from __future__ import annotations

import copy
import json
import math
import os
import sys
from unittest.mock import patch

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from fastapi.testclient import TestClient

from app.core.adaptive_strategy_engine import (
    compute_adx14_series,
    compute_initial_hard_stop,
    evaluate_adaptive_strategy_timeline,
    evaluate_position_exit_step,
)
from app.core.portfolio_risk_v8 import (
    evaluate_drawdown_circuit_breaker,
    evaluate_three_layer_risk_audit,
)
from app.core.walkforward_backtest import (
    run_perturbation_check,
    run_v8_walkforward_backtest,
)
from app.main import app


def _make_bars_from_closes(
    closes: list[float],
    spread_pct: float = 0.01,
    vol_base: int = 1_000_000,
    adj_ratio: float = 1.0,
    start_year: int = 2023,
) -> list[dict]:
    """依收盤價清單產生合法升冪日期之合成 OHLCV + AdjClose K 線。"""
    bars = []
    for idx, c in enumerate(closes):
        year = start_year + (idx // 252)
        rem = idx % 252
        month = 1 + (rem // 21)
        day = 1 + (rem % 21)
        c_val = round(float(c), 4)
        o_val = round(c_val * 0.998, 4)
        h_val = round(max(c_val, o_val) * (1.0 + spread_pct), 4)
        l_val = round(min(c_val, o_val) * (1.0 - spread_pct), 4)
        bars.append({
            "Date": f"{year:04d}-{month:02d}-{day:02d}",
            "Open": o_val,
            "High": h_val,
            "Low": l_val,
            "Close": c_val,
            "AdjClose": round(c_val * adj_ratio, 4),
            "Volume": vol_base,
        })
    return bars


def _make_cyclical_walkforward_bars(total_days: int = 720) -> list[dict]:
    """產生含多頭拉回、區間震盪與空頭下跌段之 720 日合成 K 線，供多摺 Walk-Forward 驗證。"""
    closes: list[float] = []
    price = 100.0
    for i in range(total_days):
        if i < 320:
            # 溫和上升趨勢帶週期性拉回（觸發 BULL_TREND 拉回買點）
            drift = 0.22
            wave = math.sin(i * 0.35) * 1.4
            price = max(20.0, price + drift + wave)
        elif i < 470:
            # 區間盤整震盪（偶發下測支撐後回升，觸發 RANGE_MEAN_REVERSION）
            if (i - 320) % 30 == 12:
                price = 158.0
            elif (i - 320) % 30 == 13:
                price = 162.0
            else:
                price = 170.0 + math.sin(i * 0.45) * 4.0
        elif i < 600:
            # 溫和空頭回落
            drift = -0.35
            wave = math.sin(i * 0.3) * 1.1
            price = max(20.0, price + drift + wave)
        else:
            # 再度轉多並拉回震盪
            drift = 0.28
            wave = math.sin(i * 0.38) * 1.6
            price = max(20.0, price + drift + wave)
        closes.append(price)

    bars = []
    for idx, c in enumerate(closes):
        year = 2023 + (idx // 252)
        rem = idx % 252
        month = 1 + (rem // 21)
        day = 1 + (rem % 21)
        c_val = round(c, 2)
        o_val = round(c_val * (0.996 if idx % 2 == 0 else 1.004), 2)
        h_val = round(max(o_val, c_val) * 1.012, 2)
        l_val = round(min(o_val, c_val) * 0.988, 2)
        bars.append({
            "Date": f"{year:04d}-{month:02d}-{day:02d}",
            "Open": o_val,
            "High": h_val,
            "Low": l_val,
            "Close": c_val,
            "AdjClose": c_val,
            "Volume": 1_000_000 + (idx % 7) * 80_000,
        })
    return bars


def run_v8_tests() -> dict:
    report = {}

    # ── T1: 4 種市場體制全覆蓋 + 短歷史 MA60 降級 ──
    # (1) BULL_TREND: 穩定上漲 240 日（波動幅帶正常週期性變化，避免常數 spread 造成微浮點排序 P100）
    bull_closes = [100.0 + i * 0.55 for i in range(240)]
    bull_bars = _make_bars_from_closes(bull_closes, spread_pct=0.008)
    for i, b in enumerate(bull_bars):
        sp = 0.008 + (0.006 if (i % 15 < 5) else 0.0)
        b["High"] = round(max(b["Open"], b["Close"]) * (1.0 + sp), 4)
        b["Low"] = round(min(b["Open"], b["Close"]) * (1.0 - sp), 4)
    res_bull = evaluate_adaptive_strategy_timeline(
        records=bull_bars,
        ticker_code="2330.TW",
    )
    assert res_bull["regime"]["current"] == "BULL_TREND", f"Expected BULL_TREND, got {res_bull['regime']}"
    assert res_bull["regime"]["regime_ma_fallback"] is None
    assert res_bull["regime"]["adx14"] >= 20.0

    # (2) RANGE_CONSOLIDATION: 橫盤低波動微幅擺盪 240 日
    range_closes = [100.0 + math.sin(i * 0.5) * 0.8 for i in range(240)]
    range_bars = _make_bars_from_closes(range_closes, spread_pct=0.005)
    for i, b in enumerate(range_bars):
        sp = 0.005 + (0.004 if (i % 14 < 5) else 0.0)
        b["High"] = round(max(b["Open"], b["Close"]) * (1.0 + sp), 4)
        b["Low"] = round(min(b["Open"], b["Close"]) * (1.0 - sp), 4)
    res_range = evaluate_adaptive_strategy_timeline(
        records=range_bars,
        ticker_code="2308.TW",
    )
    assert res_range["regime"]["current"] == "RANGE_CONSOLIDATION", f"Expected RANGE_CONSOLIDATION, got {res_range['regime']}"
    assert res_range["regime"]["adx14"] < 20.0

    # (3) BEAR_TREND: 溫和連續下跌 240 日（避免近 20 日跌幅超過 12% 觸發恐慌體制，並保持波動低於歷史高分位）
    bear_closes = [200.0 * (0.9965 ** i) for i in range(240)]
    bear_bars = _make_bars_from_closes(bear_closes, spread_pct=0.006)
    for i, b in enumerate(bear_bars):
        sp = 0.006 + (0.005 if (i % 12 < 4) else 0.0)
        b["High"] = round(max(b["Open"], b["Close"]) * (1.0 + sp), 4)
        b["Low"] = round(min(b["Open"], b["Close"]) * (1.0 - sp), 4)
    res_bear = evaluate_adaptive_strategy_timeline(
        records=bear_bars,
        ticker_code="2330.TW",
    )
    assert res_bear["regime"]["current"] == "BEAR_TREND", f"Expected BEAR_TREND, got {res_bear['regime']}"

    # (4) HIGH_VOL_CRISIS: 正常平穩後近 20 日急殺 > 15% 且放大波動
    crisis_closes = [150.0 + math.sin(i * 0.2) * 1.0 for i in range(220)] + [
        150.0 * (0.985 ** (k + 1)) for k in range(20)
    ]
    crisis_bars = _make_bars_from_closes(crisis_closes, spread_pct=0.006)
    for k in range(220, 240):
        crisis_bars[k]["High"] = round(crisis_bars[k]["Close"] * 1.045, 2)
        crisis_bars[k]["Low"] = round(crisis_bars[k]["Close"] * 0.955, 2)
    res_crisis = evaluate_adaptive_strategy_timeline(
        records=crisis_bars,
        ticker_code="2330.TW",
    )
    assert res_crisis["regime"]["current"] == "HIGH_VOL_CRISIS", f"Expected HIGH_VOL_CRISIS, got {res_crisis['regime']}"

    # (5) 短歷史降級 MA60（如新掛牌 100 日 ETF 009816）
    short_closes = [10.0 + i * 0.08 for i in range(100)]
    res_short = evaluate_adaptive_strategy_timeline(
        records=_make_bars_from_closes(short_closes, spread_pct=0.008),
        ticker_code="009816.TW",
    )
    assert res_short["regime"]["regime_ma_fallback"] == "MA60"
    assert res_short["regime"]["reference_ma_window"] == 60
    assert res_short["never_full_liquidation_on_single_tech_signal"] is True

    # (6) 不足 60 日
    res_tiny = evaluate_adaptive_strategy_timeline(
        records=_make_bars_from_closes([100.0 + i for i in range(30)]),
        ticker_code="009999.TW",
    )
    assert res_tiny["regime"]["current"] == "INSUFFICIENT_DATA"
    assert res_tiny["regime"]["regime_ma_fallback"] == "INSUFFICIENT_DATA"

    # ADX 序列長度與暖機檢查
    adx_s = compute_adx14_series(crisis_bars, 14)
    assert len(adx_s) == len(crisis_bars)
    assert adx_s[26] is None and adx_s[27] is not None

    report["T1_REGIMES_AND_FALLBACK"] = {
        "status": "PASS",
        "detail": (
            f"4體制全數命中: BULL(ADX={res_bull['regime']['adx14']}), "
            f"RANGE(ADX={res_range['regime']['adx14']}), "
            f"BEAR(slope={res_bear['regime']['slope_pct']}%), "
            f"CRISIS(DD20={res_crisis['regime']['rolling_20d_drawdown_pct']}%); "
            f"100日短歷史降級 regime_ma_fallback={res_short['regime']['regime_ma_fallback']}"
        ),
    }

    # ── T2: 多因子進場訊號、濾網攔截與逆勢超跌觀察 ──
    # (2.1) BEAR_TREND 與 HIGH_VOL_CRISIS 禁止標準 BUY
    assert all(d["signal"] != "BUY" for d in res_bear["daily_signals"] if d["regime"] in ("BEAR_TREND", "HIGH_VOL_CRISIS"))
    assert all(d["signal"] != "BUY" for d in res_crisis["daily_signals"] if d["regime"] in ("BEAR_TREND", "HIGH_VOL_CRISIS"))
    assert res_bear["entry_signal"]["signal"] in ("NO_ENTRY_REGIME_FILTER", "COUNTER_TREND_WATCH")
    assert res_crisis["entry_signal"]["signal"] in ("NO_ENTRY_REGIME_FILTER", "COUNTER_TREND_WATCH")

    # (2.2) COUNTER_TREND_WATCH: 急殺使 RSI14 <= 22 且 BIAS60 <= P5
    extreme_drop = [150.0 + math.sin(i * 0.25) * 2.0 for i in range(210)] + [
        150.0 * (0.96 ** (k + 1)) for k in range(30)
    ]
    res_extreme = evaluate_adaptive_strategy_timeline(
        records=_make_bars_from_closes(extreme_drop, spread_pct=0.01),
        ticker_code="2330.TW",
    )
    assert res_extreme["entry_signal"]["signal"] == "COUNTER_TREND_WATCH", (
        f"Expected COUNTER_TREND_WATCH, got {res_extreme['entry_signal']} | ind={res_extreme['indicators']}"
    )
    assert res_extreme["entry_signal"]["is_counter_trend_high_risk"] is True

    # (2.3) 驗證多頭拉回買點 (BULL_PULLBACK) 與盤整均值回歸 (RANGE_MEAN_REVERSION) 皆能觸發
    cyc_bars = _make_cyclical_walkforward_bars(720)
    res_cyc = evaluate_adaptive_strategy_timeline(records=cyc_bars, ticker_code="2330.TW")
    bull_buys = [d for d in res_cyc["daily_signals"] if d["signal"] == "BUY" and d["entry_type"] == "BULL_PULLBACK"]
    range_buys = [d for d in res_cyc["daily_signals"] if d["signal"] == "BUY" and d["entry_type"] == "RANGE_MEAN_REVERSION"]
    assert len(bull_buys) > 0, "Expected at least one BULL_PULLBACK entry in cyclical series"
    assert len(range_buys) > 0, "Expected at least one RANGE_MEAN_REVERSION entry in cyclical series"

    # (2.4) 盤整均值回歸專屬驗證（布林下軌觸及 + 次日收紅，同時保持正常波動區間不觸發 HIGH_VOL_CRISIS）
    mr_closes = [100.0 + math.sin(i * 0.45) * 2.2 for i in range(230)]
    for j in (30, 70, 110, 150, 190):
        mr_closes[j] = 95.5
    mr_closes += [99.8, 96.4, 97.4]
    mr_bars = _make_bars_from_closes(mr_closes, spread_pct=0.005)
    for i, b in enumerate(mr_bars):
        sp = 0.005 + (0.014 if (i % 15 < 4) else 0.0)
        b["High"] = round(max(b["Open"], b["Close"]) * (1.0 + sp), 4)
        b["Low"] = round(min(b["Open"], b["Close"]) * (1.0 - sp), 4)
    res_mr = evaluate_adaptive_strategy_timeline(
        records=mr_bars,
        ticker_code="2308.TW",
    )
    assert res_mr["regime"]["current"] == "RANGE_CONSOLIDATION", f"Expected RANGE_CONSOLIDATION, got {res_mr['regime']}"
    assert res_mr["entry_signal"]["signal"] == "BUY", f"Expected BUY, got {res_mr['entry_signal']}"
    assert res_mr["entry_signal"]["entry_type"] == "RANGE_MEAN_REVERSION"

    report["T2_ENTRY_SIGNALS_AND_FILTERS"] = {
        "status": "PASS",
        "detail": (
            f"BULL_PULLBACK 觸發 {len(bull_buys)} 次, RANGE_MEAN_REVERSION 觸發 {len(range_buys)} 次; "
            f"空頭/恐慌期標準買進=0; 極端超跌正確標記 COUNTER_TREND_WATCH (RSI={res_extreme['indicators']['rsi14']})"
        ),
    }

    # ── T3: 三段式動態出場、Chandelier 移動停利與 ETF 長期保護 ──
    # (3.1) 初始硬性停損：SwingLow < Entry 取 max(ATR stop, SwingLow)
    st1 = compute_initial_hard_stop(entry_price=100.0, atr14=3.0, swing_low_20=96.0, atr_stop_mult=2.0)
    assert st1["initial_stop_price"] == 96.0 and st1["swing_low_20_used"] is True
    # SwingLow >= Entry -> 僅採 ATR 停損
    st2 = compute_initial_hard_stop(entry_price=100.0, atr14=3.0, swing_low_20=102.0, atr_stop_mult=2.0)
    assert st2["initial_stop_price"] == 94.0 and st2["swing_low_20_used"] is False

    # (3.2) Chandelier 移動停利：浮盈達 +1.5*ATR (=4.5) 啟動，追蹤 Peak - 2.5*ATR
    step_not_active = evaluate_position_exit_step(
        entry_price=100.0, current_high=104.0, current_close=103.5, atr14=3.0,
        peak_high=100.0, active_stop=94.0, chandelier_active=False,
        regime="BULL_TREND", consecutive_days_below_ma60=0, is_core_etf=False,
    )
    assert step_not_active["chandelier_active"] is False

    step_active = evaluate_position_exit_step(
        entry_price=100.0, current_high=112.0, current_close=111.0, atr14=3.0,
        peak_high=104.0, active_stop=94.0, chandelier_active=False,
        regime="BULL_TREND", consecutive_days_below_ma60=0, is_core_etf=False,
    )
    assert step_active["chandelier_active"] is True
    assert step_active["chandelier_stop_price"] == 104.5  # 112.0 - 2.5 * 3.0
    assert step_active["active_stop_price"] == 104.5
    assert step_active["should_exit"] is False

    step_hit_trail = evaluate_position_exit_step(
        entry_price=100.0, current_high=110.0, current_close=103.0, atr14=3.0,
        peak_high=112.0, active_stop=104.5, chandelier_active=True,
        regime="BULL_TREND", consecutive_days_below_ma60=0, is_core_etf=False,
    )
    assert step_hit_trail["should_exit"] is True
    assert step_hit_trail["exit_reason_code"] == "CHANDELIER_TRAILING_STOP"

    # (3.3) 空頭連續 3 日破 MA60 出場（個股退出 vs 核心 ETF 強制不全清）
    step_stock_regime_exit = evaluate_position_exit_step(
        entry_price=100.0, current_high=101.0, current_close=98.0, atr14=3.0,
        peak_high=102.0, active_stop=94.0, chandelier_active=False,
        regime="BEAR_TREND", consecutive_days_below_ma60=3, is_core_etf=False,
    )
    assert step_stock_regime_exit["should_exit"] is True
    assert step_stock_regime_exit["exit_reason_code"] == "REGIME_DETERIORATION_BEAR_MA60"

    step_etf_protected = evaluate_position_exit_step(
        entry_price=100.0, current_high=101.0, current_close=98.0, atr14=3.0,
        peak_high=102.0, active_stop=94.0, chandelier_active=False,
        regime="BEAR_TREND", consecutive_days_below_ma60=5, is_core_etf=True,
    )
    assert step_etf_protected["should_exit"] is False
    assert step_etf_protected["never_full_liquidation_on_single_tech_signal"] is True

    for etf_code in ("0050", "006208", "009816"):
        r_etf = evaluate_adaptive_strategy_timeline(records=_make_bars_from_closes(bear_closes), ticker_code=etf_code)
        assert r_etf["exit_framework"]["never_full_liquidation_on_single_tech_signal"] is True

    report["T3_EXITS_AND_ETF_PROTECTION"] = {
        "status": "PASS",
        "detail": "初始硬性停損(Swing/ATR)、Chandelier(+1.5x啟動/2.5x追蹤)、空頭連3日破MA60出場與0050/006208/009816不全清保護全數通過",
    }

    # ── T4: Walk-Forward 多摺回測、零前視偏誤截斷測試、指標完整性與參數擾動 ──
    # (4.1) 資料不足必須回傳 INSUFFICIENT_DATA
    wf_short = run_v8_walkforward_backtest(
        ticker_code="009816.TW",
        records=_make_bars_from_closes([10.0 + i * 0.05 for i in range(200)]),
    )
    assert wf_short["status"] == "INSUFFICIENT_DATA"

    # (4.2) 完整 720 日多摺滾動步進回測
    wf_res = run_v8_walkforward_backtest(
        ticker_code="2330.TW",
        records=cyc_bars,
        warmup_days=252,
        test_days=126,
        step_days=126,
    )
    assert wf_res["status"] == "OK"
    assert len(wf_res["folds"]) >= 3
    om = wf_res["overall_oos_metrics"]
    for k in (
        "signal_count", "win_rate_pct", "avg_gain_pct", "avg_loss_pct",
        "expectancy_pct", "profit_factor", "cagr_pct", "max_drawdown_pct",
        "sharpe_ratio", "sortino_ratio", "calmar_ratio",
        "oos_positive_folds_pct", "buy_and_hold_return_pct", "excess_vs_buy_and_hold_pct",
    ):
        assert k in om, f"Missing metric {k}"
    assert om["signal_count"] > 0

    # (4.3) 零前視偏誤截斷測試：劇烈竄改最後 10 日未來價格，先前已完成之交易必須 100% 一模一樣
    cutoff_date = cyc_bars[-11]["Date"]
    shock_bars = copy.deepcopy(cyc_bars)
    for k in range(len(shock_bars) - 10, len(shock_bars)):
        shock_bars[k]["Open"] = 10.0
        shock_bars[k]["High"] = 12.0
        shock_bars[k]["Low"] = 9.0
        shock_bars[k]["Close"] = 10.0
        shock_bars[k]["AdjClose"] = 10.0

    wf_shock = run_v8_walkforward_backtest(
        ticker_code="2330.TW",
        records=shock_bars,
        warmup_days=252,
        test_days=126,
        step_days=126,
    )
    orig_prior_trades = [t for t in wf_res["trades"] if t["exec_exit_date"] <= cutoff_date]
    shock_prior_trades = [t for t in wf_shock["trades"] if t["exec_exit_date"] <= cutoff_date]
    assert len(orig_prior_trades) > 0
    assert orig_prior_trades == shock_prior_trades, "Look-ahead bias detected: modifying last 10 days altered past trades!"

    # (4.4) 參數擾動敏感度測試 (1.5 / 2.0 / 2.5)
    pert = run_perturbation_check(
        ticker_code="2330.TW",
        records=cyc_bars,
        atr_stop_multipliers=(1.5, 2.0, 2.5),
    )
    assert pert["status"] == "OK" and len(pert["scenarios"]) == 3
    assert "overfitting_disclaimer_zh" in pert

    report["T4_WALKFORWARD_AND_ZERO_LOOKAHEAD"] = {
        "status": "PASS",
        "detail": (
            f"Folds={len(wf_res['folds'])}, Trades={om['signal_count']}, "
            f"CAGR={om['cagr_pct']}%, Sharpe={om['sharpe_ratio']}, Sortino={om['sortino_ratio']}, "
            f"Calmar={om['calmar_ratio']}, MDD={om['max_drawdown_pct']}%, OOS+={om['oos_positive_folds_pct']}%; "
            f"竄改最後10日未來價格，前 {len(orig_prior_trades)} 筆已成交交易差異=0"
        ),
    }

    # ── T5: 三層風險檢核引擎 (45萬底線、ATR波動縮減、8%減半 / 15%熔斷、2330穿透集中度) ──
    synthetic_holdings = {"2330": 100, "0050": 1000, "006208": 200}
    synthetic_prices = {"2330": 1000.0, "0050": 200.0, "006208": 120.0}

    # (5.1) 現金低於 45 萬底線 -> 攔截為 0
    r_blocked = evaluate_three_layer_risk_audit(
        ticker_code="2330.TW", entry_price=1000.0, stop_loss_price=950.0,
        confirmed_cash_twd=430000.0, portfolio_equity_twd=1_000_000.0,
        requested_budget_twd=15000.0, current_drawdown_pct=0.0,
    )
    assert r_blocked["overall_status"] == "BLOCKED_BY_HOUSEHOLD_FLOOR"
    assert r_blocked["approved_budget_twd"] == 0 and r_blocked["approved_shares"] == 0

    # (5.2) 高波動 ATR 風險距離放大 -> 自動縮減股數 < 低波動股數
    r_low_vol = evaluate_three_layer_risk_audit(
        ticker_code="2308.TW", entry_price=200.0, atr14=5.0, atr_stop_mult=2.0,  # risk/sh=10
        confirmed_cash_twd=600000.0, portfolio_equity_twd=500000.0, risk_per_trade_pct=1.0,  # risk_budget=5000 -> 500sh (capped by cash)
        requested_budget_twd=15000.0, current_drawdown_pct=2.0,
    )
    r_high_vol = evaluate_three_layer_risk_audit(
        ticker_code="2308.TW", entry_price=200.0, atr14=40.0, atr_stop_mult=2.0,  # risk/sh=80
        confirmed_cash_twd=600000.0, portfolio_equity_twd=500000.0, risk_per_trade_pct=1.0,  # risk_budget=5000 -> 62sh
        requested_budget_twd=15000.0, current_drawdown_pct=2.0,
    )
    assert r_high_vol["layer2_atr_position_sizing"]["atr_risk_budget_shares"] < r_low_vol["layer2_atr_position_sizing"]["atr_risk_budget_shares"]
    assert r_high_vol["approved_shares"] < r_low_vol["approved_shares"]
    assert r_high_vol["binding_constraint"] == "LAYER2_ATR_RISK_BUDGET"

    # (5.3) 第三層回撤護欄：NORMAL (<8%) vs CAUTION_HALF_SIZE (8%~15%) vs CIRCUIT_BREAKER_HALT (>=15%)
    r_normal = evaluate_three_layer_risk_audit(
        ticker_code="0050.TW", entry_price=100.0, stop_loss_price=95.0,
        confirmed_cash_twd=600000.0, portfolio_equity_twd=1_000_000.0, risk_per_trade_pct=1.5,
        requested_budget_twd=15000.0, current_drawdown_pct=5.0,
        holdings=synthetic_holdings, all_prices_map=synthetic_prices,
        tsmc_warning_threshold_pct=50.0,
    )
    r_half = evaluate_three_layer_risk_audit(
        ticker_code="0050.TW", entry_price=100.0, stop_loss_price=95.0,
        confirmed_cash_twd=600000.0, portfolio_equity_twd=1_000_000.0, risk_per_trade_pct=1.5,
        requested_budget_twd=15000.0, current_drawdown_pct=10.0,
        holdings=synthetic_holdings, all_prices_map=synthetic_prices,
        tsmc_warning_threshold_pct=50.0,
    )
    r_halt = evaluate_three_layer_risk_audit(
        ticker_code="0050.TW", entry_price=100.0, stop_loss_price=95.0,
        confirmed_cash_twd=600000.0, portfolio_equity_twd=1_000_000.0, risk_per_trade_pct=1.5,
        requested_budget_twd=15000.0, current_drawdown_pct=15.0,
        holdings=synthetic_holdings, all_prices_map=synthetic_prices,
        tsmc_warning_threshold_pct=50.0,
    )
    assert r_normal["layer3_drawdown_and_concentration"]["circuit_breaker"]["status"] == "NORMAL"
    assert r_half["layer3_drawdown_and_concentration"]["circuit_breaker"]["status"] == "CAUTION_HALF_SIZE"
    assert r_half["approved_shares"] == r_normal["approved_shares"] // 2
    assert r_halt["layer3_drawdown_and_concentration"]["circuit_breaker"]["status"] == "CIRCUIT_BREAKER_HALT"
    assert r_halt["approved_budget_twd"] == 0 and r_halt["approved_shares"] == 0

    # (5.4) 2330 直接＋ETF 穿透集中度警示（100% 虛擬測試持股）
    assert r_normal["layer3_drawdown_and_concentration"]["tsmc_concentration_alert"] is True
    assert r_normal["layer3_drawdown_and_concentration"]["tsmc_2330_exposure"]["via_etf_value_twd"] > 0
    assert "2330" in (r_normal["layer3_drawdown_and_concentration"]["tsmc_concentration_warning_zh"] or "")

    # 測試 peak -> equity 自動推算回撤
    cb_peak = evaluate_drawdown_circuit_breaker(portfolio_peak_equity_twd=1_000_000.0, portfolio_equity_twd=840_000.0)
    assert cb_peak["status"] == "CIRCUIT_BREAKER_HALT" and cb_peak["drawdown_pct"] == 16.0

    report["T5_THREE_LAYER_RISK_AUDIT"] = {
        "status": "PASS",
        "detail": (
            f"45萬底線攔截=0; 高波動縮減 {r_low_vol['approved_shares']}->{r_high_vol['approved_shares']}股; "
            f"回撤NORMAL({r_normal['approved_shares']}股)/HALF({r_half['approved_shares']}股)/HALT(NT${r_halt['approved_budget_twd']}); "
            f"2330穿透占股票 {r_normal['layer3_drawdown_and_concentration']['tsmc_2330_exposure']['pct_of_equity_portfolio']}% 警示觸發"
        ),
    }

    # ── T6: FastAPI TestClient 契約測試 (三個 V8 API 端點) ──
    client = TestClient(app)
    mock_payload = {
        "records": cyc_bars,
        "market_ts": 1793856600,
        "fetched_at_ts": 1793856600.0,
        "cached_at_ts": 1793856600.0,
        "is_meta_appended": False,
    }
    with patch("app.main.fetch_via_yahoo_api", return_value=mock_payload):
        resp_strat = client.get("/api/v1/v8/strategy/2330.TW")
        assert resp_strat.status_code == 200
        j_strat = resp_strat.json()
        assert j_strat["success"] is True and j_strat["api_version"] == "8.0.0"
        assert j_strat["strategy"]["regime"]["current"] in ("BULL_TREND", "RANGE_CONSOLIDATION", "BEAR_TREND", "HIGH_VOL_CRISIS")
        assert "exit_framework" in j_strat["strategy"] and "entry_signal" in j_strat["strategy"]

        resp_wf = client.get("/api/v1/v8/walkforward/2330.TW?include_perturbation=true")
        assert resp_wf.status_code == 200
        j_wf = resp_wf.json()
        assert j_wf["success"] is True and j_wf["walkforward"]["status"] == "OK"
        assert len(j_wf["walkforward"]["folds"]) >= 3
        assert j_wf["perturbation_check"]["status"] == "OK"

        resp_bad = client.get("/api/v1/v8/strategy/INVALID$$$")
        assert resp_bad.status_code == 400

    # POST /api/v1/v8/risk-audit（直接提供價格免外部連線）
    resp_risk = client.post(
        "/api/v1/v8/risk-audit",
        json={
            "ticker": "0050.TW",
            "entry_price": 100.0,
            "stop_loss_price": 95.0,
            "confirmed_cash_twd": 600000.0,
            "portfolio_equity_twd": 1_000_000.0,
            "risk_per_trade_pct": 1.5,
            "requested_budget_twd": 15000.0,
            "current_drawdown_pct": 16.0,
            "holdings": synthetic_holdings,
            "custom_prices": synthetic_prices,
            "tsmc_warning_threshold_pct": 50.0,
        },
    )
    assert resp_risk.status_code == 200
    assert "no-store" in resp_risk.headers.get("cache-control", "")
    j_risk = resp_risk.json()
    assert j_risk["success"] is True and j_risk["api_version"] == "8.0.0"
    assert j_risk["risk_audit"]["overall_status"] == "HALTED_BY_CIRCUIT_BREAKER"
    assert j_risk["risk_audit"]["approved_budget_twd"] == 0
    assert j_risk["risk_audit"]["layer3_drawdown_and_concentration"]["tsmc_concentration_alert"] is True

    report["T6_API_CONTRACT_TESTS"] = {
        "status": "PASS",
        "detail": "GET /api/v1/v8/strategy/{ticker}, GET /api/v1/v8/walkforward/{ticker}, POST /api/v1/v8/risk-audit (含 no-store 標頭與錯誤處理) 契約測試全數通過",
    }

    return report


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    res = run_v8_tests()
    print(json.dumps(res, ensure_ascii=False, indent=2))
