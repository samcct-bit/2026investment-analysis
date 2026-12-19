"""
portfolio_risk_v8.py — V8.0 三層風險檢核引擎 (Three-Layer Portfolio Risk Audit Engine)
三層護欄：
1. 第一層（家庭安全底線）：串接既有 evaluate_household_budget_gate，確保扣除後可動用現金 >= NT$450,000。
2. 第二層（ATR 風險預算動態倉位）：
   - 依單筆最大容許虧損 R%（預設 1.5%）與每股風險距離 (Entry - StopLoss) 計算波動調整股數 Shares_risk，
     取 min(家庭現金底線可買股數, ATR 風險預算股數)。
3. 第三層（組合回撤熔斷與 2330 穿透集中度護欄）：
   - 組合回撤 < 8%        -> NORMAL (100% 額度)
   - 組合回撤 8% ~ < 15%  -> CAUTION_HALF_SIZE (50% 額度)
   - 組合回撤 >= 15%      -> CIRCUIT_BREAKER_HALT (強制核准預算為 0 元)
   - 整合 compute_portfolio_lookthrough 檢核 2330 直接＋ETF 穿透權重，超過上限發出明確集中度警示。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from .adaptive_strategy_engine import CORE_MARKET_CAP_ETFS
from .household_risk import (
    DEFAULT_FEE_SCHEDULE,
    TrancheLedgerManager,
    compute_order_cost,
    compute_portfolio_lookthrough,
    evaluate_household_budget_gate,
    solve_max_affordable_shares,
)
from .indicators import round_twd

DEFAULT_TSMC_CONCENTRATION_WARNING_PCT = 50.0


def evaluate_drawdown_circuit_breaker(
    *,
    current_drawdown_pct: Optional[float] = None,
    portfolio_peak_equity_twd: Optional[float] = None,
    portfolio_equity_twd: Optional[float] = None,
    caution_threshold_pct: float = 8.0,
    halt_threshold_pct: float = 15.0,
) -> Dict[str, Any]:
    """
    判定組合回撤熔斷狀態：
    - < 8%       -> NORMAL (1.0x)
    - 8% ~ < 15% -> CAUTION_HALF_SIZE (0.5x)
    - >= 15%     -> CIRCUIT_BREAKER_HALT (0.0x)
    """
    if current_drawdown_pct is not None:
        dd_mag = abs(float(current_drawdown_pct))
        source = "EXPLICIT_DRAWDOWN_PCT"
    elif (
        portfolio_peak_equity_twd is not None
        and portfolio_equity_twd is not None
        and float(portfolio_peak_equity_twd) > 0
    ):
        peak = float(portfolio_peak_equity_twd)
        curr = float(portfolio_equity_twd)
        dd_mag = max(0.0, (peak - curr) / peak * 100.0)
        source = "PEAK_TO_CURRENT_EQUITY"
    else:
        dd_mag = 0.0
        source = "DEFAULT_ZERO_DRAWDOWN"

    if dd_mag >= halt_threshold_pct:
        status = "CIRCUIT_BREAKER_HALT"
        multiplier = 0.0
        label_zh = f"🛑 熔斷停機（回撤 {dd_mag:.2f}% >= {halt_threshold_pct:.0f}%，強制核准預算為 NT$0）"
    elif dd_mag >= caution_threshold_pct:
        status = "CAUTION_HALF_SIZE"
        multiplier = 0.5
        label_zh = f"⚠️ 警戒減半（回撤 {dd_mag:.2f}% 介於 {caution_threshold_pct:.0f}%~{halt_threshold_pct:.0f}%，額度自動縮減為 50%）"
    else:
        status = "NORMAL"
        multiplier = 1.0
        label_zh = f"✅ 正常運作（回撤 {dd_mag:.2f}% < {caution_threshold_pct:.0f}%，維持 100% 核准額度）"

    return {
        "status": status,
        "drawdown_pct": round_twd(dd_mag, 2),
        "drawdown_source": source,
        "caution_threshold_pct": caution_threshold_pct,
        "halt_threshold_pct": halt_threshold_pct,
        "size_multiplier": multiplier,
        "label_zh": label_zh,
    }


def evaluate_three_layer_risk_audit(
    *,
    ticker_code: str,
    entry_price: float,
    stop_loss_price: Optional[float] = None,
    atr14: Optional[float] = None,
    atr_stop_mult: float = 2.0,
    asset_type: Optional[str] = None,
    # Layer 1: Household safety floor
    confirmed_cash_twd: Optional[float] = None,
    cash_as_of_date: Optional[str] = "2026-11-05",
    unsettled_commitments_twd: float = 0.0,
    other_reserves_twd: float = 0.0,
    emergency_fund_floor_twd: float = 450000.0,
    monthly_essential_expense_twd: float = 50000.0,
    total_investment_budget_cap_twd: float = 100000.0,
    requested_budget_twd: Optional[float] = None,
    tranche_id: Optional[str] = None,
    ledger: Optional[TrancheLedgerManager] = None,
    ref_date_str: str = "2026-11-05",
    # Layer 2: ATR risk-budget position sizing
    portfolio_equity_twd: Optional[float] = None,
    risk_per_trade_pct: float = 1.5,
    # Layer 3: Drawdown circuit breaker & look-through concentration
    current_drawdown_pct: Optional[float] = None,
    portfolio_peak_equity_twd: Optional[float] = None,
    holdings: Optional[Dict[str, int]] = None,
    all_prices_map: Optional[Dict[str, float]] = None,
    concentration_policy: Optional[Dict[str, float]] = None,
    tsmc_warning_threshold_pct: float = DEFAULT_TSMC_CONCENTRATION_WARNING_PCT,
    fee_schedule: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    執行 V8.0 三層風險檢核引擎，輸出完整核准預算、動態股數、各層約束原因與 2330 穿透集中度警示。
    """
    clean_code = ticker_code.replace(".TW", "").replace(".TWO", "").strip()
    is_etf = (asset_type == "etf") or (clean_code in CORE_MARKET_CAP_ETFS) or clean_code.startswith("00")
    resolved_asset_type = "etf" if is_etf else "stock"
    fs = {**DEFAULT_FEE_SCHEDULE, **(fee_schedule or {})}

    # ── 第一層：家庭 45 萬安全底線閘門 ──
    hh_gate = evaluate_household_budget_gate(
        confirmed_cash_twd=confirmed_cash_twd,
        cash_as_of_date=cash_as_of_date,
        unsettled_commitments_twd=unsettled_commitments_twd,
        other_reserves_twd=other_reserves_twd,
        emergency_fund_floor_twd=emergency_fund_floor_twd,
        monthly_essential_expense_twd=monthly_essential_expense_twd,
        total_investment_budget_cap_twd=total_investment_budget_cap_twd,
        requested_budget_twd=requested_budget_twd,
        tranche_id=tranche_id,
        ledger=ledger,
        ref_date_str=ref_date_str,
    )

    hh_approved = bool(hh_gate.get("is_approved_for_action", False))
    cash_floor_budget_twd = int(hh_gate.get("max_allowable_outlay_twd", 0)) if hh_approved else 0
    cash_floor_order = solve_max_affordable_shares(
        cash_floor_budget_twd,
        float(entry_price),
        fee_schedule=fs,
        asset_type=resolved_asset_type,
    )
    cash_floor_shares = int(cash_floor_order["shares"])

    # ── ETF 穿透與組合總淨值對齊（供第二層與第三層共用）──
    prices_lookup = dict(all_prices_map or {})
    if entry_price > 0:
        prices_lookup[clean_code] = float(entry_price)

    effective_conc_policy = dict(concentration_policy or {})
    if "max_single_stock_pct_of_equity" not in effective_conc_policy:
        effective_conc_policy["max_single_stock_pct_of_equity"] = float(tsmc_warning_threshold_pct)

    lookthrough = compute_portfolio_lookthrough(
        holdings=holdings,
        prices=prices_lookup,
        confirmed_cash=confirmed_cash_twd,
        concentration_policy=effective_conc_policy,
    )

    # 推估總組合淨值（若未明確傳入 portfolio_equity_twd）
    if portfolio_equity_twd is not None and float(portfolio_equity_twd) > 0:
        eff_portfolio_equity = float(portfolio_equity_twd)
        equity_source = "EXPLICIT_PORTFOLIO_EQUITY"
    elif lookthrough.get("total_confirmed_assets_twd"):
        eff_portfolio_equity = float(lookthrough["total_confirmed_assets_twd"])
        equity_source = "LOOKTHROUGH_TOTAL_CONFIRMED_ASSETS"
    elif lookthrough.get("active_equity_total_twd") and float(lookthrough["active_equity_total_twd"]) > 0:
        eff_portfolio_equity = float(lookthrough["active_equity_total_twd"])
        equity_source = "LOOKTHROUGH_EQUITY_ONLY"
    elif confirmed_cash_twd is not None and float(confirmed_cash_twd) > 0:
        eff_portfolio_equity = float(confirmed_cash_twd)
        equity_source = "CONFIRMED_CASH_FALLBACK"
    else:
        eff_portfolio_equity = 0.0
        equity_source = "UNAVAILABLE"

    # ── 第二層：ATR 風險預算動態倉位計算 ──
    entry_p = float(entry_price) if entry_price and entry_price > 0 else 0.0
    if stop_loss_price is not None and float(stop_loss_price) > 0:
        resolved_stop = float(stop_loss_price)
        stop_source = "EXPLICIT_STOP_LOSS"
    elif atr14 is not None and float(atr14) > 0 and entry_p > 0:
        resolved_stop = max(0.01, entry_p - float(atr_stop_mult) * float(atr14))
        stop_source = f"ATR14_X_{atr_stop_mult}"
    else:
        resolved_stop = 0.0
        stop_source = "UNAVAILABLE"

    risk_per_share = max(0.0, entry_p - resolved_stop) if (entry_p > 0 and resolved_stop > 0) else 0.0
    risk_budget_twd = eff_portfolio_equity * (max(0.0, float(risk_per_trade_pct)) / 100.0)

    if risk_per_share > 0 and eff_portfolio_equity > 0:
        atr_risk_shares = int(math.floor(risk_budget_twd / risk_per_share))
    else:
        atr_risk_shares = 0

    if not hh_approved:
        base_approved_shares = 0
        binding_constraint = f"LAYER1_{hh_gate.get('gate_status', 'BLOCKED')}"
    elif risk_per_share <= 0 or eff_portfolio_equity <= 0:
        base_approved_shares = 0
        binding_constraint = "LAYER2_INVALID_RISK_INPUT"
    elif atr_risk_shares < cash_floor_shares:
        base_approved_shares = atr_risk_shares
        binding_constraint = "LAYER2_ATR_RISK_BUDGET"
    else:
        base_approved_shares = cash_floor_shares
        binding_constraint = "LAYER1_HOUSEHOLD_CASH_FLOOR"

    layer2_sizing = {
        "portfolio_equity_twd": round_twd(eff_portfolio_equity, 0),
        "portfolio_equity_source": equity_source,
        "risk_per_trade_pct": round_twd(risk_per_trade_pct, 2),
        "risk_budget_twd": round_twd(risk_budget_twd, 0),
        "entry_price": round_twd(entry_p, 2),
        "stop_loss_price": round_twd(resolved_stop, 2) if resolved_stop > 0 else None,
        "stop_loss_source": stop_source,
        "atr14": round_twd(atr14, 2) if atr14 is not None else None,
        "atr_stop_mult": atr_stop_mult,
        "risk_per_share_twd": round_twd(risk_per_share, 2),
        "cash_floor_max_shares": cash_floor_shares,
        "atr_risk_budget_shares": atr_risk_shares,
        "pre_circuit_breaker_approved_shares": base_approved_shares,
        "binding_constraint": binding_constraint,
    }

    # ── 第三層：組合回撤熔斷與 2330 穿透集中度護欄 ──
    cb = evaluate_drawdown_circuit_breaker(
        current_drawdown_pct=current_drawdown_pct,
        portfolio_peak_equity_twd=portfolio_peak_equity_twd,
        portfolio_equity_twd=eff_portfolio_equity if eff_portfolio_equity > 0 else None,
    )

    mult = float(cb["size_multiplier"])
    if mult == 0.0:
        final_shares = 0
        final_budget_cap_twd = 0
        binding_constraint = "LAYER3_CIRCUIT_BREAKER_HALT"
    elif mult < 1.0:
        final_shares = int(math.floor(base_approved_shares * mult))
        final_budget_cap_twd = int(math.floor(cash_floor_budget_twd * mult))
        if base_approved_shares > 0:
            binding_constraint = "LAYER3_DRAWDOWN_HALF_SIZE"
    else:
        final_shares = base_approved_shares
        final_budget_cap_twd = cash_floor_budget_twd

    final_order_cost = compute_order_cost(
        final_shares,
        entry_p,
        fee_schedule=fs,
        asset_type=resolved_asset_type,
    )
    # 確保最終成本嚴格不超過縮放後之現金上限
    if mult > 0 and final_order_cost["total_buy_cost_twd"] > final_budget_cap_twd:
        final_order_cost = solve_max_affordable_shares(
            final_budget_cap_twd,
            entry_p,
            fee_schedule=fs,
            asset_type=resolved_asset_type,
        )
        final_shares = int(final_order_cost["shares"])

    final_approved_budget_twd = (
        0 if (mult == 0.0 or not hh_approved) else int(final_order_cost["total_buy_cost_twd"])
    )

    # 擷取 2330 直接與 ETF 穿透曝險
    tsmc_exposure = next(
        (item for item in (lookthrough.get("look_through_exposures") or []) if item["code"] == "2330"),
        None,
    )
    policy_check = lookthrough.get("policy_check", {})
    violations: List[str] = list(policy_check.get("violations") or [])
    tsmc_alert_triggered = False
    tsmc_alert_msg: Optional[str] = None
    limit_pct = float(effective_conc_policy["max_single_stock_pct_of_equity"])

    if tsmc_exposure is not None:
        tsmc_pct_eq = float(tsmc_exposure.get("pct_of_equity_portfolio") or 0.0)
        if tsmc_pct_eq > limit_pct:
            tsmc_alert_triggered = True
            tsmc_alert_msg = (
                f"⚠️ 2330 台積電集中度警示：直接持股 (${tsmc_exposure['direct_value_twd']:,.0f}) ＋ "
                f"ETF 穿透 (${tsmc_exposure['via_etf_value_twd']:,.0f}) 占股票部位達 {tsmc_pct_eq:.2f}%，"
                f"超過上限 {limit_pct:.2f}%。"
            )
            if not any("2330" in v for v in violations):
                violations.append(tsmc_alert_msg)

    max_estimated_loss_twd = (
        round_twd(final_shares * risk_per_share + final_order_cost["commission_fee_twd"], 0)
        if (final_shares > 0 and risk_per_share > 0)
        else 0.0
    )

    if cb["status"] == "CIRCUIT_BREAKER_HALT":
        overall_status = "HALTED_BY_CIRCUIT_BREAKER"
        summary_zh = cb["label_zh"]
    elif not hh_approved:
        overall_status = "BLOCKED_BY_HOUSEHOLD_FLOOR"
        summary_zh = f"🛑 第一層家庭安全底線攔截（{hh_gate.get('gate_status')}），核准預算強制為 NT$0。"
    elif final_shares <= 0:
        overall_status = "APPROVED_ZERO_SHARES"
        summary_zh = "通過檢核但受波動風險預算或單價限制，核准股數為 0 股。"
    elif cb["status"] == "CAUTION_HALF_SIZE":
        overall_status = "APPROVED_HALF_SIZE"
        summary_zh = (
            f"⚠️ 第三層回撤警戒減半生效：核准 {final_shares} 股（含費用總計 NT${final_approved_budget_twd:,.0f} 元），"
            f"預估觸及停損最大損失約 NT${max_estimated_loss_twd:,.0f} 元。"
        )
    else:
        overall_status = "APPROVED"
        summary_zh = (
            f"✅ 通過三層風控檢核：核准 {final_shares} 股（含費用總計 NT${final_approved_budget_twd:,.0f} 元），"
            f"預估觸及停損最大損失約 NT${max_estimated_loss_twd:,.0f} 元。"
        )

    return {
        "status": "OK",
        "engine_version": "8.0.0",
        "ticker": f"{clean_code}.TW",
        "code": clean_code,
        "asset_type": resolved_asset_type,
        "overall_status": overall_status,
        "summary_zh": summary_zh,
        "binding_constraint": binding_constraint,
        "approved_shares": final_shares,
        "approved_budget_twd": final_approved_budget_twd,
        "approved_budget_cap_after_scaling_twd": final_budget_cap_twd,
        "estimated_max_loss_twd": max_estimated_loss_twd,
        "order_cost_detail": final_order_cost,
        "layer1_household_gate": {
            "gate_status": hh_gate.get("gate_status"),
            "is_approved": hh_approved,
            "emergency_fund_floor_twd": int(emergency_fund_floor_twd),
            "free_cash_above_floor_twd": hh_gate.get("free_cash_above_floor_twd", 0),
            "cash_floor_allowable_budget_twd": cash_floor_budget_twd,
            "cash_floor_max_shares": cash_floor_shares,
            "reason_zh": hh_gate.get("reason_zh"),
            "raw_gate": hh_gate,
        },
        "layer2_atr_position_sizing": layer2_sizing,
        "layer3_drawdown_and_concentration": {
            "circuit_breaker": cb,
            "tsmc_2330_exposure": tsmc_exposure,
            "tsmc_concentration_limit_pct": limit_pct,
            "tsmc_concentration_alert": tsmc_alert_triggered,
            "tsmc_concentration_warning_zh": tsmc_alert_msg,
            "policy_has_violation": bool(violations),
            "violations": violations,
            "lookthrough_summary": {
                "status": lookthrough.get("status"),
                "active_equity_total_twd": lookthrough.get("active_equity_total_twd"),
                "total_confirmed_assets_twd": lookthrough.get("total_confirmed_assets_twd"),
                "equity_pct_of_total_assets": lookthrough.get("equity_pct_of_total_assets"),
            },
        },
        "no_auto_order_disclaimer_zh": "本系統僅供風險檢核與部位試算輔助，嚴禁且不具備任何自動下單功能。",
    }
