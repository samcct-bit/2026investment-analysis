"""
trade_plan_risk.py — 進場、停損、減碼、風險報酬比 (R:R) 與個人投資組合風控整合模組
遵循規範：
1. 每個已確認訊號提供：參考進場價格、技術面失效條件、三種參考停損位置（結構停損、ATR 停損、均線失效停損）、
   每筆預估損失、風險報酬比、是否與長期投資目標相符。
2. 風險報酬比 (Risk-Reward Ratio) 誠實原則：
   - 只有在具備客觀技術結構目標價依據（如：前波結構高點、B4 逆勢反彈回歸下降均線）時才計算並揭露依據；
   - 若股價正創波段/歷史新高且上方無歷史結構壓力參考位，明確標示「無客觀上方結構目標價，不捏造目標價與風險報酬比」。
3. 差異化減碼與持有原則：
   - 對長期持有的市值型 ETF (0050, 006208, 009816)：絕對不得因技術指標發出單一賣訊 (S1~S4) 就自動建議全部出清。
   - 對個股 (如 2330, 2308)：明確區分「技術風險」「基本面惡化」「持股過度集中」三種不同減碼原因。
4. 個人資金風控優先鐵律 (Portfolio Risk Gate)：
   - 即使某檔標的出現已確認 B1、B2 或 B3，也必須先通過個人資金風控（扣除後家庭緊急預備金 >= 450,000 元、未超四階段與集中度上限），
     才能進入「可評估加碼」名單；若使家庭緊急預備金不足，禁止顯示可執行的買進預算（強制為 0 元）。
   - 嚴禁系統自動下單。
"""

from __future__ import annotations
from typing import Any, Dict, List, Optional
from .indicators import round_twd
from .household_risk import (
    DEFAULT_FEE_SCHEDULE,
    evaluate_household_budget_gate,
    compute_portfolio_lookthrough,
    solve_max_affordable_shares,
    TrancheLedgerManager,
)

# 使用者提供之歷史持股快照基準（僅供前端一鍵載入或測試對照，非即時庫存，支援隨時於設定頁修改）
DEFAULT_USER_PORTFOLIO_SNAPSHOT = {
    "holdings": {
        "2330": 120,
        "2308": 30,
        "2383": 10,
        "2454": 15,
        "0050": 1200,
        "006208": 150,
        "009816": 19000,
    },
    "investment_horizon_years": 3,
    "margin_financing_used": False,
    "historical_equity_ratio_snapshot_pct": 44.24,
    "monthly_essential_expense_twd": 50000,
    "emergency_fund_floor_twd": 450000,
    "total_add_budget_cap_twd": 100000,
    "tranche_budgets_twd": [15000, 25000, 30000, 30000],
    "snapshot_disclosure_zh": "此為過去提供之持股與條件參考快照，非即時庫存或即時報價；所有欄位皆可於設定面板自由修改並儲存於本機。",
}


def compute_swing_structure_levels(
    records: List[Dict[str, Any]],
    as_of_idx: Optional[int] = None,
    swing_lookback: int = 20,
    resistance_lookback: int = 120,
) -> Dict[str, Any]:
    """計算截至當日之最近有效波段低點（結構停損參考）與前波結構高點（客觀阻力參考）"""
    if not records:
        return {"swing_low": None, "swing_high_20d": None, "prior_structural_high": None}

    limit_idx = (len(records) - 1) if as_of_idx is None else min(as_of_idx, len(records) - 1)
    start_swing = max(0, limit_idx - swing_lookback + 1)
    sub_swing = records[start_swing : limit_idx + 1]

    lows = [float(r.get("Low") or r["Close"]) for r in sub_swing]
    highs = [float(r.get("High") or r["Close"]) for r in sub_swing]
    swing_low = min(lows) if lows else None
    swing_high_20d = max(highs) if highs else None

    start_res = max(0, limit_idx - resistance_lookback + 1)
    sub_res = records[start_res : limit_idx + 1]
    res_highs = [float(r.get("High") or r["Close"]) for r in sub_res]
    prior_high = max(res_highs) if res_highs else None

    return {
        "swing_low": round_twd(swing_low, 2) if swing_low is not None else None,
        "swing_high_20d": round_twd(swing_high_20d, 2) if swing_high_20d is not None else None,
        "prior_structural_high": round_twd(prior_high, 2) if prior_high is not None else None,
        "swing_lookback_days": swing_lookback,
        "resistance_lookback_days": resistance_lookback,
    }


def build_signal_trade_and_risk_plan(
    *,
    ticker_code: str,
    ticker_name: str,
    asset_type: str,  # 'stock' | 'etf'
    records: List[Dict[str, Any]],
    granville_snapshot: Dict[str, Any],
    atr_stop_mult: float = 2.0,
    ma_invalidation_buffer_pct: float = 1.0,
    planned_budget_twd: float = 15000.0,
    confirmed_cash_twd: Optional[float] = None,
    cash_as_of_date: Optional[str] = "2026-11-05",
    unsettled_commitments_twd: float = 0.0,
    other_reserves_twd: float = 0.0,
    emergency_fund_floor_twd: float = 450000.0,
    monthly_essential_expense_twd: float = 50000.0,
    total_investment_budget_cap_twd: float = 100000.0,
    holdings: Optional[Dict[str, int]] = None,
    concentration_policy: Optional[Dict[str, float]] = None,
    fee_schedule: Optional[Dict[str, Any]] = None,
    ledger: Optional[TrancheLedgerManager] = None,
    all_prices_map: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    針對當前標的之葛蘭碧八大法則狀態，產生：
    1. 進場、三種停損（結構停損、ATR停損、均線失效）、預估每筆損失與誠實風險報酬比 (R:R)。
    2. 減碼評估：區分市值型 ETF 長期持有保護 vs 個股三維度減碼原因（技術風險／基本面惡化／持股過度集中）。
    3. 個人資金風控閘門：驗證家庭緊急預備金 >= 450,000 元與台積電直接＋間接穿透曝險。
    """
    clean_code = ticker_code.replace(".TW", "").replace(".TWO", "").strip()
    is_core_etf = (asset_type == "etf") or clean_code in ("0050", "006208", "009816")

    price = float(granville_snapshot.get("latest_price") or (records[-1]["Close"] if records else 0.0))
    atr14 = granville_snapshot.get("latest_atr14")
    ma_win = granville_snapshot.get("primary_ma_window", 200)
    ma_sys = granville_snapshot.get("ma_systems", {}).get(f"MA{ma_win}", {})
    ma_val = ma_sys.get("ma_value")

    struct = compute_swing_structure_levels(records, swing_lookback=20, resistance_lookback=120)
    swing_low = struct["swing_low"]
    swing_high = struct["swing_high_20d"]
    prior_high = struct["prior_structural_high"]

    # 1. 評估家庭資金風控閘門 (Portfolio Risk Gate)
    hh_gate = evaluate_household_budget_gate(
        confirmed_cash_twd=confirmed_cash_twd,
        cash_as_of_date=cash_as_of_date,
        unsettled_commitments_twd=unsettled_commitments_twd,
        other_reserves_twd=other_reserves_twd,
        emergency_fund_floor_twd=emergency_fund_floor_twd,
        monthly_essential_expense_twd=monthly_essential_expense_twd,
        total_investment_budget_cap_twd=total_investment_budget_cap_twd,
        requested_budget_twd=planned_budget_twd,
        ledger=ledger,
    )

    prices_lookup = dict(all_prices_map or {})
    prices_lookup[clean_code] = price
    lookthrough = compute_portfolio_lookthrough(
        holdings=holdings,
        prices=prices_lookup,
        confirmed_cash=confirmed_cash_twd,
        concentration_policy=concentration_policy,
    )

    # 擷取台積電 (2330) 直接＋間接穿透曝險
    tsmc_exposure = next(
        (item for item in (lookthrough.get("look_through_exposures") or []) if item["code"] == "2330"),
        None,
    )

    # 檢查集中度政策是否違規
    policy_check = lookthrough.get("policy_check", {})
    has_concentration_violation = bool(policy_check.get("has_violation", False))

    # 計算在家庭風控保護下之實際可執行買進股數與預算
    merged_fs = {**DEFAULT_FEE_SCHEDULE, **(fee_schedule or {})}
    if hh_gate["is_approved_for_action"] and not has_concentration_violation:
        allowable_budget_twd = int(hh_gate["max_allowable_outlay_twd"])
        affordable_order = solve_max_affordable_shares(
            allowable_budget_twd,
            price,
            fee_schedule=merged_fs,
            asset_type="etf" if is_core_etf else "stock",
        )
    else:
        # 鐵律：若加碼將使家庭緊急預備金不足或未確認現金，禁止顯示可執行的買進預算 (強制為 0)
        allowable_budget_twd = 0
        affordable_order = solve_max_affordable_shares(
            0,
            price,
            fee_schedule=merged_fs,
            asset_type="etf" if is_core_etf else "stock",
        )

    # 2. 計算三種停損方法 (以多方進場參考價 = 最新收盤價 price 為基準)
    # 方法一：結構停損 (最近 20 日有效波段低點)
    stop_structure = swing_low if (swing_low is not None and swing_low < price) else round_twd(price * 0.95, 2)
    # 方法二：ATR 停損 (Entry - atr_stop_mult * ATR14)
    if atr14 is not None and atr14 > 0:
        stop_atr = round_twd(max(0.01, price - atr_stop_mult * float(atr14)), 2)
    else:
        stop_atr = None
    # 方法三：均線失效停損 (有效跌破指定均線 MA_N 達容許幅度 ma_invalidation_buffer_pct)
    if ma_val is not None and ma_val > 0:
        stop_ma_invalid = round_twd(float(ma_val) * (1.0 - ma_invalidation_buffer_pct / 100.0), 2)
    else:
        stop_ma_invalid = None

    stop_methods: Dict[str, Any] = {
        "structure_stop": {
            "method_id": "STRUCTURE_SWING_LOW",
            "name_zh": "1. 結構停損（最近 20 日波段低點）",
            "stop_price": stop_structure,
            "distance_pct": round_twd((stop_structure - price) / price * 100.0, 2) if (stop_structure and price > 0) else None,
            "invalidation_rule_zh": f"收盤跌破最近 20 日有效波段低點 (${stop_structure})，代表短期底部結構破壞。",
        },
        "atr_stop": {
            "method_id": "ATR_MULTIPLIER",
            "name_zh": f"2. ATR 波動停損（{atr_stop_mult} 倍 ATR14）",
            "stop_price": stop_atr,
            "atr14_value": atr14,
            "multiplier": atr_stop_mult,
            "distance_pct": round_twd((stop_atr - price) / price * 100.0, 2) if (stop_atr and price > 0) else None,
            "invalidation_rule_zh": (
                f"價格自進場價回落超過 {atr_stop_mult} 倍 ATR14（停損價 ${stop_atr}），超出正常日波動容許範圍。"
                if stop_atr is not None
                else "ATR14 樣本不足，暫不提供 ATR 停損。"
            ),
        },
        "ma_invalidation_stop": {
            "method_id": "MA_INVALIDATION",
            "name_zh": f"3. 均線失效停損（重新有效跌破 MA{ma_win} 超過 {ma_invalidation_buffer_pct}%）",
            "stop_price": stop_ma_invalid,
            "ma_window": ma_win,
            "ma_value": ma_val,
            "distance_pct": round_twd((stop_ma_invalid - price) / price * 100.0, 2) if (stop_ma_invalid and price > 0) else None,
            "invalidation_rule_zh": (
                f"收盤重新有效跌破 MA{ma_win} (${ma_val}) 達 {ma_invalidation_buffer_pct}% 以上（約 ${stop_ma_invalid}），宣告均線支撐/突破失效。"
                if stop_ma_invalid is not None
                else f"MA{ma_win} 資料不足，暫不提供均線失效停損。"
            ),
        },
    }

    # 選擇主要參考停損位置 (若當前為 B4 逆勢訊號，優先採結構低點或 ATR 停損；若為 B1/B2/B3 順勢訊號，採均線失效與結構停損較高者保護)
    active_confirmed = granville_snapshot.get("active_confirmed_signals", [])
    active_rule_ids = [s["rule_id"] for s in active_confirmed]

    if "B4" in active_rule_ids:
        primary_stop_price = stop_structure
        primary_stop_label = "結構停損（B4 逆勢搶反彈嚴守波段前低）"
    elif stop_ma_invalid is not None and stop_ma_invalid < price:
        primary_stop_price = stop_ma_invalid
        primary_stop_label = f"均線失效停損（MA{ma_win} 下方 {ma_invalidation_buffer_pct}%）"
    elif stop_atr is not None and stop_atr < price:
        primary_stop_price = stop_atr
        primary_stop_label = f"ATR 停損（{atr_stop_mult}x ATR14）"
    else:
        primary_stop_price = stop_structure
        primary_stop_label = "結構停損（近20日低點）"

    risk_per_share = max(0.0, price - float(primary_stop_price or price))
    risk_pct = round_twd((risk_per_share / price * 100.0), 2) if price > 0 else 0.0

    # 預估每筆損失金額 (分「依核准執行股數」與「若以計畫預算試算股數」)
    hypothetical_order = solve_max_affordable_shares(
        planned_budget_twd,
        price,
        fee_schedule=merged_fs,
        asset_type="etf" if is_core_etf else "stock",
    )
    est_loss_approved_twd = round_twd(affordable_order["shares"] * risk_per_share + affordable_order["commission_fee_twd"], 0) if affordable_order["shares"] > 0 else 0.0
    est_loss_hypothetical_twd = round_twd(hypothetical_order["shares"] * risk_per_share + hypothetical_order["commission_fee_twd"], 0) if hypothetical_order["shares"] > 0 else 0.0

    # 3. 風險報酬比 (Risk-Reward Ratio) — 嚴格檢查是否有合理客觀目標價依據，絕不捏造目標價！
    rr_analysis: Dict[str, Any] = {
        "has_valid_target_basis": False,
        "reference_target_price": None,
        "target_basis_zh": "目前股價處於近 120 日高檔區或上方無明確歷史結構壓力／均線回歸目標，依規範不自行捏造目標價，故不顯示風險報酬比。",
        "reward_per_share": None,
        "risk_per_share": round_twd(risk_per_share, 2),
        "risk_reward_ratio": None,
    }

    if risk_per_share > 0:
        if "B4" in active_rule_ids and ma_val is not None and float(ma_val) > price * 1.015:
            # B4 逆勢負乖離反彈：客觀技術參考目標為回歸上方均線 MA_N
            target_p = round_twd(float(ma_val), 2)
            reward_ps = target_p - price
            rr_val = round_twd(reward_ps / risk_per_share, 2)
            rr_analysis = {
                "has_valid_target_basis": True,
                "reference_target_price": target_p,
                "target_basis_zh": f"B4 負乖離均值回歸參考位：以當前 MA{ma_win} 均線位置 (${target_p}) 作為客觀反彈壓力參考（非保證到達目標價）。",
                "reward_per_share": round_twd(reward_ps, 2),
                "risk_per_share": round_twd(risk_per_share, 2),
                "risk_reward_ratio": rr_val,
            }
        elif prior_high is not None and float(prior_high) > price * 1.02:
            # 回檔後距前波 120 日結構高點仍有 >2% 空間：以 120 日前波結構高點為客觀阻力位
            target_p = round_twd(float(prior_high), 2)
            reward_ps = target_p - price
            rr_val = round_twd(reward_ps / risk_per_share, 2)
            rr_analysis = {
                "has_valid_target_basis": True,
                "reference_target_price": target_p,
                "target_basis_zh": f"前波 120 日歷史結構高點壓力位 (${target_p}) 作為客觀空間估算依據（非主觀預測目標價）。",
                "reward_per_share": round_twd(reward_ps, 2),
                "risk_per_share": round_twd(risk_per_share, 2),
                "risk_reward_ratio": rr_val,
            }

    # 4. 減碼與出場評估（嚴格區分「長期市值型 ETF」與「個股三種減碼原因」）
    sell_confirmed_ids = [r for r in active_rule_ids if r.startswith("S")]
    buy_confirmed_ids = [r for r in active_rule_ids if r.startswith("B")]

    if is_core_etf:
        position_trim_guidance = {
            "asset_class": "MARKET_CAP_ETF",
            "never_full_liquidation_on_single_tech_signal": True,
            "policy_banner_zh": (
                f"📌 長期市值型 ETF 保護原則（{clean_code} {ticker_name}）：您的投資期限為三年以上，"
                "市值型 ETF 具備成分股自動汰弱留強機制，系統絕不因單一技術指標賣訊（S1~S4）而建議全部出清核心部位！"
            ),
            "current_action_guidance_zh": (
                f"目前觸發技術賣方訊號 ({', '.join(sell_confirmed_ids)})：僅建議「暫停動用單筆加碼預備金追價」或針對超額波段部位進行小幅再平衡，長期定期定額與核心底倉建議維持持有。"
                if sell_confirmed_ids
                else "目前無確認之技術賣訊，核心市值型 ETF 部位依長期資產配置紀律持有。"
            ),
        }
    else:
        # 個股：明確區分 1. 技術風險、2. 基本面惡化、3. 持股過度集中 三種不同減碼原因
        tech_risk_triggered = len(sell_confirmed_ids) > 0
        conc_risk_triggered = has_concentration_violation or (
            tsmc_exposure is not None and clean_code == "2330" and tsmc_exposure.get("pct_of_equity_portfolio", 0) >= 65.0
        )
        position_trim_guidance = {
            "asset_class": "INDIVIDUAL_STOCK",
            "never_full_liquidation_on_single_tech_signal": False,
            "three_trim_dimensions": [
                {
                    "dimension_id": "TECHNICAL_RISK",
                    "name_zh": "① 技術面風險減碼",
                    "is_triggered": tech_risk_triggered,
                    "status_zh": f"⚠️ 已觸發 ({', '.join(sell_confirmed_ids)})" if tech_risk_triggered else "✅ 未觸發",
                    "detail_zh": (
                        f"目前出現 {', '.join(sell_confirmed_ids)} 技術訊號（{'屬 S4 短期正乖離過熱，可評估部分獲利了結而非認定長空' if sell_confirmed_ids == ['S4'] else '均線趨勢轉弱或跌破支撐，可依停損/減碼紀律調節波段部位'}）。"
                        if tech_risk_triggered
                        else f"目前價格相對 MA{ma_win} 未觸發已確認之賣出法則。"
                    ),
                },
                {
                    "dimension_id": "CONCENTRATION_RISK",
                    "name_zh": "② 持股與產業過度集中減碼",
                    "is_triggered": conc_risk_triggered,
                    "status_zh": "⚠️ 高度集中（需留意外生衝擊）" if conc_risk_triggered else "✅ 集中度尚可",
                    "detail_zh": (
                        f"加計 0050 / 006208 / 009816 間接持股後，2330 台積電占股票組合總曝險達 {tsmc_exposure['pct_of_equity_portfolio']}% "
                        f"（直接持有 ${tsmc_exposure['direct_value_twd']:,.0f} + ETF穿透 ${tsmc_exposure['via_etf_value_twd']:,.0f} = ${tsmc_exposure['total_lookthrough_value_twd']:,.0f} 元）。"
                        "若超過個人風險承受上限，減碼原因屬於「資產配置再平衡」，而非看空公司基本面。"
                        if (clean_code == "2330" and tsmc_exposure)
                        else ("目前違反自訂集中度風險上限，建議優先透過再平衡降低單一標的曝險。" if has_concentration_violation else "單一個股直接與間接曝險未超過自訂強制減碼門檻。")
                    ),
                },
                {
                    "dimension_id": "FUNDAMENTAL_DETERIORATION",
                    "name_zh": "③ 基本面惡化減碼（人工覆核項）",
                    "is_triggered": False,
                    "status_zh": "🔍 須人工覆核財報與法說會",
                    "detail_zh": (
                        "長線個股（投資期限三年以上）若僅遇短期技術回檔但護城河、資本支出與盈餘成長未變，不宜恐慌殺低；"
                        "唯有確認產業結構逆轉、核心競爭力衰退或連季毛利/ROE結構性惡化時，才進行基本面清倉或大幅減碼。"
                    ),
                },
            ],
        }

    # 5. 綜合判定「是否可進入『可評估加碼』名單」
    has_confirmed_buy_b1_b3 = any(r in ("B1", "B2", "B3") for r in buy_confirmed_ids)
    is_only_b4_counter_trend = (buy_confirmed_ids == ["B4"])
    passed_portfolio_risk_gate = bool(hh_gate["is_approved_for_action"] and not has_concentration_violation and allowable_budget_twd > 0)

    if has_confirmed_buy_b1_b3 and passed_portfolio_risk_gate:
        action_eligibility = "ELIGIBLE_FOR_EVALUATION"
        action_eligibility_zh = "✅ 進入「可評估加碼」名單（已確認順勢買訊 ＋ 通過家庭 45 萬緊急預備金底線檢核）"
    elif is_only_b4_counter_trend and passed_portfolio_risk_gate:
        action_eligibility = "HIGH_RISK_COUNTER_TREND_ONLY"
        action_eligibility_zh = "⚠️ B4 逆勢高風險反彈訊號（雖通過家庭資金底線，但長期均線仍下彎，不建議作為長線主升段加碼）"
    elif (has_confirmed_buy_b1_b3 or is_only_b4_counter_trend) and not passed_portfolio_risk_gate:
        action_eligibility = "BLOCKED_BY_PORTFOLIO_RISK_ENGINE"
        action_eligibility_zh = f"🛑 攔截：雖出現技術買訊 ({', '.join(buy_confirmed_ids)})，但未通過個人資金風控（{hh_gate['gate_status']}），可執行買進預算強制為 0 元！"
    else:
        action_eligibility = "WAIT_FOR_CONFIRMED_SIGNAL"
        action_eligibility_zh = "⏸️ 觀望／等待確認訊號（目前無已確認之 B1~B3 順勢買訊）"

    long_term_alignment_zh = (
        "符合三年以上長期投資目標（順應上升或反轉向上之均線趨勢，且嚴守家庭緊急預備金底線）。"
        if has_confirmed_buy_b1_b3
        else (
            "⚠️ B4 為下降趨勢中之逆勢短線反彈訊號，與三年以上順勢長線投資目標存在方向衝突，僅限極小部位短線觀察或略過。"
            if is_only_b4_counter_trend
            else "目前處於常規持有或等待確認階段，維持既有長期部位與緊急預備金紀律。"
        )
    )

    return {
        "ticker": f"{clean_code}.TW",
        "code": clean_code,
        "name": ticker_name,
        "asset_type": "etf" if is_core_etf else "stock",
        "no_auto_order_disclaimer_zh": "本系統僅供投資研究與風險控管輔助，嚴禁且不具備任何自動下單功能。",
        "reference_entry_price": round_twd(price, 2),
        "primary_ma_window": ma_win,
        "primary_ma_value": ma_val,
        "active_confirmed_rules": active_rule_ids,
        "action_eligibility": action_eligibility,
        "action_eligibility_zh": action_eligibility_zh,
        "long_term_goal_alignment_zh": long_term_alignment_zh,
        "stop_loss_methods": stop_methods,
        "primary_stop_loss": {
            "label_zh": primary_stop_label,
            "stop_price": primary_stop_price,
            "risk_per_share_twd": round_twd(risk_per_share, 2),
            "risk_pct": risk_pct,
        },
        "risk_reward_analysis": rr_analysis,
        "estimated_loss_analysis": {
            "approved_executable_budget_twd": allowable_budget_twd,
            "approved_executable_shares": affordable_order["shares"],
            "approved_total_buy_cost_twd": affordable_order["total_buy_cost_twd"],
            "estimated_loss_on_approved_shares_twd": est_loss_approved_twd,
            "hypothetical_planned_budget_twd": round_twd(planned_budget_twd, 0),
            "hypothetical_shares_if_unblocked": hypothetical_order["shares"],
            "estimated_loss_if_hypothetical_twd": est_loss_hypothetical_twd,
            "note_zh": (
                f"以核准可執行股數 ({affordable_order['shares']} 股) 與主參考停損 (${primary_stop_price}) 估算，單筆最大預估損失約 NT${est_loss_approved_twd:,.0f} 元（含買進手續費）。"
                if affordable_order["shares"] > 0
                else (
                    f"因家庭資金風控攔截或尚未確認現金，目前可執行買進預算強制為 NT$0 元（0 股）；"
                    f"若純以試算額度 ${planned_budget_twd:,.0f} 元買進 {hypothetical_order['shares']} 股，觸及停損預估損失約 NT${est_loss_hypothetical_twd:,.0f} 元。"
                )
            ),
        },
        "position_trim_guidance": position_trim_guidance,
        "portfolio_risk_engine": {
            "household_gate": hh_gate,
            "lookthrough_exposure": lookthrough,
            "tsmc_2330_direct_and_indirect": tsmc_exposure,
            "executable_buy_budget_twd": allowable_budget_twd,
            "executable_shares": affordable_order["shares"],
            "is_emergency_fund_protected": True,
        },
    }
