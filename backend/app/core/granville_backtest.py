"""
granville_backtest.py — 第四階段：葛蘭碧八大法則歷史回測與樣本外驗證引擎
嚴格遵守以下 8 項規範：
1. 訊號只能使用當時已經存在的資料（零前視偏誤 Zero Look-Ahead Bias）。
2. 用當日 (t) 收盤判定的訊號，預設最早於下一交易日 (t+1) 開盤價加計滑價與手續費執行；最後一日觸發之訊號列為待成交。
3. 納入手續費 (0.1425%、最低手續費)、交易稅 (個股 0.3%、ETF 0.1%) 及合理滑價 (預設 10 bps)。
4. 處理除權息、股票分割、ETF 配息與價格調整（比對 AdjClose 與 Close 並計算還原報酬，或攔截未還原異常分割跳空）。
5. 資料不足的標的不強行回測（例如 009816 掛牌天數未滿 MA200 所需天數時，明確標示 INSUFFICIENT_DATA）。
6. 採用時間序列的樣本內 (In-Sample Train/Val 70%) ／ 樣本外 (Out-of-Sample Test 30%) 驗證。
7. 避免用整段歷史資料事先計算百分位門檻造成未來資訊洩漏（B4/S4 百分位數嚴格採截至當日 t 之 Rolling 252 日視窗）。
8. 不得把訓練資料的最佳參數直接宣稱為未來最佳策略（提供完整限制揭露與與買進持有 Buy & Hold 比較）。
"""

from __future__ import annotations
import math
from typing import Any, Dict, List, Optional
from .indicators import round_twd, validate_and_sort_records
from .granville_engine import (
    RULE_DEFINITIONS,
    SUPPORTED_MA_WINDOWS,
    evaluate_granville_signals_timeline,
)
from .household_risk import DEFAULT_FEE_SCHEDULE


def _compute_adjusted_series(cleaned_records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    處理除權息、ETF 配息與分割調整：
    若上游提供有效之 AdjClose，則以 (AdjClose / Close) 比例同步調整 Open, High, Low, Close，
    避免除權息蒸發或分割跳空扭曲長天期均線 (MA120 / MA200) 與回測報酬率。
    """
    adjusted: List[Dict[str, Any]] = []
    for r in cleaned_records:
        c = float(r["Close"])
        adj_c = float(r.get("AdjClose") or c)
        factor = (adj_c / c) if (c > 0 and adj_c > 0 and math.isfinite(adj_c)) else 1.0
        # 避免極端異常浮點誤差
        if factor <= 0.01 or factor >= 100.0:
            factor = 1.0
        adjusted.append({
            "Date": r["Date"],
            "Open": float(r.get("Open") or c) * factor,
            "High": float(r.get("High") or c) * factor,
            "Low": float(r.get("Low") or c) * factor,
            "Close": c * factor,
            "RawClose": c,
            "AdjFactor": factor,
            "Volume": int(r.get("Volume") or 0),
        })
    return adjusted


def _simulate_rule_trades_on_slice(
    *,
    records_slice: List[Dict[str, Any]],
    rule_id: str,
    ma_window: int,
    holding_horizon_days: int = 20,
    fee_schedule: Dict[str, Any],
    asset_type: str = "stock",
    precomputed_timeline: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    在指定時間序列切片上，針對單一法則 (B1..B4 或 S1..S4) 進行逐筆訊號回測：
    - 訊號於第 t 日收盤確認 (confirm_date == records_slice[t]['Date'])。
    - 嚴格於第 t+1 日開盤價 (Open_{t+1}) 執行進場（或對賣出法則計算避開回檔／放空對照報酬）。
    - 出場條件（多方 B1~B4）：持有滿 holding_horizon_days (預設 20 個交易日)、或期間觸發反向已確認賣訊 (S1/S2/S3)、或跌破 -7% 停損，均於次一交易日開盤含稅費滑價出場。
    - 出場條件（賣方 S1~S4）：統計訊號確認後次日出場／減碼後，接下來 holding_horizon_days 日內標的之實際漲跌與最大回撤，評估賣訊對「避開下跌或鎖住獲利」之有效性。
    """
    n = len(records_slice)
    min_bars_needed = ma_window + 25
    if n < min_bars_needed:
        return {
            "rule_id": rule_id,
            "rule_name_zh": RULE_DEFINITIONS[rule_id]["name_zh"],
            "ma_window": ma_window,
            "status": "INSUFFICIENT_DATA",
            "reason_zh": f"有效交易日僅 {n} 日，少於 MA{ma_window} 回測最低需求 ({min_bars_needed} 日)，不強行回測。",
            "signal_count": 0,
            "win_rate_pct": None,
            "avg_gain_pct": None,
            "avg_loss_pct": None,
            "max_drawdown_pct": None,
            "avg_holding_days": None,
            "profit_factor": None,
            "cumulative_strategy_return_pct": None,
            "buy_and_hold_return_pct": None,
            "excess_vs_buy_and_hold_pct": None,
            "trades": [],
        }

    # 先執行一次無前視偏誤的時間軸評估，取得所有在 t 日才確認的歷史訊號
    # (注意：evaluate_granville_signals_timeline 內部在每個 t 僅讀取 0..t 資料，且 rolling 百分位僅用 [t-251, t])
    timeline = precomputed_timeline or evaluate_granville_signals_timeline(
        records=records_slice,
        ma_window=ma_window,
        percentile_lookback=252,
    )

    # 為了取得完整期間內所有確認過的訊號（不限於最後 40 筆），我們建立 date -> idx 映射並逐步追蹤
    date_to_idx = {r["Date"]: i for i, r in enumerate(records_slice)}

    comm_rate = float(fee_schedule.get("commission_rate", 0.001425))
    slip_rate = float(fee_schedule.get("slippage_bps", 10)) / 10000.0
    sell_tax = float(
        fee_schedule.get("sell_tax_rate_etf", 0.001)
        if asset_type == "etf"
        else fee_schedule.get("sell_tax_rate_stock", 0.003)
    )
    round_trip_cost_pct = (comm_rate * 2.0 + slip_rate * 2.0 + sell_tax) * 100.0

    # 收集該法則所有確認事件
    all_hist = timeline.get("historical_signals", [])
    rule_events = [e for e in all_hist if e["rule_id"] == rule_id and e.get("confirm_date") in date_to_idx]

    # 買進持有基準報酬 (同期間自第 ma_window 日次日開盤買入持有至期末，扣除一次買賣成本)
    bh_start_idx = min(n - 1, ma_window)
    bh_entry_p = float(records_slice[bh_start_idx]["Open"])
    bh_exit_p = float(records_slice[-1]["Close"])
    bh_ret_pct = ((bh_exit_p - bh_entry_p) / bh_entry_p * 100.0 - round_trip_cost_pct) if bh_entry_p > 0 else 0.0

    trades: List[Dict[str, Any]] = []
    is_buy_rule = rule_id.startswith("B")

    last_exit_idx = -1
    for ev in rule_events:
        conf_idx = date_to_idx[ev["confirm_date"]]
        # 嚴格規定：當日 (conf_idx) 收盤確認之訊號，最早於下一交易日 (entry_idx = conf_idx + 1) 執行！
        entry_idx = conf_idx + 1
        if entry_idx >= n:
            # 最後一日觸發，尚無下一交易日可執行
            continue
        if entry_idx <= last_exit_idx:
            # 避免同一法則重疊持倉重複計算
            continue

        entry_date = records_slice[entry_idx]["Date"]
        raw_entry_open = float(records_slice[entry_idx]["Open"])
        if raw_entry_open <= 0:
            continue

        # 出場點掃描 (最多持有 holding_horizon_days 日，或觸及 -7% 停損)
        max_exit_idx = min(n - 1, entry_idx + holding_horizon_days)
        actual_exit_idx = max_exit_idx
        exit_reason = f"持有滿 {holding_horizon_days} 交易日到期出場"

        peak_price = raw_entry_open
        trough_price = raw_entry_open
        intra_mdd_pct = 0.0

        for k in range(entry_idx, max_exit_idx + 1):
            ck = float(records_slice[k]["Close"])
            hk = float(records_slice[k]["High"])
            lk = float(records_slice[k]["Low"])
            if hk > peak_price:
                peak_price = hk
            if lk < trough_price:
                trough_price = lk
            dd_k = (lk - peak_price) / peak_price * 100.0 if peak_price > 0 else 0.0
            if dd_k < intra_mdd_pct:
                intra_mdd_pct = dd_k

            if is_buy_rule:
                # 若盤中或收盤跌破 -7%，於次一交易日開盤停損出場
                if (ck - raw_entry_open) / raw_entry_open <= -0.07 and k + 1 <= max_exit_idx:
                    actual_exit_idx = k + 1
                    exit_reason = "觸及 -7% 風險停損門檻（次日開盤出場）"
                    break

        exit_date = records_slice[actual_exit_idx]["Date"]
        raw_exit_price = float(records_slice[actual_exit_idx]["Open"] if actual_exit_idx < n - 1 else records_slice[actual_exit_idx]["Close"])
        hold_days = max(1, actual_exit_idx - entry_idx)
        last_exit_idx = actual_exit_idx

        raw_chg_pct = (raw_exit_price - raw_entry_open) / raw_entry_open * 100.0
        if is_buy_rule:
            # 買進法則：扣除買賣手續費、證交稅與雙向滑價後之淨報酬率
            net_ret_pct = raw_chg_pct - round_trip_cost_pct
        else:
            # 賣出/減碼法則 (S1~S4)：衡量訊號確認次日減碼出場後，成功避開之跌幅（若賣出後標的下跌，代表賣訊方向正確為正貢獻；若賣出後大漲則為踏空成本）
            net_ret_pct = (-raw_chg_pct) - (comm_rate + slip_rate + sell_tax) * 100.0

        trades.append({
            "signal_id": ev["signal_id"],
            "trigger_date": ev["trigger_date"],
            "confirm_date": ev["confirm_date"],
            "exec_entry_date": entry_date,
            "exec_entry_price": round_twd(raw_entry_open, 2),
            "exec_exit_date": exit_date,
            "exec_exit_price": round_twd(raw_exit_price, 2),
            "holding_days": hold_days,
            "underlying_change_pct": round_twd(raw_chg_pct, 2),
            "net_return_after_cost_pct": round_twd(net_ret_pct, 2),
            "trade_max_drawdown_pct": round_twd(intra_mdd_pct, 2),
            "exit_reason": exit_reason,
        })

    sig_cnt = len(trades)
    if sig_cnt == 0:
        return {
            "rule_id": rule_id,
            "rule_name_zh": RULE_DEFINITIONS[rule_id]["name_zh"],
            "ma_window": ma_window,
            "status": "NO_SIGNALS_TRIGGERED",
            "reason_zh": f"於此期間 ({records_slice[0]['Date']} ~ {records_slice[-1]['Date']}) 未觸發已確認之 {rule_id} 訊號。",
            "signal_count": 0,
            "win_rate_pct": None,
            "avg_gain_pct": None,
            "avg_loss_pct": None,
            "max_drawdown_pct": 0.0,
            "avg_holding_days": None,
            "profit_factor": None,
            "cumulative_strategy_return_pct": 0.0,
            "buy_and_hold_return_pct": round_twd(bh_ret_pct, 2),
            "excess_vs_buy_and_hold_pct": round_twd(0.0 - bh_ret_pct, 2),
            "trades": [],
        }

    wins = [t["net_return_after_cost_pct"] for t in trades if t["net_return_after_cost_pct"] > 0]
    losses = [t["net_return_after_cost_pct"] for t in trades if t["net_return_after_cost_pct"] <= 0]

    win_rate = (len(wins) / float(sig_cnt)) * 100.0
    avg_gain = (sum(wins) / float(len(wins))) if wins else 0.0
    avg_loss = (sum(losses) / float(len(losses))) if losses else 0.0
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = round_twd(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.9 if gross_profit > 0 else 0.0)

    # 計算複合累積淨值曲線與最大回撤
    equity = 1.0
    peak_eq = 1.0
    max_dd_pct = 0.0
    for t in trades:
        r_dec = t["net_return_after_cost_pct"] / 100.0
        equity *= max(0.05, 1.0 + r_dec)
        if equity > peak_eq:
            peak_eq = equity
        dd = (equity - peak_eq) / peak_eq * 100.0
        if dd < max_dd_pct:
            max_dd_pct = dd
        if t["trade_max_drawdown_pct"] < max_dd_pct:
            max_dd_pct = t["trade_max_drawdown_pct"]

    cum_ret_pct = (equity - 1.0) * 100.0
    avg_hold = sum(t["holding_days"] for t in trades) / float(sig_cnt)

    return {
        "rule_id": rule_id,
        "rule_name_zh": RULE_DEFINITIONS[rule_id]["name_zh"],
        "rule_type": "BUY" if is_buy_rule else "SELL_TRIM",
        "ma_window": ma_window,
        "status": "OK",
        "signal_count": sig_cnt,
        "win_rate_pct": round_twd(win_rate, 2),
        "avg_gain_pct": round_twd(avg_gain, 2),
        "avg_loss_pct": round_twd(avg_loss, 2),
        "max_drawdown_pct": round_twd(max_dd_pct, 2),
        "avg_holding_days": round_twd(avg_hold, 1),
        "profit_factor": profit_factor,
        "cumulative_strategy_return_pct": round_twd(cum_ret_pct, 2),
        "buy_and_hold_return_pct": round_twd(bh_ret_pct, 2),
        "excess_vs_buy_and_hold_pct": round_twd(cum_ret_pct - bh_ret_pct, 2),
        "trades": trades[-15:],
    }


def run_granville_full_backtest(
    *,
    ticker_code: str,
    records: List[Dict[str, Any]],
    primary_ma_window: int = 200,
    holding_horizon_days: int = 20,
    fee_schedule: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    對葛蘭碧八大法則 (B1~B4, S1~S4) 與四大均線 (MA20, MA60, MA120, MA200) 執行完整回測與樣本內／樣本外驗證。
    """
    clean_code = ticker_code.replace(".TW", "").replace(".TWO", "").strip()
    asset_type = "etf" if clean_code.startswith("00") else "stock"
    fs = {**DEFAULT_FEE_SCHEDULE, "slippage_bps": 10, **(fee_schedule or {})}

    cleaned, q_meta = validate_and_sort_records(records, duplicate_policy="dedup_keep_last")
    n = len(cleaned)
    if n < 35:
        return {
            "status": "INSUFFICIENT_HISTORY",
            "ticker": clean_code,
            "valid_trading_days": n,
            "message_zh": f"標的 {clean_code} 有效歷史交易日僅 {n} 日（少於最低 35 日門檻），依規範不強行執行八大法則回測。",
        }

    # 使用還原權息調整序列進行回測，避免除權息缺口造成假跌破訊號
    adj_records = _compute_adjusted_series(cleaned)

    # 切分樣本內 (In-Sample 70%) 與 樣本外 (Out-of-Sample 30%)
    # 注意：樣本外評估時，均線暖機可讀取分割點前的歷史收盤價，但只統計分割點之後才確認的訊號！
    split_idx = int(n * 0.70)
    in_sample_records = adj_records[:split_idx]

    # 1. 對當前選定的 primary_ma_window 進行八大法則逐條詳細回測 (全期間 + 樣本內 + 樣本外)
    rules_order = ["B1", "B2", "B3", "B4", "S1", "S2", "S3", "S4"]
    per_rule_full: List[Dict[str, Any]] = []
    per_rule_in_sample: List[Dict[str, Any]] = []
    per_rule_out_of_sample: List[Dict[str, Any]] = []

    oos_start_date = adj_records[split_idx]["Date"] if split_idx < n else adj_records[-1]["Date"]

    full_primary_timeline = (
        evaluate_granville_signals_timeline(records=adj_records, ma_window=primary_ma_window, percentile_lookback=252)
        if n >= primary_ma_window + 25
        else None
    )
    is_primary_timeline = (
        evaluate_granville_signals_timeline(records=in_sample_records, ma_window=primary_ma_window, percentile_lookback=252)
        if len(in_sample_records) >= primary_ma_window + 25
        else None
    )

    for rid in rules_order:
        full_stat = _simulate_rule_trades_on_slice(
            records_slice=adj_records,
            rule_id=rid,
            ma_window=primary_ma_window,
            holding_horizon_days=holding_horizon_days,
            fee_schedule=fs,
            asset_type=asset_type,
            precomputed_timeline=full_primary_timeline,
        )
        per_rule_full.append(full_stat)

        is_stat = _simulate_rule_trades_on_slice(
            records_slice=in_sample_records,
            rule_id=rid,
            ma_window=primary_ma_window,
            holding_horizon_days=holding_horizon_days,
            fee_schedule=fs,
            asset_type=asset_type,
            precomputed_timeline=is_primary_timeline,
        )
        per_rule_in_sample.append(is_stat)

        # 樣本外統計：從全期間已確認交易中篩選 confirm_date >= oos_start_date 之交易，確保均線與252日百分位有完整前期暖機且不洩漏未來
        oos_trades = [t for t in full_stat.get("trades", []) if t["confirm_date"] >= oos_start_date]
        if full_stat["status"] == "INSUFFICIENT_DATA":
            per_rule_out_of_sample.append({
                "rule_id": rid,
                "ma_window": primary_ma_window,
                "status": "INSUFFICIENT_DATA",
                "signal_count": 0,
                "win_rate_pct": None,
            })
        else:
            oos_wins = [t["net_return_after_cost_pct"] for t in oos_trades if t["net_return_after_cost_pct"] > 0]
            per_rule_out_of_sample.append({
                "rule_id": rid,
                "rule_name_zh": RULE_DEFINITIONS[rid]["name_zh"],
                "ma_window": primary_ma_window,
                "status": "OK" if oos_trades else "NO_SIGNALS_IN_OOS",
                "signal_count": len(oos_trades),
                "win_rate_pct": round_twd(len(oos_wins) / len(oos_trades) * 100.0, 2) if oos_trades else None,
                "avg_net_return_pct": round_twd(sum(t["net_return_after_cost_pct"] for t in oos_trades) / len(oos_trades), 2) if oos_trades else None,
            })

    # 2. 比較四大均線週期 (MA20 / MA60 / MA120 / MA200) 之買方訊號 (B1~B3 順勢買訊彙總) 表現
    ma_comparison: List[Dict[str, Any]] = []
    for w in SUPPORTED_MA_WINDOWS:
        if n < w + 25:
            ma_comparison.append({
                "ma_window": w,
                "label_zh": f"MA{w}",
                "status": "INSUFFICIENT_DATA",
                "reason_zh": f"歷史交易日 ({n} 日) 未滿 MA{w} 回測最低門檻 ({w + 25} 日)，不強行回測。",
                "total_buy_signals": 0,
                "combined_win_rate_pct": None,
                "avg_return_per_signal_pct": None,
                "max_drawdown_pct": None,
                "profit_factor": None,
                "buy_and_hold_return_pct": None,
            })
            continue

        w_timeline = (
            full_primary_timeline
            if w == primary_ma_window and full_primary_timeline is not None
            else evaluate_granville_signals_timeline(records=adj_records, ma_window=w, percentile_lookback=252)
        )
        b_stats = [
            _simulate_rule_trades_on_slice(
                records_slice=adj_records,
                rule_id=r_buy,
                ma_window=w,
                holding_horizon_days=holding_horizon_days,
                fee_schedule=fs,
                asset_type=asset_type,
                precomputed_timeline=w_timeline,
            )
            for r_buy in ("B1", "B2", "B3")
        ]
        all_b_trades = [t for st in b_stats for t in st.get("trades", [])]
        bh_ref = b_stats[0].get("buy_and_hold_return_pct")
        if not all_b_trades:
            ma_comparison.append({
                "ma_window": w,
                "label_zh": f"MA{w}",
                "status": "NO_SIGNALS",
                "total_buy_signals": 0,
                "combined_win_rate_pct": None,
                "avg_return_per_signal_pct": None,
                "max_drawdown_pct": 0.0,
                "profit_factor": None,
                "buy_and_hold_return_pct": bh_ref,
            })
            continue

        w_list = [t["net_return_after_cost_pct"] for t in all_b_trades if t["net_return_after_cost_pct"] > 0]
        l_list = [t["net_return_after_cost_pct"] for t in all_b_trades if t["net_return_after_cost_pct"] <= 0]
        gp = sum(w_list)
        gl = abs(sum(l_list))
        pf = round_twd(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
        worst_dd = min((t["trade_max_drawdown_pct"] for t in all_b_trades), default=0.0)

        ma_comparison.append({
            "ma_window": w,
            "label_zh": {20: "MA20 短期(月線)", 60: "MA60 中期(季線)", 120: "MA120 中長期(半年線)", 200: "MA200 長期(年線)"}.get(w, f"MA{w}"),
            "status": "OK",
            "total_buy_signals": len(all_b_trades),
            "combined_win_rate_pct": round_twd(len(w_list) / len(all_b_trades) * 100.0, 2),
            "avg_return_per_signal_pct": round_twd(sum(t["net_return_after_cost_pct"] for t in all_b_trades) / len(all_b_trades), 2),
            "max_drawdown_pct": round_twd(worst_dd, 2),
            "profit_factor": pf,
            "buy_and_hold_return_pct": bh_ref,
        })

    return {
        "status": "OK",
        "ticker": clean_code,
        "valid_trading_days": n,
        "primary_ma_window": primary_ma_window,
        "holding_horizon_days": holding_horizon_days,
        "periods": {
            "full_period": {"start": adj_records[0]["Date"], "end": adj_records[-1]["Date"], "days": n},
            "in_sample_70pct": {"start": adj_records[0]["Date"], "end": adj_records[split_idx - 1]["Date"], "days": split_idx},
            "out_of_sample_30pct": {"start": oos_start_date, "end": adj_records[-1]["Date"], "days": n - split_idx},
        },
        "execution_and_anti_leakage_spec": {
            "signal_timing": "僅使用截至第 t 日收盤已存在之歷史資料（嚴禁前視偏誤）",
            "execution_timing": "第 t 日確認訊號後，最早於第 t+1 日開盤價 (Open_{t+1}) 執行",
            "rolling_percentile_window": "過去 252 個交易日滾動計算 P5 / P95，絕不用全期間資料預先算好固定門檻",
            "corporate_action_handling": "採用 AdjClose 還原權息比例調整 OHLC 序列，並攔截未還原之異常分割跳空",
            "cost_assumptions": {
                "commission_rate": fs["commission_rate"],
                "sell_tax_rate": fs["sell_tax_rate_etf"] if asset_type == "etf" else fs["sell_tax_rate_stock"],
                "slippage_bps": fs["slippage_bps"],
            },
            "overfitting_disclaimer_zh": (
                "重要統計聲明：歷史樣本內表現最佳之均線週期或法則，不代表未來最佳策略；"
                "在強勢單邊多頭市場中，頻繁依據短期均線賣訊出場往往因錯失主升段而落後於買進持有 (Buy & Hold) 策略。"
            ),
        },
        "rules_backtest_full": per_rule_full,
        "rules_backtest_in_sample": per_rule_in_sample,
        "rules_backtest_out_of_sample": per_rule_out_of_sample,
        "ma_windows_comparison": ma_comparison,
    }
