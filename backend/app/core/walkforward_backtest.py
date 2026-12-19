"""
walkforward_backtest.py — V8.0 多摺滾動步進回測引擎 (Walk-Forward Validation)
嚴格遵守：
1. 採用 AdjClose 還原權息調整 OHLC 序列，避免除權息缺口扭曲均線與報酬。
2. 多摺滾動步進驗證：預設訓練暖機期 252 日、樣本外測試期 126 日、步長 126 日。
   資料不足時明確回傳 INSUFFICIENT_DATA，絕不強行回測。
3. 零前視偏誤 (Zero Look-Ahead)：
   - 第 t 日收盤確認訊號，嚴格於第 t+1 日開盤價 (Open_{t+1}) 執行。
   - 納入法定手續費 (0.1425%)、證交稅 (個股 0.3% / ETF 0.1%) 與滑價 (10 bps)。
4. 完整風險調整績效指標：
   - CAGR、Max Drawdown、Sharpe、Sortino、Calmar、Expectancy、Profit Factor、OOS Positive Folds %
   - 同期間 Buy & Hold 基準與超額報酬。
5. 提供 run_perturbation_check() 驗證 atr_stop_mult (1.5 / 2.0 / 2.5) 參數穩健度。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .adaptive_strategy_engine import (
    CORE_MARKET_CAP_ETFS,
    compute_initial_hard_stop,
    evaluate_adaptive_strategy_timeline,
    evaluate_position_exit_step,
)
from .granville_backtest import _compute_adjusted_series
from .household_risk import DEFAULT_FEE_SCHEDULE
from .indicators import round_twd, validate_and_sort_records

TRADING_DAYS_PER_YEAR = 252.0

OVERFITTING_DISCLAIMER_ZH = (
    "防過度擬合聲明：歷史滾動步進回測與參數擾動結果僅供策略穩健性檢視，"
    "不代表未來必然獲利；參數過度貼合單一歷史區間可能造成樣本外績效衰退。"
)


def _compute_return_and_risk_metrics(
    *,
    equity_curve: List[float],
    trades: List[Dict[str, Any]],
    buy_and_hold_return_pct: float,
    risk_free_rate_annual: float = 0.015,
) -> Dict[str, Any]:
    """由日頻淨值曲線與已平倉交易清單計算完整風險調整績效指標。"""
    n_eq = len(equity_curve)
    if n_eq < 2 or equity_curve[0] <= 0:
        total_ret_pct = 0.0
        cagr_pct = 0.0
        mdd_pct = 0.0
        sharpe = 0.0
        sortino = 0.0
        calmar = 0.0
    else:
        start_eq = equity_curve[0]
        end_eq = equity_curve[-1]
        total_ret_pct = (end_eq / start_eq - 1.0) * 100.0
        n_days = max(1, n_eq - 1)
        years = n_days / TRADING_DAYS_PER_YEAR
        if end_eq > 0 and years > 0:
            cagr_pct = ((end_eq / start_eq) ** (1.0 / years) - 1.0) * 100.0
        else:
            cagr_pct = -100.0

        peak = start_eq
        max_dd = 0.0
        for v in equity_curve:
            if v > peak:
                peak = v
            if peak > 0:
                dd = (v - peak) / peak * 100.0
                if dd < max_dd:
                    max_dd = dd
        mdd_pct = max_dd

        daily_rets: List[float] = [
            (equity_curve[i] / equity_curve[i - 1] - 1.0)
            if equity_curve[i - 1] > 0
            else 0.0
            for i in range(1, n_eq)
        ]
        rf_daily = risk_free_rate_annual / TRADING_DAYS_PER_YEAR
        excess_rets = [r - rf_daily for r in daily_rets]
        m_ex = sum(excess_rets) / float(len(excess_rets))

        # Sharpe ratio (sample std ddof=1)
        if len(excess_rets) >= 2:
            var = sum((r - m_ex) ** 2 for r in excess_rets) / float(len(excess_rets) - 1)
            std = math.sqrt(var)
            sharpe = (m_ex / std) * math.sqrt(TRADING_DAYS_PER_YEAR) if std > 1e-12 else 0.0
        else:
            sharpe = 0.0

        # Sortino ratio (downside deviation below rf_daily)
        downside_sq = [min(0.0, r) ** 2 for r in excess_rets]
        downside_dev = math.sqrt(sum(downside_sq) / float(len(excess_rets)))
        if downside_dev > 1e-12:
            sortino = (m_ex / downside_dev) * math.sqrt(TRADING_DAYS_PER_YEAR)
        else:
            sortino = 99.9 if m_ex > 1e-12 else 0.0

        # Calmar ratio = CAGR / |MDD|
        abs_mdd = abs(mdd_pct)
        if abs_mdd > 1e-6:
            calmar = cagr_pct / abs_mdd
        else:
            calmar = 99.9 if cagr_pct > 0 else 0.0

    sig_cnt = len(trades)
    if sig_cnt == 0:
        return {
            "signal_count": 0,
            "win_rate_pct": None,
            "avg_gain_pct": None,
            "avg_loss_pct": None,
            "expectancy_pct": None,
            "profit_factor": None,
            "total_return_pct": round_twd(total_ret_pct, 2),
            "cagr_pct": round_twd(cagr_pct, 2),
            "max_drawdown_pct": round_twd(mdd_pct, 2),
            "sharpe_ratio": round_twd(sharpe, 3),
            "sortino_ratio": round_twd(sortino, 3),
            "calmar_ratio": round_twd(calmar, 3),
            "buy_and_hold_return_pct": round_twd(buy_and_hold_return_pct, 2),
            "excess_vs_buy_and_hold_pct": round_twd(total_ret_pct - buy_and_hold_return_pct, 2),
        }

    rets = [float(t["net_return_after_cost_pct"]) for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]

    win_prob = len(wins) / float(sig_cnt)
    avg_gain = (sum(wins) / float(len(wins))) if wins else 0.0
    avg_loss = (sum(losses) / float(len(losses))) if losses else 0.0
    expectancy = win_prob * avg_gain + (1.0 - win_prob) * avg_loss

    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (
        (gross_profit / gross_loss)
        if gross_loss > 0
        else (99.9 if gross_profit > 0 else 0.0)
    )

    return {
        "signal_count": sig_cnt,
        "win_rate_pct": round_twd(win_prob * 100.0, 2),
        "avg_gain_pct": round_twd(avg_gain, 2),
        "avg_loss_pct": round_twd(avg_loss, 2),
        "expectancy_pct": round_twd(expectancy, 2),
        "profit_factor": round_twd(profit_factor, 2),
        "total_return_pct": round_twd(total_ret_pct, 2),
        "cagr_pct": round_twd(cagr_pct, 2),
        "max_drawdown_pct": round_twd(mdd_pct, 2),
        "sharpe_ratio": round_twd(sharpe, 3),
        "sortino_ratio": round_twd(sortino, 3),
        "calmar_ratio": round_twd(calmar, 3),
        "buy_and_hold_return_pct": round_twd(buy_and_hold_return_pct, 2),
        "excess_vs_buy_and_hold_pct": round_twd(total_ret_pct - buy_and_hold_return_pct, 2),
    }


def _simulate_oos_execution(
    *,
    adj_records: List[Dict[str, Any]],
    daily_signals: List[Dict[str, Any]],
    start_idx: int,
    asset_type: str,
    fee_schedule: Dict[str, Any],
    atr_stop_mult: float = 2.0,
    chandelier_activation_mult: float = 1.5,
    chandelier_trail_mult: float = 2.5,
) -> Tuple[List[float], List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """
    自 start_idx 起嚴格以 t 日收盤決策、t+1 日開盤含稅費與滑價成交之方式模擬淨值曲線。
    保證：絕不提前存取 t 之後的收盤價，修改未來最後 10 日資料不會改變先前已完成之任何交易。
    """
    n = len(adj_records)
    comm_rate = float(fee_schedule.get("commission_rate", 0.001425))
    slip_rate = float(fee_schedule.get("slippage_bps", 10)) / 10000.0
    sell_tax = float(
        fee_schedule.get("sell_tax_rate_etf", 0.001)
        if asset_type == "etf"
        else fee_schedule.get("sell_tax_rate_stock", 0.003)
    )

    cash = 1.0
    shares = 0.0
    in_pos = False
    pending_entry: Optional[Dict[str, Any]] = None
    pending_exit: Optional[Dict[str, Any]] = None

    pos_entry_idx = -1
    pos_entry_date = ""
    pos_signal_date = ""
    pos_entry_type = ""
    pos_entry_regime = ""
    pos_entry_open_raw = 0.0
    pos_entry_eff_cost = 0.0
    pos_equity_before_entry = 1.0
    pos_peak_high = 0.0
    pos_active_stop = 0.0
    pos_chandelier_active = False
    pos_initial_stop = 0.0

    equity_curve: List[float] = []
    trades: List[Dict[str, Any]] = []

    for i in range(start_idx, n):
        rec = adj_records[i]
        op = float(rec["Open"])
        hi = float(rec["High"])
        cl = float(rec["Close"])
        dt = rec["Date"]
        sig = daily_signals[i]

        # 1. 開盤執行前一交易日 (i-1) 收盤產生之待執行單
        if pending_exit is not None and in_pos:
            exec_sell_price = op * (1.0 - slip_rate)
            proceeds = shares * exec_sell_price * (1.0 - comm_rate - sell_tax)
            cash = proceeds
            shares = 0.0
            in_pos = False
            net_ret_pct = (cash / pos_equity_before_entry - 1.0) * 100.0
            trades.append({
                "signal_date": pos_signal_date,
                "exec_entry_date": pos_entry_date,
                "exec_entry_price": round_twd(pos_entry_open_raw, 2),
                "entry_type": pos_entry_type,
                "entry_regime": pos_entry_regime,
                "initial_stop_price": round_twd(pos_initial_stop, 2),
                "exit_signal_date": pending_exit["exit_signal_date"],
                "exec_exit_date": dt,
                "exec_exit_price": round_twd(op, 2),
                "exit_reason_code": pending_exit["exit_reason_code"],
                "exit_reason_zh": pending_exit["exit_reason_zh"],
                "holding_days": max(1, i - pos_entry_idx),
                "net_return_after_cost_pct": round_twd(net_ret_pct, 2),
                "equity_after": round_twd(cash, 6),
            })
            pending_exit = None
        elif pending_entry is not None and not in_pos:
            if op > 0:
                exec_buy_price = op * (1.0 + slip_rate)
                pos_equity_before_entry = cash
                shares = cash / (exec_buy_price * (1.0 + comm_rate))
                cash = 0.0
                in_pos = True
                pos_entry_idx = i
                pos_entry_date = dt
                pos_signal_date = pending_entry["signal_date"]
                pos_entry_type = pending_entry["entry_type"]
                pos_entry_regime = pending_entry["entry_regime"]
                pos_entry_open_raw = op
                pos_entry_eff_cost = exec_buy_price * (1.0 + comm_rate)
                pos_peak_high = max(op, hi)
                pos_chandelier_active = False

                init_stop_info = compute_initial_hard_stop(
                    entry_price=op,
                    atr14=pending_entry["atr14_raw"],
                    swing_low_20=pending_entry["swing_low_20"],
                    atr_stop_mult=atr_stop_mult,
                )
                pos_active_stop = float(init_stop_info["initial_stop_raw"])
                pos_initial_stop = pos_active_stop
            pending_entry = None

        # 2. 計算當日收盤總淨值 (Mark-to-Market)
        if in_pos:
            mark_val = shares * cl * (1.0 - slip_rate) * (1.0 - comm_rate - sell_tax)
            total_eq = cash + mark_val
        else:
            total_eq = cash
        equity_curve.append(total_eq)

        # 3. 收盤後依據截至第 i 日 (Point-in-Time) 資料決定次日開盤動作
        if i == n - 1:
            # 最後一日無下一交易日可成交
            break

        if in_pos:
            exit_step = evaluate_position_exit_step(
                entry_price=pos_entry_open_raw,
                current_high=hi,
                current_close=cl,
                atr14=sig["atr14_raw"],
                peak_high=pos_peak_high,
                active_stop=pos_active_stop,
                chandelier_active=pos_chandelier_active,
                regime=sig["regime"],
                consecutive_days_below_ma60=sig["consecutive_days_below_ma60"],
                is_core_etf=False,  # 波段回測評估實際出場紀律（核心ETF保護標記仍保留於輸出契約）
                chandelier_activation_mult=chandelier_activation_mult,
                chandelier_trail_mult=chandelier_trail_mult,
            )
            pos_peak_high = exit_step["peak_high"]
            pos_active_stop = exit_step["active_stop_price"]
            pos_chandelier_active = exit_step["chandelier_active"]

            if exit_step["should_exit"]:
                pending_exit = {
                    "exit_signal_date": dt,
                    "exit_reason_code": exit_step["exit_reason_code"],
                    "exit_reason_zh": exit_step["exit_reason_zh"],
                }
        else:
            if sig["signal"] == "BUY":
                pending_entry = {
                    "signal_date": dt,
                    "entry_type": sig["entry_type"] or "ADAPTIVE_BUY",
                    "entry_regime": sig["regime"],
                    "atr14_raw": sig["atr14_raw"],
                    "swing_low_20": sig["swing_low_20"],
                }

    open_position: Optional[Dict[str, Any]] = None
    if in_pos:
        last_close = float(adj_records[-1]["Close"])
        unrealized_pct = (
            (last_close * (1.0 - slip_rate) * (1.0 - comm_rate - sell_tax) / pos_entry_eff_cost - 1.0) * 100.0
            if pos_entry_eff_cost > 0
            else 0.0
        )
        open_position = {
            "signal_date": pos_signal_date,
            "exec_entry_date": pos_entry_date,
            "exec_entry_price": round_twd(pos_entry_open_raw, 2),
            "active_stop_price": round_twd(pos_active_stop, 2),
            "chandelier_active": pos_chandelier_active,
            "unrealized_return_pct": round_twd(unrealized_pct, 2),
            "last_mark_date": adj_records[-1]["Date"],
            "last_mark_close": round_twd(last_close, 2),
        }

    return equity_curve, trades, open_position


def run_v8_walkforward_backtest(
    *,
    ticker_code: str,
    records: List[Dict[str, Any]],
    asset_type: Optional[str] = None,
    warmup_days: int = 252,
    test_days: int = 126,
    step_days: int = 126,
    atr_stop_mult: float = 2.0,
    chandelier_activation_mult: float = 1.5,
    chandelier_trail_mult: float = 2.5,
    fee_schedule: Optional[Dict[str, Any]] = None,
    risk_free_rate_annual: float = 0.015,
) -> Dict[str, Any]:
    """
    執行 V8.0 多摺滾動步進回測 (Walk-Forward Validation)。
    預設：暖機訓練期 252 日、OOS 測試期 126 日、步長 126 日。
    資料少於 warmup_days + test_days 時回傳 status="INSUFFICIENT_DATA"。
    """
    clean_code = ticker_code.replace(".TW", "").replace(".TWO", "").strip()
    is_etf = (asset_type == "etf") or (clean_code in CORE_MARKET_CAP_ETFS) or clean_code.startswith("00")
    resolved_asset_type = "etf" if is_etf else "stock"

    fs = {**DEFAULT_FEE_SCHEDULE, "slippage_bps": 10, **(fee_schedule or {})}
    comm_rate = float(fs.get("commission_rate", 0.001425))
    slip_rate = float(fs.get("slippage_bps", 10)) / 10000.0
    sell_tax = float(
        fs.get("sell_tax_rate_etf", 0.001)
        if resolved_asset_type == "etf"
        else fs.get("sell_tax_rate_stock", 0.003)
    )

    cleaned, q_meta = validate_and_sort_records(records, duplicate_policy="dedup_keep_last")
    n = len(cleaned)
    min_required = warmup_days + test_days
    if n < min_required:
        return {
            "status": "INSUFFICIENT_DATA",
            "engine_version": "8.0.0",
            "ticker": f"{clean_code}.TW",
            "code": clean_code,
            "asset_type": resolved_asset_type,
            "valid_trading_days": n,
            "min_required_days": min_required,
            "warmup_days": warmup_days,
            "test_days": test_days,
            "step_days": step_days,
            "message_zh": (
                f"標的 {clean_code} 有效歷史交易日僅 {n} 日，"
                f"少於多摺滾動步進回測最低需求 {min_required} 日（暖機 {warmup_days} + 測試 {test_days}），絕不強行回測。"
            ),
            "folds": [],
            "trades": [],
            "overfitting_disclaimer_zh": OVERFITTING_DISCLAIMER_ZH,
        }

    # 採用 AdjClose 還原權息調整 OHLC 序列
    adj_records = _compute_adjusted_series(cleaned)

    # Point-in-Time 產生逐日訊號（內部嚴格禁止任何前視讀取）
    timeline = evaluate_adaptive_strategy_timeline(
        records=adj_records,
        ticker_code=clean_code,
        asset_type=resolved_asset_type,
        atr_stop_mult=atr_stop_mult,
        chandelier_activation_mult=chandelier_activation_mult,
        chandelier_trail_mult=chandelier_trail_mult,
    )
    daily_signals = timeline["daily_signals"]

    # 建構多摺滾動步進視窗 (train_start, train_end, oos_start, oos_end)
    folds_def: List[Tuple[int, int, int, int]] = []
    oos_start = warmup_days
    while oos_start + test_days <= n:
        train_start = max(0, oos_start - warmup_days)
        train_end = oos_start - 1
        oos_end = oos_start + test_days - 1
        folds_def.append((train_start, train_end, oos_start, oos_end))
        oos_start += step_days

    # 若最後剩餘一段未滿完整 test_days，仍納入一個尾端摺（至少 >= 20 日）以善用所有 OOS 樣本
    if folds_def:
        last_covered_end = folds_def[-1][3]
        if (n - 1 - last_covered_end) >= 20:
            rem_start = last_covered_end + 1
            folds_def.append((max(0, rem_start - warmup_days), rem_start - 1, rem_start, n - 1))

    # 全樣本外連續執行模擬（自 warmup_days 起至 n-1）
    oos_equity_curve, all_trades, open_pos = _simulate_oos_execution(
        adj_records=adj_records,
        daily_signals=daily_signals,
        start_idx=warmup_days,
        asset_type=resolved_asset_type,
        fee_schedule=fs,
        atr_stop_mult=atr_stop_mult,
        chandelier_activation_mult=chandelier_activation_mult,
        chandelier_trail_mult=chandelier_trail_mult,
    )

    # Buy & Hold 基準報酬（同期間 warmup_days 開盤買入持有至末日收盤，含雙邊成本）
    bh_entry = float(adj_records[warmup_days]["Open"]) * (1.0 + slip_rate) * (1.0 + comm_rate)
    bh_exit = float(adj_records[-1]["Close"]) * (1.0 - slip_rate) * (1.0 - comm_rate - sell_tax)
    bh_full_ret_pct = ((bh_exit / bh_entry - 1.0) * 100.0) if bh_entry > 0 else 0.0

    # 各摺 OOS 績效統計
    folds_report: List[Dict[str, Any]] = []
    positive_folds = 0
    for f_idx, (tr_s, tr_e, te_s, te_e) in enumerate(folds_def, start=1):
        eq_slice = oos_equity_curve[te_s - warmup_days : te_e - warmup_days + 1]
        te_start_dt = adj_records[te_s]["Date"]
        te_end_dt = adj_records[te_e]["Date"]
        fold_trades = [
            tr for tr in all_trades if te_start_dt <= tr["exec_entry_date"] <= te_end_dt
        ]
        f_bh_in = float(adj_records[te_s]["Open"]) * (1.0 + slip_rate) * (1.0 + comm_rate)
        f_bh_out = float(adj_records[te_e]["Close"]) * (1.0 - slip_rate) * (1.0 - comm_rate - sell_tax)
        f_bh_pct = ((f_bh_out / f_bh_in - 1.0) * 100.0) if f_bh_in > 0 else 0.0

        f_metrics = _compute_return_and_risk_metrics(
            equity_curve=eq_slice,
            trades=fold_trades,
            buy_and_hold_return_pct=f_bh_pct,
            risk_free_rate_annual=risk_free_rate_annual,
        )
        if f_metrics["total_return_pct"] > 0:
            positive_folds += 1

        folds_report.append({
            "fold_id": f_idx,
            "train_period": {"start": adj_records[tr_s]["Date"], "end": adj_records[tr_e]["Date"], "days": tr_e - tr_s + 1},
            "oos_period": {"start": te_start_dt, "end": te_end_dt, "days": te_e - te_s + 1},
            "metrics": f_metrics,
        })

    oos_positive_folds_pct = (
        round_twd(positive_folds / float(len(folds_report)) * 100.0, 2)
        if folds_report
        else 0.0
    )

    overall_metrics = _compute_return_and_risk_metrics(
        equity_curve=oos_equity_curve,
        trades=all_trades,
        buy_and_hold_return_pct=bh_full_ret_pct,
        risk_free_rate_annual=risk_free_rate_annual,
    )
    overall_metrics["oos_positive_folds_pct"] = oos_positive_folds_pct
    overall_metrics["total_folds"] = len(folds_report)
    overall_metrics["positive_folds"] = positive_folds

    return {
        "status": "OK",
        "engine_version": "8.0.0",
        "ticker": f"{clean_code}.TW",
        "code": clean_code,
        "asset_type": resolved_asset_type,
        "is_core_etf": clean_code in CORE_MARKET_CAP_ETFS or is_etf,
        "never_full_liquidation_on_single_tech_signal": bool(clean_code in CORE_MARKET_CAP_ETFS or is_etf),
        "valid_trading_days": n,
        "data_quality": q_meta,
        "parameters": {
            "warmup_days": warmup_days,
            "test_days": test_days,
            "step_days": step_days,
            "atr_stop_mult": atr_stop_mult,
            "chandelier_activation_mult": chandelier_activation_mult,
            "chandelier_trail_mult": chandelier_trail_mult,
            "commission_rate": comm_rate,
            "sell_tax_rate": sell_tax,
            "slippage_bps": fs.get("slippage_bps", 10),
        },
        "periods": {
            "full_history": {"start": adj_records[0]["Date"], "end": adj_records[-1]["Date"], "days": n},
            "oos_aggregate": {"start": adj_records[warmup_days]["Date"], "end": adj_records[-1]["Date"], "days": n - warmup_days},
        },
        "overall_oos_metrics": overall_metrics,
        "folds": folds_report,
        "trades": all_trades,
        "open_position": open_pos,
        "execution_and_anti_leakage_spec": {
            "price_adjustment": "AdjClose 比例同步調整 OHLC",
            "signal_timing": "第 t 日收盤確認（嚴格僅讀 0..t 資料，零前視偏誤）",
            "execution_timing": "第 t+1 日開盤價 (Open_{t+1}) 含手續費、證交稅與滑價成交",
            "core_etf_simulation_note_zh": (
                "核心市值型 ETF 回測為評估波段訊號品質仍模擬停損／體制出場，惟實務建議維持核心底倉不全清。"
                if (clean_code in CORE_MARKET_CAP_ETFS or is_etf)
                else "個股回測依三段式動態出場執行。"
            ),
            "overfitting_disclaimer_zh": OVERFITTING_DISCLAIMER_ZH,
        },
    }


def run_perturbation_check(
    *,
    ticker_code: str,
    records: List[Dict[str, Any]],
    asset_type: Optional[str] = None,
    atr_stop_multipliers: Sequence[float] = (1.5, 2.0, 2.5),
    warmup_days: int = 252,
    test_days: int = 126,
    step_days: int = 126,
    fee_schedule: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    參數擾動敏感度測試：比較 atr_stop_mult (預設 1.5 / 2.0 / 2.5) 對 OOS 績效的影響，
    以評估策略是否對單一停損參數過度敏感（防止過度擬合）。
    """
    scenarios: List[Dict[str, Any]] = []
    returns: List[float] = []
    mdds: List[float] = []
    sharpes: List[float] = []

    for mult in atr_stop_multipliers:
        res = run_v8_walkforward_backtest(
            ticker_code=ticker_code,
            records=records,
            asset_type=asset_type,
            warmup_days=warmup_days,
            test_days=test_days,
            step_days=step_days,
            atr_stop_mult=float(mult),
            fee_schedule=fee_schedule,
        )
        if res["status"] != "OK":
            return {
                "status": res["status"],
                "ticker": res.get("ticker", ticker_code),
                "message_zh": res.get("message_zh", "資料不足，無法執行參數擾動敏感度測試。"),
                "scenarios": [],
                "overfitting_disclaimer_zh": OVERFITTING_DISCLAIMER_ZH,
            }

        m = res["overall_oos_metrics"]
        returns.append(float(m["total_return_pct"]))
        mdds.append(float(m["max_drawdown_pct"]))
        sharpes.append(float(m["sharpe_ratio"]))
        scenarios.append({
            "atr_stop_mult": float(mult),
            "signal_count": m["signal_count"],
            "total_return_pct": m["total_return_pct"],
            "cagr_pct": m["cagr_pct"],
            "max_drawdown_pct": m["max_drawdown_pct"],
            "sharpe_ratio": m["sharpe_ratio"],
            "sortino_ratio": m["sortino_ratio"],
            "calmar_ratio": m["calmar_ratio"],
            "win_rate_pct": m["win_rate_pct"],
            "expectancy_pct": m["expectancy_pct"],
            "profit_factor": m["profit_factor"],
            "oos_positive_folds_pct": m["oos_positive_folds_pct"],
        })

    return_spread = round_twd(max(returns) - min(returns), 2) if returns else 0.0
    mdd_spread = round_twd(max(mdds) - min(mdds), 2) if mdds else 0.0
    sharpe_spread = round_twd(max(sharpes) - min(sharpes), 3) if sharpes else 0.0
    is_robust = (return_spread <= 25.0) and (sharpe_spread <= 1.0)

    return {
        "status": "OK",
        "ticker": f"{ticker_code.replace('.TW', '').replace('.TWO', '').strip()}.TW",
        "parameter_tested": "atr_stop_mult",
        "tested_values": [float(x) for x in atr_stop_multipliers],
        "scenarios": scenarios,
        "sensitivity_summary": {
            "return_spread_pct": return_spread,
            "mdd_spread_pct": mdd_spread,
            "sharpe_spread": sharpe_spread,
            "is_parameter_stable": is_robust,
            "assessment_zh": (
                "參數擾動區間內報酬與夏普比率變化溫和，無明顯單點過度擬合跡象。"
                if is_robust
                else "⚠️ 參數擾動下績效差異較大，對停損倍數具高度敏感性，請審慎避免過度擬合。"
            ),
        },
        "overfitting_disclaimer_zh": OVERFITTING_DISCLAIMER_ZH,
    }
